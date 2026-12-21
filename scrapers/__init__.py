import re
import sys
from pathlib import Path
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).parent.parent))

from config import PLATFORM_PATTERNS


def match_platform(url: str) -> str | None:
    """Return platform key for a URL, or None if unsupported."""
    if not url:
        return None
    try:
        parts = urlsplit(url)
        host = parts.hostname or ""
    except ValueError:
        return None
    for platform, patterns in PLATFORM_PATTERNS.items():
        for pattern in patterns:
            domain, separator, path = pattern.partition("/")
            if (host == domain or host.endswith("." + domain)) and (
                not separator or parts.path == f"/{path}" or parts.path.startswith(f"/{path}/")
            ):
                return platform
    return None


# 每个内置平台"真实帖子详情页"的 path 白名单（re.fullmatch，path 已去尾部斜杠）。
# 目的是把搜索引擎返回的聚合页/发现页/中转页（如微博 /2/detail/<id>）挡在底表之外，
# 只保留各平台 scraper 真正能采集到评论的详情链接。
POST_PATH_PATTERNS: dict[str, list[str]] = {
    "douyin": [
        r"/video/\d+",
        r"/note/\d+",
        r"/share/video/\d+",
        r"/share/note/\d+",
    ],
    "xiaohongshu": [
        r"/explore/[0-9a-fA-F]{24}",
        r"/item/[0-9a-fA-F]{24}",
        r"/discovery/item/[0-9a-fA-F]{24}",
    ],
    "wechat": [
        r"/s",
        r"/s/.+",
    ],
    "wechat_channels": [
        r"/sph/.+",
        r"/feed/.+",
    ],
    "toutiao": [
        r"/article/\d+",
        r"/video/\d+",
        r"/w/\d+",
        r"/microapp/\d+",
        r"/i\d+",
        r"/a\d+",
    ],
    "weibo": [
        r"/status/[A-Za-z0-9]+",
        r"/\d+/[A-Za-z0-9]+",
    ],
    "bilibili": [
        r"/video/BV[A-Za-z0-9]{10}",
        r"/video/av\d+",
        r"/bangumi/play/[A-Za-z0-9]+",
    ],
}


def valid_post_url(url: str) -> bool:
    """Return True if the URL is a collectable post detail page.

    Built-in platforms are checked against their detail-path whitelist, so search
    engines' aggregation/discovery pages (e.g. weibo.com/2/detail/<id>) are rejected.
    Unknown platforms pass through unchanged — they are handled by the generic
    public-web scraper or the source catalog, not by a platform scraper.
    """
    platform = match_platform(url)
    if platform is None:
        return True
    try:
        path = urlsplit(url).path.rstrip("/") or "/"
    except ValueError:
        return False
    patterns = POST_PATH_PATTERNS.get(platform, [])
    return any(re.fullmatch(pattern, path) for pattern in patterns)
