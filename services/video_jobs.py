"""The "generate short video" dashboard job.

Runs inside a :mod:`services.tasks` worker: progress is reported through the
task handle (SSE to the browser) and the job cooperatively stops when a
cancel was requested.
"""
from __future__ import annotations

import json
import logging
import os
import re
import shutil
import tempfile
from typing import Optional

import ai_adapter
import config
import database as db
import video_generator
from config import DEFAULT_PROJECT, VIDEOS_DIR
from services.common import run_async
from services.tasks import TaskHandle

logger = logging.getLogger(__name__)

YT_SKIP_STEP = 1

# Keep the user-facing step labels in one place.
_RULE = "───────────────"


def script_invalid_reason(script: str) -> str | None:
    """Return reason string if a narration script is unusable, else None."""
    if not script or len(script.split()) < 20:
        return f"only {len((script or '').split())} words (need ≥ 20)"
    # Detect mid-word truncation: last char must be sentence-ending punctuation
    last = script.rstrip()[-1:]
    if last not in '.!?…»"\')':
        return f"truncated mid-sentence (ends with '…{script.rstrip()[-25:]}')"
    return None


def _fallback_query(title: str) -> str:
    first_chunk = re.split(r"[:–—|]", title)[0].strip()
    latin_tokens = [t for t in first_chunk.split() if re.match(r"^[A-Za-z0-9'&.]+$", t)]
    return " ".join(latin_tokens).strip() or title[:50]


async def fetch_manual_youtube_video(post_id: int, youtube_url: str) -> str | None:
    """Download a YouTube video for a manual post into VIDEOS_DIR.

    Returns the saved local path, or None on failure.
    """
    workdir = tempfile.mkdtemp(dir=VIDEOS_DIR, prefix=f"manual_{post_id}_")
    try:
        src = await video_generator._download_full_yt_video(youtube_url, workdir, is_url=True)
        if not src or not os.path.exists(src):
            return None
        ext = os.path.splitext(src)[1] or ".mp4"
        dest = os.path.join(VIDEOS_DIR, f"manual_{post_id}{ext}")
        shutil.move(src, dest)
        return dest
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


def run(handle: TaskHandle, lang: str, *, include_images: bool = False, add_cta: bool = False,
        yt_query: str | None = None, youtube_url: str | None = None,
        intro: str | None = None) -> dict:
    """Synchronous entry point for :func:`services.tasks.start`."""
    post_id = handle.post_id
    if intro:
        handle.push(intro)
    if youtube_url:
        # Manual post without an uploaded file: fetch the source first so the
        # footage step uses it instead of searching YouTube.
        handle.push("Downloading source video from YouTube…")
        dest = run_async(fetch_manual_youtube_video(post_id, youtube_url))
        if dest:
            db.add_media_path(post_id, "video", dest)
            handle.push("Source video downloaded.")
        else:
            handle.push("Could not download YouTube video — falling back to search.")
    return run_async(generate_video(handle, lang, include_images=include_images,
                                    add_cta=add_cta, yt_query=yt_query))


async def generate_video(handle: TaskHandle, lang: str, *, include_images: bool = False,
                         add_cta: bool = False, yt_query: str | None = None) -> dict:
    """Script → voice → footage → render for EN and/or RU. Returns {en_path, ru_path}."""
    post_id = handle.post_id
    post = db.get_scheduled_post(post_id)
    if not post:
        handle.push("Post not found", "error")
        return {}

    def progress(msg: str, type_: str = "progress") -> None:
        handle.push(msg, type_)
        logger.info("[vidgen #%d] %s", post_id, msg)

    def check_cancel() -> None:
        if handle.cancel_requested():
            raise InterruptedError("Cancelled")

    project = post.get("project") or DEFAULT_PROJECT
    title = post.get("article_title", "")
    en_path: Optional[str] = None
    ru_path: Optional[str] = None
    try:
        do_en = lang in ("en", "both")
        do_ru = lang in ("ru", "both")

        # --- Step 1: Write scripts ---
        progress("Step 1/4: Writing scripts…")
        check_cancel()
        scripts: dict[str, str] = {}
        en_title = title
        if do_en:
            progress("🇬🇧 EN: translating title…")
            en_title = await ai_adapter.translate_title_to_english(title)
            progress(f"🇬🇧 EN title: {en_title}")

        for lg, flag, src_text, src_title, flag_emoji in (
            ("en", do_en, post["post_text"], en_title, "🇬🇧"),
            ("ru", do_ru, post.get("ru_post_text") or post["post_text"], title, "🇷🇺"),
        ):
            if not flag:
                continue
            progress(f"{flag_emoji} {lg.upper()}: generating script…")
            script = await ai_adapter.generate_video_script(
                post_text=src_text, article_title=src_title, lang=lg,
                prompt=config.project_ai(project, "video_script"),
            )
            script = re.sub(r'<[^>]+>', '', script or '').strip()
            reason = script_invalid_reason(script)
            if reason:
                progress(f"❌ {lg.upper()} script generation failed: {reason}. "
                         "Aborting video generation.", "error")
                if script:
                    progress(f"Raw output:\n{_RULE}\n{script}\n{_RULE}")
                return {}
            progress(f"{flag_emoji} {lg.upper()} script ({len(script.split())} words):\n"
                     f"{_RULE}\n{script}\n{_RULE}")
            scripts[lg] = script
        en_script, ru_script = scripts.get("en"), scripts.get("ru")

        # --- Step 2: Determine search query ---
        progress("Step 2/4: Synthesizing voices…")
        check_cancel()
        search_query = (yt_query or "").strip() or None
        user_query = bool(search_query)
        if not search_query:
            # Build the YouTube search query using this project's prompt
            # (projects.json → ai.search_query); falls back to a neutral
            # subject-extraction prompt when the project has no override.
            search_query = await ai_adapter.extract_search_query(
                title, config.project_ai(project, "search_query")
            )
        if not search_query:
            search_query = _fallback_query(title)

        # Local FOOTAGE DATABASE: when the project enables it (projects.json →
        # video.footage_db) and the index has clips, footage is scene-matched
        # per language INSIDE create_short_video (planner + footage_db) — the
        # upfront YouTube prefetch and entity-query extraction are skipped.
        # The article's own video (e.g. embedded VK clip) takes priority over the DB.
        use_footage_db = False
        has_article_video = any(os.path.exists(p) for p in (post.get("video_paths") or []))
        if has_article_video:
            progress("Article contains its own video — using it as the footage source.")
        if not has_article_video and (config.get_project(project).get("video") or {}).get("footage_db"):
            try:
                import footage_db as _fdb
                use_footage_db = _fdb.index_size() > 0
            except Exception:
                use_footage_db = False

        # Optional: derive one search query PER entity/subject actually
        # mentioned in the generated script (projects.json → ai.entity_queries),
        # so fetched footage matches what's being said, not just the headline.
        # Skipped when the user pasted a custom query/link for this render.
        entity_queries: list[str] | None = None
        if not user_query and not use_footage_db:
            entity_prompt = config.project_ai(project, "entity_queries")
            if entity_prompt:
                source_script = ru_script if do_ru else en_script
                entity_queries = await ai_adapter.extract_entity_queries(source_script or "", entity_prompt)

        # --- Step 3: Fetch footage clips ---
        if use_footage_db and not user_query:
            progress("Step 3/4: Using local footage database (scene matching per language)…")
            check_cancel()
            yt_skip = 0
            article_videos: list[str] = []
            clips_workdir = tempfile.mkdtemp(dir=config.VIDEOS_DIR, prefix="clips_")
            shared_clips: list[str] | None = None   # → scene matching inside create_short_video
        else:
            if entity_queries:
                progress(f"Step 3/4: Searching YouTube footage for: {', '.join(entity_queries)}…")
            else:
                progress(f"Step 3/4: Searching YouTube for '{search_query}'…")
            check_cancel()
            yt_skip = db.increment_yt_skip(post_id, YT_SKIP_STEP) - YT_SKIP_STEP
            article_videos, yt_clips, clips_workdir = await video_generator.fetch_footage_clips(
                post=post, search_query=search_query, yt_skip=yt_skip, user_query=user_query,
                search_queries=entity_queries,
            )
            shared_clips = article_videos + yt_clips
            progress(f"Found {len(shared_clips)} video clips. Rendering…")

        # --- Step 4: Render ---
        check_cancel()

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

        hooks = {
            "en": await _hook_for("en", en_title) if do_en else None,
            "ru": await _hook_for("ru", title) if do_ru else None,
        }

        try:
            for lg, flag, script, flag_emoji in (
                ("en", do_en, en_script, "🇬🇧"),
                ("ru", do_ru, ru_script, "🇷🇺"),
            ):
                if not flag:
                    continue
                progress(f"Rendering {flag_emoji} {lg.upper()} video…")
                path = await video_generator.create_short_video(
                    post=post,
                    script=script,
                    search_query=search_query,
                    yt_skip=yt_skip,
                    lang=lg,
                    prefetched_clips=shared_clips,
                    n_article_clips=len(article_videos),
                    include_article_images=include_images,
                    add_cta=add_cta,
                    skip_footage_db=user_query or has_article_video,
                    hook_text=hooks[lg],
                )
                if path:
                    db.set_generated_video_path(post_id, path, lang=lg)
                    progress(f"✅ {lg.upper()} video: {os.path.basename(path)}")
                else:
                    progress(f"❌ {lg.upper()} video generation failed", "error")
                if lg == "en":
                    en_path = path
                else:
                    ru_path = path
        finally:
            shutil.rmtree(clips_workdir, ignore_errors=True)

        progress("Step 4/4: Done!", "done")
        result = {"en_path": en_path, "ru_path": ru_path}
        handle.push(json.dumps(result), "video_ready")
        return result

    except InterruptedError:
        progress("⛔ Generation cancelled", "error")
        return {"en_path": en_path, "ru_path": ru_path}
    except Exception as exc:
        progress(f"Error: {exc}", "error")
        raise
