"""
SQLite storage for the FOOTAGE DATABASE index (``footage_db/footage.db``).

Replaces the single ``index.json`` (tens of MB because every record carried
its embedding) that had to be parsed in full on every ``load_index()`` and
rewritten in full on every edit. Records (metadata, tags) live as JSON in
``clips``; embeddings live as float32 BLOBs in ``embeddings`` and are read
into one numpy matrix for scoring. Every write is a short transaction, so
the bot's background indexer and dashboard edits no longer race, and a
``version`` counter in ``meta`` replaces file-mtime change detection.

A legacy ``index.json`` is imported on first use and renamed to
``index.json.migrated`` (the file is never deleted).
"""
from __future__ import annotations

import json
import logging
import os
import sqlite3
import threading
from typing import Iterable

import numpy as np

import config

logger = logging.getLogger(__name__)

FOOTAGE_DIR = os.path.join(config.BASE_DIR, "footage_db")
DB_PATH = os.path.join(FOOTAGE_DIR, "footage.db")
LEGACY_INDEX_PATH = os.path.join(FOOTAGE_DIR, "index.json")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS clips (
    id         TEXT PRIMARY KEY,
    file       TEXT NOT NULL DEFAULT '',
    reviewed   INTEGER NOT NULL DEFAULT 0,
    data       TEXT NOT NULL,              -- JSON record WITHOUT the embedding
    updated_at TEXT DEFAULT (datetime('now')),
    created_at TEXT DEFAULT (datetime('now'))  -- when the clip was first indexed
);
CREATE INDEX IF NOT EXISTS idx_clips_file ON clips(file);
CREATE TABLE IF NOT EXISTS embeddings (
    id  TEXT PRIMARY KEY REFERENCES clips(id) ON DELETE CASCADE,
    dim INTEGER NOT NULL,
    vec BLOB NOT NULL                      -- float32 little-endian
);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
INSERT OR IGNORE INTO meta (key, value) VALUES ('version', '0');
"""

_init_lock = threading.Lock()
_initialized = False


class IndexCorruptError(RuntimeError):
    """Legacy index.json exists but cannot be parsed; migration refused."""


def connect() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, timeout=60)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init() -> None:
    """Create the schema (once per process) and import a legacy index.json."""
    global _initialized
    if _initialized:
        return
    with _init_lock:
        if _initialized:
            return
        os.makedirs(FOOTAGE_DIR, exist_ok=True)
        with connect() as conn:
            try:
                conn.execute("PRAGMA journal_mode=WAL")
            except sqlite3.OperationalError:
                pass
            conn.executescript(_SCHEMA)
            _migrate(conn)
            n = conn.execute("SELECT COUNT(*) FROM clips").fetchone()[0]
        if n == 0 and os.path.exists(LEGACY_INDEX_PATH):
            _migrate_legacy()
        _initialized = True


def _migrate(conn: sqlite3.Connection) -> None:
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(clips)")}
    if "created_at" not in cols:
        conn.execute("ALTER TABLE clips ADD COLUMN created_at TEXT")
        # Для старых строк лучшей оценки времени индексации нет — берём updated_at.
        conn.execute("UPDATE clips SET created_at = COALESCE(updated_at, datetime('now'))")


# ---------------------------------------------------------------------------
# legacy import
# ---------------------------------------------------------------------------

def _read_legacy_index(path: str) -> list[dict]:
    with open(path, "r", encoding="utf-8") as fh:
        raw = fh.read()
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        # Хвост-мусор после валидного списка (прерванная запись) — берём валидный префикс.
        try:
            data, _ = json.JSONDecoder().raw_decode(raw)
            logger.warning("index.json has trailing garbage (%s) — using the valid prefix", exc)
        except json.JSONDecodeError:
            raise IndexCorruptError(f"{path} is not valid JSON ({exc})") from exc
    if not isinstance(data, list):
        raise IndexCorruptError(f"{path} does not contain a JSON list ({type(data).__name__})")
    return data


def _migrate_legacy() -> None:
    records = _read_legacy_index(LEGACY_INDEX_PATH)
    logger.warning("Importing %d records from legacy %s into %s …",
                   len(records), LEGACY_INDEX_PATH, DB_PATH)
    with connect() as conn:
        for rec in records:
            if rec.get("id"):
                _upsert(conn, rec)
        _bump(conn)
    try:
        os.replace(LEGACY_INDEX_PATH, LEGACY_INDEX_PATH + ".migrated")
    except OSError as exc:
        logger.warning("Could not rename legacy index.json: %s", exc)
    logger.warning("Footage index migrated to SQLite (%d records)", len(records))


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

def _bump(conn: sqlite3.Connection) -> None:
    conn.execute("UPDATE meta SET value = CAST(value AS INTEGER) + 1 WHERE key = 'version'")


def _encode(vec: Iterable[float]) -> bytes:
    return np.asarray(list(vec), dtype="<f4").tobytes()


def _decode(blob: bytes) -> list[float]:
    return np.frombuffer(blob, dtype="<f4").astype(float).tolist()


_DERIVED_KEYS = ("embedding", "indexed_at")   # stored in columns, not in ``data``


def _row_to_record(row, embedding: list[float] | None = None) -> dict:
    rec = json.loads(row["data"])
    if "created_at" in row.keys():
        rec["indexed_at"] = row["created_at"] or ""
    if embedding is not None:
        rec["embedding"] = embedding
    return rec


def _upsert(conn: sqlite3.Connection, record: dict) -> None:
    data = {k: v for k, v in record.items() if k not in _DERIVED_KEYS}
    # created_at ставится только при первой вставке; при обновлении сохраняется.
    conn.execute(
        "INSERT INTO clips (id, file, reviewed, data, updated_at, created_at) "
        "VALUES (?, ?, ?, ?, datetime('now'), datetime('now')) "
        "ON CONFLICT(id) DO UPDATE SET file = excluded.file, reviewed = excluded.reviewed, "
        "data = excluded.data, updated_at = excluded.updated_at",
        (record["id"], record.get("file", "") or "", 1 if record.get("reviewed") else 0,
         json.dumps(data, ensure_ascii=False)),
    )
    emb = record.get("embedding")
    # An empty / missing embedding means "unknown", never "delete the stored one".
    if emb:
        conn.execute(
            "INSERT INTO embeddings (id, dim, vec) VALUES (?, ?, ?) "
            "ON CONFLICT(id) DO UPDATE SET dim = excluded.dim, vec = excluded.vec",
            (record["id"], len(emb), _encode(emb)),
        )


# ---------------------------------------------------------------------------
# public API
# ---------------------------------------------------------------------------

def version() -> int:
    init()
    with connect() as conn:
        return int(conn.execute("SELECT value FROM meta WHERE key = 'version'").fetchone()[0])


def count() -> int:
    init()
    with connect() as conn:
        return conn.execute("SELECT COUNT(*) FROM clips").fetchone()[0]


def embeddings_count() -> int:
    init()
    with connect() as conn:
        return conn.execute("SELECT COUNT(*) FROM embeddings").fetchone()[0]


def load_records(with_embeddings: bool = False) -> list[dict]:
    """All records in indexing order (oldest first; ``indexed_at`` attached).
    Embeddings only when asked for (slow path)."""
    init()
    with connect() as conn:
        if not with_embeddings:
            return [_row_to_record(r) for r in conn.execute(
                "SELECT data, created_at FROM clips ORDER BY created_at, rowid")]
        rows = conn.execute(
            "SELECT c.data AS data, c.created_at AS created_at, e.vec AS vec "
            "FROM clips c LEFT JOIN embeddings e ON e.id = c.id "
            "ORDER BY c.created_at, c.rowid"
        ).fetchall()
    return [_row_to_record(r, _decode(r["vec"]) if r["vec"] is not None else []) for r in rows]


def get_record(video_id: str, with_embedding: bool = True) -> dict | None:
    init()
    with connect() as conn:
        row = conn.execute(
            "SELECT c.data AS data, c.created_at AS created_at, e.vec AS vec "
            "FROM clips c LEFT JOIN embeddings e ON e.id = c.id WHERE c.id = ?", (video_id,),
        ).fetchone()
    if row is None:
        return None
    if not with_embedding:
        return _row_to_record(row)
    return _row_to_record(row, _decode(row["vec"]) if row["vec"] is not None else [])


def locate(video_id: str, with_embedding: bool = True) -> dict | None:
    """Find by exact id, or by a filename fragment (pasted from a log line)."""
    video_id = (video_id or "").strip()
    stem = os.path.splitext(os.path.basename(video_id))[0]
    for key in (stem, video_id):
        if key:
            rec = get_record(key, with_embedding)
            if rec is not None:
                return rec
    if not stem:
        return None
    init()
    with connect() as conn:
        rows = conn.execute(
            "SELECT id, file FROM clips WHERE file LIKE ? ORDER BY id", (f"%{stem}%",)
        ).fetchall()
    exact = [r for r in rows if os.path.splitext(os.path.basename(r["file"]))[0] == stem]
    pick = (exact or rows)
    return get_record(pick[0]["id"], with_embedding) if pick else None


def records_by_ids(ids: Iterable[str]) -> dict[str, dict]:
    init()
    ids = list(ids)
    out: dict[str, dict] = {}
    with connect() as conn:
        for i in range(0, len(ids), 500):
            chunk = ids[i:i + 500]
            marks = ",".join("?" for _ in chunk)
            for row in conn.execute(
                    f"SELECT id, data, created_at FROM clips WHERE id IN ({marks})", chunk):
                out[row["id"]] = _row_to_record(row)
    return out


def ids_without_embeddings() -> list[str]:
    init()
    with connect() as conn:
        return [r[0] for r in conn.execute(
            "SELECT c.id FROM clips c LEFT JOIN embeddings e ON e.id = c.id WHERE e.id IS NULL ORDER BY c.id"
        )]


def embeddings_matrix() -> tuple[list[str], np.ndarray]:
    """``(ids, matrix[n, dim])`` of every stored embedding (float32)."""
    init()
    with connect() as conn:
        rows = conn.execute("SELECT id, dim, vec FROM embeddings ORDER BY id").fetchall()
    if not rows:
        return [], np.zeros((0, 0), dtype="<f4")
    dim = max(r["dim"] for r in rows)
    mat = np.zeros((len(rows), dim), dtype="<f4")
    ids: list[str] = []
    for i, r in enumerate(rows):
        v = np.frombuffer(r["vec"], dtype="<f4")
        mat[i, :len(v)] = v
        ids.append(r["id"])
    return ids, mat


def upsert(record: dict) -> None:
    """Insert or update one record (and its embedding when present)."""
    init()
    with connect() as conn:
        _upsert(conn, record)
        _bump(conn)


def upsert_many(records: Iterable[dict]) -> int:
    init()
    n = 0
    with connect() as conn:
        for rec in records:
            if rec.get("id"):
                _upsert(conn, rec)
                n += 1
        if n:
            _bump(conn)
    return n


def delete(video_id: str) -> bool:
    init()
    with connect() as conn:
        cur = conn.execute("DELETE FROM clips WHERE id = ?", (video_id,))
        if cur.rowcount:
            _bump(conn)
        return bool(cur.rowcount)


def replace_all(records: list[dict]) -> None:
    """Make the table equal to ``records`` (upsert all, delete the rest).

    Stored embeddings of records that carry no ``embedding`` are preserved.
    """
    init()
    keep = {r["id"] for r in records if r.get("id")}
    with connect() as conn:
        for rec in records:
            if rec.get("id"):
                _upsert(conn, rec)
        existing = [r[0] for r in conn.execute("SELECT id FROM clips")]
        stale = [i for i in existing if i not in keep]
        for i in range(0, len(stale), 500):
            chunk = stale[i:i + 500]
            conn.execute(f"DELETE FROM clips WHERE id IN ({','.join('?' for _ in chunk)})", chunk)
        _bump(conn)
