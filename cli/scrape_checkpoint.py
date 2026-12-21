"""Checkpoint loading and persistence for resumable scraping."""

import json
import logging
from pathlib import Path
from typing import Any

logger = logging.getLogger("scraper")


def agent_checkpoint_path(output_dir: Path, agent: Any, process_video: bool) -> Path:
    import config
    from analysis_agent.pipeline import ANALYSIS_PIPELINE_VERSION
    from analysis_agent.settings import schema_version

    checkpoint_scope = schema_version(
        {
            "configuration": agent.configuration,
            "pipeline_version": ANALYSIS_PIPELINE_VERSION,
            "context_embeddings": agent.embed.version,
            "database": str(agent.store.path.resolve()),
            "process_video": process_video and bool(config.MIMO_API_KEY),
            "model": config.MIMO_MODEL,
        }
    )
    return output_dir / f"agent_checkpoint_{checkpoint_scope[:20]}.jsonl"


def load_checkpoint(checkpoint_path: Path, agent: Any, resume: bool) -> tuple[set[str], set[str]]:
    """Return (completed_urls, retry_urls) restored from *checkpoint_path*."""
    completed_urls: set[str] = set()
    retry_urls: set[str] = set()
    if not (resume and checkpoint_path.exists()):
        return completed_urls, retry_urls

    try:
        snapshots: dict[str, str | None] = {}
        lines = checkpoint_path.read_text(encoding="utf-8").splitlines()
        for line in lines:
            line = line.strip()
            if not line:
                continue
            if agent is None:
                completed_urls.add(json.loads(line)["url"])
                continue
            try:
                item = json.loads(line)
                if isinstance(item, dict) and isinstance(item.get("url"), str):
                    snapshot_id = item.get("snapshot_id")
                    snapshots[item["url"]] = (
                        snapshot_id if (item.get("analysis_complete") and isinstance(snapshot_id, str)) else None
                    )
            except ValueError:
                logger.warning("跳过损坏的 Agent 断点记录")
        if agent is not None:
            existing = agent.store.existing_snapshots({value for value in snapshots.values() if value})
            completed_urls = {url for url, value in snapshots.items() if value in existing}
            retry_urls = snapshots.keys() - completed_urls
        logger.info(f"从 checkpoint 恢复，已完成 {len(completed_urls)} 条")
        print(f"\n[续抓] 从 checkpoint 恢复，已完成 {len(completed_urls)} 条，跳过已抓链接")
    except Exception as e:
        logger.warning(f"读取 checkpoint 失败，从头开始: {e}")
        completed_urls = set()
        retry_urls = set()
    return completed_urls, retry_urls


def append_checkpoint(checkpoint_path: Path, entry: dict, agent: Any, output_dir: Path) -> None:
    """Append one finished post to the checkpoint, tolerating I/O failures."""
    try:
        output_dir.mkdir(parents=True, exist_ok=True)
        with open(checkpoint_path, "a", encoding="utf-8") as file:
            if agent is not None:
                # A newline also terminates a partial write left by an interrupted run.
                file.write("\n")
            file.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except Exception as e:
        logger.warning(f"checkpoint 写入失败: {e}")
