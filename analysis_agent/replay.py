import config
from analysis_agent.pipeline import ANALYSIS_PIPELINE_VERSION
from analysis_agent.settings import schema_version


def reanalyze(agent, *, resume=False, use_memory=True, limit=None, on_progress=None):
    if limit is not None and limit < 1:
        raise ValueError("重分析上限至少为 1")
    replay_key = schema_version(
        {
            "configuration": agent.configuration,
            "model": config.MIMO_MODEL,
            "pipeline_version": ANALYSIS_PIPELINE_VERSION,
            "context_embeddings": agent.embed.version,
            "memory": agent.store.memory_fingerprint(agent.schemas, agent.configuration) if use_memory else None,
        }
    )
    sources = agent.store.replay_sources(agent.project_sources)
    completed = agent.store.completed_replays(replay_key, agent.configuration) if resume else set()
    pending = []
    for source in sources:
        override = agent.post_direction(source["post"])
        key = schema_version({"replay": replay_key, "override": override["snapshot_id"]}) if override else replay_key
        if source["id"] not in (
            agent.store.completed_replays(key, agent.configuration) if override and resume else completed
        ):
            pending.append((source, key, override))
    selected = pending[:limit]
    results = []
    progress = {"total": len(selected), "processed": 0, "failed": 0, "skipped": len(sources) - len(pending)}
    if on_progress:
        on_progress(progress.copy())
    for source, key, override in selected:
        post = source["post"]
        result = agent.analyze_post(
            post, source["comments"], persist=False, use_memory=use_memory, apply_post_review=True
        )
        complete = result["error"] in {"", "方向待确认"} and all(
            record["error"] in {"", "方向待确认"} for record in result["records"]
        )
        if complete:
            if override:
                post = {**post, "original_direction": override["original_direction"]}
            agent.save_analysis(
                {**post, "replayed_from": source["id"], "replay_key": key, "replay_complete": True}, result
            )
        results.append(
            {
                "url": post["url"],
                "direction": result["direction"],
                "complete": complete,
                "snapshot_id": result.get("snapshot_id"),
                "error": result["error"],
                "comment_errors": sum(record["error"] not in {"", "方向待确认"} for record in result["records"]),
            }
        )
        progress["processed"] += 1
        progress["failed"] += not complete
        if on_progress:
            on_progress(progress.copy())
    return {
        "available": len(sources),
        "skipped": len(sources) - len(pending),
        "remaining": len(pending) - sum(row["complete"] for row in results),
        "posts": results,
    }
