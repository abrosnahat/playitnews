"""Footage DB review queue: lightweight cached view over the index.

The dashboard's "check indexed clips, fix wrong tags" screen needs the index
without embeddings; this module keeps that view cached and serialises writes
(Flask is threaded — concurrent load→modify→save cycles would lose updates).
"""
from __future__ import annotations

import asyncio
import functools
import logging
import os
import threading

logger = logging.getLogger(__name__)

_cache = {"mtime": None, "records": [], "fighters": [], "total": 0, "reviewed": 0}
_cache_lock = threading.Lock()
_write_lock = threading.Lock()


def serialized_write(fn):
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        with _write_lock:
            return fn(*args, **kwargs)
    return wrapper


def _index_mtime():
    import footage_db as fdb
    try:
        return fdb.index_mtime()
    except OSError:
        return None


def snapshot() -> dict:
    """Embedding-free view of the index, reloaded only when it changes."""
    import footage_db as fdb
    mtime = _index_mtime()
    with _cache_lock:
        if _cache["mtime"] == mtime and mtime is not None:
            return _cache
        records, counts, reviewed = [], {}, 0
        for r in fdb.load_index():
            for f in r.get("fighter", []):
                counts[f] = counts.get(f, 0) + 1
            if r.get("reviewed"):
                reviewed += 1
                continue
            records.append({
                "id": r.get("id", ""),
                "file": r.get("file", ""),
                "title": r.get("title", ""),
                "fighter": r.get("fighter", []),
                "action": r.get("action", []),
                "event": r.get("event", ""),
                "description": r.get("description", ""),
                "duration": r.get("duration", 0),
                "upload_date": r.get("upload_date", ""),
                "indexed_at": r.get("indexed_at", ""),
                "needs_review": r.get("needs_review") or [],
                "media_path": fdb.clip_abspath(r),
                "missing": not os.path.exists(fdb.clip_abspath(r)),
            })
        # Свежепроиндексированные — первыми; подозрительные (needs_review) — в начало очереди
        records.sort(key=lambda x: x["indexed_at"], reverse=True)
        records.sort(key=lambda x: 0 if x["needs_review"] else 1)
        _cache.update(
            mtime=mtime,
            records=records,
            fighters=[n for n, _ in sorted(counts.items(), key=lambda kv: -kv[1])[:300]],
            total=len(records) + reviewed,
            reviewed=reviewed,
        )
        return _cache


def cached_record(video_id: str) -> dict | None:
    with _cache_lock:
        return next((dict(r) for r in _cache["records"] if r["id"] == video_id), None)


def _touch_mtime() -> None:
    _cache["mtime"] = _index_mtime()


def forget(video_id: str, *, reviewed: bool = True) -> None:
    """Drop a handled clip from the cached queue without re-reading the index."""
    with _cache_lock:
        recs = _cache["records"]
        _cache["records"] = [r for r in recs if r["id"] != video_id]
        if len(_cache["records"]) != len(recs):
            if reviewed:
                _cache["reviewed"] += 1
            else:
                _cache["total"] = max(0, _cache["total"] - 1)
        _touch_mtime()


def update_duration(video_id: str, duration: float) -> None:
    with _cache_lock:
        for r in _cache["records"]:
            if r["id"] == video_id:
                r["duration"] = duration
        _touch_mtime()


def _clean_list(value) -> list[str]:
    if isinstance(value, str):
        value = value.split(",")
    return [str(v).strip() for v in (value or []) if str(v).strip()]


@serialized_write
def mark(video_id: str, data: dict) -> tuple[bool, bool]:
    """Mark a clip as checked, applying tag changes first if any.

    Returns ``(found, changed)``; raises TimeoutError when the index lock is busy.
    """
    import footage_db as fdb
    record = cached_record(video_id) or fdb.find_record(video_id)
    if record is None:
        return False, False
    fighter = _clean_list(data.get("fighter"))
    action = [a.lower() for a in _clean_list(data.get("action"))]
    event = str(data.get("event") or "").strip()
    description = str(data.get("description") or "").strip()
    changed = (
        fighter != record.get("fighter", [])
        or action != record.get("action", [])
        or event != (record.get("event") or "")
        or description != (record.get("description") or "")
    )
    if changed:
        ok = asyncio.run(fdb.relabel_video(
            record["id"], fighter=fighter, action=action, event=event,
            description=description, reviewed=True,
        ))
    else:
        ok = fdb.mark_reviewed(record["id"], True)
    if not ok:
        return False, changed
    forget(record["id"])
    return True, changed


@serialized_write
def trim(video_id: str, start: float, end: float) -> float | None:
    import footage_db as fdb
    record = fdb.find_record(video_id)
    if record is None:
        return None
    duration = fdb.trim_video(record["id"], start, end)
    update_duration(record["id"], duration)
    return duration


@serialized_write
def delete(video_id: str) -> bool:
    import footage_db as fdb
    record = fdb.find_record(video_id)
    if record is None or not fdb.remove_video(record["id"]):
        return False
    forget(record["id"], reviewed=False)
    return True
