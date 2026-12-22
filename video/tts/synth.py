"""Voice synthesis entry points (edge-tts / Gemini) and the standalone TTS tool."""
from __future__ import annotations

import asyncio
import logging
import os
import uuid

from config import VIDEOS_DIR
from video.common import _GENAI_OK, _get_audio_duration
from video.subtitles import _parse_vtt_cues
from video.tts.gemini import GEMINI_TTS_MODEL, GEMINI_TTS_VOICE_EN, GEMINI_TTS_VOICE_RU, TTS_BACKEND, _GEMINI_DIR_EN, _GEMINI_DIR_RU, _compress_silences, _gemini_tts_generate
from video.tts.timing import _detect_word_boundaries_from_audio, _run_whisper_sync
from video.tts.translit import _transliterate_for_ru_tts

logger = logging.getLogger(__name__)


TTS_VOICE    = "en-US-AndrewMultilingualNeural"  # English — warm, authentic
TTS_VOICE_RU = "ru-RU-DmitryNeural"              # Russian — Microsoft Neural TTS
TTS_RATE     = "+15%"   # EN: 15% faster → targets 18–25s video length for max retention
TTS_RATE_RU  = "+15%"   # RU: Dmitry reads slower & inserts longer inter-sentence pauses;
                        # bump rate so audio length (and per-frame seg_dur) matches EN.
TTS_PITCH    = "-3Hz"   # Slightly lower pitch → warmer tone


async def _synthesize_voice_gemini(
    text: str,
    workdir: str,
    voice: str | None = None,
    max_retries: int = 3,
) -> tuple[str, list[tuple[float, float, str]]]:
    """
    Synthesize narration via Gemini TTS and recover word-level timing via the
    existing Whisper pipeline (`_run_whisper_sync`).

    The Gemini API returns inline audio (WAV L16 24 kHz mono) but no
    word-level timestamps, so we feed the WAV through cloud Whisper
    (Cloudflare Workers AI) the same way the edge-tts path does. Output files:
      voice.wav  — PCM audio, 24 kHz mono, 16-bit
      subs.vtt   — single cue [0..audio_dur] used as a Whisper anchor

    Returns (audio_path, [(start_sec, end_sec, word), ...]).
    Raises RuntimeError on API key missing, sdk missing, or all retries failing.
    """
    if not _GENAI_OK:
        raise RuntimeError(
            "google-genai SDK not installed. Run: pip install google-genai"
        )

    # Determine language from the voice name passed by the caller (edge-tts
    # uses locale-prefixed names like "ru-RU-DmitryNeural"). For Gemini TTS
    # callers can pass either a plain voice name ("Kore") or a locale-prefixed
    # hint ("ru-RU") — we extract the language either way.
    whisper_lang = "en"
    if voice:
        v_lower = voice.lower()
        if v_lower.startswith("ru") or "-ru-" in v_lower or v_lower == "ru-ru":
            whisper_lang = "ru"

    chosen_voice = voice or (
        GEMINI_TTS_VOICE_RU if whisper_lang == "ru" else GEMINI_TTS_VOICE_EN
    )
    # Voice name from edge-tts style is unusable for Gemini (no locale strip);
    # fall back to the configured RU/EN pick if a non-Gemini voice leaks in.
    if "-" in chosen_voice and not _is_gemini_voice_name(chosen_voice):
        chosen_voice = (
            GEMINI_TTS_VOICE_RU if whisper_lang == "ru" else GEMINI_TTS_VOICE_EN
        )

    director = _GEMINI_DIR_RU if whisper_lang == "ru" else _GEMINI_DIR_EN

    wav_bytes = await _gemini_tts_generate(
        text.strip(), chosen_voice, director, max_retries,
    )

    audio_path = os.path.join(workdir, "voice.wav")
    # Gemini 3.8 TTS returns a complete WAV (RIFF header, 24 kHz mono 16-bit).
    with open(audio_path, "wb") as fh:
        fh.write(wav_bytes)
    await asyncio.to_thread(_compress_silences, audio_path)

    # ---- Recover word timing via existing Whisper pipeline ----
    audio_dur = _get_audio_duration(audio_path)
    logger.info(
        "Gemini TTS: model=%s voice=%s audio=%.1f s",
        GEMINI_TTS_MODEL, chosen_voice, audio_dur,
    )

    # Synthesise a single-cue VTT covering [0, audio_dur] — same trick the
    # docs recommend so _run_whisper_sync has a sentence anchor to bind to.
    vtt_path = os.path.join(workdir, "subs.vtt")
    h, rem = divmod(audio_dur, 3600)
    m, s   = divmod(rem, 60)
    end_ts = f"{int(h):02d}:{int(m):02d}:{s:06.3f}"
    with open(vtt_path, "w", encoding="utf-8") as fh:
        fh.write(f"WEBVTT\n\n00:00:00.000 --> {end_ts}\n{text.strip()}\n")

    sentence_cues = _parse_vtt_cues(vtt_path)
    word_cues = await asyncio.to_thread(
        _run_whisper_sync, audio_path, sentence_cues, whisper_lang,
    )
    if not word_cues:                                     # Whisper missing/failed
        word_cues = await asyncio.to_thread(
            _detect_word_boundaries_from_audio, audio_path, sentence_cues,
        )
        logger.info(
            "TTS (gemini): %d word cues (silencedetect fallback), audio %.1f s",
            len(word_cues), audio_dur,
        )
    else:
        logger.info(
            "TTS (gemini): %d word cues (whisper), audio %.1f s, voice=%s",
            len(word_cues), audio_dur, chosen_voice,
        )
    return audio_path, word_cues


# 30 voices from the Gemini TTS docs (June 2026): name -> (gender, style).
GEMINI_VOICE_INFO = {
    "Zephyr": ("female", "Bright"), "Puck": ("male", "Upbeat"),
    "Charon": ("male", "Informative"), "Kore": ("female", "Firm"),
    "Fenrir": ("male", "Excitable"), "Leda": ("female", "Youthful"),
    "Orus": ("male", "Firm"), "Aoede": ("female", "Breezy"),
    "Callirrhoe": ("female", "Easy-going"), "Autonoe": ("female", "Bright"),
    "Enceladus": ("male", "Breathy"), "Iapetus": ("male", "Clear"),
    "Umbriel": ("male", "Easy-going"), "Algieba": ("male", "Smooth"),
    "Despina": ("female", "Smooth"), "Erinome": ("female", "Clear"),
    "Algenib": ("male", "Gravelly"), "Rasalgethi": ("male", "Informative"),
    "Laomedeia": ("female", "Upbeat"), "Achernar": ("female", "Soft"),
    "Alnilam": ("male", "Firm"), "Schedar": ("male", "Even"),
    "Gacrux": ("female", "Mature"), "Pulcherrima": ("female", "Forward"),
    "Achird": ("male", "Friendly"), "Zubenelgenubi": ("male", "Casual"),
    "Vindemiatrix": ("female", "Gentle"), "Sadachbia": ("female", "Lively"),
    "Sadaltager": ("male", "Knowledgeable"), "Sulafat": ("female", "Warm"),
}
_GEMINI_VOICE_NAMES = set(GEMINI_VOICE_INFO)

_VOICE_SAMPLE_TEXT = {
    "en": "Breaking news from the octagon tonight. This is how I sound.",
    "ru": "Срочные новости из октагона. Вот так звучит мой голос.",
}


def _is_gemini_voice_name(name: str) -> bool:
    """True if `name` looks like a Gemini prebuilt voice (e.g. 'Kore'),
    False if it's an edge-tts style locale+name (e.g. 'ru-RU-DmitryNeural').
    """
    return name in _GEMINI_VOICE_NAMES


GEMINI_VOICE_NAMES = sorted(_GEMINI_VOICE_NAMES)


def _gemini_speed_prompt(speed: float, lang: str) -> str:
    """
    Build a pace direction for the Gemini TTS `speech_metadata.style` field.

    Gemini TTS has NO numeric speaking-rate parameter in the API. Speed is
    steered purely through a natural-language style string, so `speed`
    (0.5–2.0, 1.0 = natural) is translated into a target words-per-minute
    figure.
    """
    speed = max(0.5, min(2.0, speed or 1.0))
    base_wpm = 130 if lang == "ru" else 150   # natural conversational pace
    wpm = round(base_wpm * speed)
    return f"natural pace, approximately {wpm} words per minute"


async def get_voice_sample(voice: str, lang: str = "en", max_retries: int = 3) -> str:
    """Short audio preview of a Gemini voice, generated once and cached on disk."""
    if not _is_gemini_voice_name(voice):
        raise RuntimeError(f"Unknown voice: {voice}")
    lang = "ru" if (lang or "").strip().lower() == "ru" else "en"

    out_dir = os.path.join(VIDEOS_DIR, "tts_samples")
    os.makedirs(out_dir, exist_ok=True)
    path = os.path.join(out_dir, f"{voice}_{lang}.wav")
    if os.path.isfile(path) and os.path.getsize(path) > 1024:
        return path

    if not _GENAI_OK:
        raise RuntimeError("google-genai SDK not installed. Run: pip install google-genai")
    wav_bytes = await _gemini_tts_generate(
        _VOICE_SAMPLE_TEXT[lang], voice, _gemini_speed_prompt(1.0, lang), max_retries,
    )
    tmp = f"{path}.{uuid.uuid4().hex[:6]}.tmp"
    with open(tmp, "wb") as fh:
        fh.write(wav_bytes)
    os.replace(tmp, path)
    return path


async def synthesize_gemini_tts_standalone(
    text: str,
    voice: str | None = None,
    lang: str = "en",
    speed: float = 1.0,
    max_retries: int = 3,
) -> str:
    """
    Ad-hoc Gemini TTS synthesis for the webapp's "paste text → voice" tool.

    Unlike `_synthesize_voice_gemini` (used by the video pipeline), this skips
    the Whisper word-timing recovery step — callers just want a playable /
    downloadable audio file, not subtitle cues. `speed` (0.5–2.0, default 1.0)
    controls pace via a words-per-minute instruction — see `_gemini_speed_prompt`.

    Returns the absolute path to the generated WAV file (24 kHz mono PCM).
    Raises RuntimeError on missing SDK/API key, empty text, or API failure.
    """
    if not _GENAI_OK:
        raise RuntimeError(
            "google-genai SDK not installed. Run: pip install google-genai"
        )

    text = (text or "").strip()
    if not text:
        raise RuntimeError("Text is empty — nothing to synthesize")

    lang = (lang or "en").strip().lower()
    if lang not in ("en", "ru"):
        lang = "en"

    chosen_voice = voice or (GEMINI_TTS_VOICE_RU if lang == "ru" else GEMINI_TTS_VOICE_EN)
    if not _is_gemini_voice_name(chosen_voice):
        chosen_voice = GEMINI_TTS_VOICE_RU if lang == "ru" else GEMINI_TTS_VOICE_EN

    director = _gemini_speed_prompt(speed, lang)

    wav_bytes = await _gemini_tts_generate(text, chosen_voice, director, max_retries)

    out_dir = os.path.join(VIDEOS_DIR, "tts_manual")
    os.makedirs(out_dir, exist_ok=True)
    audio_path = os.path.join(out_dir, f"tts_{uuid.uuid4().hex[:10]}.wav")
    with open(audio_path, "wb") as fh:
        fh.write(wav_bytes)

    logger.info(
        "Gemini TTS (standalone): model=%s voice=%s audio=%.1f s",
        GEMINI_TTS_MODEL, chosen_voice, _get_audio_duration(audio_path),
    )

    return audio_path


async def _synthesize_voice(
    text: str, workdir: str, voice: str | None = None
) -> tuple[str, list[tuple[float, float, str]]]:
    """
    Generate audio via edge-tts (EN) or Silero TTS (Russian), then use Whisper
    to get accurate word-level timestamps from the actual audio signal.
    Falls back to ffmpeg silencedetect if Whisper is unavailable.
    Returns (audio_path, [(start_sec, end_sec, word), ...]).
    """
    # Backend selector. "edge" = original edge-tts; "gemini" = route through
    # Gemini TTS (gemini-3.8-flash-tts). Switch is .env-controlled.
    if TTS_BACKEND == "gemini":
        return await _synthesize_voice_gemini(text, workdir, voice=voice)

    chosen_voice = voice or TTS_VOICE

    audio_path = os.path.join(workdir, "voice.mp3")
    vtt_path   = os.path.join(workdir, "subs.vtt")

    # Derive Whisper language from voice locale prefix (e.g. "ru-RU-..." → "ru")
    whisper_lang = chosen_voice.split("-")[0].lower() if chosen_voice else "en"
    # Apply Russian brand transliteration for Russian-locale voices
    tts_text = _transliterate_for_ru_tts(text) if whisper_lang == "ru" else text

    if not tts_text or not tts_text.strip():
        raise RuntimeError("TTS text is empty — cannot synthesize voice")

    # Russian voice (Dmitry) is naturally slower & has longer inter-sentence
    # pauses than the EN voice — use a higher rate to keep audio length comparable.
    tts_rate = TTS_RATE_RU if whisper_lang == "ru" else TTS_RATE

    async def _run_edge_tts(tts_input: str) -> None:
        proc = await asyncio.create_subprocess_exec(
            "edge-tts",
            "--voice", chosen_voice,
            f"--rate={tts_rate}",
            f"--pitch={TTS_PITCH}",
            "--text",  tts_input,
            "--write-media",     audio_path,
            "--write-subtitles", vtt_path,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        _, stderr = await asyncio.wait_for(proc.communicate(), timeout=120)
        if proc.returncode != 0:
            raise RuntimeError(f"edge-tts error: {stderr.decode()[:400]}")

    try:
        await _run_edge_tts(tts_text)
    except FileNotFoundError:
        raise RuntimeError("edge-tts not found. Install with: pip install edge-tts")

    # Validate generated audio — retry with original text if transliteration caused issues
    if not os.path.exists(audio_path) or os.path.getsize(audio_path) < 1024:
        logger.warning("edge-tts produced invalid audio (size=%d), retrying with original text",
                       os.path.getsize(audio_path) if os.path.exists(audio_path) else 0)
        if tts_text != text:
            await _run_edge_tts(text)
        if not os.path.exists(audio_path) or os.path.getsize(audio_path) < 1024:
            raise RuntimeError("edge-tts failed to produce valid audio")

    if not os.path.exists(vtt_path):
        open(vtt_path, "w").close()

    sentence_cues = _parse_vtt_cues(vtt_path)

    if whisper_lang == "ru":
        # Use Whisper 'small' model for Russian — better Cyrillic accuracy.
        # Mapping is done per-sentence using VTT boundaries as anchors,
        # so drift is bounded to one sentence even if word counts differ.
        word_cues = await asyncio.to_thread(
            _run_whisper_sync, audio_path, sentence_cues, whisper_lang
        )
        if word_cues:
            logger.info("TTS: %d word cues (whisper/small RU), audio %.1f s",
                        len(word_cues), _get_audio_duration(audio_path))
        else:
            word_cues = await asyncio.to_thread(
                _detect_word_boundaries_from_audio, audio_path, sentence_cues
            )
            logger.info("TTS: %d word cues (silencedetect RU fallback), audio %.1f s",
                        len(word_cues), _get_audio_duration(audio_path))
    else:
        # Try Whisper first (most accurate for EN — extracts timing from audio).
        word_cues = await asyncio.to_thread(
            _run_whisper_sync, audio_path, sentence_cues, whisper_lang
        )
        if word_cues:
            logger.info("TTS: %d word cues (whisper), audio %.1f s",
                        len(word_cues), _get_audio_duration(audio_path))
        else:
            # Fallback: ffmpeg silencedetect (no ML model required)
            word_cues = await asyncio.to_thread(
                _detect_word_boundaries_from_audio, audio_path, sentence_cues
            )
            logger.info("TTS: %d word cues (silencedetect fallback), audio %.1f s",
                        len(word_cues), _get_audio_duration(audio_path))

    return audio_path, word_cues
