"""Standalone Gemini TTS tool ("paste text → generate voice")."""
from __future__ import annotations

import logging

from flask import Blueprint, jsonify, request

import video_generator
from services.common import run_async
from web._util import error

bp = Blueprint("tts", __name__)
logger = logging.getLogger(__name__)


@bp.route("/api/tts/voices")
def api_tts_voices():
    """List available Gemini TTS voice names + the configured EN/RU defaults."""
    return jsonify({
        "voices": video_generator.GEMINI_VOICE_NAMES,
        "default_en": video_generator.GEMINI_TTS_VOICE_EN,
        "default_ru": video_generator.GEMINI_TTS_VOICE_RU,
    })


@bp.route("/api/tts/generate", methods=["POST"])
def api_tts_generate():
    """Synthesize speech from arbitrary pasted text via Gemini TTS."""
    body = request.get_json(silent=True) or {}
    text = (body.get("text") or "").strip()
    if not text:
        return error("text is required")
    if len(text) > 5000:
        return error("text is too long (max 5000 characters)")

    lang = (body.get("lang") or "en").strip().lower()
    voice = (body.get("voice") or "").strip() or None
    try:
        audio_path = run_async(
            video_generator.synthesize_gemini_tts_standalone(text, voice=voice, lang=lang)
        )
    except Exception as exc:
        logger.exception("Standalone TTS generation failed")
        return error(str(exc), 500)
    return jsonify({"success": True, "audio_path": audio_path})
