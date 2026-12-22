# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for 评论抓取工具."""
import glob as _glob
import importlib.util
import os
from pathlib import Path
from PyInstaller.utils.hooks import collect_data_files

# ── Collect rapidocr_onnxruntime data files (.yaml and .onnx) ──
# PyInstaller only auto-collects .py files; .yaml config and .onnx model
# files must be added explicitly or rapidocr fails with "config.yaml does
# not exist" at runtime.
_RAPIDOCR_SPEC = importlib.util.find_spec("rapidocr_onnxruntime")
_RAPIDOCR_PKG = (
    Path(os.environ["RAPIDOCR_PKG"])
    if os.environ.get("RAPIDOCR_PKG")
    else Path(_RAPIDOCR_SPEC.origin).parent
)
_rapidocr_datas = []
for _pattern in ["**/*.yaml", "**/*.onnx"]:
    for _src in _glob.glob(str(_RAPIDOCR_PKG / _pattern), recursive=True):
        _src_path = Path(_src)
        _rel = _src_path.relative_to(_RAPIDOCR_PKG.parent)
        _rapidocr_datas.append((str(_src_path), str(_rel.parent)))
_rapidocr_hiddenimports = []
for _module_path in _RAPIDOCR_PKG.rglob("*.py"):
    _parts = list(_module_path.relative_to(_RAPIDOCR_PKG.parent).with_suffix("").parts)
    if _parts[-1] == "__init__":
        _parts.pop()
    if _parts:
        _rapidocr_hiddenimports.append(".".join(_parts))

# ── 显式捆绑 imageio_ffmpeg 的 ffmpeg 二进制 ──
# 口播链路（抽音频 / DASH 转码）强依赖 ffmpeg。hooks-contrib 理论上会自动
# 收集，但缺失时口播会静默失败，这里显式加入以确保 exe 内可用。
# 目标路径必须保持 imageio_ffmpeg/binaries：<basename>，
# 冻结运行时 get_ffmpeg_exe() 通过 importlib.resources 定位的就是这个目录。
import imageio_ffmpeg as _iif
_ffmpeg_datas = [(str(_iif.get_ffmpeg_exe()), "imageio_ffmpeg/binaries")]

a = Analysis(
    ['main.py'],
    pathex=[],
    binaries=[],
    datas=[
        ('config.ini.example', '.'),
        # 内置默认微信 4.1.7 坐标配置——首次运行自动落地到 exe 同目录，
        # 用户重新校准后会以同目录文件覆盖（内置默认不重复覆盖）。
        ('scrapers/wechat/resources/config.wechat_pc_417.json', '.'),
        ('input', 'input'),
        ('analysis_agent/directions.json', 'analysis_agent'),
        ('analysis_agent/legacy/review/templates', 'analysis_agent/legacy/review/templates'),
        ('analysis_agent/legacy/review/static', 'analysis_agent/legacy/review/static'),
    ] + _rapidocr_datas + _ffmpeg_datas + collect_data_files('tld'),
    hiddenimports=[
        'analysis_agent.legacy.hotel_classifier',
        'analysis_agent.video_processor',
        'config',
        'cli',
        'cli.environment',
        'cli.excel_io',
        'cli.login',
        'cli.runner',
        'cli.scrape_checkpoint',
        'cli.scrape_post',
        'cli.scrape_records',
        'cli.scrape_session',
        'cli.wechat_setup',
        'scrapers',
        'scrapers.base',
        'scrapers.browser_env',
        'scrapers.douyin',
        'scrapers.xiaohongshu',
        'scrapers.weibo',
        'scrapers.wechat',
        'scrapers.wechat.config_paths',
        'scrapers.wechat.ocr',
        'scrapers.wechat.official_article_fetcher',
        'scrapers.wechat.channels_sph_parser',
        'scrapers.wechat.v411',
        'scrapers.wechat.v411.base',
        'scrapers.wechat.v411.official_pc',
        'scrapers.wechat.v411.channels_pc',
        'scrapers.wechat.v411.window_manager',
        'scrapers.wechat.v411.calibrator',
        'scrapers.wechat.v417',
        'scrapers.wechat.v417.base',
        'scrapers.wechat.v417.official_pc',
        'scrapers.wechat.v417.channels_pc',
        'scrapers.wechat.v417.window_manager',
        'scrapers.wechat.v417.calibrator',
        'scrapers.wechat.calibration',
        'scrapers.wechat.calibration.models',
        'scrapers.wechat.calibration.validator',
        'scrapers.wechat.calibration.overlay',
        'scrapers.toutiao',
        'scrapers.bilibili',
        'scrapers.comment_cleaner',
        'playwright',
        'playwright.async_api',
        'playwright.sync_api',
        'playwright._impl',
        'playwright._impl._browser_type',
        'playwright._impl._browser_context',
        'playwright._impl._page',
        'openpyxl',
        'requests',
        'pyautogui',
        'rapidocr_onnxruntime',
        *_rapidocr_hiddenimports,
        'onnxruntime',
        'numpy',
        'asyncio',
        'json',
        'urllib.parse',
        'httpx',
        'httpcore',
        'anyio',
        'h11',
        'imageio_ffmpeg',
        'hashlib',
        'base64',
        'pathlib',
        'logging',
        'os',
        'sys',
        'platform',
        're',
        'subprocess',
        'concurrent.futures',
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=['pytest', 'mitmproxy', 'pywinauto', 'tkinter', 'Tkinter',
              '_tkinter', 'tcl', 'tk', 'setuptools', 'pkg_resources',
              'pygments', 'PIL.ImageTk', 'unittest', 'test'],
    noarchive=False,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name='评论抓取工具',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    icon=None,
)
