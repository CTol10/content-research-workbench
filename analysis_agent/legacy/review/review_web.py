"""Legacy Flask review UI factory retained for explicit CLI review flows.

The primary workbench UI lives in ``frontend/`` and talks to ``workbench.api``.
"""

import secrets
import subprocess

from flask import Flask

from analysis_agent.legacy.review.review_collection import register_collection_routes
from analysis_agent.legacy.review.review_context import ReviewContext
from analysis_agent.legacy.review.review_evaluation import register_evaluation_routes
from analysis_agent.legacy.review.review_pages import register_page_routes
from analysis_agent.legacy.review.review_project import register_project_routes
from analysis_agent.project import supported_url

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
