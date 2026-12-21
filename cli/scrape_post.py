"""Per-post processing: video handling, classification, Excel rows and status."""

import asyncio
import logging
from pathlib import Path
from typing import Any

from cli.scrape_records import write_agent_comments, write_classic_comments, write_post_content
from scrapers.comment_cleaner import clean_comment_content

logger = logging.getLogger("scraper")


class PostProcessor:
    """Turns one scraper result into workbook rows and a checkpoint entry."""

    def __init__(
        self,
        comments_sheet: Any,
        analysis_sheet: Any,
        *,
        agent: Any,
        video_processor: Any,
        classify: bool,
        output_dir: Path,
    ) -> None:
        self.comments_sheet = comments_sheet
        self.analysis_sheet = analysis_sheet
        self.agent = agent
        self.video_processor = video_processor
        self.classify = classify
        self.output_dir = output_dir
        self.comment_counter = 1
        self.analysis_counter = 1
        self.video_urls_log: list[dict] = []

    async def process(self, result: dict, row: dict, platform_key: str, platform_name: str) -> dict:
        url = row["url"]
        if not row["title"] and result.get("title"):
            row["title"] = result["title"]
        post_content = result.get("post_content", "")
        comments = result.get("comments", [])
        count = len(comments)

        video_url = result.get("video_url")
        if video_url:
            self.video_urls_log.append({"url": url, "video_url": video_url, "platform": platform_key})
            print(f"    [视频] {video_url[:80]}")

        video_result = self._process_video(result, url, platform_key)

        # Determine content display for Sheet 3.
        # transcription 来源：抖音走 video_processor；
        # 视频号由 scrape() 经 parse_narration 自带 result["narration"]
        # （OCR 评论后在线解析，替代录屏）
        transcription = ""
        video_summary = ""
        if video_result and video_result["status"] in ("success", "no_analysis", "analysis_failed"):
            transcription = video_result.get("transcription", "")
            video_summary = video_result.get("summary", "")
        if not transcription and result.get("narration"):
            transcription = result["narration"]

        analyzed = None
        video_incomplete = (
            video_result is not None
            and not transcription
            and (
                video_result.get("status") == "download_failed"
                or video_result.get("transcription_status") in {"failed", "truncated"}
            )
        )
        if self.agent:
            post = {
                "url": url,
                "title": row["title"],
                "platform": platform_key,
                "resolved_url": result.get("resolved_url", ""),
                "body": post_content or "",
                "narration": transcription or "",
                "comment_warning": result.get("comment_warning", ""),
                "comments_confirmed_empty": result.get("comments_confirmed_empty", False),
                "transcription_incomplete": video_incomplete,
                "collected_comment_count": count,
            }
            cleaned = [clean_comment_content(text, platform=platform_key) for _, text in comments]
            analyzed = await asyncio.to_thread(self.agent.analyze_post, post, [text for text in cleaned if text])
            self.comment_counter = write_agent_comments(
                self.comments_sheet,
                self.comment_counter,
                analyzed,
                url=url,
                platform_name=platform_name,
            )
        else:
            self.comment_counter = write_classic_comments(
                self.comments_sheet,
                self.comment_counter,
                comments,
                platform_key=platform_key,
                platform_name=platform_name,
                classify=self.classify,
            )

        parts = []
        if post_content:
            parts.append(f"正文：{post_content}")
        if transcription:
            parts.append(f"口播：{transcription}")
        if parts:
            content_display = "\n".join(parts)
        elif video_result:
            content_display = f"{video_result['label']}\n\n{video_summary}" if video_result.get("label") else ""
        else:
            content_display = ""

        # Use transcription for tagging if available, fallback to summary/post
        if transcription:
            classify_text = transcription
        elif video_result and video_result["status"] == "success":
            classify_text = video_summary
        else:
            classify_text = post_content

        if content_display:
            self.analysis_counter = write_post_content(
                self.analysis_sheet,
                self.analysis_counter,
                row=row,
                platform_name=platform_name,
                content_display=content_display,
                classify_text=classify_text,
                classify=self.classify,
                analyzed=analyzed,
                url=url,
            )

        warnings = [result.get("comment_warning", "")]
        if analyzed is not None:
            warnings.append(analyzed["error"])
            if analyzed.get("post_label_error"):
                warnings.append("正文或口播的标签分析失败")
            if video_incomplete:
                warnings.append("口播提取失败，可续跑")
            pending = sum(bool(record["error"]) for record in analyzed["records"])
            if pending:
                warnings.append(f"{pending} 条评论分析待复核")
        warning = "，".join(value for value in warnings if value)
        if analyzed is not None:
            # A successful out-of-scope decision already has a durable review record.
            analysis_complete = (
                not result.get("comment_warning")
                and not video_incomplete
                and (
                    analyzed["error"] in {"", "方向待确认"}
                    and all(record["error"] in {"", "方向待确认"} for record in analyzed["records"])
                )
            )
        else:
            analysis_complete = False

        if warning:
            status = "部分抓取" if count else "待诊断"
        else:
            status = "已恢复" if result.get("comments_recovered") else "成功"
        print(f"{status} ({count}条评论)" + (f" - {warning}" if warning else ""))

        return {
            "platform": platform_key,
            "title": row["title"],
            "url": url,
            "status": status,
            "comment_count": count,
            "error": warning,
            "analysis_complete": analysis_complete,
            "snapshot_id": analyzed["snapshot_id"] if analyzed is not None else None,
        }

    def _process_video(self, result: dict, url: str, platform_key: str) -> dict | None:
        if not (self.video_processor and result.get("video_url")):
            return None
        print("    处理视频...", end=" ", flush=True)
        audio_url = result.get("audio_url")
        video_result = self.video_processor.process_video(
            result["video_url"], audio_url, analyze=self.classify and not self.agent
        )
        if video_result["status"] not in ("success", "no_analysis"):
            print("跳过")
            return video_result
        print(video_result["label"])
        audio_b64 = video_result.get("audio_base64")
        if audio_b64:
            self._save_audio_base64(audio_b64, url, platform_key)
        return video_result

    def _save_audio_base64(self, audio_b64: str, url: str, platform_key: str) -> None:
        try:
            audio_dir = self.output_dir / "audio_base64"
            audio_dir.mkdir(parents=True, exist_ok=True)
            serial = url.split("/")[-1].split("?")[0][:20]
            audio_file = audio_dir / f"{platform_key}_{serial}.txt"
            with open(audio_file, "w", encoding="utf-8") as file:
                file.write(audio_b64)
            print(f"    [音频base64] 已保存到 {audio_file.name}")
        except Exception as e:
            logger.warning(f"Failed to save audio base64: {e}")
