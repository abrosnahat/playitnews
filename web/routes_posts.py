"""Posts API: feed, project list, approve / cancel / republish, media files."""
from __future__ import annotations

import logging
import mimetypes
import os

import aiohttp
from flask import Blueprint, Response, abort, jsonify, request, send_file

import config
import database as db
import redownload_active
from services import posts as posts_svc
from services import telegram as tg
from services.common import inside_project, run_async
from web._util import error, load_post

bp = Blueprint("posts", __name__)
logger = logging.getLogger(__name__)


@bp.route("/api/posts")
def api_posts():
    status = request.args.get("status", "active")
    project = request.args.get("project", "all")
    page = max(1, request.args.get("page", 1, type=int))
    per_page = min(100, max(1, request.args.get("per_page", 20, type=int)))
    result, total = posts_svc.list_feed(status, project, page, per_page)
    return jsonify({
        "posts": result,
        "total": total,
        "page": page,
        "per_page": per_page,
        "pages": max(1, -(-total // per_page)),  # ceil division
    })


@bp.route("/api/projects")
def api_projects():
    """List configured projects (from projects.json) for the dashboard tabs.

    Each project reports its platform keys + labels so the frontend can render
    per-project tabs and only show the publish buttons that apply.
    """
    out = []
    for name in config.project_names():
        proj = config.get_project(name)
        platforms = proj.get("platforms") or {}
        out.append({
            "name": name,
            "title": proj.get("title", name),
            "source": proj.get("source"),
            "platforms": {
                key: {
                    "label": (cfg or {}).get("label", key),
                    "footer": (cfg or {}).get("footer", ""),
                }
                for key, cfg in platforms.items()
            },
            "required_platforms": sorted(config.required_platforms(name)),
        })
    return jsonify({"projects": out, "default": config.DEFAULT_PROJECT})


@bp.route("/api/posts/<int:post_id>")
def api_post(post_id: int):
    post = db.get_scheduled_post(post_id)
    if not post:
        abort(404)
    return jsonify(posts_svc.with_media_state(post))


# ---------------------------------------------------------------------------
# approve / cancel / done
# ---------------------------------------------------------------------------

@bp.route("/api/posts/<int:post_id>/approve", methods=["POST"])
def api_approve(post_id: int):
    post, err = load_post(post_id)
    if err:
        return err
    if post["status"] != "pending":
        return error(f"Post is already '{post['status']}'")
    try:
        run_async(tg.publish_post(post_id))
        updated = db.get_scheduled_post(post_id)
        return jsonify({"success": True, "status": updated["status"]})
    except Exception as exc:
        logger.exception("Telegram publish failed for post #%d", post_id)
        return error(str(exc), 500)


@bp.route("/api/posts/<int:post_id>/cancel", methods=["POST"])
def api_cancel(post_id: int):
    post, err = load_post(post_id)
    if err:
        return err
    if post["status"] not in ("pending", "approved"):
        return error(f"Cannot cancel post with status '{post['status']}'")
    db.update_post_status(post_id, "cancelled")
    posts_svc.delete_post_files(post_id, post, reason="cancelled")
    return jsonify({"success": True, "status": "cancelled"})


@bp.route("/api/posts/<int:post_id>/mark-done", methods=["POST"])
def api_mark_done(post_id: int):
    """Mark a sent post as fully published so it leaves the active feed."""
    post, err = load_post(post_id)
    if err:
        return err
    posts_svc.mark_all_published(post_id, post)
    return jsonify({"success": True})


def _republish(post_id: int, lang: str):
    post, err = load_post(post_id)
    if err:
        return err
    if post["status"] != "sent":
        return error(f"Post status is '{post['status']}', expected 'sent'")
    text_key = "ru_post_text" if lang == "ru" else "post_text"
    if not post.get(text_key):
        return error(f"No {text_key} for this post")
    try:
        run_async(tg.republish_post(post_id, lang))
        return jsonify({"success": True})
    except Exception as exc:
        logger.exception("Republish %s failed for post #%d", lang.upper(), post_id)
        return error(str(exc), 500)


@bp.route("/api/posts/<int:post_id>/republish-ru", methods=["POST"])
def api_republish_ru(post_id: int):
    """Re-send ru_post_text to the project's Telegram RU channel."""
    return _republish(post_id, "ru")


@bp.route("/api/posts/<int:post_id>/republish-en", methods=["POST"])
def api_republish_en(post_id: int):
    """Re-send post_text to the project's Telegram EN channel."""
    return _republish(post_id, "en")


# ---------------------------------------------------------------------------
# media
# ---------------------------------------------------------------------------

@bp.route("/api/posts/<int:post_id>/redownload-media", methods=["POST"])
def api_redownload_media(post_id: int):
    """Re-scrape the article and re-download its images + videos."""
    post, err = load_post(post_id)
    if err:
        return err

    async def _do() -> tuple[int, int]:
        async with aiohttp.ClientSession() as session:
            return await redownload_active._redownload_one(session, post, dry=False)

    try:
        imgs, vids = run_async(_do())
        return jsonify({"success": True, "images": imgs, "videos": vids})
    except Exception as exc:
        logger.exception("Re-download failed for post #%d", post_id)
        return error(str(exc), 500)


@bp.route("/api/posts/<int:post_id>/media", methods=["DELETE"])
def api_delete_media(post_id: int):
    """Manually remove one image or video attached to a post.

    Body JSON: {"kind": "image"|"video", "path": "<absolute or repo-relative path>"}
    """
    body = request.get_json(silent=True) or {}
    kind = body.get("kind")
    path = body.get("path") or ""
    if kind not in ("image", "video") or not path:
        return error("Expected JSON {kind: 'image'|'video', path: str}")
    post, err = load_post(post_id)
    if err:
        return err
    # Security: only delete files inside the project directory.
    full = inside_project(path)
    if full is None:
        return error("Refusing to delete file outside project", 403)
    removed, file_deleted = posts_svc.delete_media(post_id, kind, full, path)
    if not removed and not file_deleted:
        return error("Media not found for this post", 404)
    updated = posts_svc.with_media_state(db.get_scheduled_post(post_id))
    return jsonify({
        "success": True,
        "image_paths": updated["image_paths"],
        "video_paths": updated["video_paths"],
    })


@bp.route("/api/media")
def api_media():
    """Serve a local media file (with HTTP Range support for video seeking)."""
    path = request.args.get("path", "")
    # Security: only serve files within the project directory
    full = inside_project(path) if path else None
    if full is None:
        abort(403)
    if not os.path.isfile(full):
        abort(404)

    mime = mimetypes.guess_type(full)[0] or "application/octet-stream"
    file_size = os.path.getsize(full)
    range_header = request.headers.get("Range")

    if range_header:
        try:
            byte_range = range_header.replace("bytes=", "").strip()
            start_str, _, end_str = byte_range.partition("-")
            start = int(start_str) if start_str else 0
            end = int(end_str) if end_str else file_size - 1
        except ValueError:
            abort(400)
        end = min(end, file_size - 1)
        if start < 0 or start > end:
            resp = Response(status=416)
            resp.headers["Content-Range"] = f"bytes */{file_size}"
            return resp
        length = end - start + 1
        with open(full, "rb") as f:
            f.seek(start)
            data = f.read(length)
        resp = Response(data, 206, mimetype=mime, direct_passthrough=True)
        resp.headers["Content-Range"] = f"bytes {start}-{end}/{file_size}"
        resp.headers["Accept-Ranges"] = "bytes"
        resp.headers["Content-Length"] = str(length)
        return resp

    resp = send_file(full, mimetype=mime)
    resp.headers["Accept-Ranges"] = "bytes"
    resp.headers["Content-Length"] = str(file_size)
    return resp
