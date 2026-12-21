import hashlib
import json
import math
import re
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit

import config

SENTIMENTS = ("正面", "中性", "负面")
UNKNOWN = "unknown"
DEFAULT_EVALUATION_WEIGHTS = {"direction_accuracy": 20, "tag_f1": 30, "tag_sentiment_f1": 40, "comparison_accuracy": 10}
EVALUATION_LABELS = {
    "direction_accuracy": "整帖方向准确率",
    "tag_f1": "标签 F1",
    "tag_sentiment_f1": "标签与情感联合 F1",
    "comparison_accuracy": "比较准确率",
    "target_accuracy": "帖子对象准确率",
    "comment_target_accuracy": "评论对象准确率",
    "comment_direction_accuracy": "评论方向准确率",
}


def validate_evaluation_weights(value):
    if (
        not isinstance(value, dict)
        or set(value) - EVALUATION_LABELS.keys()
        or any(
            type(weight) not in (int, float) or not 0 <= weight <= 100 or not math.isfinite(weight)
            for weight in value.values()
        )
        or not any(value.values())
    ):
        raise ValueError("评测权重必须使用已知指标，每项为 0 至 100，且至少一项大于 0")
    return {key: value[key] for key in EVALUATION_LABELS if value.get(key)}


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def post_key(url: str) -> str:
    """Group URL variants of the same post without dropping identifying query fields."""
    parts = urlsplit(url)
    if parts.scheme not in {"http", "https"} or not parts.hostname:
        return url
    tracking = {"from", "source", "spm", "share_from", "share_source", "share_token", "xsec_token", "xsec_source"}
    query = sorted(
        (key, value)
        for key, value in parse_qsl(parts.query, keep_blank_values=True)
        if key.casefold() not in tracking and not key.casefold().startswith("utm_")
    )
    host = parts.netloc.casefold().removeprefix("www.")
    path = parts.path.rstrip("/")
    hostname = parts.hostname.casefold()
    if hostname in {"toutiao.com", "www.toutiao.com", "m.toutiao.com"}:
        article = re.fullmatch(r"/(?:article/|i)([0-9]+)", path)
        if article:
            return f"toutiao.com/article/{article[1]}?"
    if hostname in {"xiaohongshu.com", "www.xiaohongshu.com", "m.xiaohongshu.com"}:
        note = re.fullmatch(r"/(?:explore|discovery/item)/([0-9a-fA-F]{24})", path)
        if note:
            return f"xiaohongshu.com/explore/{note[1].lower()}?"
    return f"{host}{path}?{urlencode(query)}"


def load_directions(path: str | Path) -> dict:
    return validate_directions(json.loads(Path(path).read_text(encoding="utf-8-sig"))["directions"])


def source_url(post):
    url = post.get("url")
    identifier = post.get("id")
    if not url and isinstance(identifier, str) and re.fullmatch(r"[\w.-]{1,120}", identifier):
        return f"local:{identifier}"
    return url


def post_keys(post):
    return {post_key(url) for url in (post["url"], post.get("resolved_url")) if url}


def source_aliases(posts):
    aliases = {}
    for post in posts:
        if post.get("resolved_url"):
            aliases.setdefault(post_key(post["url"]), post["resolved_url"])
    return aliases


def routing_spec(direction):
    spec = {key: direction[key] for key in ("name", "description", "target")}
    if direction.get("routing_criteria"):
        spec["routing_criteria"] = direction["routing_criteria"]
    return spec


def validate_directions(directions: dict) -> dict:
    if not isinstance(directions, dict) or not directions or UNKNOWN in directions:
        raise ValueError("directions 必须配置至少一个方向，unknown 为保留名称")
    for key, direction in directions.items():
        if not key or not isinstance(direction, dict):
            raise ValueError("方向配置无效")
        for field in ("name", "description", "target"):
            if not isinstance(direction.get(field), str) or not direction[field].strip():
                raise ValueError(f"方向 {key} 缺少 {field}")
        tags = direction.get("tags")
        if (
            not isinstance(tags, dict)
            or not tags
            or any(
                not tag.strip() or not isinstance(definition, str) or not definition.strip()
                for tag, definition in tags.items()
            )
        ):
            raise ValueError(f"方向 {key} 的 tags 必须包含标签及其定义")
        for field in ("criteria", "routing_criteria", "comment_routing_criteria"):
            criteria = direction.get(field, [])
            if not isinstance(criteria, list) or not all(isinstance(item, str) and item.strip() for item in criteria):
                raise ValueError(f"方向 {key} 的 {field} 必须是规则列表")
    return directions


def schema_version(direction: dict) -> str:
    return hashlib.sha256(encode(direction).encode()).hexdigest()


def validate_label(value: dict, direction: dict) -> dict:
    if not isinstance(value, dict) or not isinstance(value.get("tags"), dict):
        raise ValueError("需要标签到情感的映射")
    tags = value["tags"]
    if any(tag not in direction["tags"] or sentiment not in SENTIMENTS for tag, sentiment in tags.items()):
        raise ValueError("含有未配置的标签或无效的情感")
    comparison = value.get("has_comparison", "否")
    if comparison not in ("是", "否"):
        raise ValueError("比较字段必须为是或否")
    return {"tags": tags, "has_comparison": comparison}


def default_db() -> Path:
    return config.OUTPUT_DIR / "analysis_agent.sqlite"
