"""Scrape runner: login check, checkpointing and the scrape_all pipeline."""

import logging
from datetime import datetime

from cli.excel_io import _PLATFORM_DISPLAY, classify_error, read_input_excel, write_summary_report
from cli.login import check_cookies
from cli.scrape_checkpoint import agent_checkpoint_path, append_checkpoint, load_checkpoint
from cli.scrape_post import PostProcessor
from cli.scrape_records import create_workbook, save_video_url_log, save_workbook
from cli.scrape_session import build_scraper_classes, init_video_processor, perform_platform_logins, prepare_wechat_rows
from cli.wechat_setup import _ensure_wechat_config

logger = logging.getLogger("scraper")

__all__ = ["agent_checkpoint_path", "run_all", "scrape_all"]


async def run_all(
    input_file,
    platforms_filter=None,
    resume=False,
    batch_size=0,
    login_timeout=300,
    classify=True,
    process_video=True,
    headless=False,
    agent=None,
):
    """Full pipeline: check cookies → auto-login if needed → scrape."""
    scraper_classes = build_scraper_classes()

    rows = read_input_excel(input_file)
    if not rows:
        print("[错误] Excel 中没有找到支持的链接")
        return

    if platforms_filter:
        rows = [r for r in rows if r["platform_key"] in platforms_filter]

    if not rows:
        print("[错误] 筛选后没有匹配的链接")
        return

    needed_platforms = list({r["platform_key"] for r in rows})
    missing = check_cookies(needed_platforms)

    if missing:
        print(f"\n{'=' * 50}")
        print(f"  需要登录的平台: {', '.join(missing)}")
        print("  浏览器将自动打开，请在浏览器中登录")
        print("  登录成功后会自动检测并保存 Cookie")
        print(f"{'=' * 50}\n")

        for key in missing:
            scraper_cls = scraper_classes.get(key)
            if not scraper_cls:
                continue
            scraper = scraper_cls()
            try:
                success = await scraper.wait_for_login(timeout=login_timeout)
                if not success:
                    print(f"[{key}] 登录超时，跳过该平台")
            except Exception as e:
                print(f"[{key}] 登录失败: {e}")

        still_missing = check_cookies(needed_platforms)
        if still_missing:
            print(f"\n[警告] 以下平台仍未登录: {', '.join(still_missing)}")

    print("\n开始抓取...\n")
    return await scrape_all(
        input_file,
        platforms_filter,
        resume=resume,
        batch_size=batch_size,
        classify=classify,
        process_video=process_video,
        headless=headless,
        agent=agent,
    )


async def scrape_all(
    input_file,
    platforms_filter=None,
    resume=False,
    batch_size=0,
    classify=True,
    process_video=True,
    headless=False,
    agent=None,
    interactive=True,
    public_web_factory=None,
):
    import config

    scraper_classes = build_scraper_classes(agent, public_web_factory)
    rows = read_input_excel(input_file, allow_public_web=agent is not None)
    if not rows:
        return

    if classify and not config.MIMO_API_KEY:
        print("\n[警告] 未设置 MIMO_API_KEY 环境变量，分类功能将被跳过。")
        print("设置方法: set MIMO_API_KEY=your_api_key (Windows)")
        classify = False

    total = len(rows)
    logger.info(f"开始抓取，共 {total} 条链接")
    output_dir = config.OUTPUT_DIR

    # ── Checkpoint loading ──────────────────────────────────────
    checkpoint_path = output_dir / "scrape_checkpoint.jsonl"
    if agent is not None:
        checkpoint_path = agent_checkpoint_path(output_dir, agent, process_video)
    completed_urls, retry_urls = load_checkpoint(checkpoint_path, agent, resume)

    if platforms_filter:
        rows = [r for r in rows if r["platform_key"] in platforms_filter]
        logger.info(f"筛选平台 {platforms_filter} 后，剩余 {len(rows)} 条链接")
        if not rows:
            print("\n[警告] 筛选后没有匹配的链接")
            print(f"支持的平台: {', '.join(scraper_classes.keys())}")
            return

    # ── Filter out already-scraped URLs ─────────────────────────
    if completed_urls:
        before = len(rows)
        rows = [r for r in rows if r["url"] not in completed_urls]
        logger.info(f"跳过已完成 {before - len(rows)} 条，剩余 {len(rows)} 条")
        print(f"  跳过已完成 {before - len(rows)} 条，剩余 {len(rows)} 条待抓取")

    # ── Batch size limit ──────────────────────────────────────
    if batch_size > 0 and len(rows) > batch_size:
        if retry_urls:
            rows.sort(key=lambda row: row["url"] in retry_urls)
        rows = rows[:batch_size]
        logger.info(f"批次限制，本轮抓取 {batch_size} 条")
        print(f"  批次限制：本轮抓取前 {batch_size} 条")

    if not rows:
        print("\n所有链接均已抓取完成。")
        if agent is None and checkpoint_path.exists():
            checkpoint_path.unlink()
        return

    if agent is not None and not resume:
        checkpoint_path.unlink(missing_ok=True)

    needed_platforms = list({r["platform_key"] for r in rows})
    missing = check_cookies(needed_platforms)
    if missing and interactive:
        await perform_platform_logins(missing, scraper_classes)
        still_missing = check_cookies(needed_platforms)
        if still_missing:
            print(f"\n[警告] 以下平台仍未登录: {', '.join(still_missing)}")
            print("这些平台的链接将被跳过。")

    # ── WeChat window check ──────────────────────────────────────
    rows = await prepare_wechat_rows(rows, needed_platforms, process_video, headless)
    if rows is None:
        return

    video_processor, process_video = init_video_processor(process_video)

    now = datetime.now()
    workbook, comments_sheet, analysis_sheet = create_workbook(input_file, agent)
    processor = PostProcessor(
        comments_sheet,
        analysis_sheet,
        agent=agent,
        video_processor=video_processor,
        classify=classify,
        output_dir=output_dir,
    )

    results = []
    success_count = 0
    fail_count = 0
    active_platforms = {r["platform_key"] for r in rows}

    # Ensure WeChat calibration is ready if wechat platforms are active
    _ensure_wechat_config(active_platforms)

    for platform_key, scraper_cls in scraper_classes.items():
        if platform_key not in active_platforms:
            continue

        platform_rows = [r for r in rows if r["platform_key"] == platform_key]
        platform_display = _PLATFORM_DISPLAY.get(platform_key, platform_key)
        print(f"\n--- 开始抓取 {platform_display} ({len(platform_rows)} 条链接) ---")

        scraper = scraper_cls()
        if platform_key == "bilibili":
            scraper.process_video = process_video
        is_wechat = platform_key in ("wechat", "wechat_channels")
        try:
            start_kwargs = {} if is_wechat else {"headless": headless}
            await scraper.start(**start_kwargs)
        except Exception as e:
            if is_wechat:
                print(f"[错误] 启动微信抓取失败: {e}")
                print("请确保微信 PC 客户端已启动并登录，然后重试。")
            else:
                print(f"[错误] 无法启动浏览器: {e}")
                print("请确认已安装 Playwright Chromium: playwright install chromium")
            fail_count += len(platform_rows)
            for row in platform_rows:
                results.append(
                    {
                        "platform": platform_key,
                        "title": row["title"],
                        "url": row["url"],
                        "status": "失败",
                        "comment_count": 0,
                        "error": f"微信启动失败: {e}" if is_wechat else f"浏览器启动失败: {e}",
                    }
                )
            continue

        try:
            for i, row in enumerate(platform_rows, 1):
                url = row["url"]
                title_display = row["title"][:30].encode("gbk", errors="replace").decode("gbk")
                print(f"  [{i}/{len(platform_rows)}] {title_display}...", end=" ", flush=True)
                try:
                    result = await scraper.scrape(url)
                    entry = await processor.process(result, row, platform_key, platform_display)
                    if entry["error"]:
                        fail_count += 1
                    else:
                        success_count += 1
                    results.append(entry)
                except Exception as e:
                    error_msg = classify_error(str(e))
                    is_no_comments = "暂无评论" in str(e)
                    print(f"{'跳过' if is_no_comments else '失败'} - {error_msg}")
                    if is_no_comments:
                        logger.info(f"[{platform_key}] {error_msg}: {url}")
                    else:
                        logger.error(f"[{platform_key}] 抓取失败: {url} - {e}")
                    entry = {
                        "platform": platform_key,
                        "title": row["title"],
                        "url": url,
                        "status": "失败",
                        "comment_count": 0,
                        "error": error_msg,
                    }
                    results.append(entry)
                    fail_count += 1

                    # Restart context if browser/context was closed
                    if "closed" in str(e).lower():
                        logger.info(f"[{platform_key}] Restarting browser context...")
                        try:
                            await scraper.stop()
                            restart_kwargs = {} if is_wechat else {"headless": headless}
                            await scraper.start(**restart_kwargs)
                        except Exception as re:
                            logger.error(f"[{platform_key}] Failed to restart: {re}")

                append_checkpoint(checkpoint_path, entry, agent, output_dir)
        finally:
            await scraper.stop()

    save_workbook(workbook, output_dir, now, agent)
    write_summary_report(output_dir, results)
    save_video_url_log(output_dir, processor.video_urls_log, now)

    # ── Check if ALL URLs are done before cleaning checkpoint ────
    all_input_rows = read_input_excel(input_file, allow_public_web=agent is not None)
    all_urls = {r["url"] for r in all_input_rows}
    all_scraped = completed_urls | {r["url"] for r in results if agent is None or r.get("analysis_complete")}
    remaining = all_urls - all_scraped

    if not remaining:
        if agent is None and checkpoint_path.exists():
            checkpoint_path.unlink()
            logger.info("所有链接已抓取，checkpoint 文件已清理")
    else:
        print(f"\n  剩余 {len(remaining)} 条链接未抓取，checkpoint 已保留。")
        if agent is None:
            print(f"  下次运行: python main.py --input {input_file} --resume --batch-size {batch_size}")
        else:
            print("  可在原 Agent 命令末尾添加 --resume，继续处理剩余链接。")

    print(f"\n{'=' * 50}")
    print("  本轮抓取完成！")
    print(f"  成功: {success_count}  失败: {fail_count}  总计: {success_count + fail_count}")
    if remaining:
        print(f"  剩余: {len(remaining)} 条")
    print(f"{'=' * 50}")

    if fail_count > 0:
        print(f"\n失败链接详情请查看: output/scrape_report_{now:%Y%m%d}.xlsx")
    return {
        "processed": len(results),
        "success": success_count,
        "failed": fail_count,
        "remaining": len(remaining),
        "failed_posts": [
            {"url": row["url"], "error": row["error"]}
            for row in results
            if row["platform"] == "public_web" and row.get("error")
        ],
    }
