"""Standalone CLI adapter for the social-media-scraper skill.

All scraping, login and environment logic is imported from the repository's
canonical modules instead of maintaining a second copy under ``skills/``.
"""

import argparse
import asyncio
import json
import logging
import sys
from datetime import datetime
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[3]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from cli.environment import check_dependencies, install_dependencies, setup_logging  # noqa: E402
from cli.excel_io import _PLATFORM_DISPLAY, classify_error, read_input_excel  # noqa: E402
from cli.login import check_cookies, login_open_all, login_save_all  # noqa: E402
from cli.scrape_session import build_scraper_classes, perform_platform_logins  # noqa: E402

logger = logging.getLogger("scraper")
SUPPORTED_PLATFORMS = ("douyin", "xiaohongshu", "weibo")


def _scraper_classes():
    canonical = build_scraper_classes()
    return {key: canonical[key] for key in SUPPORTED_PLATFORMS}


def _item(row, platform_key, *, status, error="", post_content="", comments=None):
    return {
        "serial": row.get("serial"),
        "title": row.get("title", ""),
        "url": row["url"],
        "platform": platform_key,
        "status": status,
        "error": error,
        "post_content": post_content,
        "comments": [{"nickname": nickname, "content": content} for nickname, content in (comments or [])],
    }


async def scrape_all(input_file, platforms_filter=None, resume=False, batch_size=0):
    """Scrape supported URLs and print raw JSON results for agent processing."""
    import config

    scraper_classes = _scraper_classes()
    rows = read_input_excel(input_file)
    if not rows:
        return []

    total = len(rows)
    logger.info(f"开始抓取，共 {total} 条链接")
    checkpoint_path = config.OUTPUT_DIR / "scrape_checkpoint.jsonl"
    completed_urls: set[str] = set()
    results: list[dict] = []

    if resume and checkpoint_path.exists():
        try:
            for line in checkpoint_path.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if not line:
                    continue
                item = json.loads(line)
                results.append(item)
                completed_urls.add(item["url"])
            logger.info(f"从 checkpoint 恢复，已完成 {len(results)} 条")
            print(f"\n[续抓] 从 checkpoint 恢复，已完成 {len(results)} 条，跳过已抓链接")
        except Exception as error:
            logger.warning(f"读取 checkpoint 失败，从头开始: {error}")
            results = []
            completed_urls = set()

    if platforms_filter:
        rows = [row for row in rows if row["platform_key"] in platforms_filter]
        logger.info(f"筛选平台 {platforms_filter} 后，剩余 {len(rows)} 条链接")
        if not rows:
            print("\n[警告] 筛选后没有匹配的链接")
            print(f"支持的平台: {', '.join(scraper_classes.keys())}")
            return []

    needed_platforms = list({row["platform_key"] for row in rows})
    missing = check_cookies(needed_platforms)
    if missing:
        print(f"\n以下平台缺少登录状态: {', '.join(missing)}")
        print("正在自动打开浏览器登录...\n")
        await perform_platform_logins(missing, scraper_classes)
        still_missing = check_cookies(needed_platforms)
        if still_missing:
            print(f"\n[警告] 以下平台仍未登录: {', '.join(still_missing)}")
            print("这些平台的链接将被跳过。")

    if completed_urls:
        before = len(rows)
        rows = [row for row in rows if row["url"] not in completed_urls]
        logger.info(f"跳过已完成 {before - len(rows)} 条，剩余 {len(rows)} 条")
        print(f"  跳过已完成 {before - len(rows)} 条，剩余 {len(rows)} 条待抓取")

    if not rows:
        print("\n所有链接均已抓取完成。")
        if checkpoint_path.exists():
            checkpoint_path.unlink()
        return results

    if batch_size > 0 and len(rows) > batch_size:
        rows = rows[:batch_size]
        logger.info(f"批次限制，本轮抓取 {batch_size} 条")
        print(f"  批次限制：本轮抓取前 {batch_size} 条")

    active_platforms = {row["platform_key"] for row in rows}
    for platform_key, scraper_cls in scraper_classes.items():
        if platform_key not in active_platforms:
            continue
        platform_rows = [row for row in rows if row["platform_key"] == platform_key]
        platform_display = _PLATFORM_DISPLAY.get(platform_key, platform_key)
        print(f"\n--- 开始抓取 {platform_display} ({len(platform_rows)} 条链接) ---")

        scraper = scraper_cls()
        try:
            await scraper.start()
        except Exception as error:
            print(f"[错误] 无法启动浏览器: {error}")
            results.extend(
                _item(row, platform_key, status="失败", error=f"浏览器启动失败: {error}") for row in platform_rows
            )
            continue

        try:
            for index, row in enumerate(platform_rows, 1):
                url = row["url"]
                title_display = row.get("title", "")[:30].encode("gbk", errors="replace").decode("gbk")
                print(f"  [{index}/{len(platform_rows)}] {title_display}...", end=" ", flush=True)
                try:
                    result = await scraper.scrape(url)
                    comments = result.get("comments", [])
                    count = len(comments)
                    print(f"成功 ({count}条评论)")
                    item = _item(
                        row, platform_key, status="成功", post_content=result.get("post_content", ""), comments=comments
                    )
                    results.append(item)
                except Exception as error:
                    error_msg = classify_error(str(error))
                    print(f"失败 - {error_msg}")
                    logger.error(f"[{platform_key}] 抓取失败: {url} - {error}")
                    item = _item(row, platform_key, status="失败", error=error_msg)
                    results.append(item)
                    if "closed" in str(error).lower():
                        logger.info(f"[{platform_key}] Restarting browser context...")
                        try:
                            await scraper.stop()
                            await scraper.start()
                        except Exception as restart_error:
                            logger.error(f"[{platform_key}] Failed to restart: {restart_error}")
                try:
                    config.OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
                    with open(checkpoint_path, "a", encoding="utf-8") as file:
                        file.write(json.dumps(item, ensure_ascii=False) + "\n")
                except Exception as error:
                    logger.warning(f"checkpoint 写入失败: {error}")
        finally:
            await scraper.stop()

    print(f"\n{'=' * 50}")
    print(f"  本轮抓取完成！共 {len(results)} 条")
    print(f"{'=' * 50}")

    config.OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    now = datetime.now()
    json_path = config.OUTPUT_DIR / f"scrape_result_{now:%Y%m%d_%H%M%S}.json"
    json_path.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"结果已保存: {json_path}")

    all_input_rows = read_input_excel(input_file)
    all_urls = {row["url"] for row in all_input_rows}
    all_scraped = completed_urls | {row["url"] for row in results}
    remaining = all_urls - all_scraped
    if not remaining:
        if checkpoint_path.exists():
            checkpoint_path.unlink()
            logger.info("所有链接已抓取，checkpoint 文件已清理")
        print("所有链接已完成抓取！")
    else:
        print(f"  剩余 {len(remaining)} 条链接未抓取，checkpoint 已保留。")
        print(f"  下次运行: python main.py --input {input_file} --resume --batch-size {batch_size}")

    print("\n===RAW_RESULTS_START===")
    print(json.dumps(results, ensure_ascii=False))
    print("===RAW_RESULTS_END===")
    return results


async def run_all(input_file, platforms_filter=None, resume=False, batch_size=0, login_timeout=300):
    """Check login state, open login flows when needed, then scrape."""
    scraper_classes = _scraper_classes()
    rows = read_input_excel(input_file)
    if not rows:
        return []
    if platforms_filter:
        rows = [row for row in rows if row["platform_key"] in platforms_filter]
    if not rows:
        print("[错误] 筛选后没有匹配的链接")
        return []
    missing = check_cookies(list({row["platform_key"] for row in rows}))
    if missing:
        await perform_platform_logins(missing, scraper_classes, timeout=login_timeout)
    return await scrape_all(input_file, platforms_filter, resume=resume, batch_size=batch_size)


def main():
    parser = argparse.ArgumentParser(
        description="多平台评论抓取工具（抖音/小红书/微博）",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "使用示例:\n"
            "  python main.py --setup\n"
            "  python main.py --run --input input.xlsx\n"
            "  python main.py --login --platforms weibo\n"
            "  python main.py --input input.xlsx --resume --batch-size 20"
        ),
    )
    parser.add_argument("--setup", action="store_true", help="自动安装依赖环境（首次使用必选）")
    parser.add_argument("--run", action="store_true", help="一键执行：自动检查登录+抓取（推荐）")
    parser.add_argument("--login", action="store_true", help="交互式登录各平台并保存Cookie")
    parser.add_argument("--login-open", action="store_true", help="打开登录浏览器（不阻塞）")
    parser.add_argument("--login-save", action="store_true", help="保存已打开浏览器的Cookie")
    parser.add_argument("--platforms", default="", help="指定平台(逗号分隔): douyin,xiaohongshu,weibo")
    parser.add_argument("--input", default="", help="输入Excel文件路径")
    parser.add_argument("--resume", action="store_true", help="从上次中断处继续抓取")
    parser.add_argument("--batch-size", type=int, default=0, help="每轮最多抓取N条")
    parser.add_argument("--login-timeout", type=int, default=300, help="登录等待超时秒数")
    args = parser.parse_args()

    if not args.setup:
        missing = check_dependencies()
        if missing:
            print(f"[提示] 缺少依赖包: {', '.join(missing)}")
            print("正在自动安装...")
            if not install_dependencies():
                sys.exit(1)

    if args.setup:
        sys.exit(0 if install_dependencies() else 1)

    setup_logging()
    import config

    config.COOKIE_DIR.mkdir(parents=True, exist_ok=True)
    config.OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    input_file = args.input if args.input else str(config.INPUT_FILE)
    platforms_filter = [part.strip() for part in args.platforms.split(",") if part.strip()] or None

    if args.run:
        asyncio.run(
            run_all(
                input_file,
                platforms_filter,
                resume=args.resume,
                batch_size=args.batch_size,
                login_timeout=args.login_timeout,
            )
        )
    elif args.login_open or args.login:
        asyncio.run(login_open_all(platforms_filter or list(SUPPORTED_PLATFORMS)))
    elif args.login_save:
        asyncio.run(login_save_all(platforms_filter or list(SUPPORTED_PLATFORMS)))
    else:
        asyncio.run(scrape_all(input_file, platforms_filter, resume=args.resume, batch_size=args.batch_size))


if __name__ == "__main__":
    main()
