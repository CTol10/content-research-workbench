"""Project planning and collection submission routes for the review web app."""

import json
import logging
import secrets
from uuid import uuid4

from flask import Response, abort, redirect, render_template, request, session, url_for
from werkzeug.exceptions import HTTPException

from analysis_agent.legacy.review.review_context import ReviewContext
from analysis_agent.project import (
    SEARCH_PLATFORMS,
    assess_candidates,
    discover,
    draft,
    load_project,
    pasted_candidates,
    search_candidates,
    supported_url,
    validate_imported_posts,
    validate_project,
)
from analysis_agent.settings import DEFAULT_EVALUATION_WEIGHTS, EVALUATION_LABELS, encode, validate_directions
from scrapers import match_platform

logger = logging.getLogger(__name__)


def register_project_routes(app, ctx: ReviewContext):
    @app.route("/project", methods=["GET", "POST"])
    @app.route("/collection/<job_id>/project", methods=["GET", "POST"])
    def project(job_id=None):
        directory = ctx.job_directory(job_id) if job_id is not None else None
        original = load_project(directory / "project.json") if directory is not None else ctx.active_project
        if request.mimetype == "multipart/form-data":
            request.max_content_length = 10 * 1024 * 1024
        brief = request.form.get("brief", "")
        standards = request.form.get("standards", "")
        plan = request.form.get("plan", "")
        candidates = None
        new_task = job_id is None and request.args.get("new") == "1"
        editor_project = original if request.method == "GET" and not new_task else None
        message = ""
        version = request.args.get("archive") if request.method == "GET" else None
        if version is not None:
            if directory is None:
                abort(404)
            archived = ctx.read_archive(directory, version).get("project")
            if archived is None:
                abort(404)
            editor_project = validate_project({**archived, "sources": original["sources"]})
            message = "已载入历史评价配置，保留当前帖子来源。核对后可应用并重分析。"
        if editor_project is not None:
            plan = json.dumps(editor_project, ensure_ascii=False, indent=2)
        if request.method == "POST":
            if not secrets.compare_digest(request.form.get("csrf", ""), session.get("csrf", "-")):
                abort(403)
            action = request.form.get("action")
            try:
                if action in {"draft", "load_standards", "manual"}:
                    existing = json.loads(plan) if action != "manual" and plan else None
                    if existing is not None:
                        if not isinstance(existing, dict) or not isinstance(existing.get("directions"), dict):
                            raise ValueError("任务方向必须是对象")
                        standards = existing.get("standards", "")
                        if not isinstance(standards, str):
                            raise ValueError("评价标准必须是文本")
                    upload = request.files.get("standards_file")
                    if upload and upload.filename:
                        try:
                            imported = upload.read(40004).decode("utf-8-sig")
                        except UnicodeDecodeError as error:
                            raise ValueError("评价标准文件须使用 UTF-8 编码") from error
                        combined = "\n\n".join(part for part in (standards.strip(), imported.strip()) if part)
                        if not imported.strip() or len(combined) > 10000:
                            raise ValueError("评价标准文件不能为空，合计最多 10000 字")
                        standards = combined
                    elif action == "load_standards":
                        raise ValueError("请选择评价标准文件")
                if action == "load_standards":
                    result = {**existing, "standards": standards} if existing is not None else None
                elif action == "draft":
                    result = draft(
                        brief, standards, complete=ctx.agent.complete, presets=ctx.agent.directions, existing=existing
                    )
                    brief = ""
                elif action == "manual":
                    result = {
                        "goal": "",
                        "audience": "",
                        "scope": "",
                        "standards": standards,
                        "directions": {},
                        "queries": [],
                        "sources": [],
                    }
                elif action == "import":
                    upload = request.files.get("project_file")
                    if not upload or not upload.filename:
                        raise ValueError("请选择项目 JSON 文件")
                    result = validate_project(json.loads(upload.read().decode("utf-8-sig")))
                elif action == "download_directions":
                    raw = json.loads(plan)
                    directions = validate_directions(raw.get("directions") if isinstance(raw, dict) else None)
                    return Response(
                        encode({"directions": directions}),
                        mimetype="application/json",
                        headers={"Content-Disposition": 'attachment; filename="directions.json"'},
                    )
                elif action == "import_directions":
                    upload = request.files.get("directions_file")
                    if not upload or not upload.filename:
                        raise ValueError("请选择方向预设 JSON 文件")
                    raw = json.loads(upload.read().decode("utf-8-sig"))
                    imported = validate_directions(raw.get("directions") if isinstance(raw, dict) else None)
                    result = json.loads(plan)
                    if not isinstance(result, dict) or not isinstance(result.get("directions"), dict):
                        raise ValueError("任务方向必须是对象")
                    conflicts = imported.keys() & result["directions"].keys()
                    result["directions"] = {**imported, **result["directions"]}
                    if conflicts:
                        message = "保留了同名方向：" + "、".join(sorted(conflicts))
                else:
                    result = validate_project(json.loads(plan))
                    editor_project = result
                    if action == "apply":
                        if directory is None:
                            abort(400)
                        options = json.loads((directory / "options.json").read_text(encoding="utf-8"))
                        ctx.start_collection(
                            directory, resume=True, process_video=options["process_video"], candidate=result
                        )
                        return redirect(url_for("collection", job_id=job_id), code=303)
                    if action == "import_posts":
                        upload = request.files.get("posts_file")
                        if not upload or not upload.filename:
                            raise ValueError("请选择帖子与评论 JSON 文件")
                        posts = validate_imported_posts(json.loads(upload.read().decode("utf-8-sig")))
                        result = validate_project({**result, "sources": [item["post"] for item in posts]})
                        new_job = ctx.jobs_dir / uuid4().hex
                        new_job.mkdir(parents=True)
                        (new_job / "project.json").write_text(encode(result), encoding="utf-8")
                        (new_job / "imported_posts.json").write_text(encode(posts), encoding="utf-8")
                        ctx.start_collection(new_job, resume=False, process_video=False)
                        return redirect(url_for("collection", job_id=new_job.name), code=303)
                    if action in {"collect", "extend"}:
                        if action == "extend" and not result["sources"]:
                            raise ValueError("请先加入至少一个帖子来源")
                        if any(not supported_url(item["url"]) for item in result["sources"]):
                            raise ValueError("内部编号来源须使用网页导入分析")
                        if any(
                            match_platform(item["url"]) in {"wechat", "wechat_channels"} for item in result["sources"]
                        ):
                            raise ValueError("微信来源需要桌面客户端，请下载任务后在终端运行")
                        if action == "extend":
                            if directory is None:
                                abort(400)
                            options = json.loads((directory / "options.json").read_text(encoding="utf-8"))
                            ctx.start_collection(
                                directory, resume=True, process_video=options["process_video"], extension=result
                            )
                            return redirect(url_for("collection", job_id=job_id), code=303)
                        new_job = ctx.jobs_dir / uuid4().hex
                        new_job.mkdir(parents=True)
                        (new_job / "project.json").write_text(encode(result), encoding="utf-8")
                        ctx.start_collection(new_job, resume=False, process_video=request.form.get("no_video") != "1")
                        return redirect(url_for("collection", job_id=new_job.name), code=303)
                    if action == "download":
                        return Response(
                            encode(result),
                            mimetype="application/json",
                            headers={"Content-Disposition": 'attachment; filename="project.json"'},
                        )
                    if action == "screen":
                        failed_queries = []
                        found = search_candidates(result, failed_queries=failed_queries)
                        candidates = assess_candidates(result, found, complete=ctx.agent.complete)
                        if failed_queries:
                            message = "以下搜索词未完成，已保留其余结果：" + "、".join(failed_queries)
                    elif action == "paste_candidates":
                        candidates = pasted_candidates(result, request.form.get("candidate_links", ""))
                    elif action == "import_source_excel":
                        from main import read_input_excel

                        upload = request.files.get("source_excel")
                        if not upload or not upload.filename.lower().endswith(".xlsx"):
                            raise ValueError("请选择现有抓取格式的 .xlsx 文件")
                        rows = read_input_excel(upload.stream, allow_public_web=True)
                        sources = [row for row in rows if supported_url(row["url"])]
                        if not sources:
                            raise ValueError("Excel 中没有可导入的帖子链接，请检查原始底表的 C 列")
                        previous_count = len(result["sources"])
                        result = validate_project({**result, "sources": [*result["sources"], *sources]})
                        message = f"Excel 已导入，新增 {len(result['sources']) - previous_count} 个帖子来源。"
                    elif action == "discover":
                        result = discover(result, complete=ctx.agent.complete)
                    elif action != "edit":
                        abort(400)
                if result is not None:
                    plan = json.dumps(result, ensure_ascii=False, indent=2)
                    editor_project = result
            except (ValueError, KeyError) as error:
                message = str(error)
                if editor_project is None and plan:
                    try:
                        previous = json.loads(plan)
                        if (
                            isinstance(previous, dict)
                            and isinstance(previous.get("directions"), dict)
                            and isinstance(previous.get("sources"), list)
                        ):
                            editor_project = previous
                    except ValueError:
                        logger.debug("忽略无法解析的任务草稿 JSON", exc_info=True)
            except HTTPException:
                raise
            except Exception as error:
                logger.warning("任务处理失败: %s", type(error).__name__)
                message = "模型或搜索服务未能完成请求，请检查配置后重试。"
        token = session.get("csrf") or secrets.token_hex(32)
        session["csrf"] = token
        recent = sorted(ctx.jobs_dir.glob("*/project.json"), key=lambda path: path.stat().st_mtime, reverse=True)[:10]
        evaluation = editor_project.get("refinement_evaluation") if editor_project else None
        evaluation_matches = False
        if isinstance(evaluation, dict):
            import config
            from analysis_agent.pipeline import ANALYSIS_PIPELINE_VERSION, configuration_versions

            try:
                checked = validate_project(editor_project)
                objective = {key: checked[key] for key in ("goal", "audience", "scope")}
                if checked["standards"]:
                    objective["standards"] = checked["standards"]
                _, version, _ = configuration_versions(checked["directions"], objective, project=True)
                evaluation_matches = (
                    version == evaluation["candidate_configuration"]
                    and evaluation.get("model") == config.MIMO_MODEL
                    and evaluation.get("embedding") == ctx.agent.embed.version
                    and evaluation.get("pipeline_version") == ANALYSIS_PIPELINE_VERSION
                    and checked.get("evaluation_weights", DEFAULT_EVALUATION_WEIGHTS) == evaluation["score_weights"]
                )
            except ValueError:
                evaluation = None
        return render_template(
            "project.html",
            brief=brief,
            standards=standards,
            plan=plan,
            editor_project=editor_project,
            candidates=candidates,
            message=message,
            csrf=token,
            recent_jobs=[path.parent.name for path in recent],
            collection_job=job_id,
            metric_labels=EVALUATION_LABELS,
            default_weights=DEFAULT_EVALUATION_WEIGHTS,
            search_platforms=SEARCH_PLATFORMS,
            direction_presets=ctx.agent.directions,
            refinement_evaluation=evaluation,
            evaluation_matches=evaluation_matches,
        )
