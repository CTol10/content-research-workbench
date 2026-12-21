"""CLI entry point for the multi-platform comment scraper.

Implementation is split into the ``cli`` package; symbols are re-exported here
for backward compatibility with existing imports and tests.
"""

import argparse
import asyncio
import sys
from pathlib import Path

from cli.environment import (
    REQUIRED_PACKAGES,
    _detect_browser_channel,
    _install_chromium_with_fallback,
    check_dependencies,
    check_playwright_browser,
    install_dependencies,
    setup_logging,
)
from cli.excel_io import (
    _PLATFORM_DISPLAY,
    ERROR_MESSAGES,
    classify_error,
    init_output_workbook,
    read_input_excel,
    write_summary_report,
)
from cli.login import check_cookies, clear_login_data, login_open_all, login_platform, login_save_all
from cli.runner import agent_checkpoint_path, run_all, scrape_all
from cli.wechat_setup import _ensure_wechat_config, _offer_calibration_v2, _resolve_config_path, run_wechat_calibration


def _show_startup_menu(args) -> bool:
    """裸运行（无动作参数）启动菜单：抓取 / 校准 / 清除登录 / 退出。

    Returns True 表示继续抓取，False 表示退出。
    """
    while True:
        print()
        print("=" * 60)
        print("  请选择操作：")
        print("    [1] 开始抓取")
        print("    [2] 校准微信坐标（内置默认坐标不匹配时使用）")
        print("    [3] 清除登录数据（全部平台需重新扫码登录）")
        print("    [4] 退出")
        print("=" * 60)
        try:
            choice = input("  请选择 [1/2/3/4]（默认 1）: ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\n  已退出。")
            return False
        if choice in ("", "1"):
            return True
        if choice == "2":
            ok = run_wechat_calibration(use_overlay=not args.no_overlay)
            if ok:
                print("\n  校准完成。可重新选择开始抓取。\n")
            else:
                print("\n  校准未完成，可重试或退出。\n")
            continue
        if choice == "3":
            clear_login_data()
            print()
            continue
        if choice == "4":
            print("  再见！")
            return False
        print("  无效输入，请重新选择。")


# ── CLI ──────────────────────────────────────────────────────────────────


def main():
    parser = argparse.ArgumentParser(
        description="多平台评论抓取工具（抖音/小红书/微博/头条/微信）",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
使用示例:
  python main.py --setup                     首次使用，自动安装环境
  python main.py --run --input input.xlsx    一键执行：自动登录+抓取（推荐）
  python main.py --run --input input.xlsx --resume --batch-size 20  带断点续抓
  python main.py --run --input input.xlsx --no-classify   只抓取不分类
  python main.py --run --input input.xlsx --platforms wechat,wechat_channels  只抓微信
  python main.py --login                     登录所有平台（打开浏览器，等待登录后保存）

微信公众号/视频号（PC 桌面模式）:
  1. 启动微信 PC 客户端并登录
  2. 运行: python main.py --run
  3. 默认使用 PC 相对坐标模式操作微信窗口
        """,
    )
    parser.add_argument("--setup", action="store_true", help="自动安装依赖环境（首次使用推荐）")
    parser.add_argument("--run", action="store_true", help="一键执行：自动检查登录+抓取（推荐）")
    parser.add_argument("--login", action="store_true", help="交互式登录各平台并保存Cookie")
    parser.add_argument("--login-open", action="store_true", help="打开登录浏览器（不阻塞，登录后需运行 --login-save）")
    parser.add_argument("--login-save", action="store_true", help="保存已打开浏览器的Cookie")
    parser.add_argument(
        "--login-yuanbao",
        action="store_true",
        help="单独登录腾讯元宝（视频号口播在线解析所需 cookie，存入 cookies/_yuanbao_profile）。"
        "注：--login（全平台）已自动包含元宝登录，无需单独跑",
    )
    parser.add_argument("--platforms", default="", help="指定平台(逗号分隔): douyin,xiaohongshu,weibo,toutiao")
    parser.add_argument("--input", default="", help="输入Excel文件路径")
    parser.add_argument("--resume", action="store_true", help="从上次中断处继续抓取（跳过已完成的URL）")
    parser.add_argument("--batch-size", type=int, default=0, help="每轮最多抓取N条（配合--resume避免超时）")
    parser.add_argument("--login-timeout", type=int, default=300, help="登录等待超时秒数（默认300）")
    parser.add_argument("--no-classify", action="store_true", help="跳过标签分类（只抓取不分析，加快速度）")
    parser.add_argument("--agent", action="store_true", help="启用多方向上下文分析与人工复核")
    parser.add_argument("--agent-directions", help="Agent 评价方向配置 JSON 路径")
    parser.add_argument("--agent-db", help="Agent 复核和记忆数据库路径")
    parser.add_argument("--project", help="运行自然语言生成的舆情任务 JSON")
    parser.add_argument("--no-video", action="store_true", help="跳过视频口播处理（不下载视频、不转录）")
    parser.add_argument(
        "--wechat-mode",
        default="pc",
        choices=["pc", "browser", "auto"],
        help="微信操作模式: pc(桌面相对坐标,默认) browser(浏览器) auto(自动选择)",
    )
    parser.add_argument(
        "--wechat-calibrate", action="store_true", help="校准微信PC桌面坐标（交互式点击记录UI元素位置）"
    )
    parser.add_argument(
        "--clear-login",
        dest="clear_login",
        action="store_true",
        help="清除登录数据：删除整个 cookies 目录（所有平台需重新扫码登录）",
    )
    parser.add_argument("--no-overlay", action="store_true", help="校准时不显示屏幕叠加层（纯文字模式）")
    parser.add_argument("--headless", action="store_true", help="无头模式运行浏览器（非微信平台适用）")
    args = parser.parse_args()
    agent = None
    if args.project:
        if args.input or args.agent_directions:
            parser.error("--project 已包含帖子来源与评价方向")
        args.agent = True
    if args.agent and args.no_classify:
        parser.error("--agent 与 --no-classify 不能同时使用")
    if (args.agent_directions or args.agent_db) and not args.agent:
        parser.error("--agent-directions 和 --agent-db 需要启用 --agent")
    if args.agent:
        import config

        if not config.MIMO_API_KEY:
            parser.error("--agent 需要设置 MIMO_API_KEY")
        try:
            from analysis_agent.pipeline import DEFAULT_DIRECTIONS, AnalysisAgent

            project = None
            if args.project:
                from analysis_agent.project import load_project, write_input

                project_path = Path(args.project).resolve()
                project = load_project(project_path)
                project_dir = project_path.parent / f"{project_path.stem}.data"
                project_dir.mkdir(exist_ok=True)
                args.input = str(project_dir / "posts.xlsx")
                write_input(project, args.input)
                args.agent_db = args.agent_db or project_dir / "analysis.sqlite"
                config.OUTPUT_DIR = project_dir
            agent = AnalysisAgent(args.agent_directions or DEFAULT_DIRECTIONS, args.agent_db, project=project)
        except (ImportError, OSError, ValueError, KeyError) as error:
            parser.error(f"Agent 初始化失败，检查方向配置并运行 pip install -r requirements.txt。{error}")

    if not args.setup:
        if not getattr(sys, "frozen", False):
            missing = check_dependencies()
            if missing:
                print(f"[提示] 缺少依赖包: {', '.join(missing)}")
                print("正在自动安装...")
                if not install_dependencies():
                    sys.exit(1)

    if args.setup:
        if getattr(sys, "frozen", False):
            print("[提示] 打包版本无需手动安装依赖，直接使用即可。")
            sys.exit(0)
        success = install_dependencies()
        sys.exit(0 if success else 1)

    setup_logging()
    import config

    config.COOKIE_DIR.mkdir(parents=True, exist_ok=True)
    config.OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

    # 落地内置默认微信坐标配置（冻结运行时首次启动自动写入 exe 同目录）。
    # 必须在版本推断 / 校准检查之前调用，保证 detect_version() 与
    # _ensure_wechat_config() 能看到落地后的默认配置。
    from scrapers.wechat import ensure_default_wechat_config

    ensure_default_wechat_config()

    # Handle --clear-login (before any run/login flow)
    if args.clear_login:
        ok = clear_login_data()
        sys.exit(0 if ok else 1)

    # Handle --wechat-calibrate (before any run/login flow)
    if args.wechat_calibrate:
        ok = run_wechat_calibration(use_overlay=not args.no_overlay)
        sys.exit(0 if ok else 1)

    # Pre-check: if WeChat platforms are requested, ensure calibration exists
    if args.run or (not args.login_open and not args.login_save and not args.login and not args.login_yuanbao):
        # Determine which platforms will be used
        if args.platforms:
            requested = {p.strip() for p in args.platforms.split(",") if p.strip()}
        else:
            requested = set()
        _ensure_wechat_config(requested)

    if getattr(sys, "frozen", False):
        print("=" * 60)
        print("  评论抓取工具 v1.0")
        print("=" * 60)
        if not config.MIMO_API_KEY:
            print("  [提示] 未配置 MiMo API Key，分类功能将被跳过。")
            print("  配置方法: 编辑同目录下的 config.ini 文件")
        print()

    # 裸运行（无动作参数）：显示启动菜单，提供抓取/校准/退出入口。
    # 放在输入文件检查之前，保证没有输入 Excel 时也能进入校准模式。
    bare_run = not (args.run or args.login or args.login_open or args.login_save or args.login_yuanbao)
    if bare_run:
        if not _show_startup_menu(args):
            sys.exit(0)

    input_file = args.input if args.input else str(config.INPUT_FILE)
    if not Path(input_file).exists():
        print(f"[错误] 找不到输入文件: {input_file}")
        print("请将 .xlsx 文件放到 input/ 目录下")
        sys.exit(1)

    all_platforms = ["douyin", "xiaohongshu", "weibo", "toutiao", "bilibili"]

    if args.run:
        platforms_filter = None
        if args.platforms:
            platforms_filter = [p.strip() for p in args.platforms.split(",") if p.strip()]
        asyncio.run(
            run_all(
                input_file,
                platforms_filter,
                resume=args.resume,
                batch_size=args.batch_size,
                login_timeout=args.login_timeout,
                classify=not args.no_classify,
                process_video=not args.no_video,
                headless=args.headless,
                agent=agent,
            )
        )
    elif args.login_open:
        if args.platforms:
            platform_list = [p.strip() for p in args.platforms.split(",") if p.strip()]
        else:
            platform_list = all_platforms
        asyncio.run(login_open_all(platform_list))
    elif args.login_save:
        asyncio.run(login_save_all(all_platforms))
    elif args.login:
        if args.platforms:
            platform_list = [p.strip() for p in args.platforms.split(",") if p.strip()]
        else:
            platform_list = all_platforms
        asyncio.run(login_open_all(platform_list))
        # 元宝登录与平台登录一并完成：视频号口播在线解析所需 cookie 存入
        # cookies/_yuanbao_profile（持久化 profile，不走 config.ini）。
        # 默认全平台、或 --platforms 含 wechat/wechat_channels 时触发。
        _want_yuanbao = (not args.platforms) or any(p in platform_list for p in ("wechat", "wechat_channels"))
        if _want_yuanbao:
            from scrapers.wechat.channels_sph_parser import ChannelsSphParser

            print("\n" + "=" * 56)
            print("  接下来登录腾讯元宝（视频号口播在线解析所需）")
            print("  扫码登录后自动检测并保存，或回终端按 Enter 确认")
            print("=" * 56)
            asyncio.run(ChannelsSphParser.login_interactive(wait_seconds=args.login_timeout))
    elif args.login_yuanbao:
        from scrapers.wechat.channels_sph_parser import ChannelsSphParser

        ok = asyncio.run(ChannelsSphParser.login_interactive(wait_seconds=args.login_timeout))
        sys.exit(0 if ok else 1)
    else:
        # 裸运行到达这里：启动菜单已确认开始抓取
        platforms_filter = None
        if args.platforms:
            platforms_filter = [p.strip() for p in args.platforms.split(",") if p.strip()]
        asyncio.run(
            scrape_all(
                input_file,
                platforms_filter,
                resume=args.resume,
                batch_size=args.batch_size,
                classify=not args.no_classify,
                process_video=not args.no_video,
                headless=args.headless,
                agent=agent,
            )
        )


if __name__ == "__main__":
    if sys.argv[1:2] == ["--analysis-agent"]:
        from analysis_agent.__main__ import main as analysis_main

        sys.argv.pop(1)
        analysis_main()
    elif sys.argv[1:2] == ["--analysis-worker"]:
        from analysis_agent.collection import main as collection_main

        collection_main(sys.argv[2])
    else:
        main()
