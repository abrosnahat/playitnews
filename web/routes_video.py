"""Video generation API: manual / career posts, generate-video, SSE progress."""
from __future__ import annotations

import logging
import os
import re
import shutil
from datetime import datetime

from flask import Blueprint, jsonify, request

import config
import database as db
import fighter_facts
from config import IMAGES_DIR, VIDEOS_DIR
from services import tasks, video_jobs
from services.common import run_async
from web._util import error, load_post, sse_response

bp = Blueprint("video", __name__)
logger = logging.getLogger(__name__)

KIND = "video"
LANGS = ("en", "ru", "both")

# Manual post: allowed uploaded video / image extensions
_ALLOWED_VIDEO_EXT = {".mp4", ".mov", ".mkv", ".webm", ".m4v", ".avi"}
_ALLOWED_IMAGE_EXT = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp"}


def _is_probable_youtube_url(url: str) -> bool:
    return bool(re.match(r"^https?://(www\.)?(youtube\.com|youtu\.be)/", url.strip(), re.I))


def _start(post_id: int, lang: str, **job_kwargs):
    """Start the video job; 409 if one is already running for the post."""
    try:
        tasks.start(post_id, KIND, lambda h: video_jobs.run(h, lang, **job_kwargs),
                    params={"lang": lang, **{k: v for k, v in job_kwargs.items() if v}})
    except tasks.TaskBusy:
        return error("Video generation already in progress for this post", 409)
    return None


def _save_upload(file, folder: str, allowed: set[str], label: str, suffix: str = ""):
    """Store an uploaded file under a temp name. Returns (path, error_response)."""
    ext = os.path.splitext(file.filename)[1].lower()
    if ext not in allowed:
        return None, error(f"Unsupported {label} type '{ext}'. Allowed: {', '.join(sorted(allowed))}")
    path = os.path.join(folder, f"manual_upload_{int(datetime.now().timestamp())}{suffix}{ext}")
    try:
        file.save(path)
    except Exception as exc:
        logger.exception("Manual post: failed to save uploaded %s", label)
        return None, error(f"Failed to save {label}: {exc}", 500)
    return path, None


def _rename_media(post_id: int, kind: str, src: str, dest: str) -> None:
    try:
        shutil.move(src, dest)
        db.remove_media_path(post_id, kind, src)
        db.add_media_path(post_id, kind, dest)
    except OSError:
        pass  # keep temp name on failure


def _remove_all(paths) -> None:
    for p in paths:
        if p and os.path.exists(p):
            try:
                os.remove(p)
            except OSError:
                pass


@bp.route("/api/posts/manual", methods=["POST"])
def api_create_manual_post():
    """Create a post from pasted article text + optional video, then generate a Short.

    Accepts multipart/form-data:
      - title    (str, required)
      - body     (str, required) — article text; used directly as the video script source
      - lang     ('en' | 'ru' | 'both', default 'both')
      - youtube_url (str, optional) — a YouTube link to use as the clip source
      - video    (file, optional) — an uploaded video file to use as the clip source
      - images   (file(s), optional) — one or more uploaded pictures to include in the video

    If neither youtube_url nor an uploaded file is provided, the generator falls
    back to searching YouTube based on the article title/text.
    """
    title = (request.form.get("title") or "").strip()
    body = (request.form.get("body") or "").strip()
    lang = request.form.get("lang", "both")
    youtube_url = (request.form.get("youtube_url") or "").strip()

    if not title:
        return error("Title is required")
    if not body:
        return error("Article text is required")
    if lang not in LANGS:
        return error("lang must be 'en', 'ru', or 'both'")
    if youtube_url and not _is_probable_youtube_url(youtube_url):
        return error("youtube_url must be a youtube.com or youtu.be link")

    os.makedirs(VIDEOS_DIR, exist_ok=True)
    os.makedirs(IMAGES_DIR, exist_ok=True)

    uploaded_path = None
    file = request.files.get("video")
    if file and file.filename:
        uploaded_path, err = _save_upload(file, VIDEOS_DIR, _ALLOWED_VIDEO_EXT, "video")
        if err:
            return err

    uploaded_image_paths: list[str] = []
    for idx, img in enumerate(f for f in request.files.getlist("images") if f and f.filename):
        path, err = _save_upload(img, IMAGES_DIR, _ALLOWED_IMAGE_EXT, "image", suffix=f"_{idx}")
        if err:
            _remove_all([uploaded_path, *uploaded_image_paths])
            return err
        uploaded_image_paths.append(path)

    # The pasted body is stored as post_text (and ru_post_text) so the script
    # generator turns it into the narration directly — no Telegram post is made.
    try:
        post_id = db.create_scheduled_post(
            article_url="",
            article_title=title[:300],
            post_text=body,
            image_paths=uploaded_image_paths,
            scheduled_at=datetime.now(),
            video_paths=[uploaded_path] if uploaded_path else [],
            ru_post_text=body,
        )
    except Exception as exc:
        logger.exception("Manual post: DB insert failed")
        _remove_all([uploaded_path, *uploaded_image_paths])
        return error(f"Failed to create post: {exc}", 500)

    # Rename uploads to include the post id (clean, predictable names).
    if uploaded_path and os.path.exists(uploaded_path):
        ext = os.path.splitext(uploaded_path)[1].lower()
        _rename_media(post_id, "video", uploaded_path, os.path.join(VIDEOS_DIR, f"manual_{post_id}{ext}"))
    for i, img_path in enumerate(uploaded_image_paths):
        if os.path.exists(img_path):
            ext = os.path.splitext(img_path)[1].lower()
            _rename_media(post_id, "image", img_path, os.path.join(IMAGES_DIR, f"manual_{post_id}_{i}{ext}"))

    include_images = bool(request.form.get("include_images")) or bool(uploaded_image_paths)
    err = _start(post_id, lang, include_images=include_images,
                 youtube_url=youtube_url if not uploaded_path else None)
    if err:
        return err
    return jsonify({"success": True, "post_id": post_id, "message": "Manual post created — generating video"})


@bp.route("/api/posts/career", methods=["POST"])
def api_create_career_post():
    """"<Fighter> — Career So Far": verified facts (UFC.com + Wikipedia) → post → Short.

    JSON body: {fighter: str, lang: 'en'|'ru'|'both' (default 'both'), refresh: bool}.
    """
    body = request.get_json(silent=True) or {}
    name = re.sub(r"\s+", " ", str(body.get("fighter") or "")).strip()
    lang = body.get("lang", "both")
    if not re.fullmatch(r"[A-Za-z][A-Za-z .'\-]{2,59}", name):
        return error("fighter must be a Latin full name, e.g. 'Islam Makhachev'")
    if lang not in LANGS:
        return error("lang must be 'en', 'ru', or 'both'")

    langs = ["en", "ru"] if lang == "both" else [lang]
    refresh = bool(body.get("refresh", False))
    try:
        data = run_async(fighter_facts.get_facts_multi(name, langs, limit=6, refresh=refresh))
    except Exception as exc:
        logger.exception("Career post: fact collection failed")
        return error(f"Failed to collect facts: {exc}", 500)

    texts = {lg: fighter_facts.format_for_prompt(d, tags=False) for lg, d in data.items()}
    n_facts = min(len(d["facts"]) for d in data.values())
    if n_facts < 3:
        return error(f"Not enough verified facts for '{name}' ({n_facts}) — check the name or sources", 422)

    primary = texts.get("en") or texts["ru"]
    title_lang = "ru" if "ru" in data else "en"
    title = run_async(fighter_facts.make_title(name, data[title_lang]["facts"], title_lang))
    try:
        post_id = db.create_scheduled_post(
            article_url="",
            article_title=title[:300],
            post_text=primary,
            image_paths=[],
            scheduled_at=datetime.now(),
            ru_post_text=texts.get("ru") or primary,
            project=config.DEFAULT_PROJECT,
        )
    except Exception as exc:
        logger.exception("Career post: DB insert failed")
        return error(f"Failed to create post: {exc}", 500)

    err = _start(post_id, lang, intro=f"Career So Far: {n_facts} verified facts for {name}")
    if err:
        return err
    return jsonify({"success": True, "post_id": post_id, "facts": n_facts})


@bp.route("/api/posts/<int:post_id>/generate-video", methods=["POST"])
def api_generate_video(post_id: int):
    body = request.get_json(silent=True) or {}
    lang = body.get("lang", "both")
    if lang not in LANGS:
        return error("lang must be 'en', 'ru', or 'both'")
    _, err = load_post(post_id)
    if err:
        return err
    err = _start(
        post_id, lang,
        include_images=bool(body.get("include_images", False)),
        add_cta=bool(body.get("add_cta", False)),
        yt_query=(body.get("yt_query") or "").strip() or None,
    )
    if err:
        return err
    return jsonify({"success": True, "message": "Video generation started"})


@bp.route("/api/posts/<int:post_id>/task-status")
def api_task_status(post_id: int):
    """Saved log entries and whether the video task is still running."""
    return jsonify(tasks.status(post_id, KIND))


@bp.route("/api/posts/<int:post_id>/reset-yt-skip", methods=["POST"])
def api_reset_yt_skip(post_id: int):
    db.reset_yt_skip(post_id)
    return jsonify({"success": True})


@bp.route("/api/posts/<int:post_id>/cancel-video", methods=["POST"])
def api_cancel_video(post_id: int):
    """Request cancellation of an in-progress video generation task."""
    tasks.cancel(post_id, KIND)
    return jsonify({"success": True})


@bp.route("/api/posts/<int:post_id>/reset-task", methods=["POST"])
def api_reset_task(post_id: int):
    """Force-clear a stuck video generation task."""
    tasks.reset(post_id, KIND)
    return jsonify({"success": True})


@bp.route("/api/posts/<int:post_id>/video-stream")
def api_video_stream(post_id: int):
    """SSE endpoint — streams video generation progress to the browser."""
    after = request.args.get("after", 0, type=int)
    return sse_response(tasks.stream(post_id, KIND, after=after, heartbeat=30))
