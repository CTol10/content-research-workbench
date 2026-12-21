"""登录态浏览器采集：复用用户登录会话抓取帖子页，替代无登录态的 MCP 浏览器。

通道优先级：
1. CDP 连接本地 Chrome（SOURCE_SEARCH_CDP_URL）—— 真实指纹 + 完整登录态；
2. 无头启动登录态 profile（cookies/_browser_profile，Chrome 未运行时 profile 未锁定）；
都失败时返回 None，由调用方回退到 MCP / 公开网页采集。

浏览器实例在进程内缓存复用（CDP 连接或无头 profile 各保留一个），避免逐页冷启动。
"""

import logging
import re
import threading
from urllib.parse import urlsplit

import config
from scrapers.public_web import extract_html

logger = logging.getLogger(__name__)
LOGIN_PATH = re.compile(r"/(?:login-required|login|signin)(?:/|$)", re.I)
LOGIN_TEXT = re.compile(r"登录后[才可方能]*(?:查看|阅读|访问)(?:全部)?(?:评论|内容|全文)")
_lock = threading.Lock()
_state = {"playwright": None, "browser": None}


def _acquire_browser(playwright):
    """Reuse a cached browser; prefer CDP Chrome, fall back to the headless profile."""
    if _state["browser"] is not None:
        return _state["browser"]
    cdp_url = getattr(config, "SOURCE_SEARCH_CDP_URL", "")
    if cdp_url:
        try:
            browser = playwright.chromium.connect_over_cdp(cdp_url)
            context = browser.contexts[0] if browser.contexts else None
            if context is not None:
                _state["browser"] = context
                logger.info("采集复用本地 Chrome（CDP）")
                return context
        except Exception as error:
            logger.info("采集连接本地 Chrome 失败 (%s)，尝试无头登录态 profile", type(error).__name__)
    browser = playwright.chromium.launch_persistent_context(
        str(config.COOKIE_DIR / "_browser_profile"),
        channel="chrome",
        headless=True,
        locale="zh-CN",
        timezone_id="Asia/Shanghai",
        user_agent=config.HEADLESS_UA,
        args=["--disable-blink-features=AutomationControlled"],
    )
    _state["browser"] = browser
    logger.info("采集复用无头登录态 profile")
    return browser


def _reset():
    browser, _state["browser"] = _state["browser"], None
    if browser is not None:
        try:
            browser.close()
        except Exception:
            logger.debug("Browser close failed", exc_info=True)


def fetch_page(url, *, timeout_ms=25000, settle_ms=2000):
    """Fetch a post page with the logged-in browser. Raises on navigation errors."""
    with _lock:
        if _state["playwright"] is None:
            from playwright.sync_api import sync_playwright

            _state["playwright"] = sync_playwright().start()
        playwright = _state["playwright"]
        page = None
        try:
            context = _acquire_browser(playwright)
            page = context.new_page()
            page.goto(url, wait_until="domcontentloaded", timeout=timeout_ms)
            page.wait_for_timeout(settle_ms)
            resolved = page.url
            html = page.content()
            if LOGIN_PATH.search(urlsplit(resolved).path):
                return {"login_required": True}
            result = extract_html(html)
            if LOGIN_TEXT.search(html):
                return {"login_required": True}
            if not result["post_content"] and not result["comments"]:
                raise ValueError("浏览器页面中未识别到正文或评论")
            return {
                **result,
                "resolved_url": resolved,
                "comment_warning": "已提取当前可见评论，完整性未确认"
                if result["comments"]
                else "浏览器页面中未识别到评论",
            }
        except Exception:
            _reset()  # 会话可能已失效（如用户关闭 Chrome），下次调用重建
            raise
        finally:
            if page is not None:
                try:
                    page.close()
                except Exception:
                    logger.debug("忽略非致命异常", exc_info=True)
