"""
Video generation for TikTok / Reels / Shorts.

Pipeline:
  AI script → TTS voice (edge-tts / Gemini TTS) + word-level subtitles →
  collect footage (article video, local FOOTAGE DATABASE scene-matched to the
  script, or YouTube search clips + Pixabay stock fill) → ffmpeg slideshow +
  audio + burned-in subtitles → mp4

Output: 1080 × 1920 portrait video (~18–25 s target for max retention).

Layout:
    common      constants, subprocess / ffmpeg helpers, encoder detection
    tts/        gemini (backend), timing (word timings), translit, synth (entry points)
    subtitles   VTT parsing, PIL rendering, hook card
    clips/      youtube (yt-dlp), vision (Gemini verify), scoring (smart cuts),
                fetch (collect clips for a post), footage (local footage DB)
    assemble    ffmpeg assembly
    pipeline    create_short_video()

Public API (re-exported here):
    create_short_video, fetch_footage_clips, download_full_yt_video,
    synthesize_gemini_tts_standalone, GEMINI_VOICE_NAMES, GEMINI_VOICE_INFO,
    get_voice_sample, GEMINI_TTS_VOICE_EN, GEMINI_TTS_VOICE_RU, TTS_BACKEND, HOOK_CARD_SEC
"""
from video.common import HOOK_CARD_SEC
from video.tts.gemini import GEMINI_TTS_VOICE_EN, GEMINI_TTS_VOICE_RU, TTS_BACKEND
from video.tts.synth import (
    GEMINI_VOICE_INFO, GEMINI_VOICE_NAMES, get_voice_sample, synthesize_gemini_tts_standalone,
)
from video.clips.youtube import _download_full_yt_video as download_full_yt_video
from video.clips.fetch import fetch_footage_clips
from video.pipeline import create_short_video

__all__ = [
    "HOOK_CARD_SEC",
    "TTS_BACKEND",
    "GEMINI_TTS_VOICE_EN",
    "GEMINI_TTS_VOICE_RU",
    "GEMINI_VOICE_NAMES",
    "GEMINI_VOICE_INFO",
    "get_voice_sample",
    "synthesize_gemini_tts_standalone",
    "download_full_yt_video",
    "fetch_footage_clips",
    "create_short_video",
]
