"""Excel input/output, platform display names and error message mapping."""

import logging
from datetime import datetime
from pathlib import Path

logger = logging.getLogger("scraper")

_PLATFORM_DISPLAY = {
    "public_web": "通用网页",
    "douyin": "抖音",
    "xiaohongshu": "小红书",
    "weibo": "微博",
    "toutiao": "今日头条",
    "wechat": "微信公众号",
    "wechat_channels": "微信视频号",
    "bilibili": "哔哩哔哩",
}

ERROR_MESSAGES = {
    "no_comments": "该视频暂无评论",
    "note_unavailable": "笔记不可用（可能已被删除或设为私密）",
    "note_anti_crawl": "笔记触发反爬机制（已自动重试）",
    "login_required": "需要重新登录（Cookie 已过期）",
    "network_error": "网络连接失败，请检查网络后重试",
    "page_timeout": "页面加载超时，可能网络较慢或平台繁忙",
    "unknown": "未知错误",
}


def read_input_excel(filepath, *, allow_public_web=False) -> list[dict]:
    """Read input Excel and return rows with valid URLs and supported platforms."""
    import config
    from scrapers import match_platform

    if not hasattr(filepath, "read") and not Path(filepath).exists():
        print(f"\n[错误] 找不到输入文件: {filepath}")
        print("请检查文件路径是否正确，或者使用 --input 指定文件路径")
        return []

    try:
        import openpyxl

        wb = openpyxl.load_workbook(filepath, read_only=True)
    except Exception as e:
        print(f"\n[错误] 无法打开 Excel 文件: {e}")
        print("请确认文件是 .xlsx 格式，且没有被其他程序占用")
        return []

    # Prefer "原始底表" sheet if it exists (matches expected column layout)
    if "原始底表" in wb.sheetnames:
        ws = wb["原始底表"]
    else:
        ws = wb.active
    rows = []
    skipped_urls = []
    last_column = 1 + max(config.COL_URL, config.COL_SERIAL, config.COL_TITLE, config.COL_SOURCE, config.COL_AUTHOR)
    for row in ws.iter_rows(min_row=2, max_col=last_column, values_only=True):
        url = row[config.COL_URL]
        if not url or not isinstance(url, str) or not url.startswith("http"):
            continue
        platform_key = match_platform(url)
        if platform_key is None and allow_public_web:
            from analysis_agent.project import supported_url

            if supported_url(url):
                platform_key = "public_web"
        if platform_key is None:
            domain = str(url).split("/")[2] if len(str(url).split("/")) > 2 else str(url)[:60]
            skipped_urls.append(domain)
            continue
        rows.append(
            {
                "serial": row[config.COL_SERIAL],
                "title": str(row[config.COL_TITLE] or ""),
                "source": str(row[config.COL_SOURCE] or ""),
                "author": str(row[config.COL_AUTHOR] or ""),
                "url": url,
                "platform_key": platform_key,
            }
        )
    wb.close()

    if skipped_urls:
        from collections import Counter

        url_counts = Counter(skipped_urls)
        print(f"\n[提示] 跳过 {len(skipped_urls)} 条不支持的链接（域名不在 PLATFORM_PATTERNS 中）：")
        for domain, count in url_counts.most_common():
            print(f"  {domain}: {count} 条")

    if not rows:
        print("\n[警告] Excel 中没有找到支持的链接")
        print("支持的平台: 抖音(douyin), 小红书(xiaohongshu), 微博(weibo), 今日头条(toutiao)")
        print("请确认 Excel 第3列(C列)包含有效链接")

    return rows


def init_output_workbook(input_file: str | Path):
    import openpyxl

    wb = openpyxl.Workbook()
    src_wb = openpyxl.load_workbook(input_file)
    src_ws = src_wb["原始底表"] if "原始底表" in src_wb.sheetnames else src_wb.active
    ws1 = wb.active
    ws1.title = "原始底表"
    for row in src_ws.iter_rows(values_only=True):
        ws1.append(list(row))
    src_wb.close()

    ws2 = wb.create_sheet("评论+标签+情感")
    ws2.append(["序号", "情感偏向", "标签", "是否与其他酒店比较", "内容", "平台"])

    ws3 = wb.create_sheet("正文内容+标签+情感")
    ws3.append(["序号", "标题", "平台", "内容摘要", "情感偏向", "标签", "是否与其他酒店比较", "原文/评论链接"])
    return wb


def write_summary_report(output_dir: Path, results: list[dict]):
    import openpyxl

    filepath = output_dir / f"scrape_report_{datetime.now():%Y%m%d}.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["序号", "平台", "标题", "URL", "状态", "评论数", "错误信息"])
    for idx, r in enumerate(results, start=1):
        ws.append(
            [
                idx,
                r.get("platform", ""),
                r.get("title", ""),
                r.get("url", ""),
                r.get("status", ""),
                r.get("comment_count", 0),
                r.get("error", ""),
            ]
        )
        for cell in ws[ws.max_row]:
            if cell.data_type == "f":
                cell.data_type = "s"
    wb.save(filepath)
    logger.info(f"汇总报告已保存: {filepath}")


def classify_error(error_str: str) -> str:
    """Map raw error to user-friendly Chinese message."""
    lower = error_str.lower()
    if "暂无评论" in error_str:
        return ERROR_MESSAGES["no_comments"]
    if "笔记不可用" in error_str or "noteunavailable" in lower:
        return ERROR_MESSAGES["note_unavailable"]
    if "反爬" in error_str:
        return ERROR_MESSAGES["note_anti_crawl"]
    if "login" in lower or "cookie" in lower:
        return ERROR_MESSAGES["login_required"]
    if "timeout" in lower or "timed out" in lower:
        return ERROR_MESSAGES["page_timeout"]
    if "connection" in lower or "connect" in lower:
        return ERROR_MESSAGES["network_error"]
    return error_str
