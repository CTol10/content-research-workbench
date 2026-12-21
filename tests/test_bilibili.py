import asyncio
from unittest.mock import AsyncMock, Mock

import config
from scrapers.bilibili import BilibiliScraper


def test_public_comments_without_video_report_partial_coverage(tmp_path, monkeypatch):
    url = "https://www.bilibili.com/video/BV1sEfLBaEuN"
    page = Mock(url=url, goto=AsyncMock(), screenshot=AsyncMock(), close=AsyncMock())
    scraper = BilibiliScraper()
    scraper.process_video = False
    monkeypatch.setattr(config, "OUTPUT_DIR", tmp_path)
    monkeypatch.setattr("scrapers.bilibili.asyncio.sleep", AsyncMock())
    monkeypatch.setattr(scraper, "new_context", AsyncMock(return_value=Mock(new_page=AsyncMock(return_value=page))))
    monkeypatch.setattr(scraper, "_setup_video_capture", Mock())
    monkeypatch.setattr(scraper, "_install_media_pause_guard", AsyncMock())
    monkeypatch.setattr(scraper, "_extract_narration", AsyncMock())
    monkeypatch.setattr(
        scraper,
        "_api_fetch",
        AsyncMock(
            side_effect=[
                {"code": 0, "data": {"title": "酒店测评", "desc": "介绍客房体验", "aid": 1, "cid": 2}},
                {
                    "code": 0,
                    "data": {
                        "replies": [{"rpid": 1, "member": {"uname": "住客"}, "content": {"message": "房间舒服"}}],
                        "cursor": {"is_end": True, "all_count": 12},
                    },
                },
            ]
        ),
    )

    result = asyncio.run(scraper.scrape(url))

    scraper._extract_narration.assert_not_awaited()
    assert result["post_content"] == "酒店测评\n介绍客房体验"
    assert result["comments"] == [("住客", "房间舒服")]
    assert "1/12" in result["comment_warning"]
