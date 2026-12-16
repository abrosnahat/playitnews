"""VTT parsing, fonts, PIL subtitle rendering, hook card."""
from __future__ import annotations

import asyncio
import concurrent.futures
import logging
import os
import re

from video.common import HOOK_CARD_SEC, VID_FPS, VID_H, VID_W, _HOOK_FADE_SEC, _run_async, _video_encoder_args

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# VTT → SRT conversion (edge-tts produces word-level VTT)
# ---------------------------------------------------------------------------

def _parse_vtt_entries(vtt_path: str) -> list[dict]:
    """Return list of {start, end, text} from a VTT file."""
    with open(vtt_path, "r", encoding="utf-8") as fh:
        content = fh.read()

    entries: list[dict] = []
    for block in re.split(r"\n{2,}", content.strip()):
        block = block.strip()
        if not block or block.startswith("WEBVTT") or block.startswith("NOTE"):
            continue
        lines = block.splitlines()
        ts_line = next((l for l in lines if "-->" in l), None)
        if not ts_line:
            continue
        parts = ts_line.split("-->")
        start = parts[0].strip()
        # drop any positional cue settings after the end timestamp
        end = parts[1].strip().split()[0]
        text_parts = [
            l.strip()
            for l in lines
            if "-->" not in l and not re.match(r"^\d+$", l.strip()) and l.strip()
        ]
        text = " ".join(text_parts).strip()
        if text:
            entries.append({"start": start, "end": end, "text": text})
    return entries


def _vtt_ts_to_sec(ts: str) -> float:
    """Convert VTT/SRT timestamp (HH:MM:SS,mmm or HH:MM:SS.mmm or MM:SS.mmm) to seconds."""
    try:
        ts = ts.strip().replace(",", ".")
        if ts.count(":") == 1:
            ts = "00:" + ts
        h, m, rest = ts.split(":")
        s_parts = rest.split(".")
        s  = int(s_parts[0])
        ms = int(s_parts[1][:3].ljust(3, "0")) if len(s_parts) > 1 else 0
        return int(h) * 3600 + int(m) * 60 + s + ms / 1000
    except Exception:
        return 0.0


def _parse_vtt_cues(vtt_path: str) -> list[tuple[float, float, str]]:
    """
    Parse a VTT/SRT file and return [(start_sec, end_sec, text), ...].
    Each cue keeps its exact timing from the file.
    """
    entries = _parse_vtt_entries(vtt_path)
    cues = []
    for e in entries:
        t_start = _vtt_ts_to_sec(e["start"])
        t_end   = _vtt_ts_to_sec(e["end"])
        text    = e["text"].strip()
        if text and t_end > t_start:
            cues.append((t_start, t_end, text))
    return cues


def _font_candidates() -> list[str]:
    _win_fonts = os.path.join(os.environ.get("WINDIR", r"C:\\Windows"), "Fonts")
    return [
        # Windows
        os.path.join(_win_fonts, "impact.ttf"),
        os.path.join(_win_fonts, "arialbd.ttf"),
        os.path.join(_win_fonts, "arial.ttf"),
        os.path.join(_win_fonts, "seguiemj.ttf"),
        # macOS
        "/System/Library/Fonts/Supplemental/Impact.ttf",
        "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
        "/System/Library/Fonts/Supplemental/Arial.ttf",
        "/System/Library/Fonts/Helvetica.ttc",
        # Linux
        "/usr/share/fonts/truetype/msttcorefonts/Impact.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    ]


def _find_system_font_path() -> str | None:
    """First existing display font (Impact preferred) — shared by Pillow and Hyperframes."""
    return next((p for p in _font_candidates() if os.path.exists(p)), None)


def _find_system_font(size: int):
    """Return a PIL ImageFont, preferring Impact on macOS."""
    from PIL import ImageFont
    for path in _font_candidates():
        if os.path.exists(path):
            try:
                return ImageFont.truetype(path, size)
            except Exception:
                continue
    return ImageFont.load_default()


async def _burn_subtitles_pillow(
    mixed_mp4: str,
    cues: list[tuple[float, float, str]],
    output_mp4: str,
    workdir: str,
    hook_text: str | None = None,
) -> bool:
    """
    Burn subtitles using frame extraction + Pillow composite + single re-encode.
    Works with any ffmpeg build — no libass/libfreetype/drawtext needed.

    cues: word-level [(start_sec, end_sec, word)] from edge-tts WordBoundary
    events — exact TTS timing, no estimation or splitting needed.
    hook_text: optional headline rendered as a card over the first
    HOOK_CARD_SEC seconds (on top of the word subtitles).

    Pipeline:
      1. Extract video frames at VID_FPS
      2. Composite the current word onto each frame with Pillow
      3. Re-encode frames → mp4, mux original audio back in one pass
    """
    from PIL import Image

    if not cues:
        logger.warning("No subtitle cues — skipping subtitle burn")
        return False
    logger.info("Burning %d word-level subtitle cues", len(cues))
    hook_text = (hook_text or "").strip()
    if hook_text and HOOK_CARD_SEC > 0:
        logger.info("Hook card for %.1fs: '%s'", HOOK_CARD_SEC, hook_text)
    else:
        hook_text = ""

    frames_dir = os.path.join(workdir, "frames")
    os.makedirs(frames_dir, exist_ok=True)

    EXTRACT_FPS = VID_FPS  # 30 fps — matches target output framerate

    # 1. Extract frames — force portrait 1080x1920 and correct SAR
    ok = await _run_async(
        [
            "ffmpeg", "-y",
            "-i", mixed_mp4,
            "-vf", (
                f"scale={VID_W}:{VID_H}:force_original_aspect_ratio=increase,"
                f"crop={VID_W}:{VID_H},"
                f"setsar=1,"
                f"fps={EXTRACT_FPS}"
            ),
            "-f", "image2",
            os.path.join(frames_dir, "frame_%06d.png"),
        ],
        timeout=180,
    )
    if not ok:
        logger.warning("Frame extraction failed")
        return False

    # 2. Build a lookup: for each frame index → subtitle text (or None)
    frame_files = sorted(f for f in os.listdir(frames_dir) if f.endswith(".png"))
    if not frame_files:
        logger.warning("No frames extracted")
        return False

    def _composite_frame(fname: str) -> None:
        """Composite subtitle text onto a single frame."""
        idx = int(fname.replace("frame_", "").replace(".png", ""))
        t   = (idx - 1) / EXTRACT_FPS

        text: str | None = None
        cue_start: float = 0.0
        for t_start, t_end, cue_text in cues:
            if t_start <= t < t_end:
                text = cue_text
                cue_start = t_start
                break

        show_hook = bool(hook_text) and t < HOOK_CARD_SEC
        if not text and not show_hook:
            return

        fpath = os.path.join(frames_dir, fname)
        try:
            base    = Image.open(fpath).convert("RGBA")
            overlay = Image.new("RGBA", base.size, (0, 0, 0, 0))
            if show_hook:
                _render_hook_card_onto(hook_text, overlay, t)
            if text:
                scale = _bounce_scale(t - cue_start)
                _render_subtitle_onto(text, overlay, scale=scale)
            combined = Image.alpha_composite(base, overlay).convert("RGB")
            combined.save(fpath, "PNG")
        except Exception as exc:
            logger.debug("Frame composite error %s: %s", fname, exc)

    # Run compositing in a thread pool (Pillow is CPU-bound) — parallel across all cores
    loop = asyncio.get_event_loop()
    with concurrent.futures.ThreadPoolExecutor() as pool:
        await loop.run_in_executor(
            pool,
            lambda: list(pool.map(_composite_frame, frame_files)),
        )

    # 3. Re-encode frames + original audio, force portrait dimensions
    ok = await _run_async(
        [
            "ffmpeg", "-y",
            "-framerate", str(EXTRACT_FPS),
            "-i", os.path.join(frames_dir, "frame_%06d.png"),
            "-i", mixed_mp4,
            "-map", "0:v",
            "-map", "1:a",
            "-vf", f"scale={VID_W}:{VID_H},setsar=1",
            *_video_encoder_args(crf=20),
            "-pix_fmt", "yuv420p",
            "-c:a", "aac",
            "-ar", "44100",
            "-b:a", "192k",
            "-movflags", "+faststart",
            "-shortest",
            output_mp4,
        ],
        timeout=300,
    )
    return ok


_SUB_GRAD_TOP    = (0xDC, 0x0A, 0x0A)   # #DC0A0A logo red  (logo "UFC")
_SUB_GRAD_BOTTOM = (255, 255, 255)       # white  (logo "NEWS")

# Duration of the bounce-in animation per word (seconds)
_BOUNCE_DUR = 0.18


def _bounce_scale(elapsed: float) -> float:
    """easeOutBack: scale goes 0 → ~1.30 → 1.0 over _BOUNCE_DUR seconds."""
    p = min(1.0, elapsed / _BOUNCE_DUR)
    c1 = 1.70158
    c3 = c1 + 1.0
    return 1.0 + c3 * (p - 1.0) ** 3 + c1 * (p - 1.0) ** 2


def _render_subtitle_onto(
    text: str, img, scale: float = 1.0,
    font_size: int = 112, center_y: int | None = None,
) -> None:
    """Composite subtitle text onto an RGBA PIL image in-place.
    Uses Impact font, red→white gradient fill and italic shear (top leans right).
    scale: bounce-in scale factor (easeOutBack, 0→1.3→1.0).
    font_size / center_y: override size and vertical centre of the text block
    (defaults = regular subtitle position; the hook card reuses this renderer).
    """
    from PIL import Image, ImageDraw

    font      = _find_system_font(font_size)

    # Measure lines using a temporary draw on a throwaway image
    _tmp = ImageDraw.Draw(Image.new("RGBA", (1, 1)))
    max_w   = VID_W - 80
    words   = text.split()
    lines: list[str] = []
    current = ""
    for word in words:
        candidate = (current + " " + word).strip()
        bbox = _tmp.textbbox((0, 0), candidate, font=font)
        if (bbox[2] - bbox[0]) > max_w and current:
            lines.append(current)
            current = word
        else:
            current = candidate
    if current:
        lines.append(current)

    line_h  = font_size + 18
    total_h = len(lines) * line_h
    y_start = (center_y if center_y is not None else VID_H - 330) - total_h // 2

    # --- Render text to a separate RGBA layer ---
    text_layer = Image.new("RGBA", (VID_W, VID_H), (0, 0, 0, 0))
    draw_t     = ImageDraw.Draw(text_layer)

    cur_y = y_start
    for line in lines:
        bbox_measure = draw_t.textbbox((0, 0), line, font=font)
        line_w = bbox_measure[2] - bbox_measure[0]
        x = (VID_W - line_w) // 2 - bbox_measure[0]

        # Thin black outline (2 px offset in 4 directions)
        for dx, dy in ((-2, 0), (2, 0), (0, -2), (0, 2)):
            draw_t.text((x + dx, cur_y + dy), line, font=font, fill=(0, 0, 0, 255))

        # Gradient fill (white top → cyan bottom)
        bbox = draw_t.textbbox((x, cur_y), line, font=font)
        ly0, ly1 = bbox[1], bbox[3]
        lh = max(1, ly1 - ly0)

        grad = Image.new("RGBA", (VID_W, lh), (0, 0, 0, 0))
        for gy in range(lh):
            t = gy / (lh - 1) if lh > 1 else 0
            r = int(_SUB_GRAD_TOP[0] + (_SUB_GRAD_BOTTOM[0] - _SUB_GRAD_TOP[0]) * t)
            g = int(_SUB_GRAD_TOP[1] + (_SUB_GRAD_BOTTOM[1] - _SUB_GRAD_TOP[1]) * t)
            b = int(_SUB_GRAD_TOP[2] + (_SUB_GRAD_BOTTOM[2] - _SUB_GRAD_TOP[2]) * t)
            ImageDraw.Draw(grad).line([(0, gy), (VID_W, gy)], fill=(r, g, b, 255))

        mask_full = Image.new("L", (VID_W, VID_H), 0)
        ImageDraw.Draw(mask_full).text((x, cur_y), line, font=font, fill=255)
        line_mask = mask_full.crop((0, ly0, VID_W, ly1))
        grad.putalpha(line_mask)
        text_layer.paste(grad, (0, ly0), mask=line_mask)

        cur_y += line_h

    # --- Italic shear: top of text leans right ---
    shear  = 0.18
    affine = (1, shear, -shear * y_start, 0, 1, 0)
    text_layer = text_layer.transform(
        (VID_W, VID_H), Image.AFFINE, affine, resample=Image.BICUBIC,
    )

    # --- Bounce-in scale: resize layer around text-block centre ---
    if abs(scale - 1.0) > 0.005:
        from PIL import Image as _PILImage
        cx = VID_W // 2
        cy = y_start + total_h // 2
        new_w = max(1, int(VID_W * scale))
        new_h = max(1, int(VID_H * scale))
        scaled = text_layer.resize((new_w, new_h), _PILImage.BICUBIC)
        dest = _PILImage.new("RGBA", (VID_W, VID_H), (0, 0, 0, 0))
        ox = cx - round(cx * scale)
        oy = cy - round(cy * scale)
        dest.paste(scaled, (ox, oy))
        text_layer = dest

    # --- Composite onto caller's image ---
    img.alpha_composite(text_layer)


_HOOK_FONT_SIZE = 128
_HOOK_CENTER_Y  = int(VID_H * 0.30)


def _render_hook_card_onto(text: str, img, t: float) -> None:
    """Composite the opening hook card onto an RGBA PIL image in-place.

    Same look as the word subtitles (Impact, gradient, black outline, italic
    shear) via ``_render_subtitle_onto``, but larger, upper-cased and placed in
    the upper third of the frame, over a full-width dark translucent band sized
    to the text block. The text pops in with the same easeOutBack bounce; the
    whole card fades out over the last ``_HOOK_FADE_SEC`` of ``HOOK_CARD_SEC``.
    """
    from PIL import Image, ImageDraw

    # Measure the text block at scale 1.0 so the band has a stable size.
    probe = Image.new("RGBA", (VID_W, VID_H), (0, 0, 0, 0))
    _render_subtitle_onto(
        text.upper(), probe, scale=1.0,
        font_size=_HOOK_FONT_SIZE, center_y=_HOOK_CENTER_Y,
    )
    bbox = probe.getchannel("A").getbbox()

    layer = Image.new("RGBA", (VID_W, VID_H), (0, 0, 0, 0))
    if bbox:
        pad = 40
        ImageDraw.Draw(layer).rectangle(
            [(0, max(0, bbox[1] - pad)), (VID_W, min(VID_H, bbox[3] + pad))],
            fill=(0, 0, 0, 150),
        )
    _render_subtitle_onto(
        text.upper(), layer, scale=_bounce_scale(t),
        font_size=_HOOK_FONT_SIZE, center_y=_HOOK_CENTER_Y,
    )

    remaining = HOOK_CARD_SEC - t
    if remaining < _HOOK_FADE_SEC:
        alpha = max(0.0, remaining / _HOOK_FADE_SEC)
        layer.putalpha(layer.getchannel("A").point(lambda v: int(v * alpha)))

    img.alpha_composite(layer)
