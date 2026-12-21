"""OCR-based comment extraction for WeChat PC desktop.

Wraps RapidOCR for screenshot text recognition and provides
WeChat-specific comment parsing (nickname extraction, comment
structure recognition).
"""

import logging
import re
from pathlib import Path

logger = logging.getLogger(__name__)

# Lazy-loaded OCR engine
_ocr_engine = None


def _get_ocr():
    """Get or initialize the RapidOCR engine."""
    global _ocr_engine
    if _ocr_engine is None:
        try:
            from rapidocr_onnxruntime import RapidOCR

            _ocr_engine = RapidOCR()
        except ImportError as error:
            raise RuntimeError("rapidocr-onnxruntime 未安装。请运行: pip install rapidocr-onnxruntime") from error
    return _ocr_engine


def clean_nickname(line: str) -> str:
    """Extract nickname from a comment info line.

    Input examples:
      "专业专注施工 V 浙江 2天前"
      "胡向东&卓迈家具作者浙江3天前"
      "用户昵称 广东 刚刚"

    Strips: time suffixes, province names, "作者"/"V" markers.
    """
    # Remove time suffixes (both relative and absolute)
    line = re.sub(r"\d+天前|\d+小时前|\d+分钟前|刚刚|昨天|前天", "", line)
    line = re.sub(r"\d+月\d+日|\d+年\d+月\d+日", "", line)
    # Remove Chinese province/region names
    line = re.sub(
        r"浙江|广东|北京|上海|江苏|山东|四川|河南|湖北|湖南|福建|安徽|"
        r"辽宁|重庆|天津|河北|山西|吉林|黑龙江|江西|广西|海南|贵州|云南|"
        r"西藏|陕西|甘肃|青海|宁夏|新疆|内蒙古",
        "",
        line,
    )
    # Remove markers
    line = line.replace("作者", "").replace("V", "")
    return line.strip()


def is_comment_placeholder(text: str) -> bool:
    """Identify comment-panel UI, including OCR joined with article text."""
    compact = re.sub(r"\s+", "", text)
    if compact in {"留言", "写留言", "暂无留言", "还没有留言", "来写首评"}:
        return True
    return bool(re.match(r"^(?:还没有留言|暂无留言)[，,。！!：:、]*来写首评", compact))


def clean_comment_content(text: str) -> str:
    """Strip metadata noise from OCR comment content.

    Removes "作者赞过", time markers, province names, reply counts,
    like counts, ad markers, and other UI artifacts that OCR may pick up.
    """
    if is_comment_placeholder(text):
        return ""
    # Remove "作者赞过"
    text = text.replace("作者赞过", "")
    # Remove reply prefix: "回复XXX：" or "回复XXX:" at the start
    # (OCR may merge the reply marker into comment content)
    text = re.sub(r"^回复\s*\S+?\s*[：:]\s*", "", text)
    # Remove ad markers
    text = re.sub(r"\b广告\s*v?\b", "", text)
    # Remove time markers within content
    text = re.sub(r"\d+天前|\d+小时前|\d+分钟前|刚刚|昨天|前天", "", text)
    # Remove province names (leaked from adjacent comment headers)
    text = re.sub(
        r"浙江|广东|北京|上海|江苏|山东|四川|河南|湖北|湖南|福建|安徽|"
        r"辽宁|重庆|天津|河北|山西|吉林|黑龙江|江西|广西|海南|贵州|云南|"
        r"西藏|陕西|甘肃|青海|宁夏|新疆|内蒙古",
        "",
        text,
    )
    # Remove reply count markers ("4条回复", "7条回复v" etc.)
    text = re.sub(r"\d+条回复\s*v?", "", text)
    # Remove isolated like counts (standalone 1-3 digit numbers)
    text = re.sub(r"\b\d{1,3}\b", "", text)
    # Remove standalone "V" marker
    text = re.sub(r"\bV\b", "", text)
    # Remove ad-like phrases
    text = re.sub(r"低至[\d.]+元.*?(?:\s|$)", "", text)
    text = re.sub(r"先运后付", "", text)
    # Collapse whitespace
    text = re.sub(r"\s+", " ", text).strip()
    # Remove leading/trailing punctuation noise
    text = text.strip("，,.。、· \t")
    return text


def parse_ocr_comments(lines: list[str]) -> list[tuple[str, str]]:
    """Parse OCR output lines into (nickname, comment_text) pairs.

    Expected comment panel structure from WeChat:
      - Comment count header (e.g. "评论 4")
      - Author caption block (skipped on first occurrence)
      - Commenter info line: nickname + time/location markers
      - Comment content line(s)
      - "回复" / "作者赞过" / "写留言" buttons (skipped)
    """
    # An empty-panel prompt means neighbouring article/date OCR is not comments.
    if any(
        is_comment_placeholder(line) and "首评" in re.sub(r"\s+", "", line) and "留言" in re.sub(r"\s+", "", line)
        for line in lines
    ):
        return []

    # Metadata lines to skip (not comment content)
    _SKIP_CONTENT = frozenset(
        {
            "回复",
            "评论",
            "写留言",
            "作者赞过",
            "视频号",
            "搜索",
            "添加评论",
            "暂无评论",
            "广告",
            "进入小程序",
            "首评",
        }
    )

    # Time markers for commenter info lines: relative time + absolute dates
    _TIME_RE = re.compile(
        r"\d+天前|\d+小时前|\d+分钟前|刚刚|昨天|前天"
        r"|\d+月\d+日"
        r"|\d+年\d+月\d+日"
    )
    # Province names — WeChat commenter info lines often show "昵称 省份"
    _PROVINCE_RE = re.compile(
        r"浙江|广东|北京|上海|江苏|山东|四川|河南|湖北|湖南|福建|安徽|"
        r"辽宁|重庆|天津|河北|山西|吉林|黑龙江|江西|广西|海南|贵州|云南|"
        r"西藏|陕西|甘肃|青海|宁夏|新疆|内蒙古"
    )

    def _is_commenter_line(line: str) -> bool:
        """Check if a line looks like a commenter info line (nickname + meta)."""
        return "作者" in line or "V" in line or bool(_TIME_RE.search(line)) or bool(_PROVINCE_RE.search(line))

    comments = []
    skip_author_caption = True
    i = 0

    while i < len(lines):
        line = lines[i]

        # Skip header / navigation / UI text
        if re.match(r"^(评论|留言)\s*\d", line) or line in _SKIP_CONTENT or is_comment_placeholder(line):
            i += 1
            continue

        # Detect commenter info line
        is_commenter = _is_commenter_line(line)

        if is_commenter:
            # First author line is the video/post caption — skip it
            if "作者" in line and skip_author_caption:
                skip_author_caption = False
                i += 1
                while i < len(lines):
                    next_line = lines[i]
                    if _is_commenter_line(next_line) and "作者" not in next_line:
                        break
                    i += 1
                continue

            # Extract nickname
            nickname = clean_nickname(line)

            # Collect content lines (until next commenter info or UI marker)
            content_lines = []
            i += 1
            while i < len(lines):
                next_line = lines[i]
                # Stop at next commenter
                if _is_commenter_line(next_line):
                    break
                # Stop at UI markers
                if (
                    next_line in _SKIP_CONTENT
                    or re.match(r"^(评论|留言)\s*\d", next_line)
                    or is_comment_placeholder(next_line)
                ):
                    i += 1
                    continue
                content_lines.append(next_line)
                i += 1

            content = clean_comment_content(" ".join(content_lines))
            if content and nickname:
                comments.append((nickname, content))
        else:
            i += 1

    return comments


# ── Cross-screen fragment splicing ────────────────────────────────

_MIN_OVERLAP = 8  # minimum chars for tail↔head overlap to be spliced
_MIN_SIMILAR_LCS = 12  # minimum LCS length for near-duplicate detection


def _normalize_nickname(nick: str) -> str:
    """Normalize OCR-variant nicknames for matching.

    Removes whitespace and trailing garbage characters that OCR
    often appends (e.g. ``㎡``, ``≤``, ``營``, ``@``, stray digits).
    """
    nick = nick.strip()
    # Remove whitespace
    nick = re.sub(r"\s+", "", nick)
    # Strip trailing non-letter/non-Chinese garbage (OCR artifacts)
    # Keep: Chinese chars (一-鿿), ASCII letter/digit, common punct
    nick = re.sub(r"[^\w一-鿿㐀-䶿●•·、。，！？：；（）「」【】《》…～]+$", "", nick)
    return nick


def _content_lcs_ratio(a: str, b: str) -> float:
    """Longest-common-subsequence ratio between two strings (0.0–1.0).

    Used for fuzzy dedup of near-duplicate OCR readings.
    """
    if not a or not b:
        return 0.0
    # Simple greedy LCS (fast enough for comment-length strings)
    m, n = len(a), len(b)
    if m > n:
        a, b = b, a
        m, n = n, m
    # Use two-row DP for memory efficiency
    prev = [0] * (n + 1)
    for i in range(1, m + 1):
        curr = [0] * (n + 1)
        for j in range(1, n + 1):
            if a[i - 1] == b[j - 1]:
                curr[j] = prev[j - 1] + 1
            else:
                curr[j] = max(prev[j], curr[j - 1])
        prev = curr
    return prev[n] / max(m, n)


def _content_prefix_match(a: str, b: str) -> int:
    """Return length of the longest common prefix between a and b."""
    n = min(len(a), len(b))
    for i in range(n):
        if a[i] != b[i]:
            return i
    return n


def _try_splice(a: str, b: str) -> str | None:
    """Try to splice two same-nickname comment fragments into one.

    ``a`` is a fragment from an earlier screen (seen first), ``b`` is
    from a later screen.  Returns the spliced result or None when the
    two fragments appear to be *different* comments by the same person
    (no meaningful overlap).

    Merging rules (in order):
      1. a == b after stripping → pure dedup
      2. b starts with a → b is a superset
      3. a starts with b → a already contains b
      4. High LCS ratio (>0.75) → take the longer one
      5. a's tail overlaps b's head (>={_MIN_OVERLAP} chars) → splice
    """
    a, b = a.strip(), b.strip()
    if not a or not b:
        return None
    if a == b:
        return a
    if b.startswith(a):
        return b
    if a.startswith(b):
        return a

    # Near-duplicate detection: same short content with minor OCR noise
    if len(a) < 40 and len(b) < 40:
        prefix = _content_prefix_match(a, b)
        if prefix >= 6 and prefix >= min(len(a), len(b)) * 0.6:
            return a if len(a) >= len(b) else b

    # Near-duplicate for longer content
    if _content_lcs_ratio(a, b) > 0.75:
        return a if len(a) >= len(b) else b

    # Find the longest overlap: a's suffix == b's prefix
    max_check = min(len(a), len(b)) - 1
    for k in range(max_check, _MIN_OVERLAP - 1, -1):
        if a[-k:] == b[:k]:
            return a + b[k:]

    return None


def merge_comment_fragments(
    pairs: list[tuple[str, str]],
) -> list[tuple[str, str]]:
    """Merge cross-screen fragments + deduplicate near-duplicate comments.

    Walks ``pairs`` in screen order, using nickname-normalized matching
    to handle OCR nickname variations (trailing junk, spacing).

    Pass 1: nickname-based splice (same as before, with normalized nicks).
    Pass 2: content-based dedup — remove near-duplicates with very
            similar content (LCS ratio > 0.75 or long common prefix).
    """
    # ── Pass 1: nickname-based merge ──
    result: list[tuple[str, str]] = []

    for nick, content in pairs:
        norm_nick = _normalize_nickname(nick)
        merged = False
        for j in range(len(result) - 1, -1, -1):
            rnick, rcontent = result[j]
            if _normalize_nickname(rnick) != norm_nick:
                continue
            spliced = _try_splice(rcontent, content)
            if spliced is not None:
                if len(spliced) > len(rcontent):
                    result[j] = (rnick, spliced)
                merged = True
                break
            # Same nickname but different comment — stop scan
            break
        if not merged:
            result.append((nick, content))

    # ── Pass 2: content-based near-duplicate dedup ──
    deduped: list[tuple[str, str]] = []
    for nick, content in result:
        is_dup = False
        for j, (dnick, dcontent) in enumerate(deduped):
            # Only check same or similar nicknames
            if _normalize_nickname(nick) != _normalize_nickname(dnick):
                continue
            # Exact match → dup
            if content.strip() == dcontent.strip():
                is_dup = True
                break
            # Near-duplicate: one contains the other
            if content in dcontent or dcontent in content:
                if len(content) > len(dcontent):
                    deduped[j] = (nick, content)
                is_dup = True
                break
            # High LCS ratio → near-duplicate, keep longer
            if _content_lcs_ratio(content, dcontent) > 0.75:
                if len(content) > len(dcontent):
                    deduped[j] = (nick, content)
                is_dup = True
                break
        if not is_dup:
            deduped.append((nick, content))

    return deduped


class WechatOcr:
    """OCR extraction for WeChat comment screenshots."""

    def __init__(self):
        self._ocr = None

    def _ensure_engine(self):
        if self._ocr is None:
            self._ocr = _get_ocr()

    def extract_text(self, image_path: str | Path) -> list[str]:
        """Run OCR on an image file. Returns list of recognized text lines."""
        self._ensure_engine()
        result, _ = self._ocr(str(image_path))
        if not result:
            return []
        return [line[1].strip() for line in result if line[1].strip()]

    def extract_text_with_boxes(self, image_path: str | Path) -> list[dict]:
        """Run OCR and return text WITH bounding-box positions.

        Returns list of dicts:
          {text, cx, cy} — cx/cy are the center of the text box,
          relative to the image origin (top-left = 0,0).
        """
        self._ensure_engine()
        result, _ = self._ocr(str(image_path))
        return self._boxes_from_result(result)

    def extract_text_with_boxes_from_image(self, image) -> list[dict]:
        """Run OCR directly on a PIL Image (no file I/O)."""
        import numpy as np

        self._ensure_engine()
        arr = np.array(image.convert("RGB"))
        result, _ = self._ocr(arr)
        return self._boxes_from_result(result)

    @staticmethod
    def _boxes_from_result(result) -> list[dict]:
        if not result:
            return []
        items = []
        for bbox, text, _confidence in result:
            text = text.strip() if text else ""
            if not text:
                continue
            xs = [p[0] for p in bbox]
            ys = [p[1] for p in bbox]
            items.append(
                {
                    "text": text,
                    "cx": round(sum(xs) / len(xs)),
                    "cy": round(sum(ys) / len(ys)),
                    "top": min(ys),
                    "bottom": max(ys),
                    "left": min(xs),
                    "right": max(xs),
                }
            )
        return items

    def extract_comments(self, image_path: str | Path) -> list[tuple[str, str]]:
        """Run OCR on a screenshot and parse into (nickname, text) pairs."""
        lines = self.extract_text(image_path)
        return parse_ocr_comments(lines)
