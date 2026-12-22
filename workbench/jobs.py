"""Reuse the collection worker and its on-disk checkpoints from the API."""

import json
import sqlite3
import subprocess
import sys
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from threading import Lock
from uuid import UUID, uuid4

import config
from analysis_agent.pipeline import AnalysisAgent
from analysis_agent.project import load_project, validate_imported_posts, validate_project
from analysis_agent.settings import encode
from analysis_agent.source_search import workbook_bytes


class JobConflict(ValueError):
    """Raised when a job operation conflicts with current worker state."""


def read_json(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}


def write_json(path: Path, value):
    temporary = path.with_name(f"{path.name}.{uuid4().hex}.tmp")
    try:
        temporary.write_text(encode(value), encoding="utf-8")
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def launch_worker(directory: Path):
    with (directory / "collection.log").open("ab") as log:
        return subprocess.Popen(
            [sys.executable, "-X", "utf8", "-m", "analysis_agent.collection", str(directory)],
            cwd=config.BASE_DIR,
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )


class Jobs:
    def __init__(self, root: Path, launch: Callable[[Path], subprocess.Popen] = launch_worker):
        self.root = root.resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.launch = launch
        self.active: dict[str, subprocess.Popen] = {}
        self.lock = Lock()

    def directory(self, job_id: UUID) -> Path:
        directory = self.root / job_id.hex
        if not (directory / "project.json").is_file():
            raise FileNotFoundError("任务不存在")
        return directory

    @staticmethod
    def locked(database: Path) -> bool:
        if not database.is_file():
            return False
        with closing(sqlite3.connect(database, timeout=0)) as connection:
            try:
                connection.execute("BEGIN EXCLUSIVE")
                return False
            except sqlite3.OperationalError:
                return True

    def ensure_idle(self):
        workers = {name: process for name, process in self.active.items() if process.poll() is None}
        if workers or self.locked(self.root / "worker.sqlite"):
            raise JobConflict("有任务正在运行，请稍后重试")
        self.active = workers

    def start(self, directory: Path, options: dict):
        write_json(directory / "options.json", options)
        for filename in ("result.json", "progress.json", "worker-error.json"):
            (directory / filename).unlink(missing_ok=True)
        self.active[directory.name] = self.launch(directory)

    def create(self, project: dict, posts: list[dict] | None, *, process_video: bool, source_rows=None):
        if not config.MIMO_API_KEY:
            raise ValueError("请先配置 MIMO_API_KEY")
        if source_rows is not None:
            project = {**project, "sources": [{"url": row["url"], "title": row["title"]} for row in source_rows]}
        project = validate_project(project)
        options: dict[str, bool | str] = {"resume": False, "process_video": process_video}
        if source_rows is not None:
            options["source_search"] = True
        if posts is not None:
            posts = validate_imported_posts(posts)
            if sum(len(item["comments"]) for item in posts) > 2000:
                raise ValueError("每次最多导入 2000 条评论")
            project["sources"] = [{"url": item["post"]["url"], "title": item["post"]["title"]} for item in posts]
            options["operation"] = "import_posts"
        elif any(source["url"].startswith("local:") for source in project["sources"]):
            raise ValueError("内部编号来源请通过导入 JSON 分析")
        elif not project["sources"]:
            options["discover_sources"] = True
        job_id = uuid4()
        with self.lock:
            self.ensure_idle()
            directory = self.root / job_id.hex
            directory.mkdir()
            if posts is not None:
                write_json(directory / "imported_posts.json", posts)
            if source_rows is not None:
                (directory / "posts.xlsx").write_bytes(workbook_bytes(source_rows))
            write_json(directory / "created.json", {"created": directory.stat().st_ctime})
            write_json(directory / "project.json", project)
            self.start(directory, options)
        return job_id

    def retry(self, job_id: UUID, *, login_action: str | None = None):
        directory = self.directory(job_id)
        with self.lock:
            self.ensure_idle()
            login = (directory / "login-request.json").is_file()
            if login != bool(login_action):
                raise JobConflict("当前任务状态已变化，请刷新后再操作")
            options = read_json(directory / "options.json")
            options.pop("login_action", None)
            if login_action:
                options["login_action"] = login_action
            self.start(directory, {**options, "resume": True})

    def login_signal(self, job_id: UUID, signal: str):
        directory = self.directory(job_id)
        if not (directory / "login-window.json").is_file():
            raise JobConflict("登录窗口已关闭，请重新打开")
        (directory / "login-continue").write_text(signal, encoding="utf-8")

    def summary(self, job_id: UUID) -> dict:
        directory = self.directory(job_id)
        process = self.active.get(directory.name)
        result = read_json(directory / "result.json")
        login = read_json(directory / "login-request.json")
        login_window = (directory / "login-window.json").is_file()
        worker_error = read_json(directory / "worker-error.json")
        if (process is not None and process.poll() is None) or self.locked(directory / "worker.sqlite"):
            state = "running"
        elif login:
            state = "login"
        elif worker_error or not result or result.get("search_error"):
            state = "failed"
        else:
            state = "partial" if result.get("remaining") else "completed"
        project = load_project(directory / "project.json")
        return {
            "id": str(job_id),
            "goal": project["goal"],
            "project": project,
            "state": state,
            "result": result,
            "login": login,
            "login_window": login_window,
            "has_results": (directory / "analysis.sqlite").is_file(),
            "created": read_json(directory / "created.json").get("created", directory.stat().st_ctime),
            "error": worker_error,
        }

    def list(self) -> list[dict]:
        jobs = [
            self.summary(UUID(hex=path.name))
            for path in self.root.iterdir()
            if len(path.name) == 32
            and all(char in "0123456789abcdef" for char in path.name)
            and (path / "project.json").is_file()
        ]
        return sorted(jobs, key=lambda job: job["created"], reverse=True)

    def agent(self, job_id: UUID) -> AnalysisAgent:
        directory = self.directory(job_id)
        database = directory / "analysis.sqlite"
        if not database.is_file():
            raise JobConflict("任务暂无分析结果")
        return AnalysisAgent(db_path=database, project=load_project(directory / "project.json"))
