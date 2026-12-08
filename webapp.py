"""
Local web dashboard for PlayItNews post management.
Run:  python webapp.py
Open: http://localhost:5000
"""
import asyncio
import glob
import json
import logging
import os
import queue
import re
import shutil
import tempfile
import threading
from datetime import datetime
from typing import Optional

from flask import Flask, Response, abort, jsonify, request, send_file
import mimetypes

import aiohttp

import database as db
import ai_adapter
import video_generator
import redownload_active
import thumbnail_generator
import instagram_publisher
import instagram_carousel_publisher
import carousel_builder
import youtube_publisher
import vk_publisher
import threads_publisher
import fighter_facts
import config
from config import (
    TELEGRAM_BOT_TOKEN,
    TELEGRAM_CHANNEL_ID,
    TELEGRAM_SECOND_CHANNEL_ID,
    TELEGRAM_LOCAL_API_URL,
    TELEGRAM_LOCAL_API_FILE_URL,
    TELEGRAM_LOCAL_MODE,
    TG_MAX_BYTES,
    INSTAGRAM_USER_ID_RU,
    INSTAGRAM_ACCESS_TOKEN_RU,
    THREADS_USER_ID_RU,
    THREADS_ACCESS_TOKEN_RU,
    VIDEOS_DIR,
    IMAGES_DIR,
    required_platforms as project_required_platforms,
    project_names,
    DEFAULT_PROJECT,
    platform_credentials,
)

app = Flask(__name__, static_folder="static", static_url_path="")
logger = logging.getLogger(__name__)
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-5s  %(name)-12s  %(message)s",
    datefmt="%d.%m %H:%M:%S",
    handlers=[
        logging.StreamHandler(),
        logging.FileHandler("playitnews.log", encoding="utf-8"),
    ],
)
logging.getLogger("werkzeug").setLevel(logging.ERROR)

# DB migration: add published_platforms column if missing
try:
    with db.get_conn() as _conn:
        _conn.execute("ALTER TABLE scheduled_posts ADD COLUMN published_platforms TEXT DEFAULT '[]'")
except Exception:
    pass  # column already exists

# One-time migration: posts that were already fully published before VK became
# a required platform (>= 4 platforms) get 'vk' backfilled so the old backlog
# doesn't flood the active feed now that VK is required for completion.
try:
    with db.get_conn() as _conn:
        _conn.execute("CREATE TABLE IF NOT EXISTS app_migrations (name TEXT PRIMARY KEY)")
        _done = _conn.execute(
            "SELECT 1 FROM app_migrations WHERE name = 'vk_backfill_v1'"
        ).fetchone()
        if not _done:
            _rows = _conn.execute(
                """SELECT id, published_platforms FROM scheduled_posts
                   WHERE json_array_length(COALESCE(published_platforms, '[]')) >= 4"""
            ).fetchall()
            for _r in _rows:
                _plats = json.loads(_r[1] or "[]")
                if "vk" not in _plats:
                    _plats.append("vk")
                    _conn.execute(
                        "UPDATE scheduled_posts SET published_platforms = ? WHERE id = ?",
                        (json.dumps(_plats), _r[0]),
                    )
            _conn.execute("INSERT INTO app_migrations (name) VALUES ('vk_backfill_v1')")
except Exception:
    logging.getLogger(__name__).exception("VK backfill migration failed")

# One-time migration: the active feed now checks that EVERY required platform
# is published (not just a count). Posts that were complete under the old rule
# but only lack 'threads-ru' (added as required later) get it backfilled so the
# old backlog doesn't flood the feed.
try:
    with db.get_conn() as _conn:
        _done = _conn.execute(
            "SELECT 1 FROM app_migrations WHERE name = 'threads_ru_backfill_v1'"
        ).fetchone()
        if not _done:
            for _r in _conn.execute(
                "SELECT id, project, published_platforms FROM scheduled_posts "
                "WHERE status = 'sent' AND id <= 12347"
            ).fetchall():
                _plats = json.loads(_r[2] or "[]")
                _missing = (project_required_platforms(_r[1] or DEFAULT_PROJECT)
                            or {"instagram", "instagram-ru", "youtube", "youtube-ru", "vk"}) - set(_plats)
                if _missing == {"threads-ru"}:
                    _plats.append("threads-ru")
                    _conn.execute(
                        "UPDATE scheduled_posts SET published_platforms = ? WHERE id = ?",
                        (json.dumps(_plats), _r[0]),
                    )
            _conn.execute("INSERT INTO app_migrations (name) VALUES ('threads_ru_backfill_v1')")
except Exception:
    logging.getLogger(__name__).exception("threads-ru backfill migration failed")

@app.after_request
def _ngrok_headers(response):
    response.headers["ngrok-skip-browser-warning"] = "1"
    return response

# ---------------------------------------------------------------------------
# In-memory task state: post_id -> Queue of SSE event dicts (None = sentinel)
# ---------------------------------------------------------------------------
_task_queues: dict[int, queue.Queue] = {}
_task_logs:   dict[int, list] = {}  # post_id -> [{type, message}, ...]
_cancel_flags: set = set()  # post_ids requested to cancel
_yt_queries:  dict[int, str]  = {}  # post_id -> custom YT search query override
_pub_queues:  dict[int, queue.Queue] = {}  # post_id -> publish progress queue
_pub_logs:    dict[int, list] = {}  # post_id -> publish log entries
_tasks_lock = threading.Lock()

YT_SKIP_STEP = 1


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _run_async(coro):
    """Run an async coroutine synchronously in a fresh event loop."""
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


def _make_bot():
    """Create a Telegram Bot with timeouts large enough for media uploads.

    PTB has TWO write timeouts:
    - `write_timeout` — for plain API calls (default ~5s).
    - `media_write_timeout` — used by upload methods (send_photo / send_video /
      send_media_group). Default is 20s, which is too short for multipart
      uploads of photos+videos and is the actual cause of the
      `httpx.WriteTimeout` we kept seeing on send_media_group.
    Both are bumped here so a single multipart upload can finish even on a slow
    uplink.
    """
    from telegram import Bot
    from telegram.request import HTTPXRequest
    import certifi
    request = HTTPXRequest(
        httpx_kwargs={"verify": certifi.where()},
        connect_timeout=30,
        read_timeout=600,
        write_timeout=600,
        media_write_timeout=600,
        pool_timeout=60,
    )
    bot_kwargs = {"token": TELEGRAM_BOT_TOKEN, "request": request}
    if TELEGRAM_LOCAL_MODE:
        bot_kwargs["base_url"] = f"{TELEGRAM_LOCAL_API_URL}/bot"
        bot_kwargs["base_file_url"] = f"{TELEGRAM_LOCAL_API_FILE_URL}/bot"
        bot_kwargs["local_mode"] = True
    return Bot(**bot_kwargs)


def _clean_text(text: str) -> str:
    """Strip Telegram HTML and Markdown formatting for plain-text captions."""
    text = re.sub(r'<[^>]+>', '', text)
    text = re.sub(r'[*_`~]', '', text)
    text = re.sub(r'\[([^\]]+)\]\([^)]+\)', r'\1', text)  # [text](url) → text
    return text.strip()


# Telegram upload size cap: 50 MB on cloud Bot API, 2000 MB on local Bot API server.
# Imported from config (auto-derived from TELEGRAM_LOCAL_API_URL).

# Video codecs that play reliably in Telegram clients (iOS, Android, web).
# AV1, VP9, HEVC etc. often produce a black screen with audio only on iOS/web.
_TG_SAFE_VIDEO_CODECS = {"h264", "avc1"}


def _probe_video_codec(path: str) -> str:
    """Return the video codec name (e.g. 'h264', 'av1', 'vp9'), or '' on failure."""
    import subprocess as _sp, json as _json
    try:
        r = _sp.run(
            ["ffprobe", "-v", "quiet", "-select_streams", "v:0",
             "-show_entries", "stream=codec_name", "-of", "json", path],
            capture_output=True, text=True, timeout=10,
        )
        s = _json.loads(r.stdout).get("streams", [{}])[0]
        return (s.get("codec_name") or "").lower()
    except Exception:
        return ""


def _transcode_to_h264(src: str, max_mb: int = 45) -> str:
    """Re-encode video to H.264 / yuv420p / AAC so Telegram plays it back correctly.

    Targets ~`max_mb` MB so the result also fits Telegram's 50 MB limit.
    Returns the path to the new file, or the original path if ffmpeg fails.
    """
    import subprocess as _sp, json as _json
    r = _sp.run(
        ["ffprobe", "-v", "quiet", "-show_entries", "format=duration",
         "-of", "json", src],
        capture_output=True, text=True, timeout=15,
    )
    try:
        duration = float(_json.loads(r.stdout).get("format", {}).get("duration", 0) or 0)
    except Exception:
        duration = 0
    audio_kbps = 128
    if duration > 0:
        total_kbits = max_mb * 8 * 1024
        video_kbps = max(400, int(total_kbits / duration) - audio_kbps)
    else:
        video_kbps = 2500
    out = src.rsplit(".", 1)[0] + "_tg.mp4"
    cmd = [
        "ffmpeg", "-y", "-i", src,
        "-c:v", "libx264", "-preset", "medium",
        "-pix_fmt", "yuv420p",   # required for broadest Telegram client compatibility
        "-profile:v", "high", "-level", "4.0",
        "-b:v", f"{video_kbps}k",
        "-maxrate", f"{int(video_kbps * 1.5)}k",
        "-bufsize", f"{video_kbps * 3}k",
        "-c:a", "aac", "-b:a", f"{audio_kbps}k",
        "-movflags", "+faststart",
        out,
    ]
    result = _sp.run(cmd, capture_output=True, timeout=600)
    if result.returncode == 0 and os.path.exists(out) and os.path.getsize(out) < TG_MAX_BYTES:
        logger.info("Transcoded %s → %s (%.1fMB)", src, out, os.path.getsize(out) / 1024 / 1024)
        return out
    logger.warning("Transcode failed for %s, returncode=%s stderr=%s",
                   src, result.returncode,
                   result.stderr[-500:].decode(errors="ignore") if result.stderr else "")
    return src


def _compress_for_tg(src: str) -> str:
    """Backward-compat alias: H.264 transcode that also targets the 50 MB cap."""
    return _transcode_to_h264(src, max_mb=45)


def _prepare_videos_for_tg(raw_paths: list, post_id: int | None = None) -> list:
    """Return videos ready for Telegram: must be H.264 and ≤50 MB.

    - Anything not H.264 (AV1, VP9, HEVC, ...) is transcoded — Telegram clients
      otherwise play audio with a black screen.
    - Anything still over 50 MB after transcode/compression is dropped.
    - The cached `*_tg.mp4` next to the source is reused on subsequent calls.
    """
    out = []
    for vp in raw_paths:
        if not os.path.exists(vp):
            continue
        cached = vp.rsplit(".", 1)[0] + "_tg.mp4"
        if os.path.exists(cached) and os.path.getsize(cached) <= TG_MAX_BYTES:
            logger.info("Post #%s: using cached Telegram-ready video %s", post_id, cached)
            out.append(cached)
            continue
        codec = _probe_video_codec(vp)
        size_mb = os.path.getsize(vp) / 1024 / 1024
        needs_transcode = codec not in _TG_SAFE_VIDEO_CODECS
        too_large = os.path.getsize(vp) > TG_MAX_BYTES
        if needs_transcode or too_large:
            reason = []
            if needs_transcode:
                reason.append(f"codec={codec or 'unknown'}")
            if too_large:
                reason.append(f"size={size_mb:.1f}MB")
            logger.info("Post #%s: transcoding %s to H.264 (%s)", post_id, vp, ", ".join(reason))
            vp = _transcode_to_h264(vp, max_mb=45)
        if os.path.exists(vp) and os.path.getsize(vp) <= TG_MAX_BYTES:
            out.append(vp)
        else:
            logger.warning("Post #%s: skipping video %s — could not prepare for Telegram", post_id, vp)
    return out


def _probe_video_dims(path: str):
    """Return (width, height) of a video using ffprobe, or (None, None) on failure."""
    try:
        import subprocess as _sp, json as _json
        r = _sp.run(
            ["ffprobe", "-v", "quiet", "-select_streams", "v:0",
             "-show_entries", "stream=width,height", "-of", "json", path],
            capture_output=True, text=True, timeout=10,
        )
        s = _json.loads(r.stdout).get("streams", [{}])[0]
        return s.get("width"), s.get("height")
    except Exception:
        return None, None


def _push_pub(post_id: int, message: str, type_: str = "progress") -> None:
    """Push a publish-progress SSE event."""
    event = {"type": type_, "message": message}
    with _tasks_lock:
        q = _pub_queues.get(post_id)
        _pub_logs.setdefault(post_id, []).append(event)
    if q is not None:
        q.put(event)


def _push(post_id: int, message: str, type_: str = "progress") -> None:
    """Push an SSE event into the post's active queue (if any listener) and persist to log."""
    event = {"type": type_, "message": message}
    with _tasks_lock:
        q = _task_queues.get(post_id)
        _task_logs.setdefault(post_id, []).append(event)
    if q is not None:
        q.put(event)


class _SSEDetailLogHandler(logging.Handler):
    """Forward fine-grained log records from worker modules to the SSE stream.

    A video-generation task runs in a thread named ``vidgen-<post_id>`` and a
    social-publish task in ``publish-<post_id>``. While such a thread is active,
    every INFO record emitted by the heavy worker modules (video assembly,
    whisper timing, Instagram/YouTube/CDN upload) is mirrored
    to the matching progress queue as a ``detail`` event so the dashboard can
    show every sub-step in real time.
    """

    def emit(self, record: logging.LogRecord) -> None:
        tname = threading.current_thread().name
        try:
            message = record.getMessage()
        except Exception:
            return
        if tname.startswith("vidgen-"):
            try:
                post_id = int(tname.split("-", 1)[1])
            except (ValueError, IndexError):
                return
            with _tasks_lock:
                if post_id not in _task_queues:
                    return
            _push(post_id, message, "detail")
        elif tname.startswith("publish-"):
            try:
                post_id = int(tname.split("-", 1)[1])
            except (ValueError, IndexError):
                return
            with _tasks_lock:
                if post_id not in _pub_queues:
                    return
            _push_pub(post_id, message, "detail")


# Attach the detail bridge to the worker module loggers (they still propagate to
# the root handlers for stdout / file logging).
_detail_handler = _SSEDetailLogHandler()
_detail_handler.setLevel(logging.INFO)
for _logger_name in (
    "video_generator",
    "instagram_publisher", "instagram_carousel_publisher",
    "youtube_publisher", "github_uploader", "thumbnail_generator",
    "carousel_builder", "vk_publisher", "threads_publisher",
    "footage_db", "planner", "fighter_facts",
):
    logging.getLogger(_logger_name).addHandler(_detail_handler)

# ---------------------------------------------------------------------------
# Routes: pages
# ---------------------------------------------------------------------------

@app.route("/")
def index():
    return app.send_static_file("index.html")


# ---------------------------------------------------------------------------
# Routes: posts API
# ---------------------------------------------------------------------------

@app.route("/api/posts")
def api_posts():
    status   = request.args.get("status", "active")
    project  = request.args.get("project", "all")
    page     = max(1, int(request.args.get("page", 1)))
    per_page = min(100, max(1, int(request.args.get("per_page", 20))))
    offset   = (page - 1) * per_page

    # Project scoping: when a specific project is requested, filter by it and
    # use that project's required-platform count as the "fully published"
    # threshold for the active feed (gaming = 5, ufc = 3, …).
    proj_clause = ""
    proj_params: list = []
    if project and project != "all":
        proj_clause = " AND project = ?"
        proj_params = [project]

    # A post is "complete" only when EVERY platform required by its project is
    # in published_platforms (a count check would hide posts that have e.g.
    # threads-ru but are missing a failed instagram-ru).
    complete_parts: list[str] = []
    complete_params: list = []
    _known = project_names()
    for _name in ([project] if project and project != "all" else _known):
        _req = sorted(project_required_platforms(_name) or _REQUIRED_VIDEO_PLATFORMS)
        _conds = " AND ".join(
            "EXISTS (SELECT 1 FROM json_each(COALESCE(published_platforms, '[]')) WHERE value = ?)"
            for _ in _req
        )
        if _name == DEFAULT_PROJECT and project == "all":
            # Posts with an empty / legacy project (e.g. old 'gaming') use the
            # default project's requirements.
            _match = (
                "(project = ? OR project IS NULL OR project = '' OR project NOT IN ("
                + ",".join("?" for _ in _known) + "))"
            )
            complete_params += [_name, *_known]
        else:
            _match = "project = ?"
            complete_params.append(_name)
        complete_parts.append(f"({_match} AND {_conds})")
        complete_params += _req
    complete_sql = "(" + " OR ".join(complete_parts) + ")" if complete_parts else "0"

    with db.get_conn() as conn:
        if status == "all":
            total = conn.execute(
                f"SELECT COUNT(*) FROM scheduled_posts WHERE 1=1{proj_clause}",
                tuple(proj_params),
            ).fetchone()[0]
            rows  = conn.execute(
                f"SELECT * FROM scheduled_posts WHERE 1=1{proj_clause} "
                "ORDER BY id ASC LIMIT ? OFFSET ?",
                (*proj_params, per_page, offset),
            ).fetchall()
        elif status == "active":
            # pending always shown; sent only until all required platforms are published
            active_where = (
                f"(status = 'pending' OR (status = 'sent' AND NOT {complete_sql}))"
                f"{proj_clause}"
            )
            total = conn.execute(
                f"SELECT COUNT(*) FROM scheduled_posts WHERE {active_where}",
                (*complete_params, *proj_params),
            ).fetchone()[0]
            rows  = conn.execute(
                f"SELECT * FROM scheduled_posts WHERE {active_where} "
                "ORDER BY id ASC LIMIT ? OFFSET ?",
                (*complete_params, *proj_params, per_page, offset),
            ).fetchall()
        else:
            total = conn.execute(
                f"SELECT COUNT(*) FROM scheduled_posts WHERE status = ?{proj_clause}",
                (status, *proj_params),
            ).fetchone()[0]
            rows  = conn.execute(
                f"SELECT * FROM scheduled_posts WHERE status = ?{proj_clause} "
                "ORDER BY id ASC LIMIT ? OFFSET ?",
                (status, *proj_params, per_page, offset),
            ).fetchall()

    result = []
    for row in rows:
        d = dict(row)
        d["image_paths"] = json.loads(d.get("image_paths") or "[]")
        d["video_paths"] = json.loads(d.get("video_paths") or "[]")
        d["image_paths"] = [p for p in d["image_paths"] if os.path.exists(p)]
        d["video_paths"] = [p for p in d["video_paths"] if os.path.exists(p)]
        en_vid = d.get("generated_video_path")
        ru_vid = d.get("generated_video_path_ru")
        d["en_video_exists"] = bool(en_vid and os.path.exists(en_vid))
        d["ru_video_exists"] = bool(ru_vid and os.path.exists(ru_vid))
        # Carousel slides (per language)
        car_en = json.loads(d.get("carousel_paths_en") or "[]")
        car_ru = json.loads(d.get("carousel_paths_ru") or "[]")
        d["carousel_paths_en"] = [p for p in car_en if os.path.exists(p)]
        d["carousel_paths_ru"] = [p for p in car_ru if os.path.exists(p)]
        d["published_platforms"] = json.loads(d.get("published_platforms") or "[]")
        result.append(d)

    return jsonify({
        "posts":    result,
        "total":    total,
        "page":     page,
        "per_page": per_page,
        "pages":    max(1, -(-total // per_page)),  # ceil division
    })


@app.route("/api/projects")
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
            "name":     name,
            "title":    proj.get("title", name),
            "source":   proj.get("source"),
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


@app.route("/api/posts/<int:post_id>")
def api_post(post_id: int):
    post = db.get_scheduled_post(post_id)
    if not post:
        abort(404)
    post["generated_video_path"] = db.get_generated_video_path(post_id)
    post["generated_video_path_ru"] = db.get_generated_video_path_ru(post_id)
    post["image_paths"] = [p for p in post.get("image_paths", []) if os.path.exists(p)]
    post["video_paths"] = [p for p in post.get("video_paths", []) if os.path.exists(p)]
    en_vid = post.get("generated_video_path")
    ru_vid = post.get("generated_video_path_ru")
    post["en_video_exists"] = bool(en_vid and os.path.exists(en_vid))
    post["ru_video_exists"] = bool(ru_vid and os.path.exists(ru_vid))
    post["carousel_paths_en"] = [p for p in post.get("carousel_paths_en", []) if os.path.exists(p)]
    post["carousel_paths_ru"] = [p for p in post.get("carousel_paths_ru", []) if os.path.exists(p)]
    return jsonify(post)


# ---------------------------------------------------------------------------
# Routes: approve / cancel
# ---------------------------------------------------------------------------

@app.route("/api/posts/<int:post_id>/approve", methods=["POST"])
def api_approve(post_id: int):
    post = db.get_scheduled_post(post_id)
    if not post:
        return jsonify({"error": "Post not found"}), 404
    if post["status"] != "pending":
        return jsonify({"error": f"Post is already '{post['status']}'"}), 400
    try:
        _run_async(_do_publish_telegram(post_id))
        updated = db.get_scheduled_post(post_id)
        return jsonify({"success": True, "status": updated["status"]})
    except Exception as exc:
        logger.exception("Telegram publish failed for post #%d", post_id)
        return jsonify({"error": str(exc)}), 500


async def _send_post_to_channel(bot, chat_id: str, caption: str, footer: str,
                                images: list, videos: list, post_id: int | None = None) -> None:
    """Send a single post (caption + optional images/videos) to a Telegram channel
    as ONE Telegram message (text, photo, video, or media group).

    To avoid httpx WriteTimeout from streaming large files, all media bytes are
    pre-read into memory and re-uploaded as a single multipart request per attempt.
    The send is retried up to MAX_RETRIES times on TimedOut/NetworkError.
    """
    import asyncio
    from io import BytesIO
    from telegram import InputMediaPhoto, InputMediaVideo
    from telegram.error import TimedOut, NetworkError, TelegramError
    from telegram.constants import ParseMode

    def _fit_caption(raw: str) -> str:
        full = raw.rstrip()
        if footer:
            full = full + f"\n\n{footer}"
        if len(full) <= 1024:
            return full
        cut = full[:1024]
        last_nl = cut.rfind("\n")
        return cut[:last_nl].rstrip() if last_nl > 512 else cut.rstrip()

    full_caption_html = _fit_caption(caption)
    full_caption_plain = _fit_caption(_clean_text(caption))
    use_html = True

    # Pre-read everything into memory so each retry can rebuild the multipart
    # body without re-streaming from disk (which is what trips WriteTimeout).
    image_blobs: list[tuple[str, bytes]] = []
    for p in images:
        with open(p, "rb") as fh:
            image_blobs.append((p, fh.read()))
    video_blobs: list[tuple[str, bytes, int | None, int | None]] = []
    for p in videos:
        with open(p, "rb") as fh:
            data = fh.read()
        w, h = _probe_video_dims(p)
        video_blobs.append((p, data, w, h))

    MAX_RETRIES = 3

    async def _attempt(active_caption: str, html_mode: bool) -> None:
        parse_mode = ParseMode.HTML if html_mode else None
        if not image_blobs and not video_blobs:
            kwargs = {
                "chat_id": chat_id,
                "text": active_caption,
                "disable_web_page_preview": True,
            }
            if parse_mode:
                kwargs["parse_mode"] = parse_mode
            await bot.send_message(**kwargs)
            return

        total = len(image_blobs) + len(video_blobs)
        if total == 1:
            if image_blobs:
                _, data = image_blobs[0]
                kwargs = {
                    "chat_id": chat_id,
                    "photo": BytesIO(data),
                    "caption": active_caption,
                }
                if parse_mode:
                    kwargs["parse_mode"] = parse_mode
                await bot.send_photo(**kwargs)
            else:
                _, data, w, h = video_blobs[0]
                kwargs = {
                    "chat_id": chat_id,
                    "video": BytesIO(data),
                    "caption": active_caption,
                    "width": w,
                    "height": h,
                    "supports_streaming": True,
                }
                if parse_mode:
                    kwargs["parse_mode"] = parse_mode
                await bot.send_video(**kwargs)
            return

        media = []
        for i, (_, data) in enumerate(image_blobs):
            media.append(InputMediaPhoto(
                media=BytesIO(data),
                caption=active_caption if i == 0 else None,
                parse_mode=parse_mode if i == 0 and parse_mode else None,
            ))
        for j, (_, data, w, h) in enumerate(video_blobs):
            media.append(InputMediaVideo(
                media=BytesIO(data),
                caption=active_caption if not image_blobs and j == 0 else None,
                parse_mode=parse_mode if not image_blobs and j == 0 and parse_mode else None,
                width=w, height=h, supports_streaming=True,
            ))
        await bot.send_media_group(chat_id=chat_id, media=media)

    last_exc: Exception | None = None
    for attempt in range(1, MAX_RETRIES + 1):
        try:
            await _attempt(full_caption_html if use_html else full_caption_plain, use_html)
            return
        except TelegramError as exc:
            if use_html and "can't parse entities" in str(exc).lower():
                use_html = False
                logger.warning(
                    "Post #%s: malformed Telegram HTML for %s, fallback to plain text",
                    post_id, chat_id,
                )
                continue
            raise
        except (TimedOut, NetworkError) as exc:
            last_exc = exc
            logger.warning(
                "Post #%s: Telegram send to %s failed (attempt %d/%d): %s",
                post_id, chat_id, attempt, MAX_RETRIES, exc,
            )
            if attempt < MAX_RETRIES:
                await asyncio.sleep(3 * attempt)
    # Exhausted retries — re-raise the last network error
    assert last_exc is not None
    raise last_exc


async def _do_publish_telegram(post_id: int) -> None:
    from telegram.error import TelegramError

    post = db.get_scheduled_post(post_id)
    if not post:
        raise ValueError(f"Post #{post_id} not found")

    project    = post.get("project") or "gaming"
    text       = post["post_text"]
    ru_text    = post.get("ru_post_text")
    images     = [p for p in post.get("image_paths", [])  if os.path.exists(p)]
    raw_videos = [p for p in post.get("video_paths", []) if os.path.exists(p)]
    videos     = _prepare_videos_for_tg(raw_videos, post_id=post_id)

    # Resolve Telegram channels from the project config. The default gaming
    # project keeps using the proven global env channels; other projects
    # publish strictly to their own configured channels (and skip the step
    # entirely when no channel is configured).
    en_cr = platform_credentials(project, "telegram-en")
    ru_cr = platform_credentials(project, "telegram-ru")
    if project == "gaming":
        en_channel = TELEGRAM_CHANNEL_ID
        ru_channel = TELEGRAM_SECOND_CHANNEL_ID
    else:
        en_channel = en_cr.get("channel") or ""
        ru_channel = ru_cr.get("channel") or ""
    en_footer = en_cr.get("footer") or "@playitgamesnews"
    ru_footer = ru_cr.get("footer") or "@readitgames"

    async with _make_bot() as bot:
        # Main EN channel — skip if this project has no EN channel configured
        if en_channel and text:
            await _send_post_to_channel(
                bot, en_channel, text, en_footer,
                images, videos, post_id=post_id,
            )
        else:
            logger.info(
                "Post #%d: пропуск публикации в Telegram EN (канал не настроен для проекта '%s')",
                post_id, project,
            )
        # Second RU channel — failure here must not poison status of the first one
        if ru_channel and ru_text:
            try:
                await _send_post_to_channel(
                    bot, ru_channel, ru_text, ru_footer,
                    images, videos, post_id=post_id,
                )
            except TelegramError as e:
                logger.error("Second channel publish failed for #%d: %s", post_id, e)
        elif not ru_channel:
            logger.info(
                "Post #%d: пропуск публикации в Telegram RU (канал не настроен для проекта '%s')",
                post_id, project,
            )
        db.update_post_status(post_id, "sent")



# ---------------------------------------------------------------------------
# Post-publish cleanup: once a post is distributed everywhere, drop its files
# ---------------------------------------------------------------------------

# Video platforms that (together with Telegram) mean a post is fully published.
# The concrete set is per-project (see projects.json); this constant is only a
# fallback for the default gaming project when a post has no project set.
_REQUIRED_VIDEO_PLATFORMS = {"instagram", "instagram-ru", "youtube", "youtube-ru", "vk"}


def _published_platforms(post: dict) -> set:
    """Parse the post's `published_platforms` JSON column into a set."""
    raw = post.get("published_platforms")
    if not raw:
        return set()
    try:
        return set(json.loads(raw))
    except Exception:
        return set()


def _maybe_cleanup_post_files(post_id: int) -> None:
    """Delete all working files of a post once it's published everywhere.

    "Everywhere" = sent to Telegram (status == 'sent') AND every video
    platform (Instagram EN/RU, YouTube EN/RU). Removes article images,
    downloaded/article videos, the generated videos (plus their thumbnails)
    and the carousel slides. Idempotent and safe to call multiple times —
    it skips files that are already gone and only acts when the post is
    fully published.
    """
    post = db.get_scheduled_post(post_id)
    if not post:
        return
    if post.get("status") != "sent":
        return
    required = project_required_platforms(post.get("project")) or _REQUIRED_VIDEO_PLATFORMS
    if not required.issubset(_published_platforms(post)):
        return

    _delete_post_files(post_id, post, reason="fully published")


def _delete_post_files(post_id: int, post: dict, reason: str = "") -> None:
    """Remove every working file tied to a post (images, videos, carousels).

    Removes article images, downloaded/article videos, the generated videos
    (plus their thumbnails) and the carousel slides. Idempotent — it skips
    files that are already gone and only touches files inside the project
    directory.
    """
    base = os.path.abspath(os.path.dirname(__file__))

    def _safe_remove(path: str) -> None:
        if not path:
            return
        full = os.path.abspath(path)
        # Security: never touch files outside the project directory.
        if not full.startswith(base + os.sep):
            return
        try:
            if os.path.isfile(full):
                os.remove(full)
                logger.info("Cleanup #%d: removed file %s", post_id, full)
        except OSError as exc:
            logger.warning("Cleanup #%d: could not delete %s: %s", post_id, full, exc)

    def _safe_rmtree(path: str) -> None:
        if not path:
            return
        full = os.path.abspath(path)
        if not full.startswith(base + os.sep):
            return
        if os.path.isdir(full):
            shutil.rmtree(full, ignore_errors=True)
            logger.info("Cleanup #%d: removed dir %s", post_id, full)

    # 1. Article images
    for p in post.get("image_paths", []):
        _safe_remove(p)
    # 2. Article / downloaded videos (yt_*, vk_*, HLS)
    for p in post.get("video_paths", []):
        _safe_remove(p)
    # 3. Generated videos + their thumbnail siblings
    for gen in (post.get("generated_video_path"), post.get("generated_video_path_ru")):
        if gen:
            _safe_remove(gen)
            stem = os.path.splitext(gen)[0]
            _safe_remove(f"{stem}_thumb_en.jpg")
            _safe_remove(f"{stem}_thumb_ru.jpg")
    # 3b. Catch any orphaned renders for this post id
    for extra in glob.glob(os.path.join(VIDEOS_DIR, f"short_{post_id}_*")):
        _safe_remove(extra)
    # 4. Carousel slides (post-scoped directory)
    for lang in ("en", "ru"):
        for p in post.get(f"carousel_paths_{lang}", []):
            _safe_remove(p)
    _safe_rmtree(os.path.join("images", "carousels", f"post_{post_id}"))

    logger.info("Cleanup #%d: %s — working files removed", post_id, reason or "files removed")



@app.route("/api/posts/<int:post_id>/cancel", methods=["POST"])
def api_cancel(post_id: int):
    post = db.get_scheduled_post(post_id)
    if not post:
        return jsonify({"error": "Post not found"}), 404
    if post["status"] not in ("pending", "approved"):
        return jsonify({"error": f"Cannot cancel post with status '{post['status']}'"}), 400
    db.update_post_status(post_id, "cancelled")
    _delete_post_files(post_id, post, reason="cancelled")
    return jsonify({"success": True, "status": "cancelled"})


@app.route("/api/posts/<int:post_id>/mark-done", methods=["POST"])
def api_mark_done(post_id: int):
    """Mark a sent post as fully published (all 4 platforms) so it leaves the active feed."""
    post = db.get_scheduled_post(post_id)
    if not post:
        return jsonify({"error": "Post not found"}), 404
    # Mark every platform required by the post's project (plus the carousels)
    # as published, so the post is complete under the set-based feed filter.
    # Threads is excluded only if the project doesn't require it.
    all_platforms = json.dumps(sorted(
        (project_required_platforms(post.get("project")) or _REQUIRED_VIDEO_PLATFORMS)
        | {"instagram-carousel", "instagram-carousel-ru"}
        | set(_published_platforms(post))
    ))
    with db.get_conn() as conn:
        conn.execute(
            "UPDATE scheduled_posts SET published_platforms = ? WHERE id = ?",
            (all_platforms, post_id),
        )
    _maybe_cleanup_post_files(post_id)
    return jsonify({"success": True})


@app.route("/api/posts/<int:post_id>/republish-ru", methods=["POST"])
def api_republish_ru(post_id: int):
    """Re-send ru_post_text to @readitgames (useful when the second channel failed silently)."""
    post = db.get_scheduled_post(post_id)
    if not post:
        return jsonify({"error": "Post not found"}), 404
    if post["status"] != "sent":
        return jsonify({"error": f"Post status is '{post['status']}', expected 'sent'"}), 400
    ru_text = post.get("ru_post_text")
    if not ru_text:
        return jsonify({"error": "No ru_post_text for this post"}), 400
    try:
        _run_async(_do_republish_ru(post_id))
        return jsonify({"success": True})
    except Exception as exc:
        logger.exception("Republish RU failed for post #%d", post_id)
        return jsonify({"error": str(exc)}), 500


@app.route("/api/posts/<int:post_id>/redownload-media", methods=["POST"])
def api_redownload_media(post_id: int):
    """Re-scrape the article and re-download its images + videos."""
    post = db.get_scheduled_post(post_id)
    if not post:
        return jsonify({"error": "Post not found"}), 404
    try:
        imgs, vids = _run_async(_do_redownload_media(post))
        return jsonify({"success": True, "images": imgs, "videos": vids})
    except Exception as exc:
        logger.exception("Re-download failed for post #%d", post_id)
        return jsonify({"error": str(exc)}), 500


async def _do_redownload_media(post: dict) -> tuple[int, int]:
    async with aiohttp.ClientSession() as session:
        return await redownload_active._redownload_one(session, post, dry=False)


@app.route("/api/posts/<int:post_id>/media", methods=["DELETE"])
def api_delete_media(post_id: int):
    """Manually remove one image or video attached to a post.

    Body JSON: {"kind": "image"|"video", "path": "<absolute or repo-relative path>"}
    Removes the path from the post's media list and deletes the underlying file
    if it lives inside the project directory.
    """
    body = request.get_json(silent=True) or {}
    kind = body.get("kind")
    path = body.get("path") or ""
    if kind not in ("image", "video") or not path:
        return jsonify({"error": "Expected JSON {kind: 'image'|'video', path: str}"}), 400

    post = db.get_scheduled_post(post_id)
    if not post:
        return jsonify({"error": "Post not found"}), 404

    base = os.path.abspath(os.path.dirname(__file__))
    full = os.path.abspath(path)
    # Security: only delete files inside the project directory.
    if not full.startswith(base + os.sep) and full != base:
        return jsonify({"error": "Refusing to delete file outside project"}), 403

    removed = db.remove_media_path(post_id, kind, path)
    file_deleted = False
    if os.path.isfile(full):
        try:
            os.remove(full)
            file_deleted = True
        except OSError as exc:
            logger.warning("Could not delete %s: %s", full, exc)

    if not removed and not file_deleted:
        return jsonify({"error": "Media not found for this post"}), 404

    logger.info("Post #%d: removed %s %s (file_deleted=%s)", post_id, kind, path, file_deleted)
    updated = db.get_scheduled_post(post_id)
    return jsonify({
        "success": True,
        "image_paths": [p for p in updated.get("image_paths", []) if os.path.exists(p)],
        "video_paths": [p for p in updated.get("video_paths", []) if os.path.exists(p)],
    })


@app.route("/api/posts/<int:post_id>/republish-en", methods=["POST"])
def api_republish_en(post_id: int):
    """Re-send post_text to @playitgamesnews (main EN channel)."""
    post = db.get_scheduled_post(post_id)
    if not post:
        return jsonify({"error": "Post not found"}), 404
    if post["status"] != "sent":
        return jsonify({"error": f"Post status is '{post['status']}', expected 'sent'"}), 400
    en_text = post.get("post_text")
    if not en_text:
        return jsonify({"error": "No post_text for this post"}), 400
    try:
        _run_async(_do_republish_en(post_id))
        return jsonify({"success": True})
    except Exception as exc:
        logger.exception("Republish EN failed for post #%d", post_id)
        return jsonify({"error": str(exc)}), 500


async def _do_republish_ru(post_id: int) -> None:
    post = db.get_scheduled_post(post_id)
    project = post.get("project") or "gaming"
    ru_text = post["ru_post_text"]
    images  = [p for p in post.get("image_paths", [])  if os.path.exists(p)]
    raw_videos = [p for p in post.get("video_paths", []) if os.path.exists(p)]
    videos = _prepare_videos_for_tg(raw_videos, post_id=post_id)
    ru_cr = platform_credentials(project, "telegram-ru")
    if project == "gaming":
        ru_channel = TELEGRAM_SECOND_CHANNEL_ID
    else:
        ru_channel = ru_cr.get("channel") or ""
    ru_footer = ru_cr.get("footer") or "@readitgames"
    if not ru_channel:
        raise ValueError(f"No Telegram RU channel configured for project '{project}'")
    async with _make_bot() as bot:
        await _send_post_to_channel(
            bot, ru_channel, ru_text, ru_footer,
            images, videos, post_id=post_id,
        )
    logger.info("Post #%d republished to %s", post_id, ru_channel)


async def _do_republish_en(post_id: int) -> None:
    post = db.get_scheduled_post(post_id)
    project = post.get("project") or "gaming"
    en_text = post["post_text"]
    images  = [p for p in post.get("image_paths", [])  if os.path.exists(p)]
    raw_videos = [p for p in post.get("video_paths", []) if os.path.exists(p)]
    videos = _prepare_videos_for_tg(raw_videos, post_id=post_id)
    en_cr = platform_credentials(project, "telegram-en")
    if project == "gaming":
        en_channel = TELEGRAM_CHANNEL_ID
    else:
        en_channel = en_cr.get("channel") or ""
    en_footer = en_cr.get("footer") or "@playitgamesnews"
    if not en_channel:
        raise ValueError(f"No Telegram EN channel configured for project '{project}'")
    async with _make_bot() as bot:
        await _send_post_to_channel(
            bot, en_channel, en_text, en_footer,
            images, videos, post_id=post_id,
        )
    logger.info("Post #%d republished to %s", post_id, en_channel)


# ---------------------------------------------------------------------------
# Route: serve local media files (images / videos)
# ---------------------------------------------------------------------------

@app.route("/api/media")
def api_media():
    path = request.args.get("path", "")
    base = os.path.abspath(os.path.dirname(__file__))
    full = os.path.abspath(path)
    # Security: only serve files within the project directory
    if not full.startswith(base):
        abort(403)
    if not os.path.isfile(full):
        abort(404)

    mime = mimetypes.guess_type(full)[0] or "application/octet-stream"
    file_size = os.path.getsize(full)
    range_header = request.headers.get("Range")

    if range_header:
        # Parse "bytes=start-end"
        try:
            byte_range = range_header.replace("bytes=", "").strip()
            start_str, _, end_str = byte_range.partition("-")
            start = int(start_str) if start_str else 0
            end   = int(end_str)   if end_str   else file_size - 1
        except ValueError:
            abort(400)
        end = min(end, file_size - 1)
        length = end - start + 1
        with open(full, "rb") as f:
            f.seek(start)
            data = f.read(length)
        resp = Response(data, 206, mimetype=mime, direct_passthrough=True)
        resp.headers["Content-Range"]  = f"bytes {start}-{end}/{file_size}"
        resp.headers["Accept-Ranges"]  = "bytes"
        resp.headers["Content-Length"] = str(length)
        return resp

    resp = send_file(full, mimetype=mime)
    resp.headers["Accept-Ranges"]  = "bytes"
    resp.headers["Content-Length"] = str(file_size)
    return resp


# ---------------------------------------------------------------------------
# Routes: footage DB review ("check indexed clips, fix wrong tags")
# ---------------------------------------------------------------------------

_footage_cache = {"mtime": None, "records": [], "fighters": [], "total": 0, "reviewed": 0}
_footage_cache_lock = threading.Lock()
# Flask is threaded: concurrent load→modify→save cycles on index.json would
# lose updates and interleave writes into a corrupt file, so they are serialized.
_footage_write_lock = threading.Lock()


def _serialized_footage_write(fn):
    import functools

    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        with _footage_write_lock:
            return fn(*args, **kwargs)
    return wrapper

def _footage_snapshot():
    """Lightweight (embedding-free) view of footage_db/index.json, reloaded
    only when the file changes — the index is tens of MB because of embeddings."""
    import footage_db as fdb
    try:
        mtime = os.path.getmtime(fdb.INDEX_PATH)
    except OSError:
        mtime = None
    with _footage_cache_lock:
        if _footage_cache["mtime"] == mtime and mtime is not None:
            return _footage_cache
        records, counts, reviewed = [], {}, 0
        for r in fdb.load_index():
            for f in r.get("fighter", []):
                counts[f] = counts.get(f, 0) + 1
            if r.get("reviewed"):
                reviewed += 1
                continue
            records.append({
                "id": r.get("id", ""),
                "file": r.get("file", ""),
                "title": r.get("title", ""),
                "fighter": r.get("fighter", []),
                "action": r.get("action", []),
                "event": r.get("event", ""),
                "description": r.get("description", ""),
                "duration": r.get("duration", 0),
                "upload_date": r.get("upload_date", ""),
                "needs_review": r.get("needs_review") or [],
                "media_path": fdb.clip_abspath(r),
                "missing": not os.path.exists(fdb.clip_abspath(r)),
            })
        # Подозрительные записи (needs_review) — в начало очереди
        records.sort(key=lambda x: 0 if x["needs_review"] else 1)
        _footage_cache.update(
            mtime=mtime,
            records=records,
            fighters=[n for n, _ in sorted(counts.items(), key=lambda kv: -kv[1])[:300]],
            total=len(records) + reviewed,
            reviewed=reviewed,
        )
        return _footage_cache


def _footage_forget(video_id: str):
    """Drop a handled clip from the cached queue so the list stays consistent
    without re-reading the whole index."""
    with _footage_cache_lock:
        recs = _footage_cache["records"]
        _footage_cache["records"] = [r for r in recs if r["id"] != video_id]
        if len(_footage_cache["records"]) != len(recs):
            _footage_cache["reviewed"] += 1
        try:
            import footage_db as fdb
            _footage_cache["mtime"] = os.path.getmtime(fdb.INDEX_PATH)
        except OSError:
            _footage_cache["mtime"] = None


@app.route("/api/footage/review")
def api_footage_review():
    import footage_db as fdb
    snap = _footage_snapshot()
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


def _clean_list(value):
    if isinstance(value, str):
        value = value.split(",")
    return [str(v).strip() for v in (value or []) if str(v).strip()]


@app.route("/api/footage/<video_id>/review", methods=["POST"])
@_serialized_footage_write
def api_footage_mark(video_id):
    """Mark a clip as checked. If the submitted tags differ from the stored
    ones they are applied first (file moved, embedding recomputed)."""
    import footage_db as fdb
    data = request.get_json(silent=True) or {}
    with _footage_cache_lock:
        record = next((dict(r) for r in _footage_cache["records"] if r["id"] == video_id), None)
    if record is None:
        record = fdb.find_record(video_id)
    if record is None:
        return jsonify({"error": "clip not found"}), 404
    fighter = _clean_list(data.get("fighter"))
    action = [a.lower() for a in _clean_list(data.get("action"))]
    event = str(data.get("event") or "").strip()
    description = str(data.get("description") or "").strip()
    changed = (
        fighter != record.get("fighter", [])
        or action != record.get("action", [])
        or event != (record.get("event") or "")
        or description != (record.get("description") or "")
    )
    try:
        if changed:
            ok = asyncio.run(fdb.relabel_video(
                record["id"], fighter=fighter, action=action, event=event,
                description=description, reviewed=True,
            ))
        else:
            ok = fdb.mark_reviewed(record["id"], True)
    except Exception as e:
        logging.getLogger(__name__).exception("footage review failed for %s", video_id)
        return jsonify({"error": str(e)}), 500
    if not ok:
        return jsonify({"error": "clip not found"}), 404
    _footage_forget(record["id"])
    return jsonify({"ok": True, "changed": changed})


@app.route("/api/footage/<video_id>/trim", methods=["POST"])
@_serialized_footage_write
def api_footage_trim(video_id):
    import footage_db as fdb
    data = request.get_json(silent=True) or {}
    try:
        start = float(data.get("start"))
        end = float(data.get("end"))
    except (TypeError, ValueError):
        return jsonify({"error": "start and end (seconds) are required"}), 400
    record = fdb.find_record(video_id)
    if record is None:
        return jsonify({"error": "clip not found"}), 404
    try:
        duration = fdb.trim_video(record["id"], start, end)
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    except Exception as e:
        logging.getLogger(__name__).exception("footage trim failed for %s", video_id)
        return jsonify({"error": str(e)}), 500
    with _footage_cache_lock:
        for r in _footage_cache["records"]:
            if r["id"] == record["id"]:
                r["duration"] = duration
        try:
            _footage_cache["mtime"] = os.path.getmtime(fdb.INDEX_PATH)
        except OSError:
            _footage_cache["mtime"] = None
    return jsonify({"ok": True, "duration": duration})


@app.route("/api/footage/<video_id>", methods=["DELETE"])
@_serialized_footage_write
def api_footage_delete(video_id):
    import footage_db as fdb
    record = fdb.find_record(video_id)
    if record is None or not fdb.remove_video(record["id"]):
        return jsonify({"error": "clip not found"}), 404
    with _footage_cache_lock:
        _footage_cache["records"] = [r for r in _footage_cache["records"] if r["id"] != record["id"]]
        _footage_cache["total"] = max(0, _footage_cache["total"] - 1)
        try:
            _footage_cache["mtime"] = os.path.getmtime(fdb.INDEX_PATH)
        except OSError:
            _footage_cache["mtime"] = None
    return jsonify({"ok": True})


# ---------------------------------------------------------------------------
# Routes: standalone Gemini TTS tool ("paste text → generate voice")
# ---------------------------------------------------------------------------

@app.route("/api/tts/voices")
def api_tts_voices():
    """List available Gemini TTS voice names + the configured EN/RU defaults."""
    return jsonify({
        "voices": video_generator.GEMINI_VOICE_NAMES,
        "default_en": video_generator.GEMINI_TTS_VOICE_EN,
        "default_ru": video_generator.GEMINI_TTS_VOICE_RU,
    })


@app.route("/api/tts/generate", methods=["POST"])
def api_tts_generate():
    """Synthesize speech from arbitrary pasted text via Gemini TTS."""
    body = request.get_json(silent=True) or {}
    text = (body.get("text") or "").strip()
    if not text:
        return jsonify({"error": "text is required"}), 400
    if len(text) > 5000:
        return jsonify({"error": "text is too long (max 5000 characters)"}), 400

    lang = (body.get("lang") or "en").strip().lower()
    voice = (body.get("voice") or "").strip() or None

    try:
        audio_path = _run_async(
            video_generator.synthesize_gemini_tts_standalone(text, voice=voice, lang=lang)
        )
    except Exception as exc:
        logger.exception("Standalone TTS generation failed")
        return jsonify({"error": str(exc)}), 500

    return jsonify({
        "success": True,
        "audio_path": audio_path,
    })


# ---------------------------------------------------------------------------
# Routes: video generation (background thread + SSE progress)
# ---------------------------------------------------------------------------

# Manual post: allowed uploaded video extensions
_ALLOWED_VIDEO_EXT = {".mp4", ".mov", ".mkv", ".webm", ".m4v", ".avi"}
# Manual post: allowed uploaded image extensions
_ALLOWED_IMAGE_EXT = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp"}


def _is_probable_youtube_url(url: str) -> bool:
    return bool(re.match(r"^https?://(www\.)?(youtube\.com|youtu\.be)/", url.strip(), re.I))


async def _fetch_manual_youtube_video(post_id: int, youtube_url: str) -> str | None:
    """Download a YouTube video for a manual post into VIDEOS_DIR.

    Returns the saved local path, or None on failure.
    """
    workdir = tempfile.mkdtemp(dir=VIDEOS_DIR, prefix=f"manual_{post_id}_")
    try:
        src = await video_generator._download_full_yt_video(
            youtube_url, workdir, is_url=True
        )
        if not src or not os.path.exists(src):
            return None
        ext = os.path.splitext(src)[1] or ".mp4"
        dest = os.path.join(VIDEOS_DIR, f"manual_{post_id}{ext}")
        shutil.move(src, dest)
        return dest
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


@app.route("/api/posts/manual", methods=["POST"])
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
        return jsonify({"error": "Title is required"}), 400
    if not body:
        return jsonify({"error": "Article text is required"}), 400
    if lang not in ("en", "ru", "both"):
        return jsonify({"error": "lang must be 'en', 'ru', or 'both'"}), 400
    if youtube_url and not _is_probable_youtube_url(youtube_url):
        return jsonify({"error": "youtube_url must be a youtube.com or youtu.be link"}), 400

    os.makedirs(VIDEOS_DIR, exist_ok=True)
    os.makedirs(IMAGES_DIR, exist_ok=True)

    # Save an uploaded video file (if any) before creating the post so we know its path.
    uploaded_path: str | None = None
    file = request.files.get("video")
    if file and file.filename:
        ext = os.path.splitext(file.filename)[1].lower()
        if ext not in _ALLOWED_VIDEO_EXT:
            return jsonify({
                "error": f"Unsupported video type '{ext}'. Allowed: {', '.join(sorted(_ALLOWED_VIDEO_EXT))}"
            }), 400
        # Temp name first; renamed to include the post id once we have it.
        tmp_name = f"manual_upload_{int(datetime.now().timestamp())}{ext}"
        uploaded_path = os.path.join(VIDEOS_DIR, tmp_name)
        try:
            file.save(uploaded_path)
        except Exception as exc:
            logger.exception("Manual post: failed to save uploaded video")
            return jsonify({"error": f"Failed to save video: {exc}"}), 500

    # Save any uploaded picture(s) (if any) before creating the post so we know their paths.
    uploaded_image_paths: list[str] = []
    image_files = [f for f in request.files.getlist("images") if f and f.filename]
    for idx, img_file in enumerate(image_files):
        ext = os.path.splitext(img_file.filename)[1].lower()
        if ext not in _ALLOWED_IMAGE_EXT:
            return jsonify({
                "error": f"Unsupported image type '{ext}'. Allowed: {', '.join(sorted(_ALLOWED_IMAGE_EXT))}"
            }), 400
        tmp_name = f"manual_upload_{int(datetime.now().timestamp())}_{idx}{ext}"
        img_path = os.path.join(IMAGES_DIR, tmp_name)
        try:
            img_file.save(img_path)
        except Exception as exc:
            logger.exception("Manual post: failed to save uploaded image")
            return jsonify({"error": f"Failed to save image: {exc}"}), 500
        uploaded_image_paths.append(img_path)

    # Create the post. The pasted body is stored as post_text (and ru_post_text)
    # so the existing script generator turns it into the narration directly —
    # no Telegram-formatted post is produced for manual entries.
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
        if uploaded_path and os.path.exists(uploaded_path):
            try:
                os.remove(uploaded_path)
            except OSError:
                pass
        for img_path in uploaded_image_paths:
            if os.path.exists(img_path):
                try:
                    os.remove(img_path)
                except OSError:
                    pass
        return jsonify({"error": f"Failed to create post: {exc}"}), 500

    # Rename the uploaded file to include the post id (clean, predictable name).
    if uploaded_path and os.path.exists(uploaded_path):
        ext = os.path.splitext(uploaded_path)[1].lower()
        final_path = os.path.join(VIDEOS_DIR, f"manual_{post_id}{ext}")
        try:
            shutil.move(uploaded_path, final_path)
            db.remove_media_path(post_id, "video", uploaded_path)
            db.add_video_path(post_id, final_path)
        except OSError:
            final_path = uploaded_path  # keep temp name on failure

    # Rename the uploaded image(s) to include the post id (clean, predictable names).
    for i, img_path in enumerate(uploaded_image_paths):
        if not os.path.exists(img_path):
            continue
        ext = os.path.splitext(img_path)[1].lower()
        final_img_path = os.path.join(IMAGES_DIR, f"manual_{post_id}_{i}{ext}")
        try:
            shutil.move(img_path, final_img_path)
            db.remove_media_path(post_id, "image", img_path)
            db.add_image_path(post_id, final_img_path)
        except OSError:
            pass

    # Include the article images automatically when a picture was uploaded,
    # in addition to the existing opt-in `include_images` form flag.
    include_images = bool(request.form.get("include_images")) or bool(uploaded_image_paths)

    def _run():
        try:
            # If no uploaded file but a YouTube URL was given, download it first
            # so fetch_gameplay_clips uses it as the source instead of searching.
            if not uploaded_path and youtube_url:
                _push(post_id, f"Downloading source video from YouTube…", "progress")
                dest = _run_async(_fetch_manual_youtube_video(post_id, youtube_url))
                if dest:
                    db.add_video_path(post_id, dest)
                    _push(post_id, "Source video downloaded.", "progress")
                else:
                    _push(post_id, "Could not download YouTube video — falling back to search.", "progress")
            _run_async(_generate_video(post_id, lang, include_images=include_images))
        except Exception as exc:
            _push(post_id, f"Fatal error: {exc}", "error")
        finally:
            with _tasks_lock:
                q_ref = _task_queues.get(post_id)
            if q_ref is not None:
                q_ref.put(None)

    with _tasks_lock:
        _task_queues[post_id] = queue.Queue()
        _task_logs[post_id] = []

    threading.Thread(target=_run, daemon=True, name=f"vidgen-{post_id}").start()
    return jsonify({"success": True, "post_id": post_id, "message": "Manual post created — generating video"})


@app.route("/api/posts/career", methods=["POST"])
def api_create_career_post():
    """"<Fighter> — Career So Far": verified facts (UFC.com + Wikipedia) → post → Short.

    JSON body: {fighter: str, lang: 'en'|'ru'|'both' (default 'both'), refresh: bool}.
    The facts become the post text, so the normal script prompt (which only uses
    facts from the post text) writes a grounded narration.
    """
    body = request.get_json(silent=True) or {}
    name = re.sub(r"\s+", " ", str(body.get("fighter") or "")).strip()
    lang = body.get("lang", "both")
    if not re.fullmatch(r"[A-Za-z][A-Za-z .'\-]{2,59}", name):
        return jsonify({"error": "fighter must be a Latin full name, e.g. 'Islam Makhachev'"}), 400
    if lang not in ("en", "ru", "both"):
        return jsonify({"error": "lang must be 'en', 'ru', or 'both'"}), 400

    langs = ["en", "ru"] if lang == "both" else [lang]
    refresh = bool(body.get("refresh", False))

    async def _collect():
        return await fighter_facts.get_facts_multi(name, langs, limit=6, refresh=refresh)

    try:
        data = _run_async(_collect())
    except Exception as exc:
        logger.exception("Career post: fact collection failed")
        return jsonify({"error": f"Failed to collect facts: {exc}"}), 500

    texts = {lg: fighter_facts.format_for_prompt(d, tags=False) for lg, d in data.items()}
    n_facts = min(len(d["facts"]) for d in data.values())
    if n_facts < 3:
        return jsonify({"error": f"Not enough verified facts for '{name}' ({n_facts}) — check the name or sources"}), 422

    primary = texts.get("en") or texts["ru"]
    title_lang = "ru" if "ru" in data else "en"
    title = _run_async(fighter_facts.make_title(name, data[title_lang]["facts"], title_lang))
    project = config.DEFAULT_PROJECT
    try:
        post_id = db.create_scheduled_post(
            article_url="",
            article_title=title[:300],
            post_text=primary,
            image_paths=[],
            scheduled_at=datetime.now(),
            ru_post_text=texts.get("ru") or primary,
            project=project,
        )
    except Exception as exc:
        logger.exception("Career post: DB insert failed")
        return jsonify({"error": f"Failed to create post: {exc}"}), 500

    def _run():
        try:
            _push(post_id, f"Career So Far: {n_facts} verified facts for {name}", "progress")
            _run_async(_generate_video(post_id, lang))
        except Exception as exc:
            _push(post_id, f"Fatal error: {exc}", "error")
        finally:
            with _tasks_lock:
                q_ref = _task_queues.get(post_id)
            if q_ref is not None:
                q_ref.put(None)

    with _tasks_lock:
        _task_queues[post_id] = queue.Queue()
        _task_logs[post_id] = []

    threading.Thread(target=_run, daemon=True, name=f"vidgen-{post_id}").start()
    return jsonify({"success": True, "post_id": post_id, "facts": n_facts})


@app.route("/api/posts/<int:post_id>/generate-video", methods=["POST"])
def api_generate_video(post_id: int):
    body = request.get_json(silent=True) or {}
    lang = body.get("lang", "both")
    if lang not in ("en", "ru", "both"):
        return jsonify({"error": "lang must be 'en', 'ru', or 'both'"}), 400

    post = db.get_scheduled_post(post_id)
    if not post:
        return jsonify({"error": "Post not found"}), 404

    include_images = bool(body.get("include_images", False))
    add_cta = bool(body.get("add_cta", False))

    # Optional custom YT search query override
    yt_query_override = (body.get("yt_query") or "").strip() or None
    if yt_query_override:
        with _tasks_lock:
            _yt_queries[post_id] = yt_query_override

    with _tasks_lock:
        if post_id in _task_queues:
            # Check if the queue has a sentinel already (task finished but not cleaned up)
            q_existing = _task_queues[post_id]
            # Drain to see if it's stale (has None sentinel or items but no active thread)
            active_threads = {t.name for t in threading.enumerate()}
            if f"vidgen-{post_id}" not in active_threads:
                # Thread is gone — stale queue, remove it
                _task_queues.pop(post_id, None)
            else:
                return jsonify({"error": "Video generation already in progress for this post"}), 409
        q: queue.Queue = queue.Queue()
        _task_queues[post_id] = q
        _task_logs[post_id] = []  # reset log for new task

    def _run():
        try:
            _run_async(_generate_video(post_id, lang, include_images=include_images, add_cta=add_cta))
        except Exception as exc:
            _push(post_id, f"Fatal error: {exc}", "error")
        finally:
            # Put sentinel so SSE generator exits
            with _tasks_lock:
                q_ref = _task_queues.get(post_id)
            if q_ref is not None:
                q_ref.put(None)

    threading.Thread(target=_run, daemon=True, name=f"vidgen-{post_id}").start()
    return jsonify({"success": True, "message": "Video generation started"})


@app.route("/api/posts/<int:post_id>/task-status")
def api_task_status(post_id: int):
    """Return saved log entries and whether task is still running."""
    with _tasks_lock:
        running = post_id in _task_queues
        active_threads = {t.name for t in threading.enumerate()}
        if running and f"vidgen-{post_id}" not in active_threads:
            running = False
            _task_queues.pop(post_id, None)
        logs = list(_task_logs.get(post_id, []))
    return jsonify({"running": running, "logs": logs})


@app.route("/api/posts/<int:post_id>/reset-yt-skip", methods=["POST"])
def api_reset_yt_skip(post_id: int):
    """Reset the YouTube skip counter to 0."""
    with db.get_conn() as conn:
        conn.execute("UPDATE scheduled_posts SET yt_skip_count = 0 WHERE id = ?", (post_id,))
    return jsonify({"success": True})


@app.route("/api/posts/<int:post_id>/cancel-video", methods=["POST"])
def api_cancel_video(post_id: int):
    """Request cancellation of an in-progress video generation task."""
    with _tasks_lock:
        _cancel_flags.add(post_id)
    _push(post_id, "⛔ Cancellation requested…", "progress")
    return jsonify({"success": True})


@app.route("/api/posts/<int:post_id>/reset-task", methods=["POST"])
def api_reset_task(post_id: int):
    """Force-clear a stuck video generation task."""
    with _tasks_lock:
        _task_queues.pop(post_id, None)
    return jsonify({"success": True})


@app.route("/api/posts/<int:post_id>/video-stream")
def api_video_stream(post_id: int):
    """SSE endpoint — streams video generation progress to the browser."""
    with _tasks_lock:
        q = _task_queues.get(post_id)

    if q is None:
        def _empty():
            yield f"data: {json.dumps({'type': 'done', 'message': 'No active task'})}\n\n"
        return Response(_empty(), mimetype="text/event-stream")

    def _generate():
        while True:
            try:
                event = q.get(timeout=30)
            except queue.Empty:
                yield "data: {\"type\":\"heartbeat\"}\n\n"
                continue
            if event is None:
                # Sentinel: task finished — clean up and close
                with _tasks_lock:
                    _task_queues.pop(post_id, None)
                yield f"data: {json.dumps({'type': 'closed'})}\n\n"
                break
            yield f"data: {json.dumps(event)}\n\n"

    return Response(
        _generate(),
        mimetype="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


# ---------------------------------------------------------------------------
# Routes: Instagram CAROUSEL generation (background thread + SSE progress)
# ---------------------------------------------------------------------------

@app.route("/api/posts/<int:post_id>/generate-carousel", methods=["POST"])
def api_generate_carousel(post_id: int):
    """
    Build slide images for an Instagram carousel.

    Body: {"lang": "en" | "ru" | "both"}.
    Runs in a background thread and reuses the existing SSE log channel
    (`/api/posts/<id>/task-status` and `/api/posts/<id>/video-stream`) so
    progress messages appear next to the rest of the post's task log.
    """
    body = request.get_json(silent=True) or {}
    lang = body.get("lang", "both")
    if lang not in ("en", "ru", "both"):
        return jsonify({"error": "lang must be 'en', 'ru', or 'both'"}), 400

    post = db.get_scheduled_post(post_id)
    if not post:
        return jsonify({"error": "Post not found"}), 404

    with _tasks_lock:
        if post_id in _task_queues:
            active_threads = {t.name for t in threading.enumerate()}
            if (f"vidgen-{post_id}" not in active_threads
                    and f"carousel-{post_id}" not in active_threads):
                _task_queues.pop(post_id, None)
            else:
                return jsonify({"error": "A task is already in progress for this post"}), 409
        q: queue.Queue = queue.Queue()
        _task_queues[post_id] = q
        _task_logs[post_id] = []

    def _run():
        try:
            _run_async(_generate_carousel(post_id, lang))
        except Exception as exc:
            _push(post_id, f"Fatal error: {exc}", "error")
        finally:
            with _tasks_lock:
                q_ref = _task_queues.get(post_id)
            if q_ref is not None:
                q_ref.put(None)

    threading.Thread(target=_run, daemon=True, name=f"carousel-{post_id}").start()
    return jsonify({"success": True, "message": "Carousel generation started"})


async def _generate_carousel(post_id: int, lang: str) -> None:
    """Build carousel slide images for a post (lang: 'en' | 'ru' | 'both')."""
    post = db.get_scheduled_post(post_id)
    if not post:
        _push(post_id, "Post not found", "error")
        return

    def progress(msg: str, type_: str = "progress") -> None:
        _push(post_id, msg, type_)
        logger.info("[carousel #%d] %s", post_id, msg)

    targets = ["en", "ru"] if lang == "both" else [lang]
    built: dict[str, list[str]] = {}
    try:
        for tgt in targets:
            progress(f"🇬🇧 Building EN carousel…" if tgt == "en"
                     else "🇷🇺 Building RU carousel…")
            slides = await carousel_builder.build_slides(post, tgt, progress=progress)
            if len(slides) < 2:
                progress(f"❌ {tgt.upper()}: only {len(slides)} slides — need ≥ 2", "error")
                continue
            db.set_carousel_paths(post_id, tgt, slides)
            built[tgt] = slides
            progress(f"✅ {tgt.upper()}: {len(slides)} slides ready")

        progress("Done!", "done")
        _push(post_id, json.dumps({
            "carousel_en": built.get("en", []),
            "carousel_ru": built.get("ru", []),
        }), "carousel_ready")
    except Exception as exc:
        progress(f"Error: {exc}", "error")
        raise


async def _generate_video(post_id: int, lang: str, include_images: bool = False, add_cta: bool = False) -> None:
    """Core video generation logic (mirrors handle_create_video in bot.py)."""
    post = db.get_scheduled_post(post_id)
    if not post:
        _push(post_id, "Post not found", "error")
        return

    def progress(msg: str, type_: str = "progress") -> None:
        _push(post_id, msg, type_)
        logger.info("[vidgen #%d] %s", post_id, msg)

    def check_cancel():
        with _tasks_lock:
            if post_id in _cancel_flags:
                _cancel_flags.discard(post_id)
                return True
        return False

    try:
        do_en = lang in ("en", "both")
        do_ru = lang in ("ru", "both")

        # --- Step 1: Write scripts ---
        progress("Step 1/4: Writing scripts…")
        if check_cancel(): raise InterruptedError("Cancelled")
        en_script: Optional[str] = None
        ru_script: Optional[str] = None

        def _script_invalid(script: str) -> str | None:
            """Return reason string if script is invalid, else None."""
            if not script or len(script.split()) < 20:
                return f"only {len(script.split())} words (need ≥ 20)"
            # Detect mid-word truncation: last char must be sentence-ending punctuation
            last = script.rstrip()[-1:]
            if last not in '.!?…»"\')':
                return f"truncated mid-sentence (ends with '…{script.rstrip()[-25:]}')"
            return None

        if do_en:
            progress("🇬🇧 EN: translating title…")
            en_title = await ai_adapter.translate_title_to_english(post["article_title"])
            progress(f"🇬🇧 EN title: {en_title}")
            progress("🇬🇧 EN: generating script…")
            en_script = await ai_adapter.generate_video_script(
                post_text=post["post_text"], article_title=en_title, lang="en",
                prompt=config.project_ai(post.get("project") or "gaming", "video_script"),
            )
            en_script = re.sub(r'<[^>]+>', '', en_script or '').strip()
            reason = _script_invalid(en_script)
            if reason:
                progress(
                    f"❌ EN script generation failed: {reason}. Aborting video generation.",
                    "error",
                )
                if en_script:
                    progress(f"Raw output:\n───────────────\n{en_script}\n───────────────")
                return
            progress(
                f"🇬🇧 EN script ({len(en_script.split())} words):\n"
                f"───────────────\n{en_script}\n───────────────"
            )

        if do_ru:
            progress("🇷🇺 RU: generating script…")
            ru_script = await ai_adapter.generate_video_script(
                post_text=post.get("ru_post_text") or post["post_text"],
                article_title=post["article_title"],
                lang="ru",
                prompt=config.project_ai(post.get("project") or "gaming", "video_script"),
            )
            ru_script = re.sub(r'<[^>]+>', '', ru_script or '').strip()
            reason = _script_invalid(ru_script)
            if reason:
                progress(
                    f"❌ RU script generation failed: {reason}. Aborting video generation.",
                    "error",
                )
                if ru_script:
                    progress(f"Raw output:\n───────────────\n{ru_script}\n───────────────")
                return
            progress(
                f"🇷🇺 RU script ({len(ru_script.split())} words):\n"
                f"───────────────\n{ru_script}\n───────────────"
            )

        # --- Step 2: Determine search query ---
        progress("Step 2/4: Synthesizing voices…")
        if check_cancel(): raise InterruptedError("Cancelled")
        title = post.get("article_title", "")
        project = post.get("project") or "gaming"
        with _tasks_lock:
            search_query = _yt_queries.pop(post_id, None)
        user_query = bool(search_query)
        if not search_query:
            # Build the YouTube search query using this project's prompt
            # (projects.json → ai.search_query); falls back to game-title
            # extraction when the project has no override.
            search_query = await ai_adapter.extract_search_query(
                title, config.project_ai(project, "search_query")
            )
        if not search_query:
            first_chunk = re.split(r"[:–—|]", title)[0].strip()
            latin_tokens = [t for t in first_chunk.split() if re.match(r"^[A-Za-z0-9'&.]+$", t)]
            search_query = " ".join(latin_tokens).strip() or title[:50]

        # Optional: derive one search query PER entity/subject actually
        # mentioned in the generated script (projects.json → ai.entity_queries),
        # so fetched footage matches what's being said, not just the headline.
        # Skipped when the user pasted a custom query/link for this render.
        # Local FOOTAGE DATABASE: when the project enables it (projects.json →
        # video.footage_db) and the index has clips, footage is scene-matched
        # per language INSIDE create_short_video (planner + footage_db) — the
        # upfront YouTube prefetch and entity-query extraction are skipped.
        use_footage_db = False
        # The article's own video (e.g. embedded VK clip) takes priority over the DB.
        has_article_video = any(os.path.exists(p) for p in (post.get("video_paths") or []))
        if has_article_video:
            progress("Article contains its own video — using it as the footage source.")
        if not has_article_video and (config.get_project(project).get("video") or {}).get("footage_db"):
            try:
                import footage_db as _fdb
                use_footage_db = _fdb.index_size() > 0
            except Exception:
                use_footage_db = False

        entity_queries: list[str] | None = None
        if not user_query and not use_footage_db:
            entity_prompt = config.project_ai(project, "entity_queries")
            if entity_prompt:
                source_script = ru_script if do_ru else en_script
                entity_queries = await ai_adapter.extract_entity_queries(
                    source_script or "", entity_prompt
                )

        # --- Step 3: Fetch gameplay clips ---
        if use_footage_db and not user_query:
            progress("Step 3/4: Using local footage database (scene matching per language)…")
            if check_cancel(): raise InterruptedError("Cancelled")
            yt_skip = 0
            article_videos, yt_clips = [], []
            clips_workdir = tempfile.mkdtemp(dir=config.VIDEOS_DIR, prefix="clips_")
            shared_clips: list[str] | None = None   # → scene matching inside create_short_video
        else:
            if entity_queries:
                progress(f"Step 3/4: Searching YouTube footage for: {', '.join(entity_queries)}…")
            else:
                progress(f"Step 3/4: Searching YouTube for '{search_query}'…")
            if check_cancel(): raise InterruptedError("Cancelled")
            yt_skip = db.increment_yt_skip(post_id, YT_SKIP_STEP) - YT_SKIP_STEP
            article_videos, yt_clips, clips_workdir = await video_generator.fetch_gameplay_clips(
                post=post, search_query=search_query, yt_skip=yt_skip, user_query=user_query,
                search_queries=entity_queries,
            )
            shared_clips = article_videos + yt_clips
            progress(f"Found {len(shared_clips)} video clips. Rendering…")

        # --- Step 4: Render ---
        if check_cancel(): raise InterruptedError("Cancelled")

        # Opening hook card text (same prompt as the thumbnail hook). Best-effort:
        # any failure just means the video renders without the card.
        async def _hook_for(lang_: str, title_: str) -> Optional[str]:
            if video_generator.HOOK_CARD_SEC <= 0 or not title_:
                return None
            try:
                hook = await ai_adapter.generate_thumbnail_hook(
                    title_, lang=lang_, prompt=config.project_ai(project, "thumbnail_hook")
                )
            except Exception as exc:
                logger.warning("hook card text failed (%s): %s", lang_, exc)
                return None
            hook = (hook or "").strip()
            # generate_thumbnail_hook falls back to the raw title — too long for a card.
            if not hook or len(hook) > 40 or len(hook.split()) > 5:
                return None
            if lang_ == "en" and re.search(r"[а-яёА-ЯЁ]", hook):
                return None
            progress(f"Hook card ({lang_.upper()}): {hook}")
            return hook

        hook_en = await _hook_for("en", en_title) if do_en else None
        hook_ru = await _hook_for("ru", title) if do_ru else None

        en_path: Optional[str] = None
        ru_path: Optional[str] = None
        try:
            if do_en:
                progress("Rendering 🇬🇧 EN video…")
                en_path = await video_generator.create_short_video(
                    post=post,
                    script=en_script,
                    search_query=search_query,
                    yt_skip=yt_skip,
                    lang="en",
                    prefetched_clips=shared_clips,
                    n_article_clips=len(article_videos),
                    include_article_images=include_images,
                    add_cta=add_cta,
                    skip_footage_db=user_query or has_article_video,
                    hook_text=hook_en,
                )
                if en_path:
                    db.set_generated_video_path(post_id, en_path)
                    progress(f"✅ EN video: {os.path.basename(en_path)}")
                else:
                    progress("❌ EN video generation failed", "error")

            if do_ru:
                progress("Rendering 🇷🇺 RU video…")
                ru_path = await video_generator.create_short_video(
                    post=post,
                    script=ru_script,
                    search_query=search_query,
                    yt_skip=yt_skip,
                    lang="ru",
                    prefetched_clips=shared_clips,
                    n_article_clips=len(article_videos),
                    include_article_images=include_images,
                    add_cta=add_cta,
                    skip_footage_db=user_query or has_article_video,
                    hook_text=hook_ru,
                )
                if ru_path:
                    db.set_generated_video_path_ru(post_id, ru_path)
                    progress(f"✅ RU video: {os.path.basename(ru_path)}")
                else:
                    progress("❌ RU video generation failed", "error")

        finally:
            shutil.rmtree(clips_workdir, ignore_errors=True)

        progress("Step 4/4: Done!", "done")
        _push(post_id, json.dumps({
            "en_path": en_path,
            "ru_path": ru_path,
        }), "video_ready")

    except InterruptedError:
        progress("⛔ Generation cancelled", "error")
    except Exception as exc:
        progress(f"Error: {exc}", "error")
        raise


# ---------------------------------------------------------------------------
# Route: publish to social media
# ---------------------------------------------------------------------------

@app.route("/api/posts/<int:post_id>/publish/<platform>", methods=["POST"])
def api_publish(post_id: int, platform: str):
    valid = {
        "instagram", "instagram-ru", "youtube", "youtube-ru",
        "instagram-carousel", "instagram-carousel-ru",
        "vk", "threads", "threads-ru",
        "all", "all-ru", "all-combined",
    }
    if platform not in valid:
        return jsonify({"error": f"Unknown platform '{platform}'"}), 400
    post = db.get_scheduled_post(post_id)
    if not post:
        return jsonify({"error": "Post not found"}), 404

    with _tasks_lock:
        q: queue.Queue = queue.Queue()
        _pub_queues[post_id] = q
        _pub_logs[post_id] = []

    def _run():
        def progress(msg: str, type_: str = "progress"):
            _push_pub(post_id, msg, type_)
            logger.info("[publish #%d %s] %s", post_id, platform, msg)
        try:
            progress(f"Publishing to {platform}…")
            result = _run_async(_do_publish_social(post_id, platform, post, progress_cb=progress))
            progress(f"✅ Done: {result}", "done")
            # Determine which individual platforms actually succeeded
            _PLATFORM_KEYS = {
                "instagram": "instagram", "instagram-ru": "instagram-ru",
                "youtube": "youtube", "youtube-ru": "youtube-ru",
                "instagram-carousel": "instagram-carousel",
                "instagram-carousel-ru": "instagram-carousel-ru",
                "vk": "vk", "threads": "threads", "threads-ru": "threads-ru",
            }
            if platform in _PLATFORM_KEYS:
                succeeded = [platform]
            else:
                # all / all-ru / all-combined — parse result string for ✅ lines
                succeeded = []
                label_map = {
                    "Instagram EN": "instagram", "Instagram RU": "instagram-ru",
                    "YouTube EN":   "youtube",   "YouTube RU":   "youtube-ru",
                    "IG Carousel EN": "instagram-carousel",
                    "IG Carousel RU": "instagram-carousel-ru",
                    "VK": "vk",
                    "Threads EN": "threads", "Threads RU": "threads-ru",
                }
                for part in result.split(" | "):
                    if part.startswith("✅"):
                        for label, key in label_map.items():
                            if label in part:
                                succeeded.append(key)
                                break
            if succeeded:
                with db.get_conn() as conn:
                    existing = conn.execute(
                        "SELECT published_platforms FROM scheduled_posts WHERE id = ?", (post_id,)
                    ).fetchone()
                    platforms_list = json.loads((existing[0] if existing else None) or "[]")
                    for s in succeeded:
                        if s not in platforms_list:
                            platforms_list.append(s)
                    conn.execute(
                        "UPDATE scheduled_posts SET published_platforms = ? WHERE id = ?",
                        (json.dumps(platforms_list), post_id),
                    )
                _maybe_cleanup_post_files(post_id)
        except Exception as exc:
            progress(f"❌ Error: {exc}", "error")
            logger.exception("Social publish failed: post #%d platform %s", post_id, platform)
        finally:
            with _tasks_lock:
                q_ref = _pub_queues.get(post_id)
            if q_ref is not None:
                q_ref.put(None)

    threading.Thread(target=_run, daemon=True, name=f"publish-{post_id}").start()
    return jsonify({"success": True})


@app.route("/api/posts/<int:post_id>/publish-stream")
def api_publish_stream(post_id: int):
    """SSE endpoint for publish progress."""
    with _tasks_lock:
        q = _pub_queues.get(post_id)
    if q is None:
        def _empty():
            yield f"data: {json.dumps({'type': 'done', 'message': 'No active publish'})}\n\n"
        return Response(_empty(), mimetype="text/event-stream")

    def _generate():
        while True:
            try:
                event = q.get(timeout=60)
            except queue.Empty:
                yield "data: {\"type\":\"heartbeat\"}\n\n"
                continue
            if event is None:
                with _tasks_lock:
                    _pub_queues.pop(post_id, None)
                yield f"data: {json.dumps({'type': 'closed'})}\n\n"
                break
            yield f"data: {json.dumps(event)}\n\n"

    return Response(
        _generate(),
        mimetype="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.route("/api/posts/<int:post_id>/publish-status")
def api_publish_status(post_id: int):
    """Return saved publish-log entries and whether a publish task is running."""
    with _tasks_lock:
        running = post_id in _pub_queues
        active_threads = {t.name for t in threading.enumerate()}
        if running and f"publish-{post_id}" not in active_threads:
            running = False
            _pub_queues.pop(post_id, None)
        logs = list(_pub_logs.get(post_id, []))
    return jsonify({"running": running, "logs": logs})


RU_VIDEO_PROMO = "Бесплатный VPN - @vpn1probot в ТГ"


def _with_ru_promo(description: str) -> str:
    """Prepend the VPN promo line to a RU video description."""
    return f"{RU_VIDEO_PROMO}\n\n{description}"


async def _do_publish_social(post_id: int, platform: str, post: dict, progress_cb=None) -> str:
    def progress(msg: str, type_: str = "progress"):
        if progress_cb:
            progress_cb(msg, type_)
    en_path = db.get_generated_video_path(post_id)
    ru_path = db.get_generated_video_path_ru(post_id)
    project = post.get("project") or "gaming"

    def _creds(key: str) -> dict:
        """Resolve this project's credentials for a platform key."""
        return platform_credentials(project, key)

    def _caption_en() -> str:
        raw = _clean_text(post.get("post_text", ""))
        ht = " ".join(re.findall(r'#\w+', re.sub(r'<[^>]+>', '', post.get("post_text", ""))))
        if ht and ht not in raw:
            raw = raw.rstrip() + "\n\n" + ht
        return raw.rstrip() + "\n\nMore news in the telegram channel, link in the bio"

    def _caption_ru(video: bool = True) -> str:
        raw = _clean_text(post.get("ru_post_text") or post.get("post_text", ""))
        src = post.get("ru_post_text") or post.get("post_text", "")
        ht = " ".join(re.findall(r'#\w+', re.sub(r'<[^>]+>', '', src)))
        if ht and ht not in raw:
            raw = raw.rstrip() + "\n\n" + ht
        caption = raw.rstrip() + "\n\nБольше новостей в telegram-канале, ссылка в био"
        return _with_ru_promo(caption) if video else caption

    def _tags(key: str = "post_text") -> list[str]:
        src = re.sub(r'<[^>]+>', '', post.get(key) or post.get("post_text", ""))
        return [h.lstrip("#") for h in re.findall(r'#\w+', src)]

    def _first_image() -> Optional[str]:
        """First still-existing article image, used e.g. as the Threads image post."""
        for p in post.get("image_paths", []):
            if p and os.path.exists(p):
                return p
        return None

    async def _make_thumb(path: str, lang: str = "en", title: Optional[str] = None) -> Optional[str]:
        try:
            base = os.path.splitext(path)[0]
            out_path = f"{base}_thumb_{lang}.jpg"
            # Переиспользуем уже сгенерированное превью (не гоняем ИИ/рендер повторно).
            if title is None and os.path.exists(out_path):
                return out_path
            image_paths: list[str] = [p for p in post.get("image_paths", []) if os.path.exists(p)]
            if not image_paths:
                logger.warning("_make_thumb(%s): no article images for post %s — no thumbnail", lang, post_id)
                return None
            source = image_paths[0]
            raw_title = title or post.get("article_title", "")
            if lang == "en" and (not title or re.search(r'[а-яёА-ЯЁ]', raw_title)):
                translated = await ai_adapter.translate_title_to_english(raw_title)
                if translated and not re.search(r'[а-яёА-ЯЁ]', translated):
                    raw_title = translated
            hook = await ai_adapter.generate_thumbnail_hook(
                raw_title, lang=lang, prompt=config.project_ai(project, "thumbnail_hook")
            )
            # Final safety net: never burn Cyrillic text onto an EN thumbnail.
            if lang == "en" and (not hook or re.search(r'[а-яёА-ЯЁ]', hook)):
                logger.warning("_make_thumb EN: hook is empty or contains Cyrillic ('%s') — skipping thumbnail", hook[:60])
                return None
            ok = thumbnail_generator.generate_instagram_thumbnail(source, hook, out_path)
            if not ok:
                logger.warning("_make_thumb(%s): render failed for post %s", lang, post_id)
            return out_path if ok else None
        except Exception:
            logger.exception("_make_thumb(%s) failed for post %s", lang, post_id)
            return None

    if platform == "instagram":
        if not en_path or not os.path.exists(en_path):
            raise ValueError("EN video not found — generate video first.")
        progress("Translating title to English…")
        en_title = await ai_adapter.translate_title_to_english(post.get("article_title", ""))
        # Only pass en_title if it's actually in English (no Cyrillic).
        _en_title_clean = en_title if en_title and not re.search(r'[а-яёА-ЯЁ]', en_title) else None
        progress("Generating thumbnail…")
        thumb = await _make_thumb(en_path, lang="en", title=_en_title_clean)
        progress("Uploading reel to Instagram…")
        _cr = _creds("instagram")
        media_id = await instagram_publisher.publish_reel(
            video_path=en_path, caption=_caption_en(),
            user_id=_cr.get("user_id") or None, access_token=_cr.get("token") or None,
            cover_image_path=thumb,
        )
        return f"Instagram EN — Media ID: {media_id}"

    elif platform == "instagram-ru":
        if not ru_path or not os.path.exists(ru_path):
            raise ValueError("RU video not found — generate video first.")
        progress("Generating thumbnail…")
        thumb = await _make_thumb(ru_path, lang="ru")
        progress("Uploading reel to Instagram RU…")
        _cr = _creds("instagram-ru")
        media_id = await instagram_publisher.publish_reel(
            video_path=ru_path, caption=_caption_ru(),
            user_id=(_cr.get("user_id") or INSTAGRAM_USER_ID_RU),
            access_token=(_cr.get("token") or INSTAGRAM_ACCESS_TOKEN_RU),
            cover_image_path=thumb,
        )
        return f"Instagram RU — Media ID: {media_id}"

    elif platform == "instagram-carousel":
        slides = db.get_carousel_paths(post_id, "en")
        slides = [p for p in slides if os.path.exists(p)]
        if len(slides) < 2:
            raise ValueError("EN carousel not ready — generate carousel first (need ≥2 slides).")
        progress(f"Uploading {len(slides)}-slide carousel to Instagram EN…")
        _cr = _creds("instagram")
        media_id = await instagram_carousel_publisher.publish_carousel(
            image_paths=slides, caption=_caption_en(),
            user_id=_cr.get("user_id") or None, access_token=_cr.get("token") or None,
        )
        return f"IG Carousel EN — Media ID: {media_id}"

    elif platform == "instagram-carousel-ru":
        slides = db.get_carousel_paths(post_id, "ru")
        slides = [p for p in slides if os.path.exists(p)]
        if len(slides) < 2:
            raise ValueError("RU carousel not ready — generate carousel first (need ≥2 slides).")
        progress(f"Uploading {len(slides)}-slide carousel to Instagram RU…")
        _cr = _creds("instagram-ru")
        media_id = await instagram_carousel_publisher.publish_carousel(
            image_paths=slides, caption=_caption_ru(video=False),
            user_id=(_cr.get("user_id") or INSTAGRAM_USER_ID_RU),
            access_token=(_cr.get("token") or INSTAGRAM_ACCESS_TOKEN_RU),
        )
        return f"IG Carousel RU — Media ID: {media_id}"

    elif platform == "youtube":
        if not en_path or not os.path.exists(en_path):
            raise ValueError("EN video not found — generate video first.")
        progress("Translating title to English…")
        _raw_yt_title = await ai_adapter.translate_title_to_english(
            post.get("article_title", "") or f"Gaming news #{post_id}"
        )
        yt_title = (_raw_yt_title if _raw_yt_title and not re.search(r'[а-яёА-ЯЁ]', _raw_yt_title) else "Gaming News")[:100]
        progress("Generating thumbnail…")
        yt_thumb = await _make_thumb(en_path, lang="en", title=yt_title)
        progress("Uploading Short to YouTube…")
        desc = _clean_text(post.get("post_text", "")).rstrip() + "\n\nMore news in the telegram channel, link in the bio"
        _cr = _creds("youtube")
        video_id = await youtube_publisher.upload_short(
            video_path=en_path, title=yt_title, description=desc, tags=_tags(),
            token_file=(_cr.get("token_file") or config.YOUTUBE_TOKEN_FILE),
            thumbnail_path=yt_thumb,
        )
        return f"YouTube EN — https://youtu.be/{video_id}"

    elif platform == "youtube-ru":
        if not ru_path or not os.path.exists(ru_path):
            raise ValueError("RU video not found — generate video first.")
        yt_title = (post.get("article_title") or f"Gaming news #{post_id}")[:100]
        progress("Generating thumbnail…")
        yt_thumb = await _make_thumb(ru_path, lang="ru")
        progress("Uploading Short to YouTube RU…")
        desc = _with_ru_promo(_clean_text(
            post.get("ru_post_text") or post.get("post_text", "")
        ).rstrip() + "\n\nБольше новостей в telegram-канале, ссылка в био")
        _cr = _creds("youtube-ru")
        video_id = await youtube_publisher.upload_short(
            video_path=ru_path, title=yt_title, description=desc, tags=_tags("ru_post_text"),
            token_file=(_cr.get("token_file") or config.YOUTUBE_TOKEN_FILE_RU),
            thumbnail_path=yt_thumb,
        )
        return f"YouTube RU — https://youtu.be/{video_id}"

    elif platform == "vk":
        if not ru_path or not os.path.exists(ru_path):
            raise ValueError("RU video not found — generate video first.")
        # VK gets the banner-free render (older videos have no twin and no banner)
        vk_path = video_generator.nobanner_path(ru_path)
        if not os.path.exists(vk_path):
            logger.warning("VK #%d: no banner-free twin for %s — uploading the main file", post_id, ru_path)
            vk_path = ru_path
        vk_title = (post.get("article_title") or f"Gaming news #{post_id}")[:128]
        progress("Generating thumbnail…")
        vk_thumb = await _make_thumb(ru_path, lang="ru")
        progress("Uploading video to VK…")
        vk_desc = _with_ru_promo(_clean_text(
            post.get("ru_post_text") or post.get("post_text", "")
        ).rstrip() + "\n\nБольше новостей в telegram-канале, ссылка в био")
        _cr = _creds("vk")
        vk_url = await vk_publisher.upload_video(
            video_path=vk_path, title=vk_title, description=vk_desc,
            cover_image_path=vk_thumb,
            access_token=(_cr.get("token") or None), group_id=(_cr.get("group") or None),
        )
        return f"VK — {vk_url}"

    elif platform == "threads":
        progress("Adapting post for Threads…")
        threads_text = await ai_adapter.adapt_post_for_threads(
            post.get("article_title", ""), post.get("post_text", ""), lang="en",
            prompt=config.project_ai(project, "post_text_threads"),
        )
        progress("Publishing post to Threads…")
        _cr = _creds("threads")
        media_id = await threads_publisher.publish_post(
            text=threads_text, image_path=_first_image(),
            user_id=_cr.get("user_id") or None, access_token=_cr.get("token") or None,
        )
        return f"Threads EN — Media ID: {media_id}"

    elif platform == "threads-ru":
        progress("Adapting post for Threads RU…")
        threads_text_ru = await ai_adapter.adapt_post_for_threads(
            post.get("article_title", ""), post.get("ru_post_text") or post.get("post_text", ""), lang="ru",
            prompt=config.project_ai(project, "post_text_threads"),
        )
        progress("Publishing post to Threads RU…")
        _cr = _creds("threads-ru")
        media_id = await threads_publisher.publish_post(
            text=threads_text_ru, image_path=_first_image(),
            user_id=(_cr.get("user_id") or THREADS_USER_ID_RU),
            access_token=(_cr.get("token") or THREADS_ACCESS_TOKEN_RU),
        )
        return f"Threads RU — Media ID: {media_id}"

    elif platform in ("all", "all-ru", "all-combined"):
        tasks: dict[str, asyncio.Task] = {}
        results: list[str] = []

        if platform in ("all", "all-combined") and en_path and os.path.exists(en_path):
            progress("Translating EN title…")
            _raw_en_title = (await ai_adapter.translate_title_to_english(
                post.get("article_title", "") or f"Gaming news #{post_id}"
            ))[:100]
            # Only pass as title if it's actually English (no Cyrillic).
            en_title = (_raw_en_title if _raw_en_title and not re.search(r'[а-яёА-ЯЁ]', _raw_en_title) else "Gaming News")[:100]
            progress("Generating EN thumbnail…")
            en_thumb = await _make_thumb(en_path, lang="en", title=en_title)
            en_desc = _clean_text(post.get("post_text", "")).rstrip() + "\n\nMore news in the telegram channel, link in the bio"
            _cr_ig = _creds("instagram")
            if _cr_ig.get("user_id") and _cr_ig.get("token"):
                progress("Starting Instagram EN upload…")
                tasks["Instagram EN"] = asyncio.create_task(
                    instagram_publisher.publish_reel(
                        video_path=en_path, caption=_caption_en(),
                        user_id=_cr_ig.get("user_id"), access_token=_cr_ig.get("token"),
                        cover_image_path=en_thumb,
                    )
                )
            _cr_yt = _creds("youtube")
            if _cr_yt.get("token_file"):
                progress("Starting YouTube EN upload…")
                tasks["YouTube EN"] = asyncio.create_task(
                    youtube_publisher.upload_short(
                        video_path=en_path, title=en_title, description=en_desc, tags=_tags(),
                        token_file=_cr_yt.get("token_file"),
                        thumbnail_path=en_thumb,
                    )
                )

        # NOTE: Threads is intentionally NOT published here as part of "all"/"all-combined" —
        # Threads auto-publishes via Meta's Instagram cross-post integration already, so a
        # separate Threads post from this bulk flow would duplicate it. Use the standalone
        # "Threads EN"/"Threads RU" buttons if a manual Threads post is ever needed.

        if platform in ("all-ru", "all-combined") and ru_path and os.path.exists(ru_path):
            ru_title = (post.get("article_title") or f"Gaming news #{post_id}")[:100]
            progress("Generating RU thumbnail…")
            ru_thumb = await _make_thumb(ru_path, lang="ru")
            _cr_ig_ru = _creds("instagram-ru")
            if _cr_ig_ru.get("user_id") and _cr_ig_ru.get("token"):
                progress("Starting Instagram RU upload…")
                tasks["Instagram RU"] = asyncio.create_task(
                    instagram_publisher.publish_reel(
                        video_path=ru_path, caption=_caption_ru(),
                        user_id=_cr_ig_ru.get("user_id"), access_token=_cr_ig_ru.get("token"),
                        cover_image_path=ru_thumb,
                    )
                )
            _cr_yt_ru = _creds("youtube-ru")
            if _cr_yt_ru.get("token_file"):
                progress("Starting YouTube RU upload…")
                tasks["YouTube RU"] = asyncio.create_task(
                    youtube_publisher.upload_short(
                        video_path=ru_path, title=ru_title,
                        description=_caption_ru(), tags=_tags("ru_post_text"),
                        token_file=_cr_yt_ru.get("token_file"),
                        thumbnail_path=ru_thumb,
                    )
                )
            _cr_vk = _creds("vk")
            if _cr_vk.get("token"):
                _vk_path = video_generator.nobanner_path(ru_path)
                if not os.path.exists(_vk_path):
                    logger.warning("VK #%d: no banner-free twin for %s — uploading the main file", post_id, ru_path)
                    _vk_path = ru_path
                progress("Starting VK upload…")
                tasks["VK"] = asyncio.create_task(
                    vk_publisher.upload_video(
                        video_path=_vk_path, title=ru_title, description=_caption_ru(),
                        cover_image_path=ru_thumb,
                        access_token=_cr_vk.get("token"), group_id=(_cr_vk.get("group") or None),
                    )
                )

        for name, task in tasks.items():
            try:
                r = await task
                if "YouTube" in name and isinstance(r, str):
                    results.append(f"✅ {name}: https://youtu.be/{r}")
                else:
                    results.append(f"✅ {name}: {r}")
            except Exception as exc:
                results.append(f"❌ {name}: {exc}")
                logger.error("%s failed for post #%d: %s", name, post_id, exc)

        return " | ".join(results) or "No platforms configured"

    return "Done"


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    db.init_db()
    os.makedirs("static", exist_ok=True)
    import socket
    local_ip = socket.gethostbyname(socket.gethostname())
    print("=" * 50)
    print(f"  PlayItNews Dashboard")
    print(f"  Local:   http://localhost:5003")
    print(f"  Network: http://{local_ip}:5003")
    print("=" * 50)
    app.run(host="0.0.0.0", port=5003, debug=False, threaded=True)
