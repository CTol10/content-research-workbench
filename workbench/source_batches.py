"""Keep completed searches available for export and handoff to a job."""

import logging
from threading import Lock
from uuid import uuid4

from analysis_agent.source_search import query_count, search_posts
from workbench.jobs import JobConflict, read_json, write_json

logger = logging.getLogger(__name__)


class SourceBatches:
    def __init__(self, root, *, search=search_posts):
        self.root = root
        self.search = search
        self.active = None
        self.lock = Lock()

    def path(self, batch_id):
        return self.root / f"{batch_id.hex}.json"

    def start(self, criteria):
        with self.lock:
            if self.active is not None:
                raise JobConflict("已有底表检索正在运行，请等待当前检索完成")
            batch_id = uuid4()
            initial = {
                "id": str(batch_id),
                "state": "running",
                "completed": 0,
                "total": query_count(criteria["keywords"], criteria["platforms"]),
            }
            self.root.mkdir(parents=True, exist_ok=True)
            write_json(self.path(batch_id), initial)
            self.active = batch_id
        return batch_id, initial

    def run(self, batch_id, initial, criteria):
        path = self.path(batch_id)

        def progress(completed):
            with self.lock:
                write_json(path, {**initial, "completed": completed})

        try:
            result = self.search(**criteria, progress=progress)
            with self.lock:
                write_json(path, {**initial, **result, "state": "failed" if result["error"] else "completed"})
        except Exception:
            logger.exception("底表检索未完成")
            with self.lock:
                write_json(path, {**initial, "state": "failed", "error": "底表检索未完成，请稍后重试"})
        finally:
            with self.lock:
                self.active = None

    def get(self, batch_id):
        with self.lock:
            batch = read_json(self.path(batch_id))
            if not batch:
                raise FileNotFoundError("底表检索记录不存在")
            if batch["state"] == "running" and batch_id != self.active:
                return {**batch, "state": "failed", "error": "工作台重启中断了检索，请重新搜索"}
            return batch

    def rows(self, batch_id, row_ids=None):
        batch = self.get(batch_id)
        if not batch.get("rows"):
            raise JobConflict("该批次暂无可使用的检索结果")
        rows = batch["rows"]
        if row_ids is None:
            return rows
        selected = set(row_ids)
        picked = [row for row in rows if row["id"] in selected]
        if len(picked) != len(selected):
            raise ValueError("所选帖子已变化，请重新选择")
        return picked
