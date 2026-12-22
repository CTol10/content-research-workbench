"""Excel result writing and artifact persistence for the scrape pipeline."""

import json
import logging
from datetime import datetime
from pathlib import Path
from typing import Any

from analysis_agent.legacy.hotel_classifier import classify_content_expanded
from cli.excel_io import init_output_workbook
from scrapers.comment_cleaner import clean_comment_content

logger = logging.getLogger("scraper")


def create_workbook(input_file: str | Path, agent: Any) -> tuple[Any, Any, Any]:
    workbook = init_output_workbook(input_file)
    comments_sheet = workbook["评论+标签+情感"]
    analysis_sheet = workbook["正文内容+标签+情感"]
    if agent:
        comments_sheet.cell(1, 4, "是否比较同类对象")
        comments_sheet.cell(1, 7, "评价方向")
        comments_sheet.cell(1, 8, "复核编号")
        comments_sheet.cell(1, 9, "原文链接")
        comments_sheet.cell(1, 10, "评价对象")
        analysis_sheet.cell(1, 7, "是否比较同类对象")
        analysis_sheet.cell(1, 9, "评价方向")
        analysis_sheet.cell(1, 10, "评价对象")
    return workbook, comments_sheet, analysis_sheet


def write_agent_comments(comments_sheet: Any, counter: int, analyzed: dict, *, url: str, platform_name: str) -> int:
    for record in analyzed["records"]:
        prediction = record["prediction"]
        values = prediction["tags"] or {"/": "/"}
        for tag, sentiment in values.items():
            comments_sheet.append(
                [
                    counter,
                    sentiment,
                    tag,
                    prediction["has_comparison"],
                    record["text"],
                    platform_name,
                    record.get("direction", analyzed["direction"]),
                    record["id"],
                    url,
                    record.get("target", ""),
                ]
            )
        counter += 1
    return counter


def write_classic_comments(
    comments_sheet: Any,
    counter: int,
    comments: list[tuple[str, str]],
    *,
    platform_key: str,
    platform_name: str,
    classify: bool,
) -> int:
    written_in_url = 0
    dropped_in_url = 0
    for ci, (_, content) in enumerate(comments):
        # Clean comment content: strip reply prefix, metadata, etc.
        raw_repr = repr(content)[:80] if content is not None else "None"
        cleaned_content = clean_comment_content(content, platform=platform_key)
        if not cleaned_content:
            dropped_in_url += 1
            logger.warning(f"[{platform_key}] 评论被清洗丢弃 ci={ci + 1}/{len(comments)} raw={raw_repr}")
            continue  # skip empty/meaningless comments after cleaning

        expanded = []
        if classify and cleaned_content.strip():
            print(f"    分类评论 [{ci + 1}/{len(comments)}]...", end=" ", flush=True)
            expanded = classify_content_expanded(cleaned_content)
            tags_display = ", ".join(f"{e['tag']}-{e['sentiment']}" for e in expanded) if expanded else "/"
            print(f"{tags_display}")
        if expanded:
            for item in expanded:
                comments_sheet.append(
                    [
                        counter,
                        item["sentiment"],
                        item["tag"],
                        item["has_comparison"],
                        cleaned_content,
                        platform_name,
                    ]
                )
        else:
            comments_sheet.append([counter, "中性", "/", "否", cleaned_content, platform_name])
        counter += 1
        written_in_url += 1

    if len(comments):
        logger.info(
            f"[{platform_key}] 评论写入统计: raw={len(comments)} written={written_in_url} dropped={dropped_in_url}"
        )
    return counter


def write_post_content(
    analysis_sheet: Any,
    counter: int,
    *,
    row: dict,
    platform_name: str,
    content_display: str,
    classify_text: str,
    classify: bool,
    analyzed: dict | None,
    url: str,
) -> int:
    expanded = []
    if analyzed is not None:
        prediction = analyzed["post_label"]
        expanded = [
            {"tag": tag, "sentiment": sentiment, "has_comparison": prediction["has_comparison"]}
            for tag, sentiment in prediction["tags"].items()
        ]
    elif classify and (classify_text or "").strip():
        print("    分类正文...", end=" ", flush=True)
        expanded = classify_content_expanded(classify_text, is_post_content=True)
        tags_display = ", ".join(f"{e['tag']}-{e['sentiment']}" for e in expanded) if expanded else "/"
        print(f"{tags_display}")

    if expanded:
        for item in expanded:
            row_data = [
                counter,
                row.get("title", ""),
                platform_name,
                content_display,
                item["sentiment"],
                item["tag"],
                item["has_comparison"],
                url,
            ]
            if analyzed is not None:
                row_data.extend([analyzed["direction"], analyzed["context"]["target"]])
            analysis_sheet.append(row_data)
    else:
        row_data = [
            counter,
            row.get("title", ""),
            platform_name,
            content_display,
            "/",
            "/",
            "否",
            url,
        ]
        if analyzed is not None:
            row_data.extend([analyzed["direction"], analyzed["context"]["target"]])
        analysis_sheet.append(row_data)
    return counter + 1


def save_workbook(workbook: Any, output_dir: Path, now: datetime, agent: Any) -> Path:
    """Persist the result workbook, converting formulas for agent runs."""
    output_dir.mkdir(parents=True, exist_ok=True)
    if agent is not None:
        for sheet in workbook:
            for cells in sheet.iter_rows():
                for cell in cells:
                    if cell.data_type == "f":
                        cell.data_type = "s"
    output_filepath = output_dir / f"scrape_result_{now:%Y%m%d_%H%M%S}.xlsx"
    try:
        workbook.save(output_filepath)
        print(f"\n结果已保存: {output_filepath}")
    except PermissionError:
        alt_filepath = output_dir / f"scrape_result_{now:%Y%m%d_%H%M%S}_v2.xlsx"
        workbook.save(alt_filepath)
        print(f"\n结果已保存: {alt_filepath}")
        print("(原文件被占用，使用了备用文件名)")
    return output_filepath


def save_video_url_log(output_dir: Path, video_urls_log: list[dict], now: datetime) -> Path | None:
    if not video_urls_log:
        return None
    video_log_dir = output_dir / "video_urls"
    video_log_dir.mkdir(parents=True, exist_ok=True)
    video_log_path = video_log_dir / f"video_urls_{now:%Y%m%d_%H%M%S}.json"
    with open(video_log_path, "w", encoding="utf-8") as file:
        json.dump(video_urls_log, file, ensure_ascii=False, indent=2)
    print(f"\n视频链接已保存: {video_log_path}")
    return video_log_path
