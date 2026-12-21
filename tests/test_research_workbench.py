import json
import os
from datetime import date
from functools import partial
from io import BytesIO
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from openpyxl import load_workbook

import config
from analysis_agent.evidence import Corpus, Evidence, chunks
from analysis_agent.models import Embeddings
from analysis_agent.native_search import BILIBILI, SOHU, WEIBO, NativeResult, weibo_post_time
from analysis_agent.pipeline import AnalysisAgent
from analysis_agent.research import ResearchAgent, ResearchResponseError
from analysis_agent.source_search import search_posts
from workbench.api import create_app
from workbench.jobs import Jobs
from workbench.postgres import PgVectorIndex
from workbench.security import RateLimiter, resolve_api_token
from workbench.source_batches import SourceBatches


class MemoryIndex:
    def __init__(self):
        self.entries = {}

    def is_current(self, corpus):
        return len(self.entries[corpus]) if corpus in self.entries else None

    def replace(self, corpus, entries):
        self.entries[corpus] = {item.id: item for item, _ in entries}
        return len(self.entries[corpus])

    def search(self, corpus, _vector, *, kind, limit):
        return [item for item in self.entries[corpus].values() if not kind or item.kind == kind][:limit]

    def read(self, corpus, evidence_id):
        return self.entries[corpus].get(evidence_id)


def test_native_search_exports_partial_results_without_index_key(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "_load_api_key", lambda _name: "")
    post = {
        "url": "https://weibo.com/1234567/Abcde1",
        "date": "2026-04-30T16:00:00+00:00",
        "title": "青禾酒店入住反馈",
        "summary": "青禾酒店入住反馈",
        "author": "样例用户",
        "engagement": {"点赞数": 0, "评论数": "1.2万"},
    }

    def collect(queries, start, end):
        assert start == end == date(2026, 5, 1)
        for keyword, source in queries:
            if source == WEIBO:
                yield (
                    keyword,
                    source,
                    NativeResult(posts=[post, {**post, "date": "2026-05-02T00:00:00+08:00"}], pages=1),
                )
            elif source == BILIBILI:
                yield keyword, source, NativeResult(error="B站搜索不可用")
            elif source == SOHU:
                yield (
                    keyword,
                    source,
                    NativeResult(
                        posts=[
                            {
                                "url": "https://www.sohu.com/a/12345_678",
                                "title": "青禾酒店",
                                "date": "2026-05-02",
                            }
                        ],
                        pages=1,
                    ),
                )

    def empty_index(keywords, domains, progress=lambda done: None):
        return []

    batches = SourceBatches(tmp_path / "source-search", search=partial(search_posts, native=collect, index=empty_index))
    app = create_app(Jobs(tmp_path), source_batches=batches, allowed_hosts=("testserver",))
    with TestClient(app) as client:
        response = client.post(
            "/api/source-search",
            json={
                "keywords": ["青禾酒店"],
                "platforms": [WEIBO, BILIBILI, "搜狐号"],
                "start": "2026-05-01",
                "end": "2026-05-01",
            },
        )
        assert response.status_code == 202
        path = f"/api/source-search/{response.json()['id']}"
        batch = client.get(path).json()
        assert batch["state"] == "completed"
        assert batch["completed"] == batch["total"]
        assert batch["native_reports"][1]["error"] == "B站搜索不可用"
        assert batch["native_reports"][2]["oldest_observed"] == "2026-05-02"
        assert batch["native_reports"][2]["matched"] == 0
        assert "兜底" in batch["index_error"]
        assert [row["published"] for row in batch["rows"]] == ["2026-05-01T00:00:00+08:00"]
        response = client.get(path + "/export")
        assert response.status_code == 200
        with BytesIO(response.content) as stream:
            workbook = load_workbook(stream, read_only=True)
            header, data = list(workbook["搜索结果"].values)
            row = dict(zip(header, data, strict=False))
            assert row["原文作者"] == "样例用户"
            assert row["点赞数"] == 0
            assert row["评论数"] == "1.2万"
            assert workbook["原始底表"]["G2"].value == "样例用户"
            workbook.close()


def test_weibo_short_dates_require_an_unambiguous_year():
    assert weibo_post_time("01月02日 03:04", date(2025, 12, 31), date(2026, 1, 7)).year == 2026
    assert weibo_post_time("01月02日 03:04", date(2025, 1, 1), date(2026, 1, 7)) is None


def call(name, arguments, call_id):
    return {"type": "function", "id": call_id, "function": {"name": name, "arguments": json.dumps(arguments)}}


def fixture_model(messages, tools, choice):
    assert {tool["function"]["name"] for tool in tools} == {"search_evidence", "read_evidence"}
    if len(messages) == 2:
        assert choice["function"]["name"] == "search_evidence"
        return {"tool_calls": [call("search_evidence", {"query": "隔音", "kind": "comment"}, "find")]}
    last = messages[-1]
    assert last["role"] == "tool"
    result = json.loads(last["content"])
    if last["tool_call_id"] == "find":
        assert messages[-2]["tool_calls"][0]["id"] == "find"
        return {"tool_calls": [call("read_evidence", {"evidence_id": result["matches"][0]["id"]}, "read")]}
    evidence = result["evidence"]
    return {"content": json.dumps({"answer": "有人提到走廊隔音较差 [1]。", "citation_ids": [evidence["id"]]})}


def test_workbench_api_indexes_imported_analysis_and_answers(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "MIMO_API_KEY", "test")
    embed = Embeddings()
    embed.model = ""
    embed.version = "test-ngram"

    def launch(directory):
        project = json.loads((directory / "project.json").read_text(encoding="utf-8"))
        posts = json.loads((directory / "imported_posts.json").read_text(encoding="utf-8"))
        agent = AnalysisAgent(
            db_path=directory / "analysis.sqlite",
            project=project,
            complete=lambda *_: {"direction": "unknown"},
            embed=embed,
        )
        for post in posts:
            agent.analyze_post(post["post"], post["comments"], confirmed_direction="unknown")
        (directory / "result.json").write_text('{"processed": 1, "remaining": 0}', encoding="utf-8")

        class Process:
            def poll(self):
                return 0

        return Process()

    app = create_app(
        Jobs(tmp_path, launch=launch),
        index=MemoryIndex(),
        tool_model=fixture_model,
        embed=embed,
        allowed_hosts=("testserver",),
    )
    with TestClient(app) as client:
        project = client.get("/api/project/default").json()
        payload = {
            "project": project,
            "posts": [
                {
                    "post": {"id": "example", "title": "合成酒店样本", "body": "酒店开业评价"},
                    "comments": ["走廊隔音不太好"],
                }
            ],
        }
        created = client.post("/api/jobs", json=payload)
        assert created.status_code == 202, created.text
        assert client.post("/api/jobs", json=payload, headers={"Origin": "https://example.org"}).status_code == 403
        path = f"/api/jobs/{created.json()['id']}"
        assert client.get(f"{path}/report").json()["totals"]["comments"] == 1
        assert client.post(f"{path}/questions", json={"question": "隔音如何"}).status_code == 400
        indexed = client.post(f"{path}/evidence", json={})
        assert indexed.json()["chunks"] == 2
        answer = client.post(f"{path}/questions", json={"question": "隔音如何"})
        assert answer.status_code == 200, answer.text
        assert answer.json()["citations"][0]["text"] == "走廊隔音不太好"
        assert answer.json()["tool_trace"] == ["search_evidence", "read_evidence"]


def test_tool_arguments_and_citations_are_scoped():
    embed = Embeddings()
    embed.model = ""
    index = MemoryIndex()
    corpus = Corpus("task", "first", "test")
    item = Evidence(id="1" * 24, kind="comment", title="合成样本", url="local:example", text="隔音评价")
    index.replace(corpus, [(item, [1, 0])])

    def bad_citation(messages, tools, choice):
        if len(messages) == 2:
            return fixture_model(messages, tools, choice)
        return {"content": json.dumps({"answer": "伪造引用 [1]", "citation_ids": ["2" * 24]})}

    agent = ResearchAgent(index, embed, bad_citation)
    assert "error" in agent.execute(corpus, "read_evidence", json.dumps({"evidence_id": item.id}), {})
    assert "error" in agent.execute(corpus, "search_evidence", '{"query":"隔音","scope":"other"}', {})
    with pytest.raises(ResearchResponseError, match="范围以外"):
        agent.ask(corpus, "隔音如何")


def test_chunking_retains_evidence_past_first_chunk():
    text = "测试正文" * 275 + "。尾部证据"
    result = list(chunks(text))
    assert len(result) > 1
    assert all(0 < len(chunk) <= 600 for chunk in result)
    assert "尾部证据" in result[-1]
    assert result[0][-100:] == result[1][:100]


@pytest.mark.skipif(not os.getenv("RESEARCH_TEST_DATABASE_URL"), reason="requires PostgreSQL with pgvector")
def test_pgvector_search_isolated_by_corpus_model_and_dimension():
    index = PgVectorIndex(os.environ["RESEARCH_TEST_DATABASE_URL"])
    prefix = uuid4().hex
    scope = Corpus(prefix, "first", "model-a")
    other = Corpus(prefix + "-other", "first", "model-a")
    other_model = Corpus(prefix, "first", "model-b")
    stale = Corpus(prefix, "second", "model-a")
    good = Evidence(id="1" * 24, title="样本", text="隔音", kind="comment", url="local:example")
    distant = good.model_copy(update={"id": "2" * 24, "kind": "body"})
    index.open()
    try:
        assert index.replace(scope, [(good, [1, 0]), (distant, [0, 1])]) == 2
        index.replace(other, [(good, [1, 0, 0])])
        index.replace(other_model, [(good, [1, 0])])
        assert index.is_current(scope) == 2
        assert index.is_current(stale) is None
        assert index.search(scope, [1, 0], kind="comment", limit=5) == [good]
        assert index.search(scope, [1, 0, 0], kind=None, limit=5) == []
        assert index.search(other, [1, 0, 0], kind=None, limit=5) == [good]
        assert index.read(stale, good.id) is None
        assert index.read(scope, good.id) == good
        index.replace(stale, [])
        assert index.is_current(scope) is None
        assert index.is_current(stale) == 0
        assert index.read(other_model, good.id) == good
    finally:
        with index.pool.connection() as connection:
            connection.execute("DELETE FROM research_corpora WHERE scope IN (%s, %s)", (prefix, other.scope))
        index.close()


def test_api_token_is_enforced_when_configured(tmp_path):
    app = create_app(Jobs(tmp_path), allowed_hosts=("testserver",), api_token="secret")
    with TestClient(app) as client:
        assert client.get("/api/health").status_code == 401
        assert client.get("/api/health", headers={"Authorization": "Bearer wrong"}).status_code == 401
        assert client.get("/api/health", headers={"Authorization": "Bearer secret"}).status_code == 200
        assert client.get("/api/v1/health", headers={"Authorization": "Bearer secret"}).status_code == 200
        assert client.get("/healthz").status_code == 200


def test_default_token_is_generated_when_not_configured():
    first, generated = resolve_api_token(None)
    second, again_generated = resolve_api_token("  ")
    explicit, explicit_generated = resolve_api_token("configured")
    assert generated and again_generated
    assert len(first) >= 32 and first != second
    assert (explicit, explicit_generated) == ("configured", False)


def test_workbench_rate_limit_rejects_excess_requests(tmp_path):
    limiter = RateLimiter(max_requests=2, window_seconds=60, clock=lambda: 100.0)
    app = create_app(Jobs(tmp_path), allowed_hosts=("testserver",), api_token="secret", rate_limit=limiter)
    auth = {"Authorization": "Bearer secret"}
    with TestClient(app) as client:
        assert client.get("/api/health", headers=auth).status_code == 200
        assert client.get("/api/project/default", headers=auth).status_code == 200
        assert client.get("/api/project/default", headers=auth).status_code == 200
        throttled = client.get("/api/project/default", headers=auth)
        assert throttled.status_code == 429
        assert throttled.headers["Retry-After"] == "60"
        assert client.get("/api/health", headers=auth).status_code == 200
