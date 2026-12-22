"""WeChat PC calibration config discovery and calibration entry points."""

import importlib
import logging
import sys
from pathlib import Path

logger = logging.getLogger("scraper")


def _resolve_config_path(filename: str) -> Path | None:
    """Resolve a config file path — override first, then CWD, then bundled default.

    scraper 实际按 config.BASE_DIR（exe 同目录）读取；这里保持同序，
    避免 CWD≠exe 目录时误判配置缺失（例如从其他目录调起 exe）。
    """
    from scrapers.wechat.config_paths import bundled_path, override_path

    base_path = override_path(filename)
    if base_path.exists():
        return base_path
    cwd_path = Path(filename)
    if cwd_path.exists():
        return cwd_path
    bundled = bundled_path(filename)
    if bundled.exists():
        return bundled
    return None


def _ensure_wechat_config(requested_platforms: set):
    """Auto-check WeChat PC calibration config. Prompt to calibrate if missing."""
    wechat_keys = {"wechat", "wechat_channels"}
    # Only check when wechat platforms are explicitly requested, or when
    # running without platform filter (all platforms — check anyway)
    if requested_platforms and not (requested_platforms & wechat_keys):
        return

    from scrapers.wechat import detect_version

    version = detect_version()

    if version == "4.1.7":
        config_filename = "config.wechat_pc_417.json"
        alt_config_filename = "config.wechat_pc.json"
        calibrator_module = "scrapers.wechat.v417.calibrator"
        calibrator_cls = "WechatCalibratorV417"
        alt_version = "4.1.11"
    else:
        config_filename = "config.wechat_pc.json"
        alt_config_filename = "config.wechat_pc_417.json"
        calibrator_module = "scrapers.wechat.v411.calibrator"
        calibrator_cls = "WechatCalibrator"
        alt_version = "4.1.7"

    config_path = _resolve_config_path(config_filename)

    # If the detected version's config doesn't exist, try the other version's config
    if config_path is None:
        config_path = _resolve_config_path(alt_config_filename)
        if config_path is not None:
            logger.info("检测到 %s 配置文件，切换为 %s 配置", alt_config_filename, alt_version)
            if alt_version == "4.1.7":
                calibrator_module = "scrapers.wechat.v417.calibrator"
                calibrator_cls = "WechatCalibratorV417"
            else:
                calibrator_module = "scrapers.wechat.v411.calibrator"
                calibrator_cls = "WechatCalibrator"
            version = alt_version

    if config_path is None:
        print("\n" + "=" * 60)
        print(f"  检测到需要微信公众号/视频号功能（WeChat {version}），但未找到坐标配置文件。")
        print("  需要先校准微信窗口中的 UI 元素位置。")
        print("=" * 60)
        _offer_calibration_v2(version, calibrator_module, calibrator_cls)
        return

    try:
        import json

        data = json.loads(config_path.read_text(encoding="utf-8"))
        profile_name = data.get("active_profile", "")
        profile = data.get("profiles", {}).get(profile_name, {})
        if not profile or "wechat_main" not in profile:
            print("\n" + "=" * 60)
            print(f"  微信坐标配置不完整（WeChat {version}），需要重新校准。")
            print("=" * 60)
            _offer_calibration_v2(version, calibrator_module, calibrator_cls)
    except Exception:
        print("\n" + "=" * 60)
        print(f"  微信坐标配置文件损坏（WeChat {version}），需要重新校准。")
        print("=" * 60)
        _offer_calibration_v2(version, calibrator_module, calibrator_cls)


def _offer_calibration_v2(version: str, module_name: str, class_name: str):
    """Offer to run version-appropriate WeChat calibration."""
    print(f"  检测到 WeChat {version}，将使用对应版本的校准工具。")
    print("  请确保微信 PC 客户端已启动并登录。")
    print()
    try:
        answer = input("  是否现在开始校准？[Y/n] ").strip().lower()
    except (EOFError, KeyboardInterrupt):
        print("\n  已取消。请稍后手动运行校准工具。")
        sys.exit(1)
    if answer and answer not in ("y", "yes", ""):
        print("  已跳过校准。请稍后手动运行校准工具。")
        sys.exit(1)
    print()
    mod = importlib.import_module(module_name)
    calibrator_cls = getattr(mod, class_name)
    calibrator = calibrator_cls()
    ok = calibrator.calibrate_all()
    if not ok:
        print("\n  校准未完成，无法继续。")
        sys.exit(1)
    print("\n  校准完成，继续抓取流程...\n")


def run_wechat_calibration(use_overlay: bool = True) -> bool:
    """Run version-appropriate WeChat PC coordinate calibration."""
    from scrapers.wechat import detect_version

    version = detect_version()
    if version == "4.1.7":
        from scrapers.wechat.v417.calibrator import WechatCalibratorV417

        calibrator = WechatCalibratorV417(use_overlay=use_overlay)
    else:
        from scrapers.wechat.v411.calibrator import WechatCalibrator

        calibrator = WechatCalibrator(use_overlay=use_overlay)
    return bool(calibrator.calibrate_all())
