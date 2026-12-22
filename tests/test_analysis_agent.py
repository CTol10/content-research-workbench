import asyncio
import json

import pytest

from analysis_agent.evaluation import compare_results, evaluate
from analysis_agent.legacy.review.review_web import create_app
from analysis_agent.pipeline import DEFAULT_DIRECTIONS, AnalysisAgent


class FakeModel:
    def __init__(self):
        self.calls = []
        self.fail_diagnosis = False

    def __call__(self, prompt, data):
        self.calls.append(data)
        if "sources" in data:
            source = data["sources"]
            direction = (
                "unknown" if "未知" in source["title"] else "restaurant" if "餐厅" in source["title"] else "hotel"
            )
            return {"direction": direction, "target": source["title"], "summary": source["narration"]}
        if "correction" in data:
            if self.fail_diagnosis:
                raise ValueError("temporary model error")
            return {"cause": "忽略口播提到的是枕头", "rules": ["口播提及枕头时，睡醒不舒服属于睡眠"]}
        if data["kind"] != "单条评论":
            return {"tags": {}, "has_comparison": "否"}
        if data["examples"]:
            return data["examples"][0]["label"]
        return {"tags": {"价格": "中性"}, "has_comparison": "否"}


def test_empty_collection_searches_selected_platform_before_scraping(setup_agent, tmp_path, monkeypatch):
    from pathlib import Path
    from types import SimpleNamespace

    import config
    from analysis_agent import collection
    from analysis_agent.project import discover, load_project

    agent, _ = setup_agent
    project = {
        "goal": "酒店入住体验",
        "audience": "住客",
        "scope": "客房",
        "directions": agent.directions,
        "sources": [],
        "search_platforms": ["toutiao"],
        "search_freshness": "pm",
    }
    url = "https://www.toutiao.com/article/123/"
    from analysis_agent.native_search import NativeResult

    native_requests = []

    def fake_native(queries, start, end):
        native_requests.extend(queries)
        for keyword, source in queries:
            yield (
                keyword,
                source,
                NativeResult(
                    posts=[
                        {"url": url, "title": "酒店体验", "summary": "酒店体验"},
                    ],
                    pages=1,
                ),
            )

    def screen(prompt, data):
        assert [item["platform"] for item in data["candidates"]] == ["toutiao"]
        return {"items": [{"id": 0, "status": "match", "direction": "hotel", "reason": "住宿体验"}]}

    def collect(project_path, directory, **kwargs):
        assert load_project(project_path)["sources"][0]["discovery"]["reason"] == "住宿体验"
        return {"processed": 1, "remaining": 0}

    monkeypatch.setattr(config, "MIMO_API_KEY", "test-key")
    monkeypatch.setattr("analysis_agent.project.search_native", fake_native)
    monkeypatch.setattr(collection, "discover", lambda project: discover(project, complete=screen))
    monkeypatch.setattr(collection, "collect", collect)
    jobs = []

    def start(command, **kwargs):
        jobs.append(Path(command[-1]))
        return SimpleNamespace(poll=lambda: None)

    client = create_app(agent, active_project=project, start_process=start).test_client()
    client.get("/project")
    with client.session_transaction() as session:
        csrf = session["csrf"]
    response = client.post("/project", data={"csrf": csrf, "action": "collect", "plan": json.dumps(project)})
    assert response.status_code == 303
    (directory,) = jobs
    assert collection.run_job(directory)["processed"] == 1
    assert collection.run_job(directory)["processed"] == 1
    assert native_requests == [("酒店入住体验", "今日头条")]


@pytest.fixture
def setup_agent(tmp_path, monkeypatch):
    for key in ("BASE_URL", "MODEL", "API_KEY"):
        monkeypatch.delenv(f"AGENT_EMBEDDING_{key}", raising=False)
    model = FakeModel()
    return AnalysisAgent(DEFAULT_DIRECTIONS, tmp_path / "agent.sqlite", complete=model), model


def post(url, title="酒店", body="大堂和客房已翻新", narration="枕头太硬，早上起来脖子疼"):
    return {"url": url, "title": title, "body": body, "narration": narration}


def test_review_noop_and_note_only_preserve_memory(setup_agent):
    agent, model = setup_agent
    source = {**post("https://v.douyin.com/fixture/"), "resolved_url": "https://www.douyin.com/video/123"}
    record = agent.analyze_post(source, ["睡醒后确实不舒服"])["records"][0]
    label = {"tags": {"睡眠": "负面"}, "has_comparison": "否"}
    assert agent.review(record["id"], 0, "hotel", label, "结合枕头的口播")
    saved = agent.store.get(record["id"])
    revision = saved["revision"]
    assert saved["diagnosis"] is not None
    assert agent.store.has_memory("hotel", agent.schemas["hotel"], agent.embed.version)
    calls_before = len(model.calls)

    assert agent.review(record["id"], revision, "hotel", label, "结合枕头的口播") is False
    unchanged = agent.store.get(record["id"])
    assert unchanged["revision"] == revision
    assert unchanged["diagnosis"] == saved["diagnosis"]
    assert len(model.calls) == calls_before
    assert agent.store.has_memory("hotel", agent.schemas["hotel"], agent.embed.version)

    assert agent.review(record["id"], revision, "hotel", label, "补充说明") is False
    noted = agent.store.get(record["id"])
    assert noted["revision"] == revision + 1
    assert noted["correction"]["note"] == "补充说明"
    assert noted["correction"]["learn"] is True
    assert noted["diagnosis"] == saved["diagnosis"]
    assert len(model.calls) == calls_before
    assert agent.store.has_memory("hotel", agent.schemas["hotel"], agent.embed.version)


def test_review_can_save_before_diagnosis_and_retry_after_failure(setup_agent):
    agent, model = setup_agent
    record = agent.analyze_post(post("https://v.douyin.com/fixture/"), ["睡醒后确实不舒服"])["records"][0]
    label = {"tags": {"睡眠": "负面"}, "has_comparison": "否"}
    calls_before = len(model.calls)
    agent.review(record["id"], 0, "hotel", label, "结合枕头的口播", diagnose=False)
    saved = agent.store.get(record["id"])
    assert saved["revision"] == 1
    assert saved["correction"]["label"] == label
    assert saved["correction"]["learn"] is True
    assert saved["diagnosis"] is None
    assert len(model.calls) == calls_before

    model.fail_diagnosis = True
    with pytest.raises(ValueError, match="temporary model error"):
        agent.retry_feedback(record["id"], 1)
    still = agent.store.get(record["id"])
    assert still["revision"] == 1
    assert still["correction"]["label"] == label
    assert still["diagnosis"] is None

    model.fail_diagnosis = False
    assert agent.retry_feedback(record["id"], 1)
    assert agent.store.get(record["id"])["diagnosis"] is not None


def test_review_retry_vector_memory_and_evaluation_holdout(setup_agent, tmp_path, monkeypatch):
    agent, model = setup_agent
    source = {**post("https://v.douyin.com/fixture/"), "resolved_url": "https://www.douyin.com/video/123"}
    result = agent.analyze_post(source, ["睡醒后确实不舒服", "是的"])
    assert result["direction"] == "hotel"
    assert sum("sources" in data for data in model.calls) == 1
    assert model.calls[-1]["body"] == source["body"]
    assert model.calls[-1]["narration"] == source["narration"]
    record = result["records"][0]
    review_id = record["id"]
    label = {"tags": {"睡眠": "负面"}, "has_comparison": "否"}
    model.fail_diagnosis = True
    with pytest.raises(ValueError):
        agent.review(review_id, 0, "hotel", label, "结合枕头的口播")
    assert agent.store.get(review_id)["correction"]["label"] == label
    assert agent.store.get(review_id)["diagnosis"] is None
    with pytest.raises(ValueError):
        agent.review(review_id, 0, "hotel", label, "过期页面")
    model.fail_diagnosis = False
    assert agent.retry_feedback(review_id, 1)
    assert agent.retry_feedback(review_id, 1)

    sample = {
        "post": post("fixture:held-out"),
        "direction": "hotel",
        "comments": [{"text": record["text"], "label": label}],
    }
    dataset = tmp_path / "evaluation.json"
    dataset.write_text(json.dumps([sample]), encoding="utf-8")
    remembered = evaluate(agent, dataset)
    baseline = evaluate(agent, dataset, use_memory=False)
    assert remembered["score"] == 100 and baseline["score"] == 30
    difference = compare_results(baseline, remembered)["comment_metric_changes"][0]
    assert difference["before_memory_examples"] == []
    assert difference["after_memory_examples"][0]["id"] == review_id
    client = create_app(agent).test_client()
    assert client.get("/report?format=json").get_json()["classification_memory_counts"]["hotel"] == 1
    assert agent.store.classification_memory_counts({"hotel": "different-schema"}, agent.embed.version) == {"hotel": 0}
    assert agent.store.classification_memory_counts({"hotel": agent.schemas["hotel"]}, "different-vector") == {
        "hotel": 0
    }
    review_url = f"/review/{review_id}"
    client.get(review_url)
    with client.session_transaction() as session:
        csrf = session["csrf"]
    from io import BytesIO

    memory_report = client.post(
        "/evaluation", data={"csrf": csrf, "action": "memory", "dataset": (BytesIO(dataset.read_bytes()), "test.json")}
    )
    assert memory_report.status_code == 200
    assert "本次分类检索到的人工纠偏样例" in memory_report.get_data(as_text=True)
    without_memory = client.post(
        "/evaluation",
        data={
            "csrf": csrf,
            "action": "evaluate_without_memory",
            "dataset": (BytesIO(dataset.read_bytes()), "test.json"),
        },
    )
    assert without_memory.status_code == 200
    html = without_memory.get_data(as_text=True)
    assert "纠偏记忆 已关闭" in html
    payload = json.loads(html.split('id="evaluation-download-data">', 1)[1].split("</script>", 1)[0])
    assert payload["result"]["score"] == baseline["score"]
    assert payload["result"]["inputs"] == {"memory": False, "post_context": True, "title": True}
    toggle = {"csrf": csrf, "revision": 1, "action": "disable_memory"}
    assert client.post(review_url, data=toggle).status_code == 303
    assert client.post(review_url, data=toggle).status_code == 409
    assert "纠偏样例已停用" in client.get(review_url).get_data(as_text=True)
    assert client.get("/report?format=json").get_json()["feedback_by_direction"]["hotel"] == {
        "enabled": 0,
        "disabled": 1,
        "diagnosis_pending": 0,
    }
    assert client.get("/report?format=json").get_json()["classification_memory_counts"]["hotel"] == 0
    queue = "/?reviewed=1&reason=memory_disabled"
    assert review_url in client.get(queue).get_data(as_text=True)
    assert agent.store.get(review_id)["correction"]["label"] == label
    disabled = evaluate(agent, dataset)
    assert disabled["score"] == 30
    assert disabled["provenance"]["memory_before"] != remembered["provenance"]["memory_before"]
    assert disabled["provenance"]["memory_before"] == disabled["provenance"]["memory_after"]
    assert baseline["provenance"]["memory_before"] is None
    assert client.post(review_url, data={**toggle, "revision": 2, "action": "enable_memory"}).status_code == 303
    assert client.get("/report?format=json").get_json()["feedback_by_direction"]["hotel"]["enabled"] == 1
    assert review_url not in client.get(queue).get_data(as_text=True)
    enabled = evaluate(agent, dataset)
    assert enabled["score"] == 100
    assert enabled["provenance"]["memory_before"] == remembered["provenance"]["memory_before"]
    from analysis_agent.replay import reanalyze

    assert reanalyze(agent, resume=True)["posts"][0]["complete"]
    assert reanalyze(agent, resume=True)["skipped"] == 1
    with monkeypatch.context() as context:
        from analysis_agent import pipeline, replay
        from main import agent_checkpoint_path

        checkpoint = agent_checkpoint_path(tmp_path, agent, False)
        next_version = pipeline.ANALYSIS_PIPELINE_VERSION + 1
        context.setattr(pipeline, "ANALYSIS_PIPELINE_VERSION", next_version)
        context.setattr(replay, "ANALYSIS_PIPELINE_VERSION", next_version)
        report = client.get("/report?format=json").get_json()
        assert report["pipeline_version"] == next_version
        assert report["posts"][0]["pipeline_version"] == next_version - 1
        assert agent_checkpoint_path(tmp_path, agent, False) != checkpoint
        assert reanalyze(agent, resume=True)["skipped"] == 0
        assert client.get("/report?format=json").get_json()["posts"][0]["pipeline_version"] == next_version
    agent.store.set_memory_enabled(review_id, 3, False)
    replay = reanalyze(agent, resume=True)
    assert replay["skipped"] == 0 and replay["posts"][0]["complete"]
    agent.store.set_memory_enabled(review_id, 4, True)
    assert reanalyze(agent, resume=True)["skipped"] == 0
    sample["post"] = post(source["resolved_url"])
    dataset.write_text(json.dumps([sample]), encoding="utf-8")
    excluded = evaluate(agent, dataset)
    assert excluded["score"] == 30
    assert excluded["posts"][0]["comments"][0]["memory_examples"] == []
    assert len(agent.store.list_reviews(reviewed=True)) == 1

    standard_post = post(source["resolved_url"])
    standard_record = agent.analyze_post(standard_post, [record["text"]])["records"][0]
    agent.review(standard_record["id"], 0, "hotel", label, "标准地址人工标注")
    sample["post"] = post(source["url"])
    dataset.write_text(json.dumps([sample]), encoding="utf-8")
    with_alias = evaluate(agent, dataset)
    assert with_alias["score"] == 30
    assert with_alias["provenance"]["memory_before"] == excluded["provenance"]["memory_before"]

    unrelated = agent.analyze_post(post("local:eligible-memory"), [record["text"]])["records"][0]
    agent.review(unrelated["id"], 0, "hotel", label, "另一篇帖子的独立纠偏", learn_note=True)
    with_eligible_memory = evaluate(agent, dataset)
    assert with_eligible_memory["provenance"]["memory_before"] != with_alias["provenance"]["memory_before"]
    assert [item["id"] for item in with_eligible_memory["posts"][0]["comments"][0]["memory_examples"]] == [
        unrelated["id"]
    ]
    from analysis_agent.evaluation import dataset_preflight_summary, validate_dataset
    from analysis_agent.refinement import refine_datasets

    duplicate = {**sample, "post": standard_post}
    assert dataset_preflight_summary(agent, [sample])["previously_reviewed_urls"] == [source["url"]]
    with pytest.raises(ValueError, match="唯一 URL"):
        validate_dataset(agent, [sample, duplicate])
    with pytest.raises(ValueError, match="不能包含同一个帖子"):
        refine_datasets(agent, {}, [sample], [duplicate])


def test_post_identity_keeps_distinct_articles_and_wechat_queries():
    from analysis_agent.settings import post_key

    note = "a" * 24
    assert post_key(f"https://www.xiaohongshu.com/explore/{note}?xsec_token=share") == post_key(
        f"https://m.xiaohongshu.com/discovery/item/{note}"
    )
    assert post_key("https://m.toutiao.com/i101") != post_key("https://www.toutiao.com/article/102/")
    assert post_key("https://mp.weixin.qq.com/s?mid=101") != post_key("https://mp.weixin.qq.com/s?mid=102")


def test_annotation_datasets_merge_distinct_comments_and_reject_conflicts(setup_agent):
    from io import BytesIO

    from analysis_agent.evaluation import merge_annotation_datasets

    agent, _ = setup_agent
    first = {"text": "价格多少", "label": {"tags": {"价格": "中性"}}}
    second = {"text": "太贵了", "label": {"tags": {"价格": "负面"}}}
    item = {"post": {"id": "interview-2"}, "direction": "hotel", "comments": [first]}
    other = {**item, "post": {"url": "local:interview-2"}, "comments": [first, second]}
    assert merge_annotation_datasets(agent, [[item], [other]])[0]["comments"] == [first, second]
    client = create_app(agent).test_client()
    client.get("/evaluation")
    with client.session_transaction() as session:
        csrf = session["csrf"]
    response = client.post(
        "/evaluation",
        data={
            "csrf": csrf,
            "action": "download_dataset",
            "dataset": [
                (BytesIO(json.dumps([item]).encode()), "first.json"),
                (BytesIO(json.dumps([other]).encode()), "second.json"),
            ],
        },
    )
    assert response.status_code == 200
    assert 'filename="evaluation-dataset.json"' in response.headers["Content-Disposition"]
    assert response.get_json()[0]["comments"] == [first, second]
    with pytest.raises(ValueError, match="评论标注冲突"):
        merge_annotation_datasets(agent, [[item], [{**other, "comments": [{**second, "text": first["text"]}]}]])


def test_annotation_exports_skip_blank_comments(setup_agent):
    from analysis_agent.evaluation import export_annotation_draft, export_reviewed, validate_dataset

    agent, _ = setup_agent
    result = agent.analyze_post(post("local:blank-comments"), ["   ", "价格多少"])
    for record in result["records"]:
        agent.review(record["id"], 0, "hotel", {"tags": {"价格": "中性"}}, "")

    (draft,) = export_annotation_draft(agent, [result["snapshot_id"]])
    assert draft["comments"] == [{"text": "价格多少", "label": None}]
    (reviewed,) = validate_dataset(agent, export_reviewed(agent))
    for field in ("annotation_configuration", "export_configuration"):
        with pytest.raises(ValueError, match=f"local:blank-comments.*{field}"):
            validate_dataset(agent, [{**reviewed, field: "invalid"}])
    assert [comment["text"] for comment in reviewed["comments"]] == ["价格多少"]
    from analysis_agent.evaluation import dataset_preflight_summary, evaluate_dataset

    assert dataset_preflight_summary(agent, [reviewed])["review_export_urls"] == ["local:blank-comments"]
    report = evaluate_dataset(agent, [reviewed], use_memory=False)
    assert report["sample_counts"]["review_export_urls"] == ["local:blank-comments"]


def test_windows_preflight_stdout_is_utf8(tmp_path):
    import os
    import subprocess
    import sys

    if sys.platform != "win32":
        pytest.skip("Windows console encoding")
    sample = [
        {
            "post": {"id": "encoding", "comment_warning": "评论未采全 🙂"},
            "direction": "hotel",
            "comments": [{"text": "房费多少", "label": {"tags": {"价格": "中性"}}}],
        }
    ]
    path = tmp_path / "dataset.json"
    path.write_text(json.dumps(sample), encoding="utf-8")
    output = subprocess.check_output(
        [sys.executable, "-m", "analysis_agent", "--db", str(tmp_path / "test.sqlite"), "validate-dataset", str(path)],
        env={**os.environ, "PYTHONIOENCODING": "cp936", "PYTHONUTF8": "0"},
    )
    assert json.loads(output)["dataset"]["collection_gaps"][0]["comment_warning"] == "评论未采全 🙂"


def test_evaluation_accepts_internal_post_ids(setup_agent):
    from analysis_agent.evaluation import evaluate_dataset, validate_dataset

    agent, _ = setup_agent
    item = {
        "post": {"id": "interview-2", "title": "酒店"},
        "direction": "hotel",
        "comments": [{"text": "价格多少", "label": {"tags": {"价格": "中性"}}}],
    }
    data = validate_dataset(agent, [item])
    assert "url" not in item["post"]
    explicit = {**item, "post": {"url": "local:interview-2", "title": "酒店"}}
    report = evaluate_dataset(agent, data)
    assert report["posts"][0]["url"] == "local:interview-2"
    assert (
        report["provenance"]["dataset"]
        == evaluate_dataset(agent, validate_dataset(agent, [explicit]))["provenance"]["dataset"]
    )
    with pytest.raises(ValueError, match="重复"):
        validate_dataset(agent, [item, explicit])


def test_holdout_preflight_detects_reformatted_comments():
    from analysis_agent.evaluation import repeated_comment_urls

    development = [{"comments": [{"text": "ＡＢＣ　酒店  值得推荐"}]}]
    holdout = [
        {"post": {"url": "fixture:duplicate"}, "comments": [{"text": "abc 酒店\n值得推荐"}]},
        {"post": {"url": "fixture:distinct"}, "comments": [{"text": "abc 酒店 不值得推荐"}]},
    ]
    assert repeated_comment_urls(development, holdout) == ["fixture:duplicate"]


def test_refinement_rejects_holdout_with_chained_post_aliases(setup_agent, monkeypatch):
    from analysis_agent.evaluation import dataset_preflight_summary
    from analysis_agent.refinement import validate_refinement_inputs
    from analysis_agent.settings import post_key

    agent, _ = setup_agent
    original = "https://v.douyin.com/first/"
    intermediate = "https://v.douyin.com/second/"
    canonical = "https://www.douyin.com/video/123"
    monkeypatch.setattr(
        agent.store,
        "resolved_source_aliases",
        lambda: {
            post_key(original): intermediate,
            post_key(intermediate): canonical,
        },
    )
    holdout = [{"post": {"url": canonical}}]
    with pytest.raises(ValueError, match="不能包含同一个帖子"):
        validate_refinement_inputs(agent, [{"post": {"url": original}}], holdout)
    second = "local:another-conflict"
    with pytest.raises(ValueError, match=f"{canonical}.*{second}"):
        validate_refinement_inputs(
            agent, [{"post": {"url": original}}, {"post": {"url": second}}], [*holdout, {"post": {"url": second}}]
        )
    agent.rule_source_urls = (original,)
    with pytest.raises(ValueError) as conflicts:
        validate_refinement_inputs(agent, [{"post": {"url": second}}], [*holdout, {"post": {"url": second}}])
    message = str(conflicts.value)
    assert "开发集与留出集不能包含同一个帖子" in message and second in message
    assert "曾用于生成当前规则" in message and canonical in message
    with pytest.raises(ValueError, match="曾用于生成当前规则"):
        validate_refinement_inputs(agent, [{"post": {"url": "fixture:unrelated"}}], holdout)
    alternate = "https://www.douyin.com/video/456"
    monkeypatch.setattr(agent.store, "feedback_sources", lambda: [{"url": original}])
    samples = [
        {"post": {"url": intermediate, "resolved_url": alternate}, "direction": "hotel", "comments": []},
        {"post": {"url": alternate}, "direction": "hotel", "comments": []},
    ]
    summary = dataset_preflight_summary(agent, samples)
    assert summary["previously_reviewed_urls"] == [intermediate, alternate]
    assert summary["rule_source_overlap_urls"] == [intermediate, alternate]
    with pytest.raises(ValueError, match=f"曾用于生成当前规则.*{alternate}"):
        validate_refinement_inputs(
            agent, [{"post": {"url": intermediate, "resolved_url": alternate}}], [{"post": {"url": alternate}}]
        )


def test_web_learns_an_explicit_boundary_note_without_label_change(setup_agent):
    agent, model = setup_agent
    record = agent.analyze_post(post("local:boundary-note"), ["价格多少"])["records"][0]
    assert record["prediction"]["tags"] == {"价格": "中性"}
    client = create_app(agent).test_client()
    url = f"/review/{record['id']}"
    assert client.get(url).status_code == 200
    with client.session_transaction() as session:
        csrf = session["csrf"]
    form = {"csrf": csrf, "revision": 0, "direction": "hotel", "tag:价格": "中性"}
    assert client.post(url, data={**form, "learn_note": 1}).status_code == 409
    assert client.post(url, data={**form, "note": "单纯询价按中性处理"}).status_code == 303
    assert agent.store.get(record["id"])["diagnosis"] is None
    assert (
        client.post(url, data={**form, "revision": 1, "note": "单纯询价按中性处理", "learn_note": 1}).status_code == 303
    )
    assert model.calls[-1]["correction"]["learn_note"] is True
    assert agent.store.get(record["id"])["memory_enabled"] == 1


def test_web_can_correct_unknown_direction_and_feed_router(setup_agent):
    agent, model = setup_agent
    result = agent.analyze_post(post("fixture:unknown", "未知<script>alert(1)</script>"), ["太贵了"])
    assert result["direction"] == "unknown"
    assert result["records"][0]["error"]
    review_id = result["records"][0]["id"]
    url = f"/review/{review_id}?direction=restaurant"
    client = create_app(agent).test_client()
    assert client.post(url).status_code == 403
    response = client.get(url)
    assert response.status_code == 200
    assert b"<script>alert(1)</script>" not in response.data
    with client.session_transaction() as session:
        csrf = session["csrf"]
    response = client.post(
        url,
        data={"csrf": csrf, "revision": 0, "direction": "restaurant", "tag:价格": "负面", "note": "评价的是一家餐厅"},
        follow_redirects=True,
    )
    assert response.status_code == 200
    assert agent.store.get(review_id)["correction"]["direction"] == "restaurant"
    assert agent.store.get(review_id)["diagnosis"]["rules"]
    assert client.get("/?reviewed=1").status_code == 200
    agent.analyze_post(post("fixture:restaurant", "餐厅"), ["太贵了"], persist=False)
    route = [data for data in model.calls if "sources" in data][-1]
    assert route["reviewed_routing_examples"][0]["direction"] == "restaurant"


def test_collection_graph_resumes_login_without_repeating_discovery(setup_agent, tmp_path):
    from contextlib import asynccontextmanager

    from analysis_agent.collection_graph import prepare_collection

    agent, _ = setup_agent
    url = "https://www.dongchedi.com/article/123"
    project = {
        "goal": "问界 M8",
        "queries": [],
        "sources": [],
        "search_domains": ["dongchedi.com"],
        "directions": agent.directions,
    }
    discovery_calls = []
    captures = []

    def discover(task):
        discovery_calls.append(task["queries"])
        return {**task, "sources": [{"url": url, "title": ""}]}

    class Browser:
        @asynccontextmanager
        async def open(self, *, headless):
            yield "automatic" if headless else "manual"

        async def navigate(self, target, session, **kwargs):
            assert (target, session) == (url, "manual")

        async def fetch(self, target, session):
            captures.append((target, session))
            return {"login_required": True} if session == "automatic" else {"post_content": "续航实测"}

    @asynccontextmanager
    async def server():
        yield Browser()

    async def run():
        invocation = {"discover": discover, "open_server": server}
        first = await prepare_collection(tmp_path, project, {"discover_sources": True}, **invocation)
        assert first["login"]["url"] == url
        assert (tmp_path / "login-request.json").exists()

        continuation = asyncio.create_task(
            prepare_collection(tmp_path, project, {"login_action": "open"}, **invocation)
        )
        async with asyncio.timeout(5):
            while not (tmp_path / "login-window.json").exists():
                if continuation.done():
                    await continuation
                    raise AssertionError("The login browser did not become available")
                await asyncio.sleep(0.05)
        (tmp_path / "login-continue").touch()
        completed = await continuation
        assert completed["pages"][url]["post_content"] == "续航实测"
        assert not (tmp_path / "login-request.json").exists()

    asyncio.run(run())
    assert discovery_calls == [["问界 M8"]]
    assert captures == [(url, "automatic"), (url, "manual")]


def test_collection_graph_login_wait_times_out(setup_agent, tmp_path):
    from contextlib import asynccontextmanager

    from analysis_agent.collection_graph import prepare_collection

    agent, _ = setup_agent
    url = "https://www.dongchedi.com/article/123"
    project = {
        "goal": "问界 M8",
        "queries": [],
        "sources": [{"url": url, "title": "续航实测"}],
        "directions": agent.directions,
    }

    class Browser:
        @asynccontextmanager
        async def open(self, *, headless):
            yield "manual" if not headless else "automatic"

        async def navigate(self, target, session, **kwargs):
            assert target == url

        async def fetch(self, target, session):
            return {"login_required": True}

    @asynccontextmanager
    async def server():
        yield Browser()

    async def run():
        invocation = {"discover": lambda task: task, "open_server": server}
        first = await prepare_collection(tmp_path, project, {}, **invocation)
        assert first["login"]["url"] == url
        result = await prepare_collection(
            tmp_path, project, {"login_action": "open", "login_timeout": 0.05}, **invocation
        )
        assert "超时" in result["login"]["message"]
        assert not (tmp_path / "login-window.json").exists()
        assert not (tmp_path / "login-continue").exists()

    asyncio.run(run())


def test_worker_main_persists_error_and_releases_locks(tmp_path, monkeypatch):
    import sqlite3

    from analysis_agent import collection

    directory = tmp_path / "job"
    directory.mkdir()
    (directory / "options.json").write_text("{}", encoding="utf-8")

    def fail(_directory):
        raise RuntimeError("worker boom")

    monkeypatch.setattr(collection, "run_job", fail)
    with pytest.raises(RuntimeError, match="worker boom"):
        collection.main(str(directory))

    error = json.loads((directory / "worker-error.json").read_text(encoding="utf-8"))
    assert error["stage"] == "run"
    assert error["error_type"] == "RuntimeError"
    assert "worker boom" in error["message"]
    for path in (tmp_path / "worker.sqlite", directory / "worker.sqlite"):
        connection = sqlite3.connect(path, timeout=0)
        try:
            connection.execute("BEGIN EXCLUSIVE")
        finally:
            connection.close()


def test_public_site_search_and_collection(setup_agent, tmp_path, monkeypatch):
    import config
    import main
    from analysis_agent import project as tasks
    from scrapers import public_web

    agent, _ = setup_agent
    url = "https://www.autohome.com.cn/article/123"
    task = tasks.validate_project(
        {
            "goal": "问界 M8 续航",
            "scope": "续航讨论",
            "audience": "车主",
            "directions": agent.directions,
            "queries": ["问界 M8"],
            "search_domains": ["autohome.com.cn"],
        }
    )

    def index(keywords, domains, progress=lambda done: None):
        assert domains == ["autohome.com.cn"]
        return [
            {"url": url, "title": "问界 M8 续航", "snippet": "问界 M8 续航", "keyword": "问界 M8"},
            {
                "url": "https://autohome.com.cn.example.org/article/123",
                "title": "",
                "snippet": "",
                "keyword": "问界 M8",
            },
        ]

    monkeypatch.setattr(tasks, "search_index", index)
    candidates = tasks.search_candidates(task)
    assert [source["url"] for source in candidates] == [url]
    source_file = tmp_path / "posts.xlsx"
    tasks.write_input({**task, "sources": candidates}, source_file)
    assert main.read_input_excel(source_file, allow_public_web=True)[0]["platform_key"] == "public_web"

    html = b'<h1>Road test</h1><article>Range test</article><div itemprop="comment"><span itemprop="text">Good range</span></div>'
    monkeypatch.setattr(public_web, "fetch_html", lambda requested: (requested, html))
    monkeypatch.setattr(config, "MIMO_API_KEY", "test-key")
    monkeypatch.setattr(config, "OUTPUT_DIR", tmp_path)
    monkeypatch.setattr("cli.runner.check_cookies", lambda _: [])
    assert public_web.extract_html(html)["comments"] == [("", "Good range")]
    result = asyncio.run(main.scrape_all(source_file, process_video=False, agent=agent))
    assert result["processed"] == 1
    assert result["remaining"] == 1
    assert result["failed_posts"][0]["url"] == url
    assert list(tmp_path.glob("scrape_result_*.xlsx"))


def test_scrape_pipeline_exports_contextual_analysis(setup_agent, tmp_path, monkeypatch):
    import openpyxl

    import config
    import main
    from scrapers.toutiao import ToutiaoScraper

    agent, model = setup_agent
    monkeypatch.setattr(config, "OUTPUT_DIR", tmp_path)
    monkeypatch.setattr(config, "MIMO_API_KEY", "unused-in-offline-test")
    monkeypatch.setattr("cli.runner.check_cookies", lambda platforms: [])
    monkeypatch.setattr(
        "cli.runner.read_input_excel",
        lambda path, **kwargs: [
            {
                "url": "https://www.toutiao.com/sample",
                "title": "酒店实测",
                "platform_key": "toutiao",
            }
        ],
    )

    async def start(self, **kwargs):
        return None

    async def scrape(self, url):
        return {
            "post_content": "介绍了大堂和客房",
            "narration": "枕头偏硬",
            "comments": [("A", "确实睡不习惯")],
            "comment_warning": "仍有回复待展开",
        }

    monkeypatch.setattr(ToutiaoScraper, "start", start)
    monkeypatch.setattr(ToutiaoScraper, "scrape", scrape)
    monkeypatch.setattr(ToutiaoScraper, "stop", start)
    source = tmp_path / "source.xlsx"
    openpyxl.Workbook().save(source)
    asyncio.run(main.scrape_all(source, process_video=False, agent=agent))

    output = next(tmp_path.glob("scrape_result_*.xlsx"))
    with output.open("rb") as stream:
        workbook = openpyxl.load_workbook(stream)
        rows = list(workbook.worksheets[1].values)
        workbook.close()
    assert rows[0][-4:] == ("评价方向", "复核编号", "原文链接", "评价对象")
    assert rows[1][1:3] == ("中性", "价格")
    assert agent.store.get(rows[1][7])["data"]["narration"] == "枕头偏硬"
    assert model.calls[-1]["body"] == "介绍了大堂和客房"
    assert model.calls[-1]["narration"] == "枕头偏硬"
    client = create_app(agent).test_client()
    report = client.get("/report?format=json").get_json()
    assert report["posts"][0]["comment_warning"] == "仍有回复待展开"
    assert report["posts"][0]["collected_comment_count"] == 1
    assert "仍有回复待展开" in client.get("/report").get_data(as_text=True)
    snapshot_id = report["posts"][0]["id"]
    draft = client.get(f"/post/{snapshot_id}/annotation-draft").get_json()[0]
    assert draft["post"]["comment_warning"] == "仍有回复待展开"
    assert draft["comments"] == [{"text": "确实睡不习惯", "label": None}]
    from analysis_agent.evaluation import dataset_preflight_summary, validate_dataset

    agent.review(rows[1][7], 0, "hotel", {"tags": {"睡眠": "负面"}}, "评价睡眠体验")
    exported = client.get("/evaluation/export")
    assert exported.status_code == 200
    data = validate_dataset(agent, exported.get_json())
    gaps = dataset_preflight_summary(agent, data)["collection_gaps"]
    assert [gap["comment_warning"] for gap in gaps] == ["仍有回复待展开"]


def test_custom_criteria_and_out_of_scope_correction(setup_agent, tmp_path):
    agent, _ = setup_agent
    direction = {
        "name": "交通",
        "description": "轨道交通",
        "target": "线路",
        "tags": {"准点": "列车是否准时"},
        "criteria": ["预告停运与实际晚点分别判断"],
    }
    path = tmp_path / "directions.json"
    path.write_text(json.dumps({"directions": {"transit": direction}}), encoding="utf-8")

    def complete(prompt, data):
        if "sources" in data:
            assert set(data["directions"]) == {"transit"}
            return {"direction": "transit", "target": "地铁线路", "summary": "上班路况"}
        if "correction" in data:
            return {"cause": "把讨论天气误判为交通", "rules": ["只有天气讨论时可留在范围外"]}
        assert data["direction"]["criteria"] == direction["criteria"]
        return {"tags": {"准点": "负面"}, "has_comparison": "否"}

    agent = AnalysisAgent(path, agent.store.path, complete=complete, embed=agent.embed)
    record = agent.analyze_post(post("fixture:weather"), ["今天下雨了"])["records"][0]
    assert record["prediction"]["tags"] == {"准点": "负面"}
    assert agent.review(record["id"], 0, "unknown", {"tags": {}, "has_comparison": "否"}, "范围外")
    assert agent.store.routing_examples(agent.schemas, set(), agent.configuration)[0]["direction"] == "unknown"


def test_natural_language_project_round_trip(setup_agent, tmp_path, monkeypatch):
    import main
    from analysis_agent.project import load_project, write_input

    agent, model = setup_agent
    url = "https://www.toutiao.com/article/123/"

    def complete(prompt, data):
        if "brief" in data:
            assert data["standards"] == "入住效率归服务"
            assert data["presets"]["hotel"]["target"] == agent.directions["hotel"]["target"]
            if "existing_task" in data:
                assert data["existing_task"]["audience"] == "商旅用户"
                return {**data["existing_task"], "audience": "周末亲子游客", "search_freshness": "pm"}
            return {
                "goal": "分析酒店入住体验",
                "audience": "商旅用户",
                "scope": "入住评论",
                "search_platforms": ["toutiao"],
                "search_freshness": "2026-01-01to2026-02-01",
                "queries": ["酒店 入住 商旅", " ", "酒店 入住 商旅", "住客", "酒店", "入住", "排队"],
                "directions": {"hotel": agent.directions["hotel"]},
                "sources": [{"url": "https://www.toutiao.com/invented"}],
            }
        if "candidates" in data:
            return {
                "items": [
                    {"id": 0, "status": "match", "direction": "hotel", "reason": "入住体验"},
                    {"id": 1, "status": "outside", "reason": "与入住体验无关"},
                ]
            }
        assert data["objective"]["audience"] == "商旅用户"
        assert data["objective"]["standards"] == "入住效率归服务"
        return model(prompt, data)

    agent.complete = complete
    client = create_app(agent).test_client()
    assert client.get("/project").status_code == 200
    with client.session_transaction() as session:
        csrf = session["csrf"]
    response = client.post(
        "/project",
        data={
            "csrf": csrf,
            "action": "draft",
            "standards": "入住效率归服务",
            "brief": f"商旅用户入住体验「{url}」及 `https://m.toutiao.com/i123`，https://toutiao.com.example/post",
        },
    )
    import re
    from html import unescape

    draft_json = unescape(re.search(r'id="plan"[^>]*>(.*?)</textarea>', response.get_data(as_text=True), re.S)[1])
    assert json.loads(draft_json)["sources"] == [{"url": url, "title": ""}]
    assert json.loads(draft_json)["queries"] == ["酒店 入住 商旅", "住客", "酒店", "入住"]
    updated = client.post(
        "/project",
        data={"csrf": csrf, "action": "draft", "plan": draft_json, "brief": "目标换成周末亲子游客，搜索近一个月的帖子"},
    )
    updated_plan = json.loads(
        unescape(re.search(r'id="plan"[^>]*>(.*?)</textarea>', updated.get_data(as_text=True), re.S)[1])
    )
    assert updated_plan["audience"] == "周末亲子游客"
    assert updated_plan["search_freshness"] == "pm"
    assert updated_plan["sources"] == json.loads(draft_json)["sources"]

    from analysis_agent.native_search import NativeResult

    def fake_native(queries, start, end):
        for keyword, source in queries:
            if keyword == "住客":
                yield keyword, source, NativeResult(error="今日头条搜索页面读取失败")
                continue
            yield (
                keyword,
                source,
                NativeResult(
                    posts=[
                        {
                            "url": "https://www.toutiao.com/article/456/?ref=weibo.com",
                            "title": "=1+1",
                            "summary": "=1+1",
                        },
                        {"url": "https://www.toutiao.com/article/789/", "title": "", "summary": ""},
                    ],
                    pages=1,
                ),
            )

    monkeypatch.setattr("analysis_agent.project.search_native", fake_native)
    from analysis_agent.project import search_candidates

    failed = []
    found = search_candidates(json.loads(draft_json), failed_queries=failed)
    assert len(found) == 2
    assert found[0]["queries"] == ["酒店 入住 商旅", "酒店", "入住"]
    assert failed == ["住客"]
    with pytest.raises(ValueError, match="站内检索未返回结果"):
        search_candidates({**json.loads(draft_json), "queries": ["住客"]})
    response = client.post("/project", data={"csrf": csrf, "action": "discover", "plan": draft_json})
    plan_json = unescape(re.search(r'id="plan"[^>]*>(.*?)</textarea>', response.get_data(as_text=True), re.S)[1])
    download = client.post("/project", data={"csrf": csrf, "action": "download", "plan": plan_json})
    assert download.status_code == 200
    path = tmp_path / "project.json"
    path.write_bytes(download.data)
    project = load_project(path)
    assert project["sources"][1]["discovery"] == {"queries": ["酒店 入住 商旅", "酒店", "入住"], "reason": "入住体验"}
    workbook = tmp_path / "input.xlsx"
    write_input(project, workbook)
    rows = main.read_input_excel(workbook)
    assert [row["platform_key"] for row in rows] == ["toutiao", "toutiao"]
    assert rows[1]["title"] == "=1+1"
    project_agent = AnalysisAgent(db_path=tmp_path / "project.sqlite", complete=complete, project=project)
    result = project_agent.analyze_post(post(url), ["办理速度太慢"])
    assert result["direction"] == "hotel"

    import sys

    import config
    from scrapers import wechat

    monkeypatch.setattr(config, "MIMO_API_KEY", "unused-in-offline-test")
    monkeypatch.setattr(config, "COOKIE_DIR", tmp_path / "cookies")
    monkeypatch.setattr(config, "OUTPUT_DIR", tmp_path)
    monkeypatch.setattr(wechat, "ensure_default_wechat_config", lambda: None)
    monkeypatch.setattr(main, "setup_logging", lambda: None)
    monkeypatch.setattr(main, "_ensure_wechat_config", lambda requested: None)
    monkeypatch.setattr(main, "check_dependencies", list)
    monkeypatch.setattr(sys, "argv", ["main.py", "--run", "--project", str(path)])
    calls = []

    async def run_all(input_file, platforms, *, agent, **kwargs):
        calls.append(input_file)
        assert main.read_input_excel(input_file) == rows
        assert agent.objective["audience"] == "商旅用户"
        assert agent.store.path == tmp_path / "project.data" / "analysis.sqlite"

    monkeypatch.setattr(main, "run_all", run_all)
    main.main()
    assert len(calls) == 1


def test_review_export_diagnostics_and_configuration_comparison(setup_agent, tmp_path):
    agent, model = setup_agent
    source = post("https://www.toutiao.com/article/101/?utm_source=copy", "酒店")
    record = agent.analyze_post(source, ["睡醒后确实不舒服"])["records"][0]
    assert agent.review(record["id"], 0, "hotel", {"tags": {"睡眠": "负面"}}, "结合枕头口播")
    client = create_app(agent).test_client()
    exported = client.get("/evaluation/export")
    assert exported.status_code == 200
    samples = exported.get_json()
    assert samples[0]["post"]["narration"] == source["narration"]
    samples[0]["post"]["url"] = "http://m.toutiao.com/i101#comments"
    samples[0]["targets"] = ["酒店"]
    path = tmp_path / "held-out.json"
    path.write_text(json.dumps(samples), encoding="utf-8")

    baseline = evaluate(agent, path)
    assert baseline["score"] == 30
    assert baseline["metrics"]["target_accuracy"] == 1
    assert baseline["posts"][0]["comments"][0]["missing_tags"] == ["睡眠"]
    assert baseline["posts"][0]["comments"][0]["extra_tags"] == ["价格"]
    assert not model.calls[-1]["examples"]

    directions = {"hotel": {**agent.directions["hotel"], "criteria": ["枕头体验属于睡眠"]}}
    project = {"goal": "识别睡眠体验", "audience": "住客", "scope": "酒店评论", "directions": directions}

    def complete(prompt, data):
        if data.get("kind") == "单条评论":
            assert data["direction"]["criteria"] == ["枕头体验属于睡眠"]
            return {"tags": {"睡眠": "负面"}, "has_comparison": "否"}
        return model(prompt, data)

    candidate = AnalysisAgent(db_path=agent.store.path, project=project, complete=complete, embed=agent.embed)
    result = compare_results(baseline, evaluate(candidate, path, use_memory=False))
    assert result["score_change"] == 70
    assert result["metric_changes"]["tag_sentiment_f1"] == 1
    assert client.get("/evaluation/export").get_json() == exported.get_json()


def test_mixed_comment_directions_export_and_score_independently(setup_agent):
    from analysis_agent.evaluation import evaluate_dataset, validate_dataset

    agent, _ = setup_agent
    source = post("fixture:mixed", title="酒店入住体验", body="酒店新开业，隔壁的独立餐厅也开业了。")
    result = agent.analyze_post(source, ["房费一般", "隔壁餐厅太贵了"])
    first, second = result["records"]
    agent.review(first["id"], 0, "hotel", {"tags": {"价格": "中性"}}, "指房费")
    agent.review(second["id"], 0, "restaurant", {"tags": {"价格": "负面"}}, "指隔壁独立餐厅")
    assert not agent.store.routing_examples(agent.schemas, set(), agent.configuration)
    client = create_app(agent).test_client()
    response = client.get("/evaluation/export")
    assert response.status_code == 200
    data = response.get_json()
    assert data[0]["direction"] == "hotel" and data[0]["direction_source"] == "model"
    assert [comment["direction"] for comment in data[0]["comments"]] == ["hotel", "restaurant"]
    with pytest.raises(ValueError, match="请核对帖子方向"):
        validate_dataset(agent, data)
    data[0].pop("direction_source")
    report = evaluate_dataset(agent, validate_dataset(agent, data))
    assert report["metrics"]["direction_accuracy"] == 1
    assert report["metrics"]["comment_direction_accuracy"] == 0.5
    assert report["comment_direction_accuracy_by_direction"] == {"hotel": 1.0, "restaurant": 0.0}
    assert report["comment_direction_routes"]["restaurant"] == {"predicted": {"hotel": 1}, "pending": 0, "failed": 0}
    first_score, second_score = report["posts"][0]["comments"]
    assert first_score["exact_match"]
    assert second_score["missing_tags"] == ["价格"]
    assert second_score["extra_tags"] == ["价格"]
    assert second_score["sentiment_errors"] == {}
    assert not second_score["exact_match"] and second_score["tag_f1"] == 0
    assert second_score["expected_direction"] == "restaurant"
    assert second_score["predicted_direction"] == "hotel"
    assert report["by_label"]["hotel"]["价格"]["extra"] == 1
    assert report["by_label"]["restaurant"]["价格"]["missed"] == 1
    assert report["by_label"]["restaurant"]["口味"]["f1"] is None
    assert evaluate_dataset(agent, data, weights={"comment_direction_accuracy": 100})["score"] == 50

    agent.confirm_post_direction(
        source | {"direction": "hotel"},
        [first["text"], second["text"]],
        "hotel",
        snapshot_id=result["snapshot_id"],
        previous_snapshot="",
    )
    confirmed = client.get("/evaluation/export").get_json()[0]
    assert "direction_source" not in confirmed
    assert [comment.get("direction", confirmed["direction"]) for comment in confirmed["comments"]] == [
        "hotel",
        "restaurant",
    ]
    agent.analyze_post(source, [first["text"], second["text"]])
    assert client.get("/evaluation/export").get_json()[0] == confirmed

    model = agent.complete

    def complete(prompt, payload):
        if payload.get("text") == "隔壁餐厅太贵了":
            if "comment_directions" in payload:
                return {"direction": "restaurant"}
            assert payload["direction"] == agent.directions["restaurant"]
            return {"tags": {"价格": "负面"}, "target": "隔壁餐厅"}
        return model(prompt, payload)

    agent.complete = complete
    report = evaluate_dataset(agent, validate_dataset(agent, [confirmed]))
    assert report["score"] == 100
    updated = agent.analyze_post({**source, "url": "fixture:new-mixed"}, [second["text"]])
    record = agent.store.get(updated["records"][0]["id"])
    assert record["direction"] == "restaurant" and record["data"]["direction"] == "hotel"
    assert record["target"] == "隔壁餐厅"


def test_refine_scope_exclusion_when_post_direction_is_wrong(setup_agent):
    from analysis_agent.refinement import refine_datasets

    original, model = setup_agent
    project = {"goal": "评价体验", "audience": "顾客", "scope": "住宿和餐饮", "directions": original.directions}
    rule = "仅评价视频剪辑时排除住宿方向"

    def complete(prompt, payload):
        if "development_routing_errors" in payload:
            return {"routing_criteria": {}}
        if "development_comment_routing_errors" in payload:
            error = payload["development_comment_routing_errors"][0]
            assert error["post_direction"] == "hotel"
            assert error["expected_post_direction"] == "restaurant"
            assert error["model_evidence"] == {"价格": "剪辑太快"}
            assert not error["analysis_error"]
            return {"routing_criteria": {"hotel": [rule]}}
        if rule in payload.get("comment_directions", {}).get("hotel", {}).get("comment_routing_criteria", []):
            return {"direction": "unknown", "scope": "out_of_scope", "scope_quote": payload["text"]}
        if payload.get("text") == "视频剪辑太快":
            return {"tags": {"价格": "负面"}, "evidence": {"价格": "剪辑太快"}}
        return model(prompt, payload)

    agent = AnalysisAgent(store=original.store, project=project, complete=complete)
    development, holdout = (
        [
            {
                "post": post(f"local:{key}"),
                "direction": "restaurant",
                "comments": [{"text": text, "direction": "unknown", "label": {"tags": {}, "has_comparison": "否"}}],
            }
        ]
        for key, text in (("dev", "视频剪辑太快"), ("holdout", "镜头切换太频繁"))
    )
    _, result = refine_datasets(agent, project, development, holdout)
    assert result["added_comment_routing_criteria"] == {"hotel": [rule]}
    assert result["holdout"]["candidate"]["scope_counts"]["correctly_excluded"] == 1
    assert result["holdout"]["candidate"]["scope_counts"]["excluded_with_quote"] == 1


def test_refine_comment_direction_rule_on_independent_holdout(setup_agent):
    from analysis_agent.refinement import refine_datasets

    original, model = setup_agent
    project = {"goal": "评价体验", "audience": "顾客", "scope": "住宿和餐饮", "directions": original.directions}
    project["evaluation_weights"] = {"target_accuracy": 100}
    rule = "评论评价独立餐厅的菜品时归餐饮"

    def complete(prompt, payload):
        if "development_comment_routing_errors" in payload:
            assert payload["development_comment_routing_errors"][0]["text"] == "隔壁餐厅的菜太咸"
            assert [entry["text"] for entry in payload["development_routing_controls"]] == ["房费是多少"]
            assert "街对面" not in json.dumps(payload, ensure_ascii=False)
            return {"routing_criteria": {"restaurant": [rule]}}
        options = payload.get("comment_directions", {})
        if rule in options.get("restaurant", {}).get("comment_routing_criteria", []):
            return {"direction": "restaurant"}
        if payload.get("kind") == "单条评论" and payload["direction"].get("comment_routing_criteria"):
            return {"tags": {"口味": "负面"}}
        return model(prompt, payload)

    agent = AnalysisAgent(db_path=original.store.path, project=project, complete=complete)

    def sample(key, comment):
        return {
            "post": post(key),
            "direction": "hotel",
            "comments": [
                {"text": comment, "direction": "restaurant", "label": {"tags": {"口味": "负面"}}},
            ],
        }

    holdout = sample("fixture:holdout", "街对面那家店的菜太咸")
    holdout["targets"] = ["酒店"]
    already_correct = {
        "post": post("fixture:already-correct"),
        "direction": "hotel",
        "comments": [
            {"text": "房费是多少", "label": {"tags": {"价格": "中性"}}},
        ],
    }
    candidate, result = refine_datasets(
        agent, project, [sample("fixture:dev", "隔壁餐厅的菜太咸"), already_correct], [holdout]
    )
    assert result["holdout"]["candidate"]["score_weights"] == {"target_accuracy": 100}
    assert result["holdout"]["baseline"]["score_weights"] == {"target_accuracy": 100}
    draft_weights = {"tag_f1": 100}
    rescored_draft, draft_result = refine_datasets(
        agent,
        {**project, "evaluation_weights": draft_weights},
        [sample("fixture:dev", "隔壁餐厅的菜太咸"), already_correct],
        [holdout],
    )
    assert rescored_draft["evaluation_weights"] == draft_weights
    assert rescored_draft["refinement_evaluation"]["score_weights"] == {"target_accuracy": 100}
    assert draft_result["holdout"]["candidate"]["score_weights"] == {"target_accuracy": 100}
    assert result["added_comment_routing_criteria"] == {"restaurant": [rule]}
    assert result["holdout"]["metric_changes"]["comment_direction_accuracy"] == 1
    assert result["holdout"]["metric_changes"]["direction_accuracy"] == 0
    assert candidate["directions"]["restaurant"]["comment_routing_criteria"] == [rule]
    assert candidate["rule_source_urls"] == ["fixture:dev", "fixture:already-correct"]
    from analysis_agent.project import validate_project

    candidate = validate_project(candidate)
    assert candidate["refinement_evaluation"]["candidate_score"] == result["holdout"]["candidate"]["score"]
    updated = AnalysisAgent(db_path=agent.store.path, project=candidate, complete=complete, embed=agent.embed)
    client = create_app(updated, active_project=candidate).test_client()
    assert client.get("/report?format=json").get_json()["rule_source_urls"] == candidate["rule_source_urls"]
    assert "曾用于生成规则的帖子" in client.get("/report").get_data(as_text=True)
    assert "生成候选规则时的留出集得分" in client.get("/report").get_data(as_text=True)
    assert "当前草稿与评测配置一致" in client.get("/project").get_data(as_text=True)
    changed_weights = {**candidate, "evaluation_weights": {"tag_f1": 100}}
    changed_client = create_app(updated, active_project=changed_weights).test_client()
    assert "请核对当前规则、权重与分析流程版本" in changed_client.get("/project").get_data(as_text=True)
    assert (
        candidate["refinement_evaluation"]["pipeline_version"]
        == result["holdout"]["candidate"]["provenance"]["pipeline_version"]
    )
    rescored = AnalysisAgent(db_path=agent.store.path, project=changed_weights, complete=complete, embed=agent.embed)
    rescored_client = create_app(rescored, active_project=changed_weights).test_client()
    assert rescored.configuration == updated.configuration
    assert "当前综合分权重与当时评测使用的权重不同" in rescored_client.get("/report").get_data(as_text=True)
    assert rescored_client.get("/report?format=json").get_json()["evaluation_weights"] == {"tag_f1": 100}
    with pytest.raises(ValueError, match="曾用于生成当前规则"):
        refine_datasets(updated, candidate, [holdout], [sample("fixture:dev", "隔壁餐厅的菜太咸")])
    assert "comment_routing_criteria" not in project["directions"]["restaurant"]


def test_custom_project_routes_explicit_comments_when_post_direction_unknown(setup_agent):
    from analysis_agent.evaluation import evaluate_dataset, validate_dataset
    from analysis_agent.report import build_report

    agent, model = setup_agent
    project = {"goal": "评价住宿和餐饮", "audience": "顾客", "scope": "消费体验", "directions": agent.directions}

    def complete(prompt, payload):
        if payload.get("text") == "餐厅太贵了" and "comment_directions" in payload:
            assert payload["post_title"].startswith("未知")
            return {"direction": "restaurant"}
        return model(prompt, payload)

    custom = AnalysisAgent(db_path=agent.store.path, project=project, complete=complete, embed=agent.embed)
    result = custom.analyze_post(post("fixture:ambiguous-post", title="未知"), ["餐厅太贵了", "确实"])
    assert result["direction"] == "unknown" and result["error"] == "方向待确认"
    assert [row["direction"] for row in result["records"]] == ["restaurant", "unknown"]
    report = build_report(custom)
    assert report["totals"]["unresolved"] == report["totals"]["model_only"] == 1
    assert report["totals"]["out_of_scope"] == 0
    review_id = result["records"][1]["id"]
    assert custom.review(review_id, 0, "unknown", {"tags": {}}, "与评价范围无关")
    assert build_report(custom)["totals"]["out_of_scope"] == 1
    traced = custom.analyze_post(post("local:known-context"), ["确实"], persist=False)
    assert model.calls[-1]["scope_examples"][0]["id"] == review_id
    scope_trace = traced["records"][0]["memory_examples"][0]
    assert scope_trace["id"] == review_id and scope_trace["direction"] == "unknown"
    client = create_app(custom, active_project=project).test_client()
    assert client.get("/report?format=json").get_json()["classification_memory_counts"]["unknown"] == 1
    assert "范围外 · 1 条" in client.get("/report").get_data(as_text=True)
    dataset = [
        {
            "post": post("fixture:ambiguous-evaluation", title="未知"),
            "direction": "unknown",
            "comments": [
                {"text": "餐厅太贵了", "direction": "restaurant", "label": {"tags": {"价格": "中性"}}},
                {"text": "确实", "label": {"tags": {}, "has_comparison": "否"}},
            ],
        }
    ]
    evaluated = evaluate_dataset(custom, validate_dataset(custom, dataset), use_memory=False)
    assert evaluated["posts"][0]["post_direction_pending"]
    assert evaluated["scope_counts"]["pending"] == 1
    assert evaluated["comment_direction_routes"]["unknown"] == {"predicted": {}, "pending": 1, "failed": 0}
    assert evaluated["scope_counts"]["correctly_excluded"] == 0
    assert evaluated["metrics"]["comment_direction_accuracy"] == 0.5
    assert evaluated["posts"][0]["comments"][0]["exact_match"]
    pending = evaluated["posts"][0]["comments"][1]
    assert not pending["exact_match"] and pending["tag_sentiment_f1"] == 0

    def explicitly_outside(prompt, payload):
        if payload.get("text") == "确实":
            return {"direction": "unknown", "scope": "out_of_scope", "scope_quote": "确实"}
        return complete(prompt, payload)

    custom.complete = explicitly_outside
    evaluated = evaluate_dataset(custom, dataset, use_memory=False)
    assert evaluated["posts"][0]["post_direction_pending"]
    assert evaluated["scope_counts"]["correctly_excluded"] == 1
    assert evaluated["scope_counts"]["excluded_with_quote"] == 1
    assert evaluated["posts"][0]["comments"][1]["model_evidence"] == {"范围外依据": "确实"}
    assert evaluated["metrics"]["comment_direction_accuracy"] == 1

    def fail_comment(prompt, payload):
        if payload.get("text") == "确实":
            raise ValueError("temporary error")
        return complete(prompt, payload)

    custom.complete = fail_comment
    evaluated = evaluate_dataset(custom, dataset, use_memory=False)
    assert evaluated["metrics"]["comment_direction_accuracy"] == 0.5
    assert evaluated["run_counts"] == {
        "posts": 1,
        "comments": 2,
        "post_route_failures": 0,
        "comments_skipped_by_route_failure": 0,
        "comment_analysis_failures": 1,
        "post_directions_pending": 1,
    }
    assert not evaluated["posts"][0]["comments"][1]["exact_match"]


def test_body_label_failure_preserves_comment_analysis(setup_agent):
    from analysis_agent.replay import reanalyze
    from analysis_agent.report import build_report

    agent, model = setup_agent

    def complete(prompt, data):
        if data.get("kind") == "正文和口播":
            return {"tags": {"未配置标签": "负面"}}
        return model(prompt, data)

    agent.complete = complete
    result = agent.analyze_post(post("fixture:body-label"), ["房费一般"])
    assert not result["error"] and result["post_label_error"]
    assert result["records"][0]["prediction"]["tags"] == {"价格": "中性"}
    assert reanalyze(agent)["remaining"] == 0
    report = build_report(agent)
    assert report["totals"]["unresolved"] == 0
    assert report["posts"][0]["post_label_error"]


def test_routing_rule_update_reuses_compatible_label_feedback(setup_agent):
    from analysis_agent.replay import reanalyze
    from analysis_agent.report import build_report

    agent, model = setup_agent
    project = {"goal": "客房体验", "audience": "住客", "scope": "住宿", "directions": agent.directions}
    original = AnalysisAgent(db_path=agent.store.path, project=project, complete=model, embed=agent.embed)
    source = post("fixture:keep-feedback")
    record = original.analyze_post(source, ["房费太贵"])["records"][0]
    original.review(record["id"], 0, "hotel", {"tags": {"价格": "负面"}}, "表达价格不满")
    directions = {
        **agent.directions,
        "hotel": {**agent.directions["hotel"], "comment_routing_criteria": ["评价独立餐厅时归餐饮"]},
    }
    updated = AnalysisAgent(
        db_path=agent.store.path, project={**project, "directions": directions}, complete=model, embed=agent.embed
    )
    assert updated.configuration != original.configuration
    assert updated.schemas["hotel"] == original.schemas["hotel"]
    assert reanalyze(updated)["remaining"] == 0
    assert build_report(updated)["totals"]["reviewed"] == 1
    updated.analyze_post(post("fixture:similar-feedback"), ["房费太贵"], persist=False)
    assert model.calls[-1]["examples"][0]["id"] == record["id"]
    predicted = updated.analyze_post(post("fixture:trace-feedback"), ["房费太贵"])["records"][0]
    trace = updated.store.get(predicted["id"])["memory_examples"]
    assert trace[0]["id"] == record["id"] and trace[0]["rules"]
    page = create_app(updated).test_client().get(f"/review/{predicted['id']}").get_data(as_text=True)
    assert "本次分类使用的人工纠偏样例" in page and trace[0]["rules"][0] in page

    from analysis_agent.settings import schema_version

    legacy = schema_version({"direction": directions["hotel"], "objective": updated.objective})
    with updated.store.connection() as db:
        db.execute(
            "UPDATE reviews SET correction=json_set(correction, '$.schema', ?) WHERE id=?", (legacy, record["id"])
        )
        db.execute("UPDATE memory SET schema_version=? WHERE review_id=?", (legacy, record["id"]))
    reopened = AnalysisAgent(
        db_path=agent.store.path, project={**project, "directions": directions}, complete=model, embed=agent.embed
    )
    assert reopened.store.get(record["id"])["correction"]["schema"] == reopened.schemas["hotel"]
    assert build_report(reopened)["totals"]["reviewed"] == 1
    reopened.analyze_post(post("fixture:after-migration"), ["房费太贵"], persist=False)
    assert model.calls[-1]["examples"][0]["id"] == record["id"]
    assert reopened.review(predicted["id"], 0, "hotel", {"tags": {"价格": "中性"}}, "人工调整价格情感")
    assert model.calls[-1]["memory_examples"] == trace
    reopened.store.set_memory_enabled(predicted["id"], 1, False)
    model.fail_diagnosis = True
    with pytest.raises(ValueError, match="temporary model error"):
        reopened.review(predicted["id"], 2, "hotel", {"tags": {"价格": "中性"}}, "补充评价边界", learn_note=True)
    model.fail_diagnosis = False
    assert reopened.retry_feedback(predicted["id"], 3)
    assert reopened.store.get(predicted["id"])["memory_enabled"] == 0
    old = reopened.store.get(predicted["id"])

    class NewEmbedding:
        version = "test-new-embedding"

        def __call__(self, text):
            return [1.0, 0.5]

    reopened.embed = NewEmbedding()
    client = create_app(reopened).test_client()
    url = f"/review/{predicted['id']}"
    stale_queue = client.get("/?reviewed=1&reason=memory_stale").get_data(as_text=True)
    assert f"/review/{record['id']}" in stale_queue
    assert url not in stale_queue
    assert "用当前模型重建向量" in client.get(url).get_data(as_text=True)
    with client.session_transaction() as session:
        csrf = session["csrf"]
    form = {"csrf": csrf, "revision": old["revision"], "action": "refresh_memory_vector"}
    assert client.post(url, data=form).status_code == 303
    assert client.post(url, data=form).status_code == 409
    refreshed = reopened.store.get(predicted["id"])
    assert refreshed["memory_vector_version"] == NewEmbedding.version
    assert refreshed["diagnosis"] == old["diagnosis"] and refreshed["memory_enabled"] == 0
    source = post("local:after-vector-rebuild")
    disabled = reopened.analyze_post(source, ["这家房费太贵"], persist=False)
    assert disabled["records"][0]["memory_examples"] == []
    enabled = client.post(url, data={"csrf": csrf, "revision": refreshed["revision"], "action": "enable_memory"})
    assert enabled.status_code == 303
    retrieved = reopened.analyze_post(source, ["这家房费太贵"], persist=False)
    assert [item["id"] for item in retrieved["records"][0]["memory_examples"]] == [predicted["id"]]
    assert reopened.store.get(predicted["id"])["diagnosis"] == old["diagnosis"]


def test_report_preserves_review_across_short_and_standard_urls(setup_agent):
    from analysis_agent.report import build_report

    original, model = setup_agent
    short = "https://v.douyin.com/example/"
    standard = "https://www.douyin.com/video/123"
    project = {
        "goal": "客房体验",
        "audience": "住客",
        "scope": "住宿",
        "directions": original.directions,
        "sources": [{"url": short}],
    }
    agent = AnalysisAgent(db_path=original.store.path, project=project, complete=model, embed=original.embed)
    source = post(short) | {"resolved_url": standard}
    record = agent.analyze_post(source, ["房费太贵"])["records"][0]
    agent.review(record["id"], 0, "hotel", {"tags": {"价格": "负面"}}, "明确表达不满")
    agent.analyze_post({**source, "url": standard, "resolved_url": ""}, ["房费太贵"])
    report = build_report(agent)
    assert report["coverage"] == {"selected": 1, "analyzed": 1, "pending_urls": [], "incomplete_urls": []}
    assert report["totals"]["posts"] == report["totals"]["reviewed"] == 1
    assert report["posts"][0]["url"] == standard
    assert report["posts"][0]["comments"][0]["id"] == record["id"]
    from analysis_agent.replay import reanalyze

    agent.analyze_post({**source, "url": standard, "resolved_url": "", "body": "最新正文"}, ["最新留言"])
    replay = reanalyze(agent, resume=True)
    assert replay["available"] == 1 and replay["remaining"] == 0
    assert replay["posts"][0]["url"] == standard
    assert build_report(agent)["posts"][0]["comments"][0]["text"] == "最新留言"


def test_report_uses_human_decision_and_latest_snapshot(setup_agent):
    agent, model = setup_agent
    url = "https://www.toutiao.com/article/101/?utm_source=copy"
    source = post(url, "酒店")
    result = agent.analyze_post(source, ["睡醒后不舒服", "询问价格"])
    first = result["records"][0]
    model.fail_diagnosis = True
    with pytest.raises(ValueError):
        agent.review(first["id"], 0, "hotel", {"tags": {"睡眠": "负面", "客房体验": "负面"}}, "枕头太硬")
    agent.analyze_post({**source, "url": "http://toutiao.com/article/101#comments"}, ["睡醒后不舒服", "询问价格"])
    agent.analyze_post(post("fixture:unknown", "未知"), ["<script>bad</script>"])
    client = create_app(agent).test_client()
    response = client.get("/report?format=json")
    assert response.status_code == 200
    report = response.get_json()
    assert report["totals"] == {
        "posts": 2,
        "comments": 3,
        "reviewed": 1,
        "model_only": 1,
        "unresolved": 1,
        "out_of_scope": 0,
        "diagnosis_pending": 1,
    }
    tags = report["directions"]["hotel"]["tags"]
    assert tags["睡眠"]["负面"] == tags["客房体验"]["负面"] == tags["价格"]["中性"] == 1
    assert report["posts"][1]["comments"][0]["id"] == first["id"]
    assert b"<script>bad</script>" not in client.get("/report").data

    agent.analyze_post({**source, "narration": "房价更新"}, ["睡醒后不舒服"])
    changed = client.get("/report?format=json").get_json()
    assert changed["totals"]["reviewed"] == 0
    assert changed["totals"]["posts"] == 2


def test_project_report_is_scoped_to_active_sources_and_configuration(setup_agent):
    agent, model = setup_agent
    urls = ["https://www.toutiao.com/article/1/", "https://www.toutiao.com/article/2/"]
    project = {
        "goal": "酒店体验",
        "audience": "旅客",
        "scope": "住宿评论",
        "directions": agent.directions,
        "sources": [{"url": url} for url in urls],
    }

    def report_agent(config):
        return AnalysisAgent(db_path=agent.store.path, complete=model, embed=agent.embed, project=config)

    original = report_agent(project)
    for url in urls:
        original.analyze_post(post(url), ["价格怎么样"])
    changed_sources = report_agent({**project, "sources": [{"url": urls[0]}]})
    report = create_app(changed_sources).test_client().get("/report?format=json").get_json()
    assert [entry["url"] for entry in report["posts"]] == urls[:1]

    changed_scope = report_agent({**project, "scope": "仅包含入住办理"})
    report = create_app(changed_scope).test_client().get("/report?format=json").get_json()
    assert report["totals"]["posts"] == 0
    assert report["coverage"] == {"selected": 2, "analyzed": 0, "pending_urls": urls, "incomplete_urls": []}


def test_candidate_screening_keeps_links_when_model_unavailable(setup_agent):
    from requests import Timeout

    from analysis_agent.project import assess_candidates

    agent, _ = setup_agent
    project = {"goal": "手机续航", "audience": "通勤用户", "scope": "续航实测", "directions": agent.directions}
    source = {"url": "https://www.toutiao.com/article/123/", "title": "续航实测", "snippet": "通勤续航"}

    def timeout(prompt, payload):
        raise Timeout()

    result = assess_candidates(project, [source], complete=timeout)[0]
    assert result["url"] == source["url"] and result["status"] == "uncertain"
    assert "模型初筛未完成" in result["reason"]


def test_project_loads_standards_file_without_model_call(setup_agent):
    from io import BytesIO

    agent, model = setup_agent
    project = {
        "goal": "体验",
        "audience": "住客",
        "scope": "客房",
        "directions": agent.directions,
        "standards": "原有规则",
    }
    client = create_app(agent, active_project=project).test_client()
    client.get("/project")
    with client.session_transaction() as session:
        csrf = session["csrf"]
    response = client.post(
        "/project",
        data={
            "csrf": csrf,
            "action": "load_standards",
            "plan": json.dumps(project),
            "standards_file": (BytesIO("排队归服务".encode("utf-8-sig")), "rules.md"),
        },
    )
    assert response.status_code == 200
    assert "原有规则" in response.get_data(as_text=True) and "排队归服务" in response.get_data(as_text=True)
    assert not model.calls
    fresh = create_app(agent).test_client()
    fresh.get("/project")
    with fresh.session_transaction() as session:
        csrf = session["csrf"]
    manual = fresh.post("/project", data={"csrf": csrf, "action": "manual", "standards": "排队归服务"})
    assert manual.status_code == 200
    assert 'id="direction-presets"' in manual.get_data(as_text=True)
    assert "排队归服务" in manual.get_data(as_text=True)
    incomplete = {
        "goal": "",
        "audience": "",
        "scope": "",
        "standards": "排队归服务",
        "directions": {},
        "queries": [],
        "sources": [],
    }
    loaded = fresh.post(
        "/project",
        data={
            "csrf": csrf,
            "action": "load_standards",
            "plan": json.dumps(incomplete),
            "standards_file": (BytesIO("漏打扫归卫生".encode()), "rules.txt"),
        },
    )
    page = loaded.get_data(as_text=True)
    edited = json.loads(page.split('id="project-data" type="application/json">', 1)[1].split("</script>", 1)[0])
    assert edited == {**incomplete, "standards": "排队归服务\n\n漏打扫归卫生"}
    assert 'id="standards"' not in page
    exported = fresh.post(
        "/project",
        data={"csrf": csrf, "action": "download_directions", "plan": json.dumps({"directions": agent.directions})},
    )
    assert exported.get_json() == {"directions": agent.directions}
    assert 'filename="directions.json"' in exported.headers["Content-Disposition"]
    hotel = {**agent.directions["hotel"], "name": "本项目酒店方向"}
    imported = fresh.post(
        "/project",
        data={
            "csrf": csrf,
            "action": "import_directions",
            "plan": json.dumps(
                {"goal": "", "audience": "", "scope": "", "directions": {"hotel": hotel}, "sources": []}
            ),
            "directions_file": (BytesIO(exported.data), "directions.json"),
        },
    )
    page = imported.get_data(as_text=True)
    assert imported.status_code == 200 and "保留了同名方向" in page
    merged = json.loads(page.split('id="project-data" type="application/json">', 1)[1].split("</script>", 1)[0])
    assert merged["directions"]["hotel"] == hotel
    assert merged["directions"]["restaurant"] == agent.directions["restaurant"]
    assert not model.calls


def test_context_comparison_reports_changed_predictions(setup_agent, tmp_path):
    agent, model = setup_agent

    def complete(prompt, data):
        if data.get("kind") == "单条评论" and data["narration"]:
            return {"tags": {"睡眠": "负面"}, "has_comparison": "否"}
        return model(prompt, data)

    agent.complete = complete
    dataset = tmp_path / "context.json"
    dataset.write_text(
        json.dumps(
            [
                {
                    "post": post("fixture:context"),
                    "direction": "hotel",
                    "comments": [{"text": "确实不舒服", "label": {"tags": {"睡眠": "负面"}, "has_comparison": "否"}}],
                }
            ]
        ),
        encoding="utf-8",
    )
    baseline = evaluate(agent, dataset, include_post_context=False, use_memory=False)
    assert model.calls[0]["sources"]["body"] == model.calls[0]["sources"]["narration"] == ""
    assert model.calls[-1]["context"]["summary"] == ""
    without_title = evaluate(agent, dataset, include_title=False, use_memory=False)
    assert without_title["inputs"]["title"] is False
    assert without_title["posts"][0]["comments"][0]["source_excerpts"]["narration"]
    candidate = evaluate(agent, dataset, use_memory=False)
    comparison = compare_results(baseline, candidate)
    changed = comparison["comment_metric_changes"][0]

    def equally_wrong(prompt, data):
        if data.get("kind") == "单条评论":
            return {"tags": {"服务": "负面"}, "has_comparison": "否"}
        return model(prompt, data)

    agent.complete = equally_wrong
    tied = compare_results(baseline, evaluate(agent, dataset, use_memory=False))
    assert tied["score_change"] == 0
    assert tied["comment_metric_changes"][0]["metric_changes"] == {}
    assert tied["comment_metric_changes"][0]["after_label_errors"]["extra_tags"] == ["服务"]

    def unavailable(prompt, data):
        if data.get("kind") == "单条评论":
            raise ValueError("模型暂不可用")
        return complete(prompt, data)

    agent.complete = unavailable
    failed = compare_results(candidate, evaluate(agent, dataset, use_memory=False))
    assert not failed["regressed"]
    assert failed["analysis_failures"][0]["after_error"] == "标签或情感分析失败"
    agent.complete = complete
    assert baseline["provenance"]["dataset"] == candidate["provenance"]["dataset"]
    altered = json.loads(dataset.read_text(encoding="utf-8"))
    altered[0]["post"]["body"] = "修改后的正文"
    dataset.write_text(json.dumps(altered), encoding="utf-8")
    with pytest.raises(ValueError, match="同一份评测数据"):
        compare_results(candidate, evaluate(agent, dataset, use_memory=False))
    assert changed["before_source_excerpts"] == {"body": "", "narration": ""}
    assert changed["after_source_excerpts"]["narration"] == post("fixture:context")["narration"]
    assert comparison["improved"][0]["number"] == 1
    assert comparison["improved"][0]["after"]["tags"] == {"睡眠": "负面"}
    assert not comparison["regressed"]


@pytest.mark.parametrize(
    ("targets", "comparison"),
    [
        (None, "否"),
        (["青禾酒店", "青禾酒店"], "否"),
        (["上周房价", "这周房价"], "否"),
        (["青禾酒店", "白石酒店"], "是"),
    ],
)
def test_comparison_requires_two_distinct_targets(setup_agent, targets, comparison):
    agent, model = setup_agent

    def complete(prompt, data):
        if data.get("kind") == "单条评论":
            return {"tags": {"价格": "负面"}, "has_comparison": "是", "comparison_targets": targets}
        return model(prompt, data)

    agent.complete = complete
    record = agent.analyze_post(post("fixture:comparison"), ["这个贵多了"], persist=False)["records"][0]
    assert record["prediction"]["has_comparison"] == comparison


def test_comment_target_correction_updates_report_memory_and_evaluation(setup_agent, tmp_path):
    agent, model = setup_agent

    def complete(prompt, data):
        if data.get("kind") == "单条评论":
            return {"target": "旧店", "tags": {"价格": "中性"}, "has_comparison": "否"}
        return model(prompt, data)

    agent.complete = complete
    source = post("fixture:target-train", "青禾酒店", body="旧店已关，文中对比了新店的价格。")
    result = agent.analyze_post(source, ["新店房价是多少？"])
    record = result["records"][0]
    assert result["context"]["target"] == "青禾酒店" and record["target"] == "旧店"
    client = create_app(agent).test_client()
    url = f"/review/{record['id']}"
    assert client.get(url).status_code == 200
    with client.session_transaction() as session:
        csrf = session["csrf"]
    response = client.post(
        url, data={"csrf": csrf, "revision": 0, "direction": "hotel", "target": "新店", "tag:价格": "中性"}
    )
    assert response.status_code == 303
    reviewed = agent.store.get(record["id"])
    assert reviewed["correction"]["learn"] and reviewed["diagnosis"]
    assert model.calls[-1]["predicted_target"] == "旧店"
    report = client.get("/report?format=json").get_json()
    assert report["directions"]["hotel"]["targets"]["新店"]["价格"]["中性"] == 1
    assert report["posts"][0]["context"]["target"] == "青禾酒店"
    sample = client.get("/evaluation/export").get_json()
    assert sample[0]["comments"][0]["target"] == "新店"
    dataset = tmp_path / "target.json"
    dataset.write_text(json.dumps(sample), encoding="utf-8")
    result = evaluate(agent, dataset)
    assert result["metrics"]["comment_target_accuracy"] == 0
    assert result["posts"][0]["comments"][0]["exact_match"] is False
    examples = agent.store.retrieve(
        "hotel",
        agent.schemas["hotel"],
        agent.embed.version,
        agent.embed(agent.vector_text(record["text"], reviewed["data"]["context"])),
        set(),
    )
    assert examples[0]["target"] == "新店"


def test_agent_resume_retries_failures_and_reprocesses_after_rule_change(setup_agent, tmp_path, monkeypatch):
    import openpyxl

    import config
    import main
    from scrapers.toutiao import ToutiaoScraper

    agent, model = setup_agent
    urls = [f"https://www.toutiao.com/article/{number}/" for number in range(1, 4)]
    rows = [{"url": url, "title": "酒店", "platform_key": "toutiao"} for url in urls]
    calls = []
    failures = {urls[0]}

    async def noop(self, **kwargs):
        """No-op scraper lifecycle for tests."""

    async def scrape(self, url):
        calls.append(url)
        if url in failures:
            raise ValueError("temporary scrape failure")
        return {"post_content": "酒店新开业", "comments": [("A", "一晚多少钱？")]}

    monkeypatch.setattr(config, "OUTPUT_DIR", tmp_path)
    monkeypatch.setattr(config, "MIMO_API_KEY", "unused-in-offline-test")
    monkeypatch.setattr("cli.runner.check_cookies", lambda platforms: [])
    monkeypatch.setattr("cli.runner.read_input_excel", lambda path, **kwargs: rows)
    monkeypatch.setattr(ToutiaoScraper, "start", noop)
    monkeypatch.setattr(ToutiaoScraper, "stop", noop)
    monkeypatch.setattr(ToutiaoScraper, "scrape", scrape)
    source = tmp_path / "posts.xlsx"
    openpyxl.Workbook().save(source)

    def run(current, **kwargs):
        asyncio.run(main.scrape_all(source, process_video=False, agent=current, **kwargs))

    run(agent, batch_size=2)
    assert calls == urls[:2]
    checkpoint = next(tmp_path.glob("agent_checkpoint_*.jsonl"))
    with checkpoint.open("a", encoding="utf-8") as file:
        file.write('{"incomplete":')
    run(agent, resume=True, batch_size=1)
    assert calls == [*urls]
    failures.clear()
    run(agent, resume=True)
    assert calls == [*urls, urls[0]]
    run(agent, resume=True)
    assert calls == [*urls, urls[0]]

    # A restored or empty database cannot resume against references to missing snapshots.
    with agent.store.connection() as db:
        db.execute("DELETE FROM reviews")
        db.execute("DELETE FROM posts")
    run(agent, resume=True)
    assert calls == [*urls, urls[0], *urls]

    changed = dict(agent.directions)
    changed["hotel"] = {**changed["hotel"], "criteria": ["明确询问房费时标价格"]}
    directions = tmp_path / "directions.json"
    directions.write_text(json.dumps({"directions": changed}), encoding="utf-8")
    updated = AnalysisAgent(directions, agent.store.path, complete=model, embed=agent.embed)
    run(updated, resume=True)
    assert calls == [*urls, urls[0], *urls, *urls]


def test_agent_resume_keeps_retrying_failed_transcription(setup_agent, tmp_path, monkeypatch):
    import openpyxl

    import config
    import main
    from analysis_agent import video_processor
    from scrapers.toutiao import ToutiaoScraper

    agent, _ = setup_agent
    url = "https://www.toutiao.com/article/1/"
    calls = []

    async def noop(self, **kwargs):
        """No-op scraper lifecycle for tests."""

    async def scrape(self, url):
        return {"post_content": "酒店开业", "comments": [("A", "太贵了")], "video_url": "https://example.com/video"}

    class Video:
        def get_ffmpeg_path(self):
            return "ffmpeg"

        def process_video(self, *args, **kwargs):
            calls.append(True)
            return {
                "status": "no_analysis",
                "label": "视频",
                "transcription": "",
                "transcription_status": "failed" if len(calls) == 1 else "no_speech",
            }

    monkeypatch.setattr(config, "OUTPUT_DIR", tmp_path)
    monkeypatch.setattr(config, "MIMO_API_KEY", "unused-in-offline-test")
    monkeypatch.setattr("cli.runner.check_cookies", lambda platforms: [])
    monkeypatch.setattr(
        "cli.runner.read_input_excel", lambda path, **kwargs: [{"url": url, "title": "酒店", "platform_key": "toutiao"}]
    )
    monkeypatch.setattr(ToutiaoScraper, "start", noop)
    monkeypatch.setattr(ToutiaoScraper, "stop", noop)
    monkeypatch.setattr(ToutiaoScraper, "scrape", scrape)
    monkeypatch.setattr(video_processor, "VideoProcessor", Video)
    source = tmp_path / "posts.xlsx"
    openpyxl.Workbook().save(source)
    for resume in (False, True, True):
        asyncio.run(main.scrape_all(source, process_video=True, agent=agent, resume=resume))
    assert len(calls) == 2


def test_reanalyze_applies_new_rules_and_preserves_review_history(setup_agent, tmp_path, monkeypatch):
    import sys

    import config
    from analysis_agent import __main__
    from analysis_agent.replay import reanalyze
    from analysis_agent.report import build_report

    agent, model = setup_agent
    url = "https://www.toutiao.com/article/101/"
    previous = agent.analyze_post(post(url, body="早餐有两种热菜", narration="枕头偏硬"), ["枕头太硬"])
    original_record = previous["records"][0]
    assert agent.review(original_record["id"], 0, "hotel", {"tags": {"睡眠": "负面"}}, "结合口播")
    agent.analyze_post(post("https://www.toutiao.com/article/102/"), ["无关样本"])

    project = {
        "goal": "分析睡眠体验",
        "audience": "住客",
        "scope": "枕头体验",
        "queries": [],
        "sources": [{"url": f"{url}?utm_source=share"}],
        "directions": {"hotel": {**agent.directions["hotel"], "criteria": ["枕头软硬属于睡眠"]}},
    }
    failed = True

    def complete(prompt, data):
        if data.get("kind") == "单条评论":
            assert data["body"] == "早餐有两种热菜" and data["narration"] == "枕头偏硬"
            assert data["direction"]["criteria"] == ["枕头软硬属于睡眠"]
            if failed:
                raise ValueError("temporary error")
            return {"tags": {"睡眠": "负面"}, "has_comparison": "否"}
        return model(prompt, data)

    updated = AnalysisAgent(db_path=agent.store.path, project=project, complete=complete, embed=agent.embed)
    result = reanalyze(updated)
    assert result["remaining"] == 1 and not result["posts"][0]["complete"]
    assert build_report(updated)["totals"]["posts"] == 0

    failed = False
    project_path = tmp_path / "project.json"
    project_path.write_text(json.dumps(project), encoding="utf-8")
    monkeypatch.setattr(config, "MIMO_API_KEY", "offline")
    monkeypatch.setattr(__main__, "AnalysisAgent", lambda *args, **kwargs: updated)
    monkeypatch.setattr(sys, "argv", ["analysis_agent", "--project", str(project_path), "reanalyze", "--resume"])
    __main__.main()
    report = build_report(updated)
    assert report["totals"]["posts"] == 1
    assert report["directions"]["hotel"]["tags"]["睡眠"]["负面"] == 1
    assert agent.store.get(original_record["id"])["correction"]["label"]["tags"] == {"睡眠": "负面"}
    assert reanalyze(updated, resume=True)["skipped"] == 1

    agent.analyze_post(post(url, body="早餐有两种热菜", narration="枕头偏硬"), ["枕头太硬"])
    assert reanalyze(updated, resume=True)["posts"][0]["complete"]

    # Adding an unrelated direction changes the configuration without changing the hotel standard.
    expanded = AnalysisAgent(db_path=agent.store.path, complete=model, embed=agent.embed, project=None)
    extra = {**expanded.directions, "new_area": expanded.directions["restaurant"]}
    extra_path = tmp_path / "expanded.json"
    extra_path.write_text(json.dumps({"directions": extra}), encoding="utf-8")
    expanded = AnalysisAgent(extra_path, agent.store.path, complete=model, embed=agent.embed)
    reanalyze(expanded)
    assert build_report(expanded)["totals"]["reviewed"] == 1


def test_refine_uses_development_errors_and_independent_holdout(setup_agent, tmp_path, monkeypatch):
    import sys

    import config
    from analysis_agent import __main__
    from analysis_agent.project import validate_project
    from analysis_agent.refinement import refine

    original, model = setup_agent
    project = validate_project(
        {
            "goal": "分析睡眠体验",
            "audience": "住客",
            "scope": "酒店评论",
            "directions": original.directions,
            "sources": [],
            "queries": [],
        }
    )
    project_path = tmp_path / "project.json"
    project_path.write_text(json.dumps(project), encoding="utf-8")
    rule = "明确表示枕头太硬影响休息时标睡眠负面"
    proposals = []

    def complete(prompt, data):
        if "development_errors" in data:
            proposals.append(data)
            assert [item["text"] for item in data["development_errors"]] == ["枕头太硬，睡得不舒服"]
            assert data["development_errors"][0]["missing_tags"] == ["睡眠"]
            assert data["development_errors"][0]["extra_tags"] == ["价格"]
            assert [item["text"] for item in data["development_controls"]] == ["多少钱一晚"]
            return {"criteria": [rule, rule]}
        if data.get("kind") == "单条评论" and rule in data["direction"].get("criteria", []):
            return {"tags": {"睡眠": "负面"}, "has_comparison": "否"}
        return model(prompt, data)

    agent = AnalysisAgent(db_path=original.store.path, project=project, complete=complete, embed=original.embed)
    development, holdout = tmp_path / "dev.json", tmp_path / "holdout.json"
    for path, url, text in [
        (development, "https://www.toutiao.com/article/1?utm_source=dev", "枕头太硬，睡得不舒服"),
        (holdout, "http://toutiao.com/article/1#comment", "没休息好"),
    ]:
        sample = {
            "post": post(url),
            "direction": "hotel",
            "comments": [
                {"text": text, "label": {"tags": {"睡眠": "负面"}, "has_comparison": "否"}},
            ],
        }
        path.write_text(json.dumps([sample]), encoding="utf-8")
    with pytest.raises(ValueError, match="同一个帖子"):
        refine(agent, project, development, holdout)
    assert not proposals and not model.calls
    development_data = json.loads(development.read_text(encoding="utf-8"))
    development_data.append(
        {
            "post": post("local:price-control"),
            "direction": "hotel",
            "comments": [
                {"text": "多少钱一晚", "label": {"tags": {"价格": "中性"}}},
            ],
        }
    )
    development.write_text(json.dumps(development_data), encoding="utf-8")
    holdout.write_text(holdout.read_text(encoding="utf-8").replace("/article/1", "/article/2"), encoding="utf-8")
    candidate, report = refine(agent, project, development, holdout)
    assert report["added_criteria"] == {"hotel": [rule]}
    assert "local:price-control" in candidate["rule_source_urls"]
    assert report["holdout"]["score_change"] == 70
    assert report["development"]["improved"][0]["text"] == "枕头太硬，睡得不舒服"
    assert report["development"]["regressed"][0]["text"] == "多少钱一晚"
    assert report["holdout"]["improved"][0]["text"] == "没休息好"
    assert rule in candidate["directions"]["hotel"]["criteria"]
    assert rule not in project["directions"]["hotel"]["criteria"]
    assert not agent.store.analysis_snapshots()

    output = tmp_path / "candidate.json"
    monkeypatch.setattr(config, "MIMO_API_KEY", "offline")
    monkeypatch.setattr(__main__, "AnalysisAgent", lambda *args, **kwargs: agent)
    monkeypatch.setattr(
        sys,
        "argv",
        ["analysis_agent", "--project", str(project_path), "refine", str(development), str(holdout), str(output)],
    )
    __main__.main()
    assert json.loads(output.read_text(encoding="utf-8")) == candidate
    with pytest.raises(SystemExit):
        __main__.main()


def test_review_queue_and_evaluation_export_follow_report_scope(setup_agent):
    original, model = setup_agent
    urls = [f"https://www.toutiao.com/article/{index}/" for index in range(1, 3)]
    project = {
        "goal": "酒店体验",
        "audience": "旅客",
        "scope": "客房体验",
        "directions": original.directions,
        "sources": [{"url": url} for url in urls],
    }

    def open_project(data):
        return AnalysisAgent(db_path=original.store.path, project=data, complete=model, embed=original.embed)

    agent = open_project(project)
    first = agent.analyze_post(post(urls[0]), ["沿用人工标注", "后来删除的评论"])["records"]
    other = agent.analyze_post(post(urls[1]), ["移除的来源"])["records"][0]
    for row in (*first, other):
        assert agent.review(row["id"], 0, "hotel", {"tags": {"睡眠": "负面"}}, "人工纠偏")
    newest = agent.analyze_post(post(f"{urls[0]}?utm_source=share"), ["沿用人工标注", "新增待复核"])["records"]
    client = create_app(open_project({**project, "sources": project["sources"][:1]})).test_client()
    pending = client.get("/").get_data(as_text=True)
    assert newest[1]["id"] in pending and newest[0]["id"] not in pending
    assert first[0]["id"] in client.get("/?reviewed=1").get_data(as_text=True)
    assert client.get(f"/review/{first[1]['id']}").status_code == 404
    assert client.get(f"/review/{other['id']}").status_code == 404
    assert client.post(f"/review/{other['id']}").status_code == 404
    exported = client.get("/evaluation/export").get_json()
    assert len(exported) == 1 and exported[0]["post"]["url"].endswith("?utm_source=share")
    assert [comment["text"] for comment in exported[0]["comments"]] == ["沿用人工标注"]

    changed = create_app(open_project({**project, "scope": "只关注早餐"})).test_client()
    assert changed.get("/evaluation/export").status_code == 404
    assert changed.get(f"/review/{first[0]['id']}").status_code == 404


def test_refine_improves_direction_selection_without_using_holdout_in_proposal(setup_agent, tmp_path):
    from analysis_agent.refinement import refine

    original, model = setup_agent
    project = {
        "goal": "区分住宿和用餐体验",
        "audience": "消费者",
        "scope": "酒店与餐厅",
        "directions": original.directions,
        "sources": [],
    }
    rule = "主要评价对象是住宿体验时，即使评论提到酒店早餐也归酒店。"
    proposals = []

    def complete(prompt, data):
        if "development_routing_errors" in data:
            proposals.append(data)
            assert [error["title"] for error in data["development_routing_errors"]] == ["开发集酒店早餐"]
            assert data["development_routing_errors"][0]["expected_direction"] == "hotel"
            assert data["development_routing_errors"][0]["predicted_direction"] == "restaurant"
            assert [sample["title"] for sample in data["development_routing_controls"]] == ["独立餐厅早餐"]
            return {"routing_criteria": {"hotel": [rule]}}
        if "sources" in data:
            direction = "restaurant"
            if data["sources"]["title"] != "独立餐厅早餐" and rule in data["directions"]["hotel"].get(
                "routing_criteria", []
            ):
                direction = "hotel"
            return {"direction": direction, "target": "酒店", "summary": "住客评价酒店早餐"}
        return model(prompt, data)

    agent = AnalysisAgent(db_path=original.store.path, project=project, complete=complete, embed=original.embed)
    development, holdout = tmp_path / "dev.json", tmp_path / "holdout.json"
    for path, title in ((development, "开发集酒店早餐"), (holdout, "留出集酒店早餐")):
        case = {
            "post": post(f"fixture:{path.stem}", title=title),
            "direction": "hotel",
            "comments": [
                {"text": "一晚多少钱？", "label": {"tags": {"价格": "中性"}, "has_comparison": "否"}},
            ],
        }
        path.write_text(json.dumps([case]), encoding="utf-8")
    cases = json.loads(development.read_text(encoding="utf-8"))
    cases.append(
        {
            "post": post("local:restaurant-control", title="独立餐厅早餐"),
            "direction": "restaurant",
            "comments": [{"text": "多少钱一位？", "label": {"tags": {"价格": "中性"}}}],
        }
    )
    development.write_text(json.dumps(cases), encoding="utf-8")
    candidate, report = refine(agent, project, development, holdout)
    assert len(proposals) == 1
    assert report["added_criteria"] == {}
    assert report["added_routing_criteria"] == {"hotel": [rule]}
    (route_change,) = report["holdout"]["post_direction_changes"]
    assert route_change["expected_direction"] == "hotel"
    assert route_change["before"]["predicted_direction"] == "restaurant"
    assert route_change["after"]["predicted_direction"] == "hotel"
    assert "local:restaurant-control" in candidate["rule_source_urls"]
    assert report["holdout"]["metric_changes"]["direction_accuracy"] == 1
    assert report["holdout"]["score_change"] == 100
    assert candidate["directions"]["hotel"]["tags"] == project["directions"]["hotel"]["tags"]
    assert "routing_criteria" not in project["directions"]["hotel"]


def test_annotation_form_switches_direction_and_downloads_active_labels(setup_agent):
    import threading

    from playwright.sync_api import sync_playwright
    from werkzeug.serving import make_server

    agent, _ = setup_agent
    agent.analyze_post(post("local:annotation-browser"), ["隔壁餐厅太贵了"])
    server = make_server("127.0.0.1", 0, create_app(agent))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with sync_playwright() as playwright, playwright.chromium.launch() as browser:
            page = browser.new_page()
            page.goto(f"http://127.0.0.1:{server.server_port}/report")
            page.get_by_text("酒店（1 条评论）", exact=True).click()
            page.get_by_role("link", name="独立标注").click()
            page.locator('[name="direction"]').select_option("hotel")
            page.wait_for_selector("[data-annotation-fields][disabled]", state="attached")
            assert not page.locator("form").evaluate('(form) => new FormData(form).has("tag:0:hotel:价格")')
            page.get_by_role("checkbox", name="纳入评测集").check()
            hotel = page.locator('[name="tag:0:hotel:价格"]')
            restaurant = page.locator('[name="tag:0:restaurant:价格"]')
            hotel.select_option("中性")
            page.locator('[name="direction:0"]').select_option("restaurant")
            assert hotel.is_disabled() and not hotel.is_visible()
            restaurant.select_option("负面")
            page.locator('[name="direction:0"]').select_option("")
            assert hotel.input_value() == "中性"
            page.locator('[name="direction:0"]').select_option("restaurant")
            with page.expect_download() as event:
                page.get_by_role("button", name="下载已标注评测 JSON").click()
            item = json.loads(event.value.path().read_text(encoding="utf-8"))[0]
            assert item["direction"] == "hotel"
            assert item["comments"][0]["direction"] == "restaurant"
            assert item["comments"][0]["label"]["tags"] == {"价格": "负面"}
    finally:
        server.shutdown()
        thread.join()


def test_project_form_edits_existing_directions_and_downloads_valid_project(setup_agent, monkeypatch):
    import threading

    from playwright.sync_api import sync_playwright
    from werkzeug.serving import make_server

    agent, _ = setup_agent
    search_url = "https://www.toutiao.com/article/456/"
    ignored_url = "https://www.toutiao.com/article/789/"
    monkeypatch.setattr(
        "analysis_agent.legacy.review.review_project.search_candidates",
        lambda project, **kwargs: [
            {"url": ignored_url, "title": "独立餐厅", "snippet": "餐厅介绍"},
            {"url": search_url, "title": "酒店入住体验", "snippet": "住宿办理", "queries": ["入住办理"]},
        ],
    )
    agent.complete = lambda prompt, data: {
        "items": [
            {"id": 0, "status": "outside", "reason": "只介绍独立餐厅"},
            {"id": 1, "status": "match", "direction": "hotel", "reason": "摘要有入住体验"},
        ]
    }
    project = {
        "goal": "原始目标",
        "audience": "住客",
        "scope": "住宿评论",
        "standards": "",
        "directions": {
            "hotel": {"name": "酒店", "description": "住宿", "target": "酒店门店", "tags": {"价格": "房价"}}
        },
        "queries": [],
        "sources": [],
    }
    server = make_server("127.0.0.1", 0, create_app(agent, active_project=project))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            page = browser.new_page()
            page.goto(f"http://127.0.0.1:{server.server_port}/project")
            page.get_by_role("link", name="新建任务", exact=True).click()
            assert page.get_by_role("heading", name="新建舆情任务").is_visible()
            assert page.locator("#plan").count() == 0
            page.go_back()
            page.get_by_label("分析目标", exact=True).fill("新目标")
            page.get_by_text("高级配置", exact=True).click()
            page.get_by_label("方向预设", exact=True).select_option("restaurant")
            page.get_by_role("button", name="加入方向预设").click()
            page.get_by_text("搜索公开帖子", exact=True).click()
            page.get_by_role("checkbox", name="今日头条", exact=True).check()
            page.get_by_label("搜索时间", exact=True).select_option("custom")
            page.get_by_label("搜索开始日期").fill("2026-01-01")
            page.get_by_label("搜索结束日期").fill("2026-02-01")
            page.get_by_text("评测综合分权重", exact=True).click()
            page.get_by_label("帖子对象准确率", exact=True).fill("25")
            hotel = page.get_by_role("group", name="评价方向 · hotel")
            hotel.get_by_label("路由规则（每行一条）").fill("酒店早餐归住宿")
            hotel.get_by_label("标签名称").fill("房费")
            hotel.get_by_label("标签定义").fill("房价和附加费用")
            page.get_by_role("button", name="添加来源").click()
            page.get_by_role("button", name="下载任务").click()
            assert "来源必须是受支持平台" in page.get_by_role("alert").first.inner_text()
            assert page.get_by_label("分析目标", exact=True).input_value() == "新目标"
            page.get_by_label("帖子链接").fill("https://www.toutiao.com/article/123/")
            page.get_by_text("搜索公开帖子", exact=True).click()
            page.get_by_role("button", name="搜索候选帖子").click()
            cards = page.locator("#search-candidates article")
            assert "可能吻合" in cards.nth(0).inner_text()
            assert "可能超出范围" in cards.nth(1).inner_text()
            assert page.get_by_label("帖子链接").count() == 1
            cards.nth(0).get_by_role("button", name="加入来源").click()
            page.get_by_text("高级配置", exact=True).click()
            with page.expect_download() as download:
                page.get_by_role("button", name="下载任务").click()
            result = json.loads(download.value.path().read_text(encoding="utf-8"))
            assert result["goal"] == "新目标"
            assert result["search_platforms"] == ["toutiao"]
            assert result["search_freshness"] == "2026-01-01to2026-02-01"
            assert result["directions"]["hotel"]["routing_criteria"] == ["酒店早餐归住宿"]
            assert result["directions"]["hotel"]["tags"] == {"房费": "房价和附加费用"}
            assert result["directions"]["restaurant"] == agent.directions["restaurant"]
            assert result["evaluation_weights"]["target_accuracy"] == 25
            page.get_by_label("手动输入链接").fill(
                f"{search_url}\n{ignored_url}\n{ignored_url}?utm_source=copy\nhttps://localhost/post"
            )
            page.get_by_role("button", name="载入候选链接").click()
            cards = page.locator("#search-candidates article")
            assert cards.count() == 1
            assert cards.first.get_by_role("link").get_attribute("href") == ignored_url
            assert result["sources"][0]["url"] == "https://www.toutiao.com/article/123/"
            assert [source["url"] for source in result["sources"][1:]] == [search_url]
            assert result["sources"][1]["discovery"] == {"queries": ["入住办理"], "reason": "摘要有入住体验"}
            assert project["goal"] == "原始目标"
            page.get_by_text("打开已有项目", exact=True).click()
            page.get_by_label("选择项目 JSON").set_input_files(
                {
                    "name": "candidate.json",
                    "mimeType": "application/json",
                    "buffer": json.dumps(result, ensure_ascii=False).encode(),
                }
            )
            page.get_by_role("button", name="打开项目").click()
            page.get_by_text("高级配置", exact=True).click()
            page.get_by_text("搜索公开帖子", exact=True).click()
            assert hotel.get_by_label("标签名称").input_value() == "房费"
            assert page.get_by_label("搜索开始日期").input_value() == "2026-01-01"
            page.get_by_text("评测综合分权重", exact=True).click()
            assert page.get_by_label("帖子对象准确率", exact=True).input_value() == "25"
            browser.close()
    finally:
        server.shutdown()
        thread.join(timeout=5)


def test_web_evaluation_refines_and_opens_candidate_project(setup_agent):
    from io import BytesIO

    original, model = setup_agent
    rule = "枕头硬影响休息时标睡眠负面"
    project = {
        "goal": "住宿体验",
        "audience": "旅客",
        "scope": "睡眠反馈",
        "sources": [],
        "queries": [],
        "directions": original.directions,
    }

    def complete(prompt, data):
        if "development_errors" in data:
            return {"criteria": [rule]}
        if data.get("kind") == "单条评论" and rule in data["direction"].get("criteria", []):
            return {"tags": {"睡眠": "负面"}, "has_comparison": "否"}
        return model(prompt, data)

    agent = AnalysisAgent(db_path=original.store.path, project=project, complete=complete, embed=original.embed)
    client = create_app(agent, active_project=project).test_client()
    assert client.get("/evaluation").status_code == 200
    template = client.get("/evaluation?format=dataset-template")
    assert template.status_code == 200
    assert {item["direction"] for item in template.get_json()} == set(agent.directions)
    from analysis_agent.evaluation import validate_dataset

    with pytest.raises(ValueError, match="仍是模板示例"):
        validate_dataset(agent, template.get_json())
    assert not model.calls
    assert client.post("/evaluation", data={"action": "evaluate"}).status_code == 403
    with client.session_transaction() as session:
        csrf = session["csrf"]

    def upload(name, url):
        sample = {
            "post": post(url),
            "direction": "hotel",
            "comments": [
                {"text": "枕头太硬了", "label": {"tags": {"睡眠": "负面"}, "has_comparison": "否"}},
            ],
        }
        return BytesIO(json.dumps([sample]).encode()), name

    failure = client.post(
        "/evaluation",
        data={"csrf": csrf, "action": "evaluate", "dataset": (BytesIO(b'[{"post": []}]'), "invalid.json")},
    )
    assert failure.status_code == 400
    evaluated = client.post(
        "/evaluation", data={"csrf": csrf, "action": "context", "dataset": upload("dev.json", "fixture:dev")}
    )
    assert evaluated.status_code == 200 and "基线" in evaluated.get_data(as_text=True)
    refined = client.post(
        "/evaluation",
        data={
            "csrf": csrf,
            "action": "refine",
            "dataset": upload("dev.json", "fixture:dev"),
            "holdout": upload("holdout.json", "fixture:holdout"),
        },
    )
    assert refined.status_code == 200
    import re
    from html import unescape

    page = refined.get_data(as_text=True)
    assert "综合分 100.0" in page and "分数变化 +70.00" in page
    assert "修复的开发集评论（1）" in page
    plan = unescape(re.search(r'<textarea name="plan" readonly>(.*?)</textarea>', page, re.S)[1])
    assert rule in json.loads(plan)["directions"]["hotel"]["criteria"]
    editor = client.post("/project", data={"csrf": csrf, "action": "edit", "plan": plan})
    assert editor.status_code == 200 and rule in editor.get_data(as_text=True)
    assert rule not in project["directions"]["hotel"]["criteria"]
    assert not agent.store.analysis_snapshots()


def test_long_context_retrieves_original_passages_for_analysis_and_diagnosis(setup_agent):
    agent, model = setup_agent
    body_fact = "听风套房有两张并排的单人床。"
    narration_fact = "青岚露台晚上十点关闭，住客无法继续使用。"
    body = "公共区域的装修采用暖色灯光。\n" * 660 + body_fact + "大堂全天开放。\n" * 590
    narration = "第一部分介绍大堂和咖啡馆。\n" * 820 + narration_fact + "下个镜头展示入口。\n" * 710

    def complete(prompt, data):
        if data.get("kind") == "单条评论":
            assert len(data["body"]) <= 2500 and len(data["narration"]) <= 3500
            if "青岚露台" in data["text"]:
                assert narration_fact in data["narration"]
            if "听风套房" in data["text"]:
                assert body_fact in data["body"]
        elif "correction" in data:
            assert narration_fact in data["narration"]
        return model(prompt, data)

    agent.complete = complete
    source = post("https://www.toutiao.com/article/123/", body=body, narration=narration)
    result = agent.analyze_post(source, ["青岚露台晚上就不能用了，挺遗憾的", "听风套房能不能拼床？"])
    assert len(result["records"]) == 2 and all(not row["error"] for row in result["records"])
    route = model.calls[0]["sources"]
    assert len(route["body"]) <= 6000 and route["body"].endswith("大堂全天开放。\n")
    assert len(route["narration"]) <= 10000 and route["narration"].endswith("下个镜头展示入口。\n")
    review_id = result["records"][0]["id"]
    supplied = next(call for call in model.calls if call.get("kind") == "单条评论")
    assert agent.store.get(review_id)["source_excerpts"] == {key: supplied[key] for key in ("body", "narration")}
    client = create_app(agent).test_client()
    page = client.get(f"/review/{review_id}").get_data(as_text=True)
    assert "本次分析使用的正文和口播片段" in page
    assert f'href="{source["url"]}"' in page
    assert f'href="{source["url"]}"' in client.get("/report").get_data(as_text=True)
    assert agent.review(review_id, 0, "hotel", {"tags": {"客房体验": "负面"}}, "结合口播时段")
    assert model.calls[-1]["narration"] == supplied["narration"]


def test_evidence_quotes_are_checked_persisted_and_scored(setup_agent, tmp_path):
    agent, model = setup_agent

    def complete(prompt, data):
        if data.get("kind") == "单条评论":
            return {
                "tags": {"睡眠": "负面", "价格": "中性"},
                "has_comparison": "否",
                "evidence": {"睡眠": "睡得不舒服", "价格": "房价三百", "卫生": "睡得不舒服"},
            }
        return model(prompt, data)

    agent.complete = complete
    source = post("fixture:evidence", body="房价三百")
    text = "睡得不舒服。"
    result = agent.analyze_post(source, [text])
    record = result["records"][0]
    assert record["evidence"] == {"睡眠": "睡得不舒服"}
    assert agent.store.get(record["id"])["evidence"] == record["evidence"]
    client = create_app(agent).test_client()
    review = client.get(f"/review/{record['id']}").get_data(as_text=True)
    assert "睡眠 · 睡得不舒服" in review
    assert "价格 · 未提供可核对的原句" in review
    assert (
        client.get("/report?format=json").get_json()["posts"][0]["comments"][0]["model_evidence"] == record["evidence"]
    )

    dataset = tmp_path / "evidence.json"
    dataset.write_text(
        json.dumps(
            [{"post": source, "direction": "hotel", "comments": [{"text": text, "label": record["prediction"]}]}]
        ),
        encoding="utf-8",
    )
    report = evaluate(agent, dataset)
    assert report["metrics"]["evidence_coverage"] == 0.5 and report["score"] == 100


def test_review_queue_prioritizes_anomalies_and_filters_pending_diagnosis(setup_agent):
    agent, model = setup_agent

    def complete(prompt, data):
        if data.get("kind") == "单条评论":
            if "分析失败样本" == data["text"]:
                raise ValueError("failed")
            return {
                "tags": {"价格": "中性"},
                "target": "" if "缺对象" == data["text"] else "酒店",
                "evidence": {} if "无引文" == data["text"] else {"价格": data["text"]},
            }
        return model(prompt, data)

    agent.complete = complete
    unknown = agent.analyze_post(post("fixture:unknown", "未知"), ["方向异常样本"])["records"][0]
    texts = ["常规样本", "缺对象", "无引文", "分析失败样本"]
    records = agent.analyze_post(post("fixture:review-priority"), texts)["records"]
    client = create_app(agent).test_client()
    page = client.get("/").get_data(as_text=True)
    order = [records[3], unknown, records[2], records[1], records[0]]
    positions = [page.index(f"/review/{record['id']}") for record in order]
    assert positions == sorted(positions)
    evidence = client.get("/?reason=evidence").get_data(as_text=True)
    assert records[2]["id"] in evidence and records[3]["id"] not in evidence

    model.fail_diagnosis = True
    with pytest.raises(ValueError):
        agent.review(records[2]["id"], 0, "hotel", {"tags": {"价格": "负面"}}, "改为负面")
    agent.review(records[0]["id"], 0, "hotel", records[0]["prediction"], "")
    pending = client.get("/?reviewed=1&reason=diagnosis").get_data(as_text=True)
    assert records[2]["id"] in pending and records[0]["id"] not in pending


def test_post_direction_review_reclassifies_and_persists_for_same_context(setup_agent):
    from analysis_agent.replay import reanalyze

    agent, model = setup_agent
    original = post("https://www.toutiao.com/article/3344/", "酒店早餐")
    comments = ["份量挺足", "价格实惠"]
    initial = agent.analyze_post(original, comments)
    assert initial["direction"] == "hotel"
    client = create_app(agent).test_client()
    path = f"/post/{initial['snapshot_id']}/direction"
    assert client.get(path).status_code == 200
    with client.session_transaction() as session:
        csrf = session["csrf"]
    fail = True

    def complete(prompt, data):
        if data.get("kind") == "单条评论":
            if fail:
                raise ValueError("temporary error")
            if data["direction"] == agent.directions["restaurant"]:
                return {"tags": {"分量": "正面"}, "has_comparison": "否"}
        return model(prompt, data)

    agent.complete = complete
    form = {"csrf": csrf, "revision": "", "direction": "restaurant"}
    assert client.post(path, data=form).status_code == 409
    assert agent.store.post_direction(agent.post_direction_scope(original)) is None
    fail = False
    assert client.post(path, data=form).status_code == 303
    assert client.post(path, data=form).status_code == 404
    report = client.get("/report?format=json").get_json()
    assert report["posts"][0]["confirmed_direction"] == "restaurant"
    assert report["directions"]["restaurant"]["tags"]["分量"]["正面"] == 2
    assert report["totals"]["reviewed"] == 0
    agent.analyze_post(post("fixture:similar"), comments, persist=False)
    route = next(call for call in reversed(model.calls) if "sources" in call)
    assert route["reviewed_routing_examples"][0]["direction"] == "restaurant"
    assert agent.analyze_post(original, comments, persist=False)["direction"] == "hotel"
    assert reanalyze(agent, resume=True)["posts"][0]["direction"] == "restaurant"
    assert reanalyze(agent, resume=True)["skipped"] == 1
    assert (
        agent.analyze_post({**original, "url": original["url"] + "?utm_source=x"}, comments)["direction"]
        == "restaurant"
    )
    assert agent.analyze_post({**original, "body": "正文已变更"}, comments)["direction"] == "hotel"
    from analysis_agent.settings import schema_version

    scope = agent.post_direction_scope(original)
    legacy_scope = schema_version(
        {
            "configuration": agent.configuration,
            "url": "m.toutiao.com/i3344?",
            "sources": [original[field] for field in ("title", "body", "narration")],
        }
    )
    with agent.store.connection() as db:
        db.execute("UPDATE post_directions SET scope=? WHERE scope=?", (legacy_scope, scope))
    assert agent.store.post_direction(scope) is None
    assert agent.analyze_post(original, comments)["direction"] == "restaurant"
    assert agent.store.post_direction(scope)["direction"] == "restaurant"

    standard = "https://www.douyin.com/video/123"
    shared = {**original, "url": "https://v.douyin.com/fixture/", "resolved_url": standard}
    first = agent.analyze_post(shared, comments)
    agent.confirm_post_direction(
        {**shared, "direction": first["direction"]},
        comments,
        "restaurant",
        snapshot_id=first["snapshot_id"],
        previous_snapshot="",
    )
    assert agent.analyze_post({**original, "url": standard}, comments)["direction"] == "restaurant"
    assert agent.analyze_post({**original, "url": standard, "body": "正文有变化"}, comments)["direction"] == "hotel"


def test_semantic_context_recalls_paraphrases_and_reuses_passage_vectors(setup_agent):
    original, model = setup_agent
    fact = "毗邻市政轨道枢纽，步行三分钟可达。"
    body = "早餐提供热粥和面包。\n" * 400 + fact + "大堂使用暖色灯光。\n" * 1200
    comments = ["去坐地铁很方便", "搭公共交通挺省事"]

    class Embed:
        version = "semantic-fixture"

        def __init__(self):
            self.requests = []

        def semantic_batch(self, texts):
            self.requests.append(texts)
            return [[1.0, 0.0] if fact in text or text in comments else [0.0, 1.0] for text in texts]

    embed = Embed()
    agent = AnalysisAgent(db_path=original.store.path, complete=model, embed=embed)
    result = agent.analyze_post(post("fixture:semantic", body=body), comments, use_memory=False)
    calls = [data for data in model.calls if data.get("kind") == "单条评论"]
    assert all(fact in data["body"] and len(data["body"]) <= 2500 for data in calls)
    assert all(not row["error"] for row in result["records"])
    passages = [text for batch in embed.requests for text in batch if fact in text]
    assert passages and len(passages) == len(set(passages))
    assert [batch[0] for batch in embed.requests if len(batch) == 1 and batch[0] in comments] == comments

    from requests import Timeout

    from analysis_agent.context import CommentContext

    class FailedEmbed:
        def semantic_batch(self, texts):
            raise Timeout()

    failed = CommentContext({"body": body}, FailedEmbed())
    assert fact in failed.for_comment("市政轨道枢纽")["body"]


def test_semantic_batch_matches_vectors_to_input_order(monkeypatch):
    import config
    from analysis_agent.models import Embeddings

    settings = {"AGENT_EMBEDDING_MODEL": "example", "AGENT_EMBEDDING_BASE_URL": "https://example.com/v1"}
    monkeypatch.setattr(config, "_load_api_key", lambda name: settings.get(name, ""))
    rows = [{"index": 1, "embedding": [0, 1]}, {"index": 0, "embedding": [1, 0]}]

    class Response:
        def raise_for_status(self):
            return None

        def json(self):
            return {"data": rows}

    def request(url, **kwargs):
        assert url == "https://example.com/v1/embeddings"
        assert kwargs["json"] == {"model": "example", "input": ["一", "二"]}
        return Response()

    monkeypatch.setattr("analysis_agent.model_http.requests.post", request)
    embeddings = Embeddings()
    assert embeddings.semantic_batch(["一", "二"]) == [[1, 0], [0, 1]]
    rows[0]["index"] = 0
    with pytest.raises(ValueError):
        embeddings.semantic_batch(["一", "二"])


def test_web_candidate_comparison_shows_regressions_and_validates_before_inference(setup_agent, monkeypatch):
    from copy import deepcopy
    from io import BytesIO

    original, model = setup_agent
    rule = "候选规则"
    project = {
        "goal": "住宿体验",
        "audience": "旅客",
        "scope": "价格评论",
        "sources": [],
        "directions": original.directions,
    }

    def complete(prompt, data):
        if data.get("kind") == "单条评论":
            assert not data["examples"]
            if rule in data["direction"].get("criteria", []):
                return {"tags": {}, "has_comparison": "否"}
        return model(prompt, data)

    agent = AnalysisAgent(db_path=original.store.path, project=project, complete=complete, embed=original.embed)
    client = create_app(agent, active_project=project).test_client()
    assert client.get("/evaluation").status_code == 200
    with client.session_transaction() as session:
        csrf = session["csrf"]
    sample = {
        "post": post("fixture:candidate"),
        "direction": "hotel",
        "comments": [
            {"text": "一晚多少钱？", "label": {"tags": {"价格": "中性"}, "has_comparison": "否"}},
        ],
    }

    def upload(name, data):
        return BytesIO(json.dumps(data).encode()), name

    def compare(candidate):
        return client.post(
            "/evaluation",
            data={
                "csrf": csrf,
                "action": "candidate",
                "dataset": upload("holdout.json", [sample]),
                "candidate_project": upload("candidate.json", candidate),
            },
        )

    preflight = client.post(
        "/evaluation", data={"csrf": csrf, "action": "validate", "dataset": upload("holdout.json", [sample])}
    )
    assert preflight.status_code == 200 and "评测集预检结果" in preflight.get_data(as_text=True)
    assert "帖子对象标注覆盖 0/1 个帖子，评论对象标注覆盖 0/1 条评论" in preflight.get_data(as_text=True)

    def preflight_pair(holdout, action="validate"):
        return client.post(
            "/evaluation",
            data={
                "csrf": csrf,
                "action": action,
                "dataset": upload("dev.json", [sample]),
                "holdout": upload("holdout.json", [holdout]),
            },
        )

    assert preflight_pair(sample).status_code == 400
    separate = {**sample, "post": {**sample["post"], "url": "fixture:independent-holdout"}}
    assert preflight_pair(sample, "download_holdout").status_code == 400
    download = preflight_pair(separate, "download_holdout")
    assert download.status_code == 200
    assert 'filename="holdout-dataset.json"' in download.headers["Content-Disposition"]
    assert download.get_json() == [separate]
    checked = preflight_pair(separate)
    assert checked.status_code == 200 and "留出集 · 1 个帖子" in checked.get_data(as_text=True)
    assert "留出集有 1 个帖子与开发集存在相同评论" in checked.get_data(as_text=True)
    incomplete = {
        **separate,
        "post": {**separate["post"], "comment_warning": "只取得 31/157 条评论", "transcription_incomplete": True},
    }
    checked_gaps = preflight_pair(incomplete)
    assert checked_gaps.status_code == 200
    assert "只取得 31/157 条评论 · 口播提取不完整" in checked_gaps.get_data(as_text=True)
    assert "留出集的方向覆盖" in checked.get_data(as_text=True)
    assert f"{agent.directions['restaurant']['name']} · 0 个帖子，0 条评论" in checked.get_data(as_text=True)
    invalid = {
        **separate,
        "comments": [*separate["comments"], {"text": "无效标注", "label": {"tags": {"无效标签": "负面"}}}],
    }
    rejected = preflight_pair(invalid)
    assert rejected.status_code == 400
    assert "留出集检查失败。第 1 个帖子（fixture:independent-holdout）第 2 条评论" in rejected.get_data(as_text=True)
    assert not model.calls

    incompatible = deepcopy(project)
    del incompatible["directions"]["hotel"]["tags"]["价格"]
    assert compare(incompatible).status_code == 400
    assert not model.calls
    candidate = deepcopy(project)
    candidate["directions"]["hotel"].setdefault("criteria", []).append(rule)
    candidate["rule_source_urls"] = [sample["post"]["url"]]

    def reject_migration(*args):
        pytest.fail("候选配置评测不应迁移纠偏库")

    monkeypatch.setattr("analysis_agent.store.Store.migrate_feedback_schemas", reject_migration)
    checked_candidate = client.post(
        "/evaluation",
        data={
            "csrf": csrf,
            "action": "validate",
            "dataset": upload("evaluation.json", [sample]),
            "candidate_project": upload("candidate.json", candidate),
        },
    )
    assert checked_candidate.status_code == 200
    assert "候选配置 · 评测集包含曾用于生成当前规则的帖子" in checked_candidate.get_data(as_text=True)
    assert not model.calls
    response = compare(candidate)
    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert "分数变化 -70.00" in html and "查看退化评论" in html and "一晚多少钱？" in html
    assert "按整帖方向查看评测结果" in html and "各评论方向的标注量" in html
    payload = json.loads(html.split('id="evaluation-download-data">', 1)[1].split("</script>", 1)[0])
    assert payload["action"] == "candidate" and payload["result"]["score_change"] == -70
    assert payload["result"]["baseline"]["rule_source_overlap_urls"] == []
    assert payload["result"]["candidate"]["rule_source_overlap_urls"] == [sample["post"]["url"]]
    assert payload["result"]["rule_source_overlap_urls"] == [sample["post"]["url"]]
    assert "对照总分包含 1 个曾用于生成任一配置规则的帖子" in html
    assert "对照有 1 个评测帖子曾用于生成规则" in html
    assert payload["result"]["baseline"]["sample_counts"]["directions"]["hotel"] == {"posts": 1, "comments": 1}
    assert payload["result"]["regressed"][0]["text"] == "一晚多少钱？"
    assert rule in payload["candidate_project"]["directions"]["hotel"]["criteria"]
    baseline_definition = payload["result"]["baseline"]["analysis_definition"]
    candidate_definition = payload["result"]["candidate"]["analysis_definition"]
    assert baseline_definition["objective"]["goal"] == project["goal"]
    assert rule not in baseline_definition["directions"]["hotel"].get("criteria", [])
    assert rule in candidate_definition["directions"]["hotel"]["criteria"]
    assert client.get("/static/evaluation-download.js").status_code == 200
    assert rule not in agent.directions["hotel"].get("criteria", [])
    assert not agent.store.analysis_snapshots()


def test_collection_live_login_updates_without_navigation(setup_agent):
    import sqlite3
    import threading

    from playwright.sync_api import sync_playwright
    from werkzeug.serving import make_server

    agent, _ = setup_agent
    job_id = "a" * 32
    directory = agent.store.path.parent / "collections" / job_id
    directory.mkdir(parents=True)
    url = "https://www.dongchedi.com/article/123"
    project = {
        "goal": "问界 M8",
        "audience": "车主",
        "scope": "续航",
        "directions": agent.directions,
        "sources": [{"url": url, "title": "续航实测"}],
    }
    (directory / "project.json").write_text(json.dumps(project), encoding="utf-8")
    (directory / "login-request.json").write_text(json.dumps({"url": url, "message": "需要登录"}), encoding="utf-8")
    server = make_server("127.0.0.1", 0, create_app(agent))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    worker = sqlite3.connect(directory / "worker.sqlite")
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            page = browser.new_page()
            location = f"http://127.0.0.1:{server.server_port}/collection/{job_id}"
            page.goto(location)
            page.get_by_role("button", name="打开登录窗口").wait_for()
            page.evaluate("window.collectionSentinel = true")
            watched = page.request.get(f"{location}?watch=1")
            unchanged = page.request.get(f"{location}?watch=1", headers={"If-None-Match": watched.headers["etag"]})
            assert unchanged.status == 304
            worker.execute("BEGIN EXCLUSIVE")
            (directory / "login-window.json").write_text('{"token":"login-test"}', encoding="utf-8")
            page.get_by_role("button", name="已登录，继续采集").click()
            page.get_by_text("已收到操作，正在处理。").wait_for()
            assert (directory / "login-continue").read_text(encoding="utf-8") == "continue"
            assert page.evaluate("window.collectionSentinel") is True
            browser.close()
    finally:
        worker.close()
        server.shutdown()
        thread.join()


def test_web_collection_starts_worker_and_displays_persisted_result(setup_agent, monkeypatch):
    from copy import deepcopy
    from io import BytesIO
    from pathlib import Path

    import config
    from analysis_agent import collection
    from scrapers.toutiao import ToutiaoScraper

    agent, model = setup_agent
    monkeypatch.setattr(config, "MIMO_API_KEY", "offline")
    monkeypatch.setattr(config, "OUTPUT_DIR", config.OUTPUT_DIR)
    monkeypatch.setattr(config, "VIDEO_TEMP_DIR", config.VIDEO_TEMP_DIR)
    monkeypatch.setattr("cli.runner.check_cookies", lambda platforms: [])
    monkeypatch.setattr(
        collection, "AnalysisAgent", lambda **kwargs: AnalysisAgent(**kwargs, complete=model, embed=agent.embed)
    )
    url = "https://www.toutiao.com/article/123/"
    second_url = "https://www.toutiao.com/article/456/"
    project = {
        "goal": "酒店体验",
        "audience": "住客",
        "scope": "客房",
        "directions": agent.directions,
        "sources": [{"url": url, "title": "酒店"}],
    }
    commands = []
    scraped = []

    async def noop(self, **kwargs):
        """No-op scraper lifecycle for tests."""

    async def scrape(self, source):
        scraped.append(source)
        return {"post_content": "酒店新开业", "comments": [("A", "多少钱？")]}

    monkeypatch.setattr(ToutiaoScraper, "start", noop)
    monkeypatch.setattr(ToutiaoScraper, "stop", noop)
    monkeypatch.setattr(ToutiaoScraper, "scrape", scrape)

    class Process:
        returncode = None

        def poll(self):
            return self.returncode

    def start(command, **kwargs):
        assert command[-3:-1] == ["-m", "analysis_agent.collection"]
        commands.append((Path(command[-1]), Process()))
        return commands[-1][1]

    app = create_app(agent, active_project=project, start_process=start)
    client = app.test_client()
    client.get("/project")
    with client.session_transaction() as session:
        csrf = session["csrf"]
    form = {"csrf": csrf, "action": "collect", "plan": json.dumps(project), "no_video": "1"}
    response = client.post("/project", data=form)
    assert response.status_code == 303
    location = response.headers["Location"]
    assert "正在采集" in client.get(location).get_data(as_text=True)
    assert client.post(location, data={"csrf": csrf}).status_code == 409
    directory, process = commands[0]
    assert json.loads((directory / "options.json").read_text(encoding="utf-8")) == {
        "resume": False,
        "process_video": False,
    }

    def run_worker(process):
        result = collection.run_job(directory)
        (directory / "result.json").write_text(json.dumps(result), encoding="utf-8")
        process.returncode = 0

    run_worker(process)
    report = client.get(location + "?format=json").get_json()
    assert report["direction_definitions"] == agent.directions
    assert report["totals"]["comments"] == 1
    entry = report["posts"][0]
    review_id = entry["comments"][0]["id"]
    review_url = f"{location}/review/{review_id}"
    direction_url = f"{location}/post/{entry['id']}/direction"
    html = client.get(location + "/results").get_data(as_text=True)
    assert "查看评价配置" in html and agent.directions["hotel"]["target"] in html
    draft_path = f"/post/{entry['id']}/annotation-draft"
    assert location + draft_path in html
    draft = client.get(location + draft_path).get_json()[0]
    assert draft["post"]["body"] == "酒店新开业"
    assert draft["direction"] is None and draft["comments"] == [{"text": "多少钱？", "label": None}]
    annotation = client.get(location + draft_path + "?format=form")
    assert annotation.status_code == 200 and "独立标注" in annotation.get_data(as_text=True)
    annotation_form = {"csrf": csrf, "direction": "hotel", "include:0": "1", "tag:0:hotel:价格": "中性"}
    stale = client.post(location + draft_path, data={**annotation_form, "configuration": "old"})
    assert stale.status_code == 409 and "评价配置已更新" in stale.get_data(as_text=True)
    annotated = client.post(location + draft_path, data=annotation_form)
    assert annotated.status_code == 200
    assert annotated.get_json()[0]["comments"][0]["label"] == {"tags": {"价格": "中性"}, "has_comparison": "否"}
    scored = client.post(location + draft_path, data={**annotation_form, "action": "evaluate"})
    assert scored.status_code == 200
    payload = json.loads(
        scored.get_data(as_text=True).split('id="evaluation-download-data">', 1)[1].split("</script>", 1)[0]
    )
    assert payload["result"]["inputs"]["memory"] is False
    version = annotated.get_json()[0]["annotation_configuration"]
    assert version == payload["result"]["provenance"]["configuration"]
    assert payload["result"]["annotation_configurations"] == {version: 1}
    from analysis_agent.pipeline import ANALYSIS_PIPELINE_VERSION

    assert payload["result"]["provenance"]["pipeline_version"] == ANALYSIS_PIPELINE_VERSION
    switched = {**annotation_form, "direction:0": "restaurant", "tag:0:restaurant:价格": "负面"}
    assert client.post(location + draft_path, data=switched).status_code == 400
    cross_direction = client.post(location + draft_path, data={**switched, "tag:0:hotel:价格": ""}).get_json()[0]
    assert cross_direction["direction"] == "hotel"
    assert cross_direction["comments"][0]["direction"] == "restaurant"
    assert cross_direction["comments"][0]["label"]["tags"] == {"价格": "负面"}
    assert client.get(location + "?format=json").get_json() == report
    assert client.post(location + draft_path, data={**annotation_form, "include:0": ""}).status_code == 400
    assert client.get(draft_path).status_code == 404
    assert "多少钱？" in html and review_url in html and direction_url in html
    assert location + "/reviews" in client.get(location).get_data(as_text=True)
    assert review_url in client.get(location + "/reviews").get_data(as_text=True)
    assert client.get(location + "/evaluation").status_code == 200
    assert client.get(direction_url).status_code == 200
    assert client.get(f"/review/{review_id}").status_code == 404
    assert client.get(f"/collection/{'0' * 32}/review/{review_id}").status_code == 404

    correction = {
        "csrf": csrf,
        "revision": "0",
        "direction": "hotel",
        "target": "示例酒店",
        "tag:价格": "负面",
        "note": "确认在质疑价格",
    }
    response = client.post(review_url, data=correction)
    assert response.status_code == 303 and response.headers["Location"] == review_url
    assert "偏差归因与记忆" in client.get(review_url).get_data(as_text=True)
    assert agent.store.get(review_id) is None
    reviewed = client.get(location + "/reviews?reviewed=1").get_data(as_text=True)
    assert review_url in reviewed and location + "/evaluation/export" in reviewed
    exported = client.get(location + "/evaluation/export").get_json()
    assert exported[0]["comments"][0]["label"]["tags"] == {"价格": "负面"}
    comment = client.get(location + "?format=json").get_json()["posts"][0]["comments"][0]
    assert comment["status"] == "reviewed" and comment["target"] == "示例酒店"
    response = client.post(direction_url, data={"csrf": csrf, "revision": "", "direction": "restaurant"})
    assert response.status_code == 303 and response.headers["Location"] == location + "/results"
    entry = client.get(location + "?format=json").get_json()["posts"][0]
    assert entry["confirmed_direction"] == "restaurant" and entry["id"] != report["posts"][0]["id"]
    assert location in client.get("/project").get_data(as_text=True)

    editor = location + "/project"
    assert editor in client.get(location).get_data(as_text=True)
    assert url in client.get(editor).get_data(as_text=True)
    extension = {**project, "sources": [*project["sources"], {"url": second_url, "title": "酒店"}]}
    extend = {"csrf": csrf, "action": "extend"}
    rejected = client.post(editor, data={**extend, "plan": json.dumps({**extension, "goal": "其他目标"})})
    assert "请保留原有评价配置" in rejected.get_data(as_text=True)
    rejected = client.post(
        editor, data={**extend, "plan": json.dumps({**extension, "sources": extension["sources"][1:]})}
    )
    assert "请保留已有帖子链接" in rejected.get_data(as_text=True)
    alias = {**project, "sources": [*project["sources"], {"url": url + "?utm_source=share"}]}
    rejected = client.post(editor, data={**extend, "plan": json.dumps(alias)})
    assert "至少添加一个新链接" in rejected.get_data(as_text=True)
    response = client.post(editor, data={**extend, "plan": json.dumps(extension)})
    assert response.status_code == 303 and response.headers["Location"] == location
    assert json.loads((directory / "options.json").read_text(encoding="utf-8"))["resume"]
    assert len(commands) == 2 and commands[1][0] == directory
    run_worker(commands[1][1])
    assert scraped == [url, second_url]
    report = client.get(location + "?format=json").get_json()
    assert report["totals"]["posts"] == 2
    picked = [("post", item["id"]) for item in report["posts"]]
    batch = client.get(location + "/annotation-draft", query_string=picked)
    assert batch.status_code == 200
    assert {item["post"]["url"] for item in batch.get_json()} == {url, second_url}
    assert client.get(location + "/annotation-draft").status_code == 400
    assert client.get(location + "/annotation-draft", query_string=[*picked, ("post", "missing")]).status_code == 404
    new_post = next(post for post in report["posts"] if post["url"] == second_url)
    assert new_post["comments"][0]["prediction"]["tags"] == {"价格": "负面"}
    assert model.calls[-1]["examples"][0]["id"] == review_id

    candidate = deepcopy(extension)
    rule = "评论询问价格时按价格维度判断"
    candidate["directions"]["hotel"].setdefault("criteria", []).append(rule)
    holdout = [
        {
            "post": post("fixture:apply-holdout"),
            "direction": "hotel",
            "comments": [
                {"text": "多少钱？", "label": {"tags": {"价格": "中性"}, "has_comparison": "否"}},
            ],
        }
    ]
    evaluated = client.post(
        location + "/evaluation",
        data={
            "csrf": csrf,
            "action": "candidate",
            "dataset": (BytesIO(json.dumps(holdout).encode()), "holdout.json"),
            "candidate_project": (BytesIO(json.dumps(candidate).encode()), "candidate.json"),
        },
    )
    assert evaluated.status_code == 200
    assert f'action="{editor}"' in evaluated.get_data(as_text=True)
    edited = client.post(editor, data={"csrf": csrf, "action": "edit", "plan": json.dumps(candidate)})
    assert "应用配置并重分析" in edited.get_data(as_text=True)
    assert client.get(location + "?format=json").get_json()["configuration"] == report["configuration"]
    failed = True

    def complete(prompt, data):
        if data.get("kind") == "单条评论" and rule in data["direction"].get("criteria", []):
            assert data["body"] == "酒店新开业"
            if failed:
                raise ValueError("temporary error")
            return {"tags": {"价格": "正面"}, "has_comparison": "否"}
        return model(prompt, data)

    monkeypatch.setattr(
        collection, "AnalysisAgent", lambda **kwargs: AnalysisAgent(**kwargs, complete=complete, embed=agent.embed)
    )
    apply = {"csrf": csrf, "action": "apply", "plan": json.dumps(candidate)}
    response = client.post(editor, data=apply)
    assert response.status_code == 303 and response.headers["Location"] == location
    assert "正在重分析" in client.get(location).get_data(as_text=True)
    run_worker(commands[-1][1])
    assert client.get(location + "?format=json").get_json()["configuration"] == report["configuration"]
    assert "继续重分析" in client.get(location).get_data(as_text=True)
    failed_html = client.get(location).get_data(as_text=True)
    assert "查看重分析失败的帖子" in failed_html and "1 条评论分析失败" in failed_html
    assert client.post(location, data={"csrf": csrf, "action": "discard_candidate"}).status_code == 303
    assert not (directory / "candidate.json").exists()
    assert client.get(location + "?format=json").get_json()["configuration"] == report["configuration"]
    assert client.post(editor, data=apply).status_code == 303
    run_worker(commands[-1][1])
    failed = False
    assert client.post(location, data={"csrf": csrf}).status_code == 303
    run_worker(commands[-1][1])
    revised = client.get(location + "?format=json").get_json()
    assert revised["configuration"] != report["configuration"]
    assert revised["totals"]["posts"] == 2
    assert revised["directions"]["hotel"]["tags"]["价格"]["正面"] == 2
    assert "新配置已启用" in client.get(location).get_data(as_text=True)
    archives = list((directory / "report_history").glob(f"{report['configuration']}-*.json"))
    assert len(archives) == 1
    history_url = f"{location}/report-history/{archives[0].stem}"
    assert history_url in client.get(location).get_data(as_text=True)
    assert client.get(history_url).get_json() == report
    assert "下载项目配置" in client.get(location).get_data(as_text=True)
    archived_project = client.get(history_url + "?format=project").get_json()
    assert [item["url"] for item in archived_project["sources"]] == [url, second_url]
    assert rule not in archived_project["directions"]["hotel"]["criteria"]
    assert client.get(location + "/report-history/invalid").status_code == 404
    assert scraped == [url, second_url]

    third_url = "https://www.toutiao.com/article/789/"
    more_sources = {**candidate, "sources": [*candidate["sources"], {"url": third_url, "title": "酒店"}]}
    assert client.post(editor, data={**extend, "plan": json.dumps(more_sources)}).status_code == 303
    run_worker(commands[-1][1])
    assert scraped == [url, second_url, third_url]
    material = [
        {"post": {"url": url, "title": "酒店", "narration": "等待房卡"}, "comments": ["等太久"]},
        {"post": {"id": "interview-2", "title": "酒店"}, "comments": ["稍后补跑"]},
    ]
    import_failed = True

    def import_model(prompt, data):
        if import_failed and data.get("text") == "稍后补跑":
            raise ValueError("temporary error")
        return model(prompt, data)

    monkeypatch.setattr(
        collection, "AnalysisAgent", lambda **kwargs: AnalysisAgent(**kwargs, complete=import_model, embed=agent.embed)
    )
    uploaded = client.post(
        "/project",
        data={**form, "action": "import_posts", "posts_file": (BytesIO(json.dumps(material).encode()), "posts.json")},
    )
    assert uploaded.status_code == 303
    import_directory, import_process = commands[-1]
    result = collection.run_job(import_directory)
    (import_directory / "result.json").write_text(json.dumps(result), encoding="utf-8")
    import_process.returncode = 0
    imported = client.get(uploaded.headers["Location"] + "?format=json").get_json()
    assert result["remaining"] == 1
    assert any(item["url"] == "local:interview-2" and item["platform"] == "local" for item in imported["posts"])
    original_import = next(item for item in imported["posts"] if item["url"] == url)
    assert original_import["comments"][0]["text"] == "等太久"
    assert original_import["context"]["summary"] == "等待房卡"
    imported_location = uploaded.headers["Location"]
    assert client.post(imported_location, data={"csrf": csrf}).status_code == 303
    import_failed = False
    resumed = collection.run_job(import_directory)
    assert resumed == {"processed": 1, "skipped": 1, "remaining": 0, "operation": "import_posts"}
    (import_directory / "result.json").write_text(json.dumps(resumed), encoding="utf-8")
    commands[-1][1].returncode = 0
    refreshed = client.get(imported_location + "?format=json").get_json()
    assert next(item for item in refreshed["posts"] if item["url"] == url)["id"] == original_import["id"]
    assert scraped == [url, second_url, third_url]

    scored = {**more_sources, "evaluation_weights": {"target_accuracy": 100}}
    active = client.get(location + "?format=json").get_json()
    command_count = len(commands)
    response = client.post(editor, data={**apply, "plan": json.dumps(scored)})
    assert response.status_code == 303 and len(commands) == command_count
    assert client.get(location + "?format=json").get_json() == {
        **active,
        "evaluation_weights": {"target_accuracy": 100},
    }
    evaluation_url = location + "/evaluation"
    form = {"csrf": csrf, "action": "evaluate"}
    response = client.post(
        evaluation_url, data={**form, "dataset": (BytesIO(json.dumps(holdout).encode()), "test.json")}
    )
    assert response.status_code == 400 and "评测集缺少加权指标所需的人工标注" in response.get_data(as_text=True)
    holdout[0]["targets"] = ["酒店"]
    response = client.post(
        evaluation_url, data={**form, "dataset": (BytesIO(json.dumps(holdout).encode()), "test.json")}
    )
    html = response.get_data(as_text=True)
    assert response.status_code == 200 and "综合分 100.0" in html and "帖子对象准确率（1 个标注）" in html
    proposed = {**scored, "evaluation_weights": {"direction_accuracy": 100}}
    holdout[0]["targets"] = ["另一家酒店"]
    response = client.post(
        evaluation_url,
        data={
            "csrf": csrf,
            "action": "candidate",
            "dataset": (BytesIO(json.dumps(holdout).encode()), "test.json"),
            "candidate_project": (BytesIO(json.dumps(proposed).encode()), "candidate.json"),
        },
    )
    html = response.get_data(as_text=True)
    assert response.status_code == 200 and "综合分 0.0" in html and "分数变化 +0.00" in html
    reopened = client.get(editor, query_string={"archive": archives[0].stem}).get_data(as_text=True)
    assert "已载入历史评价配置" in reopened
    restored = json.loads(reopened.split('id="project-data" type="application/json">', 1)[1].split("</script>", 1)[0])
    assert [item["url"] for item in restored["sources"]] == [url, second_url, third_url]
    assert restored["directions"] == archived_project["directions"]
    assert client.get(location + "?format=json").get_json()["configuration"] == revised["configuration"]
    assert client.post(editor, data={**apply, "plan": json.dumps(restored)}).status_code == 303
    run_worker(commands[-1][1])
    restored_report = client.get(location + "?format=json").get_json()
    assert restored_report["configuration"] == report["configuration"] and restored_report["totals"]["posts"] == 3
    assert scraped == [url, second_url, third_url]
    assert "按当前配置重分析" in client.get(location).get_data(as_text=True)
    assert client.post(location, data={"csrf": csrf, "action": "reanalyze"}).status_code == 303
    assert "正在重分析已保存的帖子" in client.get(location).get_data(as_text=True)
    operation = commands[-1][1]
    result = collection.run_job(directory)
    assert "已处理" in client.get(location).get_data(as_text=True)
    progress = json.loads((directory / "progress.json").read_text(encoding="utf-8"))
    assert progress["processed"] == progress["total"] == result["processed"]
    assert progress["failed"] == 0
    (directory / "result.json").write_text(json.dumps(result), encoding="utf-8")
    operation.returncode = 0
    assert "本轮重分析处理" in client.get(location).get_data(as_text=True)
    assert scraped == [url, second_url, third_url]
