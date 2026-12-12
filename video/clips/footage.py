"""Scene-matched clips from the local FOOTAGE DATABASE."""
from __future__ import annotations

import logging
import math
import os

from settings import settings
import config as _config
from video.common import MAX_SEGMENT_SEC

logger = logging.getLogger(__name__)


# Max length of a single shot when footage comes from the local footage DB.
# Scenes longer than this are split across the scene's alternate clips.
_FOOTAGE_MAX_SHOT = min(settings.video.footage_max_shot_sec, MAX_SEGMENT_SEC)


# ---------------------------------------------------------------------------
# Local FOOTAGE DATABASE (footage_db.py + planner.py)
#
# When the post's project enables it (projects.json → video.footage_db) and
# the local index has clips, the narration script is turned into a structured
# scene plan (planner.plan_scenes) and each scene is matched against the
# pre-downloaded, pre-tagged footage library instead of searching YouTube.
# Falls back to the legacy YouTube path on any failure.
# ---------------------------------------------------------------------------

def _scene_windows_from_cues(
    scenes: list[dict],
    cues: list[tuple[float, float, str]],
    audio_dur: float,
) -> list[tuple[float, float]]:
    """Real narration time window per scene, from word-level TTS cues.

    Word counts per scene are mapped proportionally onto the cue list, so
    minor paraphrase drift in the scene plan doesn't break the alignment.
    Falls back to a word-count-proportional split of ``audio_dur`` when no
    cues are available.
    """
    counts = [max(1, len((s.get("text") or "").split())) for s in scenes]
    total = sum(counts)
    if not cues:
        windows: list[tuple[float, float]] = []
        t = 0.0
        for c in counts:
            d = audio_dur * c / total
            windows.append((t, t + d))
            t += d
        windows[-1] = (windows[-1][0], audio_dur)
        return windows
    n = len(cues)
    windows = []
    prev_t = 0.0
    prev_idx = 0
    acc = 0
    for ci, c in enumerate(counts):
        acc += c
        b = min(max(round(acc / total * n), prev_idx + 1), n)
        end_t = audio_dur if ci == len(counts) - 1 else float(cues[b - 1][1])
        if end_t <= prev_t:
            end_t = prev_t + 0.5
        windows.append((prev_t, end_t))
        prev_t = end_t
        prev_idx = b
    return windows


async def _clips_via_footage_db(
    post: dict,
    script: str,
    cues: list[tuple[float, float, str]],
    audio_dur: float,
    lang: str,
) -> tuple[list[str], list[float]] | None:
    """Scene-matched clips from the local footage DB, or None → legacy path.

    Returns (ordered_clip_paths, per_shot_durations). Clips are referenced
    in place from footage_db/ (read-only — segment building only reads them).
    Long scenes are split into several shots (see ``_FOOTAGE_MAX_SHOT``), so
    the returned lists can be longer than the scene plan.
    """
    project = post.get("project")
    vcfg = (_config.get_project(project).get("video") or {}) if project else {}
    if not vcfg.get("footage_db"):
        return None
    if not settings.video.footage_db_enabled:
        return None
    import footage_db as _fdb   # lazy — avoids import cost when feature is off
    import planner as _planner
    if _fdb.index_size() == 0:
        logger.info("[FOOTAGE] DB enabled but index is empty — using YouTube path")
        return None

    plan = await _planner.plan_scenes(script, lang=lang)
    scenes = plan.get("scenes") or []
    if len(scenes) < 2:
        return None
    picks = await _fdb.match_scenes(scenes)
    matched = sum(1 for p in picks if p)
    if matched < max(2, int(len(scenes) * 0.5)):
        logger.info(
            "[FOOTAGE] matched only %d/%d scenes — falling back to YouTube",
            matched, len(scenes),
        )
        return None

    # Fill unmatched scenes with the previous scene's clip (visual continuity)
    # Fill unmatched scenes with a not-yet-used clip (any scene's alternates);
    # only when nothing unused is left fall back to the previous scene's clip.
    first_pick = next(p for p in picks if p)
    taken = {p["path"] for p in picks if p}
    spare = [
        a["path"] for p in picks if p for a in (p.get("alternates") or [])
        if a["path"] not in taken and os.path.exists(a["path"])
    ]
    clips: list[str] = []
    for i, p in enumerate(picks):
        if p:
            chosen = p["path"]
        else:
            while spare and spare[0] in taken:
                spare.pop(0)
            if spare:
                chosen = spare.pop(0)
                taken.add(chosen)
            else:
                prev = picks[i - 1] if i > 0 and picks[i - 1] else first_pick
                chosen = prev["path"]
        clips.append(chosen)

    windows = _scene_windows_from_cues(scenes, cues, audio_dur)
    durations = [max(0.5, e - s) for s, e in windows]
    for i, (sc, p) in enumerate(zip(scenes, picks)):
        logger.info(
            "[FOOTAGE] scene %d (%.1fs) '%s' → %s (score %s)",
            sc.get("id"), durations[i], (sc.get("text") or "")[:60],
            os.path.basename(clips[i]),
            "reuse" if p is None else p["score"],
        )

    # Retention: a single shot longer than FOOTAGE_MAX_SHOT_SEC reads as a
    # "frozen" video in the Shorts feed. Split such scenes into N equal
    # sub-shots and rotate through the scene's alternate candidates, so the
    # cut rate stays high even when one sentence runs 5–7 s.
    if _FOOTAGE_MAX_SHOT > 0:
        used = set(clips)
        out_clips: list[str] = []
        out_durs: list[float] = []
        for i, (clip, dur) in enumerate(zip(clips, durations)):
            n_parts = math.ceil(dur / _FOOTAGE_MAX_SHOT)
            pool = [clip]
            if n_parts > 1 and picks[i]:
                alts = [
                    a["path"] for a in picks[i].get("alternates") or []
                    if os.path.exists(a["path"])
                ]
                # Сначала неиспользованные клипы, затем — уже встречавшиеся в
                # других сценах: лучше повтор, чем один кадр дольше лимита.
                for allow_used in (False, True):
                    for ap in alts:
                        if len(pool) >= n_parts:
                            break
                        if ap not in pool and (allow_used or ap not in used):
                            pool.append(ap)
            if n_parts > 1 and len(pool) > 1:
                part = dur / n_parts
                for k in range(n_parts):
                    pick_path = pool[k % len(pool)]
                    used.add(pick_path)
                    out_clips.append(pick_path)
                    out_durs.append(part)
                logger.info(
                    "[FOOTAGE] scene %d split into %d shots (%.1fs each): %s",
                    scenes[i].get("id"), n_parts, part,
                    [os.path.basename(p) for p in out_clips[-n_parts:]],
                )
            else:
                out_clips.append(clip)
                out_durs.append(dur)
        clips, durations = out_clips, out_durs
    return clips, durations
