"""Read public HTML without executing page scripts or forwarding credentials."""

import asyncio
import re
import ssl
from time import monotonic
from urllib.parse import urljoin

import urllib3

from scrapers.url_safety import public_domain, validate_public_url

__all__ = ["PublicWebScraper", "extract_html", "fetch_html", "public_domain"]


def fetch_html(url):
    for _ in range(4):
        parts, addresses = validate_public_url(url)
        host = parts.hostname
        port = 443 if parts.scheme == "https" else 80
        address = addresses[0]
        if parts.scheme == "https":
            pool = urllib3.HTTPSConnectionPool(
                address, port, assert_hostname=host, server_hostname=host, ssl_context=ssl.create_default_context()
            )
        else:
            pool = urllib3.HTTPConnectionPool(address, port)
        target = parts.path or "/"
        if parts.query:
            target += "?" + parts.query
        try:
            with pool.urlopen(
                "GET",
                target,
                headers={"Host": host, "Accept": "text/html", "Accept-Encoding": "identity"},
                redirect=False,
                retries=False,
                timeout=urllib3.Timeout(connect=5, read=8),
                preload_content=False,
            ) as response:
                if response.status in {301, 302, 303, 307, 308}:
                    location = response.headers.get("Location")
                    if location:
                        next_url = urljoin(url, location)
                        if re.search(r"/(?:login|signin)(?:[/?]|$)", next_url, re.I):
                            raise ValueError("页面要求登录，请人工核对原页")
                        url = next_url
                        continue
                if response.status in {401, 403}:
                    raise ValueError(f"网页拒绝访问（HTTP {response.status}），请人工核对是否需要登录")
                if response.status != 200 or "text/html" not in response.headers.get("Content-Type", "").lower():
                    raise ValueError(f"未取得公开 HTML 页面（HTTP {response.status}）")
                if response.headers.get("Content-Encoding", "identity").lower() != "identity":
                    raise ValueError("网页返回了不支持的内容编码")
                deadline = monotonic() + 12
                html = bytearray()
                while chunk := response.read1(65536, decode_content=False):
                    html.extend(chunk)
                    if len(html) > 2_000_000:
                        raise ValueError("网页超过通用采集大小上限")
                    if monotonic() > deadline:
                        raise ValueError("公开网页读取超时")
                return url, bytes(html)
        finally:
            pool.close()
    raise ValueError("网页重定向次数过多")


def extract_html(html):
    from scrapling.parser import Selector

    dom = Selector(html)

    def visible_text(node):
        return " ".join(
            node.get_all_text(
                ignore_tags=("script", "style", "noscript", "template", "nav", "footer"), strip=True
            ).split()
        )

    articles = dom.css('[itemprop="articleBody"]') or dom.css("article") or dom.css("main")
    title = dom.css("h1") or dom.css("title")
    comments = {}
    for node in dom.css(
        '[itemprop="comment"] [itemprop="text"], [itemtype$="/Comment"] [itemprop="text"], '
        "[data-comment-id] .comment-text"
    ):
        value = visible_text(node)[:3000]
        if value:
            comments.setdefault(value, None)
        if len(comments) == 200:
            break
    return {
        "title": visible_text(title[0])[:500] if title else "",
        "post_content": visible_text(articles[0])[:12000] if articles else "",
        "comments": [("", value) for value in comments],
        "comment_warning": "仅采集公开 HTML，评论完整性未确认"
        if comments
        else "公开 HTML 中未识别到评论，可能需要登录或页面动态加载",
    }


class PublicWebScraper:
    async def start(self, *, headless=True):
        """No browser lifecycle is needed for static HTML requests."""

    async def stop(self):
        """No browser lifecycle is needed for static HTML requests."""

    async def scrape(self, url):
        resolved_url, html = await asyncio.to_thread(fetch_html, url)
        result = extract_html(html)
        if not result["post_content"] and not result["comments"]:
            raise ValueError("未识别到公开正文或评论，请人工核对原页")
        return {**result, "resolved_url": resolved_url}
