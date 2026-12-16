"""Branded short-video layout rendered with Hyperframes (HTML → MP4).

The footage (already cut to the framed window by ``video.assemble``) is shown
inside a smaller, gradient-bordered frame on an animated red/white brand
background, with the word-level subtitles, the opening hook headline, cut
effects and a progress bar drawn as HTML/GSAP. Narration, music and footage
selection are untouched — this module only replaces the montage layer.

``render_montage`` returns a silent 1080×1920 MP4 (audio is muxed afterwards
by ``video.assemble``) or ``None`` so the caller can fall back to the legacy
ffmpeg + Pillow path.
"""
from __future__ import annotations

import asyncio
import html
import json
import logging
import os
import re
import shutil
import subprocess

import config
from settings import settings
from video.common import HOOK_CARD_SEC, VID_FPS
from video.subtitles import _find_system_font_path

logger = logging.getLogger(__name__)

_HF_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "hf")

# Layout (1080×1920 canvas). The footage window sits under the brand header
# and above the subtitles; its padding is the gradient border.
FRAME_X, FRAME_Y, FRAME_W, FRAME_H = 54, 310, 972, 1180
FRAME_BORDER = 9
INNER_W = FRAME_W - 2 * FRAME_BORDER   # size every footage segment is cut to
INNER_H = FRAME_H - 2 * FRAME_BORDER
_SUB_TOP, _SUB_H = 1510, 240
_PROGRESS_TOP = 1760

# Film grain baked into the footage before the Hyperframes render (temporal
# noise changes every frame, so it reads as live grain).
FOOTAGE_NOISE_VF = "noise=alls=16:allf=t+u"


def available() -> bool:
    """True when Hyperframes can be launched (Node's npx on PATH)."""
    return shutil.which("npx") is not None


def brand_for(post: dict) -> str:
    """Header text: ``video.brand`` from projects.json, else the project title."""
    project = config.get_project(post.get("project"))
    brand = (project.get("video") or {}).get("brand") or project.get("title") or ""
    return str(brand).strip().upper()


def logo_for(post: dict) -> str | None:
    """Absolute path of ``video.logo`` (projects.json, relative to the repo) if it exists."""
    logo = (config.get_project(post.get("project")).get("video") or {}).get("logo")
    if not logo:
        return None
    path = logo if os.path.isabs(logo) else os.path.join(config.BASE_DIR, logo)
    return path if os.path.isfile(path) else None


def _brand_html(brand: str, logo_name: str | None) -> str:
    if logo_name:
        return f'<img id="logo" src="{html.escape(logo_name)}" alt="" />'
    words = brand.split() or ["NEWS"]
    first, rest = words[0], " ".join(words[1:])
    out = f'<span class="b1">{html.escape(first)}</span>'
    if rest:
        out += f'<span class="b2">{html.escape(rest)}</span>'
    return out


def _font_face(project_dir: str) -> str:
    src = _find_system_font_path()
    if not src:
        return ""
    ext = os.path.splitext(src)[1] or ".ttf"
    name = f"display{ext}"
    shutil.copy2(src, os.path.join(project_dir, name))
    return f'@font-face {{ font-family: "HFDisplay"; src: url("{name}"); }}'


def _words_html(cues: list[tuple[float, float, str]], duration: float) -> str:
    rows = []
    for start, end, text in cues:
        text = (text or "").strip()
        if not text or start >= duration:
            continue
        end = min(end, duration)
        dur = max(0.05, end - start)
        rows.append(
            f'    <div class="w" data-start="{start:.3f}" data-duration="{dur:.3f}">'
            f"<span>{html.escape(text)}</span></div>"
        )
    return "\n".join(rows)


def _hook_html(hook_text: str | None, hook_sec: float) -> str:
    text = (hook_text or "").strip()
    if not text or hook_sec <= 0:
        return ""
    return (
        f'  <div id="hook" data-start="0" data-duration="{hook_sec:.3f}">'
        f'<div class="band"><span class="txt">{html.escape(text)}</span></div></div>'
    )


def _e(text: str) -> str:
    return html.escape(text or "")


_COUNT_RE = re.compile(r"(\D*?)(\d{1,3}(?:([ ,.\u00a0])\d{3})+|\d+)(\D*)")


def _count_spec(value: str) -> dict | None:
    """Count-up parameters for a plain number like "$300,000" / "5"; None → show it as is."""
    m = _COUNT_RE.fullmatch(value.strip())
    if not m:
        return None
    prefix, num, sep, suffix = m.group(1), m.group(2), m.group(3) or "", m.group(4)
    target = int(re.sub(r"\D", "", num))
    if target < 2 or target > 9_999_999:
        return None
    return {"prefix": prefix, "suffix": suffix, "sep": sep, "to": target}


def _card_body(card: dict) -> str:
    kind = card["type"]
    if kind == "profile":
        facts = "".join(
            f'<div class="fact"><div class="fact-l">{_e(f["label"])}</div>'
            f'<div class="fact-v">{_e(f["value"])}</div></div>' for f in card["facts"]
        )
        return f'<div class="gt pf-name">{_e(card["name"])}</div><div class="facts">{facts}</div>'
    if kind == "stat":
        size = 210 if len(card["value"]) <= 4 else 140 if len(card["value"]) <= 8 else 100
        return (f'<div class="gt st-val" style="font-size:{size}px">{_e(card["value"])}</div>'
                f'<div class="st-label">{_e(card["label"])}</div>')
    if kind == "quote":
        return (f'<div class="gt q-mark">“</div><div class="q-text">{_e(card["text"])}</div>'
                f'<div class="gt q-author">— {_e(card["author"])}</div>')
    if kind == "event":
        chips = "".join(
            f'<div class="ev-chip"><i></i><span>{_e(card[f])}</span></div>'
            for f in ("date", "place") if card.get(f)
        )
        return f'<div class="gt ev-title">{_e(card["title"])}</div><div class="ev-chips">{chips}</div>'
    if kind == "result":
        meta = "".join(
            f'<div class="rs-chip">{_e(card[f])}</div>' for f in ("round", "time") if card.get(f)
        )
        lose = f'<div class="rs-lose"><i></i>{_e(card["loser"])}</div>' if card.get("loser") else ""
        return (f'<div class="gt rs-win">{_e(card["winner"])}</div>'
                f'<div class="gt rs-method">{_e(card["method"])}</div>'
                f'<div class="rs-meta">{meta}</div>{lose}')
    if kind == "change":
        label = f'<div class="ch-label">{_e(card["label"])}</div>' if card.get("label") else ""
        # Long values don't fit side by side: stack them (before / arrow / after).
        stack = len(card["before"]) + len(card["after"]) > 14
        after_px = 110 if len(card["after"]) <= 6 else 88 if len(card["after"]) <= 10 else 72
        before_px = 70 if len(card["before"]) <= 6 else 54
        return (f'<div class="gt ch-subject">{_e(card["subject"])}</div>{label}'
                f'<div class="ch-row{" stack" if stack else ""}">'
                f'<div class="ch-before" style="font-size:{before_px}px">{_e(card["before"])}</div>'
                f'<div class="ch-arrow"></div>'
                f'<div class="gt ch-after" style="font-size:{after_px}px">{_e(card["after"])}</div></div>')
    if kind == "bars":
        rows = "".join(
            f'<div class="br-row"><div class="br-head"><span class="br-l">{_e(it["label"])}</span>'
            f'<span class="gt br-v">{_e(it["value"])}</span></div>'
            f'<div class="br-track"><div class="br-fill" style="width:{pct * 100:.1f}%"></div></div></div>'
            for it, pct in zip(card["items"], card["pcts"])
        )
        return f'<div class="gt ls-title">{_e(card["title"])}</div>{rows}'
    rows = "".join(
        f'<div class="ls-row"><div class="ls-num">{i}</div><div class="ls-txt">{_e(item)}</div></div>'
        for i, item in enumerate(card["items"], 1)
    )
    return f'<div class="gt ls-title">{_e(card["title"])}</div>{rows}'


def _infographics_html(cards: list[dict]) -> str:
    """Cards drawn inside the footage frame (scrim + framed panel); animated by scene.js.

    Status badges are emitted last so they stay on top of a card.
    """
    out = []
    ordered = sorted(enumerate(cards), key=lambda ic: ic[1]["type"] == "badge")
    for i, card in ordered:
        timing = f'data-start="{card["start"]:.3f}" data-duration="{card["duration"]:.3f}"'
        if card["type"] == "badge":
            out.append(
                f'        <div class="badge b-{card["status"]}" id="ig-{i}" {timing}>'
                f'<i></i><span>{_e(card["label"])}</span></div>'
            )
            continue
        out.append(
            f'        <div class="ig ig-{card["type"]}" id="ig-{i}" {timing}>'
            f'<div class="scrim"></div><div class="panel"><div class="panel-in">'
            f'{_card_body(card)}</div></div></div>'
        )
    return "\n".join(out)


def write_project(
    project_dir: str,
    footage_path: str,
    cuts: list[float],
    cues: list[tuple[float, float, str]],
    duration: float,
    brand: str,
    hook_text: str | None,
    logo_path: str | None = None,
    infographics: list[dict] | None = None,
) -> None:
    """Materialise the Hyperframes project (index.html + assets) in *project_dir*."""
    os.makedirs(os.path.join(project_dir, "media"), exist_ok=True)
    shutil.copy2(footage_path, os.path.join(project_dir, "media", "footage.mp4"))
    shutil.copy2(os.path.join(_HF_DIR, "gsap.min.js"), project_dir)
    shutil.copy2(os.path.join(_HF_DIR, "scene.js"), project_dir)
    logo_name = None
    if logo_path:
        logo_name = "logo" + (os.path.splitext(logo_path)[1].lower() or ".png")
        shutil.copy2(logo_path, os.path.join(project_dir, logo_name))

    hook_sec = min(HOOK_CARD_SEC, duration) if (hook_text or "").strip() else 0.0
    cards = [c for c in (infographics or []) if c["start"] < duration]
    data = {
        "duration": round(duration, 3), "cuts": [round(c, 3) for c in cuts], "hook_sec": hook_sec,
        "cards": [
            {"id": f"ig-{i}", "type": c["type"], "start": c["start"], "duration": c["duration"],
             "count": _count_spec(c["value"]) if c["type"] == "stat" else None}
            for i, c in enumerate(cards)
        ],
    }
    # "</" inside inline JSON would end the <script> block early.
    data_json = json.dumps(data).replace("</", "<\\/")

    with open(os.path.join(_HF_DIR, "template.html"), encoding="utf-8") as fh:
        page = fh.read()
    values = {
        "FONT_FACE": _font_face(project_dir),
        "FRAME_X": FRAME_X, "FRAME_Y": FRAME_Y, "FRAME_W": FRAME_W, "FRAME_H": FRAME_H,
        "SUB_TOP": _SUB_TOP, "SUB_H": _SUB_H, "PROGRESS_TOP": _PROGRESS_TOP,
        "DURATION": f"{duration:.3f}",
        "BRAND_HTML": _brand_html(brand, logo_name),
        "BRAND_CLASS": "has-logo" if logo_name else "",
        "HOOK_HTML": _hook_html(hook_text, hook_sec),
        "IG_HTML": _infographics_html(cards),
        "WORDS_HTML": _words_html(cues, duration),
        "DATA_JSON": data_json,
    }
    for key, val in values.items():
        page = page.replace("{{" + key + "}}", str(val))
    with open(os.path.join(project_dir, "index.html"), "w", encoding="utf-8") as fh:
        fh.write(page)


def _render_sync(project_dir: str, output_path: str) -> bool:
    cmd = [
        shutil.which("npx") or "npx", "--yes", settings.video.hf_cli, "render", ".",
        "--output", output_path, "--fps", str(VID_FPS), "--quiet",
    ]
    env = {**os.environ, "DO_NOT_TRACK": "1", "HYPERFRAMES_NO_TELEMETRY": "1"}
    try:
        proc = subprocess.run(
            cmd, cwd=project_dir, env=env, capture_output=True,
            timeout=settings.video.hf_timeout_s, check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        logger.warning("Hyperframes render failed to run: %s", exc)
        return False
    if proc.returncode != 0 or not os.path.exists(output_path) or not os.path.getsize(output_path):
        tail = (proc.stderr or proc.stdout or b"").decode("utf-8", errors="replace")[-600:]
        logger.warning("Hyperframes render failed (exit %s): %s", proc.returncode, tail)
        return False
    return True


async def render_montage(
    footage_path: str,
    cuts: list[float],
    cues: list[tuple[float, float, str]],
    duration: float,
    workdir: str,
    brand: str,
    hook_text: str | None = None,
    logo_path: str | None = None,
    infographics: list[dict] | None = None,
) -> str | None:
    """Render the branded layout; returns the silent MP4 path or None on failure."""
    project_dir = os.path.join(workdir, "hf")
    output_path = os.path.join(workdir, "hf_render.mp4")
    try:
        write_project(project_dir, footage_path, cuts, cues, duration, brand, hook_text,
                      logo_path, infographics)
    except Exception as exc:
        logger.warning("Could not build Hyperframes project: %s", exc)
        return None
    logger.info("Rendering branded montage with Hyperframes (%.1f s, %d cuts)…", duration, len(cuts))
    ok = await asyncio.to_thread(_render_sync, project_dir, output_path)
    return output_path if ok else None
