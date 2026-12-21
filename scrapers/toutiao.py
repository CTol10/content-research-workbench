"""Toutiao comment scraper using the adaptive DOM strategy."""

import asyncio
import logging
import re
from urllib.parse import urlparse

from playwright.async_api import Error as PlaywrightError

import config
from scrapers.adaptive_dom import AdaptiveDOM
from scrapers.base import BaseScraper

logger = logging.getLogger(__name__)

_ROW = ".ttp-comment-item"
_PANEL = f".ttp-drawer .body:not(.ttp-drawer .body .body):not({_ROW} *)"
_EMPTY = re.compile(r"^(?:暂无评论|还没有评论|还没有人评论|暂无任何评论)(?:[，,]\s*发表第一条评论抢沙发)?[。！!]?$")
_ENTRY = re.compile(r"^(?:(?:打开|查看)?评论(?:面板|区)?(?:\s*[（(]?[\d.,]+\s*万?[）)]?)?|[\d.,]+\s*万?\s*条?评论)$")
_REPLY = re.compile(r"^(?:查看全部\s*\d+\s*条回复|查看更多回复)$")
_MORE = re.compile(r"^(?:查看更多评论|加载更多评论)$")
_MORE_BUTTONS = ".load-more-btn:visible, button:visible, [role=button]:visible"
_KNOWN_ENTRIES = (
    "button.video-action-button.comment",
    '[aria-label*="打开评论面板"]',
    ".detail-interaction-comment",
)
_GENERIC_ENTRIES = (
    '[aria-label*="评论"]',
    '[class*="comment-btn"]',
)


class ToutiaoScraper(BaseScraper):
    platform_name = "toutiao"
    CDP_PORT = 9236

    def _get_login_url(self) -> str:
        return "https://www.toutiao.com"

    async def scrape(self, url: str) -> dict:
        """Scrape comments from a Toutiao article/video URL.

        Returns a flat list of (nickname, comment_text) tuples.
        """
        context = await self.new_context()
        page = await context.new_page()

        try:
            page.on("dialog", lambda d: asyncio.ensure_future(d.dismiss()))
            self._setup_video_capture(page)
            await self._install_media_pause_guard(page)
            await page.goto(url, timeout=30000, wait_until="domcontentloaded")
            await self._pause_video(page)
            await asyncio.sleep(3)

            await self._check_video_element(page)
            await self._try_extract_video_from_dom(page)

            # Extract post content
            post_content = await self._extract_post_content(page)

            layout = "video" if urlparse(page.url).path.startswith("/video/") else "article"
            adaptive = AdaptiveDOM(config.OUTPUT_DIR / "dom_anchors.sqlite", f"toutiao.{layout}.v1")
            panel, anchors, recovered = await self._open_comment_panel(page, adaptive)
            inline = False
            if panel is None:
                wrapper = page.locator(".ttp-comment-block .ttp-comment-wrapper:visible")
                if await wrapper.count() == 1 and await self._has_comment_panel_content(wrapper):
                    panel = wrapper
                    inline = True
            if panel is not None:
                if not inline:
                    await self._load_all_comments(panel)
                await self._expand_all_replies(panel, inline=inline)

            scope = panel or page
            comments, unreadable = await self._extract_all_comments(scope)
            warning = ""
            empty_confirmed = not comments and panel is not None and await self._has_empty_state(panel)
            if await self._has_unfinished_comments(scope):
                warning = "评论面板仍有可见的加载或展开入口，请检查漏抓"
            elif unreadable:
                warning = f"有 {unreadable} 个评论节点未能提取正文"
            elif (
                inline
                and (expected := await self._inline_comment_count(panel)) is not None
                and len(comments) < expected
            ):
                warning = f"页面显示 {expected} 条评论，已提取 {len(comments)} 条，请检查漏抓"
            elif not panel and await page.locator(".ttp-drawer:visible").count():
                warning = "评论抽屉已打开，但无法确认评论面板，请检查页面结构"
            elif not comments and not empty_confirmed:
                warning = "未提取到评论，也未确认评论区为空，请检查页面结构或登录状态"

            if warning:
                logger.warning("[toutiao] %s", warning)
            elif comments:
                await adaptive.remember(page, anchors, leaf_selector=_ROW)
            logger.info(f"[toutiao] Total comments extracted: {len(comments)}")

            # Debug screenshot
            debug_dir = config.OUTPUT_DIR / "debug"
            debug_dir.mkdir(parents=True, exist_ok=True)
            parsed_url = urlparse(url)
            serial = parsed_url.path.rstrip("/").split("/")[-1] or "toutiao"
            serial = config.sanitize_filename(serial, max_len=40)
            await page.screenshot(path=str(debug_dir / f"toutiao_{serial}_final.png"), full_page=False)

            return {
                "post_content": post_content,
                "comments": comments,
                "video_url": self._get_primary_video_url(),
                "audio_url": self._get_primary_audio_url(),
                "comment_warning": warning,
                "comments_confirmed_empty": empty_confirmed and not warning,
                "comments_recovered": recovered and not warning,
            }

        except Exception as e:
            logger.error(f"[toutiao] Failed to scrape {url}: {e}")
            raise
        finally:
            await page.close()

    # ── Core scraping logic ──────────────────────────────────────────

    async def _find_comment_panel(self, page, adaptive):
        panel = page.locator(f"{_PANEL}:visible")
        if await panel.count() == 1 and await self._has_comment_panel_content(panel):
            return panel, False
        # Comment bodies also use .body, and are not candidates for the panel.
        panel = await adaptive.locate(page, "panel", leaf_selector=_ROW)
        if panel and await self._has_comment_panel_content(panel):
            logger.info("[toutiao] Scrapling relocated the comment panel")
            return panel, True
        return None, False

    async def _open_comment_panel(self, page, adaptive):
        panel, recovered = await self._find_comment_panel(page, adaptive)
        if panel:
            return panel, {} if recovered else {"panel": _PANEL}, recovered

        async def open_panel(button):
            if await button.count() != 1 or not await button.is_visible():
                return None, False
            try:
                await button.click(timeout=2000)
            except PlaywrightError:
                return None, False
            evidence = page.locator(f"{_ROW}:visible, .load-more-btn:visible").or_(page.get_by_text(_EMPTY))
            ready = page.locator(f"{_PANEL}:visible").filter(has=evidence)
            try:
                await ready.first.wait_for(timeout=2000)
            except PlaywrightError:
                logger.debug("等待评论面板就绪超时，继续按选择器查找", exc_info=True)
            return await self._find_comment_panel(page, adaptive)

        for selector in (*_KNOWN_ENTRIES, *_GENERIC_ENTRIES):
            button = page.locator(f"{selector}:visible")
            if not await self._is_comment_entry(button, known=selector in _KNOWN_ENTRIES):
                continue
            panel, recovered = await open_panel(button)
            if panel:
                return panel, {} if recovered else {"panel": _PANEL, "entry": selector}, recovered

        button = await adaptive.locate(page, "entry", leaf_selector=_ROW)
        if button and await self._is_comment_entry(button):
            panel, panel_recovered = await open_panel(button)
            if panel:
                logger.info("[toutiao] Scrapling relocated the comment panel button")
                return panel, {} if panel_recovered else {"panel": _PANEL}, True
        logger.warning("[toutiao] Could not confirm the comment panel")
        return None, {}, False

    @staticmethod
    async def _is_comment_entry(button, *, known=False):
        if await button.count() != 1:
            return False
        try:
            labels = await button.evaluate(
                """node => [node.getAttribute('aria-label'),
                node.getAttribute('title'), node.innerText]""",
                timeout=1000,
            )
        except PlaywrightError:
            return False
        labels = [label.strip() for label in labels if label and label.strip()]
        if any(_ENTRY.fullmatch(label) for label in labels):
            return True
        # Known selectors also cover icon-only buttons with an optional count.
        return known and all(re.fullmatch(r"[\d.,]+\s*万?", label) for label in labels)

    async def _has_comment_panel_content(self, panel):
        return (
            await panel.locator(f"{_ROW}:visible").count()
            or await self._has_empty_state(panel)
            or await self._has_unfinished_comments(panel)
        )

    @staticmethod
    async def _has_empty_state(panel):
        matches = panel.get_by_text(_EMPTY)
        for match in await matches.all():
            if await match.is_visible() and not await match.evaluate(
                "(node, row) => !!node.closest(row)", _ROW, timeout=1000
            ):
                return True
        return False

    @staticmethod
    async def _has_unfinished_comments(panel):
        buttons = panel.locator(f"{_MORE_BUTTONS}, .check-more-reply:visible")
        return (
            await panel.locator(".load-more-btn:visible").count()
            or await buttons.filter(has_text=_REPLY).count()
            or await buttons.filter(has_text=_MORE).count()
        )

    @staticmethod
    async def _inline_comment_count(panel):
        heading = panel.locator(":scope > .title")
        if await heading.count() != 1:
            return None
        match = re.fullmatch(r"评论\s*([0-9]+)", (await heading.inner_text(timeout=1500)).strip())
        return int(match.group(1)) if match else None

    async def _extract_post_content(self, page) -> str:
        """Extract the article body when available, with title or video info as fallback."""
        content = await page.evaluate(r"""
            () => {
                const normalize = (text) => text
                    .replace(/\u00a0/g, ' ')
                    .replace(/[ \t\f\v]+/g, ' ')
                    .replace(/ *\n+ */g, '\n')
                    .trim();

                const article = document.querySelector(
                    'article.tt-article-content, .article-content article'
                );
                const body = article && normalize(article.innerText || '');
                if (body) return body;

                // Fall back to the headline if the full article body is unavailable.
                const h1 = document.querySelector('h1');
                if (h1) {
                    let text = normalize(h1.textContent || '');
                    // Strip leading "展开" button text
                    if (text.startsWith('展开')) text = text.substring(2).trim();
                    if (text.length >= 2) return text;
                }

                // Fallback: video info area
                const info = document.querySelector('.video-info-detail, [class*="video-info"], [class*="article-title"]');
                if (info) {
                    const rect = info.getBoundingClientRect();
                    if (rect.width > 0 && rect.height > 0) {
                        let text = normalize(info.textContent || '');
                        if (text.startsWith('展开')) text = text.substring(2).trim();
                        // Strip trailing noise: play count, date
                        text = text.replace(/播放\s*[\d.]+万?/g, '').replace(/发布于\s*[\d-]+\s*[\d:]+/g, '').trim();
                        if (text.length >= 2) return text;
                    }
                }

                return '';
            }
        """)
        if not content:
            logger.info("[toutiao] No post content found, using [无正文]")
            return "[无正文]"
        return content

    async def _pause_video(self, page):
        """Pause video playback by clicking the pause button."""
        media_state = await self._pause_all_media(page)
        if media_state.get("count", 0) <= 0:
            return
        if media_state.get("playing", 0) <= 0:
            logger.info("[toutiao] Media pause guard stopped autoplay")
            return

        # Click the pause button: button.xg-icon-pause
        try:
            pause_btn = page.locator("button.xg-icon-pause").first
            if await pause_btn.count() > 0 and await pause_btn.is_visible():
                await pause_btn.click()
                logger.info("[toutiao] Clicked pause button")
                await asyncio.sleep(0.5)
                await self._pause_all_media(page)
                return
        except Exception:
            logger.debug("[toutiao] 暂停按钮点击失败", exc_info=True)

        # Fallback: try to click on the video element center
        video_info = media_state.get("target")

        if video_info and not video_info.get("paused"):
            await page.mouse.click(video_info["x"], video_info["y"])
            logger.info(f"[toutiao] Clicked video at ({video_info['x']}, {video_info['y']}) to pause")
            await asyncio.sleep(0.5)
            await self._pause_all_media(page)

    async def _load_all_comments(self, panel, max_clicks=100):
        """Click 'load-more-btn' repeatedly to load all top-level comments."""
        stuck_count = 0
        for i in range(max_clicks):
            # Find and click load-more button within the dialog
            clicked = await panel.evaluate(
                """
                body => {
                    const btn = body.querySelector('.load-more-btn');
                    if (!btn) return false;
                    const rect = btn.getBoundingClientRect();
                    if (rect.width <= 0 || rect.height <= 0) return false;
                    // Only scroll into view if button is outside visible area
                    if (rect.top < -100 || rect.top >= window.innerHeight + 100) {
                        btn.scrollIntoView({ block: 'center' });
                    }
                    btn.click();
                    // Also scroll body to bottom to trigger lazy loading
                    body.scrollTop = body.scrollHeight;
                    return true;
                }
            """,
                timeout=2000,
            )
            if not clicked:
                stuck_count += 1
                if stuck_count >= 5:
                    logger.info(f"[toutiao] All top-level comments loaded after {i} clicks")
                    break
            else:
                stuck_count = 0
            logger.info(f"[toutiao] Clicked load-more ({i + 1})")
            await asyncio.sleep(1.5)

    async def _scroll_to_load_all(self, page, max_scrolls=50):
        """Scroll within the comment dialog body to load all comments."""
        stuck_count = 0
        for i in range(max_scrolls):
            # Scroll incrementally inside .body within .ttp-drawer
            scrolled = await page.evaluate("""
                () => {
                    const body = document.querySelector('.ttp-drawer .body');
                    if (!body) return false;
                    const before = body.scrollTop;
                    body.scrollTop += 500;
                    return body.scrollTop > before + 10;
                }
            """)
            if not scrolled:
                stuck_count += 1
                if stuck_count >= 3:
                    break
            else:
                stuck_count = 0

            await asyncio.sleep(0.8)

            # Check if all loaded
            all_loaded = await page.evaluate("""
                () => {
                    const body = document.querySelector('.ttp-drawer .body');
                    if (!body) return true;
                    const btn = body.querySelector('.load-more-btn');
                    if (btn && btn.offsetParent !== null) return false;
                    return body.innerText.includes('已加载全部') ||
                           body.innerText.includes('没有更多');
                }
            """)
            if all_loaded:
                logger.info("[toutiao] All comments loaded")
                break

            logger.debug(f"[toutiao] Scroll {i + 1}/{max_scrolls}")

    async def _expand_all_replies(self, panel, *, inline=False):
        """Click all expand buttons to show more comments and replies.

        Handles three button types in the Toutiao comment drawer:
        - "查看全部 x 条回复" — expand reply thread
        - "查看更多回复" — load more replies in a thread
        - "查看更多评论" — load more top-level comments

        Scrolls within .ttp-drawer .body only, never the main page.
        """
        total_clicked = 0
        max_rounds = 200
        stuck_count = 0

        for _ in range(max_rounds):
            if inline:
                buttons = panel.locator(".check-more-reply:visible, button:visible, [role=button]:visible")
                button = (
                    buttons.filter(has_text=_REPLY)
                    .or_(buttons.filter(has_text=_MORE))
                    .or_(panel.locator(".load-more-btn:visible"))
                    .first
                )
                if await button.count():
                    count_before = await panel.locator(f"{_ROW}:visible").count()
                    try:
                        await button.click(timeout=2000)
                    except PlaywrightError:
                        break
                    await asyncio.sleep(1)
                    count_after = await panel.locator(f"{_ROW}:visible").count()
                    stuck_count = 0 if count_after > count_before else stuck_count + 1
                    if stuck_count >= 3:
                        break
                    continue
                # Inline lists load more top-level comments near the end of the page.
                rows = panel.locator(f"{_ROW}:visible")
                before = await rows.count()
                if before == 0 or await self._inline_comment_count(panel) == before:
                    break
                try:
                    await rows.last.scroll_into_view_if_needed(timeout=2000)
                except PlaywrightError:
                    break
                await asyncio.sleep(1)
                stuck_count = 0 if await rows.count() > before else stuck_count + 1
                if stuck_count >= 3:
                    break
                continue
            # Try to click reply expand buttons first, then load-more for top-level comments
            clicked = await panel.evaluate(
                """
                body => {
                    // 1. Click "查看全部 X 条回复" or "查看更多回复"
                    const expandableTexts = ['查看更多回复'];
                    const checkMoreBtns = body.querySelectorAll('.check-more-reply');
                    for (const btn of checkMoreBtns) {
                        const text = (btn.innerText || '').trim();
                        const isExpandable =
                            (text.includes('查看全部') && text.includes('回复')) ||
                            expandableTexts.includes(text);
                        if (!isExpandable) continue;
                        if (btn.dataset._expanded) continue;
                        const rect = btn.getBoundingClientRect();
                        if (rect.width <= 0 || rect.height <= 0) continue;
                        if (rect.top < -100 || rect.top >= window.innerHeight + 100) {
                            btn.scrollIntoView({ block: 'center' });
                        }
                        btn.dataset._expanded = '1';
                        btn.click();
                        return 'reply';
                    }

                    // 2. Click "查看更多评论" to load more top-level comments
                    const loadMore = body.querySelector('.load-more-btn');
                    if (loadMore) {
                        const text = (loadMore.innerText || '').trim();
                        if (text.includes('查看更多评论') && !loadMore.dataset._expanded) {
                            const rect = loadMore.getBoundingClientRect();
                            if (rect.width > 0 && rect.height > 0) {
                                loadMore.dataset._expanded = '1';
                                loadMore.click();
                                return 'loadmore';
                            }
                        }
                    }

                    return false;
                }
            """,
                timeout=2000,
            )

            if clicked:
                total_clicked += 1
                stuck_count = 0
                await asyncio.sleep(1)
                continue

            # No more buttons found — try scrolling to reveal more
            scrolled = await panel.evaluate(
                """
                body => {
                    const before = body.scrollTop;
                    body.scrollTop += 500;
                    return body.scrollTop > before + 10;
                }
            """,
                timeout=2000,
            )
            if not scrolled:
                stuck_count += 1
                if stuck_count >= 3:
                    break
            else:
                stuck_count = 0
            await asyncio.sleep(1.5)

        if total_clicked > 0:
            logger.info(f"[toutiao] Expanded {total_clicked} sections")

    async def _extract_all_comments(self, scope) -> tuple[list[tuple[str, str]], int]:
        """Extract comments in the panel, or from the article's inline comments."""
        rows = scope.locator(f"{_ROW}:visible")
        items = await rows.evaluate_all("""
            commentItems => {
                const results = [];

                for (const item of commentItems) {
                    const nickEl = item.querySelector('.user-name .name') ||
                                   item.querySelector('.name') ||
                                   item.querySelector('[class*="nickname"]');
                    const contentEl = item.querySelector('.body .content') ||
                                      item.querySelector('.content') ||
                                      item.querySelector('[class*="content"]');

                    const nickname = nickEl ? (nickEl.textContent || '').trim() : '';
                    let content = contentEl ? (contentEl.textContent || '').trim() : '';

                    // Handle image-only comments
                    if (!content && contentEl) {
                        const images = contentEl.querySelectorAll('img');
                        if (images.length > 0) {
                            content = '[图片]';
                        }
                    }
                    if (!content) {
                        const images = item.querySelectorAll('img');
                        const nonAvatar = Array.from(images).filter(img => {
                            const parent = img.closest('[class*="avatar"], [class*="user-name"]');
                            return !parent && (img.width > 20 || img.height > 20);
                        });
                        if (nonAvatar.length > 0) {
                            content = '[图片]';
                        }
                    }
                    // Handle emoji-only comments (<i class="emoji"> tags)
                    if (!content && contentEl) {
                        const emojis = contentEl.querySelectorAll('i.emoji, i[class*="emoji"]');
                        if (emojis.length > 0) {
                            content = '[表情]';
                        }
                    }

                    // Find parent comment for reply items (nested inside parent .ttp-comment-item)
                    let parentRef = '';
                    const parentItem = item.parentElement?.closest('.ttp-comment-item');
                    if (parentItem) {
                        const pNickEl = parentItem.querySelector('.user-name .name, .name, [class*="nickname"]');
                        const pNick = pNickEl ? (pNickEl.textContent || '').trim() : '';
                        const pContentEl = parentItem.querySelector('.body .content, .content');
                        const pContent = pContentEl ? (pContentEl.textContent || '').trim() : '';
                        if (pNick || pContent) {
                            parentRef = pNick + ':' + pContent.substring(0, 30);
                        }
                    }

                    results.push({ nickname, content, parentRef });
                }

                return results;
            }
        """)

        all_comments = []
        seen = set()
        unreadable = 0
        for item in items:
            if not item["content"]:
                unreadable += 1
                continue
            key = item["nickname"] + "::" + item["content"][:50]
            if item.get("parentRef"):
                key += "@@" + item["parentRef"]
            if key not in seen:
                seen.add(key)
                all_comments.append((item["nickname"], item["content"]))
        return all_comments, unreadable
