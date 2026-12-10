"""Word-level timing: silence detection, Cloudflare Whisper, local Whisper."""
from __future__ import annotations

import logging
import re
import subprocess

from settings import settings

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Text-to-Speech  (edge-tts)
# ---------------------------------------------------------------------------

def _detect_word_boundaries_from_audio(
    audio_path: str,
    sentence_cues: list[tuple[float, float, str]],
) -> list[tuple[float, float, str]]:
    """
    Use ffmpeg silencedetect to find word boundaries in TTS audio.

    Strategy:
    1. Try progressively more sensitive silencedetect configurations.
    2. If we get exactly N segments for N words → perfect, use them directly.
    3. If we get K < N segments → use them as anchors: distribute words
       across those K chunks proportionally by char length (bounded drift).
    4. If no silence detected → char-proportional across the sentence.

    This bounds sync error to within a single detected speech chunk (typically
    1-2 words) rather than drifting across the whole sentence.
    """
    # Try progressively more sensitive configs (most sensitive first)
    CONFIGS = [
        "noise=-28dB:d=0.012",   # very sensitive — catches short TTS pauses
        "noise=-30dB:d=0.018",
        "noise=-33dB:d=0.025",
        "noise=-35dB:d=0.035",   # original-ish
    ]

    def _run_silencedetect(config: str) -> list[tuple[float, float]]:
        res = subprocess.run(
            ["ffmpeg", "-i", audio_path, "-af", f"silencedetect={config}",
             "-f", "null", "-"],
            capture_output=True, text=True, timeout=30,
        )
        silences: list[tuple[float, float]] = []
        s_start: float | None = None
        for line in res.stderr.split("\n"):
            if "silence_start" in line:
                m = re.search(r"silence_start:\s*([\d.]+)", line)
                if m:
                    s_start = float(m.group(1))
            elif "silence_end" in line and s_start is not None:
                m = re.search(r"silence_end:\s*([\d.]+)", line)
                if m:
                    silences.append((s_start, float(m.group(1))))
                    s_start = None
        return silences

    def _speech_segs(
        silences: list[tuple[float, float]], t_from: float, t_to: float
    ) -> list[tuple[float, float]]:
        """Non-silent regions within [t_from, t_to]."""
        segs: list[tuple[float, float]] = []
        prev = t_from
        for ss, se in silences:
            if se <= t_from or ss >= t_to:
                continue
            gap_start = max(ss, t_from)
            if gap_start > prev + 0.01:       # at least 10ms of speech
                segs.append((prev, gap_start))
            prev = max(se, prev)
        if prev < t_to - 0.01:
            segs.append((prev, t_to))
        return segs

    def _clean(word: str) -> str:
        return word.strip(".,!?;:\"'()-\u2013\u2014")

    def _char_weight(word: str) -> float:
        return max(1.0, float(len(word)))

    def _distribute_words_in_region(
        words: list[str], t_from: float, t_to: float
    ) -> list[tuple[float, float, str]]:
        """Distribute words inside [t_from, t_to] by char-length proportion."""
        total = sum(_char_weight(w) for w in words) or 1.0
        dur   = t_to - t_from
        result = []
        t = t_from
        for word in words:
            w_dur = dur * _char_weight(word) / total
            c = _clean(word)
            if c:
                result.append((t, t + w_dur, c))
            t += w_dur
        return result

    # Pick the silencedetect config that gives the closest match to total words
    best_silences: list[tuple[float, float]] = []
    best_score = -1
    total_words = sum(len(s.split()) for _, _, s in sentence_cues)

    for cfg in CONFIGS:
        silences = _run_silencedetect(cfg)
        # Count speech segments across all sentence windows
        n_segs = sum(len(_speech_segs(silences, ts, te)) for ts, te, _ in sentence_cues)

        score = -(abs(n_segs - total_words))   # closer to total_words = better
        if score > best_score:
            best_score = score
            best_silences = silences

    # Build word cues using best silences
    word_cues: list[tuple[float, float, str]] = []

    for t_start, t_end, sentence in sentence_cues:
        words = [w for w in sentence.split() if _clean(w)]
        if not words:
            continue

        segs = _speech_segs(best_silences, t_start, t_end)

        if len(segs) == len(words):
            # Perfect — each word → its speech segment
            for word, (ws, we) in zip(words, segs):
                c = _clean(word)
                if c:
                    word_cues.append((ws, we, c))

        elif len(segs) > 1:
            # Use detected segments as anchors; distribute words between them
            # proportionally by character length within each chunk.
            avg_word_dur = (t_end - t_start) / len(words)
            chunk_words: list[list[str]] = [[] for _ in segs]
            remaining = list(words)
            for i, (ws, we) in enumerate(segs):
                n = max(1, round((we - ws) / avg_word_dur))
                if i == len(segs) - 1:
                    chunk_words[i] = remaining
                else:
                    n = min(n, len(remaining) - (len(segs) - i - 1))
                    chunk_words[i] = remaining[:n]
                    remaining = remaining[n:]
            for (ws, we), chunk in zip(segs, chunk_words):
                word_cues.extend(_distribute_words_in_region(chunk, ws, we))

        else:
            # No usable silence detected — char-proportional across sentence
            word_cues.extend(_distribute_words_in_region(words, t_start, t_end))

    return word_cues


# Cloud Whisper (word timestamps): Cloudflare Workers AI (free tier 10k neurons/day).
#   CLOUDFLARE_ACCOUNT_ID + CLOUDFLARE_API_TOKEN, CF_WHISPER_MODEL (default @cf/openai/whisper-large-v3-turbo)
# Without credentials (or on failure) word timing falls back to silence detection.


def _cf_word_timings(audio_path: str, language: str) -> list[tuple[float, float]]:
    """Word (start, end) timings from Cloudflare Workers AI Whisper. [] on any failure."""
    tts = settings.tts
    account, token, model = tts.cf_account_id, tts.cf_api_token, tts.cf_whisper_model
    if not account or not token:
        return []
    import base64
    import time
    import httpx
    url = f"https://api.cloudflare.com/client/v4/accounts/{account}/ai/run/{model}"
    with open(audio_path, "rb") as fp:
        audio_b64 = base64.b64encode(fp.read()).decode()
    for attempt in range(3):
        try:
            resp = httpx.post(
                url,
                headers={"Authorization": f"Bearer {token}"},
                json={"audio": audio_b64, "language": language},
                timeout=180,
            )
            if resp.status_code == 429 or resp.status_code >= 500:
                time.sleep(2 * (attempt + 1))
                continue
            resp.raise_for_status()
            result = resp.json().get("result") or {}
            return [
                (float(w["start"]), float(w["end"]))
                for seg in (result.get("segments") or [])
                for w in (seg.get("words") or [])
            ]
        except Exception as exc:
            logger.warning("Cloudflare Whisper failed (attempt %d): %s", attempt + 1, exc)
            time.sleep(1.5 * (attempt + 1))
    return []


def _run_whisper_sync(
    audio_path: str,
    sentence_cues: list[tuple[float, float, str]],
    language: str = "en",
) -> list[tuple[float, float, str]]:
    """
    Use Whisper to get acoustic word timing, then map our known script words
    to that timing.

    Mapping strategy (per-sentence):
      For each VTT sentence boundary [t_start, t_end], collect Whisper word
      timings that fall inside that window, then map script words → Whisper
      timings by position ratio **within the window only**.  This bounds any
      drift to a single sentence (~1-2 s) instead of accumulating globally.

    Model: Cloudflare Workers AI whisper-large-v3-turbo.
    Returns [] if Whisper is unavailable or produces no word segments.
    """
    def _clean(word: str) -> str:
        return word.strip(".,!?;:\"'()-\u2013\u2014")

    if not sentence_cues:
        return []

    wh_timings = _cf_word_timings(audio_path, language)
    if wh_timings:
        logger.info("Whisper (Cloudflare cloud): %d words", len(wh_timings))

    if not wh_timings:
        return []

    cues: list[tuple[float, float, str]] = []

    if language == "ru":
        # Per-sentence mapping: Whisper timings filtered to each VTT sentence window.
        # Bounds drift to one sentence — needed because RU VTT has long phrase-level cues.
        for t_start, t_end, sentence in sentence_cues:
            script_words = [_clean(w) for w in sentence.split() if _clean(w)]
            if not script_words:
                continue
            window = [
                (s, e) for s, e in wh_timings
                if s >= t_start - 0.2 and e <= t_end + 0.2
            ]
            if window:
                n_sc = len(script_words)
                n_wh = len(window)
                for i, word in enumerate(script_words):
                    j = round(i * (n_wh - 1) / max(n_sc - 1, 1)) if n_sc > 1 else 0
                    j = min(j, n_wh - 1)
                    start, end = window[j]
                    cues.append((start, end, word))
            else:
                dur = t_end - t_start
                w_dur = dur / len(script_words)
                for i, word in enumerate(script_words):
                    cues.append((t_start + i * w_dur, t_start + (i + 1) * w_dur, word))
    else:
        # Global position-ratio mapping for EN: works well because EN VTT cues
        # are granular and Whisper EN accuracy is high.
        script_words = [
            _clean(w)
            for _, _, text in sentence_cues
            for w in text.split()
            if _clean(w)
        ]
        n_sc = len(script_words)
        n_wh = len(wh_timings)
        for i, word in enumerate(script_words):
            j = round(i * (n_wh - 1) / max(n_sc - 1, 1)) if n_sc > 1 else 0
            j = min(j, n_wh - 1)
            start, end = wh_timings[j]
            cues.append((start, end, word))

    return cues
