"""Call Scrapling's local MCP browser with public HTTPS network access."""

import asyncio
import ipaddress
import json
import re
import shutil
import socket
import sys
from contextlib import asynccontextmanager
from urllib.parse import urlsplit

from scrapers.public_web import extract_html, public_domain


async def https_tunnel(reader, writer):
    remote = None
    try:
        header = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 5)
        match = re.fullmatch(rb"CONNECT ([a-zA-Z0-9.-]+):443 HTTP/1\.[01]", header.split(b"\r\n")[0])
        host = match[1].decode("ascii").lower() if match else ""
        if not public_domain(host):
            raise ValueError
        addresses = await asyncio.wait_for(
            asyncio.get_running_loop().getaddrinfo(host, 443, family=socket.AF_INET, type=socket.SOCK_STREAM), 5
        )
        ips = [ipaddress.ip_address(address[4][0]) for address in addresses]
        if not ips or any(not ip.is_global or ip.is_multicast or ip.is_reserved for ip in ips):
            raise ValueError
        remote_reader, remote = await asyncio.wait_for(asyncio.open_connection(str(ips[0]), 443), 8)
        writer.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
        await writer.drain()

        async def relay(source, destination):
            while chunk := await source.read(65536):
                destination.write(chunk)
                await destination.drain()

        traffic = [asyncio.create_task(relay(reader, remote)), asyncio.create_task(relay(remote_reader, writer))]
        try:
            await asyncio.wait(traffic, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for task in traffic:
                task.cancel()
            await asyncio.gather(*traffic, return_exceptions=True)
    except (OSError, ValueError, TimeoutError, asyncio.IncompleteReadError, asyncio.LimitOverrunError):
        if remote is None:
            writer.write(b"HTTP/1.1 403 Forbidden\r\nConnection: close\r\n\r\n")
            await writer.drain()
    finally:
        if remote is not None:
            remote.close()
        writer.close()


@asynccontextmanager
async def browser_server():
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    command = shutil.which("scrapling-mcp")
    if command:
        args = []
    elif not getattr(sys, "frozen", False):
        command, args = sys.executable, ["-c", "from scrapling.cli import main; main()", "mcp"]
    else:
        raise ValueError("请安装 Scrapling MCP 并将 scrapling-mcp 加入 PATH")
    proxy = await asyncio.start_server(https_tunnel, "127.0.0.1", 0, limit=8192)
    async with proxy, stdio_client(StdioServerParameters(command=command, args=args)) as streams:
        async with ClientSession(*streams) as session:
            await asyncio.wait_for(session.initialize(), 20)
            yield ScraplingBrowser(session, proxy.sockets[0].getsockname()[1])


class ScraplingBrowser:
    def __init__(self, session, proxy_port):
        self.session = session
        self.proxy = f"http://127.0.0.1:{proxy_port}"

    async def call(self, name, **arguments):
        response = await self.session.call_tool(name, arguments, read_timeout_seconds=40)
        if response.is_error:
            raise ValueError("Scrapling MCP 浏览器操作失败，请检查浏览器安装及目标网页")
        if response.structured_content is not None:
            return response.structured_content
        return json.loads(response.content[0].text)

    @asynccontextmanager
    async def open(self, *, headless):
        import config

        executable = config._load_api_key("SCRAPLING_BROWSER_PATH")
        setup = {"executable_path": executable} if executable else {}
        entry = await self.call(
            "browser_open",
            headless=headless,
            locale="zh-CN",
            block_webrtc=True,
            proxy=self.proxy,
            additional_args={
                "proxy": {"server": self.proxy, "bypass": "<-loopback>"},
                "ignore_https_errors": False,
                "service_workers": "block",
            },
            **setup,
        )
        session_id = entry["session_id"]
        try:
            yield session_id
        finally:
            await self.session.call_tool("close_session", {"session_id": session_id}, read_timeout_seconds=10)

    async def navigate(self, url, session_id, **options):
        return await self.call(
            "browser_fetch",
            url=url,
            session_id=session_id,
            extraction_type="html",
            main_content_only=False,
            google_search=False,
            timeout=18000,
            wait=1500,
            **options,
        )

    async def fetch(self, url, session_id):
        response = await self.navigate(url, session_id)
        resolved_url = response["url"]
        html = "".join(response["content"])[:2_000_000]
        if response["status"] == 401 or re.search(
            r"/(?:login-required|login|signin)(?:/|$)", urlsplit(resolved_url).path, re.I
        ):
            return {"login_required": True}
        if response["status"] >= 400:
            raise ValueError(f"网页访问失败（HTTP {response['status']}）")
        result = extract_html(html)
        if re.search(r"登录后[才可方能]*(?:查看|阅读|访问)(?:全部)?(?:评论|内容|全文)", html):
            return {"login_required": True}
        if not result["post_content"] and not result["comments"]:
            raise ValueError("浏览器页面中未识别到正文或评论")
        return {
            **result,
            "resolved_url": resolved_url,
            "comment_warning": "已提取当前可见评论，完整性未确认" if result["comments"] else "浏览器页面中未识别到评论",
        }
