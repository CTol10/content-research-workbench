"""Cookie checks and interactive login flows."""


def _browser_scraper_map() -> dict:
    from scrapers.bilibili import BilibiliScraper
    from scrapers.douyin import DouyinScraper
    from scrapers.toutiao import ToutiaoScraper
    from scrapers.weibo import WeiboScraper
    from scrapers.xiaohongshu import XiaohongshuScraper

    return {
        "douyin": DouyinScraper,
        "xiaohongshu": XiaohongshuScraper,
        "weibo": WeiboScraper,
        "toutiao": ToutiaoScraper,
        "bilibili": BilibiliScraper,
    }


def check_cookies(platform_keys: list[str]) -> list[str]:
    import config

    # WeChat platforms use desktop automation, not browser cookies.
    # A separate WeChat window check runs before scraping.
    _WECHAT_PLATFORMS = {"wechat", "wechat_channels"}
    missing = []
    for key in platform_keys:
        if key in _WECHAT_PLATFORMS or key == "public_web":
            continue
        # Check if cookie file exists OR persistent browser profile exists
        cookie_path = config.COOKIE_DIR / f"{key}.json"
        browser_profile = config.COOKIE_DIR / "_browser_profile"
        if not cookie_path.exists() and not browser_profile.exists():
            missing.append(key)
    return missing


async def login_platform(platform_key: str, wait_seconds: int = 300):
    scraper_map = _browser_scraper_map()
    scraper_cls = scraper_map.get(platform_key)
    if not scraper_cls:
        print(f"[错误] 未知平台: {platform_key}，支持的平台: {', '.join(scraper_map.keys())}")
        return
    scraper = scraper_cls()
    await scraper.wait_for_login(timeout=wait_seconds)


async def login_open_all(platform_keys: list[str]):
    """Open browsers for all missing platforms, poll for signal files to save cookies."""
    scraper_map = _browser_scraper_map()

    missing = check_cookies(platform_keys)
    if not missing:
        print("\n所有平台均已登录，无需重复登录。")
        return

    print(f"\n需要登录的平台: {', '.join(missing)}")
    print("将依次打开浏览器，请在浏览器中手动登录。\n")

    for key in missing:
        scraper_cls = scraper_map.get(key)
        if not scraper_cls:
            continue
        try:
            scraper = scraper_cls()
            await scraper.login_interactive(wait_seconds=0)
        except Exception as e:
            print(f"[{key}] 打开失败: {e}")

    print("\n所有平台登录完成。")


async def login_save_all(platform_keys: list[str]):
    """Write signal files to trigger cookie saves in running login processes."""
    import config

    missing = check_cookies(platform_keys)
    if not missing:
        print("\n所有平台均已登录，无需重复保存。")
        return

    print(f"\n正在保存以下平台的 Cookie: {', '.join(missing)}\n")

    for key in missing:
        signal_file = config.COOKIE_DIR / f".{key}_login_done"
        signal_file.write_text("done", encoding="utf-8")
        print(f"[{key}] 已发送保存信号")

    print("\n所有 Cookie 保存完成！可以开始抓取了。")


def clear_login_data() -> bool:
    """删除整个 cookies 目录（Cookie 文件 + 共享浏览器配置），重置所有平台登录态。

    用于登录失效被误报「笔记不可用/反爬」的场景。抓取结果 (output/) 不受影响。
    Returns True 表示清除成功（或本就无登录数据），False 表示取消或失败。
    """
    import shutil

    import config

    cookie_dir = config.COOKIE_DIR
    print()
    print("=" * 60)
    print("  清除登录数据：将删除以下目录及其全部内容")
    print(f"  {cookie_dir}")
    print("  包含: 各平台 Cookie 文件、共享浏览器配置(_browser_profile 等)")
    print("  注意: 抓取结果 (output/) 不受影响；删除后所有平台需要重新扫码登录。")
    print("=" * 60)
    if not cookie_dir.exists():
        print("  目录不存在，本就无登录数据，无需清除。")
        return True
    try:
        ans = input("  确认删除？[y/N]: ").strip().lower()
    except (EOFError, KeyboardInterrupt):
        ans = ""
    if ans not in ("y", "yes"):
        print("  已取消。")
        return False
    try:
        shutil.rmtree(cookie_dir)
        print("  已清除所有登录数据。下次抓取时会自动要求扫码登录。")
        return True
    except PermissionError as e:
        print(f"  [错误] 删除失败（可能有浏览器窗口还开着，目录被占用）: {e}")
        print("  请先关闭本程序打开的所有浏览器窗口后重试。")
        return False
    except Exception as e:
        print(f"  [错误] 删除失败: {e}")
        return False
