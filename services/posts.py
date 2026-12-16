"""Post bookkeeping: dashboard feed, published-platform state, file cleanup."""
from __future__ import annotations

import glob
import logging
import os
import shutil
import time

import database as db
from config import IMAGES_DIR, VIDEOS_DIR, required_platforms as project_required_platforms
from services.common import PROJECT_ROOT, existing

logger = logging.getLogger(__name__)

# Video platforms that (together with Telegram) mean a post is fully published.
# The concrete set is per-project (see projects.json); this constant is only a
# fallback when a post's project is unknown / has no platforms configured.
REQUIRED_VIDEO_PLATFORMS = {"instagram", "instagram-ru", "youtube", "youtube-ru", "vk"}


def required_for(post: dict) -> set[str]:
    return set(project_required_platforms(post.get("project")) or REQUIRED_VIDEO_PLATFORMS)


def published_platforms(post: dict) -> set[str]:
    """Parse the post's `published_platforms` JSON column into a set."""
    raw = post.get("published_platforms")
    if not raw:
        return set()
    if isinstance(raw, (list, set)):
        return set(raw)
    try:
        import json
        return set(json.loads(raw))
    except Exception:
        return set()


def is_fully_published(post: dict) -> bool:
    return post.get("status") == "sent" and required_for(post).issubset(published_platforms(post))


def with_media_state(post: dict) -> dict:
    """Decorate a post dict for the API: drop vanished media, add *_video_exists flags."""
    post["image_paths"] = existing(post.get("image_paths"))
    post["video_paths"] = existing(post.get("video_paths"))
    post["published_platforms"] = sorted(published_platforms(post))
    post["en_video_exists"] = bool(existing([post.get("generated_video_path")]))
    post["ru_video_exists"] = bool(existing([post.get("generated_video_path_ru")]))
    return post


def list_feed(status: str, project: str | None, page: int, per_page: int) -> tuple[list[dict], int]:
    posts, total = db.list_posts(status, project, page, per_page,
                                 fallback_required=REQUIRED_VIDEO_PLATFORMS)
    return [with_media_state(p) for p in posts], total


def record_published(post_id: int, keys: list[str]) -> None:
    """Add successfully published platform keys and clean up when complete."""
    if keys:
        db.add_published_platforms(post_id, keys)
    maybe_cleanup_post_files(post_id)


def mark_all_published(post_id: int, post: dict) -> None:
    """Mark every platform the post's project requires as published."""
    db.add_published_platforms(post_id, required_for(post) | published_platforms(post))
    maybe_cleanup_post_files(post_id)


def maybe_cleanup_post_files(post_id: int) -> None:
    """Delete all working files of a post once it's published everywhere.

    "Everywhere" = sent to Telegram (status == 'sent') AND every platform the
    project requires. Idempotent — only acts when the post is fully published.
    """
    post = db.get_scheduled_post(post_id)
    if post and is_fully_published(post):
        delete_post_files(post_id, post, reason="fully published")


def delete_post_files(post_id: int, post: dict, reason: str = "") -> int:
    """Remove every working file tied to a post (images, videos).

    Removes article images, downloaded/article videos and the generated
    videos (plus their thumbnails). Idempotent — it skips files that are
    already gone and only touches files inside the project directory.
    Returns the number of files actually removed (0 when nothing was left).
    """
    removed = 0

    def _safe_remove(path: str) -> None:
        nonlocal removed
        if not path:
            return
        full = os.path.realpath(os.path.abspath(path))
        # Security: never touch files outside the project directory.
        if not full.startswith(PROJECT_ROOT + os.sep):
            return
        try:
            if os.path.isfile(full):
                os.remove(full)
                removed += 1
                logger.info("Cleanup #%d: removed file %s", post_id, full)
        except OSError as exc:
            logger.warning("Cleanup #%d: could not delete %s: %s", post_id, full, exc)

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

    if removed:
        logger.info("Cleanup #%d: %s — %d working files removed", post_id, reason or "files removed", removed)
    return removed


def delete_media(post_id: int, kind: str, full_path: str, original: str) -> tuple[bool, bool]:
    """Remove one media entry from the post and its file. Returns (removed_from_db, file_deleted)."""
    removed = db.remove_media_path(post_id, kind, original)
    file_deleted = False
    if os.path.isfile(full_path):
        try:
            os.remove(full_path)
            file_deleted = True
        except OSError as exc:
            logger.warning("Could not delete %s: %s", full_path, exc)
    if removed or file_deleted:
        logger.info("Post #%d: removed %s %s (file_deleted=%s)", post_id, kind, original, file_deleted)
    return removed, file_deleted


def _real(path: str | None) -> str | None:
    return os.path.realpath(os.path.abspath(path)) if path else None


def cleanup_stale_files(days: int) -> dict[str, int]:
    """Retention sweep for files nobody will use any more.

    * Cancelled / never-sent posts older than ``days``: their files are deleted
      (``delete_post_files``).
    * Orphans in ``images/`` and ``videos/`` (files or ``clips_*`` / ``gen_*``
      working dirs) not referenced by any remaining post and untouched for
      ``days``.
    * Orphan ``.json`` sidecars in ``footage_db/_raw`` whose video is gone.

    Posts that are sent but not yet published everywhere keep their files.
    Returns counters for logging; no-op when ``days <= 0``.
    """
    stats = {"posts": 0, "orphans": 0, "sidecars": 0}
    if days <= 0:
        return stats
    cutoff = time.time() - days * 86400

    live_refs: set[str] = set()
    for post in db.list_retention_posts(days):
        if post.get("stale"):
            if delete_post_files(post["id"], post, reason=f"stale {post.get('status')} post (> {days} d)"):
                stats["posts"] += 1
            continue
        paths = [*post.get("image_paths", []), *post.get("video_paths", [])]
        for gen in (post.get("generated_video_path"), post.get("generated_video_path_ru")):
            if gen:
                stem = os.path.splitext(gen)[0]
                paths += [gen, f"{stem}_thumb_en.jpg", f"{stem}_thumb_ru.jpg"]
        live_refs.update(r for r in map(_real, paths) if r)

    def _is_stale(full: str) -> bool:
        try:
            return os.path.getmtime(full) < cutoff
        except OSError:
            return False

    for folder in (IMAGES_DIR, VIDEOS_DIR):
        if not os.path.isdir(folder):
            continue
        for name in os.listdir(folder):
            full = _real(os.path.join(folder, name))
            if not full or full in live_refs or not _is_stale(full):
                continue
            is_dir = os.path.isdir(full)
            if is_dir and not name.startswith(("clips_", "gen_")):
                continue
            if not is_dir and not os.path.isfile(full):
                continue
            # A dir is orphaned only if no live file lives inside it.
            if is_dir and any(r.startswith(full + os.sep) for r in live_refs):
                continue
            try:
                shutil.rmtree(full) if is_dir else os.remove(full)
                stats["orphans"] += 1
            except OSError as exc:
                logger.warning("Retention: could not delete %s: %s", full, exc)

    raw_dir = os.path.join(PROJECT_ROOT, "footage_db", "_raw")
    if os.path.isdir(raw_dir):
        videos = {os.path.splitext(f)[0] for f in os.listdir(raw_dir) if not f.endswith(".json")}
        for name in os.listdir(raw_dir):
            if not name.endswith(".json"):
                continue
            stem = name[:-len(".info.json")] if name.endswith(".info.json") else name[:-len(".json")]
            full = os.path.join(raw_dir, name)
            if stem in videos or not _is_stale(full):
                continue
            try:
                os.remove(full)
                stats["sidecars"] += 1
            except OSError as exc:
                logger.warning("Retention: could not delete %s: %s", full, exc)

    logger.info(
        "Retention sweep (> %d d): %d stale posts, %d orphan files/dirs, %d orphan sidecars",
        days, stats["posts"], stats["orphans"], stats["sidecars"],
    )
    return stats
