"""yt-dlp: full downloads, search, transcript cues, segment downloads."""
from __future__ import annotations

import json
import logging
import os
import tempfile

from config import YT_MAX_FILESIZE
from settings import settings
from video.common import _run_async, _run_capture_async
from video.subtitles import _parse_vtt_cues

logger = logging.getLogger(__name__)


# yt-dlp cookie arguments — passes browser cookies to bypass YouTube bot check.
#
# Chrome on Windows locks its cookie DB while the browser is running, which makes
# `--cookies-from-browser chrome` fail with "Could not copy Chrome cookie database"
# (yt-dlp/yt-dlp#7271). To work around that, allow overriding via env:
#   YT_COOKIES_FILE     — path to an exported cookies.txt (preferred on Windows)
#   YT_COOKIES_BROWSER  — browser name for --cookies-from-browser (default: chrome)
_YT_COOKIE_ARGS = settings.video.yt_cookie_args

# YouTube extractor args: player_client намеренно не задаём — явный
# tv_downgraded,web_safari даёт "The page needs to be reloaded" с cookies;
# клиенты по умолчанию у yt-dlp работают.
_YT_EXTRACTOR_ARGS: list[str] = []

# Sleep between requests to avoid YouTube rate-limiting / bot detection
_YT_SLEEP_ARGS = ["--sleep-requests", "1", "--sleep-interval", "2"]


# ---------------------------------------------------------------------------
# YouTube footage via yt-dlp
# ---------------------------------------------------------------------------

async def _download_multiple_yt_videos(
    search_query: str,
    count: int,
    workdir: str,
    skip: int = 0,
) -> list[str]:
    """
    Download *count* full YouTube videos (no time-slicing) for *search_query*.
    Uses a single yt-dlp call for efficiency.
    Returns a list of local .mp4/.webm/.mkv paths (may be fewer than *count*
    if some downloads fail or exceed the file-size limit).
    """
    clips_dir = os.path.join(workdir, "yt_full")
    os.makedirs(clips_dir, exist_ok=True)

    _FMT = (
        "bestvideo[height=720][ext=mp4]/bestvideo[height<=720][ext=mp4]"
        "/bestvideo[height<=720]/bestvideo[ext=mp4]/bestvideo/best"
    )

    fetch_count = count + skip + 2
    ydl_args = [
        "yt-dlp",
        "--no-playlist", "--no-warnings",
        "--ignore-errors",
        "--match-filters", "live_status=not_live",  # skip premieres (is_upcoming) and live streams
        *_YT_COOKIE_ARGS,
        *_YT_EXTRACTOR_ARGS,
        *_YT_SLEEP_ARGS,
        "--format", _FMT,
        "--max-filesize", f"{YT_MAX_FILESIZE}M",
        "--max-downloads", str(count + skip),
        "--output", os.path.join(clips_dir, "%(autonumber)s.%(ext)s"),
        f"ytsearch{fetch_count}:{search_query}",
    ]

    logger.info(
        "Downloading %d full YT videos for '%s' (skip=%d)", count, search_query, skip
    )
    ok = await _run_async(ydl_args, timeout=360 * (count + 1))
    if not ok:
        logger.warning("yt-dlp finished with error — checking partial downloads")

    all_paths = sorted(
        os.path.join(clips_dir, f)
        for f in os.listdir(clips_dir)
        if f.endswith((".mp4", ".webm", ".mkv")) and not f.endswith(".part")
    )
    result = [p for p in all_paths[skip:][:count] if os.path.getsize(p) > 10 * 1024]
    logger.info("Downloaded %d full YT videos for '%s'", len(result), search_query)
    return result


async def _download_full_yt_video(
    url_or_search: str,
    workdir: str,
    skip: int = 0,
    is_url: bool = False,
) -> str | None:
    """
    Download a single full YouTube video (no time slicing).
    For search queries, picks the (skip+1)-th result for regeneration diversity.
    Returns local .mp4/.mkv path or None on failure.

    Uses a FRESH subdirectory per call (never a shared one) — this function
    may now be called several times against the same ``workdir`` (once per
    Shorts candidate, once per fallback attempt, etc.), and a shared output
    folder previously let a later call silently pick up a stale/unrelated
    file left behind by an earlier call (or by `_download_yt_segment`).
    """
    clips_dir = tempfile.mkdtemp(dir=workdir, prefix="src_")

    # Prefer 720p mp4 to avoid YouTube n-challenge throttling on higher formats;
    # fall back to merged 'best' (always available without n-challenge). Used
    # for bulk ytsearch downloads, where 720p is plenty for cut-up gameplay clips.
    _FMT = ("bestvideo[height=720][ext=mp4]/bestvideo[height<=720][ext=mp4]"
            "/bestvideo[height<=720]/bestvideo[ext=mp4]/bestvideo/best")

    # A direct link (is_url=True) is a single, deliberately-chosen video —
    # e.g. a pasted YouTube Short/Reel/TikTok URL — so fetch it at the highest
    # resolution available instead of the 720p cap used for bulk search results.
    _FMT_URL = "bestvideo[ext=mp4]/bestvideo/best[ext=mp4]/best"

    if is_url:
        ydl_args = [
            "yt-dlp",
            "--no-playlist", "--no-warnings", "--force-overwrites",
            *_YT_COOKIE_ARGS,
            *_YT_EXTRACTOR_ARGS,
            "--format", _FMT_URL,
            "--max-filesize", f"{YT_MAX_FILESIZE}M",
            "--output", os.path.join(clips_dir, "source.%(ext)s"),
            url_or_search,
        ]
    else:
        fetch_count = skip + 3
        ydl_args = [
            "yt-dlp",
            "--no-playlist", "--no-warnings", "--force-overwrites",
            "--ignore-errors",
            "--match-filters", "live_status=not_live",  # skip premieres (is_upcoming) and live streams
            *_YT_COOKIE_ARGS,
            *_YT_EXTRACTOR_ARGS,
            *_YT_SLEEP_ARGS,
            "--format", _FMT,
            "--max-filesize", f"{YT_MAX_FILESIZE}M",
            "--max-downloads", str(skip + 1),
            "--output", os.path.join(clips_dir, "%(autonumber)s.%(ext)s"),
            f"ytsearch{fetch_count}:{url_or_search}",
        ]

    logger.info(
        "Downloading full YT video: '%s' (is_url=%s, skip=%d)",
        url_or_search[:80], is_url, skip,
    )
    ok = await _run_async(ydl_args, timeout=360)
    if not ok:
        logger.warning("yt-dlp finished with error — checking partial downloads")

    dir_contents = os.listdir(clips_dir)
    logger.info("clips_dir contents after yt-dlp: %s", dir_contents)
    all_paths = sorted(
        os.path.join(clips_dir, f)
        for f in dir_contents
        if f.endswith((".mp4", ".webm", ".mkv")) and not f.endswith(".part")
    )
    if not all_paths:
        logger.warning("No video file found after yt-dlp for '%s'", url_or_search[:60])
        return None

    # For search with skip, the last downloaded file = the skip-th search result
    chosen = all_paths[-1]
    if os.path.getsize(chosen) < 10 * 1024:  # < 10 KB → probably broken
        logger.warning("Downloaded video too small: %s", chosen)
        return None

    logger.info(
        "Full YT video ready: %s (%.1f MB)",
        os.path.basename(chosen), os.path.getsize(chosen) / 1024 / 1024,
    )
    return chosen


# ---------------------------------------------------------------------------
# Metadata-only YouTube search + AI-picked segment download
#
# Instead of always downloading a whole matched video and randomly cutting a
# few seconds out of it, we can (a) search YouTube Shorts too — a short is
# already a complete, relevant moment, no cutting needed — and (b) for
# longer videos, fetch just the auto-generated transcript first (tiny,
# skip-download), ask the LLM which timestamp range best matches what we're
# looking for, and download ONLY that section via yt-dlp --download-sections.
# Falls back to the old "download the whole video" behaviour whenever a step
# fails (no transcript available, AI pick fails, etc.).
# ---------------------------------------------------------------------------

# A duration at/under this is treated like a YouTube Short/Reel/TikTok —
# used whole, no segment-picking needed (mirrors _SHORT_VIDEO_THRESHOLD below).
_SHORTS_MAX_DURATION = 90.0
# Padding (s) added around an AI-picked transcript segment before download,
# so the cut doesn't start/end mid-sentence.
_SEGMENT_PAD = 1.5

# Extra extractor-arg (search/tab pages only) that makes yt-dlp include an
# APPROXIMATE upload timestamp for each flat search result (parsed from the
# relative "N days/weeks ago" text on the results page) at no extra network
# cost — lets us prefer fresher footage without a full per-video metadata
# fetch. Harmless to pass alongside the youtube: extractor-args (different
# extractor namespace).
_YT_SEARCH_EXTRACTOR_ARGS = ["--extractor-args", "youtubetab:approximate_date"]


async def _search_yt_candidates(query: str, count: int = 6) -> list[dict]:
    """
    Search YouTube for *query* and return lightweight metadata WITHOUT
    downloading anything: [{"id","url","title","duration","timestamp"}, ...]
    in search-rank order. ``duration`` may be None if yt-dlp couldn't
    determine it from the flat search listing (callers should treat that as
    "long-form, unknown"). ``timestamp`` (unix seconds, or None) is an
    APPROXIMATE upload date parsed by yt-dlp from the results page — good
    enough to rank "is this fresh" without extra requests.
    """
    args = [
        "yt-dlp",
        "--flat-playlist", "--dump-json", "--no-warnings",
        "--ignore-errors",
        "--match-filters", "live_status=not_live",
        *_YT_COOKIE_ARGS, *_YT_EXTRACTOR_ARGS, *_YT_SEARCH_EXTRACTOR_ARGS, *_YT_SLEEP_ARGS,
        f"ytsearch{count}:{query}",
    ]
    out = await _run_capture_async(args, timeout=90)
    candidates: list[dict] = []
    for line in out.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            e = json.loads(line)
        except Exception:
            continue
        vid = e.get("id")
        if not vid:
            continue
        url = e.get("url") or f"https://www.youtube.com/watch?v={vid}"
        duration = e.get("duration")
        try:
            duration = float(duration) if duration is not None else None
        except (TypeError, ValueError):
            duration = None
        timestamp = e.get("timestamp")
        try:
            timestamp = float(timestamp) if timestamp is not None else None
        except (TypeError, ValueError):
            timestamp = None
        candidates.append({
            "id": vid, "url": url,
            "title": e.get("title") or "",
            "duration": duration,
            "timestamp": timestamp,
        })
    return candidates


async def _fetch_yt_transcript_cues(
    video_url: str, workdir: str, langs: tuple[str, ...] = ("ru", "en"),
) -> list[tuple[float, float, str]] | None:
    """
    Download only the auto-generated captions (no video) for *video_url* and
    parse them into [(start_sec, end_sec, text), ...]. Tries each language in
    *langs* until one yields captions. Returns None if no captions exist.
    """
    sub_dir = tempfile.mkdtemp(dir=workdir, prefix="subs_")
    for lang in langs:
        out_tmpl = os.path.join(sub_dir, f"sub.%(ext)s")
        args = [
            "yt-dlp", "--no-playlist", "--no-warnings", "--skip-download",
            "--write-auto-sub", "--sub-lang", lang, "--sub-format", "vtt",
            *_YT_COOKIE_ARGS, *_YT_EXTRACTOR_ARGS,
            "-o", out_tmpl,
            video_url,
        ]
        await _run_async(args, timeout=90)
        vtt_files = [f for f in os.listdir(sub_dir) if f.endswith(".vtt")]
        if vtt_files:
            cues = _parse_vtt_cues(os.path.join(sub_dir, vtt_files[0]))
            if cues:
                logger.info("Fetched %d transcript cues (%s) for %s", len(cues), lang, video_url)
                return cues
        # Clean up before trying the next language.
        for f in vtt_files:
            try:
                os.remove(os.path.join(sub_dir, f))
            except OSError:
                pass
    logger.info("No usable auto-captions found for %s", video_url)
    return None


async def _download_yt_segment(
    video_url: str, start: float, end: float, workdir: str, out_name: str = "segment",
) -> str | None:
    """
    Download ONLY the [start, end] section (seconds) of *video_url* via
    yt-dlp --download-sections, instead of the whole video. Returns the local
    file path, or None on failure.

    Uses a fresh subdirectory per call — this can be invoked repeatedly with
    the same ``out_name`` (one per entity query, tried against several
    candidate videos), and yt-dlp skips re-downloading when the destination
    file already exists, which previously caused every retry to silently
    reuse the FIRST candidate's (stale) file instead of the new one.
    """
    clips_dir = tempfile.mkdtemp(dir=workdir, prefix="seg_")
    _FMT = ("bestvideo[height=720][ext=mp4]/bestvideo[height<=720][ext=mp4]"
            "/bestvideo[height<=720]/bestvideo[ext=mp4]/bestvideo/best")
    section = f"*{max(0.0, start):.2f}-{end:.2f}"
    out_tmpl = os.path.join(clips_dir, f"{out_name}.%(ext)s")
    args = [
        "yt-dlp", "--no-playlist", "--no-warnings", "--force-overwrites",
        *_YT_COOKIE_ARGS, *_YT_EXTRACTOR_ARGS,
        "--format", _FMT,
        "--max-filesize", f"{YT_MAX_FILESIZE}M",
        "--download-sections", section,
        "--force-keyframes-at-cuts",
        "-o", out_tmpl,
        video_url,
    ]
    logger.info("Downloading YT segment %s from %s", section, video_url)
    ok = await _run_async(args, timeout=150)
    if not ok:
        logger.warning("yt-dlp segment download reported an error for %s", video_url)
    matches = [
        os.path.join(clips_dir, f) for f in os.listdir(clips_dir)
        if f.startswith(out_name) and f.endswith((".mp4", ".webm", ".mkv")) and not f.endswith(".part")
    ]
    if not matches:
        logger.warning("No segment file produced for %s (%s)", video_url, section)
        return None
    path = matches[0]
    if os.path.getsize(path) < 10 * 1024:
        logger.warning("Downloaded segment too small: %s", path)
        return None
    logger.info("YT segment ready: %s (%.1f MB)", os.path.basename(path), os.path.getsize(path) / 1024 / 1024)
    return path
