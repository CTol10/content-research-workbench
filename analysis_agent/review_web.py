"""Flask review web application factory.

Route handlers live in focused modules (``review_collection``, ``review_pages``,
``review_evaluation`` and ``review_project``); shared state is held by
:class:`analysis_agent.review_context.ReviewContext`.
"""

import secrets
import subprocess

from flask import Flask

from analysis_agent.project import supported_url
from analysis_agent.review_collection import register_collection_routes
from analysis_agent.review_context import ReviewContext
from analysis_agent.review_evaluation import register_evaluation_routes
from analysis_agent.review_pages import register_page_routes
from analysis_agent.review_project import register_project_routes

__all__ = ["create_app"]


def create_app(agent, active_project=None, *, start_process=subprocess.Popen):
    app = Flask(__name__)
    app.secret_key = secrets.token_bytes(32)
    app.config.update(
        TRUSTED_HOSTS=["127.0.0.1", "localhost"], SESSION_COOKIE_SAMESITE="Strict", MAX_CONTENT_LENGTH=64 * 1024
    )
    context = ReviewContext(agent, active_project, start_process=start_process)

    @app.context_processor
    def review_navigation():
        return {"scoped_url": context.scoped_url, "supported_url": supported_url}

    register_collection_routes(app, context)
    register_page_routes(app, context)
    register_evaluation_routes(app, context)
    register_project_routes(app, context)
    return app
