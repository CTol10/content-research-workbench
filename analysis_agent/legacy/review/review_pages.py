"""Review, report and annotation routes for the review web application."""

import secrets

from flask import Response, abort, redirect, render_template, request, session

from analysis_agent.legacy.review.review_context import PENDING_REASONS, REVIEWED_REASONS, ReviewContext, review_reason
from analysis_agent.report import current_posts
from analysis_agent.settings import SENTIMENTS, UNKNOWN, encode


def register_page_routes(app, ctx: ReviewContext):
    @app.get("/")
    @app.get("/collection/<job_id>/reviews")
    def index(job_id=None):
        agent, _ = ctx.review_scope(job_id)
        reviewed = request.args.get("reviewed") == "1"
        page = max(1, min(request.args.get("page", 1, type=int), 100000))
        reasons = REVIEWED_REASONS if reviewed else PENDING_REASONS
        selected = request.args.get("reason")
        if selected not in reasons:
            selected = ""
        buckets = {key: [] for key in reasons}
        for _, post, rows in current_posts(agent):
            for record, review, correction in rows:
                if post.get("confirmed_direction") == UNKNOWN and not correction:
                    continue
                if bool(correction) != reviewed:
                    continue
                reason = review_reason(post, record, review, correction, agent.embed.version)
                buckets[reason].append(
                    {
                        "id": review["id"],
                        "text": record["text"],
                        "data": post,
                        "error": record["error"],
                        "reason": reasons[reason],
                    }
                )
        totals = {key: len(rows) for key, rows in buckets.items()}
        records = buckets[selected] if selected else [record for rows in buckets.values() for record in rows]
        return render_template(
            "review.html",
            records=records[(page - 1) * 50 : page * 50],
            page=page,
            reviewed=reviewed,
            reasons=reasons,
            totals=totals,
            total=sum(totals.values()),
            reason=selected,
            has_next=len(records) > page * 50,
        )

    @app.get("/report")
    def report():
        from analysis_agent.report import build_report

        result = build_report(ctx.agent)
        if request.args.get("format") == "json":
            return Response(
                encode(result),
                mimetype="application/json",
                headers={"Content-Disposition": 'attachment; filename="analysis-report.json"'},
            )
        return render_template("report.html", report=result, sentiments=SENTIMENTS)

    @app.route("/post/<snapshot_id>/direction", methods=["GET", "POST"])
    @app.route("/collection/<job_id>/post/<snapshot_id>/direction", methods=["GET", "POST"])
    def confirm_direction(snapshot_id, job_id=None):
        agent, _ = ctx.review_scope(job_id)
        current = next(((post, rows) for key, post, rows in current_posts(agent) if key == snapshot_id), None)
        if current is None:
            abort(404)
        post, rows = current
        previous = agent.post_direction(post)
        revision = previous["snapshot_id"] if previous else ""
        token = session.get("csrf") or secrets.token_hex(32)
        session["csrf"] = token
        message = ""
        if request.method == "POST":
            if not secrets.compare_digest(request.form.get("csrf", ""), token):
                abort(403)
            if request.form.get("revision") != revision:
                abort(409)
            try:
                direction = request.form.get("direction")
                if direction not in agent.review_directions:
                    raise ValueError("请选择已配置的方向")
                agent.confirm_post_direction(
                    post,
                    [record["text"] for record, _, _ in rows],
                    direction,
                    snapshot_id=snapshot_id,
                    previous_snapshot=revision,
                )
                return redirect(ctx.scoped_url("report"), code=303)
            except ValueError as error:
                message = str(error)
        return render_template(
            "post_direction.html",
            post=post,
            count=len(rows),
            csrf=token,
            revision=revision,
            directions=agent.review_directions,
            message=message,
        ), 409 if message else 200

    @app.get("/evaluation/export")
    @app.get("/collection/<job_id>/evaluation/export")
    def export_evaluation(job_id=None):
        from analysis_agent.evaluation import export_reviewed

        agent, _ = ctx.review_scope(job_id)
        try:
            dataset = export_reviewed(agent)
        except ValueError as error:
            return Response(str(error), status=409, mimetype="text/plain")
        if not dataset:
            return Response("当前配置没有人工标注可导出", status=404, mimetype="text/plain")
        return Response(
            encode(dataset),
            mimetype="application/json",
            headers={"Content-Disposition": 'attachment; filename="reviewed.json"'},
        )

    @app.route("/post/<snapshot_id>/annotation-draft", methods=["GET", "POST"])
    @app.route("/collection/<job_id>/post/<snapshot_id>/annotation-draft", methods=["GET", "POST"])
    @app.get("/annotation-draft")
    @app.get("/collection/<job_id>/annotation-draft")
    def annotation_draft(snapshot_id=None, job_id=None):
        from analysis_agent.evaluation import export_annotation_draft, validate_dataset

        agent, _ = ctx.review_scope(job_id)
        selected = [snapshot_id] if snapshot_id else request.args.getlist("post")
        if not selected:
            return "请至少选择一个帖子。", 400
        dataset = export_annotation_draft(agent, selected)
        if not dataset:
            abort(404)
        if snapshot_id and (request.method == "POST" or request.args.get("format") == "form"):
            entry = dataset[0]
            token = session.get("csrf") or secrets.token_hex(32)
            session["csrf"] = token
            message = ""
            form = request.form
            if request.method == "POST":
                if not secrets.compare_digest(form.get("csrf", ""), token):
                    abort(403)
                if "configuration" in form and form["configuration"] != agent.configuration:
                    return "评价配置已更新，请重新打开独立标注页并核对当前标准。", 409
                direction = form.get("direction", "")
                comments = []
                for index, comment in enumerate(entry["comments"]):
                    if form.get(f"include:{index}") != "1":
                        continue
                    selected_direction = form.get(f"direction:{index}") or direction
                    spec = agent.review_directions.get(selected_direction, {})
                    tags = {
                        tag: form[f"tag:{index}:{selected_direction}:{tag}"]
                        for tag in spec.get("tags", {})
                        if form.get(f"tag:{index}:{selected_direction}:{tag}")
                    }
                    if any(
                        form.get(f"tag:{index}:{key}:{tag}")
                        for key, other in agent.directions.items()
                        if key != selected_direction
                        for tag in other["tags"]
                    ):
                        message = f"第 {index + 1} 条评论填写了其他方向的标签，请清空后重试。"
                        break
                    label = {"tags": tags, "has_comparison": "是" if form.get(f"comparison:{index}") == "1" else "否"}
                    target = form.get(f"target:{index}", "").strip()
                    comments.append(
                        {
                            **comment,
                            "direction": selected_direction,
                            "label": label,
                            **({"target": target} if target else {}),
                        }
                    )
                targets = [name.strip() for name in form.get("targets", "").splitlines() if name.strip()]
                if not message:
                    try:
                        dataset = validate_dataset(
                            agent,
                            [
                                {
                                    **entry,
                                    "annotation_configuration": agent.configuration,
                                    "direction": direction,
                                    "comments": comments,
                                    **({"targets": targets} if targets else {}),
                                }
                            ],
                        )
                    except ValueError as error:
                        message = str(error)
                    else:
                        if form.get("action") == "evaluate":
                            return app.view_functions["evaluation"](job_id, annotation_dataset=dataset)
                        return Response(
                            encode(dataset),
                            mimetype="application/json",
                            headers={"Content-Disposition": 'attachment; filename="annotated.json"'},
                        )
            return render_template(
                "annotation.html",
                entry=entry,
                directions=agent.review_directions,
                objective=agent.objective,
                configuration=agent.configuration,
                sentiments=SENTIMENTS,
                csrf=token,
                form=form,
                message=message,
            ), 400 if message else 200
        return Response(
            encode(dataset),
            mimetype="application/json",
            headers={"Content-Disposition": 'attachment; filename="annotation-draft.json"'},
        )

    @app.route("/review/<review_id>", methods=["GET", "POST"])
    @app.route("/collection/<job_id>/review/<review_id>", methods=["GET", "POST"])
    def review(review_id, job_id=None):
        agent, _ = ctx.review_scope(job_id)
        if not any(review["id"] == review_id for _, _, rows in current_posts(agent) for _, review, _ in rows):
            abort(404)
        record = agent.store.get(review_id)
        if record is None:
            abort(404)
        message = ""
        status = 200
        if request.method == "POST":
            if not secrets.compare_digest(request.form.get("csrf", ""), session.get("csrf", "-")):
                abort(403)
            try:
                revision = int(request.form["revision"])
                if request.form.get("action") == "retry":
                    agent.retry_feedback(review_id, revision)
                elif request.form.get("action") == "refresh_memory_vector":
                    agent.refresh_memory_vector(review_id, revision)
                elif request.form.get("action") in {"disable_memory", "enable_memory"}:
                    correction = record["correction"]
                    if not correction or correction["schema"] != agent.schemas.get(correction["direction"]):
                        raise ValueError("该纠偏样例与当前配置不兼容")
                    agent.store.set_memory_enabled(review_id, revision, request.form["action"] == "enable_memory")
                else:
                    direction = request.form["direction"]
                    spec = agent.review_directions.get(direction)
                    if spec is None:
                        raise ValueError("请选择评价方向")
                    tags = {tag: request.form[f"tag:{tag}"] for tag in spec["tags"] if request.form.get(f"tag:{tag}")}
                    agent.review(
                        review_id,
                        revision,
                        direction,
                        {
                            "tags": tags,
                            "has_comparison": request.form.get("has_comparison", "否"),
                        },
                        request.form.get("note", "")[:2000],
                        target=request.form.get("target"),
                        learn_note=request.form.get("learn_note") == "1",
                    )
                return redirect(ctx.scoped_url("review", review_id=review_id), code=303)
            except Exception as error:
                refreshed = agent.store.get(review_id)
                if (
                    refreshed
                    and refreshed["correction"]
                    and refreshed["correction"]["learn"]
                    and not refreshed["diagnosis"]
                ):
                    message = "人工结论已保存，诊断或向量更新待重试。"
                    import logging

                    logging.getLogger(__name__).warning("纠偏诊断待重试: %s", type(error).__name__)
                else:
                    message = "提交未完成。请检查选择或刷新页面后重试。"
                record = refreshed or record
                status = 409

        correction = record["correction"]
        if correction and correction["schema"] != agent.schemas.get(correction["direction"]):
            record = {**record, "correction": None, "diagnosis": None}
            correction = None
        original = correction["direction"] if correction else record["direction"]
        selected = request.args.get("direction") or original
        if selected not in agent.review_directions:
            selected = ""
        label = (
            (correction["label"] if correction else record["prediction"])
            if selected == original
            else {
                "tags": {},
                "has_comparison": "否",
            }
        )
        model_target = record["target"] if record["target"] is not None else record["data"]["context"]["target"]
        target = (correction or {}).get("target", model_target)
        token = session.get("csrf")
        if not token:
            token = session["csrf"] = secrets.token_hex(32)
        return render_template(
            "review.html",
            record=record,
            directions=agent.review_directions,
            selected=selected,
            label=label,
            target=target,
            model_target=model_target,
            sentiments=SENTIMENTS,
            csrf=token,
            message=message,
            vector_version=agent.embed.version,
        ), status
