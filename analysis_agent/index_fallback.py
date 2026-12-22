"""百度 site: 搜索兜底：定位陌生网站与站内检索失败平台的真实文章链接。

替代外部搜索 API（DeepSeek 索引）。三级通道：
1. scrapling ScraplingBrowser（MCP 真浏览器）—— 项目已内化的采集通道；
2. 本地 Chrome（CDP，SOURCE_SEARCH_CDP_URL）—— 真实指纹 + 登录态，百度风控最松；
3. 无头复用登录态 profile（Chrome 未运行时的最后手段，UA 需去 HeadlessChrome 标记）。

百度对自动化指纹敏感：实测纯 HTTP 与 MCP 浏览器均会被安全验证页拦截，
被风控的查询自动落入后续通道重试。解析百度结果页的 mu 属性（原始目标链接）。
"""

import asyncio
import logging
import random
from urllib.parse import quote, urlsplit

from playwright.async_api import async_playwright

from scrapers.browser_mcp import browser_server

logger = logging.getLogger(__name__)
BAIDU_SEARCH = "https://www.baidu.com/s"
RESULTS_PER_QUERY = 20
REQUEST_DELAY = (2.0, 4.0)
BLOCKED_MARKERS = ("seccaptcha", "wappass.baidu.com", "安全验证", "百度安全验证")

_EXTRACT_JS = """
() => Array.from(document.querySelectorAll('[mu]')).map(d => ({
    mu: d.getAttribute('mu') || '',
    title: (d.querySelector('h3') ? d.querySelector('h3').innerText : '').trim(),
    text: (d.innerText || '').replace(/\\n/g, ' ').slice(0, 400),
}))
"""


def _filter(items, domain):
    seen = set()
    out = []
    for item in items:
        url = (item.get("url") or "").strip()
        if not url.startswith(("http://", "https://")):
            continue
        try:
            host = urlsplit(url).hostname or ""
        except ValueError:
            continue
        if host != domain and not host.endswith("." + domain):
            continue
        if url in seen:
            continue
        seen.add(url)
        out.append({"url": url, "title": item.get("title") or "", "snippet": item.get("snippet") or ""})
    return out


def _parse_results(html, domain):
    """Extract real result URLs from a Baidu SERP via the mu attribute."""
    from scrapling.parser import Selector

    dom = Selector(html)
    items = []
    for block in dom.css("[mu]"):
        title_el = block.css("h3")
        text = block.get_all_text(strip=True) if hasattr(block, "get_all_text") else ""
        items.append(
            {
                "url": (block.attrib.get("mu") or "").strip(),
                "title": (title_el[0].get_all_text(strip=True) if title_el else "")[:500],
                "snippet": text[:600],
            }
        )
    return _filter(items, domain)


async def _search_mcp(pairs, results, pending):
    async with browser_server() as browser:
        async with browser.open(headless=True) as session:
            for keyword, domain in list(pairs):
                query = f"site:{domain} {keyword}"
                url = f"{BAIDU_SEARCH}?wd={quote(query)}&rn={RESULTS_PER_QUERY}"
                blocked = True
                try:
                    response = await browser.navigate(url, session)
                    html = "".join(response["content"])[:2_000_000]
                    if any(marker in html for marker in BLOCKED_MARKERS):
                        logger.warning("百度兜底触发风控 (%s / %s)，转交本地 Chrome 重试", keyword, domain)
                    else:
                        blocked = False
                        for item in _parse_results(html, domain):
                            item["keyword"] = keyword
                            results.setdefault(item["url"], item)
                except Exception as error:
                    logger.warning("百度兜底 scrapling 请求失败 (%s / %s): %s", keyword, domain, type(error).__name__)
                if blocked:
                    pending.append((keyword, domain))
                await asyncio.sleep(random.uniform(*REQUEST_DELAY))


async def _run_pairs(context, pairs, results, label):
    """Run the pending keyword × domain pairs on one browser context."""
    for keyword, domain in pairs:
        query = f"site:{domain} {keyword}"
        page = await context.new_page()
        try:
            await page.goto(
                f"{BAIDU_SEARCH}?wd={quote(query)}&rn={RESULTS_PER_QUERY}", wait_until="domcontentloaded", timeout=25000
            )
            await page.wait_for_timeout(2500)
            html = await page.content()
            if any(marker in html for marker in BLOCKED_MARKERS):
                logger.warning("百度兜底仍触发风控 (%s 通道 %s / %s)", label, keyword, domain)
            else:
                for item in _filter(await page.evaluate(_EXTRACT_JS), domain):
                    item["keyword"] = keyword
                    results.setdefault(item["url"], item)
        except Exception as error:
            logger.warning("百度兜底请求失败 (%s 通道 %s / %s): %s", label, keyword, domain, type(error).__name__)
        finally:
            await page.close()
        await asyncio.sleep(random.uniform(*REQUEST_DELAY))


async def _search_cdp(pairs, results):
    import config

    cdp_url = getattr(config, "SOURCE_SEARCH_CDP_URL", "")
    if not cdp_url:
        logger.warning("百度兜底需要本地 Chrome（SOURCE_SEARCH_CDP_URL）重试风控查询，当前未配置")
        return
    async with async_playwright() as pw:
        browser = await pw.chromium.connect_over_cdp(cdp_url)
        try:
            context = browser.contexts[0] if browser.contexts else None
            if context is None:
                logger.warning("本地 Chrome 无可用上下文，兜底重试跳过")
                return
            await _run_pairs(context, pairs, results, "本地 Chrome")
        finally:
            pass  # CDP 连接只断开，绝不关闭用户浏览器


async def _search_headless(pairs, results):
    """Last resort: headless launch of the logged-in profile (no Chrome running)."""
    import config
    from analysis_agent.native_search import HEADLESS_UA
    from scrapers.browser_env import select_browser_channel

    channel = select_browser_channel()
    channel_options = {"channel": channel} if channel else {}
    async with async_playwright() as pw:
        context = await pw.chromium.launch_persistent_context(
            str(config.COOKIE_DIR / "_browser_profile"),
            headless=True,
            locale="zh-CN",
            timezone_id="Asia/Shanghai",
            user_agent=HEADLESS_UA,
            args=["--disable-blink-features=AutomationControlled"],
            **channel_options,
        )
        try:
            await _run_pairs(context, pairs, results, "无头登录态")
        finally:
            await context.close()


async def _search_async(pairs, results):
    pending = list(pairs)
    try:
        await _search_mcp(pending, results, pending)
    except Exception as error:
        logger.warning("百度兜底 scrapling 通道不可用 (%s)", type(error).__name__)
    if pending:
        try:
            await _search_cdp(pending, results)
        except Exception as error:
            logger.warning("百度兜底本地 Chrome 通道不可用 (%s)", type(error).__name__)
    if pending:
        try:
            await _search_headless(pending, results)
        except Exception as error:
            logger.warning("百度兜底无头登录态通道不可用 (%s)", type(error).__name__)


def search_index(keywords, domains, *, progress=lambda _completed: None):
    """Run one Baidu ``site:domain`` search per keyword × domain pair.

    Returns [{"url", "title", "snippet", "keyword"}] deduplicated by URL.
    Failures degrade to an empty list — callers treat this as "no index
    results" rather than a fatal error.
    """
    pairs = [(keyword, domain) for keyword in keywords for domain in domains]
    if not pairs:
        return []
    results = {}
    try:
        asyncio.run(_search_async(pairs, results))
    except Exception as error:
        logger.warning("百度兜底未完成 (%s)", type(error).__name__)
    return list(results.values())
