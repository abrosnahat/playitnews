"""Standalone Gemini TTS tool ("paste text → generate voice")."""
from __future__ import annotations

import logging

from flask import Blueprint, jsonify, request, send_file

import video
from services.common import run_async
from web._util import error

bp = Blueprint("tts", __name__)
logger = logging.getLogger(__name__)


@bp.route("/api/tts/voices")
def api_tts_voices():
    """List Gemini TTS voices (name, gender, style) + the configured EN/RU defaults."""
    return jsonify({
        "voices": [
            {"name": n, "gender": video.GEMINI_VOICE_INFO[n][0], "style": video.GEMINI_VOICE_INFO[n][1]}
            for n in video.GEMINI_VOICE_NAMES
        ],
        "default_en": video.GEMINI_TTS_VOICE_EN,
        "default_ru": video.GEMINI_TTS_VOICE_RU,
    })


@bp.route("/api/tts/sample")
def api_tts_sample():
    """Short cached audio preview of a voice (generated on first request)."""
    voice = (request.args.get("voice") or "").strip()
    lang = (request.args.get("lang") or "en").strip().lower()
    if voice not in video.GEMINI_VOICE_INFO:
        return error("unknown voice", 404)
    try:
        path = run_async(video.get_voice_sample(voice, lang))
    except Exception as exc:
        logger.exception("Voice sample generation failed")
        return error(str(exc), 500)
    return send_file(path, mimetype="audio/wav", conditional=True)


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
            video.synthesize_gemini_tts_standalone(text, voice=voice, lang=lang)
        )
    except Exception as exc:
        logger.exception("Standalone TTS generation failed")
        return error(str(exc), 500)
    return jsonify({"success": True, "audio_path": audio_path})
