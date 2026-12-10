"""
Instagram Reels publisher via Instagram Graph API.

Flow:
  1. Upload MP4 + optional cover image to GitHub via github_uploader.
  2. Rewrite both URLs from jsDelivr to raw.githubusercontent.com:
     GitHub's origin is instantly available (no CDN propagation lag),
     and Instagram's Fwdproxy fetches it reliably. We previously hosted
     via jsDelivr to avoid Meta's 10 MB octet-stream limit, but our
     IG-optimized Reels are 720×1280 / CRF 23 ≈ 1–4 MB, well under that
     ceiling. raw.github also avoids the recurring jsDelivr edge issues
     (404 for fresh files / Fwdproxy "failed to fetch headers").
  3. Create a REELS media container with `video_url` (and `cover_url`).
  4. Poll until status == FINISHED.
  5. Publish the container.
  6. Delete the GitHub assets (if GITHUB_MEDIA_DELETE_AFTER_PUBLISH=1).

Why not resumable upload? Meta's `upload_type=resumable` endpoint only
works on graph.facebook.com with Facebook Login for Business tokens.
We use Instagram Login (graph.instagram.com), so resumable returns
`The parameter video_url is required`.

Requirements:
  - pip install aiohttp certifi
  - Instagram Business or Creator account.
  - Meta app with Instagram product and instagram_business_content_publish permission.
  - Public GitHub repo + PAT (GITHUB_MEDIA_REPO / GITHUB_MEDIA_TOKEN in .env).

Environment variables (see config.py):
  INSTAGRAM_USER_ID      — Instagram account numeric ID
  INSTAGRAM_ACCESS_TOKEN — long-lived token
"""
import asyncio
import logging
import os
import shutil
import subprocess
import tempfile

import github_uploader
from config import (
    INSTAGRAM_ACCESS_TOKEN,
    INSTAGRAM_USER_ID,
)
from meta_graph import (
    GraphClient,
    GraphEndpoint,
    cleanup_uploads,
    jsdelivr_to_raw,
    make_session,
    public_url_for,
    wait_for_url_ready,
)
from settings import settings

logger = logging.getLogger(__name__)

GRAPH_API_BASE = "https://graph.instagram.com/v21.0"

# ????????? ????/VPN ?????????? TLS-handshake ?? SNI "graph.instagram.com",
# ???? ?????? ????????? Instagram (i.instagram.com) ???????????. ??? ????????
# ? graph.instagram.com ??????????? ?????? SNI (?????????? *.instagram.com
# ?????, Host-????????? ???????? ???????). ?????? INSTAGRAM_API_SNI ?????????.
_IG_API_HOST = "graph.instagram.com"


def _endpoint() -> GraphEndpoint:
    return GraphEndpoint(
        name="Instagram",
        base=GRAPH_API_BASE,
        create_path="media",
        publish_path="media_publish",
        status_fields="status_code,status,error_message",
        error_statuses=frozenset({"ERROR"}),
        poll_interval=5,
        poll_timeout=300,
        post_as_json=True,
        sni_host=_IG_API_HOST,
        sni_override=settings.publishing.instagram_api_sni,
    )


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

# Max dimensions Instagram Reels ingester reliably accepts. Sending a 1080x1920
# MP4 currently makes Meta return a misleading "HTTP error code 413 Payload
# too large" — downscaling to 720x1280 makes their fetcher accept the video.
_IG_MAX_W = 720
_IG_MAX_H = 1280


# Target output size, kept safely under _RAW_GITHUB_OCTET_LIMIT (10 MB) so
# essentially every Reel takes the fast/reliable raw.github path instead of
# falling back to jsDelivr — which has proven to fail ~100% of the time for
# freshly-pushed >10MB files (constant 404/500/503 from Meta's Fwdproxy,
# see repo memory notes). Longer/high-motion UFC fight clips previously blew
# past 10MB under a plain unconstrained CRF 23 encode.
_IG_TARGET_BYTES = int(9.3 * 1024 * 1024)
_IG_AUDIO_KBPS = 128


def _probe_duration(path: str) -> float | None:
    """Return media duration in seconds via ffprobe, or None on failure."""
    try:
        proc = subprocess.run(
            ["ffprobe", "-v", "quiet", "-show_entries", "format=duration",
             "-of", "default=noprint_wrappers=1:nokey=1", path],
            capture_output=True, text=True, timeout=15, check=False,
        )
        val = proc.stdout.strip()
        return float(val) if val else None
    except Exception:
        return None


def _optimize_for_instagram(src_path: str) -> str:
    """
    Re-encode *src_path* with IG-friendly settings:
      • scaled to fit within 720×1280 (preserves aspect ratio, keeps even dims)
      • H.264 High @ Level 4.0, yuv420p
      • AAC stereo 44.1 kHz, 128 kbps
      • +faststart (moov before mdat)
      • random metadata (unique content hash to bypass any prior bad-cache)
      • video bitrate capped (-maxrate/-bufsize) so the output stays close to
        _IG_TARGET_BYTES regardless of motion complexity (see module docstring)
    Returns the path of a temp file the caller must delete. On any error
    (e.g. ffmpeg missing) returns *src_path* unchanged.
    """
    if shutil.which("ffmpeg") is None:
        return src_path
    fd, tmp_path = tempfile.mkstemp(suffix=".mp4", prefix="ig_opt_")
    os.close(fd)
    nonce = os.urandom(8).hex()
    # `min(iw,720)` + `-2` keeps even dimensions and never upscales.
    vf = (f"scale='min({_IG_MAX_W},iw)':'-2',"
          f"scale='-2':'min({_IG_MAX_H},ih)'")

    rate_args: list[str] = []
    duration = _probe_duration(src_path)
    if duration and duration > 0:
        target_bits = _IG_TARGET_BYTES * 8
        audio_bits = _IG_AUDIO_KBPS * 1000 * duration
        video_kbps = max(400, int((target_bits - audio_bits) / duration / 1000))
        maxrate_kbps = int(video_kbps * 1.3)
        bufsize_kbps = video_kbps * 2
        rate_args = ["-maxrate", f"{maxrate_kbps}k", "-bufsize", f"{bufsize_kbps}k"]

    try:
        proc = subprocess.run(
            ["ffmpeg", "-y", "-loglevel", "error", "-i", src_path,
             "-vf", vf,
             "-c:v", "libx264", "-profile:v", "high", "-level", "4.0",
             "-pix_fmt", "yuv420p", "-preset", "fast", "-crf", "23",
             *rate_args,
             "-c:a", "aac", "-b:a", "128k", "-ac", "2", "-ar", "44100",
             "-movflags", "+faststart",
             "-metadata", f"comment=playitnews-{nonce}",
             "-metadata", f"title=ig-{nonce}",
             tmp_path],
            check=False, capture_output=True,
        )
        if proc.returncode != 0 or not os.path.getsize(tmp_path):
            logger.warning("IG re-encode failed: %s",
                           proc.stderr.decode(errors="replace")[:300])
            try: os.remove(tmp_path)
            except OSError: pass
            return src_path
        return tmp_path
    except Exception as exc:
        logger.warning("IG re-encode exception: %s", exc)
        try: os.remove(tmp_path)
        except OSError: pass
        return src_path


async def publish_reel(
    video_path: str,
    caption: str,
    *,
    user_id: str | None = None,
    access_token: str | None = None,
    cover_image_path: str | None = None,
) -> str:
    """
    Publish *video_path* as an Instagram Reel.

    Pass *user_id* / *access_token* to publish to a non-default account;
    otherwise defaults to INSTAGRAM_USER_ID / INSTAGRAM_ACCESS_TOKEN.
    Pass *cover_image_path* to set a custom Reels cover. Returns the
    published media ID on success.
    """
    uid = user_id or INSTAGRAM_USER_ID
    tok = access_token or INSTAGRAM_ACCESS_TOKEN
    if not (uid and tok):
        raise RuntimeError(
            "Instagram credentials not configured. "
            "Set INSTAGRAM_USER_ID and INSTAGRAM_ACCESS_TOKEN in .env"
        )
    if not os.path.exists(video_path):
        raise RuntimeError(f"Video file not found: {video_path}")

    # Re-encode for Instagram (scale ≤ 720×1280, faststart, vanilla H.264/AAC,
    # random metadata for unique content hash). Sending 1080×1920 currently
    # makes Meta's ingest fetcher reject with a misleading "413 Payload too
    # large", even though the file is small.
    upload_video_path = await asyncio.to_thread(_optimize_for_instagram, video_path)
    optimized_tmp = upload_video_path if upload_video_path != video_path else None

    # Upload video to GitHub. Use raw.githubusercontent.com directly
    # (GitHub origin) — it's instantly available and doesn't suffer
    # jsDelivr's edge propagation issues / Fwdproxy 500s. raw.github
    # serves with `Content-Type: application/octet-stream` which Meta
    # rejects above ~10 MB; for files over that limit we fall back to
    # the original jsDelivr URL (which sets Content-Type: video/mp4).
    logger.info("Uploading video to GitHub...")
    jsd_video_url, video_repo_path = await asyncio.to_thread(
        github_uploader.upload, upload_video_path
    )
    video_size = os.path.getsize(upload_video_path)
    video_url = public_url_for(jsd_video_url, video_size)
    logger.info("Public video URL (%s, %.2f MB): %s",
                "raw" if video_url != jsd_video_url else "jsDelivr > raw limit",
                video_size / (1024 * 1024), video_url)

    # Cover image: tiny, always serve via raw.github (origin = no lag).
    cover_url: str | None = None
    cover_repo_path: str | None = None
    if cover_image_path and os.path.exists(cover_image_path):
        try:
            jsd_url, cover_repo_path = await asyncio.to_thread(
                github_uploader.upload, cover_image_path
            )
            cover_url = jsdelivr_to_raw(jsd_url)
            logger.info("Public cover URL: %s", cover_url)
        except Exception as exc:
            logger.warning("Cover upload failed (continuing without cover): %s", exc)

    payload: dict = {"media_type": "REELS", "video_url": video_url, "caption": caption}
    if cover_url:
        payload["cover_url"] = cover_url

    endpoint = _endpoint()
    last_exc: Exception = RuntimeError("No attempts made")
    media_id: str | None = None
    try:
        for attempt in range(1, 4):
            async with make_session(endpoint) as session:
                client = GraphClient(endpoint, uid, tok, session)
                try:
                    # Verify the public URL is actually fetchable before asking
                    # Meta to ingest it. A fresh jsDelivr URL that hasn't
                    # propagated would otherwise make the container hang for the
                    # full 300 s poll timeout.
                    await wait_for_url_ready(session, video_url)

                    logger.info("Creating Instagram container (attempt %d/3)…", attempt)
                    media_id = await client.publish(payload)
                    logger.info("Published Instagram Reel, media_id=%s", media_id)
                    return media_id

                except RuntimeError as exc:
                    last_exc = exc
                    msg = str(exc).lower()
                    if "oauthexception" in msg or "access token" in msg or "error_subcode" in msg:
                        raise
                    transient_markers = (
                        "something went wrong", "please retry", "container",
                        "could not be fetched", "media could not be fetched",
                        "не удалось скачать", "payload too large",
                        "http error code 4", "http error code 5",
                        "timeout", "connection",
                        "fwdproxy", "fetch headers",
                    )
                    if any(m in msg for m in transient_markers):
                        logger.warning("Instagram transient error (attempt %d/3): %s",
                                       attempt, exc)
                        if attempt < 3:
                            await asyncio.sleep(10 * attempt)
                        continue
                    raise

        raise last_exc
    finally:
        if media_id is not None:
            await cleanup_uploads([video_repo_path, cover_repo_path or ""])
        if optimized_tmp:
            try:
                os.remove(optimized_tmp)
            except OSError:
                pass
