"""Collect footage clips for a post: article video, YouTube search, prefetch."""
from __future__ import annotations

import asyncio
import logging
import os
import re
import tempfile
import aiohttp

from config import VIDEOS_DIR
from config import YT_CLIP_SKIP
import ai_adapter
import scraper as _scraper
from video.clips.scoring import _cut_clips_from_video
from video.clips.vision import _accept_matching_clips
from video.clips.youtube import _SEGMENT_PAD, _SHORTS_MAX_DURATION, _download_full_yt_video, _download_yt_segment, _fetch_yt_transcript_cues, _search_yt_candidates
from video.common import _article_source, _get_audio_duration

logger = logging.getLogger(__name__)


async def _fetch_clips_for_query(
    query: str,
    n_clips: int,
    workdir: str,
    yt_skip: int = 0,
    clip_prefix: str = "yt_clip",
    used_ids: set[str] | None = None,
) -> list[str]:
    """
    Find footage matching *query* and return cut clips, preferring (in order):
      1. A YouTube Short/Reel-length result (already a complete relevant
         moment) — used whole, no download-then-cut needed.
      2. A long-form video: fetch its transcript only, ask the LLM for the
         best-matching timestamp range, and download ONLY that section.
      3. Fallback: download the whole top search result and randomly cut
         *n_clips* segments from it (the pre-existing behaviour).
    Within each group, newer uploads are tried first (approximate upload date
    from the search results) — fresher footage is more likely to actually
    match a breaking news story than an old, unrelated clip that happens to
    rank well for the same query.
    ``used_ids`` (optional, shared across calls) avoids re-picking the same
    source video for multiple different queries in one render.
    """
    if used_ids is None:
        used_ids = set()

    # Shorts get a bigger dedicated search pool — they're strongly preferred
    # (whole, ready-to-use clips, no segment-picking needed), so the more of
    # them we find, the less often we need to fall back to long-form videos.
    candidates = await _search_yt_candidates(query, count=5)
    candidates += await _search_yt_candidates(f"{query} shorts", count=6)
    seen: set[str] = set()
    uniq: list[dict] = []
    for c in candidates:
        if c["id"] in seen or c["id"] in used_ids:
            continue
        seen.add(c["id"])
        uniq.append(c)
    if not uniq:
        logger.warning("No YT search results for '%s'", query)
        return []

    # Prefer newer uploads (approximate timestamp — unknown dates sort last).
    uniq.sort(key=lambda c: c.get("timestamp") or 0, reverse=True)

    # Rotate the candidate order by yt_skip so clicking "regenerate" (which
    # bumps yt_skip) picks different source videos instead of the same ones
    # every time — mirrors the diversity the old skip-based search gave.
    if yt_skip:
        offset = yt_skip % len(uniq)
        uniq = uniq[offset:] + uniq[:offset]

    shorts = [c for c in uniq if c["duration"] and c["duration"] <= _SHORTS_MAX_DURATION]
    long_form = [c for c in uniq if not c["duration"] or c["duration"] > _SHORTS_MAX_DURATION]

    clips: list[str] = []

    # 1. Shorts first — each is a whole, ready-to-use clip.
    for si, c in enumerate(shorts):
        if len(clips) >= n_clips:
            break
        video = await _download_full_yt_video(c["url"], workdir, is_url=True)
        if not video:
            continue
        used_ids.add(c["id"])
        new_clips = await _clips_from_source(video, n_clips - len(clips), workdir, 0.0, f"{clip_prefix}_short{si}")
        clips.extend(await _accept_matching_clips(new_clips, query, workdir))

    # 2. AI-picked segment from a long-form video. Bounded to a few attempts —
    #    each one costs a transcript fetch + LLM call + a slow yt-dlp download,
    #    so we don't keep trying candidates forever if segments aren't panning out.
    _MAX_LONGFORM_ATTEMPTS = 3
    for li, c in enumerate(long_form[:_MAX_LONGFORM_ATTEMPTS]):
        if len(clips) >= n_clips:
            break
        try:
            cues = await _fetch_yt_transcript_cues(c["url"], workdir)
            segment = None
            if cues:
                transcript_lines = [
                    f"{int(s // 60):02d}:{int(s % 60):02d} {t}" for s, _e, t in cues
                ][:400]
                segment = await ai_adapter.pick_video_segment(query, transcript_lines, c["duration"] or 0.0)
        except Exception as exc:
            logger.warning("Segment-pick failed for '%s' (%s): %s", query, c["url"], exc)
            segment = None

        if segment:
            start, end = segment
            seg_path = await _download_yt_segment(
                c["url"], start - _SEGMENT_PAD, end + _SEGMENT_PAD, workdir, f"{clip_prefix}_seg{li}",
            )
            if seg_path:
                used_ids.add(c["id"])
                new_clips = await _clips_from_source(
                    seg_path, n_clips - len(clips), workdir, 0.0, f"{clip_prefix}_seg{li}",
                )
                matched = await _accept_matching_clips(new_clips, query, workdir)
                if matched:
                    clips.extend(matched)
                    continue

        # 3. Fallback: no transcript / no AI match / segment download failed
        #    → download the whole video and cut randomly (old behaviour).
        video = await _download_full_yt_video(c["url"], workdir, is_url=True)
        if video:
            used_ids.add(c["id"])
            new_clips = await _clips_from_source(
                video, n_clips - len(clips), workdir, float(YT_CLIP_SKIP), f"{clip_prefix}_fb{li}",
            )
            clips.extend(await _accept_matching_clips(new_clips, query, workdir))
        break  # only fall back on one candidate, not all of them

    return clips


# Detects a direct short-form video link (YouTube incl. Shorts, Instagram Reel,
# TikTok, VK clip) pasted into the per-post "YouTube search query" field — as
# opposed to a plain-text search query, which is the field's normal use.
_DIRECT_VIDEO_URL_RE = re.compile(
    r"^https?://([\w-]+\.)?(youtube\.com|youtu\.be|instagram\.com|tiktok\.com|vk\.com|vkvideo\.ru)/",
    re.I,
)

# Below this duration, a source video is used whole (no cutting into multiple
# clips, no intro skip) — typical for YouTube Shorts / Reels / TikTok clips,
# which are already a single short, complete moment.
_SHORT_VIDEO_THRESHOLD = 60.0


async def _clips_from_source(
    video_path: str,
    n_clips: int,
    workdir: str,
    intro_skip: float,
    clip_name_prefix: str = "clip",
) -> list[str]:
    """Cut n_clips segments from video_path, unless it's shorter than
    _SHORT_VIDEO_THRESHOLD — then use it whole, un-cut and without the
    intro skip (nothing to trim on an already-short clip)."""
    duration = _get_audio_duration(video_path)
    if duration < _SHORT_VIDEO_THRESHOLD:
        logger.info(
            "Source video is short (%.1fs < %.0fs) — using it whole, no cutting/intro-skip: %s",
            duration, _SHORT_VIDEO_THRESHOLD, os.path.basename(video_path),
        )
        return [video_path]
    return await asyncio.to_thread(
        _cut_clips_from_video, video_path, n_clips, workdir, intro_skip, clip_name_prefix,
    )


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------

async def fetch_footage_clips(
    post: dict,
    search_query: str,
    yt_skip: int = 0,
    user_query: bool = False,
    search_queries: list[str] | None = None,
) -> tuple[list[str], list[str], str]:
    """
    Find source video(s), cut random 3–4 s segments to fill the full runtime.

    If the article has a downloaded video:
      Cut N_CLIPS_ARTICLE random segments from it (skipping the intro).
      Assembly order: first clip → article images → remaining clips.

    If the article has NO downloaded video:
      Download N_YT_VIDEOS YouTube search results and cut CLIPS_PER_VIDEO
      random segments from each → N_YT_VIDEOS × CLIPS_PER_VIDEO clips total.

    ``search_queries`` (optional): a list of distinct search queries — one per
    entity/subject mentioned in the video's *script* (see
    ``ai_adapter.extract_entity_queries``). When given (and the user hasn't
    pasted a custom direct video link), one YT video is downloaded PER query
    and cut into clips, pooling the results — so the resulting clip pool
    actually contains footage of each entity mentioned in the narration,
    instead of just whatever the single headline-based query returned.
    Ignored when empty/None (falls back to the single ``search_query`` path).

    Returns ([], pre_cut_clips, shared_workdir).
    article_videos is always [] — clips are pre-cut, so no additional
    intro-skip is applied during assembly (n_article_clips=0 in callers).
    Caller is responsible for cleaning up shared_workdir after rendering.
    """
    workdir = tempfile.mkdtemp(dir=VIDEOS_DIR, prefix="clips_")
    N_CLIPS_ARTICLE = 10   # 10 × 3–4 s ≈ 30–40 s — enough unique footage to cover the narration

    source_videos: list[str] = []

    # ── 1. Article video already on disk — skip if user provided a custom query ──
    if not user_query:
        article_hls = [p for p in post.get("video_paths", []) if os.path.exists(p)]
        if article_hls:
            source_videos = article_hls
            logger.info("Found %d article video(s) on disk", len(source_videos))

    # ── 2. Re-fetch article embeds if nothing on disk ─────────────────────
    if not user_query and not source_videos and post.get("article_url"):
        try:
            async with aiohttp.ClientSession() as _sess:
                article = await _article_source(post).scrape_article(_sess, post["article_url"])
                if article and article.pg_embeds:
                    # Try the article's own embedded videos first (HLS / VK) — collect ALL of them
                    _, hls_paths = await _scraper.download_videos(_sess, article.pg_embeds)
                    if hls_paths:
                        source_videos = hls_paths
                        logger.info("Downloaded %d article embedded video(s)", len(source_videos))
                    else:
                        # Fall back to first YouTube embed in the article
                        yt_embeds = [e for e in article.pg_embeds if e["type"] == "youtube"]
                        if yt_embeds:
                            yt_url = f"https://www.youtube.com/watch?v={yt_embeds[0]['id']}"
                            logger.info("Downloading article YouTube embed: %s", yt_url)
                            src = await _download_full_yt_video(
                                yt_url, workdir, is_url=True
                            )
                            if src:
                                source_videos = [src]
        except Exception as exc:
            logger.warning("Could not fetch article embeds: %s", exc)

    if source_videos:
        # ── Article video(s) found: cut N_CLIPS_ARTICLE random 3–4 s clips from ALL videos ──
        all_clips: list[str] = []
        for vi, src_vid in enumerate(source_videos):
            logger.info(
                "Cutting clips from article video %d/%d: %s",
                vi + 1, len(source_videos), src_vid,
            )
            prefix = f"vid{vi}_clip" if len(source_videos) > 1 else "clip"
            vid_clips = await _clips_from_source(
                src_vid, N_CLIPS_ARTICLE, workdir, float(YT_CLIP_SKIP), prefix,
            )
            all_clips.extend(vid_clips)
            logger.info(
                "Prepared %d clips from article video %d for '%s'",
                len(vid_clips), vi + 1, search_query,
            )
        clips = all_clips
        logger.info(
            "Total: prepared %d clips from %d article video(s) for '%s'",
            len(clips), len(source_videos), search_query,
        )
    else:
        # ── No article video: download ONE YT video and cut clips from it ──
        # If the user pasted a direct video link (YouTube/Shorts, Instagram Reel,
        # TikTok, VK) into the search-query field, fetch that exact video instead
        # of treating the link text as a search query.
        direct_url = user_query and bool(_DIRECT_VIDEO_URL_RE.match(search_query.strip()))
        clips: list[str] = []
        entity_queries = [q for q in (search_queries or []) if q and q.strip()]
        if direct_url:
            logger.info("Custom query is a direct video link — downloading it: %s", search_query[:100])
            yt_video = await _download_full_yt_video(
                search_query.strip(), workdir, is_url=True,
            )
            if yt_video:
                clips = await _clips_from_source(
                    yt_video, N_CLIPS_ARTICLE, workdir, float(YT_CLIP_SKIP),
                    "yt_clip",
                )
        elif entity_queries and not user_query:
            # ── Multi-entity fetch: footage PER mentioned subject ───────────
            # Prefers Shorts (used whole) or an AI-picked transcript segment
            # of a long video, only falling back to a full-video download.
            CLIPS_PER_ENTITY = 4
            logger.info(
                "Fetching footage for %d entity queries: %s",
                len(entity_queries), entity_queries,
            )
            used_ids: set[str] = set()
            for qi, q in enumerate(entity_queries):
                q_clips = await _fetch_clips_for_query(
                    q, CLIPS_PER_ENTITY, workdir, yt_skip=yt_skip,
                    clip_prefix=f"yt_clip_e{qi}", used_ids=used_ids,
                )
                logger.info("Prepared %d clips for entity query '%s'", len(q_clips), q)
                clips.extend(q_clips)
            logger.info(
                "Total: prepared %d clips from %d entity queries",
                len(clips), len(entity_queries),
            )
        else:
            logger.info(
                "No article video — fetching footage for '%s' (skip=%d)",
                search_query, yt_skip,
            )
            clips = await _fetch_clips_for_query(
                search_query, N_CLIPS_ARTICLE, workdir, yt_skip=yt_skip,
                clip_prefix="yt_clip",
            )
            logger.info(
                "Prepared %d clips for '%s'",
                len(clips), search_query,
            )

    return [], clips, workdir
