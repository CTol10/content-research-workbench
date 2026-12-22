"""Evaluation routes for the review web application."""

import json
import logging
import secrets

from flask import Response, abort, render_template, request, session
from werkzeug.exceptions import HTTPException

from analysis_agent.legacy.review.review_context import ReviewContext
from analysis_agent.project import validate_project
from analysis_agent.settings import EVALUATION_LABELS, encode

logger = logging.getLogger(__name__)


def register_evaluation_routes(app, ctx: ReviewContext):
    @app.route("/evaluation", methods=["GET", "POST"])
    @app.route("/collection/<job_id>/evaluation", methods=["GET", "POST"])
    def evaluation(job_id=None, *, annotation_dataset=None):
        from analysis_agent.evaluation import (
            compare_project,
            compare_results,
            dataset_preflight_summary,
            evaluate_dataset,
            merge_annotation_datasets,
            repeated_comment_urls,
            validate_dataset,
            validate_score_inputs,
        )
        from analysis_agent.refinement import refine_datasets, validate_refinement_inputs

        agent, active_project = ctx.review_scope(job_id)
        if request.method == "GET" and request.args.get("format") == "dataset-template":
            samples = [
                {
                    "template_placeholder": True,
                    "post": {"url": f"fixture:replace-{index}", "title": "", "body": "", "narration": ""},
                    "direction": key,
                    "targets": ["填写人工确认的帖子对象"],
                    "comments": [
                        {
                            "text": "填写评论原文",
                            "direction": key,
                            "target": "填写评论对象",
                            "label": {"tags": {next(iter(spec["tags"])): "中性"}, "has_comparison": "否"},
                        }
                    ],
                }
                for index, (key, spec) in enumerate(agent.directions.items(), 1)
            ]
            return Response(
                encode(samples),
                mimetype="application/json",
                headers={"Content-Disposition": 'attachment; filename="evaluation-template.json"'},
            )
        token = session.get("csrf") or secrets.token_hex(32)
        session["csrf"] = token
        report = comparison = candidate = None
        refinement = None
        dataset_summaries = {}
        message = ""
        status = 200

        def read_json(field, missing):
            upload = request.files.get(field)
            if not upload or not upload.filename:
                raise ValueError(missing)
            return json.loads(upload.read().decode("utf-8-sig"))

        def read_dataset(field):
            name = "留出集" if field == "holdout" else "评测集或开发集"
            try:
                uploads = [upload for upload in request.files.getlist(field) if upload.filename]
                if len(uploads) > 1:
                    data = merge_annotation_datasets(
                        agent, (json.loads(upload.read().decode("utf-8-sig")) for upload in uploads)
                    )
                else:
                    data = validate_dataset(agent, read_json(field, "请选择 JSON 文件"))
            except ValueError as error:
                raise ValueError(f"{name}检查失败。{error}") from error
            if len(data) > 25 or sum(len(post["comments"]) for post in data) > 100:
                raise ValueError("网页评测每个文件最多支持 25 个帖子、100 条评论。更大的评测集可用命令行运行。")
            return data

        if request.method == "POST":
            request.max_content_length = 2 * 1024 * 1024
            if not secrets.compare_digest(request.form.get("csrf", ""), token):
                abort(403)
            action = "evaluate" if annotation_dataset is not None else request.form.get("action")
            if action not in {
                "validate",
                "download_dataset",
                "download_holdout",
                "evaluate",
                "evaluate_without_memory",
                "context",
                "title",
                "memory",
                "refine",
                "candidate",
            }:
                abort(400)
            try:
                data = annotation_dataset if annotation_dataset is not None else read_dataset("dataset")
                if annotation_dataset is not None and len(data[0]["comments"]) > 100:
                    raise ValueError("网页评测最多支持 100 条评论。可下载标注后通过命令行运行。")
                if action == "download_dataset":
                    return Response(
                        encode(data),
                        mimetype="application/json",
                        headers={"Content-Disposition": 'attachment; filename="evaluation-dataset.json"'},
                    )
                if action == "download_holdout":
                    holdout = read_dataset("holdout")
                    validate_refinement_inputs(agent, data, holdout)
                    return Response(
                        encode(holdout),
                        mimetype="application/json",
                        headers={"Content-Disposition": 'attachment; filename="holdout-dataset.json"'},
                    )
                if action == "validate":
                    files = {"评测集": data}
                    upload = request.files.get("holdout")
                    if upload and upload.filename:
                        holdout = read_dataset("holdout")
                        validate_refinement_inputs(agent, data, holdout)
                        files = {"开发集": data, "留出集": holdout}
                    else:
                        validate_score_inputs(data, agent.evaluation_weights)
                    dataset_summaries = {name: dataset_preflight_summary(agent, items) for name, items in files.items()}
                    if "留出集" in files:
                        dataset_summaries["留出集"]["repeated_comment_urls"] = repeated_comment_urls(
                            data, files["留出集"]
                        )
                    proposed_file = request.files.get("candidate_project")
                    if proposed_file and proposed_file.filename:
                        proposed = validate_project(read_json("candidate_project", "请选择候选项目 JSON 文件"))
                        name = "留出集" if "留出集" in files else "评测集"
                        candidate_data = validate_dataset(agent, files[name], directions=proposed["directions"])
                        dataset_summaries[f"候选配置 · {name}"] = dataset_preflight_summary(
                            agent, candidate_data, project=proposed
                        )
                elif action == "refine":
                    if active_project is None:
                        raise ValueError("请用 --project 启动复核后生成候选规则")
                    candidate, result = refine_datasets(agent, active_project, data, read_dataset("holdout"))
                    refinement = {key: value for key, value in result.items() if key != "holdout"}
                    comparison = result["holdout"]
                    report = comparison["candidate"]
                elif action == "candidate":
                    proposed = validate_project(read_json("candidate_project", "请选择候选项目 JSON 文件"))
                    comparison = compare_project(agent, data, proposed)
                    report = comparison["candidate"]
                    candidate = proposed
                elif action in {"evaluate", "evaluate_without_memory"}:
                    report = evaluate_dataset(
                        agent, data, use_memory=action == "evaluate" and annotation_dataset is None
                    )
                else:
                    before = evaluate_dataset(
                        agent,
                        data,
                        use_memory=False,
                        include_post_context=action != "context",
                        include_title=action != "title",
                    )
                    report = evaluate_dataset(agent, data, use_memory=action == "memory")
                    comparison = compare_results(before, report)
            except ValueError as error:
                message = str(error)
                status = 400
            except HTTPException:
                raise
            except Exception as error:
                logger.warning("评测请求失败: %s", type(error).__name__)
                message = "评测未完成，请检查模型配置后重试。"
                status = 502
        return render_template(
            "evaluation.html",
            csrf=token,
            report=report,
            comparison=comparison,
            candidate=candidate,
            refinement=refinement,
            has_project=active_project is not None,
            dataset_summaries=dataset_summaries,
            download_data={
                "action": action,
                "result": comparison or report,
                "candidate_project": candidate,
                "refinement": refinement,
            }
            if report
            else None,
            message=message,
            metric_labels=EVALUATION_LABELS,
            score_weights=agent.evaluation_weights,
            direction_specs=agent.review_directions,
        ), status
