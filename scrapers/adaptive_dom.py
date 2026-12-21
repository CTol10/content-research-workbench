"""Relocate individual DOM anchors in the existing Playwright page."""

import asyncio
import logging
import sqlite3
from pathlib import Path
from urllib.parse import urlsplit

from playwright.async_api import Error as PlaywrightError
from playwright.async_api import Locator, Page

logger = logging.getLogger(__name__)


class AdaptiveDOM:
    def __init__(self, database: Path, layout: str):
        self.database = database
        self.layout = layout

    def _selector(self, html: str, url: str):
        from scrapling.parser import Selector

        self.database.parent.mkdir(parents=True, exist_ok=True)
        # Reuse the same storage connection across posts on this host.
        parsed = urlsplit(url)
        origin = f"{parsed.scheme}://{parsed.netloc}"
        return Selector(
            html,
            adaptive=True,
            url=origin,
            storage_args={"storage_file": str(self.database), "url": origin},
        )

    def _remember(self, html: str, url: str, anchors: dict[str, str]):
        dom = self._selector(html, url)
        for name, selector in anchors.items():
            matches = dom.css(selector)
            if len(matches) == 1:
                dom.save(matches[0], f"{self.layout}.{name}")

    @staticmethod
    async def _snapshot(page: Page, leaf_selector: str) -> str:
        if not leaf_selector:
            return await page.content()
        return await page.evaluate(
            """selector => {
            const root = document.documentElement.cloneNode(true);
            for (const leaf of root.querySelectorAll(selector)) leaf.replaceChildren();
            return root.outerHTML;
        }""",
            leaf_selector,
        )

    async def remember(self, page: Page, anchors: dict[str, str], *, leaf_selector: str = ""):
        if not anchors:
            return
        try:
            html = await self._snapshot(page, leaf_selector)
            await asyncio.to_thread(self._remember, html, page.url, anchors)
        except (ImportError, OSError, sqlite3.Error, PlaywrightError, ValueError) as error:
            logger.warning("Could not save %s DOM anchors: %s", self.layout, error)

    def _relocate(self, html: str, url: str, name: str):
        dom = self._selector(html, url)
        saved = dom.retrieve(f"{self.layout}.{name}")
        if not saved:
            return None
        matches = dom.relocate(saved, percentage=60, selector_type=True)
        if len(matches) != 1:
            return None
        node = matches[0]
        attributes = ("class", "id", "role", "aria-label", "title")
        return node.generate_full_css_selector, [node.tag, *(node.attrib.get(key) for key in attributes)]

    async def locate(self, page: Page, name: str, *, leaf_selector: str = "") -> Locator | None:
        if not self.database.is_file():
            return None
        try:
            html = await self._snapshot(page, leaf_selector)
            match = await asyncio.to_thread(self._relocate, html, page.url, name)
            if match is None:
                return None
            selector, signature = match
            candidate = page.locator(selector)
            if await candidate.count() != 1 or not await candidate.is_visible():
                return None
            live_signature = await candidate.evaluate(
                """node => [node.localName, ...
                ['class', 'id', 'role', 'aria-label', 'title'].map(key => node.getAttribute(key))]""",
                timeout=1000,
            )
            return candidate if live_signature == signature else None
        except (ImportError, OSError, sqlite3.Error, PlaywrightError, ValueError) as error:
            logger.warning("Could not relocate %s.%s: %s", self.layout, name, error)
            return None
