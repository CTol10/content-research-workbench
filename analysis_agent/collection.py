import asyncio
import json
import logging
import sqlite3
import sys
import time
from pathlib import Path

import config
from analysis_agent.pipeline import AnalysisAgent
from analysis_agent.project import discover, load_project, write_input
from analysis_agent.settings import encode, post_key, post_keys, source_aliases

logger = logging.getLogger(__name__)


def write_worker_error(directory: Path, stage: str, error: Exception) -> None:
    """Persist a small, user-visible failure record for the workbench."""
    payload = {
        "stage": stage,
        "error_type": type(error).__name__,
        "message": str(error)[:500],
        "created": time.time(),
    }
    temporary = directory / "worker-error.tmp"
    try:
        temporary.write_text(encode(payload), encoding="utf-8")
        temporary.replace(directory / "worker-error.json")
    except OSError:
        logger.exception("写入 worker 错误记录失败")


def collect(project_path, directory, *, resume=False, process_video=True, pages=None, source_search=False):
    from main import scrape_all
    from scrapers import match_platform

    if not config.MIMO_API_KEY:
        raise ValueError("采集分析需要配置 MIMO_API_KEY")
    project = load_project(project_path)
    if any(match_platform(source["url"]) in {"wechat", "wechat_channels"} for source in project["sources"]):
        raise ValueError("微信来源需要桌面客户端，请用项目命令在终端运行")
    input_path = directory / "posts.xlsx"
    if source_search:
        if not input_path.is_file():
            raise FileNotFoundError("任务的原始底表不存在")
    else:
        write_input(project, input_path)
    agent = AnalysisAgent(db_path=directory / "analysis.sqlite", project=project)
    scraper_options = {}
    if pages is not None:
        from analysis_agent.collection_graph import CollectedPages

        scraper_options["public_web_factory"] = lambda: CollectedPages(pages)
    with config.override_paths(output_dir=directory, video_temp_dir=directory / "video_temp"):
        return asyncio.run(
            scrape_all(
                input_path,
                headless=True,
                interactive=False,
                agent=agent,
                resume=resume,
                process_video=process_video,
                **scraper_options,
            )
        )


def write_replay_progress(directory, progress):
    temporary = directory / "progress.tmp"
    temporary.write_text(encode(progress), encoding="utf-8")
    temporary.replace(directory / "progress.json")


def replay_status(result, operation):
    return {
        "processed": len(result["posts"]),
        "remaining": result["remaining"],
        "available": result["available"],
        "operation": operation,
        "failed_posts": [post for post in result["posts"] if not post["complete"]],
    }


def analyze_imported_posts(directory, *, resume):
    from analysis_agent.report import current_posts

    agent = AnalysisAgent(db_path=directory / "analysis.sqlite", project=load_project(directory / "project.json"))
    posts = json.loads((directory / "imported_posts.json").read_text(encoding="utf-8"))
    recoverable = {"", "方向待确认"}
    completed = (
        {
            post_key(post["url"])
            for _, post, rows in current_posts(agent)
            if post.get("imported")
            and post.get("analysis_error", "") in recoverable
            and all(record["error"] in recoverable or correction for record, _, correction in rows)
        }
        if resume
        else set()
    )
    pending = [item for item in posts if post_key(item["post"]["url"]) not in completed]
    failed = 0
    for item in pending:
        result = agent.analyze_post({**item["post"], "imported": True}, item["comments"])
        failed += result["error"] not in recoverable or any(
            record["error"] not in recoverable for record in result["records"]
        )
    return {
        "processed": len(pending),
        "skipped": len(posts) - len(pending),
        "remaining": failed,
        "operation": "import_posts",
    }


def replay_candidate(directory, *, process_video):
    from analysis_agent.replay import reanalyze
    from analysis_agent.report import build_report, current_posts
    from main import agent_checkpoint_path

    candidate_path = directory / "candidate.json"
    project = load_project(candidate_path)
    agent = AnalysisAgent(db_path=directory / "analysis.sqlite", project=project)
    result = reanalyze(agent, resume=True, on_progress=lambda progress: write_replay_progress(directory, progress))
    if result["available"] and not result["remaining"]:
        checkpoints = []
        snapshots = agent.store.analysis_snapshots()
        aliases = source_aliases(snapshot["post"] for snapshot in snapshots)
        for snapshot_id, post, _ in current_posts(agent, snapshots=snapshots):
            if (
                post.get("replay_complete")
                and not post.get("comment_warning")
                and not post.get("transcription_incomplete")
            ):
                identities = post_keys(post)
                checkpoints.extend(
                    encode({"url": url, "snapshot_id": snapshot_id, "analysis_complete": True})
                    for key, url in agent.project_sources.items()
                    if key in identities or (key in aliases and post_key(aliases[key]) in identities)
                )
        if checkpoints:
            with agent_checkpoint_path(directory, agent, process_video).open("a", encoding="utf-8") as file:
                file.write("\n" + "\n".join(checkpoints) + "\n")
        active_path = directory / "project.json"
        previous_project = load_project(active_path)
        previous = AnalysisAgent(db_path=agent.store.path, project=previous_project)
        history = directory / "report_history"
        history.mkdir(exist_ok=True)
        from uuid import uuid4

        archived = history / f"{previous.configuration}-{uuid4().hex}.json"
        temporary = archived.with_suffix(".tmp")
        temporary.write_text(encode({"report": build_report(previous), "project": previous_project}), encoding="utf-8")
        temporary.replace(archived)
        candidate_path.replace(active_path)
    return replay_status(result, "replay")


def run_job(directory):
    options = json.loads((directory / "options.json").read_text(encoding="utf-8"))
    if options.get("operation") == "import_posts":
        return analyze_imported_posts(directory, resume=options["resume"])
    if options.get("operation") == "replay" and (directory / "candidate.json").is_file():
        return replay_candidate(directory, process_video=options["process_video"])
    if options.get("operation") == "replay":
        # A previous run activated the candidate before publishing its status.
        return {"processed": 0, "remaining": 0, "operation": "replay"}
    if options.get("operation") == "reanalyze":
        from analysis_agent.replay import reanalyze

        agent = AnalysisAgent(db_path=directory / "analysis.sqlite", project=load_project(directory / "project.json"))
        result = reanalyze(agent, resume=True, on_progress=lambda progress: write_replay_progress(directory, progress))
        return replay_status(result, "reanalyze")
    project_path = directory / "project.json"
    from analysis_agent.collection_graph import prepare_collection

    prepared = asyncio.run(prepare_collection(directory, load_project(project_path), options, discover=discover))
    if prepared.get("login") or prepared.get("search_error"):
        return {
            "processed": 0,
            "remaining": 1,
            **{key: prepared[key] for key in ("login", "search_error") if prepared.get(key)},
        }
    scraper_options = {"pages": prepared["pages"]} if prepared["pages"] else {}
    if options.get("source_search"):
        scraper_options["source_search"] = True
    return collect(
        project_path, directory, resume=options["resume"], process_video=options["process_video"], **scraper_options
    ) or {"processed": 0, "remaining": 0}


def main(directory=None):
    directory = Path(directory if directory is not None else sys.argv[1]).resolve()
    lock = sqlite3.connect(directory.parent / "worker.sqlite", timeout=0)
    job_lock = sqlite3.connect(directory / "worker.sqlite", timeout=0)
    stage = "lock"
    try:
        lock.execute("BEGIN EXCLUSIVE")
        job_lock.execute("BEGIN EXCLUSIVE")
        stage = "run"
        result = run_job(directory)
        stage = "result"
        temporary = directory / "result.tmp"
        temporary.write_text(encode(result), encoding="utf-8")
        temporary.replace(directory / "result.json")
    except Exception as error:
        logger.exception("采集 worker 执行失败（阶段：%s）", stage)
        write_worker_error(directory, stage, error)
        raise
    finally:
        job_lock.close()
        lock.close()


if __name__ == "__main__":
    main()
