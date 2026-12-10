"""Social publishing API (Instagram / YouTube / VK / Threads) + SSE progress."""
from __future__ import annotations

import logging

from flask import Blueprint, jsonify, request

from services import publish as publish_svc
from services import tasks
from web._util import error, load_post, sse_response

bp = Blueprint("publish", __name__)
logger = logging.getLogger(__name__)

KIND = publish_svc.TASK_KIND


@bp.route("/api/posts/<int:post_id>/publish/<platform>", methods=["POST"])
def api_publish(post_id: int, platform: str):
    if platform not in publish_svc.VALID_PLATFORMS:
        return error(f"Unknown platform '{platform}'")
    post, err = load_post(post_id)
    if err:
        return err
    try:
        publish_svc.start_task(post_id, platform, post)
    except tasks.TaskBusy as exc:
        return error(str(exc), 409)
    return jsonify({"success": True})


@bp.route("/api/posts/<int:post_id>/publish-stream")
def api_publish_stream(post_id: int):
    """SSE endpoint for publish progress."""
    after = request.args.get("after", 0, type=int)
    return sse_response(tasks.stream(post_id, KIND, after=after, heartbeat=60,
                                     idle_label="No active publish"))


@bp.route("/api/posts/<int:post_id>/publish-status")
def api_publish_status(post_id: int):
    """Saved publish-log entries and whether a publish task is running."""
    return jsonify(tasks.status(post_id, KIND))
