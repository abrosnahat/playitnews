"""Gemini TTS backend (Interactions API) with key rotation and model fallback."""
from __future__ import annotations

import asyncio
import logging
import os

from settings import settings
import config as _config
import gemini_keys
from video.common import _genai, _gtypes, _run

logger = logging.getLogger(__name__)


# Max seconds to wait for one Gemini TTS request (normally ~10 s). The
# Interactions API does NOT return HTTP 429 when a key's free-tier daily quota
# is exhausted — it just hangs — so a timeout is treated like a quota error
# and the next GEMINI_API_KEY_N is tried.
_GEMINI_TTS_TIMEOUT_S = settings.tts.gemini_timeout_s

# Free tier allows only ~10 requests/day per key for gemini-3.8-flash-tts. When
# every key is exhausted, fall back to the lite model (separate, larger quota)
# and skip the primary model for a while so videos don't wait ~45 s per key.
_GEMINI_TTS_FALLBACK_MODEL = settings.tts.gemini_fallback_model
_GEMINI_TTS_COOLDOWN_S = 3600.0
_gemini_tts_primary_dead_until = 0.0


async def _gemini_tts_generate(text: str, chosen_voice: str, style: str, max_retries: int) -> bytes:
    """Synthesize via GEMINI_TTS_MODEL; if all keys are quota-exhausted/hung,
    fall back to GEMINI_TTS_FALLBACK_MODEL. Returns WAV bytes."""
    global _gemini_tts_primary_dead_until
    import time as _time

    fallback = _GEMINI_TTS_FALLBACK_MODEL.strip()
    can_fallback = bool(fallback) and fallback != GEMINI_TTS_MODEL
    if can_fallback and _time.time() < _gemini_tts_primary_dead_until:
        return await _gemini_tts_try_model(fallback, text, chosen_voice, style, max_retries)
    try:
        return await _gemini_tts_try_model(GEMINI_TTS_MODEL, text, chosen_voice, style, max_retries)
    except RuntimeError as exc:
        if not can_fallback or "GEMINI_API_KEY" in str(exc):
            raise
        _gemini_tts_primary_dead_until = _time.time() + _GEMINI_TTS_COOLDOWN_S
        logger.warning(
            "Gemini TTS: %s unavailable on all keys — falling back to %s for %d min",
            GEMINI_TTS_MODEL, fallback, int(_GEMINI_TTS_COOLDOWN_S // 60),
        )
        return await _gemini_tts_try_model(fallback, text, chosen_voice, style, max_retries)


async def _gemini_tts_try_model(model: str, text: str, chosen_voice: str, style: str, max_retries: int) -> bytes:
    """Call Gemini 3.8 TTS (Interactions API), retrying transient errors and
    rotating to the next configured GEMINI_API_KEY_N on quota exhaustion
    (HTTP 429 / RESOURCE_EXHAUSTED). Returns complete WAV bytes
    (24 kHz mono 16-bit PCM with RIFF header).

    ``text`` is the verbatim transcript; ``style`` is the turn-level delivery
    direction (pace, tone) passed via ``speech_metadata``.

    Raises RuntimeError if no API key is configured or all keys/retries fail.
    """
    import base64 as _b64

    annotation: dict = {"type": "speech_metadata"}
    if style:
        annotation["style"] = style
    tts_input = [{
        "type": "user_input",
        "content": [{"type": "text", "text": text, "annotations": [annotation]}],
    }]

    max_key_attempts = max(gemini_keys.key_count(), 1)
    last_err: Exception | None = None
    for key_attempt in range(1, max_key_attempts + 1):
        api_key = gemini_keys.get_current_key() or _config.GEMINI_API_KEY
        if not api_key:
            raise RuntimeError(
                "GEMINI_API_KEY (or GOOGLE_API_KEY) not set in .env — "
                "get one at https://aistudio.google.com/apikey"
            )
        client = _genai.Client(
            api_key=api_key,
            http_options=_gtypes.HttpOptions(timeout=int(_GEMINI_TTS_TIMEOUT_S * 1000)),
        )
        quota_hit = False
        for attempt in range(1, max_retries + 1):
            try:
                interaction = await asyncio.wait_for(
                    asyncio.to_thread(
                        client.interactions.create,
                        model=model,
                        input=tts_input,
                        response_format={"type": "audio", "mime_type": "audio/wav"},
                        generation_config={"speech_config": [{"voice": chosen_voice}]},
                    ),
                    timeout=_GEMINI_TTS_TIMEOUT_S + 10,
                )
                audio = interaction.output_audio
                if audio is None or not audio.data:
                    raise RuntimeError("Gemini TTS returned no audio")
                return _b64.b64decode(audio.data) if isinstance(audio.data, str) else audio.data
            except Exception as exc:                      # noqa: BLE001
                last_err = exc
                is_timeout = isinstance(exc, (asyncio.TimeoutError, TimeoutError))
                if is_timeout or gemini_keys.is_quota_error(exc):
                    quota_hit = True
                    logger.warning(
                        "Gemini TTS %s on key #%d/%d — rotating key",
                        "timed out (likely daily quota exhausted)" if is_timeout
                        else "quota exceeded",
                        key_attempt, max_key_attempts,
                    )
                    break   # don't burn retries on an exhausted key — rotate instead
                logger.warning(
                    "Gemini TTS attempt %d/%d failed: %s",
                    attempt, max_retries, exc.__class__.__name__,
                )
                if attempt < max_retries:
                    await asyncio.sleep(2 ** attempt)
        if quota_hit and key_attempt < max_key_attempts:
            gemini_keys.rotate_key(reason="429 RESOURCE_EXHAUSTED (TTS)", failed_key=api_key)
            continue
        break   # either quota exhausted on all keys, or a non-quota failure

    raise RuntimeError(f"Gemini TTS failed after retries: {last_err!r}")


# Active backend selector. "edge" = original edge-tts (default),
# "gemini" = route through Gemini TTS.
TTS_BACKEND = settings.tts.backend
GEMINI_TTS_MODEL     = settings.tts.gemini_model
# Cheaper alternative with the same API: "gemini-3.8-flash-lite-tts"
GEMINI_TTS_VOICE_EN  = settings.tts.gemini_voice_en
GEMINI_TTS_VOICE_RU  = settings.tts.gemini_voice_ru
# Delivery direction for the narration (lively "reels/TikTok blogger" feel).
# Passed as `speech_metadata.style`.
# Gemini 3.8 TTS: the text is a verbatim transcript, so these are passed as
# `speech_metadata.style` (turn-level delivery), not prepended to the text.
_GEMINI_DIR_EN = (
    "lively, energetic and conversational, like a sports news blogger recording a "
    "TikTok or Reels video for friends, quick punchy pace of about 150 words "
    "per minute, genuine excitement and curiosity, natural pitch variation, "
    "emphasis on key words, casual and spontaneous, clean crisp delivery "
    "with no breathing sounds, no audible inhales, no long pauses between "
    "sentences, continuous tight flow"
)
_GEMINI_DIR_RU = (
    "lively, energetic and conversational, like a sports news blogger recording a "
    "TikTok or Reels video for friends, quick punchy pace of about 130 words "
    "per minute, genuine excitement and curiosity, natural pitch variation, "
    "emphasis on key words, casual and spontaneous, clean crisp delivery "
    "with no breathing sounds, no audible inhales, no long pauses between "
    "sentences, continuous tight flow"
)


def _compress_silences(wav_path: str, max_pause: float = 0.2) -> None:
    """Shorten every pause in `wav_path` to ~`max_pause` seconds (in place).

    Removes long gaps and low-level breath noise between phrases. Silent
    stretches longer than 0.25 s are cut down to `max_pause`; on any ffmpeg
    failure the original file is left untouched.
    """
    tmp_path = wav_path + ".tight.wav"
    ok = _run([
        "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
        "-i", wav_path,
        "-af",
        "silenceremove=start_periods=1:start_threshold=-45dB:start_silence=0.05:"
        f"stop_periods=-1:stop_duration=0.25:stop_threshold=-38dB:stop_silence={max_pause}",
        "-ar", "24000", "-ac", "1", tmp_path,
    ])
    if ok and os.path.exists(tmp_path) and os.path.getsize(tmp_path) > 1024:
        os.replace(tmp_path, wav_path)
    elif os.path.exists(tmp_path):
        os.remove(tmp_path)
