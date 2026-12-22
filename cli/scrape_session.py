"""Per-run scraping session setup: scraper registry, logins, WeChat and video checks."""

import logging
from typing import Any

import config
from cli.excel_io import _PLATFORM_DISPLAY

logger = logging.getLogger("scraper")


def build_scraper_classes(agent: Any = None, public_web_factory: Any = None) -> dict[str, Any]:
    from scrapers.bilibili import BilibiliScraper
    from scrapers.douyin import DouyinScraper
    from scrapers.toutiao import ToutiaoScraper
    from scrapers.wechat import get_channels_scraper, get_official_scraper
    from scrapers.weibo import WeiboScraper
    from scrapers.xiaohongshu import XiaohongshuScraper

    scraper_classes: dict[str, Any] = {
        "douyin": DouyinScraper,
        "xiaohongshu": XiaohongshuScraper,
        "wechat": lambda: get_official_scraper(),
        "wechat_channels": lambda: get_channels_scraper(),
        "toutiao": ToutiaoScraper,
        "weibo": WeiboScraper,
        "bilibili": BilibiliScraper,
    }
    if agent is not None:
        from scrapers.public_web import PublicWebScraper

        scraper_classes["public_web"] = public_web_factory or PublicWebScraper
    return scraper_classes


async def perform_platform_logins(missing: list[str], scraper_classes: dict[str, Any], timeout: int = 300) -> None:
    """Open each missing platform's login flow, printing progress."""
    if not missing:
        return
    print(f"\n{'=' * 50}")
    print(f"  以下平台需要登录: {', '.join(missing)}")
    print("  浏览器将依次打开，请在每个浏览器窗口中完成登录")
    print("  登录成功后工具会自动检测并继续")
    print(f"{'=' * 50}\n")

    for idx, key in enumerate(missing, 1):
        scraper_cls = scraper_classes.get(key)
        if not scraper_cls:
            continue
        platform_display = _PLATFORM_DISPLAY.get(key, key)
        print(f"\n[{idx}/{len(missing)}] 正在打开 {platform_display} 登录页面...")
        scraper = scraper_cls()
        try:
            success = await scraper.wait_for_login(timeout=timeout)
            if not success:
                print(f"[{platform_display}] 登录超时，该平台链接将被跳过")
        except Exception as e:
            print(f"[{platform_display}] 登录失败: {e}")


async def prepare_wechat_rows(
    rows: list[dict], needed_platforms: list[str], process_video: bool, headless: bool
) -> list[dict] | None:
    """Verify WeChat prerequisites and return the rows still eligible for scraping.

    Returns ``None`` when the run should stop because no scrapeable rows remain
    or the user aborted at an interactive prompt.
    """
    wechat_needed = [p for p in needed_platforms if p in ("wechat", "wechat_channels")]
    if not wechat_needed:
        return rows

    if headless:
        print("\n" + "=" * 60)
        print("  [提示] 无头模式下不支持微信平台（需要 PC 客户端窗口）。")
        print(f"  将跳过微信相关链接: {', '.join(wechat_needed)}")
        print("=" * 60)
        rows = [r for r in rows if r["platform_key"] not in ("wechat", "wechat_channels")]
        if not rows:
            print("没有可抓取的非微信链接，退出。")
            return None
        return rows

    from scrapers.wechat import detect_version

    version = detect_version()
    if version == "4.1.7":
        from scrapers.wechat.v417.window_manager import WechatWindowManagerV417

        window_found = WechatWindowManagerV417().find_main()
    else:
        from scrapers.wechat.v411.window_manager import WechatWindowManager

        window_found = WechatWindowManager().find_window()
    if not window_found:
        print("\n" + "=" * 60)
        print("  [提示] 检测到需要抓取微信平台，但微信窗口未打开。")
        print("  请打开微信 PC 客户端并登录，然后按 Enter 继续...")
        print("  （如果不需要抓取微信，可以按 Ctrl+C 退出，")
        print("   下次运行时使用 --platforms 参数排除微信平台）")
        print("=" * 60)
        try:
            input()
        except (EOFError, KeyboardInterrupt):
            print("\n用户取消。")
            return None

    # ── 元宝登录态检查（视频号口播在线解析所需）──
    # 直接跑抓取（--run）时若缺 _yuanbao_profile，提示扫码登录，不必单独 --login。
    from scrapers.wechat.channels_sph_parser import ChannelsSphParser, is_sph_url

    needs_yuanbao = process_video and any(r["platform_key"] == "wechat_channels" and is_sph_url(r["url"]) for r in rows)
    if needs_yuanbao:
        yuanbao_profile = config.COOKIE_DIR / "_yuanbao_profile"
        if not yuanbao_profile.exists():
            print("\n" + "=" * 56)
            print("  视频号口播在线解析需要腾讯元宝登录态")
            print("  未检测到 cookies/_yuanbao_profile，现在扫码登录？[Y/n]")
            print("=" * 56)
            try:
                answer = input().strip().lower()
            except (EOFError, KeyboardInterrupt):
                answer = ""
            if answer in ("", "y", "yes"):
                await ChannelsSphParser.login_interactive(wait_seconds=300)
            else:
                print("  跳过——视频号口播将为空（之后可用 --login 单独登录元宝）。")
    return rows


def init_video_processor(process_video: bool) -> tuple[Any, bool]:
    """Create the video processor when possible; return (processor, enabled)."""
    if not process_video:
        return None, False
    from analysis_agent.video_processor import VideoProcessor

    if not config.MIMO_API_KEY:
        print("\n" + "=" * 60)
        print("[警告] 未设置 MIMO_API_KEY，口播转录与视频分析将被跳过！")
        print("  结果中将只有「正文」，没有「口播」部分。")
        print("  配置方法：在 exe 同目录放置 config.ini（参考 config.ini.example），")
        print("  内容为：MIMO_API_KEY=你的key")
        print("=" * 60 + "\n")
        logger.warning("MIMO_API_KEY not set — narration transcription and video analysis will be SKIPPED")
        return None, False

    processor = VideoProcessor()
    # 预检 ffmpeg 可用性：口播链路（抽音频/转码）强依赖 ffmpeg，
    # 缺失时提前给出明确报错，避免运行中静默失败。
    ffmpeg_path = processor.get_ffmpeg_path()
    if ffmpeg_path:
        logger.info(f"ffmpeg available: {ffmpeg_path}")
    else:
        print("\n[警告] ffmpeg 不可用（imageio_ffmpeg），口播转录将失败！\n")
        logger.error("ffmpeg unavailable — narration transcription will fail")
    return processor, True
