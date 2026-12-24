"""ffmpeg assembly: image/video segments, music, final render."""
from __future__ import annotations

import asyncio
import logging
import math
import os
import random
import shutil
import subprocess

from config import BASE_DIR, YT_CLIP_SKIP
from settings import settings
from video.common import HD_FILTER_VF, MAX_SEGMENT_SEC, VID_FPS, VID_H, VID_W, _get_audio_duration, _run, _run_async, _video_encoder_args
from video import hf_montage
from video.subtitles import _burn_subtitles_pillow

logger = logging.getLogger(__name__)


# Directory with royalty-free background music tracks (mp3/wav/flac/ogg/m4a).
# Lives at the repo root (<BASE_DIR>/music), not inside the video/ package.
MUSIC_DIR = os.path.join(BASE_DIR, "music")

FOOTAGE_TRIM_SEC = 0.2     # cut off the start of every footage shot
FOOTAGE_ZOOM = 1.03        # +3 % scale
FOOTAGE_SPEED = 1.02       # +2 % speed
FOOTAGE_GRADE_VF = "eq=brightness=0.04:contrast=1.07,hue=h=6:s=1.05"


# ---------------------------------------------------------------------------
# ffmpeg segment builders
# ---------------------------------------------------------------------------

def _probe_image_dims(img_path: str) -> tuple[int, int]:
    """Return (width, height) of an image file via ffprobe."""
    try:
        r = subprocess.run(
            ["ffprobe", "-v", "quiet", "-select_streams", "v:0",
             "-show_entries", "stream=width,height",
             "-of", "default=noprint_wrappers=1", img_path],
            capture_output=True, text=True, timeout=10,
        )
        w, h = VID_W, VID_H
        for line in r.stdout.splitlines():
            if line.startswith("width="):
                w = int(line.split("=")[1])
            elif line.startswith("height="):
                h = int(line.split("=")[1])
        return w, h
    except Exception:
        return VID_W, VID_H


def _make_image_segment(
    img_path: str,
    duration: float,
    out_path: str,
    target_w: int = VID_W,
    target_h: int = VID_H,
) -> bool:
    """Create a fixed-duration silent video segment from a still image.

    With VIDEO_FOOTAGE_ZOOM > 0 every image gets the same smooth centre push-in
    as footage shots (cover-fit, centre-cropped). With 0 the legacy motion is used:

    Landscape images (AR ≥ target):
      – Scaled to fill height; L→R pan reveals the full image width.

    Portrait images (AR < target):
      – Scaled to fit width, centre-cropped vertically.
    """
    fps      = VID_FPS
    n_frames = max(1, round(duration * fps))
    push     = settings.video.footage_zoom

    orig_w, orig_h = _probe_image_dims(img_path)
    img_ar = orig_w / max(orig_h, 1)
    vid_ar = target_w / target_h

    if push > 0:
        # 2× working resolution keeps zoompan's sub-pixel steps from jittering;
        # sine in-out ease from 1.0 to 1+push over the whole segment.
        vf = (
            f"scale={target_w * 2}:{target_h * 2}:force_original_aspect_ratio=increase,"
            f"crop={target_w * 2}:{target_h * 2},"
            f"zoompan=z='1+{push:.4f}*(1-cos(PI*min(on/{n_frames},1)))/2'"
            f":x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)'"
            f":d=1:s={target_w}x{target_h}:fps={fps},"
            f"setsar=1"
        )
    elif img_ar >= vid_ar:
        # Landscape: scale to full frame height, pan L→R to reveal full picture.
        pan_h = target_h
        pan_w = max(target_w + 2, (int(pan_h * img_ar + 0.5) // 2) * 2)
        pan_range  = pan_w - target_w
        pan_speed  = pan_range / max(duration, 0.001)  # px/s
        vf = (
            f"scale={pan_w}:{pan_h},"
            f"crop={target_w}:{target_h}:'min(t*{pan_speed:.4f},{pan_range})':0,"
            f"setsar=1"
        )
    else:
        # Portrait: fit width, centre-crop height (static)
        vf = (
            f"scale={target_w}:-2,"
            f"crop={target_w}:{target_h}:0:'(ih-{target_h})/2',"
            f"setsar=1"
        )
    # Feed image as a looped stream at exactly VID_FPS so each output frame comes
    # from a distinct input tick — this makes zoompan's `on` counter advance
    # frame-by-frame, enabling the L→R pan expression to work correctly.
    # d=1 (one output per input frame) avoids the d×input_frames duration explosion.
    return _run(
        [
            "ffmpeg", "-y",
            "-loop", "1",
            "-r", str(fps),          # input rate for the looped still image
            "-t", f"{duration:.3f}",
            "-i", img_path,
            "-vf", vf,
            "-r", str(fps),
            "-frames:v", str(n_frames),
            *_video_encoder_args(crf=23),
            "-pix_fmt", "yuv420p",
            "-an",
            out_path,
        ],
        timeout=120,
    )


def _make_video_segment(
    vid_path: str,
    duration: float,
    out_path: str,
    skip_secs: float = 0.0,
    target_w: int = VID_W,
    target_h: int = VID_H,
) -> bool:
    """Trim and scale a video clip to the required output format.
    Uses -stream_loop so source clips shorter than duration are looped.
    skip_secs: seek into the source before cutting (e.g. to skip intros)."""
    # Uniqueness tweaks on every footage shot: cut the first FOOTAGE_TRIM_SEC,
    # +3% zoom (centre crop), +2% speed, slight brightness/contrast/hue shift.
    skip_secs += FOOTAGE_TRIM_SEC
    ss_args = ["-ss", f"{skip_secs:.3f}"]
    zoom_w = int(target_w * FOOTAGE_ZOOM) // 2 * 2
    zoom_h = int(target_h * FOOTAGE_ZOOM) // 2 * 2
    push = settings.video.footage_zoom
    if push > 0:
        # Smooth push-in: work at 2× resolution so zoompan's sub-pixel steps do
        # not jitter, then ease (sine in-out) from 1.0 to 1+push over the shot.
        frames = max(1, round(duration * VID_FPS))
        vf = (
            f"setpts=PTS/{FOOTAGE_SPEED},"
            f"scale={zoom_w * 2}:{zoom_h * 2}:force_original_aspect_ratio=increase,"
            f"crop={target_w * 2}:{target_h * 2},"
            f"fps={VID_FPS},"
            f"zoompan=z='1+{push:.4f}*(1-cos(PI*min(on/{frames},1)))/2'"
            f":x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)'"
            f":d=1:s={target_w}x{target_h}:fps={VID_FPS},"
            f"setsar=1,"
            f"{FOOTAGE_GRADE_VF}"
        )
    else:
        vf = (
            f"setpts=PTS/{FOOTAGE_SPEED},"
            f"scale={zoom_w}:{zoom_h}:force_original_aspect_ratio=increase,"
            f"crop={target_w}:{target_h},"
            f"setsar=1,"
            f"fps={VID_FPS},"
            f"{FOOTAGE_GRADE_VF}"
        )
    return _run(
        [
            "ffmpeg", "-y",
            "-stream_loop", "-1",   # loop input if shorter than -t
        ] + ss_args + [
            "-i", vid_path,
            "-t", f"{duration:.3f}",
            "-vf", vf,
            *_video_encoder_args(crf=23),
            "-pix_fmt", "yuv420p",
            "-an",
            out_path,
        ],
        timeout=120,
    )


# ---------------------------------------------------------------------------
# Full video assembly
# ---------------------------------------------------------------------------

def _find_music_track() -> str | None:
    """Return a random background music track from the local music/ cache, or None."""
    if not os.path.isdir(MUSIC_DIR):
        return None
    tracks = [
        os.path.join(MUSIC_DIR, f)
        for f in os.listdir(MUSIC_DIR)
        if f.lower().endswith((".mp3", ".wav", ".flac", ".ogg", ".m4a"))
    ]
    return random.choice(tracks) if tracks else None


async def _assemble_video(
    image_paths: list[str],
    video_clip_paths: list[str],
    audio_path: str,
    cues: list[tuple[float, float, str]],
    output_path: str,
    workdir: str,
    n_article_clips: int = 0,
    clip_durations: list[float] | None = None,
    hook_text: str | None = None,
    brand: str | None = None,
    logo_path: str | None = None,
    infographics: list[dict] | None = None,
) -> bool:
    """
    Assemble portrait video:
      1. Build per-item silent segments (equal screen time)
      2. Concat segments
      3. Overlay TTS audio
      4. Burn subtitles
    With VIDEO_MONTAGE=hyperframes steps 1, 2 and 4 are replaced by the branded
    framed layout rendered by ``video.hf_montage`` (ffmpeg path = fallback).
    Final file written to output_path.
    """
    audio_dur = _get_audio_duration(audio_path)
    if audio_dur <= 0:
        logger.error("Cannot determine narration duration — aborting assembly")
        return False
    logger.info("Audio duration: %.1f s", audio_dur)

    # Order: first clip → images (pan animation) → remaining clips.
    # This keeps the video opening with motion footage and returns to gameplay after images.
    clips  = list(video_clip_paths)
    images = list(image_paths)
    if clips and images:
        all_media = [clips[0]] + images + clips[1:]
        is_image  = [False] + [True] * len(images) + [False] * len(clips[1:])
    elif clips:
        all_media = clips
        is_image  = [False] * len(clips)
    else:
        all_media = images
        is_image  = [True] * len(images)

    if not all_media:
        logger.error("No media available for video assembly")
        return False

    if clip_durations and images and len(clip_durations) == len(clips):
        # Footage-DB durations cover only the clips: give every image the
        # average clip duration and lay them out in all_media order.
        _clip_d = [max(0.5, float(d)) for d in clip_durations]
        _img_d = [sum(_clip_d) / len(_clip_d)] * len(images)
        clip_durations = [_clip_d[0]] + _img_d + _clip_d[1:]

    if clip_durations and len(clip_durations) == len(all_media):
        # Per-scene durations (footage-DB scene matching) — scaled so the
        # total exactly matches the narration length.
        seg_durs = [max(0.5, float(d)) for d in clip_durations]
        _total = sum(seg_durs)
        seg_durs = [d * audio_dur / _total for d in seg_durs]
        logger.info("Per-scene segment durations: %s", [round(d, 1) for d in seg_durs])
    else:
        seg_durs = [audio_dur / len(all_media)] * len(all_media)  # equal time per item

    # ── Step 1: plan the shots ───────────────────────────────────────────
    # Article clips are always the first n_article_clips entries in `clips`.
    # Track which media indices correspond to article clips for skip logic.
    article_clip_set = set(clips[:n_article_clips])

    # Plan the shots: no video shot is longer than MAX_SEGMENT_SEC (long items
    # are split into several shots), and a source file that appears more than
    # once is never replayed from the same position — every shot continues
    # where the previous use of that file stopped.
    src_len: dict[str, float] = {}
    consumed: dict[str, float] = {}
    plan: list[tuple[str, bool, float, float]] = []   # (media, is_image, dur, skip)
    for media, img_flag, dur in zip(all_media, is_image, seg_durs):
        if img_flag:
            plan.append((media, True, dur, 0.0))
            continue
        base_skip = YT_CLIP_SKIP if media in article_clip_set else 0.0
        if media not in src_len:
            src_len[media] = _get_audio_duration(media)
        n_parts = max(1, math.ceil(dur / MAX_SEGMENT_SEC - 1e-6))
        part = dur / n_parts
        for _ in range(n_parts):
            offset = max(base_skip, consumed.get(media, 0.0))
            if src_len[media] > 0 and offset + part > src_len[media] + 0.05:
                if src_len[media] > part:
                    logger.warning(
                        "Source %s exhausted — replaying from the start",
                        os.path.basename(media),
                    )
                offset = base_skip if src_len[media] - base_skip > part else 0.0
            consumed[media] = offset + part
            plan.append((media, False, part, offset))

    # ── Steps 1-2: build segments (parallel) + concat ─────────────────────
    async def _build_raw(
        seg_w: int, seg_h: int, name: str, extra_vf: str = "",
    ) -> tuple[str, list[float]] | None:
        """Cut every planned shot to seg_w×seg_h and concat them.

        Returns (path, durations of the shots that made it in) or None.
        """
        async def _build_segment(i, media, img_flag, dur, skip):
            seg_path = os.path.join(workdir, f"{name}_seg_{i:03d}.mp4")
            if img_flag:
                ok = await asyncio.to_thread(
                    _make_image_segment, media, dur, seg_path, seg_w, seg_h,
                )
            else:
                ok = await asyncio.to_thread(
                    _make_video_segment, media, dur, seg_path, skip, seg_w, seg_h,
                )
            return seg_path if ok else None

        seg_results = await asyncio.gather(
            *[_build_segment(i, *p) for i, p in enumerate(plan)]
        )
        segments: list[str] = []
        durations: list[float] = []
        for i, p in enumerate(seg_results):
            if p is None:
                logger.warning("Skipping failed segment %d", i)
                continue
            segments.append(p)
            durations.append(plan[i][2])

        if not segments:
            logger.error("All segments failed — cannot build video")
            return None

        concat_txt = os.path.join(workdir, f"{name}_concat.txt")
        with open(concat_txt, "w", encoding="utf-8") as fh:
            for s in segments:
                escaped = s.replace("'", "'\\''")
                fh.write(f"file '{escaped}'\n")

        raw_mp4 = os.path.join(workdir, f"{name}.mp4")
        hd_vf = f"{HD_FILTER_VF}," if settings.video.hd_filter else ""
        extra = f"{extra_vf}," if extra_vf else ""
        # Re-encode (not -c copy) so all segments share an identical timebase /
        # GOP structure. With -c copy, transitions between image segments and
        # video segments can leave a brief PTS gap that desyncs downstream
        # filters, causing visible glitches for one GOP.
        ok = await _run_async(
            ["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", concat_txt,
             "-vf", f"fps={VID_FPS},setsar=1,{hd_vf}{extra}format=yuv420p",
             *_video_encoder_args(crf=20),
             "-pix_fmt", "yuv420p",
             "-video_track_timescale", "15360",
             "-an",
             raw_mp4],
            timeout=300,
        )
        return (raw_mp4, durations) if ok else None

    # Branded Hyperframes layout: footage in a smaller frame, subtitles / hook /
    # progress drawn in HTML. Any failure falls back to the full-frame ffmpeg path.
    mixed_video: str | None = None
    if settings.video.montage == "hyperframes":
        if not hf_montage.available():
            logger.warning("VIDEO_MONTAGE=hyperframes but npx is not on PATH — using ffmpeg montage")
        else:
            built = await _build_raw(
                hf_montage.INNER_W, hf_montage.INNER_H, "hf_raw",
                extra_vf=hf_montage.FOOTAGE_NOISE_VF,
            )
            if built:
                raw_hf, durs = built
                cuts = [sum(durs[:i]) for i in range(1, len(durs))]
                mixed_video = await hf_montage.render_montage(
                    raw_hf, cuts, cues, audio_dur, workdir,
                    brand=brand or hf_montage.brand_for({}), hook_text=hook_text,
                    logo_path=logo_path, infographics=infographics,
                )
            if not mixed_video:
                logger.warning("Hyperframes montage failed — falling back to ffmpeg montage")
    layout_done = mixed_video is not None

    if mixed_video is None:
        built = await _build_raw(VID_W, VID_H, "raw")
        if not built:
            return False
        mixed_video = built[0]

    # ── Step 3: add audio ─────────────────────────────────────────────────
    # Use -stream_loop so the video loops if somehow still shorter than audio.
    # -t audio_dur ensures we never cut the audio short.
    mixed_mp4 = os.path.join(workdir, "mixed.mp4")
    ok = await _run_async(
        [
            "ffmpeg", "-y",
            "-stream_loop", "-1",
            "-i", mixed_video,
            "-i", audio_path,
            "-map", "0:v",
            "-map", "1:a",
            "-c:v", "copy",
            "-c:a", "aac",
            "-ar", "44100",
            "-t", f"{audio_dur:.3f}",
            "-movflags", "+faststart",
            mixed_mp4,
        ],
        timeout=120,
    )
    if not ok:
        return False

    # ── Step 3.5: optional background music ──────────────────────────────────
    music_track = _find_music_track()  # local music/ folder only
    if music_track:
        music_mp4 = os.path.join(workdir, "music_mixed.mp4")
        music_dur = _get_audio_duration(music_track)
        music_start = random.uniform(0, max(0.0, music_dur - audio_dur - 1))
        ok_music = await _run_async(
            [
                "ffmpeg", "-y",
                "-i", mixed_mp4,
                "-ss", f"{music_start:.3f}",
                "-stream_loop", "-1",
                "-i", music_track,
                "-filter_complex",
                "[1:a]volume=0.12[bg];[0:a][bg]amix=inputs=2:normalize=0[aout]",
                "-map", "0:v", "-map", "[aout]",
                "-c:v", "copy", "-c:a", "aac",
                "-t", f"{audio_dur:.3f}",
                "-movflags", "+faststart",
                music_mp4,
            ],
            timeout=120,
        )
        if ok_music:
            mixed_mp4 = music_mp4
            logger.info("Background music added: %s", os.path.basename(music_track))
        else:
            logger.warning("Music mixing failed — continuing without background music")

    # ── Step 4: burn subtitles (Pillow PNG → ffmpeg overlay) ───────────────
    # Uses only the always-available `overlay` filter — no libass/libfreetype.
    # Skipped when the Hyperframes layout already drew subtitles and hook.
    final_mp4 = os.path.join(workdir, "final.mp4")
    if layout_done:
        subs_ok = True
        shutil.copy2(mixed_mp4, final_mp4)
    else:
        subs_ok = await _burn_subtitles_pillow(
            mixed_mp4, cues, final_mp4, workdir, hook_text=hook_text,
        )
    if not subs_ok:
        logger.warning("Subtitle burn failed — sending video without subtitles")
        shutil.copy2(mixed_mp4, final_mp4)

    shutil.copy2(final_mp4, output_path)
    return os.path.exists(output_path)
