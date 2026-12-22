import asyncio
import socket
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from analysis_agent.video_processor import VideoProcessor
from scrapers import logged_browser
from scrapers.browser_env import select_browser_channel
from scrapers.url_safety import validate_public_url

ROOT = Path(__file__).parents[1]


def resolver_for(ip):
    def resolve(host, port, type=socket.SOCK_STREAM):
        return [(socket.AF_INET, type, 6, "", (ip, port))]

    return resolve


def test_validate_public_url_accepts_global_address():
    parts, addresses = validate_public_url("https://www.example.com/article/1", resolver=resolver_for("93.184.216.34"))
    assert parts.hostname == "www.example.com"
    assert addresses == ["93.184.216.34"]


@pytest.mark.parametrize(
    ("url", "ip", "message"),
    [
        ("http://127.0.0.1/article", "93.184.216.34", "公开网页地址"),
        ("http://169.254.169.254/latest/meta-data", "93.184.216.34", "公开网页地址"),
        ("https://user:pass@example.com/article", "93.184.216.34", "公开网页地址"),
        ("https://example.com:8443/article", "93.184.216.34", "公开网页地址"),
        ("https://example.com/article", "10.0.0.5", "公开网络地址"),
        ("https://example.com/article", "::1", "公开网络地址"),
    ],
)
def test_validate_public_url_rejects_non_public_targets(url, ip, message):
    with pytest.raises(ValueError, match=message):
        validate_public_url(url, resolver=resolver_for(ip))


def test_logged_browser_rejects_unknown_platform_and_private_dns(monkeypatch):
    with pytest.raises(ValueError, match="内置平台"):
        logged_browser.fetch_page("https://example.com/article/1")
    monkeypatch.setattr("scrapers.url_safety.socket.getaddrinfo", resolver_for("127.0.0.1"))
    with pytest.raises(ValueError, match="公开网络"):
        logged_browser.fetch_page("https://www.douyin.com/video/123456")


def test_video_download_rejects_non_public_url_before_http_client(tmp_path, monkeypatch):
    called = False

    def fail_client(*args, **kwargs):
        nonlocal called
        called = True
        raise AssertionError("不可信 URL 不应创建 HTTP 客户端")

    monkeypatch.setattr("analysis_agent.video_processor.httpx.Client", fail_client)
    processor = object.__new__(VideoProcessor)
    assert processor._download_to("http://127.0.0.1/video.mp4", str(tmp_path / "video.mp4"), {}) is False
    assert not called


def test_browser_channel_override_and_container_default(monkeypatch):
    monkeypatch.setenv("RESEARCH_BROWSER_CHANNEL", "none")
    assert select_browser_channel() is None
    monkeypatch.setenv("RESEARCH_BROWSER_CHANNEL", "msedge")
    assert select_browser_channel() == "msedge"


def test_harness_rules_align_with_human_login_confirmation():
    skill = (ROOT / "skills/social-media-scraper/SKILL.md").read_text(encoding="utf-8")
    harness = (ROOT / "skills/social-media-scraper/harness.yaml").read_text(encoding="utf-8")
    for text in (skill, harness):
        assert "dangerouslydisablesandbox" not in text.lower()
    assert "login-confirmation-gate" in harness
    assert "login-browser-permission" in harness
    assert "login-no-sandbox" not in harness


def test_portfolio_container_config_has_writable_runtime_paths():
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    compose = (ROOT / "compose.yaml").read_text(encoding="utf-8")
    assert "PLAYWRIGHT_BROWSERS_PATH=/ms-playwright" in dockerfile
    assert "RESEARCH_BROWSER_CHANNEL=none" in dockerfile
    for path in ("/app/output", "/app/cookies", "/app/logs"):
        assert path in dockerfile
    assert "postgresql://research:" not in compose
    assert "RESEARCH_POSTGRES_PASSWORD" in compose


def test_wechat_package_import_does_not_load_pyautogui():
    result = subprocess.run(
        [sys.executable, "-c", "import sys; import scrapers.wechat; assert 'pyautogui' not in sys.modules"],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr


def test_core_models_do_not_import_legacy_hotel_classifier():
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import sys; import analysis_agent.models; "
                "assert 'analysis_agent.legacy.hotel_classifier' not in sys.modules"
            ),
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr


def test_chat_model_supports_openai_compatible_provider(monkeypatch):
    from analysis_agent import models

    monkeypatch.setenv("RESEARCH_CHAT_BASE_URL", "https://llm.example/v1")
    monkeypatch.setenv("RESEARCH_CHAT_MODEL", "demo-model")
    monkeypatch.setenv("RESEARCH_CHAT_API_KEY", "secret")
    captured = {}

    def fake_post(url, headers, payload, **kwargs):
        captured.update(url=url, headers=headers, payload=payload, kwargs=kwargs)
        return {"choices": [{"message": {"content": '```json\n{"ok": true}\n```'}}]}

    monkeypatch.setattr(models, "post_json", fake_post)
    assert models.chat("system", {"x": 1}) == {"ok": True}
    assert captured["url"] == "https://llm.example/v1/chat/completions"
    assert captured["headers"]["Authorization"] == "Bearer secret"
    assert captured["payload"]["model"] == "demo-model"
    assert "thinking" not in captured["payload"]


def test_store_enables_wal_and_busy_timeout(tmp_path):
    from analysis_agent.store import Store

    store = Store(tmp_path / "analysis.sqlite")
    with store.connection() as db:
        assert db.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        assert db.execute("PRAGMA busy_timeout").fetchone()[0] >= 15000


def test_video_summary_uses_generic_default_subject():
    processor = object.__new__(VideoProcessor)
    assert processor._parse_summary("")["拍摄对象"] == "未识别"


def test_wait_for_login_timeout_does_not_block_on_stdin(monkeypatch):
    from scrapers.base import BaseScraper

    class Page:
        async def goto(self, url, timeout=None):
            assert url == "https://example.com/login"

    class Context:
        async def new_page(self):
            return Page()

    class DummyScraper(BaseScraper):
        platform_name = "dummy"

        async def start(self, headless=False):
            return None

        async def stop(self):
            return None

        def _get_login_url(self):
            return "https://example.com/login"

        async def scrape(self, url):
            return {}

    block = threading.Event()

    class BlockingStdin:
        def readline(self):
            block.wait(5)
            return ""

    monkeypatch.setattr(sys, "stdin", BlockingStdin())
    scraper = DummyScraper()
    scraper._context = Context()

    async def run():
        return await asyncio.wait_for(scraper.wait_for_login(timeout=0.05), timeout=1.0)

    try:
        assert asyncio.run(run()) is False
    finally:
        block.set()
