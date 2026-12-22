"""Collection job routes for the review web application."""

import json
import secrets
from hashlib import sha256

from flask import Response, abort, redirect, render_template, request, send_file, session, url_for

from analysis_agent.legacy.review.review_context import ReviewContext
from analysis_agent.project import load_project
from analysis_agent.settings import SENTIMENTS, encode


def register_collection_routes(app, ctx: ReviewContext):
    @app.route("/collection/<job_id>", methods=["GET", "POST"])
    def collection(job_id):
        job_dir = ctx.job_directory(job_id)
        project_path = job_dir / "project.json"
        token = session.get("csrf") or secrets.token_hex(32)
        session["csrf"] = token
        watch = request.args.get("watch") == "1"
        if request.method == "POST":
            if not secrets.compare_digest(request.form.get("csrf", ""), token):
                abort(403)
            try:
                if request.form.get("action") == "discard_candidate":
                    with ctx.collection_lock:
                        ctx.ensure_worker_idle()
                        candidate_path = job_dir / "candidate.json"
                        if candidate_path.is_file():
                            (job_dir / "result.json").unlink(missing_ok=True)
                            candidate_path.unlink()
                elif request.form.get("action") in {"login_continue", "login_cancel"}:
                    with ctx.collection_lock:
                        window = job_dir / "login-window.json"
                        if not window.is_file() or not ctx.collection_locked(job_dir / "worker.sqlite"):
                            raise ValueError("登录窗口已关闭，请重新打开登录浏览器。")
                        expected = json.loads(window.read_text(encoding="utf-8"))["token"]
                        if not secrets.compare_digest(request.form.get("login_token", ""), expected):
                            raise ValueError("登录窗口已更新，请使用当前窗口。")
                        signal = job_dir / "login-continue"
                        if not signal.exists():
                            temporary = signal.with_suffix(".tmp")
                            temporary.write_text(
                                "cancel" if request.form["action"] == "login_cancel" else "continue", encoding="utf-8"
                            )
                            temporary.replace(signal)
                else:
                    action = request.form.get("action")
                    ctx.start_collection(
                        job_dir,
                        resume=True,
                        process_video=json.loads((job_dir / "options.json").read_text(encoding="utf-8"))[
                            "process_video"
                        ],
                        retry=True,
                        reanalyze=action == "reanalyze",
                        login_action={"login_open": "open", "login_skip": "skip"}.get(action),
                    )
            except (ValueError, OSError) as error:
                return str(error), 409
            if watch:
                return "", 204
            return redirect(url_for("collection", job_id=job_id), code=303)
        process = ctx.jobs.get(job_id)
        running = process is not None and process.poll() is None
        if process is None and (job_dir / "worker.sqlite").is_file():
            running = ctx.collection_locked(job_dir / "worker.sqlite")
        etag = None
        if watch:
            tracked = (
                "project.json",
                "result.json",
                "progress.json",
                "options.json",
                "candidate.json",
                "login-request.json",
                "login-window.json",
                "login-continue",
                "analysis.sqlite",
            )
            stamps = []
            for name in tracked:
                try:
                    stamps.append((job_dir / name).stat().st_mtime_ns)
                except FileNotFoundError:
                    stamps.append(None)
            etag = sha256(encode([running, stamps, token]).encode("utf-8")).hexdigest()
            if request.if_none_match.contains(etag):
                response = Response(status=304)
                response.set_etag(etag)
                return response
        result_path = job_dir / "result.json"
        result = None
        progress_path = job_dir / "progress.json"
        progress = (
            json.loads(progress_path.read_text(encoding="utf-8")) if running and progress_path.is_file() else None
        )
        if not running and result_path.is_file() and (process is None or process.returncode == 0):
            result = json.loads(result_path.read_text(encoding="utf-8"))
        login_path = job_dir / "login-request.json"
        login_request = (result or {}).get("login")
        if not login_request:
            try:
                login_request = json.loads(login_path.read_text(encoding="utf-8"))
            except FileNotFoundError:
                login_request = None
        login_window = job_dir / "login-window.json"
        try:
            login_token = json.loads(login_window.read_text(encoding="utf-8"))["token"] if running else None
        except FileNotFoundError:
            login_token = None
        project = load_project(project_path)
        candidate_path = job_dir / "candidate.json"
        pending_candidate = candidate_path.is_file()
        options_path = job_dir / "options.json"
        operation = (
            json.loads(options_path.read_text(encoding="utf-8")).get("operation") if options_path.is_file() else None
        )
        reanalyzing = operation == "reanalyze"
        summary = None
        if not running and (job_dir / "analysis.sqlite").is_file():
            from analysis_agent.report import build_report

            job_agent, project = ctx.review_scope(job_id)
            summary = build_report(job_agent)
            if request.args.get("format") == "json":
                return Response(
                    encode(summary),
                    mimetype="application/json",
                    headers={"Content-Disposition": 'attachment; filename="analysis-report.json"'},
                )
        report_history = sorted(
            (job_dir / "report_history").glob("*.json"), key=lambda path: path.stat().st_mtime, reverse=True
        )
        archived_projects = set()
        for path in report_history:
            with path.open("rb") as stream:
                if stream.read(11) == b'{"project":':
                    archived_projects.add(path.stem)
        html = render_template(
            "collection.html",
            job_id=job_id,
            project=project,
            running=running,
            result=result,
            summary=summary,
            csrf=token,
            pending_candidate=pending_candidate,
            report_history=report_history,
            archived_projects=archived_projects,
            excel_files=ctx.collection_excel_files(job_dir),
            analysis_available=(job_dir / "analysis.sqlite").is_file(),
            reanalyzing=reanalyzing,
            importing=operation == "import_posts",
            progress=progress,
            login_request=login_request,
            login_token=login_token,
            login_submitted=running and (job_dir / "login-continue").is_file(),
        )
        if not watch:
            return html
        response = Response(html)
        response.set_etag(etag)
        response.cache_control.private = True
        response.cache_control.no_cache = True
        return response

    @app.get("/collection/<job_id>/excel/<filename>")
    def collection_excel(job_id, filename):
        for path in ctx.collection_excel_files(ctx.job_directory(job_id)):
            if path.name == filename:
                return send_file(path.resolve(), as_attachment=True)
        abort(404)

    @app.get("/collection/<job_id>/report-history/<version>")
    def historical_report(job_id, version):
        archived = ctx.read_archive(ctx.job_directory(job_id), version)
        if request.args.get("format") == "project":
            if "project" not in archived:
                abort(404)
            result = archived["project"]
            filename = "project"
        else:
            result = archived.get("report", archived)
            filename = "analysis-report"
        return Response(
            encode(result),
            mimetype="application/json",
            headers={"Content-Disposition": f'attachment; filename="{filename}-{version[:12]}.json"'},
        )

    @app.get("/collection/<job_id>/results")
    def collection_results(job_id):
        from analysis_agent.report import build_report

        job_agent, _ = ctx.review_scope(job_id)
        result = build_report(job_agent)
        return render_template(
            "report.html",
            report=result,
            sentiments=SENTIMENTS,
            collection_job=job_id,
            excel_files=ctx.collection_excel_files(ctx.job_directory(job_id)),
        )
