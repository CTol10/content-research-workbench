"""Shared state and helpers for the Flask review web application."""

import json
import sqlite3
import subprocess
import sys
from threading import Lock

from flask import abort, request, url_for

from analysis_agent.project import load_project
from analysis_agent.settings import encode, post_key

PENDING_REASONS = {
    "analysis": "分析失败",
    "direction": "方向待确认",
    "evidence": "缺少可核对的评论原句",
    "target": "评价对象待确认",
    "routine": "常规复核",
}
REVIEWED_REASONS = {
    "diagnosis": "偏差归因待完成",
    "memory_stale": "已启用样例需重建向量",
    "memory_disabled": "样例已停用",
    "confirmed": "人工结论已保存",
}


def review_reason(post, record, review, correction, vector_version):
    if correction:
        if review["memory_enabled"] == 0:
            return "memory_disabled"
        if review["memory_enabled"] == 1 and review["memory_vector_version"] != vector_version:
            return "memory_stale"
        return "diagnosis" if correction["learn"] and not review["diagnosed"] else "confirmed"
    if record["error"] and record["error"] != "方向待确认":
        return "analysis"
    if record["error"] == "方向待确认":
        return "direction"
    tags = record["prediction"]["tags"]
    if tags.keys() - record["evidence"].keys():
        return "evidence"
    target = record["target"] if record["target"] is not None else post["context"]["target"]
    if tags and not target:
        return "target"
    return "routine"


class ReviewContext:
    """Per-application state shared by all route registration modules."""

    def __init__(self, agent, active_project=None, *, start_process=subprocess.Popen):
        self.agent = agent
        self.active_project = active_project
        self.start_process = start_process
        self.jobs = {}
        self.collection_lock = Lock()
        self.jobs_dir = agent.store.path.resolve().parent / "collections"

    def job_directory(self, job_id):
        if len(job_id) != 32 or any(char not in "0123456789abcdef" for char in job_id):
            abort(404)
        directory = self.jobs_dir / job_id
        if not (directory / "project.json").is_file():
            abort(404)
        return directory

    def review_scope(self, job_id):
        if job_id is None:
            return self.agent, self.active_project
        directory = self.job_directory(job_id)
        database = directory / "analysis.sqlite"
        if not database.is_file():
            abort(404)
        from analysis_agent.pipeline import AnalysisAgent

        project = load_project(directory / "project.json")
        return AnalysisAgent(
            db_path=database, project=project, complete=self.agent.complete, embed=self.agent.embed
        ), project

    def scoped_url(self, endpoint, **values):
        job_id = (request.view_args or {}).get("job_id")
        if job_id is not None:
            values["job_id"] = job_id
            if endpoint == "report":
                endpoint = "collection_results"
        return url_for(endpoint, **values)

    def collection_excel_files(self, directory):
        return sorted(
            (
                path
                for pattern in ("scrape_result_*.xlsx", "scrape_report_*.xlsx")
                for path in directory.glob(pattern)
                if path.is_file()
            ),
            reverse=True,
        )

    def read_archive(self, directory, version):
        parts = version.split("-")
        if [len(part) for part in parts] not in ([64], [64, 32]) or any(
            char not in "0123456789abcdef" for part in parts for char in part
        ):
            abort(404)
        path = directory / "report_history" / f"{version}.json"
        if not path.is_file():
            abort(404)
        return json.loads(path.read_text(encoding="utf-8"))

    @staticmethod
    def collection_locked(path):
        lock = sqlite3.connect(path, timeout=0)
        try:
            lock.execute("BEGIN EXCLUSIVE")
            return False
        except sqlite3.OperationalError:
            return True
        finally:
            lock.close()

    def ensure_worker_idle(self):
        if any(process.poll() is None for process in self.jobs.values()):
            raise ValueError("已有采集或重分析任务运行中")
        if self.collection_locked(self.jobs_dir / "worker.sqlite"):
            raise ValueError("已有采集或重分析进程运行中，请稍后刷新")

    def start_collection(
        self,
        directory,
        *,
        resume,
        process_video,
        extension=None,
        candidate=None,
        retry=False,
        reanalyze=False,
        login_action=None,
    ):
        import config

        with self.collection_lock:
            self.ensure_worker_idle()
            pending_login = (directory / "login-request.json").is_file()
            if pending_login and not login_action:
                raise ValueError("请先完成登录接管，或跳过当前来源。")
            if login_action and not pending_login:
                raise ValueError("当前没有等待登录的来源，请刷新页面。")
            project_path = directory / "project.json"
            candidate_path = directory / "candidate.json"
            if reanalyze and (candidate_path.is_file() or not (directory / "analysis.sqlite").is_file()):
                raise ValueError("请先完成采集，并处理待应用的候选配置。")
            if extension is not None and candidate_path.is_file():
                raise ValueError("请先完成候选配置的重分析，再追加来源。")
            if candidate is not None:
                previous = load_project(project_path)
                if {item["url"] for item in candidate["sources"]} != {item["url"] for item in previous["sources"]}:
                    raise ValueError("重分析请保留原任务的帖子链接。")
                if all(
                    candidate[key] == previous[key] for key in ("goal", "audience", "scope", "standards", "directions")
                ):
                    if candidate.get("evaluation_weights") == previous.get("evaluation_weights"):
                        raise ValueError("评价配置与当前版本相同。")
                    if candidate_path.is_file():
                        raise ValueError("请先完成或放弃正在处理的候选配置。")
                    temporary = directory / "project.tmp"
                    temporary.write_text(encode(candidate), encoding="utf-8")
                    temporary.replace(project_path)
                    return
                if not config.MIMO_API_KEY:
                    raise ValueError("采集分析需要配置 MIMO_API_KEY")
                from analysis_agent.store import Store

                database = directory / "analysis.sqlite"
                sources = {post_key(item["url"]) for item in previous["sources"]}
                if not database.is_file() or not Store(database).replay_sources(sources):
                    raise ValueError("请先采集并保存帖子内容。")
                temporary = directory / "candidate.tmp"
                temporary.write_text(encode(candidate), encoding="utf-8")
                temporary.replace(candidate_path)
            if not config.MIMO_API_KEY:
                raise ValueError("采集分析需要配置 MIMO_API_KEY")
            if extension is not None:
                previous = load_project(project_path)
                editable = {"queries", "sources", "search_platforms", "search_domains", "search_freshness"}
                if any(
                    extension.get(key) != previous.get(key) for key in (previous.keys() | extension.keys()) - editable
                ):
                    raise ValueError("追加来源时请保留原有评价配置。修改评价配置后可开始新任务。")
                old_urls = {source["url"] for source in previous["sources"]}
                new_urls = {source["url"] for source in extension["sources"]}
                new_posts = {post_key(url) for url in new_urls - old_urls}
                if not old_urls <= new_urls or not new_posts - {post_key(url) for url in old_urls}:
                    raise ValueError("请保留已有帖子链接，并至少添加一个新链接。")
                temporary = directory / "project.tmp"
                temporary.write_text(encode(extension), encoding="utf-8")
                temporary.replace(project_path)
            options = {"resume": resume, "process_video": process_video}
            if login_action:
                options["login_action"] = login_action
            if candidate is not None or (retry and candidate_path.is_file()):
                options["operation"] = "replay"
            elif reanalyze:
                options["operation"] = "reanalyze"
            elif (directory / "imported_posts.json").is_file() and (
                not resume
                or (
                    retry
                    and json.loads((directory / "options.json").read_text(encoding="utf-8")).get("operation")
                    == "import_posts"
                )
            ):
                options["operation"] = "import_posts"
            elif not load_project(project_path)["sources"]:
                options["discover_sources"] = True
            temporary = directory / "options.tmp"
            temporary.write_text(encode(options), encoding="utf-8")
            temporary.replace(directory / "options.json")
            (directory / "result.json").unlink(missing_ok=True)
            (directory / "progress.json").unlink(missing_ok=True)
            command = (
                [sys.executable, "--analysis-worker", str(directory)]
                if getattr(sys, "frozen", False)
                else [sys.executable, "-X", "utf8", "-m", "analysis_agent.collection", str(directory)]
            )
            with (directory / "collection.log").open("ab") as log:
                self.jobs[directory.name] = self.start_process(
                    command,
                    cwd=config.BASE_DIR,
                    stdin=subprocess.DEVNULL,
                    stdout=log,
                    stderr=subprocess.STDOUT,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
