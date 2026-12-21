"""底表获取子代理：把任务草稿转成检索参数，或在信息不足时生成询问项。

主流程（prompt → 草稿）结束后调用 plan()：
- 草稿已含关键词 + 来源 + 日期范围 → ready=True，直接给出检索参数；
- 缺日期范围或来源 → ready=False 并返回 questions，由界面询问用户确认
  （human-in-the-loop），确认后带 overrides 重新规划。
产出的检索参数交给 workbench 的底表批次执行，结果（原始底表）交回主任务采集。
"""

import logging
from datetime import date, timedelta

from analysis_agent.native_search import BILIBILI, DOMAIN_NATIVE_SOURCES, DOUYIN, TOUTIAO, WEIBO, XIAOHONGSHU
from analysis_agent.source_search import CATALOG

logger = logging.getLogger(__name__)

# 任务平台键 → 底表检索平台名（须与 CATALOG 一致）。
PLATFORM_NAMES = {
    "douyin": DOUYIN,
    "xiaohongshu": XIAOHONGSHU,
    "wechat": "微信",
    "wechat_channels": "微信视频号",
    "toutiao": TOUTIAO,
    "weibo": WEIBO,
    "bilibili": BILIBILI,
}
FRESHNESS_DAYS = {"pd": 1, "pw": 7, "pm": 30, "py": 365}
NATIVE_DEFAULT = [WEIBO, DOUYIN, XIAOHONGSHU, TOUTIAO, BILIBILI]
# 询问来源时的精选项：原生站内检索平台 + 常用补充（完整清单仍在手动底表检索里）。
SUGGESTED_SOURCES = [*NATIVE_DEFAULT, "懂车帝", "微信", "微信视频号", "搜狐号", "网易号"]


def _domain_source(domain):
    """Reverse-lookup a CATALOG source name for a domain; None when unknown."""
    best = None
    for name, scopes in CATALOG.items():
        for scope in scopes:
            host = scope.partition("/")[0]
            if host and (domain == host or domain.endswith("." + host)):
                if best is None or len(scope) > len(best[1]):
                    best = (name, scope)
    return best[0] if best else None


def _bounds(freshness, today):
    if not freshness:
        return None
    if "to" in freshness:
        try:
            start, end = (date.fromisoformat(value) for value in freshness.split("to"))
        except ValueError:
            return None
        return start.isoformat(), end.isoformat()
    days = FRESHNESS_DAYS.get(freshness)
    if days is None:
        return None
    return (today - timedelta(days=days)).isoformat(), today.isoformat()


def plan(project, *, today=None):
    """Evaluate a draft and return search parameters plus any open questions."""
    today = today or date.today()
    keywords = list(dict.fromkeys(str(item).strip() for item in (project.get("queries") or []) if str(item).strip()))
    platforms = []
    extra_domains = []
    for key in project.get("search_platforms") or []:
        name = PLATFORM_NAMES.get(key)
        if name and name not in platforms:
            platforms.append(name)
    for domain in project.get("search_domains") or []:
        domain = str(domain).strip().lower()
        if not domain:
            continue
        name = _domain_source(domain)
        if name and name not in platforms:
            platforms.append(name)
        elif not name:
            extra_domains.append(domain)
    bounds = _bounds(str(project.get("search_freshness") or "").strip(), today)
    questions = []
    if not keywords:
        questions.append({"field": "keywords", "message": "草稿没有生成可用的搜索词，请补充检索关键词。"})
    if not platforms and not extra_domains:
        questions.append(
            {
                "field": "sources",
                "message": "草稿未指定要检索的平台来源，请确认检索范围。",
                "options": SUGGESTED_SOURCES,
                "default": NATIVE_DEFAULT,
            }
        )
    if bounds is None:
        questions.append(
            {
                "field": "dates",
                "message": "草稿未指定检索的时间范围，请确认起止日期。",
                "default_start": (today - timedelta(days=30)).isoformat(),
                "default_end": today.isoformat(),
            }
        )
    return {
        "ready": not questions,
        "keywords": keywords,
        "platforms": platforms or NATIVE_DEFAULT,
        "extra_domains": extra_domains,
        "start": bounds[0] if bounds else (today - timedelta(days=30)).isoformat(),
        "end": bounds[1] if bounds else today.isoformat(),
        "questions": questions,
        "domain_notes": sorted(DOMAIN_NATIVE_SOURCES),
    }
