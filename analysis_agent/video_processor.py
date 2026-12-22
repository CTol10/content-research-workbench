"""Video processing pipeline: download -> MiMo-v2.5 video understanding."""

import base64
import hashlib
import logging
import os
import re
import tempfile
from pathlib import Path
from urllib.parse import urljoin

import httpx

import config
from analysis_agent.model_http import post_json
from scrapers.url_safety import validate_public_url

logger = logging.getLogger(__name__)
REDIRECT_STATUSES = {301, 302, 303, 307, 308}


def _redirect_target(response, current: str) -> str:
    location = response.headers.get("location")
    if not location:
        raise ValueError("下载重定向缺少地址")
    return urljoin(current, location)


# 模型对「整段音频/视频无人口播（仅 BGM/音乐/环境音）」的约定返回值
_NO_NARRATION_MARKERS = {
    "无口播",
    "无口播。",
    "无旁白",
    "无解说",
    "无",
    "没有口播",
    "没有人声",
    "（无口播）",
    "(无口播)",
    "无口播内容",
    "视频中无口播",
    "音频中无口播",
}


class VideoProcessor:
    def __init__(self):
        self.temp_dir = config.VIDEO_TEMP_DIR
        self.temp_dir.mkdir(parents=True, exist_ok=True)
        self.last_audio_base64 = None  # audio base64 from last process_video call
        self._ffmpeg_exe: str | None = None
        self._last_transcription_finish_reason: str | None = None
        self._last_transcription_status: str | None = None
        try:
            import imageio_ffmpeg

            self._ffmpeg_exe = imageio_ffmpeg.get_ffmpeg_exe()
        except Exception as e:
            logger.error(f"ffmpeg not available (imageio_ffmpeg): {e}")

    @staticmethod
    def get_ffmpeg_path() -> str | None:
        """Resolve the bundled ffmpeg executable. Returns None if unavailable.

        口播链路（抽音频 / DASH 转码）强依赖 ffmpeg；打包成 exe 后若
        imageio_ffmpeg 二进制未随包分发，这里会返回 None——必须在启动
        预检时暴露，而不是运行中静默失败。
        """
        try:
            import imageio_ffmpeg

            return imageio_ffmpeg.get_ffmpeg_exe()
        except Exception as e:
            logger.error(f"ffmpeg not available (imageio_ffmpeg): {e}")
            return None

    def download_video(self, url: str, referer: str | None = None) -> str | None:
        """Download video to temp directory. Returns file path or None on failure.

        依次尝试三种请求形态：原 Referer → 平台 Referer（douyin/xhs 等站内
        短链要求）→ 无 Referer，提高 CDN 下载成功率。
        """
        url_hash = hashlib.md5(url.encode()).hexdigest()[:8]
        ext = ".mp4"
        for e in config.VIDEO_EXTENSIONS:
            if e in url.lower():
                ext = e
                break
        if ext == ".m3u8":
            # m3u8 是 HLS 播放列表清单，httpx 只能下载到几百字节的索引文件，
            # 无法作为视频送转录——明确失败并记录，避免下游静默产出垃圾数据。
            logger.warning(f"m3u8 stream URL not supported for download: {url[:80]}")
            return None
        video_path = str(self.temp_dir / f"video_{url_hash}{ext}")

        from urllib.parse import urlparse

        parsed = urlparse(url)
        fallback_referer = f"{parsed.scheme}://{parsed.hostname}/"
        candidates = (
            [{"Referer": referer}]
            if referer
            else [
                {"Referer": fallback_referer},
                {},
                {"Referer": "https://www.douyin.com/"},
            ]
        )

        for idx, extra_headers in enumerate(candidates):
            headers = {"User-Agent": config.DEFAULT_USER_AGENT, **extra_headers}
            result = self._download_to(url, video_path, headers)
            if result:
                return video_path
            logger.info(f"Video download attempt {idx + 1}/{len(candidates)} failed, retrying with different headers")

        logger.warning(f"Video download failed after {len(candidates)} attempts: {url[:80]}")
        if os.path.exists(video_path):
            os.unlink(video_path)
        return None

    def _download_to(self, url: str, video_path: str, headers: dict) -> bool:
        """Single download attempt. Returns True on success."""
        try:
            current = url
            validate_public_url(current)
            with httpx.Client(timeout=config.VIDEO_DOWNLOAD_TIMEOUT, follow_redirects=False, headers=headers) as client:
                for _ in range(5):
                    validate_public_url(current)
                    with client.stream("GET", current) as response:
                        if response.status_code in REDIRECT_STATUSES:
                            current = _redirect_target(response, current)
                            continue
                        response.raise_for_status()

                        content_type = response.headers.get("content-type", "")
                        if "text/html" in content_type:
                            logger.warning(f"Video URL returned HTML (likely blocked): {content_type}")
                            return False

                        content_length = response.headers.get("content-length")
                        if content_length:
                            size_mb = int(content_length) / (1024 * 1024)
                            if size_mb > config.MAX_VIDEO_SIZE_MB:
                                logger.warning(f"Video too large: {size_mb:.1f}MB > {config.MAX_VIDEO_SIZE_MB}MB limit")
                                return False

                        downloaded = 0
                        max_bytes = config.MAX_VIDEO_SIZE_MB * 1024 * 1024
                        with open(video_path, "wb") as f:
                            for chunk in response.iter_bytes(chunk_size=8192):
                                downloaded += len(chunk)
                                if downloaded > max_bytes:
                                    logger.warning("Video download exceeded size limit, aborting")
                                    f.close()
                                    os.unlink(video_path)
                                    return False
                                f.write(chunk)

                    logger.info(f"Video downloaded: {video_path} ({downloaded / 1024 / 1024:.1f}MB)")
                    return True
            logger.warning("Video download exceeded redirect limit")
            return False

        except Exception as e:
            logger.warning(f"Video download failed: {e}")
            if os.path.exists(video_path):
                os.unlink(video_path)
            return False

    def _video_to_base64(self, video_path: str) -> str | None:
        """Encode video file to base64 data URL. Returns None if too large."""
        size_mb = os.path.getsize(video_path) / (1024 * 1024)
        if size_mb > config.VIDEO_BASE64_MAX_MB:
            logger.warning(f"Video too large for base64: {size_mb:.1f}MB > {config.VIDEO_BASE64_MAX_MB}MB limit")
            return None

        with open(video_path, "rb") as f:
            data = f.read()

        # Determine MIME type from extension
        ext = Path(video_path).suffix.lower()
        mime_map = {".mp4": "video/mp4", ".webm": "video/webm", ".ts": "video/mp2t"}
        mime = mime_map.get(ext, "video/mp4")

        b64 = base64.b64encode(data).decode("utf-8")
        logger.info(f"Video encoded to base64: {len(b64) / 1024 / 1024:.1f}MB")
        return f"data:{mime};base64,{b64}"

    VIDEO_ANALYSIS_PROMPT = """你是一个视频内容分析助手。请观看视频并生成简洁的内容分析。

要求：
1. 用一句话概括视频的核心内容
2. 识别视频拍摄的对象（如：客房、大堂、餐厅、泳池、酒店外观等）
3. 提取关键信息点

请严格返回以下格式，不要添加其他内容：
拍摄对象：[对象]
内容摘要：[一句话总结]
关键信息：[要点1, 要点2, ...]

示例：
输出：
拍摄对象：客房
内容摘要：展示青禾酒店客房的面积、装修风格和床品体验
关键信息：房间约40平，中式禅意装修，床品舒适"""

    def _analyze_with_mimo(self, video_path: str) -> dict | None:
        """Analyze video using MiMo-v2.5 video understanding. Returns parsed dict or None."""
        if not config.MIMO_API_KEY:
            logger.warning("MIMO_API_KEY not set, skipping video analysis")
            return None

        video_data = self._video_to_base64(video_path)
        if not video_data:
            return None

        for attempt in range(3):
            try:
                data = post_json(
                    f"{config.MIMO_BASE_URL}/chat/completions",
                    headers={
                        "Authorization": f"Bearer {config.MIMO_API_KEY}",
                        "Content-Type": "application/json",
                    },
                    payload={
                        "model": config.MIMO_MODEL,
                        "messages": [
                            {
                                "role": "user",
                                "content": [
                                    {
                                        "type": "video_url",
                                        "video_url": {
                                            "url": video_data,
                                            "fps": 2,
                                            "media_resolution": "default",
                                        },
                                    },
                                    {
                                        "type": "text",
                                        "text": self.VIDEO_ANALYSIS_PROMPT,
                                    },
                                ],
                            },
                        ],
                        "temperature": 0.1,
                        "max_tokens": 300,
                        # 关闭思考模式（同 classifier.py 约定）：MiMo 思考输出会进
                        # reasoning_content 且混入时间戳/说话人标记/臆想内容，污染口播
                        "thinking": {"type": "disabled"},
                    },
                    timeout=120,
                    model=config.MIMO_MODEL,
                    endpoint="video_analysis",
                    max_attempts=1,
                )
                content = data["choices"][0]["message"]["content"]
                return self._parse_summary(content)

            except Exception as e:
                logger.warning(f"MiMo analysis failed (attempt {attempt + 1}): {e}")
                if attempt < 2:
                    continue

        logger.warning("All MiMo analysis attempts failed")
        return None

    def _transcribe_with_mimo(self, video_path: str) -> str | None:
        """Transcribe video audio using MiMo-v2.5. Falls back to video understanding for audio-less videos."""
        if not config.MIMO_API_KEY:
            logger.warning("MIMO_API_KEY not set, skipping transcription")
            return None

        # Long audio is split before transcription so the model cannot silently
        # return only the first part at its output-token limit.
        audio_path = self._extract_audio(video_path)
        if audio_path:
            try:
                result = self._transcribe_audio_file_with_mimo(audio_path)
            finally:
                self.cleanup(audio_path)
            if result:
                return result
            if self._last_transcription_status == "no_speech":
                logger.info("Audio contains no speech; skipping visual narration fallback")
            else:
                logger.error(
                    "Audio transcription failed; refusing video fallback that could return incomplete narration"
                )
            return None

        # Fallback: use MiMo video understanding for audio-less videos
        logger.info("No usable audio track; skipping narration")
        self._last_transcription_status = "no_speech"
        return None

    _BAD_TRANSCRIPTION_MARKERS = (
        "消音",
        "模糊不清",
        "听不清",
        "注：",
        "注:",
        "No output",
        "涉及敏感",
        "敏感信息",
        "无法识别",
        "无法转录",
        "（前段",
        "（消音",
        "（注",
    )

    @classmethod
    def _transcript_has_annotations(cls, text: str) -> bool:
        """检测 MiMo 是否返回了消音/标注/拒转（而非干净转录）。"""
        if not text or not text.strip():
            return True
        for m in cls._BAD_TRANSCRIPTION_MARKERS:
            if m in text:
                return True
        # 全角括号注释过多也视为标注污染
        if text.count("（") >= 2 or text.count("(") >= 3:
            return True
        return False

    # 防御性清理：模型违反提示词仍输出时间节点/说话人标记时，在代码层剥离
    _TIMESTAMP_PATTERNS = (
        # MiMo 有时使用小数秒区间并在同一行加说话人标签，例如：
        # "0.00-3.36 | 酒店测评博主: ……"。
        re.compile(
            r"(?m)^\s*\d+(?:\.\d+)?\s*[-–—~至到]\s*\d+(?:\.\d+)?"
            r"\s*(?:\|\s*)?(?:[^:：\n]{1,20}[:：]\s*)?"
        ),
        re.compile(r"[\[【（(][^\]】）)]{0,12}\d{1,2}:\d{2}(?::\d{2})?[^\]】）)]{0,12}[\]】）)]\s*"),
        re.compile(r"(?m)^\s*\d{1,2}:\d{2}(?::\d{2})?\s*[-–—~至到]\s*\d{0,2}:\d{0,2}[:\d]*\s*"),
        re.compile(r"(?m)^\s*\d{1,2}:\d{2}(?::\d{2})?\s+"),
        re.compile(r"(?m)^\s*(?:说话人?\s*\d+|Speaker\s*\d+|旁白|解说)\s*[:：]\s*"),
    )

    @classmethod
    def _strip_timestamps(cls, text: str) -> str:
        for pat in cls._TIMESTAMP_PATTERNS:
            text = pat.sub("", text)
        return text.strip()

    def _transcribe_audio_with_mimo(self, audio_data: str) -> str | None:
        """Transcribe audio using MiMo audio input."""
        self._last_transcription_finish_reason = None
        self._last_transcription_status = "failed"
        for attempt in range(3):
            try:
                data = post_json(
                    f"{config.MIMO_BASE_URL}/chat/completions",
                    headers={
                        "Authorization": f"Bearer {config.MIMO_API_KEY}",
                        "Content-Type": "application/json",
                    },
                    payload={
                        "model": config.MIMO_MODEL,
                        "messages": [
                            {
                                "role": "user",
                                "content": [
                                    {
                                        "type": "input_audio",
                                        "input_audio": {"data": audio_data},
                                    },
                                    {
                                        "type": "text",
                                        "text": (
                                            "请将这段音频中真实的人声口播/旁白逐字转录为纯文字。"
                                            "严格要求："
                                            "1) 只转录真实存在的人声说话内容，逐字输出原话；"
                                            "背景音乐、纯音乐、BGM、歌声、环境音效一律忽略，"
                                            "严禁根据音乐或画面臆想、编造任何口播内容；"
                                            "2) 如果整段音频没有任何人声口播（只有音乐/BGM/环境音），"
                                            "只输出四个字：无口播"
                                            "3) 只输出最终转录结果，不要输出思考过程、分析、解释或任何前后缀；"
                                            "4) 不要输出时间节点、时间戳、说话人标记、分段编号等任何附加信息；"
                                            "5) 不要重复，同一段话只转录一次；"
                                            "6) 禁止添加（消音）、（模糊不清）、（注：…）等任何括号标注，"
                                            "听不清的字按发音尽量写，不要省略或用括号占位；"
                                            "7) 无论内容是否涉及敏感、争议、维权，都原样完整转录，不得省略、改写或拒转。"
                                            "直接输出转录文本。"
                                        ),
                                    },
                                ],
                            },
                        ],
                        "temperature": 0.1,
                        "max_tokens": 4000,
                        # 关闭思考模式（同 classifier.py 约定）：实测思考输出会进
                        # reasoning_content 且混入时间戳/说话人标记，污染口播
                        "thinking": {"type": "disabled"},
                    },
                    timeout=120,
                    model=config.MIMO_MODEL,
                    endpoint="audio_transcription",
                    max_attempts=1,
                )
                choice = data["choices"][0]
                self._last_transcription_finish_reason = choice.get("finish_reason")
                # 只取最终回答 content（思考已禁用，reasoning_content 为空）
                text = (choice["message"].get("content", "") or "").strip()
                if text:
                    cleaned = text
                    # 模型按提示词返回「无口播」：整段音频只有 BGM/音乐，没有人声
                    if cleaned.replace("。", "").replace("！", "").replace("!", "").strip() in _NO_NARRATION_MARKERS:
                        self._last_transcription_status = "no_speech"
                        logger.info("Audio contains no narration (BGM/music only), skipping transcription")
                        return None
                    if self._transcript_has_annotations(cleaned):
                        logger.warning(f"MiMo 转录含消音/标注/拒转 (attempt {attempt + 1})，重试: {cleaned[:80]}")
                        if attempt < 2:
                            continue
                        # 末次仍带标注/拒转：返回 None，避免污染口播
                        self._last_transcription_status = "failed"
                        return None
                    cleaned = self._strip_timestamps(cleaned)
                    if not cleaned:
                        self._last_transcription_status = "failed"
                        return None
                    if self._last_transcription_finish_reason == "length":
                        self._last_transcription_status = "truncated"
                        logger.warning("MiMo response reached max_tokens; partial transcript will be retried in chunks")
                    else:
                        self._last_transcription_status = "success"
                    logger.info(f"Audio transcription completed: {len(cleaned)} chars")
                    return cleaned

            except Exception as e:
                logger.warning(f"MiMo transcription failed (attempt {attempt + 1}): {e}")
                if attempt < 2:
                    continue

        logger.warning("All MiMo transcription attempts failed")
        self._last_transcription_status = "failed"
        return None

    def _probe_audio_duration(self, audio_path: str) -> float | None:
        """Read audio duration from ffmpeg's input metadata."""
        ffmpeg_exe = self._ffmpeg_exe or self.get_ffmpeg_path()
        if not ffmpeg_exe:
            return None
        try:
            import subprocess

            result = subprocess.run(
                [ffmpeg_exe, "-hide_banner", "-i", audio_path],
                capture_output=True,
                text=True,
                timeout=30,
                errors="replace",
            )
            match = re.search(
                r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)",
                result.stderr or "",
            )
            if match:
                hours, minutes, seconds = match.groups()
                return int(hours) * 3600 + int(minutes) * 60 + float(seconds)
        except Exception as e:
            logger.warning(f"Unable to probe audio duration: {e}")
        return None

    def _split_audio_file(self, audio_path: str, output_dir: str, segment_seconds: int) -> list[str]:
        """Split audio into standard MP3 segments accepted by the audio API."""
        ffmpeg_exe = self._ffmpeg_exe or self.get_ffmpeg_path()
        if not ffmpeg_exe:
            return []
        import subprocess

        output_pattern = str(Path(output_dir) / "segment_%03d.mp3")
        command = [
            ffmpeg_exe,
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-i",
            audio_path,
            "-map",
            "0:a:0",
            "-vn",
            "-c:a",
            "libmp3lame",
            "-b:a",
            "96k",
            "-f",
            "segment",
            "-segment_time",
            str(segment_seconds),
            "-reset_timestamps",
            "1",
            "-segment_format",
            "mp3",
            output_pattern,
        ]
        try:
            result = subprocess.run(
                command,
                capture_output=True,
                text=True,
                timeout=300,
                errors="replace",
            )
            if result.returncode != 0:
                logger.warning(f"Audio segmentation failed: {(result.stderr or '')[-400:]}")
                return []
            return [str(p) for p in sorted(Path(output_dir).glob("segment_*.mp3"))]
        except Exception as e:
            logger.warning(f"Audio segmentation error: {e}")
            return []

    def _transcribe_audio_segment(self, audio_path: str, segment_seconds: int, depth: int = 0) -> str | None:
        """Transcribe one segment, splitting it further if MiMo hits its output cap.

        Empty string means that the segment contains no speech. None indicates
        failure, in which case callers must not return a partial transcript.
        """
        audio_data = self._audio_to_base64(audio_path)
        if not audio_data:
            return None
        text = self._transcribe_audio_with_mimo(audio_data)
        if self._last_transcription_status == "no_speech":
            return ""
        if self._last_transcription_status == "truncated":
            if depth >= 3 or segment_seconds <= 15:
                logger.error("MiMo still truncated a short audio segment; discarding partial text")
                return None
            return self._transcribe_audio_chunks(audio_path, max(15, segment_seconds // 2), depth + 1)
        if self._last_transcription_status != "success" or not text:
            return None
        return text

    def _transcribe_audio_chunks(self, audio_path: str, segment_seconds: int = 90, depth: int = 0) -> str | None:
        """Transcribe all segments in order; never return a partial set."""
        try:
            with tempfile.TemporaryDirectory(prefix="mimo_audio_chunks_", dir=str(self.temp_dir)) as chunk_dir:
                chunks = self._split_audio_file(audio_path, chunk_dir, segment_seconds)
                if not chunks:
                    return None
                logger.info(f"Transcribing long audio in {len(chunks)} segments ({segment_seconds}s each)")
                transcripts = []
                for index, chunk_path in enumerate(chunks, 1):
                    logger.info(f"Transcribing audio segment {index}/{len(chunks)}")
                    text = self._transcribe_audio_segment(chunk_path, segment_seconds, depth)
                    if text is None:
                        logger.error(
                            f"Audio segment {index}/{len(chunks)} failed; not returning an incomplete transcript"
                        )
                        return None
                    if text:
                        transcripts.append(text)
                if not transcripts:
                    self._last_transcription_status = "no_speech"
                    return None
                self._last_transcription_status = "success"
                return "\n".join(transcripts)
        except Exception as e:
            logger.warning(f"Chunked audio transcription failed: {e}")
            self._last_transcription_status = "failed"
            return None

    def _transcribe_audio_file_with_mimo(self, audio_path: str) -> str | None:
        """Transcribe audio files in chunks when long or when the output was capped."""
        duration = self._probe_audio_duration(audio_path)
        if duration is not None and duration > 120:
            logger.info(f"Long audio detected ({duration:.1f}s); using segmented transcription")
            return self._transcribe_audio_chunks(audio_path)

        audio_data = self._audio_to_base64(audio_path)
        if not audio_data:
            self._last_transcription_status = "failed"
            return None
        text = self._transcribe_audio_with_mimo(audio_data)
        if self._last_transcription_status == "truncated":
            logger.warning("MiMo hit its output token limit; retrying in audio segments")
            return self._transcribe_audio_chunks(audio_path)
        return text

    def _transcribe_video_with_mimo(self, video_path: str) -> str | None:
        """Use video understanding as an optional fallback."""
        video_data = self._video_to_base64(video_path)
        if not video_data:
            return None

        for attempt in range(3):
            try:
                data = post_json(
                    f"{config.MIMO_BASE_URL}/chat/completions",
                    headers={
                        "Authorization": f"Bearer {config.MIMO_API_KEY}",
                        "Content-Type": "application/json",
                    },
                    payload={
                        "model": config.MIMO_MODEL,
                        "messages": [
                            {
                                "role": "user",
                                "content": [
                                    {
                                        "type": "video_url",
                                        "video_url": {
                                            "url": video_data,
                                            "fps": 2,
                                            "media_resolution": "default",
                                        },
                                    },
                                    {
                                        "type": "text",
                                        "text": (
                                            "请判断视频是否包含真实口播。有人声时逐字转录原话。"
                                            "没有人声只输出：无口播。禁止根据画面编造口播。"
                                        ),
                                    },
                                ],
                            },
                        ],
                        "temperature": 0.1,
                        "max_tokens": 4000,
                        # 关闭思考模式（同 classifier.py 约定）：避免输出进
                        # reasoning_content 或混入臆想内容
                        "thinking": {"type": "disabled"},
                    },
                    timeout=120,
                    model=config.MIMO_MODEL,
                    endpoint="video_transcription",
                    max_attempts=1,
                )
                choice = data["choices"][0]
                if choice.get("finish_reason") == "length":
                    logger.error("Video transcription reached output limit; discarding incomplete narration")
                    return None
                # 只取最终回答 content（思考已禁用，reasoning_content 为空）
                text = (choice["message"].get("content", "") or "").strip()
                if text:
                    if text.replace("。", "").replace("！", "").replace("!", "").strip() in _NO_NARRATION_MARKERS:
                        logger.info("Video contains no narration, skipping transcription")
                        return None
                    text = self._strip_timestamps(text)
                    if not text:
                        return None
                    logger.info(f"Video understanding completed: {len(text)} chars")
                    return text

            except Exception as e:
                logger.warning(f"MiMo video understanding failed (attempt {attempt + 1}): {e}")
                if attempt < 2:
                    continue

        logger.warning("All MiMo video understanding attempts failed")
        return None

    def _parse_summary(self, content: str) -> dict:
        """Parse LLM response into structured dict."""
        result = {
            "拍摄对象": "酒店",
            "内容摘要": "",
            "关键信息": "",
        }

        for line in content.strip().split("\n"):
            line = line.strip()
            if line.startswith("拍摄对象："):
                result["拍摄对象"] = line.split("：", 1)[1].strip()
            elif line.startswith("内容摘要："):
                result["内容摘要"] = line.split("：", 1)[1].strip()
            elif line.startswith("关键信息："):
                result["关键信息"] = line.split("：", 1)[1].strip()

        if not result["内容摘要"]:
            result["内容摘要"] = content[:100]

        return result

    def _extract_audio(self, video_path: str) -> str | None:
        """Extract audio track from video using ffmpeg. Returns audio file path or None."""
        ffmpeg_exe = self._ffmpeg_exe or self.get_ffmpeg_path()
        if not ffmpeg_exe:
            logger.error("Audio extraction skipped: ffmpeg unavailable")
            return None
        audio_path = video_path.rsplit(".", 1)[0] + "_audio.m4a"
        try:
            import subprocess

            # Try stream copy first (fast, no re-encoding)
            cmd = [
                ffmpeg_exe,
                "-i",
                video_path,
                "-vn",
                "-c:a",
                "copy",
                audio_path,
                "-y",
            ]
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=120, errors="replace")
            if result.returncode == 0 and os.path.exists(audio_path):
                logger.info(f"Audio extracted (copy): {audio_path}")
                return audio_path

            # Fallback: re-encode to AAC (handles codec/container mismatches like MP3 in M4A)
            logger.debug("Audio copy failed, trying AAC re-encode")
            cmd = [
                ffmpeg_exe,
                "-i",
                video_path,
                "-vn",
                "-c:a",
                "aac",
                "-b:a",
                "128k",
                audio_path,
                "-y",
            ]
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=120, errors="replace")
            if result.returncode == 0 and os.path.exists(audio_path):
                logger.info(f"Audio extracted (aac): {audio_path}")
                return audio_path

            logger.warning(f"Audio extraction failed: {result.stderr[:300]}")
            return None
        except Exception as e:
            logger.warning(f"Audio extraction error: {e}")
            return None

    def _audio_to_base64(self, audio_path: str) -> str | None:
        """Encode audio file to base64 data URL."""
        size_mb = os.path.getsize(audio_path) / (1024 * 1024)
        if size_mb > 50:
            logger.warning(f"Audio too large for base64: {size_mb:.1f}MB")
            return None
        with open(audio_path, "rb") as f:
            data = f.read()
        ext = Path(audio_path).suffix.lower()
        mime_map = {".m4a": "audio/m4a", ".mp3": "audio/mpeg", ".aac": "audio/aac", ".wav": "audio/wav"}
        mime = mime_map.get(ext, "audio/m4a")
        b64 = base64.b64encode(data).decode("utf-8")
        logger.info(f"Audio encoded to base64: {len(b64) / 1024 / 1024:.1f}MB")
        return f"data:{mime};base64,{b64}"

    def download_audio(self, url: str, referer: str | None = None) -> str | None:
        """Download audio to temp directory. Returns file path or None on failure."""
        url_hash = hashlib.md5(url.encode()).hexdigest()[:8]
        ext = ".m4a"
        for e in [".mp3", ".m4a", ".aac", ".wav", ".ogg"]:
            if e in url.lower():
                ext = e
                break
        audio_path = str(self.temp_dir / f"audio_{url_hash}{ext}")

        headers = {"User-Agent": config.DEFAULT_USER_AGENT}
        if referer:
            headers["Referer"] = referer
        else:
            from urllib.parse import urlparse

            parsed = urlparse(url)
            headers["Referer"] = f"{parsed.scheme}://{parsed.hostname}/"

        try:
            current = url
            validate_public_url(current)
            with httpx.Client(timeout=config.VIDEO_DOWNLOAD_TIMEOUT, follow_redirects=False, headers=headers) as client:
                for _ in range(5):
                    validate_public_url(current)
                    with client.stream("GET", current) as response:
                        if response.status_code in REDIRECT_STATUSES:
                            current = _redirect_target(response, current)
                            continue
                        response.raise_for_status()

                        content_length = response.headers.get("content-length")
                        if content_length:
                            size_mb = int(content_length) / (1024 * 1024)
                            if size_mb > config.MAX_VIDEO_SIZE_MB:
                                logger.warning(f"Audio too large: {size_mb:.1f}MB limit")
                                return None

                        downloaded = 0
                        max_bytes = config.MAX_VIDEO_SIZE_MB * 1024 * 1024
                        with open(audio_path, "wb") as f:
                            for chunk in response.iter_bytes(chunk_size=8192):
                                downloaded += len(chunk)
                                if downloaded > max_bytes:
                                    logger.warning("Audio download exceeded size limit")
                                    f.close()
                                    os.unlink(audio_path)
                                    return None
                                f.write(chunk)

                    logger.info(f"Audio downloaded: {audio_path} ({downloaded / 1024 / 1024:.1f}MB)")
                    return audio_path
            logger.warning("Audio download exceeded redirect limit")
            return None

        except Exception as e:
            logger.warning(f"Audio download failed: {e}")
            if os.path.exists(audio_path):
                os.unlink(audio_path)
            return None

    def merge_video_audio(self, video_path: str, audio_path: str) -> str | None:
        """Merge video and audio using ffmpeg. Returns merged file path."""
        merged_path = video_path.replace(".mp4", "_merged.mp4")

        try:
            ffmpeg_exe = self._ffmpeg_exe or self.get_ffmpeg_path()
            if not ffmpeg_exe:
                logger.error("Merge skipped: ffmpeg unavailable")
                return None

            import subprocess

            cmd = [
                ffmpeg_exe,
                "-i",
                video_path,
                "-i",
                audio_path,
                "-c:v",
                "copy",
                "-c:a",
                "aac",
                "-strict",
                "experimental",
                merged_path,
                "-y",
            ]
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=120, errors="replace")

            if result.returncode == 0 and os.path.exists(merged_path):
                logger.info(f"Video and audio merged: {merged_path}")
                # Replace original
                os.replace(merged_path, video_path)
                return video_path
            else:
                logger.warning(f"FFmpeg merge failed: {result.stderr[:200]}")
                return None

        except Exception as e:
            logger.warning(f"Merge failed: {e}")
            return None

    def process_video(self, video_url: str, audio_url: str | None = None, analyze: bool = True) -> dict:
        """Full video processing pipeline.

        Args:
            video_url: Video URL
            audio_url: Separate audio URL (if video has no audio track)
            analyze: Whether to call MiMo API for analysis (False = download + audio only)

        Returns dict with keys:
            status: "success" | "download_failed" | "analysis_failed"
            label: "「拍摄XX视频」" (present on success)
            summary: str (present on success)
            key_info: str (present on success)
            audio_base64: str (present when analyze=False and audio extracted)
            transcription: str (raw transcription text)
        """
        logger.info(f"Processing video: {video_url[:80]}...")

        # Step 1: Download video
        video_path = self.download_video(video_url)
        if not video_path:
            return {"status": "download_failed"}

        # Step 1.5: Check if video has audio, merge if separate audio URL provided
        if audio_url:
            logger.info("Separate audio track detected, merging...")
            audio_path = self.download_audio(audio_url)
            if audio_path:
                self.merge_video_audio(video_path, audio_path)
                self.cleanup(audio_path)

        # Step 1.6: Transcribe audio
        transcription = self._transcribe_with_mimo(video_path)

        if not analyze:
            # Skip AI analysis: extract audio and convert to base64
            audio_b64 = None
            audio_path = self._extract_audio(video_path)
            if audio_path:
                audio_b64 = self._audio_to_base64(audio_path)
                self.cleanup(audio_path)
            self.cleanup(video_path)
            self.last_audio_base64 = audio_b64
            size_info = f"（{len(audio_b64) / 1024 / 1024:.1f}MB）" if audio_b64 else ""
            return {
                "status": "no_analysis",
                "label": "「视频已下载」",
                "summary": f"音频已提取{size_info}" if audio_b64 else "视频已下载（无音频轨道）",
                "key_info": "",
                "audio_base64": audio_b64,
                "transcription": transcription,
                "transcription_status": self._last_transcription_status,
            }

        # Step 2: Analyze with MiMo-v2.5
        result = self._analyze_with_mimo(video_path)

        # Step 3: Cleanup
        self.cleanup(video_path)

        if not result:
            return {"status": "analysis_failed", "transcription": transcription}

        return {
            "status": "success",
            "label": f"「拍摄{result['拍摄对象']}视频」",
            "summary": result["内容摘要"],
            "key_info": result["关键信息"],
            "transcription": transcription,
        }

    def cleanup(self, *files):
        """Remove temporary files."""
        for f in files:
            if f and os.path.exists(f):
                try:
                    os.unlink(f)
                    logger.debug(f"Cleaned up: {f}")
                except Exception as e:
                    logger.warning(f"Failed to clean up {f}: {e}")
