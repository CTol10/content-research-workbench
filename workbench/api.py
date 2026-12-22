import logging
import secrets
import sqlite3
from collections.abc import Callable
from contextlib import asynccontextmanager
from datetime import date
from pathlib import Path
from typing import Literal
from urllib.parse import quote
from uuid import UUID

import requests
from fastapi import APIRouter, BackgroundTasks, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from psycopg import Error as DatabaseError
from psycopg_pool import PoolTimeout
from pydantic import BaseModel, ConfigDict, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware

import config
from analysis_agent import acquisition
from analysis_agent.evaluation import evaluate_dataset, export_reviewed, validate_dataset
from analysis_agent.evidence import EvidenceEmbedder, ManagedEvidenceIndex, corpus_for, embed_evidence, post_evidence
from analysis_agent.model_http import METRICS as MODEL_METRICS
from analysis_agent.models import Embeddings
from analysis_agent.native_search import INDEX_SUPPLEMENTS, NATIVE_SOURCES
from analysis_agent.pipeline import DEFAULT_DIRECTIONS
from analysis_agent.project import draft, validate_project
from analysis_agent.report import build_report, current_posts
from analysis_agent.research import Model, ResearchAgent, ResearchResponseError, ResearchResult
from analysis_agent.settings import load_directions
from analysis_agent.source_search import CATALOG, workbook_bytes
from workbench.jobs import JobConflict, Jobs
from workbench.security import RateLimiter
from workbench.source_batches import SourceBatches

logger = logging.getLogger(__name__)
DEFAULT_PROJECT = {
    "goal": "分析公开评论中的体验反馈",
    "audience": "相关内容的评论者",
    "scope": "所选来源的帖子与评论",
}
STATIC_ROOT = Path(__file__).resolve().parents[1] / "frontend" / "dist"
MAX_REQUEST_BYTES = 8 * 1024 * 1024


class Payload(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class DraftRequest(Payload):
    brief: str = Field(min_length=1, max_length=6000)
    standards: str = Field(default="", max_length=10000)


class SourceSearchRequest(Payload):
    keywords: list[str] = Field(min_length=1, max_length=4)
    platforms: list[str] = Field(min_length=1, max_length=len(CATALOG))
    start: date = Field(ge=date(1900, 1, 1))
    end: date = Field(le=date(9999, 12, 30))
    limit: int = Field(default=300, ge=1, le=1000)


class SourceSelection(Payload):
    batch_id: UUID
    row_ids: list[int] = Field(min_length=1, max_length=100)


class DraftSearchRequest(Payload):
    project: dict = Field(default_factory=dict)
    overrides: dict = Field(default_factory=dict)


class JobRequest(Payload):
    project: dict
    posts: list[dict] | None = Field(default=None, min_length=1, max_length=100)
    source_search: SourceSelection | None = None
    process_video: bool = True


class ActionRequest(Payload):
    action: Literal["retry", "open", "skip", "continue", "cancel"]


def result_workbook_bytes(agent, project) -> bytes:
    """Build the analysis-result workbook when the pipeline file is missing.

    Mirrors the CLI format; the 正文 sheet omits sentiment columns because the
    workbench pipeline does not store post-level labels.
    """
    from io import BytesIO

    from openpyxl import Workbook
    from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE

    from analysis_agent.report import build_report

    def clean(value):
        return ILLEGAL_CHARACTERS_RE.sub("", str(value or ""))

    report = build_report(agent)
    post_number = {post["id"]: index for index, post in enumerate(report["posts"], 1)}
    directions = project.get("directions", {})

    def direction_name(key):
        return directions.get(key, {}).get("name", key)

    wb = Workbook()
    ws = wb.active
    ws.title = "原始底表"
    ws.append(["序号", "标题", "原文链接", "来源网站", "平台", "日期", "作者"])
    for index, source in enumerate(project.get("sources", []), 1):
        ws.append([index, clean(source.get("title")), source["url"], "", "", "", ""])

    ws2 = wb.create_sheet("评论+标签+情感")
    ws2.append(
        ["序号", "情感偏向", "标签", "是否比较同类对象", "内容", "平台", "评价方向", "复核编号", "原文链接", "评价对象"]
    )
    for post in report["posts"]:
        for comment in post["comments"]:
            effective = comment["effective"] or {"tags": {}, "has_comparison": "否"}
            tags = effective["tags"] or {"": ""}
            for tag, sentiment in tags.items():
                ws2.append(
                    [
                        post_number.get(post["id"], 0),
                        sentiment,
                        tag,
                        effective.get("has_comparison", "否"),
                        clean(comment["text"]),
                        clean(post["platform"]),
                        direction_name(comment["direction"]),
                        comment["id"],
                        post["url"],
                        clean(comment["target"]),
                    ]
                )
        if not post["comments"]:
            ws2.append(
                [
                    post_number.get(post["id"], 0),
                    "",
                    "",
                    "",
                    "",
                    clean(post["platform"]),
                    direction_name(post["model_direction"]),
                    "",
                    post["url"],
                    "",
                ]
            )

    ws3 = wb.create_sheet("正文内容+标签+情感")
    ws3.append(["序号", "标题", "平台", "内容摘要", "评价方向", "评价对象", "原文链接"])
    for post in report["posts"]:
        ws3.append(
            [
                post_number.get(post["id"], 0),
                clean(post["title"]),
                clean(post["platform"]),
                clean(post["context"].get("summary")),
                direction_name(post["model_direction"]),
                clean(post["context"].get("target")),
                post["url"],
            ]
        )

    for sheet in wb:
        for row in sheet.iter_rows():
            for cell in row:
                if isinstance(cell.value, str):
                    cell.data_type = "s"
    buffer = BytesIO()
    wb.save(buffer)
    return buffer.getvalue()


class ReviewRequest(Payload):
    revision: int = Field(ge=0)
    direction: str
    label: dict
    note: str = Field(default="", max_length=4000)
    target: str | None = Field(default=None, max_length=300)
    learn_note: bool = False


class QuestionRequest(Payload):
    question: str = Field(min_length=2, max_length=500)


class EvaluationRequest(Payload):
    dataset: list[dict] = Field(min_length=1, max_length=25)
    use_memory: bool = False


def create_app(
    jobs: Jobs,
    *,
    index: ManagedEvidenceIndex | None = None,
    tool_model: Model | None = None,
    embed: EvidenceEmbedder | None = None,
    static_root: Path | None = STATIC_ROOT,
    manage_index=False,
    allowed_hosts=("localhost", "127.0.0.1", "[::1]"),
    plan: Callable = draft,
    source_batches: SourceBatches | None = None,
    api_token: str | None = None,
    rate_limit: RateLimiter | None = None,
) -> FastAPI:
    if not isinstance(api_token, str) or not api_token.strip():
        raise ValueError("工作台必须配置非空的访问令牌")
    api_token = api_token.strip()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.index = index
        if index is not None and manage_index:
            try:
                index.open()
            except (DatabaseError, PoolTimeout):
                logger.error("PostgreSQL 证据库初始化失败，请检查数据库连接和 vector 扩展")
                app.state.index = None
        try:
            yield
        finally:
            if index is not None and manage_index:
                index.close()

    app = FastAPI(title="Research Workbench", lifespan=lifespan)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=list(allowed_hosts))
    api = APIRouter()
    presets = load_directions(DEFAULT_DIRECTIONS)
    batches = source_batches if source_batches is not None else SourceBatches(jobs.root / "source-search")
    limiter = rate_limit if rate_limit is not None else RateLimiter()

    @app.middleware("http")
    async def same_origin(request: Request, call_next):
        if request.url.path.startswith("/api") and not secrets.compare_digest(
            request.headers.get("authorization", ""), f"Bearer {api_token}"
        ):
            return JSONResponse({"detail": "需要有效的访问令牌"}, status_code=401)
        try:
            content_length = int(request.headers.get("content-length", "0") or 0)
        except ValueError:
            content_length = 0
        if content_length > MAX_REQUEST_BYTES:
            return JSONResponse({"detail": "请求体不能超过 8 MB"}, status_code=413)
        if request.method in {"POST", "PUT", "PATCH", "DELETE"}:
            origin = request.headers.get("origin")
            if origin and origin != str(request.base_url).rstrip("/"):
                return JSONResponse({"detail": "请求来源与工作台地址不一致"}, status_code=403)
            if request.headers.get("content-type", "").split(";", 1)[0] != "application/json":
                return JSONResponse({"detail": "请求必须使用 application/json"}, status_code=415)
        return await call_next(request)

    # Registered after same_origin so the rate limit wraps authentication too.
    @app.middleware("http")
    async def throttle(request: Request, call_next):
        path = request.url.path
        if path.startswith("/api") and path not in {"/api/health", "/api/v1/health"}:
            client = request.client.host if request.client else "unknown"
            allowed, retry_after = limiter.allow(client)
            if not allowed:
                return JSONResponse(
                    {"detail": "请求过于频繁，请稍后重试"},
                    status_code=429,
                    headers={"Retry-After": str(max(1, int(retry_after + 0.999)))},
                )
        return await call_next(request)

    @app.exception_handler(FileNotFoundError)
    async def missing(_request, _error):
        return JSONResponse({"detail": "所请求的记录不存在"}, status_code=404)

    @app.exception_handler(ValueError)
    async def rejected(_request, error):
        status = 409 if isinstance(error, JobConflict) else 502 if isinstance(error, ResearchResponseError) else 400
        return JSONResponse({"detail": str(error)}, status_code=status)

    @app.exception_handler(requests.RequestException)
    async def provider_failure(_request, _error):
        return JSONResponse({"detail": "模型或向量服务请求失败，请检查设置后重试"}, status_code=502)

    @app.exception_handler(PoolTimeout)
    @app.exception_handler(DatabaseError)
    async def database_failure(_request, error):
        logger.warning(
            "PostgreSQL 证据操作失败 (%s, SQLSTATE %s)", type(error).__name__, getattr(error, "sqlstate", None)
        )
        return JSONResponse({"detail": "PostgreSQL 证据库暂不可用，请检查数据库连接"}, status_code=503)

    @app.exception_handler(sqlite3.Error)
    async def sqlite_failure(_request, error):
        if isinstance(error, sqlite3.OperationalError) and any(
            marker in str(error).lower() for marker in ("locked", "busy")
        ):
            logger.warning("SQLite 写锁繁忙 (%s)", type(error).__name__)
            return JSONResponse(
                {"detail": "本地数据存储暂时繁忙，请稍后重试"}, status_code=503, headers={"Retry-After": "1"}
            )
        logger.error("SQLite 操作失败 (%s)", type(error).__name__)
        return JSONResponse({"detail": "本地数据存储暂不可用"}, status_code=503)

    @api.get("/health")
    def health():
        return {
            "status": "ok",
            "postgres": app.state.index is not None,
            "model": bool(config.MIMO_API_KEY),
            "tool_model": bool(getattr(tool_model, "api_key", tool_model)),
            "model_metrics": MODEL_METRICS.snapshot(),
        }

    @api.get("/project/default")
    def default_project():
        return validate_project({**DEFAULT_PROJECT, "directions": presets})

    @api.post("/project/draft")
    def draft_project(payload: DraftRequest):
        return plan(payload.brief, payload.standards, presets=presets)

    @api.get("/source-search")
    def search_options():
        return {
            "platforms": list(CATALOG),
            "native_platforms": list(NATIVE_SOURCES),
            "index_supplement_platforms": list(INDEX_SUPPLEMENTS),
        }

    @api.post("/source-search", status_code=202)
    def start_source_search(payload: SourceSearchRequest, background: BackgroundTasks):
        if payload.start > payload.end:
            raise ValueError("开始日期须早于或等于结束日期")
        if any(name not in CATALOG for name in payload.platforms):
            raise ValueError("请从底表来源列表中选择网站")
        keywords = list(dict.fromkeys(payload.keywords))
        if any(not 1 <= len(word) <= 40 or '"' in word or not word.isprintable() for word in keywords):
            raise ValueError("每个关键词应为 1 至 40 个可见字符，请去掉双引号")
        criteria = {**payload.model_dump(), "keywords": keywords, "platforms": list(dict.fromkeys(payload.platforms))}
        batch_id, batch = batches.start(criteria)
        background.add_task(batches.run, batch_id, batch, criteria)
        return batch

    @api.post("/source-search/from-draft")
    def draft_source_search(payload: DraftSearchRequest, background: BackgroundTasks):
        """底表获取子代理：草稿信息齐备时自动检索，缺日期/来源时返回询问项。"""
        project = validate_project(payload.project)
        plan = acquisition.plan(project)
        answers = payload.overrides or {}
        start = answers.get("start") or plan["start"]
        end = answers.get("end") or plan["end"]
        platforms = list(dict.fromkeys(answers.get("platforms") or plan["platforms"]))
        keywords = answers.get("keywords") or plan["keywords"]
        pending = []
        for question in plan["questions"]:
            if question["field"] == "dates" and not (answers.get("start") and answers.get("end")):
                pending.append(question)
            elif question["field"] == "sources" and not answers.get("platforms"):
                pending.append(question)
            elif question["field"] == "keywords" and not keywords:
                pending.append(question)
        if pending or not keywords or not platforms:
            return {
                "ready": False,
                "questions": pending or plan["questions"],
                "keywords": keywords,
                "start": start,
                "end": end,
            }
        try:
            start_date = date.fromisoformat(str(start))
            end_date = date.fromisoformat(str(end))
        except ValueError as error:
            raise ValueError("日期格式应为 YYYY-MM-DD") from error
        if start_date > end_date:
            raise ValueError("开始日期须早于或等于结束日期")
        if any(name not in CATALOG for name in platforms):
            raise ValueError("请从底表来源列表中选择网站")
        if any(not 1 <= len(word) <= 200 or not word.isprintable() for word in keywords):
            raise ValueError("每个搜索词应为 1 至 200 个可见字符")
        criteria = {
            "keywords": list(dict.fromkeys(keywords)),
            "platforms": platforms,
            "start": start_date,
            "end": end_date,
            "limit": 300,
            "extra_domains": plan["extra_domains"],
        }
        batch_id, batch = batches.start(criteria)
        background.add_task(batches.run, batch_id, batch, criteria)
        return {"ready": True, "questions": [], **batch}

    @api.get("/source-search/{batch_id}")
    def source_search_result(batch_id: UUID):
        return batches.get(batch_id)

    @api.get("/source-search/{batch_id}/export")
    def export_source_search(batch_id: UUID):
        filename = quote(f"原始底表-{batch_id.hex[:8]}.xlsx")
        return Response(
            workbook_bytes(batches.rows(batch_id)),
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition": f"attachment; filename*=UTF-8''{filename}"},
        )

    @api.get("/jobs")
    def list_jobs():
        return jobs.list()

    @api.post("/jobs", status_code=202)
    def create_job(payload: JobRequest):
        rows = None
        if selection := payload.source_search:
            if payload.posts is not None or payload.project.get("sources"):
                raise ValueError("底表检索结果、帖子 JSON 和手填链接只能选择一种")
            rows = batches.rows(selection.batch_id, selection.row_ids)
            if any(row["desktop_required"] for row in rows):
                raise ValueError("微信来源须导出底表后使用桌面客户端采集")
        job_id = jobs.create(payload.project, payload.posts, process_video=payload.process_video, source_rows=rows)
        return jobs.summary(job_id)

    @api.get("/jobs/{job_id}")
    def get_job(job_id: UUID):
        return jobs.summary(job_id)

    @api.post("/jobs/{job_id}/actions", status_code=202)
    def job_action(job_id: UUID, payload: ActionRequest):
        action = payload.action
        if action in {"continue", "cancel"}:
            jobs.login_signal(job_id, action)
        else:
            jobs.retry(job_id, login_action=action if action in {"open", "skip"} else None)
        return jobs.summary(job_id)

    @api.get("/jobs/{job_id}/report")
    def report(job_id: UUID):
        return build_report(jobs.agent(job_id))

    @api.get("/jobs/{job_id}/export")
    def export_job_result(job_id: UUID):
        """下载任务分析结果 Excel：优先 pipeline 产物，缺失时从分析库构建。"""
        directory = jobs.directory(job_id)
        candidates = sorted(directory.glob("scrape_result_*.xlsx"), key=lambda path: path.stat().st_mtime, reverse=True)
        if candidates:
            payload, source_name = candidates[0].read_bytes(), f"（pipeline 产物 {candidates[0].name}）"
        else:
            payload = result_workbook_bytes(jobs.agent(job_id), jobs.summary(job_id)["project"])
            source_name = "（从分析库构建）"
        filename = quote(f"分析结果-{job_id.hex[:8]}.xlsx")
        logger.info("导出分析结果 %s %s", job_id.hex[:8], source_name)
        return Response(
            payload,
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition": f"attachment; filename*=UTF-8''{filename}"},
        )

    @api.get("/jobs/{job_id}/reviews/{review_id}")
    def get_review(job_id: UUID, review_id: str):
        record = jobs.agent(job_id).store.get(review_id)
        if record is None:
            raise FileNotFoundError
        return record

    @api.post("/jobs/{job_id}/reviews/{review_id}")
    def save_review(job_id: UUID, review_id: str, payload: ReviewRequest):
        agent = jobs.agent(job_id)
        agent.review(review_id, **payload.model_dump(), diagnose=False)
        return agent.store.get(review_id)

    @api.post("/jobs/{job_id}/reviews/{review_id}/diagnose")
    def diagnose_review(job_id: UUID, review_id: str):
        agent = jobs.agent(job_id)
        record = agent.store.get(review_id)
        if record is None:
            raise FileNotFoundError
        agent.retry_feedback(review_id, record["revision"])
        return agent.store.get(review_id)

    @api.get("/jobs/{job_id}/evaluation/export")
    def evaluation_export(job_id: UUID):
        return export_reviewed(jobs.agent(job_id))

    @api.post("/jobs/{job_id}/evaluation")
    def evaluate(job_id: UUID, payload: EvaluationRequest):
        agent = jobs.agent(job_id)
        dataset = validate_dataset(agent, payload.dataset)
        if sum(len(post["comments"]) for post in dataset) > 100:
            raise ValueError("工作台评测每次最多 100 条评论")
        return evaluate_dataset(agent, dataset, use_memory=payload.use_memory)

    def evidence_context(job_id: UUID):
        vector_index = app.state.index
        if vector_index is None:
            raise HTTPException(503, "未连接 PostgreSQL 证据库")
        agent = jobs.agent(job_id)
        embedder = embed if embed is not None else Embeddings()
        snapshots = list(current_posts(agent))
        return vector_index, embedder, snapshots, corpus_for(job_id.hex, snapshots, embedder.version)

    @api.get("/jobs/{job_id}/evidence")
    def evidence_status(job_id: UUID):
        vector_index, _, _, corpus = evidence_context(job_id)
        count = vector_index.is_current(corpus)
        return {"ready": bool(count), "chunks": count or 0, "embedding": corpus.embedding_version}

    @api.post("/jobs/{job_id}/evidence")
    def index_evidence(job_id: UUID):
        vector_index, embedder, snapshots, corpus = evidence_context(job_id)
        count = vector_index.is_current(corpus)
        if count is None:
            records = list(post_evidence(snapshots))
            count = vector_index.replace(corpus, embed_evidence(records, embedder))
        return {"ready": bool(count), "chunks": count, "embedding": corpus.embedding_version}

    @api.post("/jobs/{job_id}/questions", response_model=ResearchResult)
    def ask(job_id: UUID, payload: QuestionRequest):
        if tool_model is None:
            raise HTTPException(503, "未连接工具调用模型")
        vector_index, embedder, _, corpus = evidence_context(job_id)
        return ResearchAgent(vector_index, embedder, tool_model).ask(corpus, payload.question)

    @app.get("/healthz", include_in_schema=False)
    def liveness():
        return {"status": "ok"}

    app.include_router(api, prefix="/api/v1")
    # Unversioned alias kept for existing local clients; new integrations use /api/v1.
    app.include_router(api, prefix="/api", include_in_schema=False)
    if static_root is not None and static_root.is_dir():
        app.mount("/", StaticFiles(directory=static_root, html=True), name="workbench")
    return app
