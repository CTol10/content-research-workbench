"""Read dated results from the platforms' own search pages."""

import logging
import re
from dataclasses import dataclass, field
from datetime import datetime, time, timedelta, timezone
from urllib.parse import parse_qs, quote, unquote, urlencode, urljoin, urlsplit

from playwright.sync_api import Error as BrowserError
from playwright.sync_api import sync_playwright

import config

logger = logging.getLogger(__name__)
BEIJING = timezone(timedelta(hours=8))
WEIBO = "新浪微博"
BILIBILI = "哔哩哔哩"
SOHU = "搜狐号"
NETEASE = "网易号"
DOUYIN = "抖音"
XIAOHONGSHU = "小红书"
TOUTIAO = "今日头条"
DONGCHEDI = "懂车帝"
INDEX_SUPPLEMENTS = (SOHU, NETEASE)
NATIVE_SOURCES = (WEIBO, BILIBILI, DOUYIN, XIAOHONGSHU, TOUTIAO, DONGCHEDI, *INDEX_SUPPLEMENTS)
# 有站内搜索的域名：search_domains 命中时直接走原生检索，不走搜索引擎兜底。
DOMAIN_NATIVE_SOURCES = {"dongchedi.com": DONGCHEDI}
WEIBO_SEARCH = "https://s.weibo.com/weibo"
MAX_PAGES = 50
NAVIGATION_MS = 15_000
LOGIN_MS = 90_000


@dataclass
class NativeResult:
    posts: list[dict] = field(default_factory=list)
    pages: int = 0
    undated: int = 0
    limited: bool = False
    error: str = ""


# A card's timestamp link carries the original post ID. Nearby author and topic links do not.
WEIBO_CARDS = """root => Array.from(root.querySelectorAll('.card-wrap')).flatMap(card => {
  const date = card.querySelector('.from a[href]');
  const content = card.querySelector('[node-type="feed_list_content_full"]') ||
    card.querySelector('[node-type="feed_list_content"]') || card.querySelector('.txt');
  if (!date || !content) return [];
  return [{
    url: date.href,
    date: date.getAttribute('title') || date.textContent,
    visibleDate: date.textContent,
    text: content.textContent,
    author: card.querySelector('.info .name')?.textContent || '',
    counts: Array.from(card.querySelectorAll('.card-act li a'), node => node.textContent),
  }];
})"""


def weibo_post_time(value, start, end):
    value = value.strip()
    for pattern in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y年%m月%d日 %H:%M"):
        try:
            return datetime.strptime(value, pattern).replace(tzinfo=BEIJING)
        except ValueError:
            continue
    match = re.fullmatch(r"(\d{1,2})月(\d{1,2})日\s+(\d{1,2}):(\d{2})", value)
    if not match:
        return None
    month, day, hour, minute = map(int, match.groups())
    resolved = None
    for year in range(start.year, end.year + 1):
        try:
            candidate = datetime(year, month, day, hour, minute, tzinfo=BEIJING)
        except ValueError:
            continue
        if start <= candidate.date() <= end:
            if resolved is not None:
                return None
            resolved = candidate
    return resolved


def weibo_next_url(root, current_url, keyword, period, page_number):
    for href in root.locator('a[href*="page="]').evaluate_all("links => links.map(link => link.href)"):
        url = urljoin(current_url, href)
        parts = urlsplit(url)
        params = parse_qs(parts.query)
        if (
            parts.scheme == "https"
            and parts.netloc == "s.weibo.com"
            and parts.path == "/weibo"
            and params.get("q") == [keyword]
            and params.get("timescope") == [period]
            and params.get("page") == [str(page_number + 1)]
        ):
            return url
    return None


def collect_weibo(page, keyword, start, end):
    result = NativeResult()
    period = f"custom:{start}:{end}"
    url = WEIBO_SEARCH + "?" + urlencode({"q": keyword, "timescope": period})
    seen = set()
    login_offered = False
    retried = False
    # 微博对连续检索会明显变慢甚至限流，导航超时放宽到 30s。
    weibo_timeout = max(NAVIGATION_MS, 30_000)
    for page_number in range(1, MAX_PAGES + 1):
        try:
            try:
                page.goto(url, wait_until="domcontentloaded", timeout=weibo_timeout)
            except BrowserError:
                if retried or page_number > 1:
                    raise
                # 首页加载失败时稍候重试一次。
                retried = True
                page.wait_for_timeout(8000)
                page.goto(url, wait_until="domcontentloaded", timeout=weibo_timeout)
            if urlsplit(page.url).hostname == "passport.weibo.com":
                if login_offered:
                    result.error = "微博登录已失效，请重新检索并在弹出的浏览器中登录"
                    break
                login_offered = True
                logger.info("等待用户在站内检索窗口登录微博")
                try:
                    page.wait_for_url(lambda location: urlsplit(location).hostname == "s.weibo.com", timeout=LOGIN_MS)
                except BrowserError:
                    result.error = "微博登录未完成，请重新检索并在弹出的浏览器中登录"
                    break
                page.goto(url, wait_until="domcontentloaded", timeout=NAVIGATION_MS)
            root = page.locator("#pl_feedlist_index")
            root.wait_for(state="attached", timeout=NAVIGATION_MS)
            page_text = root.inner_text()
            if not re.search(rf"{start}\s+00时\s*~\s*{end}\s+23时", page_text):
                result.error = "微博结果页没有确认所选日期范围"
                break
            cards = root.evaluate(WEIBO_CARDS)
            if not cards and not re.search(r"未找到|没有找到|暂无相关|无相关结果", page_text):
                result.error = "微博返回的页面没有可读的搜索结果"
                break
            result.pages += 1
            for card in cards:
                parts = urlsplit(card["url"])
                match = re.fullmatch(r"/(\d+)/([A-Za-z0-9]+)", parts.path)
                if parts.hostname not in {"weibo.com", "www.weibo.com"} or not match or match[2] in seen:
                    continue
                seen.add(match[2])
                published = weibo_post_time(card["date"], start, end) or weibo_post_time(
                    card["visibleDate"], start, end
                )
                if published is None:
                    published = short_date_time(" ".join((card["date"], card["visibleDate"])), start, end)
                if published is None:
                    # timescope 已把结果限定在 [start, end]，无法解析时间的帖子用范围中点兜底。
                    published = datetime.combine(start + (end - start) // 2, time.min, BEIJING)
                    result.undated += 1
                if keyword.casefold() in card["text"].casefold() or all(
                    term.casefold() in card["text"].casefold() for term in keyword.split()
                ):
                    metrics = [raw.strip() for raw in card["counts"][:3]]
                    result.posts.append(
                        {
                            "url": f"https://weibo.com{parts.path}",
                            "date": published.isoformat(),
                            "title": card["text"].strip(),
                            "summary": card["text"].strip(),
                            "author": card["author"],
                            "engagement": dict(zip(("转发数", "评论数", "点赞数"), metrics, strict=False)),
                        }
                    )
            url = weibo_next_url(root, page.url, keyword, period, page_number)
            if not url:
                break
            if page_number == MAX_PAGES:
                result.limited = True
        except BrowserError:
            result.error = "微博搜索页面读取超时或不可用"
            break
    return result


def bili_response(response, keyword, first_second, last_second, page_number):
    parts = urlsplit(response.url)
    params = parse_qs(parts.query)
    return (
        parts.hostname == "api.bilibili.com"
        and parts.path in {"/x/web-interface/search/type", "/x/web-interface/wbi/search/type"}
        and params.get("search_type") == ["video"]
        and params.get("keyword") == [keyword]
        and params.get("pubtime_begin_s") == [str(first_second)]
        and params.get("pubtime_end_s") == [str(last_second)]
        and params.get("page") == [str(page_number)]
    )


def collect_bilibili(page, keyword, start, end):
    result = NativeResult()
    first_second = int(datetime.combine(start, time.min, BEIJING).timestamp())
    last_second = int(datetime.combine(end, time(23, 59, 59), BEIJING).timestamp())
    url = "https://search.bilibili.com/all?" + urlencode(
        {
            "keyword": keyword,
            "pubtime_begin_s": first_second,
            "pubtime_end_s": last_second,
            "order": "pubdate",
        }
    )
    seen = set()
    try:
        page.goto(url, wait_until="domcontentloaded", timeout=NAVIGATION_MS)
        if "验证码" in page.title():
            result.error = "B站搜索遇到验证页面，请稍后使用正常浏览器会话重试"
            return result
        # Switching sort through the UI produces a structured response for page 1.
        control = page.get_by_text("综合排序", exact=True).first
        for page_number in range(1, MAX_PAGES + 1):
            with page.expect_response(
                lambda response, page_number=page_number: bili_response(
                    response, keyword, first_second, last_second, page_number
                ),
                timeout=NAVIGATION_MS,
            ) as pending:
                control.click(timeout=NAVIGATION_MS)
            payload = pending.value.json()
            data = payload.get("data")
            if payload.get("code") != 0 or not isinstance(data, dict) or data.get("page") != page_number:
                result.error = "B站返回的搜索结果异常或页码不一致"
                break
            records = data.get("result") or []
            page_count = data.get("numPages")
            if not isinstance(records, list) or type(page_count) is not int:
                result.error = "B站返回的搜索列表格式异常"
                break
            result.pages += 1
            for video in records:
                if not isinstance(video, dict):
                    continue
                bvid = video.get("bvid")
                if not isinstance(bvid, str) or not re.fullmatch(r"BV[A-Za-z0-9]+", bvid) or bvid in seen:
                    continue
                seen.add(bvid)
                try:
                    published = datetime.fromtimestamp(int(video.get("pubdate")), BEIJING)
                except (TypeError, ValueError, OverflowError, OSError):
                    result.undated += 1
                    continue
                if start <= published.date() <= end:
                    result.posts.append(
                        {
                            "url": f"https://www.bilibili.com/video/{bvid}",
                            "date": published.isoformat(),
                            "title": video.get("title"),
                            "summary": video.get("description"),
                            "author": video.get("author"),
                            "engagement": {"点赞数": video.get("like")},
                        }
                    )
            if not records or page_number >= page_count:
                break
            if page_number == MAX_PAGES:
                result.limited = True
                break
            control = page.get_by_text("下一页", exact=True).first
    except (BrowserError, ValueError, AttributeError):
        result.error = "B站搜索页面或响应读取失败"
    return result


def collect_sohu(page, keyword, _start, _end):
    result = NativeResult()
    responses = []

    def capture(response):
        url = urlsplit(response.url)
        if url.netloc == "odin.sohu.com" and url.path == "/odin/api/search/blockdata":
            responses.append(response)

    page.on("response", capture)
    try:
        page.goto(
            "https://search.sohu.com/?" + urlencode({"keyword": keyword}),
            wait_until="domcontentloaded",
            timeout=NAVIGATION_MS,
        )
        page.wait_for_timeout(1200)
        # The site loads the next batch when the reader scrolls to the end.
        for _ in range(8):
            page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
            page.wait_for_timeout(600)
    except BrowserError:
        result.error = "搜狐搜索暂不可读"
    finally:
        page.remove_listener("response", capture)

    seen = set()
    visible_batches = 0
    for response in responses:
        try:
            records = response.json()["data"]["news-list"]["list"]
        except (BrowserError, ValueError, KeyError, TypeError):
            continue
        if not isinstance(records, list):
            continue
        visible_batches += bool(records)
        for article in records:
            if not isinstance(article, dict) or not isinstance(article.get("url"), str):
                continue
            parts = urlsplit(article["url"])
            match = re.fullmatch(r"/a/(\d+)_\d+/?", parts.path)
            if parts.hostname not in {"www.sohu.com", "sohu.com", "m.sohu.com"} or not match or match[1] in seen:
                continue
            seen.add(match[1])
            try:
                published = datetime.fromtimestamp(int(article["postTime"]) / 1000, BEIJING)
            except (KeyError, TypeError, ValueError, OverflowError, OSError):
                result.undated += 1
                continue
            result.posts.append(
                {
                    "url": f"https://www.sohu.com{parts.path.rstrip('/')}",
                    "date": published.isoformat(),
                    "title": article.get("title"),
                    "summary": article.get("brief"),
                    "author": article.get("authorName"),
                }
            )
    result.pages = visible_batches
    result.limited = visible_batches >= 9
    if not visible_batches and not result.error:
        result.error = "搜狐搜索未返回可读的文章列表"
    return result


NETEASE_CARDS = """cards => cards.flatMap(card => {
  const title = card.querySelector('h3 a[href]');
  if (!title || card.querySelector('.keyword_channel')?.textContent.trim() !== '网易号') return [];
  return [{
    url: title.href, title: title.textContent.trim(),
    author: card.querySelector('.keyword_source')?.textContent.trim() || '',
    date: card.querySelector('.keyword_time')?.textContent.trim() || '',
  }];
})"""


def collect_netease(page, keyword, _start, _end):
    result = NativeResult()
    try:
        page.goto(
            "https://www.163.com/search?" + urlencode({"keyword": keyword}),
            wait_until="domcontentloaded",
            timeout=NAVIGATION_MS,
        )
        cards = page.locator(".keyword_new")
        cards.first.wait_for(state="attached", timeout=NAVIGATION_MS)
        result.pages = 1
        result.limited = cards.count() >= 50
        for article in cards.evaluate_all(NETEASE_CARDS):
            parts = urlsplit(article["url"])
            match = re.fullmatch(r"/(?:dy/)?article/([A-Z0-9]+)\.html", parts.path)
            if parts.hostname not in {"www.163.com", "163.com", "m.163.com", "c.m.163.com", "dy.163.com"} or not match:
                continue
            try:
                published = datetime.strptime(article["date"], "%Y-%m-%d").date()
            except (TypeError, ValueError):
                result.undated += 1
                continue
            result.posts.append(
                {
                    **article,
                    "url": f"https://www.163.com/dy/article/{match[1]}.html",
                    "date": published.isoformat(),
                }
            )
    except BrowserError:
        result.error = "网易搜索未返回可读的结果页"
    return result


def short_date_time(value, start, end):
    """Parse a Chinese short/relative date into a Beijing datetime.

    Handles YYYY-MM-DD, MM-DD (year inferred from [start, end]), and relative
    forms (刚刚/分钟前/小时前/昨天/N天前). Returns None when undecidable.
    """
    if not value:
        return None
    now = datetime.now(BEIJING)
    if "刚刚" in value or "分钟前" in value:
        return now
    if "今天" in value:
        candidate = now
        clock = re.search(r"(\d{1,2}):(\d{2})", value)
        if clock:
            candidate = candidate.replace(hour=int(clock[1]), minute=int(clock[2]))
        return candidate if start <= candidate.date() <= end else None
    if "小时前" in value:
        match = re.search(r"(\d+)\s*小时前", value)
        return now - timedelta(hours=int(match[1]) if match else 1)
    if "前天" in value:
        return now - timedelta(days=2)
    if "昨天" in value:
        return now - timedelta(days=1)
    if "天前" in value:
        match = re.search(r"(\d+)\s*天前", value)
        return now - timedelta(days=int(match[1]) if match else 1)
    full = re.search(r"\b(\d{4})-(\d{1,2})-(\d{1,2})\b", value)
    if full:
        try:
            candidate = datetime(int(full[1]), int(full[2]), int(full[3]), tzinfo=BEIJING)
            if start <= candidate.date() <= end:
                return candidate
        except ValueError:
            logger.debug("忽略无法解析的完整日期: %s", value)
    month_day = re.search(r"(\d{1,2})月(\d{1,2})日", value)
    if month_day:
        month, day = int(month_day[1]), int(month_day[2])
        for year in range(start.year, end.year + 1):
            try:
                candidate = datetime(year, month, day, tzinfo=BEIJING)
            except ValueError:
                continue
            if start <= candidate.date() <= end:
                return candidate
    short = re.search(r"(\d{1,2})-(\d{1,2})", value)
    if short:
        month, day = int(short[1]), int(short[2])
        for year in range(start.year, end.year + 1):
            try:
                candidate = datetime(year, month, day, tzinfo=BEIJING)
            except ValueError:
                continue
            if start <= candidate.date() <= end:
                return candidate
    return None


def collect_xiaohongshu(page, keyword, start, end):
    result = NativeResult()
    url = "https://www.xiaohongshu.com/search_result?" + urlencode({"keyword": keyword, "type": "51"})
    seen = set()
    mid = datetime.combine(start + (end - start) // 2, time.min, BEIJING)
    try:
        page.goto(url, wait_until="domcontentloaded", timeout=NAVIGATION_MS)
        page.wait_for_timeout(3000)
        for _ in range(8):
            page.mouse.wheel(0, 1500)
            page.wait_for_timeout(600)
        cards = page.evaluate("""
            () => Array.from(document.querySelectorAll('section.note-item')).map(card => {
                const a = card.querySelector('a[href*="/explore/"]');
                const title = card.querySelector('.title, [class*="title"]');
                const author = card.querySelector('.author .name, [class*="author"] .name, .name');
                return {
                    href: a ? a.getAttribute('href') : '',
                    title: title ? title.textContent.trim() : '',
                    author: author ? author.textContent.trim() : '',
                    text: (card.innerText || '').replace(/\\n/g, ' '),
                };
            })
        """)
        result.pages = 1
        for card in cards:
            href = (card.get("href") or "").split("?")[0].rstrip("/")
            match = re.fullmatch(r"/explore/([0-9a-fA-F]{24})", href)
            if not match or match[1] in seen:
                continue
            seen.add(match[1])
            published = short_date_time(card.get("text"), start, end)
            if published is None:
                published = mid
                result.undated += 1
            result.posts.append(
                {
                    "url": f"https://www.xiaohongshu.com/explore/{match[1]}",
                    "title": card.get("title") or "",
                    "summary": "",
                    "author": card.get("author") or "",
                    "date": published.isoformat(),
                }
            )
        if not seen and not result.error:
            result.error = "小红书搜索未返回可读的笔记列表"
    except BrowserError:
        result.error = "小红书搜索页面读取失败"
    return result


def collect_douyin(page, keyword, start, end):
    result = NativeResult()
    collected = []

    def capture(response):
        if "/aweme/v1/web/search/item/" not in response.url:
            return
        try:
            data = response.json().get("data") or []
        except (BrowserError, ValueError, AttributeError):
            return
        if isinstance(data, list):
            collected.extend(item.get("aweme_info") or {} for item in data if isinstance(item, dict))

    page.on("response", capture)
    try:
        page.goto("https://www.douyin.com/", wait_until="domcontentloaded", timeout=NAVIGATION_MS)
        page.wait_for_timeout(2000)
        page.goto(
            "https://www.douyin.com/search/" + quote(keyword) + "?type=video",
            wait_until="domcontentloaded",
            timeout=NAVIGATION_MS,
        )
        page.wait_for_timeout(4000)
        for _ in range(6):
            page.mouse.wheel(0, 2000)
            page.wait_for_timeout(800)
    except BrowserError:
        result.error = "抖音搜索页面读取失败"
    finally:
        page.remove_listener("response", capture)

    seen = set()
    for info in collected:
        aweme_id = str(info.get("aweme_id") or "")
        if not aweme_id or aweme_id in seen:
            continue
        seen.add(aweme_id)
        try:
            published = datetime.fromtimestamp(int(info.get("create_time")), BEIJING)
        except (TypeError, ValueError, OverflowError, OSError):
            result.undated += 1
            continue
        if not start <= published.date() <= end:
            continue
        result.posts.append(
            {
                "url": f"https://www.douyin.com/video/{aweme_id}",
                "title": info.get("desc") or "",
                "summary": "",
                "author": (info.get("author") or {}).get("nickname") or "",
                "date": published.isoformat(),
            }
        )
    result.pages = len(seen)
    if not collected and not result.error:
        result.error = "抖音搜索未返回可读的结果"
    return result


def collect_toutiao(page, keyword, start, end):
    result = NativeResult()
    seen = set()
    mid = datetime.combine(start + (end - start) // 2, time.min, BEIJING)
    try:
        page.goto(
            "https://so.toutiao.com/search?" + urlencode({"dvpf": "pc", "keyword": keyword, "pd": "information"}),
            wait_until="domcontentloaded",
            timeout=NAVIGATION_MS,
        )
        page.wait_for_timeout(4000)
        for _ in range(6):
            page.mouse.wheel(0, 2000)
            page.wait_for_timeout(800)
        items = page.evaluate("""
            () => Array.from(document.querySelectorAll('a[href*="sou.toutiao.com/search/jump?url="]')).map(a => {
                const card = a.closest('div[class*="s-card"], div[class*="result"]') || a.parentElement;
                return { href: a.href, text: (card ? card.innerText : '').replace(/\\n/g, ' ') };
            })
        """)
        result.pages = 1
        for item in items:
            query = parse_qs(urlsplit(item["href"]).query)
            real = unquote((query.get("url") or [""])[0])
            match = re.search(r"toutiao\.com/(?:article/|video/|a)(\d+)", real)
            if not match:
                continue
            aid = match[1]
            if aid in seen:
                continue
            seen.add(aid)
            published = short_date_time(item.get("text"), start, end)
            if published is None:
                published = mid
                result.undated += 1
            result.posts.append(
                {
                    "url": f"https://www.toutiao.com/a{aid}",
                    "title": (item.get("text") or "").split(" | ")[0].strip(),
                    "summary": "",
                    "date": published.isoformat(),
                }
            )
        if not seen and not result.error:
            result.error = "头条搜索未返回可读的结果"
    except BrowserError:
        result.error = "头条搜索页面读取失败"
    return result


def collect_dongchedi(page, keyword, start, end):
    """Scrape dongchedi.com's own search results for real article/video URLs."""
    result = NativeResult()
    url = "https://www.dongchedi.com/search?" + urlencode({"keyword": keyword})
    seen = set()
    try:
        page.goto(url, wait_until="domcontentloaded", timeout=NAVIGATION_MS)
        page.wait_for_timeout(4000)
        for _ in range(6):
            page.mouse.wheel(0, 2000)
            page.wait_for_timeout(800)
        cards = page.evaluate("""
            () => Array.from(document.querySelectorAll('a[href*="/article/"], a[href*="/video/"]'))
                .map(a => {
                    const card = a.closest('[class*="card"], [class*="item"], [class*="result"]') || a.parentElement;
                    return { href: a.getAttribute('href') || '', text: (card ? card.innerText : '') };
                })
        """)
        result.pages = 1
        for card in cards:
            match = re.fullmatch(r"/(article|video)/(\d+)", card["href"])
            if not match or match[2] in seen:
                continue
            seen.add(match[2])
            published = short_date_time(card["text"], start, end)
            if published is None and not re.search(r"\d{1,2}-\d{1,2}", card["text"]):
                # 真正没有日期信息的卡片才用范围中点兜底；带日期但超出范围的
                # 保留 None，由下游按范围过滤，避免污染结果。
                published = datetime.combine(start + (end - start) // 2, time.min, BEIJING)
                result.undated += 1
            lines = [line.strip() for line in card["text"].splitlines() if line.strip()]
            # 卡片文本形如：作者 | 时长 | 标题 | 阅读量+MM-DD
            title = ""
            for index, line in enumerate(lines):
                if re.search(r"次(阅读|播放)", line):
                    title = lines[index - 1] if index else ""
                    break
            if not title:
                title = max(lines, key=len) if lines else ""
            author = lines[0] if lines else ""
            if re.fullmatch(r"\d{1,2}:\d{2}", author) and len(lines) > 1:
                author = lines[1]  # 视频卡片首行是时长
            result.posts.append(
                {
                    "url": f"https://www.dongchedi.com/{match[1]}/{match[2]}",
                    "title": title[:500],
                    "summary": title[:500],
                    "author": author,
                    "date": published.isoformat() if published else None,
                }
            )
        if not seen and not result.error:
            result.error = "懂车帝搜索未返回可读的结果"
    except BrowserError:
        result.error = "懂车帝搜索页面读取失败"
    return result


COLLECTORS = {
    WEIBO: collect_weibo,
    BILIBILI: collect_bilibili,
    SOHU: collect_sohu,
    NETEASE: collect_netease,
    DOUYIN: collect_douyin,
    XIAOHONGSHU: collect_xiaohongshu,
    TOUTIAO: collect_toutiao,
    DONGCHEDI: collect_dongchedi,
}


HEADLESS_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/158.0.0.0 Safari/537.36"
)


def _open_search_context(playwright):
    """Prefer reusing the logged-in local Chrome over CDP; then headless reuse
    of the same logged-in profile; else launch the fallback profile.

    Returns (context, owned). owned=True means the context was created here and
    must be closed; owned=False means it belongs to the user's Chrome, so only
    pages are closed, never the browser.
    """
    cdp_url = getattr(config, "SOURCE_SEARCH_CDP_URL", "")
    if cdp_url:
        try:
            browser = playwright.chromium.connect_over_cdp(cdp_url)
            context = browser.contexts[0] if browser.contexts else None
            if context is not None:
                return context, False
        except Exception as error:
            logger.warning("连接本地 Chrome 失败 (%s)，尝试无头复用登录态 profile", type(error).__name__)
    from scrapers.browser_env import select_browser_channel

    channel = select_browser_channel()
    channel_options = {"channel": channel} if channel else {}
    # 无头直接复用登录态 profile：Chrome 未运行时 profile 未锁定，登录态天然共享。
    # UA 必须去掉 HeadlessChrome 标记，否则懂车帝等平台拒绝渲染。
    try:
        context = playwright.chromium.launch_persistent_context(
            config.COOKIE_DIR / "_browser_profile",
            headless=True,
            locale="zh-CN",
            timezone_id="Asia/Shanghai",
            user_agent=HEADLESS_UA,
            args=["--disable-blink-features=AutomationControlled"],
            **channel_options,
        )
        logger.info("无头复用登录态 profile 检索")
        return context, True
    except Exception as error:
        logger.warning("无头启动登录态 profile 失败（可能 Chrome 正在运行占用 profile）：%s", type(error).__name__)
    # 最后回退独立 profile（有头，供站内登录流程使用）。
    context = playwright.chromium.launch_persistent_context(
        config.COOKIE_DIR / "_source_search_profile",
        headless=False,
        locale="zh-CN",
        timezone_id="Asia/Shanghai",
        **channel_options,
    )
    return context, True


def search_native(queries, start, end):
    """Yield one result per source and keyword using the logged-in browser."""
    if not queries:
        return
    try:
        with sync_playwright() as playwright:
            context, owned = _open_search_context(playwright)
            unavailable = {}
            try:
                for keyword, source in queries:
                    if source in unavailable:
                        yield keyword, source, NativeResult(error=unavailable[source])
                        continue
                    page = context.new_page()
                    try:
                        result = COLLECTORS[source](page, keyword, start, end)
                    finally:
                        page.close()
                    if source == WEIBO and result.error.startswith("微博登录"):
                        unavailable[source] = result.error
                    yield keyword, source, result
            finally:
                if owned:
                    context.close()
    except BrowserError:
        logger.warning("站内检索浏览器启动或关闭失败")
        raise
