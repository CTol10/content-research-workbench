import json
import os
from datetime import date
from functools import partial
from io import BytesIO
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from openpyxl import load_workbook
from pgvector import Vector

import config
from analysis_agent.evidence import Corpus, Evidence, chunks
from analysis_agent.models import Embeddings
from analysis_agent.native_search import BILIBILI, SOHU, WEIBO, NativeResult, weibo_post_time
from analysis_agent.pipeline import AnalysisAgent
from analysis_agent.research import ResearchAgent, ResearchResponseError
from analysis_agent.source_search import search_posts
from workbench.api import MAX_REQUEST_BYTES, create_app
from workbench.jobs import Jobs
from workbench.postgres import PgVectorIndex, ann_index_name, search_sql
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
    app = create_app(Jobs(tmp_path), source_batches=batches, allowed_hosts=("testserver",), api_token="secret")
    auth = {"Authorization": "Bearer secret"}
    with TestClient(app) as client:
        response = client.post(
            "/api/source-search",
            headers=auth,
            json={
                "keywords": ["青禾酒店"],
                "platforms": [WEIBO, BILIBILI, "搜狐号"],
                "start": "2026-05-01",
                "end": "2026-05-01",
            },
        )
        assert response.status_code == 202
        path = f"/api/source-search/{response.json()['id']}"
        batch = client.get(path, headers=auth).json()
        assert batch["state"] == "completed"
        assert batch["completed"] == batch["total"]
        assert batch["native_reports"][1]["error"] == "B站搜索不可用"
        assert batch["native_reports"][2]["oldest_observed"] == "2026-05-02"
        assert batch["native_reports"][2]["matched"] == 0
        assert "兜底" in batch["index_error"]
        assert [row["published"] for row in batch["rows"]] == ["2026-05-01T00:00:00+08:00"]
        assert client.get(path + "/export").status_code == 401
        response = client.get(path + "/export", headers=auth)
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
        api_token="secret",
    )
    auth = {"Authorization": "Bearer secret"}
    with TestClient(app) as client:
        project = client.get("/api/project/default", headers=auth).json()
        payload = {
            "project": project,
            "posts": [
                {
                    "post": {"id": "example", "title": "合成酒店样本", "body": "酒店开业评价"},
                    "comments": ["走廊隔音不太好"],
                }
            ],
        }
        created = client.post("/api/jobs", headers=auth, json=payload)
        assert created.status_code == 202, created.text
        assert (
            client.post("/api/jobs", headers={**auth, "Origin": "https://example.org"}, json=payload).status_code == 403
        )
        path = f"/api/jobs/{created.json()['id']}"
        assert client.get(f"{path}/report", headers=auth).json()["totals"]["comments"] == 1
        assert client.post(f"{path}/questions", headers=auth, json={"question": "隔音如何"}).status_code == 400
        indexed = client.post(f"{path}/evidence", headers=auth, json={})
        assert indexed.json()["chunks"] == 2
        answer = client.post(f"{path}/questions", headers=auth, json={"question": "隔音如何"})
        assert answer.status_code == 200, answer.text
        assert answer.json()["citations"][0]["text"] == "走廊隔音不太好"
        assert answer.json()["tool_trace"] == ["search_evidence", "read_evidence"]
        assert client.get(f"{path}/export").status_code == 401
        exported = client.get(f"{path}/export", headers=auth)
        assert exported.status_code == 200
        assert exported.headers["content-type"].startswith("application/vnd.openxmlformats-officedocument")
        with BytesIO(exported.content) as stream:
            workbook = load_workbook(stream, read_only=True)
            assert workbook.sheetnames == ["原始底表", "评论+标签+情感", "正文内容+标签+情感"]
            workbook.close()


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
        with index.pool.connection() as connection:
            versions = {row["version"] for row in connection.execute("SELECT version FROM research_schema_migrations")}
        assert {"0001_evidence_schema", "0002_dimension_hnsw_indexes"} <= versions
    finally:
        with index.pool.connection() as connection:
            connection.execute("DELETE FROM research_corpora WHERE scope IN (%s, %s)", (prefix, other.scope))
        index.close()


@pytest.mark.skipif(not os.getenv("RESEARCH_TEST_DATABASE_URL"), reason="requires PostgreSQL with pgvector")
def test_pgvector_search_plan_uses_dimension_hnsw_index():
    index = PgVectorIndex(os.environ["RESEARCH_TEST_DATABASE_URL"])
    scope = Corpus(uuid4().hex, "plan", "model-a")
    good = Evidence(id="3" * 24, title="样本", text="隔音", kind="comment", url="local:example")
    index.open()
    try:
        index.replace(scope, [(good, [1.0, 0.0])])
        with index.pool.connection() as connection:
            pg_index = connection.execute(
                "SELECT indexname FROM pg_indexes WHERE schemaname = 'public' AND indexname = %s",
                (ann_index_name(2),),
            ).fetchone()
            assert pg_index is not None
            with connection.transaction():
                connection.execute("SET LOCAL enable_seqscan = off")
                row = connection.execute(
                    "EXPLAIN (FORMAT JSON) " + search_sql(2),
                    {
                        "vector": Vector([1.0, 0.0]),
                        "scope": scope.scope,
                        "version": scope.embedding_version,
                        "revision": scope.revision,
                        "dimensions": 2,
                        "kind": None,
                        "limit": 5,
                        "max_distance": 0.92,
                    },
                ).fetchone()
            plan = next(iter(row.values()))[0]["Plan"]
            assert ann_index_name(2) in json.dumps(plan, ensure_ascii=False)
    finally:
        with index.pool.connection() as connection:
            connection.execute("DELETE FROM research_corpora WHERE scope = %s", (scope.scope,))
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


def test_create_app_requires_non_empty_access_token(tmp_path):
    for token in (None, "", "   "):
        with pytest.raises(ValueError, match="访问令牌"):
            create_app(Jobs(tmp_path), allowed_hosts=("testserver",), api_token=token)


def test_from_draft_rejects_invalid_project_payload(tmp_path):
    app = create_app(Jobs(tmp_path), allowed_hosts=("testserver",), api_token="secret")
    auth = {"Authorization": "Bearer secret"}
    with TestClient(app) as client:
        response = client.post("/api/v1/source-search/from-draft", headers=auth, json={"project": {}, "overrides": {}})
    assert response.status_code == 400


def test_review_api_saves_before_diagnosis_and_retains_state_on_failure(tmp_path, monkeypatch):
    app = create_app(Jobs(tmp_path), allowed_hosts=("testserver",), api_token="secret")
    auth = {"Authorization": "Bearer secret"}
    with TestClient(app) as client:
        project = client.get("/api/project/default", headers=auth).json()
        job_id = uuid4()
        directory = tmp_path / job_id.hex
        directory.mkdir()
        (directory / "project.json").write_text(json.dumps(project), encoding="utf-8")
        calls = []

        def complete(prompt, data):
            calls.append(data)
            if "sources" in data:
                return {"direction": "hotel", "target": "合成酒店", "summary": "摘要"}
            if "correction" in data:
                raise ValueError("diagnosis unavailable")
            return {"tags": {"价格": "中性"}, "has_comparison": "否"}

        embed = Embeddings()
        embed.model = ""
        embed.version = "test-ngram"
        agent = AnalysisAgent(db_path=directory / "analysis.sqlite", project=project, complete=complete, embed=embed)
        post = {
            "url": "https://www.douyin.com/video/123",
            "title": "合成酒店样本",
            "body": "价格偏高",
            "narration": "",
        }
        record = agent.analyze_post(post, ["价格太贵"])["records"][0]
        calls_before = len(calls)
        monkeypatch.setattr("workbench.jobs.AnalysisAgent", lambda **kwargs: agent)

        save = client.post(
            f"/api/v1/jobs/{job_id}/reviews/{record['id']}",
            headers=auth,
            json={
                "revision": 0,
                "direction": "hotel",
                "label": {"tags": {"价格": "负面"}, "has_comparison": "否"},
                "note": "明确表达不满",
                "target": "合成酒店",
            },
        )
        assert save.status_code == 200, save.text
        saved = save.json()
        assert saved["revision"] == 1
        assert saved["correction"]["learn"] is True
        assert saved["correction"]["label"]["tags"]["价格"] == "负面"
        assert saved["diagnosis"] is None
        assert len(calls) == calls_before

        diagnose = client.post(f"/api/v1/jobs/{job_id}/reviews/{record['id']}/diagnose", headers=auth, json={})
        assert diagnose.status_code == 400
        after = client.get(f"/api/v1/jobs/{job_id}/reviews/{record['id']}", headers=auth).json()
        assert after["revision"] == 1
        assert after["correction"]["label"]["tags"]["价格"] == "负面"
        assert after["diagnosis"] is None


def test_sqlite_lock_conflicts_map_to_503_with_retry_after(tmp_path, monkeypatch):
    import sqlite3

    jobs = Jobs(tmp_path)
    app = create_app(jobs, allowed_hosts=("testserver",), api_token="secret")
    auth = {"Authorization": "Bearer secret"}

    def fail(*_args):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(jobs, "agent", fail)
    with TestClient(app) as client:
        response = client.get(f"/api/v1/jobs/{uuid4()}/report", headers=auth)
    assert response.status_code == 503
    assert response.headers["retry-after"] == "1"
    assert "繁忙" in response.json()["detail"]


def test_request_body_limit_returns_413(tmp_path):
    app = create_app(Jobs(tmp_path), allowed_hosts=("testserver",), api_token="secret")
    auth = {"Authorization": "Bearer secret"}
    with TestClient(app) as client:
        response = client.post(
            "/api/v1/project/draft",
            headers={**auth, "Content-Type": "application/json"},
            content=b"x" * (MAX_REQUEST_BYTES + 1),
        )
    assert response.status_code == 413


def test_result_export_keeps_untrusted_strings_as_text(tmp_path):
    app = create_app(Jobs(tmp_path), allowed_hosts=("testserver",), api_token="secret")
    auth = {"Authorization": "Bearer secret"}
    with TestClient(app) as client:
        project = client.get("/api/project/default", headers=auth).json()
        post_url = "https://www.douyin.com/video/456"
        project = {**project, "sources": [{"url": post_url, "title": "=1+1"}]}
        job_id = uuid4()
        directory = tmp_path / job_id.hex
        directory.mkdir()
        (directory / "project.json").write_text(json.dumps(project), encoding="utf-8")

        def complete(prompt, data):
            if "sources" in data:
                return {"direction": "hotel", "target": "合成酒店", "summary": "摘要"}
            return {"tags": {"价格": "中性"}, "has_comparison": "否"}

        embed = Embeddings()
        embed.model = ""
        embed.version = "test-ngram"
        agent = AnalysisAgent(db_path=directory / "analysis.sqlite", project=project, complete=complete, embed=embed)
        agent.analyze_post(
            {
                "url": post_url,
                "title": "=1+1",
                "body": '=HYPERLINK("https://example.com")',
                "narration": "",
            },
            ["=2+2"],
        )
        response = client.get(f"/api/v1/jobs/{job_id}/export", headers=auth)
        assert response.status_code == 200
        with BytesIO(response.content) as stream:
            workbook = load_workbook(stream, data_only=False)
            cells = [cell for sheet in workbook.worksheets for row in sheet.iter_rows() for cell in row]
            assert all(cell.data_type != "f" for cell in cells)
            assert any(cell.value == "=1+1" for cell in cells)
            workbook.close()


def test_imported_post_rejects_oversized_comment():
    from analysis_agent.project import validate_imported_posts

    with pytest.raises(ValueError, match="4000"):
        validate_imported_posts(
            [
                {
                    "post": {"url": "local:oversized-comment"},
                    "comments": ["x" * 4001],
                }
            ]
        )


def test_database_url_encodes_password_from_compose_environment(monkeypatch):
    from workbench.__main__ import _database_url

    for key in (
        "RESEARCH_DATABASE_URL",
        "RESEARCH_POSTGRES_PASSWORD",
        "RESEARCH_POSTGRES_USER",
        "RESEARCH_POSTGRES_HOST",
        "RESEARCH_POSTGRES_PORT",
        "RESEARCH_POSTGRES_DB",
    ):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("RESEARCH_POSTGRES_PASSWORD", "p@ss:word/with?chars")
    url = _database_url()
    assert url == "postgresql://research:p%40ss%3Aword%2Fwith%3Fchars@postgres:5432/research"
    monkeypatch.setenv("RESEARCH_DATABASE_URL", "postgresql://explicit/db")
    assert _database_url() == "postgresql://explicit/db"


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
