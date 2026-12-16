"""Gemini Vision verification that a clip matches its query."""
from __future__ import annotations

import asyncio
import logging
import os
import subprocess
import uuid

from settings import settings
import config as _config
import decisions
import gemini_keys
from video.common import _GENAI_OK, _genai, _get_audio_duration, _gtypes

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Gemini Vision frame verification
#
# Text-based search (entity queries) + transcript-based segment picking can
# still land on the WRONG footage — auto-captions can be inaccurate/absent,
# search ranking can surface a lookalike or an unrelated compilation, etc.
# As a final check, grab one representative frame from each downloaded
# candidate clip and ask Gemini Vision whether it plausibly matches what we
# searched for. Non-matching clips are discarded so the next candidate gets
# tried instead. Fails OPEN (accepts the clip) on any error/uncertainty —
# this is a best-effort filter, not a hard requirement, so a flaky API call
# never breaks video generation.
# ---------------------------------------------------------------------------

GEMINI_VISION_MODEL = settings.video.vision_model
_FRAME_MATCH_VERIFY = settings.video.frame_match_verify

_MATCH_QUESTION = (
    "Does this frame plausibly belong to footage about that topic "
    "(the right person, fight, event, or clearly relevant action)?"
)
_MATCH_TRUE = "The frame plausibly shows the topic, or you cannot tell it apart from relevant footage."
_MATCH_FALSE = "The frame CLEARLY shows something unrelated: a different person, an ad/promo, an unrelated video, a blank/static title card."


def _match_prompt(query: str) -> str:
    """Generative-Vision prompt for the clip/query check (YES/NO answer)."""
    return (
        "This is a single frame sampled from a candidate B-roll video clip "
        f"for a short news video about: \"{query}\".\n"
        "Does this frame plausibly belong to footage about that topic "
        "(the right person, fight, event, or clearly relevant action) — "
        "as opposed to something CLEARLY unrelated (a different person, "
        "an ad/promo, an unrelated video, a blank/static title card, etc.)?\n"
        "If you are not sure, answer YES (only reject when you are confident "
        "it's unrelated).\n"
        "Answer with a single word: YES or NO."
    )


def _extract_mid_frame(video_path: str, out_path: str) -> bool:
    """Grab one JPEG frame from roughly the middle of *video_path*, downscaled
    to 480px wide. Returns True on success."""
    duration = _get_audio_duration(video_path)
    ts = max(0.1, duration / 2)
    try:
        proc = subprocess.run(
            [
                "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                "-ss", f"{ts:.2f}", "-i", video_path,
                "-frames:v", "1", "-vf", "scale=480:-2",
                out_path,
            ],
            capture_output=True, text=True, timeout=20,
        )
        return proc.returncode == 0 and os.path.exists(out_path) and os.path.getsize(out_path) > 0
    except Exception as exc:
        logger.debug("Frame extraction failed for %s: %s", video_path, exc)
        return False


async def _gemini_vision_generate(prompt: str, image_bytes: bytes, mime_type: str = "image/jpeg", max_retries: int = 2) -> str:
    """
    Ask Gemini Vision a question about an image. Same API-key rotation/retry
    pattern as ``_gemini_tts_generate``. Returns the text response (stripped).
    Raises RuntimeError on total failure (no key / all retries exhausted).
    """
    if not _GENAI_OK:
        raise RuntimeError("google-genai SDK not installed")

    max_key_attempts = max(gemini_keys.key_count(), 1)
    last_err: Exception | None = None
    for key_attempt in range(1, max_key_attempts + 1):
        api_key = gemini_keys.get_current_key() or _config.GEMINI_API_KEY
        if not api_key:
            raise RuntimeError("GEMINI_API_KEY (or GOOGLE_API_KEY) not set in .env")
        client = _genai.Client(api_key=api_key)
        quota_hit = False
        for attempt in range(1, max_retries + 1):
            try:
                resp = await asyncio.to_thread(
                    client.models.generate_content,
                    model=GEMINI_VISION_MODEL,
                    contents=[
                        _gtypes.Part.from_bytes(data=image_bytes, mime_type=mime_type),
                        prompt,
                    ],
                )
                return (resp.text or "").strip()
            except Exception as exc:                      # noqa: BLE001
                last_err = exc
                if gemini_keys.is_quota_error(exc):
                    quota_hit = True
                    logger.warning(
                        "Gemini Vision quota exceeded on key #%d/%d: %s",
                        key_attempt, max_key_attempts, exc.__class__.__name__,
                    )
                    break
                logger.debug("Gemini Vision attempt %d/%d failed: %s", attempt, max_retries, exc)
                if attempt < max_retries:
                    await asyncio.sleep(1.5 * attempt)
        if quota_hit and key_attempt < max_key_attempts:
            gemini_keys.rotate_key(reason="429 RESOURCE_EXHAUSTED (vision)", failed_key=api_key)
            continue
        break

    raise RuntimeError(f"Gemini Vision failed: {last_err}")


async def _decision_frame_probability(query: str, image_bytes: bytes, usage: dict | None = None) -> float:
    """P(frame is relevant to *query*) from the Decisions API."""
    return await decisions.yes_probability(
        [decisions.text_block(f"Candidate B-roll frame for a short news video about: \"{query}\"."),
         decisions.image_block(image_bytes)],
        _MATCH_QUESTION,
        true_description=_MATCH_TRUE,
        false_description=_MATCH_FALSE,
        usage=usage,
    )


async def _clip_matches_query(clip_path: str, query: str, workdir: str) -> bool:
    """
    Ask Gemini Vision whether a representative frame of *clip_path* plausibly
    shows footage relevant to *query*. Returns True (accept) whenever this
    can't be determined (disabled, SDK missing, extraction/API failure) —
    it's a best-effort filter, never a hard gate.
    """
    if not _FRAME_MATCH_VERIFY or not (_GENAI_OK or decisions.enabled()):
        return True
    frame_path = os.path.join(workdir, f"frame_{uuid.uuid4().hex[:8]}.jpg")
    try:
        extracted = await asyncio.to_thread(_extract_mid_frame, clip_path, frame_path)
        if not extracted:
            return True
        with open(frame_path, "rb") as fh:
            image_bytes = fh.read()
        if decisions.enabled():
            try:
                p_yes = await _decision_frame_probability(query, image_bytes)
                verdict = p_yes >= settings.decisions.frame_match_threshold
                logger.info(
                    "Gemini decisions check '%s' → %s p=%.3f (%s)",
                    query, "MATCH" if verdict else "NO MATCH", p_yes, os.path.basename(clip_path),
                )
                return verdict
            except Exception as exc:  # noqa: BLE001 — fall back to Gemini Vision
                logger.debug("Decisions frame check failed for '%s': %s — falling back to Vision", query, exc)
        prompt = _match_prompt(query)
        answer = await _gemini_vision_generate(prompt, image_bytes)
        verdict = answer.strip().upper().startswith("Y") if answer else True
        logger.info(
            "Gemini vision check '%s' → %s (%s)",
            query, "MATCH" if verdict else "NO MATCH", os.path.basename(clip_path),
        )
        return verdict
    except Exception as exc:
        logger.debug("Gemini vision check failed for '%s' (%s): %s — accepting by default",
                     query, os.path.basename(clip_path), exc)
        return True
    finally:
        try:
            if os.path.exists(frame_path):
                os.remove(frame_path)
        except OSError:
            pass


async def _accept_matching_clips(candidate_paths: list[str], query: str, workdir: str) -> list[str]:
    """Filter *candidate_paths* down to the ones Gemini Vision thinks plausibly
    match *query* (see `_clip_matches_query`)."""
    accepted: list[str] = []
    for p in candidate_paths:
        if await _clip_matches_query(p, query, workdir):
            accepted.append(p)
        else:
            logger.info("Discarding non-matching clip for '%s': %s", query, os.path.basename(p))
    return accepted
