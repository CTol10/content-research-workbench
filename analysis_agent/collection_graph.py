"""Discover sources, collect open web pages, and checkpoint login handoffs."""

import asyncio
import logging
import os
from contextlib import AsyncExitStack
from typing import TypedDict
from urllib.parse import urlsplit
from uuid import uuid4

from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt

from analysis_agent.project import SEARCH_PLATFORMS
from analysis_agent.settings import encode
from scrapers import logged_browser, match_platform
from scrapers.browser_mcp import browser_server
from scrapers.public_web import PublicWebScraper

logger = logging.getLogger(__name__)


def _login_wait_timeout() -> float:
    raw = os.environ.get("RESEARCH_LOGIN_TIMEOUT_SECONDS", "300").strip()
    try:
        return max(1.0, float(raw))
    except ValueError:
        return 300.0


LOGIN_WAIT_TIMEOUT = _login_wait_timeout()


class CollectionState(TypedDict, total=False):
    project: dict
    search: bool
    search_error: str
    pending: list[str]
    pages: dict
    login_url: str


def write_json(path, payload):
    temporary = path.with_suffix(".tmp")
    temporary.write_text(encode(payload), encoding="utf-8")
    temporary.replace(path)


async def prepare_collection(directory, project, options, *, discover, open_server=browser_server):
    login_request = directory / "login-request.json"
    login_window = directory / "login-window.json"
    login_signal = directory / "login-continue"
    login_window.unlink(missing_ok=True)
    login_signal.unlink(missing_ok=True)
    configuration = {"configurable": {"thread_id": "collection"}}
    async with (
        AsyncSqliteSaver.from_conn_string(str(directory / "collection-graph.sqlite")) as saver,
        AsyncExitStack() as stack,
    ):
        browser = None
        visible_session = None
        visible_host = None
        resume_login = False

        async def search_posts(state: CollectionState):
            project = state["project"]
            if state["search"] and not project["sources"]:
                defaults = [] if project.get("search_domains") else SEARCH_PLATFORMS
                platforms = [
                    key for key in project.get("search_platforms", defaults) if key not in {"wechat", "wechat_channels"}
                ]
                if not platforms and not project.get("search_domains"):
                    return {"search_error": "所选微信平台需使用桌面客户端采集。"}
                try:
                    discovered = await asyncio.to_thread(
                        discover,
                        {
                            **project,
                            "search_platforms": platforms,
                            "queries": project["queries"] or [project["goal"][:200]],
                        },
                    )
                except ValueError as error:
                    return {"search_error": str(error)}
                if not discovered["sources"]:
                    return {"search_error": "未找到通过相关性筛选的帖子。可调整搜索词、平台或时间范围后重新开始。"}
                project = {**project, "sources": discovered["sources"]}

                write_json(directory / "project.json", project)
            pending = [
                item["url"]
                for item in project["sources"]
                if not match_platform(item["url"]) and urlsplit(item["url"]).scheme in {"http", "https"}
            ]
            return {"project": project, "pending": pending}

        async def scrape_page(state: CollectionState):
            url, *remaining = state["pending"]
            result = None
            browser_error = ""
            if urlsplit(url).scheme == "https":
                # 优先用登录态浏览器（CDP Chrome / 无头登录 profile）：
                # 懂车帝等平台的帖子页对未登录会话强制跳登录页，MCP 浏览器没有登录态必然撞墙。
                try:
                    result = await asyncio.wait_for(asyncio.to_thread(logged_browser.fetch_page, url), 90)
                except TimeoutError:
                    logger.warning("登录态浏览器采集超时 (%s)，回退 MCP", url[:80])
                except Exception as error:
                    logger.warning("登录态浏览器采集失败 (%s): %s", type(error).__name__, str(error)[:120])
                if result is None or result.get("login_required"):
                    # 登录态浏览器也拿不到时回退 MCP（硬超时防挂死）。
                    try:
                        if browser is None:
                            raise ValueError("Scrapling MCP 未启动")
                        client = browser
                        if visible_session and urlsplit(url).hostname == visible_host:
                            result = await asyncio.wait_for(client.fetch(url, visible_session), 120)
                        else:
                            async with client.open(headless=True) as session:
                                result = await asyncio.wait_for(client.fetch(url, session), 120)
                    except TimeoutError:
                        logger.warning("MCP 采集超时 (%s)", url[:80])
                        browser_error = "Scrapling MCP 采集超时"
                        result = None
                    except Exception as error:
                        logger.warning("MCP 采集失败 (%s): %s", type(error).__name__, error)
                        browser_error = (
                            str(error) if isinstance(error, ValueError) else "Scrapling MCP 无法完成网页采集"
                        )
                        result = None

            if result and result.get("login_required"):
                return {"login_url": url}
            if result is None:
                try:
                    result = await PublicWebScraper().scrape(url)
                except Exception as error:
                    if "页面要求登录" in str(error) and urlsplit(url).scheme == "https":
                        return {"login_url": url}
                    result = {"error": "；".join(filter(None, (browser_error, str(error))))}
            return {"pages": {**state["pages"], url: result}, "pending": remaining, "login_url": ""}

        def human_login(state: CollectionState):
            url = state["login_url"]
            decision = interrupt({"url": url, "message": "网站要求登录，请在专用浏览器完成登录后继续。"})
            if decision == "continue":
                return {"login_url": ""}
            return {
                "login_url": "",
                "pending": state["pending"][1:],
                "pages": {**state["pages"], url: {"error": "未登录，已跳过此来源"}},
            }

        def next_page(state):
            return "scrape_page" if state["pending"] and not state["search_error"] else END

        graph = StateGraph(CollectionState)
        graph.add_node("search_posts", search_posts)
        graph.add_node("scrape_page", scrape_page)
        graph.add_node("human_login", human_login)
        graph.add_edge(START, "search_posts")
        graph.add_conditional_edges("search_posts", next_page, ["scrape_page", END])
        graph.add_conditional_edges(
            "scrape_page",
            lambda state: "human_login" if state["login_url"] else next_page(state),
            ["human_login", "scrape_page", END],
        )
        graph.add_conditional_edges("human_login", next_page, ["scrape_page", END])
        compiled = graph.compile(checkpointer=saver)
        configuration["recursion_limit"] = 310
        snapshot = await compiled.aget_state(configuration)
        if (
            options.get("login_action") == "open"
            or project.get("search_domains")
            or any(
                not match_platform(item["url"]) and urlsplit(item["url"]).scheme == "https"
                for item in project["sources"]
            )
        ):
            try:
                browser = await stack.enter_async_context(open_server())
            except Exception as error:
                logger.warning("MCP 启动失败 (%s): %s", type(error).__name__, error)
        if snapshot.interrupts:
            request = snapshot.interrupts[0].value
            write_json(login_request, request)
            action = options.get("login_action")
            if action not in {"open", "skip"}:
                return {"login": request}
            if action == "open":
                try:
                    if browser is None:
                        raise ValueError("Scrapling MCP 未启动")
                    client = browser
                    visible_session = await stack.enter_async_context(client.open(headless=False))
                    visible_host = urlsplit(request["url"]).hostname
                    write_json(login_window, {"token": uuid4().hex})
                    try:
                        await client.navigate(request["url"], visible_session, css_selector="title")
                    except Exception as error:
                        logger.warning("登录页面首次导航未完成 (%s): %s", type(error).__name__, error)
                    timeout = float(options.get("login_timeout", LOGIN_WAIT_TIMEOUT))
                    deadline = asyncio.get_running_loop().time() + max(0.0, timeout)
                    while not login_signal.exists():
                        if asyncio.get_running_loop().time() >= deadline:
                            return {"login": {**request, "message": "等待登录超时，请重新打开登录窗口。"}}
                        await asyncio.sleep(0.5)
                    if login_signal.read_text(encoding="utf-8") == "cancel":
                        return {"login": request}
                    resume_login = True
                except Exception as error:
                    logger.warning("人工登录窗口未完成 (%s): %s", type(error).__name__, error)
                    return {"login": {**request, "message": "未能保持登录窗口打开，请重新打开登录窗口。"}}
                finally:
                    if not resume_login:
                        login_window.unlink(missing_ok=True)
                        login_signal.unlink(missing_ok=True)
            initial = Command(resume="continue" if action == "open" else "skip")
        else:
            login_request.unlink(missing_ok=True)
            initial = {
                "project": project,
                "search": options.get("discover_sources", False),
                "pending": [],
                "pages": {},
                "login_url": "",
                "search_error": "",
            }

        try:
            result = await compiled.ainvoke(initial, configuration)
            if result.get("__interrupt__"):
                request = result["__interrupt__"][0].value
                write_json(login_request, request)
                return {"login": request}
            login_request.unlink(missing_ok=True)
            return result
        finally:
            login_window.unlink(missing_ok=True)
            login_signal.unlink(missing_ok=True)


class CollectedPages:
    def __init__(self, pages):
        self.pages = pages

    async def start(self, *, headless=True):
        """No browser lifecycle is needed for pre-collected pages."""

    async def stop(self):
        """No browser lifecycle is needed for pre-collected pages."""

    async def scrape(self, url):
        result = self.pages[url]
        if result.get("error"):
            raise ValueError(result["error"])
        return result
