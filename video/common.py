"""Shared constants and subprocess / ffmpeg helpers for the video package."""
from __future__ import annotations

import asyncio
import logging
import os
import subprocess

from settings import settings
import config as _config
import sources as _sources


logger = logging.getLogger(__name__)


def _article_source(post: dict):
    """Per-project news source (sources.py) used to re-scrape a post's article."""
    return _sources.get_source(_config.get_project(post.get("project")).get("source"))


VID_W = 1080
VID_H = 1920
VID_FPS = 30

# ---------------------------------------------------------------------------
# Gemini TTS backend (optional replacement for edge-tts).
#
# Set TTS_BACKEND=gemini in .env to route TTS through Gemini TTS models. The
# free tier at aistudio.google.com is sufficient for this pipeline (≤10 shorts
# / day, ~25 s each — well under 50 RPD and 10 RPM limits).
#
# Model: gemini-3.8-flash-tts (stable; Interactions API, google-genai >= 2.25).
# The text is a verbatim transcript — delivery directions go into
# `speech_metadata.style`, never into the text itself. Unary responses are
# complete WAV files (24 kHz mono 16-bit) with a RIFF header.
#
# All 30 voices are language-agnostic; the model detects the transcript
# language automatically. Recommended picks for news shorts:
#   EN — Schedar (even/dj), Kore (firm), Puck (upbeat)
#   RU — Kore (neutral), Schedar (even), Sulafat (warm)
# ---------------------------------------------------------------------------
try:
    from google import genai as _genai
    from google.genai import types as _gtypes
    _GENAI_OK = True
except Exception:                                          # noqa: BLE001
    _GENAI_OK = False

# Opening hook card: a big headline (2–4 words, from the thumbnail-hook prompt)
# burned over the first HOOK_CARD_SEC seconds of the video. Gives the viewer a
# reason to stay before the narration even gets going. 0 disables.
HOOK_CARD_SEC = settings.video.hook_card_sec
_HOOK_FADE_SEC = 0.3

MAX_SEGMENT_SEC = 4.0   # hard cap on any single shot / cut clip, in seconds

# CapCut «HD-питомец»-style grade: a touch more contrast / saturation / warmth
# plus mild sharpening. Applied once to the concatenated video (before the
# subtitle overlay, so text stays untouched). Disable with VIDEO_HD_FILTER=0.
HD_FILTER_VF = (
    "eq=contrast=1.08:saturation=1.2:brightness=0.02:gamma=1.04,"
    "colorbalance=rs=0.03:gs=0.01:bs=-0.03:rm=0.02:bm=-0.02,"
    "unsharp=5:5:0.9:5:5:0.0"
)

# ---------------------------------------------------------------------------
# Generic subprocess helper
# ---------------------------------------------------------------------------

def _run(args: list[str], cwd: str | None = None, timeout: int = 120) -> bool:
    """Run a command, return True on success."""
    try:
        # Extend PATH so yt-dlp can find JS runtimes (deno, node) for n-challenge solving.
        _env = os.environ.copy()
        if os.name != "nt":
            _extra_paths = [
                "/opt/homebrew/bin",                                      # deno (macOS Homebrew)
                "/usr/local/bin",
                os.path.expanduser("~/.nvm/versions/node/v20.19.5/bin"), # node (nvm)
            ]
            _env["PATH"] = os.pathsep.join(_extra_paths) + os.pathsep + _env.get("PATH", "")
        result = subprocess.run(
            args,
            capture_output=True,
            text=True,
            timeout=timeout,
            cwd=cwd,
            env=_env,
        )
        # yt-dlp exits with 101 when --max-downloads limit is reached — treat as success
        if result.returncode not in (0, 101):
            logger.error("Command failed [%s] (rc=%d): %s", args[0], result.returncode, result.stderr[-600:])
            return False
        if result.stderr:
            logger.debug("Command stderr [%s]: %s", args[0], result.stderr[-400:])
        return True
    except subprocess.TimeoutExpired:
        logger.error("Command timed out: %s", args[:3])
        return False
    except FileNotFoundError:
        logger.error("Command not found: %s — please install it", args[0])
        return False
    except Exception as exc:
        logger.error("Command error (%s): %s", args[0], exc)
        return False


async def _run_async(args: list[str], cwd: str | None = None, timeout: int = 160) -> bool:
    """Async wrapper for _run (runs in thread pool to not block the event loop)."""
    return await asyncio.to_thread(_run, args, cwd, timeout)


def _run_capture(args: list[str], timeout: int = 120) -> str:
    """Run a command and return its captured stdout (empty string on failure).
    Used where we need the JSON output of a command (e.g. yt-dlp --dump-json),
    as opposed to `_run`, which only reports success/failure."""
    try:
        _env = os.environ.copy()
        if os.name != "nt":
            _extra_paths = [
                "/opt/homebrew/bin",
                "/usr/local/bin",
                os.path.expanduser("~/.nvm/versions/node/v20.19.5/bin"),
            ]
            _env["PATH"] = os.pathsep.join(_extra_paths) + os.pathsep + _env.get("PATH", "")
        result = subprocess.run(
            args, capture_output=True, text=True, timeout=timeout, env=_env,
        )
        if result.returncode not in (0, 101) and not result.stdout:
            logger.warning("Command failed [%s] (rc=%d): %s", args[0], result.returncode, result.stderr[-400:])
        return result.stdout or ""
    except Exception as exc:
        logger.warning("Command capture error (%s): %s", args[0] if args else "?", exc)
        return ""


async def _run_capture_async(args: list[str], timeout: int = 120) -> str:
    """Async wrapper for _run_capture (runs in thread pool)."""
    return await asyncio.to_thread(_run_capture, args, timeout)


# ---------------------------------------------------------------------------
# Hardware H.264 encoder auto-detection
#
# Falls back to libx264. On Windows 11 with a modern GPU this typically gives
# a 4-10× speed-up over CPU encoding for our slideshow / composite passes.
# Override with VIDEO_ENCODER env var:
#   VIDEO_ENCODER=libx264|h264_nvenc|h264_qsv|h264_amf
# ---------------------------------------------------------------------------

def _probe_encoder(name: str) -> bool:
    """Try a 1-frame encode to confirm the encoder actually works on this host."""
    try:
        proc = subprocess.run(
            [
                "ffmpeg", "-hide_banner", "-loglevel", "error",
                # 320×240 — NVENC requires at least 145×49, AMF/QSV have similar
                # minimums, so 64×64 is too small for a generic probe.
                "-f", "lavfi", "-i", "color=size=320x240:rate=1:duration=1",
                "-c:v", name, "-frames:v", "1", "-f", "null", "-",
            ],
            capture_output=True, text=True, timeout=15,
        )
        return proc.returncode == 0
    except Exception:
        return False


def _detect_h264_encoder() -> str:
    override = settings.video.encoder_override
    if override:
        return override
    try:
        out = subprocess.run(
            ["ffmpeg", "-hide_banner", "-encoders"],
            capture_output=True, text=True, timeout=10,
        ).stdout
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return "libx264"
    # NVIDIA → Intel → AMD priority; NVENC is usually fastest and highest quality.
    for name in ("h264_nvenc", "h264_qsv", "h264_amf"):
        if name in out and _probe_encoder(name):
            return name
    return "libx264"


_SELECTED_ENCODER = _detect_h264_encoder()
logger.info("Video encoder: %s", _SELECTED_ENCODER)


def _video_encoder_args(crf: int = 23, preset: str = "fast") -> list[str]:
    """Return ffmpeg args for the H.264 video encoder.

    Maps libx264's `-crf` to the equivalent quality knob on each HW encoder.
    """
    enc = _SELECTED_ENCODER
    if enc == "h264_nvenc":
        # p1=fastest..p7=slowest. p4 ≈ libx264 'medium'; use VBR HQ + CQ.
        return [
            "-c:v", "h264_nvenc",
            "-preset", "p4",
            "-tune", "hq",
            "-rc", "vbr",
            "-cq", str(crf),
            "-b:v", "0",
        ]
    if enc == "h264_qsv":
        return [
            "-c:v", "h264_qsv",
            "-preset", "faster",
            "-global_quality", str(crf),
            "-look_ahead", "0",
        ]
    if enc == "h264_amf":
        return [
            "-c:v", "h264_amf",
            "-quality", "speed",
            "-rc", "cqp",
            "-qp_i", str(crf),
            "-qp_p", str(crf),
        ]
    # CPU fallback. -threads 0 = auto.
    return ["-c:v", "libx264", "-crf", str(crf), "-preset", preset, "-threads", "0"]


# ---------------------------------------------------------------------------
# Audio helpers
# ---------------------------------------------------------------------------

def _get_audio_duration(path: str) -> float:
    """Return media duration in seconds via ffprobe; 0.0 (logged) on error."""
    try:
        result = subprocess.run(
            [
                "ffprobe", "-v", "quiet",
                "-show_entries", "format=duration",
                "-of", "default=noprint_wrappers=1:nokey=1",
                path,
            ],
            capture_output=True, text=True, timeout=15,
        )
        val = result.stdout.strip()
        if val:
            return float(val)
        logger.warning("ffprobe returned no duration for %s", path)
    except Exception as exc:
        logger.warning("ffprobe failed for %s: %s", path, exc)
    return 0.0
