"""ffprobe helpers and Telegram-safe video preparation."""
from __future__ import annotations

import json
import logging
import os
import subprocess

from config import TG_MAX_BYTES

logger = logging.getLogger(__name__)

# Video codecs that play reliably in Telegram clients (iOS, Android, web).
# AV1, VP9, HEVC etc. often produce a black screen with audio only on iOS/web.
TG_SAFE_VIDEO_CODECS = {"h264", "avc1"}


def _ffprobe_json(args: list[str], timeout: int = 10) -> dict:
    r = subprocess.run(["ffprobe", "-v", "quiet", *args, "-of", "json"],
                       capture_output=True, text=True, timeout=timeout)
    return json.loads(r.stdout or "{}")


def probe_video_codec(path: str) -> str:
    """Return the video codec name (e.g. 'h264', 'av1', 'vp9'), or '' on failure."""
    try:
        s = _ffprobe_json(["-select_streams", "v:0", "-show_entries", "stream=codec_name", path])
        return (s.get("streams", [{}])[0].get("codec_name") or "").lower()
    except Exception:
        return ""


def probe_video_dims(path: str):
    """Return (width, height) of a video using ffprobe, or (None, None) on failure."""
    try:
        s = _ffprobe_json(["-select_streams", "v:0", "-show_entries", "stream=width,height", path])
        st = s.get("streams", [{}])[0]
        return st.get("width"), st.get("height")
    except Exception:
        return None, None


def probe_duration(path: str) -> float:
    try:
        s = _ffprobe_json(["-show_entries", "format=duration", path], timeout=15)
        return float(s.get("format", {}).get("duration", 0) or 0)
    except Exception:
        return 0.0


def transcode_to_h264(src: str, max_mb: int = 45) -> str:
    """Re-encode video to H.264 / yuv420p / AAC so Telegram plays it back correctly.

    Targets ~`max_mb` MB so the result also fits Telegram's 50 MB limit.
    Returns the path to the new file, or the original path if ffmpeg fails.
    """
    duration = probe_duration(src)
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
    result = subprocess.run(cmd, capture_output=True, timeout=600)
    if result.returncode == 0 and os.path.exists(out) and os.path.getsize(out) < TG_MAX_BYTES:
        logger.info("Transcoded %s → %s (%.1fMB)", src, out, os.path.getsize(out) / 1024 / 1024)
        return out
    logger.warning("Transcode failed for %s, returncode=%s stderr=%s",
                   src, result.returncode,
                   result.stderr[-500:].decode(errors="ignore") if result.stderr else "")
    return src


def prepare_videos_for_tg(raw_paths: list, post_id: int | None = None) -> list:
    """Return videos ready for Telegram: must be H.264 and ≤ TG_MAX_BYTES.

    - Anything not H.264 (AV1, VP9, HEVC, ...) is transcoded — Telegram clients
      otherwise play audio with a black screen.
    - Anything still over the limit after transcode/compression is dropped.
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
        codec = probe_video_codec(vp)
        size_mb = os.path.getsize(vp) / 1024 / 1024
        needs_transcode = codec not in TG_SAFE_VIDEO_CODECS
        too_large = os.path.getsize(vp) > TG_MAX_BYTES
        if needs_transcode or too_large:
            reason = []
            if needs_transcode:
                reason.append(f"codec={codec or 'unknown'}")
            if too_large:
                reason.append(f"size={size_mb:.1f}MB")
            logger.info("Post #%s: transcoding %s to H.264 (%s)", post_id, vp, ", ".join(reason))
            vp = transcode_to_h264(vp, max_mb=45)
        if os.path.exists(vp) and os.path.getsize(vp) <= TG_MAX_BYTES:
            out.append(vp)
        else:
            logger.warning("Post #%s: skipping video %s — could not prepare for Telegram", post_id, vp)
    return out
