"""Footage DB review API ("check indexed clips, fix wrong tags")."""
from __future__ import annotations

import logging

from flask import Blueprint, jsonify, request

from services import footage_review as review
from web._util import error

bp = Blueprint("footage", __name__)
logger = logging.getLogger(__name__)


@bp.route("/api/footage/review")
def api_footage_review():
    import footage_db as fdb
    snap = review.snapshot()
    q = (request.args.get("q") or "").strip().lower()
    only_flagged = request.args.get("flagged") == "1"
    page = max(1, request.args.get("page", 1, type=int))
    per_page = min(50, max(1, request.args.get("per_page", 12, type=int)))
    items = snap["records"]
    if only_flagged:
        items = [r for r in items if r["needs_review"]]
    if q:
        items = [
            r for r in items
            if q in " ".join([r["title"], r["description"], r["event"], r["id"],
                              *r["fighter"], *r["action"]]).lower()
        ]
    total = len(items)
    start = (page - 1) * per_page
    return jsonify({
        "items": items[start:start + per_page],
        "total": total,
        "pages": max(1, -(-total // per_page)),
        "page": page,
        "pending": len(snap["records"]),
        "flagged": sum(1 for r in snap["records"] if r["needs_review"]),
        "reviewed": snap["reviewed"],
        "all": snap["total"],
        "fighters": snap["fighters"],
        "actions": list(fdb.STANDARD_ACTIONS),
    })


@bp.route("/api/footage/<video_id>/review", methods=["POST"])
def api_footage_mark(video_id):
    """Mark a clip as checked. If the submitted tags differ from the stored
    ones they are applied first (file moved, embedding recomputed)."""
    data = request.get_json(silent=True) or {}
    try:
        found, changed = review.mark(video_id, data)
    except TimeoutError as e:
        return error(str(e), 503)
    except Exception as e:
        logger.exception("footage review failed for %s", video_id)
        return error(str(e), 500)
    if not found:
        return error("clip not found", 404)
    return jsonify({"ok": True, "changed": changed})


@bp.route("/api/footage/<video_id>/trim", methods=["POST"])
def api_footage_trim(video_id):
    data = request.get_json(silent=True) or {}
    try:
        start = float(data.get("start"))
        end = float(data.get("end"))
    except (TypeError, ValueError):
        return error("start and end (seconds) are required")
    try:
        duration = review.trim(video_id, start, end)
    except ValueError as e:
        return error(str(e))
    except TimeoutError as e:
        return error(str(e), 503)
    except Exception as e:
        logger.exception("footage trim failed for %s", video_id)
        return error(str(e), 500)
    if duration is None:
        return error("clip not found", 404)
    return jsonify({"ok": True, "duration": duration})


@bp.route("/api/footage/<video_id>", methods=["DELETE"])
def api_footage_delete(video_id):
    try:
        ok = review.delete(video_id)
    except TimeoutError as e:
        return error(str(e), 503)
    except Exception as e:
        logger.exception("footage delete failed for %s", video_id)
        return error(str(e), 500)
    if not ok:
        return error("clip not found", 404)
    return jsonify({"ok": True})
