import asyncio

import pytest
from playwright.async_api import async_playwright

import config
from scrapers.toutiao import ToutiaoScraper


def comment(nickname, content, replies=""):
    return f"""
        <article class="ttp-comment-item">
            <div class="user-name"><span class="name">{nickname}</span></div>
            <div class="body"><p class="content">{content}</p></div>
            {replies}
        </article>
    """


def document(button_class, panel_class, content, before="", after=""):
    return f"""
        <meta charset="utf-8">
        <h1>Example article</h1>
        {before}
        <button class="{button_class}" onclick="document.getElementById('drawer').hidden = false">评论</button>
        <aside id="drawer" class="ttp-drawer" hidden>
            <div class="{panel_class}">{content}</div>
        </aside>
        {after}
    """


@pytest.mark.parametrize("change", ["entry", "panel", "both", "wrong_entry"])
def test_recovers_comment_panel_and_preserves_replies(tmp_path, monkeypatch, change):
    monkeypatch.setattr(config, "OUTPUT_DIR", tmp_path)
    first = comment(
        "A",
        "Top level",
        """
        <button class="check-more-reply" onclick="this.nextElementSibling.hidden = false; this.remove()">
            查看全部 1 条回复
        </button>
        <div hidden>"""
        + comment("B", "Reply")
        + "</div>",
    )
    second = comment("C", "Another top level")
    content = (
        first
        + """
        <button class="load-more-btn" onclick="this.nextElementSibling.hidden = false; this.remove()">
            查看更多评论
        </button>
        <div hidden>"""
        + second
        + "</div>"
    )

    async def run():
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch()
            context = await browser.new_context()
            normal = document("detail-interaction-comment", "body", content)
            await context.route("**/baseline", lambda route: route.fulfill(body=normal, content_type="text/html"))
            scraper = ToutiaoScraper()

            async def new_context():
                return context

            monkeypatch.setattr(scraper, "new_context", new_context)
            expected = [("A", "Top level"), ("B", "Reply"), ("C", "Another top level")]
            baseline = await scraper.scrape("https://www.toutiao.com/baseline")
            assert baseline["comments"] == expected
            assert not baseline["comment_warning"]
            assert not baseline["comments_recovered"]

            entry = "discussion-entry" if change != "panel" else "detail-interaction-comment"
            panel = "discussion-panel" if change in {"both", "panel"} else "body"
            distractor = '<button class="detail-interaction-comment">设置</button>' if change == "wrong_entry" else ""
            changed = document(entry, panel, content, after=distractor + comment("D", "Outside the panel"))
            await context.route("**/changed", lambda route: route.fulfill(body=changed, content_type="text/html"))
            result = await scraper.scrape("https://www.toutiao.com/changed")
            assert result["comments"] == expected
            assert result["comments_recovered"]
            assert not result["comment_warning"]
            await browser.close()

    # Keep browser operations real while avoiding the production polling delays.
    original_sleep = asyncio.sleep

    async def fast_sleep(delay):
        await original_sleep(min(delay, 0.01))

    monkeypatch.setattr("scrapers.toutiao.asyncio.sleep", fast_sleep)
    asyncio.run(run())


@pytest.mark.parametrize(
    ("content", "count", "warning"),
    [
        ("<p>暂无评论</p>", 0, False),
        ("<p>请先登录后发表评论</p><p>暂无评论，发表第一条评论抢沙发</p>", 0, False),
        ("<p>未知页面结构</p>", 0, True),
        (comment("A", "Comment") + "<button>查看更多回复</button>", 1, True),
        (comment("A", "Comment") + comment("B", ""), 1, True),
    ],
)
def test_distinguishes_confirmed_empty_and_incomplete(tmp_path, monkeypatch, content, count, warning):
    monkeypatch.setattr(config, "OUTPUT_DIR", tmp_path)

    async def run():
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch()
            context = await browser.new_context()
            html = document("detail-interaction-comment", "body", content)
            await context.route("**/*", lambda route: route.fulfill(body=html, content_type="text/html"))
            scraper = ToutiaoScraper()

            async def new_context():
                return context

            monkeypatch.setattr(scraper, "new_context", new_context)
            result = await scraper.scrape("https://www.toutiao.com/example")
            assert len(result["comments"]) == count
            assert bool(result["comment_warning"]) == warning
            assert result["comments_confirmed_empty"] == (count == 0 and not warning)
            assert not result["comments_recovered"]
            assert not (tmp_path / "dom_anchors.sqlite").exists()
            await browser.close()

    original_sleep = asyncio.sleep

    async def fast_sleep(delay):
        await original_sleep(min(delay, 0.01))

    monkeypatch.setattr("scrapers.toutiao.asyncio.sleep", fast_sleep)
    asyncio.run(run())


def test_toutiao_context_uses_body_instead_of_headline():
    async def run():
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch()
            page = await browser.new_page()
            await page.set_content("""
                <h1>手机体验</h1>
                <div class="article-content">
                    <article class="tt-article-content"><p>开导航一小时掉了五成电。</p><p>第二台只掉一成。</p></article>
                </div>
                <div class="ttp-drawer">无关评论</div>
            """)
            result = await ToutiaoScraper()._extract_post_content(page)
            assert "开导航一小时掉了五成电。" in result and "第二台只掉一成。" in result
            assert "无关评论" not in result
            await browser.close()

    asyncio.run(run())


def test_inline_article_expands_replies_and_reports_count_gap(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "OUTPUT_DIR", tmp_path)
    original_sleep = asyncio.sleep

    async def fast_sleep(delay):
        await original_sleep(min(delay, 0.01))

    monkeypatch.setattr("scrapers.toutiao.asyncio.sleep", fast_sleep)

    async def run():
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch()
            context = await browser.new_context()
            scraper = ToutiaoScraper()

            async def new_context():
                return context

            monkeypatch.setattr(scraper, "new_context", new_context)
            reply = "<div hidden>" + comment("B", "Reply") + "</div>"
            opener = (
                '<button class="check-more-reply" onclick="this.nextElementSibling.hidden=false;this.remove()">'
                "查看全部 1 条回复</button>"
            )
            html = (
                '<meta charset="utf-8"><h1>Example article</h1><div class="ttp-comment-block">'
                '<div class="ttp-comment-wrapper"><div class="title">评论 3</div>'
                + comment("A", "Top level", opener + reply)
                + "</div></div>"
                + comment("C", "Unrelated")
            )
            await context.route("**/*", lambda route: route.fulfill(body=html, content_type="text/html"))
            result = await scraper.scrape("https://www.toutiao.com/article/example")
            assert result["comments"] == [("A", "Top level"), ("B", "Reply")]
            assert "已提取 2 条" in result["comment_warning"]
            await browser.close()

    asyncio.run(run())
