"""Small helpers shared by the services and the web layer."""
from __future__ import annotations

import asyncio
import os
import re

import config

PROJECT_ROOT = os.path.realpath(config.BASE_DIR)


def run_async(coro):
    """Run a coroutine to completion from synchronous code.

    Each call gets its own event loop on purpose: dashboard jobs run in their
    own threads and some of them (ffmpeg, yt-dlp) block inside coroutines, so a
    shared loop would stall unrelated work (e.g. a Telegram publish) while a
    video renders.
    """
    return asyncio.run(coro)


def clean_text(text: str) -> str:
    """Strip Telegram HTML and Markdown formatting for plain-text captions."""
    text = re.sub(r'<[^>]+>', '', text or "")
    text = re.sub(r'[*_`~]', '', text)
    text = re.sub(r'\[([^\]]+)\]\([^)]+\)', r'\1', text)  # [text](url) → text
    return text.strip()


def inside_project(path: str) -> str | None:
    """Return the resolved absolute path if *path* is inside the project
    directory, else None. Uses commonpath on realpath'ed values, so neither a
    sibling dir with the same prefix (``playitnews2``) nor a symlink/``..``
    escape passes the check."""
    try:
        full = os.path.realpath(os.path.abspath(path))
        if os.path.commonpath([PROJECT_ROOT, full]) != PROJECT_ROOT:
            return None
    except ValueError:  # different drives on Windows
        return None
    return full


def existing(paths) -> list[str]:
    """Filter a list of file paths down to those that still exist on disk."""
    return [p for p in (paths or []) if p and os.path.exists(p)]
