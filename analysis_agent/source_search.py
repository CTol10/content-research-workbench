"""Find dated public posts and write the workbook consumed by collection."""

import json
import re
from datetime import date, datetime, time
from html import unescape
from io import BytesIO
from pathlib import Path
from urllib.parse import urlsplit

from openpyxl import Workbook
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.utils import get_column_letter
from playwright.sync_api import Error as BrowserError

from analysis_agent.index_fallback import search_index
from analysis_agent.native_search import (
    BEIJING,
    INDEX_SUPPLEMENTS,
    NATIVE_SOURCES,
    NETEASE,
    SOHU,
    search_native,
    short_date_time,
)
from analysis_agent.project import supported_url
from analysis_agent.settings import post_key
from scrapers import match_platform, valid_post_url

CATALOG = json.loads(Path(__file__).with_name("source_catalog.json").read_text(encoding="utf-8"))
DESKTOP_PLATFORMS = {"wechat", "wechat_channels"}
RAW_COLUMNS = (
    "序号",
    "标题/微博内容",
    "评论内容",
    "原文/评论链接",
    "来源网站",
    "日期",
    "媒体类型",
    "原文作者",
    "信息属性",
    "摘要",
    "IP属地",
    "定位",
    "账号注册地",
    "备案地",
    "最后发文地",
    "信源地域",
    "精准地域",
    "信源级别",
    "用户类型",
    "媒体信息",
    "涉及行业",
    "相似文章数",
    "原发/转发",
    "账号类型",
    "涉及词",
    "转发/评论作者",
    "转发数",
    "评论数",
    "点赞数",
    "粉丝数",
    "自媒体账号",
    "行业一级",
    "行业二级",
)


def query_domains(platforms):
    return list(
        dict.fromkeys(
            scope.partition("/")[0]
            for name in platforms
            if name not in NATIVE_SOURCES or name in INDEX_SUPPLEMENTS
            for scope in CATALOG[name]
        )
    )


def query_count(keywords, platforms):
    return len(keywords) * (len(query_domains(platforms)) + len(set(platforms).intersection(NATIVE_SOURCES)))


def result_key(url, source):
    path = urlsplit(url).path.rstrip("/")
    if source == SOHU and (match := re.fullmatch(r"/a/(\d+)_\d+", path)):
        return f"sohu.com/a/{match[1]}"
    if source == NETEASE and (match := re.fullmatch(r"/(?:dy/)?article/([A-Z0-9]+)\.html", path)):
        return f"163.com/dy/article/{match[1]}"
    return post_key(url)


def source_for(url, provider_name, selected):
    parts = urlsplit(url)
    host = parts.hostname
    matches = {}
    for name, scopes in CATALOG.items():
        for scope in scopes:
            domain, _, path = scope.partition("/")
            if (host == domain or host.endswith("." + domain)) and (
                not path or parts.path == "/" + path or parts.path.startswith("/" + path + "/")
            ):
                matches[name] = max(matches.get(name, 0), len(scope))
    if not matches:
        return None
    if host in {"weibo.com", "www.weibo.com"} and parts.path.startswith("/ttarticle/"):
        return "微博头条" if "微博头条" in selected else None
    if host in {"weibo.com", "www.weibo.com"}:
        matches.pop("微博头条", None)
    if host == "toutiao.com" or host.endswith(".toutiao.com"):
        if parts.path.startswith(("/w/", "/microapp/")):
            return "今日头条微头条" if "今日头条微头条" in selected else None
        if parts.path.startswith("/article/"):
            return "今日头条" if "今日头条" in selected else None
    if provider_name in matches:
        return provider_name if provider_name in selected else None
    strongest = [name for name, specificity in matches.items() if specificity == max(matches.values())]
    if not selected.intersection(strongest):
        return None
    return strongest[0] if len(strongest) == 1 else host


def clean_text(value, limit):
    if not isinstance(value, str):
        return ""
    text = unescape(re.sub(r"</?(?:b|em|strong|mark)(?:\s[^>]*)?>", "", value, flags=re.IGNORECASE))
    return ILLEGAL_CHARACTERS_RE.sub("", text).strip()[:limit]


def published_time(value):
    if not isinstance(value, str):
        return None
    try:
        if len(value) == 10:
            return datetime.combine(date.fromisoformat(value), datetime.min.time(), BEIJING)
        timestamp = datetime.fromisoformat(value)
        return timestamp.astimezone(BEIJING) if timestamp.tzinfo else None
    except (ValueError, OverflowError):
        return None


def search_posts(
    keywords,
    platforms,
    start,
    end,
    limit,
    *,
    extra_domains=(),
    native=search_native,
    index=search_index,
    progress=lambda _: None,
):
    catalog_domains = query_domains(platforms)
    domains = catalog_domains + [host for host in extra_domains if host not in catalog_domains]
    extra_set = set(extra_domains)
    selected = set(platforms).difference(NATIVE_SOURCES) | set(platforms).intersection(INDEX_SUPPLEMENTS)
    native_queries = [(keyword, source) for source in NATIVE_SOURCES if source in platforms for keyword in keywords]
    rows = {}
    failed_domains = set()
    undated = set()
    index_error = ""
    native_reports = []
    completed = 0
    mid = datetime.combine(start + (end - start) // 2, time.min, BEIJING)

    def retain(item, keyword, source, published, title, summary):
        key = result_key(item["url"], source)
        row = rows.setdefault(
            key,
            {
                "url": item["url"],
                "source": source,
                "title": title or "(无标题)",
                "summary": summary,
                "published": published.isoformat(timespec="seconds"),
                "keywords": [],
                "desktop_required": match_platform(item["url"]) in DESKTOP_PLATFORMS,
            },
        )
        if keyword not in row["keywords"]:
            row["keywords"].append(keyword)
        if "author" in item:
            row["author"] = clean_text(item["author"], 160)
        if isinstance(item.get("engagement"), dict):
            row["engagement"] = {
                field: value
                for field, value in item["engagement"].items()
                if field in {"转发数", "评论数", "点赞数"}
                and (
                    (type(value) is int and value >= 0)
                    or (isinstance(value, str) and re.fullmatch(r"[0-9]+(?:\.[0-9]+)?[万亿]?", value))
                )
            }

    native_completed = set()
    try:
        for keyword, source, result in native(native_queries, start, end):
            matched_dates = []
            observed_dates = []
            for item in result.posts:
                published = published_time(item.get("date"))
                title = clean_text(item.get("title"), 500)
                summary = clean_text(item.get("summary"), 2000)
                if not published or not supported_url(item.get("url")):
                    continue
                observed_dates.append(published.date().isoformat())
                if not start <= published.date() <= end or keyword.casefold() not in f"{title}\n{summary}".casefold():
                    continue
                retain(item, keyword, source, published, title, summary)
                matched_dates.append(published.date().isoformat())
            native_reports.append(
                {
                    "source": source,
                    "keyword": keyword,
                    "pages": result.pages,
                    "matched": len(matched_dates),
                    "oldest": min(matched_dates, default=None),
                    "undated": result.undated,
                    "oldest_observed": min(observed_dates, default=None),
                    "limited": result.limited,
                    "error": result.error,
                }
            )
            native_completed.add((keyword, source))
            completed += 1
            progress(completed)
    except BrowserError:
        for keyword, source in native_queries:
            if (keyword, source) in native_completed:
                continue
            native_reports.append(
                {
                    "source": source,
                    "keyword": keyword,
                    "pages": 0,
                    "matched": 0,
                    "error": "站内检索浏览器无法启动或会话已关闭",
                }
            )
            completed += 1
            progress(completed)

    # 百度 site: 兜底（复用 ScraplingBrowser 真浏览器）：有站内搜索的域名在原生
    # 检索成功后不再走兜底（对这类平台用搜索引擎索引毫无意义）；其余目录域名
    # 与站内检索失败的平台域名仍用兜底补充。
    succeeded = {report["source"] for report in native_reports if not report["error"]}
    native_hosts = {host.partition("/")[0] for source in succeeded for host in CATALOG.get(source, [])}
    fallback_domains = [host for host in domains if host not in native_hosts]
    for report in native_reports:
        if report["error"] and report["source"] in CATALOG:
            host = CATALOG[report["source"]][0].partition("/")[0]
            if host and host not in fallback_domains:
                fallback_domains.append(host)
    # 失败平台的域名进入兜底后，行归属需要该平台在 selected 里才不会被丢弃。
    selected |= {report["source"] for report in native_reports if report["error"]}

    indexed_successes = 0
    if fallback_domains:
        base = completed
        domain_slots = len(keywords) * len(domains)
        # Progress only accounts for the catalog domain slots; the extra domains
        # compensate for failed native lookups whose slots were already counted.
        fallback_items = index(
            keywords, fallback_domains, progress=lambda done: progress(base + min(done, domain_slots))
        )
        completed = base + domain_slots
        progress(completed)
        indexed_successes = 1 if fallback_items else 0
        for item in fallback_items:
            url = item.get("url")
            if not isinstance(url, str) or len(url) > 8192 or not supported_url(url) or not valid_post_url(url):
                continue
            keyword = item.get("keyword") or ""
            title = clean_text(item.get("title"), 500)
            summary = clean_text(item.get("snippet"), 2000)
            if not title and not summary:
                continue
            source = source_for(url, urlsplit(url).hostname or "", selected) or (
                urlsplit(url).hostname if urlsplit(url).hostname in extra_set else None
            )
            if not source:
                continue
            # Baidu results carry no reliable timestamp; parse visible text and
            # otherwise fall back to the midpoint so the entry survives.
            published = short_date_time(f"{title}\n{summary}", start, end) or mid
            if not start <= published.date() <= end:
                continue
            retain({"url": url}, keyword, source, published, title or "(无标题)", summary)

    ordered = sorted(rows.values(), key=lambda row: (row["published"], row["url"]), reverse=True)
    index_error = index_error or (
        "公开网页兜底未完成任何查询，请稍后重试" if fallback_domains and not indexed_successes else ""
    )
    any_success = indexed_successes or any(not report["error"] for report in native_reports)
    error = "" if ordered or any_success else index_error or "站内检索未完成，请查看各来源的状态"
    return {
        "rows": [dict(row, id=index) for index, row in enumerate(ordered[:limit], 1)],
        "matched": len(ordered),
        "undated": len(undated.difference(rows)),
        "failed_domains": sorted(failed_domains),
        "failed_requests": 0,
        "capped_requests": 0,
        "completed": completed,
        "native_reports": native_reports,
        "index_error": index_error,
        "error": error,
    }


def workbook_bytes(rows):
    workbook = Workbook()
    result = workbook.active
    result.title = "搜索结果"
    inputs = workbook.create_sheet("原始底表")
    result.append(RAW_COLUMNS)
    inputs.append(["序号", "标题", "原文链接", "来源网站", "平台", "日期", "作者"])
    for index, row in enumerate(rows, 1):
        values = {
            "序号": index,
            "标题/微博内容": row["title"],
            "原文/评论链接": row["url"],
            "来源网站": row["source"],
            "日期": row["published"].replace("T", " ")[:19],
            "摘要": row["summary"],
            "涉及词": "、".join(row["keywords"]),
            "原文作者": row.get("author"),
            **row.get("engagement", {}),
        }
        result.append([values.get(column) for column in RAW_COLUMNS])
        inputs.append(
            [
                index,
                row["title"],
                row["url"],
                row["source"],
                match_platform(row["url"]),
                values["日期"],
                values["原文作者"],
            ]
        )
        for sheet in (result, inputs):
            for cell in sheet[sheet.max_row]:
                if isinstance(cell.value, str):
                    cell.data_type = "s"
    for sheet, widths in ((result, [8, 48, 24, 48, 20, 23, 12, 18, 12, 64]), (inputs, [8, 48, 48, 20, 18, 23, 18])):
        sheet.freeze_panes = "A2"
        sheet.auto_filter.ref = sheet.dimensions
        for column, width in enumerate(widths, 1):
            sheet.column_dimensions[get_column_letter(column)].width = width
    buffer = BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()
