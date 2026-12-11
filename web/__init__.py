"""Flask dashboard — application factory.

Routes are split by concern into blueprints:

    routes_posts    — feed, project list, approve/cancel/republish, media
    routes_video    — manual/career posts, video generation + SSE progress
    routes_publish  — social publishing + SSE progress
    routes_footage  — footage DB review queue
    routes_tts      — standalone Gemini TTS tool

All business logic lives in ``services/``; the routes only validate input and
shape JSON responses.
"""
from __future__ import annotations

import logging
import os

from flask import Flask, jsonify

import config
import database as db
from services import tasks
from settings import settings

logger = logging.getLogger(__name__)

STATIC_DIR = os.path.join(config.BASE_DIR, "static")

# Worker modules whose INFO logs are mirrored into the task SSE stream.
_DETAIL_LOGGERS = (
    "video",
    "instagram_publisher",
    "youtube_publisher", "github_uploader", "thumbnail_generator",
    "vk_publisher", "threads_publisher",
    "footage_db", "planner", "fighter_facts",
    "services.video_jobs", "services.publish",
)


def create_app() -> Flask:
    app = Flask(__name__, static_folder=STATIC_DIR, static_url_path="")
    app.config["MAX_CONTENT_LENGTH"] = settings.dashboard.max_upload_mb * 1024 * 1024

    @app.errorhandler(413)
    def _too_large(_exc):
        return jsonify({
            "error": f"Upload too large (limit {settings.dashboard.max_upload_mb} MB)",
        }), 413

    # Schema + one-time data migrations live in database.init_db() so every entry
    # point (main.py, webapp.py, redownload_active.py) sees the same schema.
    db.init_db()
    tasks.startup_cleanup()
    tasks.install_log_bridge(_DETAIL_LOGGERS)

    from web import routes_footage, routes_posts, routes_publish, routes_tts, routes_video

    app.register_blueprint(routes_posts.bp)
    app.register_blueprint(routes_video.bp)
    app.register_blueprint(routes_publish.bp)
    app.register_blueprint(routes_footage.bp)
    app.register_blueprint(routes_tts.bp)

    @app.after_request
    def _ngrok_headers(response):
        response.headers["ngrok-skip-browser-warning"] = "1"
        return response

    @app.route("/")
    def index():
        return app.send_static_file("index.html")

    return app
