"""Dependency checks, browser detection and logging setup."""

import importlib
import logging
import os
import subprocess
import sys
from datetime import datetime

from scrapers.browser_env import detect_browser_channel as _detect_browser_channel

logger = logging.getLogger("scraper")

REQUIRED_PACKAGES = {
    "playwright": "playwright",
    "openpyxl": "openpyxl",
    "scrapling.parser": "scrapling==0.5.1",
}


def check_dependencies() -> list[str]:
    """Return list of missing package names."""
    missing = []
    for module_name, pip_name in REQUIRED_PACKAGES.items():
        try:
            importlib.import_module(module_name)
        except ImportError:
            missing.append(pip_name)
    return missing


def check_playwright_browser() -> bool:
    """Check if system browser or Chromium is available."""
    if _detect_browser_channel():
        return True
    try:
        from playwright.sync_api import sync_playwright

        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            browser.close()
        return True
    except Exception:
        return False


def _install_chromium_with_fallback() -> bool:
    """Install Chromium browser. Tries default CDN first, then npmmirror."""
    try:
        subprocess.check_call(
            [sys.executable, "-m", "playwright", "install", "chromium"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        return True
    except subprocess.CalledProcessError:
        logger.debug("默认 CDN 安装 Chromium 失败，尝试国内镜像", exc_info=True)

    mirror = "https://cdn.npmmirror.com/binaries/playwright"
    print(f"  -> 默认 CDN 安装失败，尝试国内镜像: {mirror}")
    env = os.environ.copy()
    env["PLAYWRIGHT_DOWNLOAD_HOST"] = mirror
    try:
        subprocess.check_call(
            [sys.executable, "-m", "playwright", "install", "chromium"],
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        return True
    except subprocess.CalledProcessError:
        logger.debug("国内镜像安装 Chromium 失败", exc_info=True)

    print("  -> 国内镜像版本可能不匹配，请手动安装:")
    print("     1. 使用 VPN/代理后运行: playwright install chromium")
    print("     2. 或手动下载: https://playwright.dev/docs/browsers")
    return False


def install_dependencies():
    """Install missing pip packages and Playwright browser."""
    if getattr(sys, "frozen", False):
        print("\n[提示] 当前为打包版本，跳过依赖安装。")
        return True
    print("\n" + "=" * 60)
    print("  环境检查与自动安装")
    print("=" * 60)

    missing = check_dependencies()
    if missing:
        print(f"\n[1/3] 正在安装缺失的 Python 包: {', '.join(missing)}")
        try:
            subprocess.check_call(
                [sys.executable, "-m", "pip", "install", "--quiet", *missing],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
            print(f"  -> 安装成功: {', '.join(missing)}")
        except subprocess.CalledProcessError as e:
            print(f"  -> 安装失败: {e}")
            print(f"  -> 请手动运行: pip install {' '.join(missing)}")
            return False
    else:
        print("\n[1/3] Python 包已就绪")

    print("[2/3] 检查浏览器...")
    channel = _detect_browser_channel()
    if channel:
        print(f"  -> 检测到系统 {channel}，无需下载 Chromium")
    elif not check_playwright_browser():
        print("  -> 未检测到系统 Chrome，正在安装 Chromium 浏览器（约 300MB）...")
        if _install_chromium_with_fallback():
            print("  -> Chromium 安装成功")
        else:
            print("  -> Chromium 安装失败")
            print("  -> 请确保已安装 Google Chrome 或手动运行: playwright install chromium")
            return False
    else:
        print("  -> Chromium 已就绪")

    print("\n" + "=" * 60)
    print("  环境检查通过！可以开始使用了。")
    print("=" * 60)
    return True


def setup_logging():
    import config

    config.LOG_DIR.mkdir(parents=True, exist_ok=True)
    log_file = config.LOG_DIR / f"scrape_{datetime.now():%Y%m%d}.log"
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
        handlers=[
            logging.FileHandler(log_file, encoding="utf-8"),
            logging.StreamHandler(sys.stdout),
        ],
    )
