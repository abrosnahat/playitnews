"""Shared bits for the route modules."""
from __future__ import annotations

from flask import Response, jsonify

import database as db


def error(message: str, status: int = 400):
    return jsonify({"error": message}), status


def load_post(post_id: int):
    """``(post, None)`` or ``(None, error_response)``."""
    post = db.get_scheduled_post(post_id)
    if not post:
        return None, error("Post not found", 404)
    return post, None


def sse_response(generator) -> Response:
    return Response(
        generator,
        mimetype="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
