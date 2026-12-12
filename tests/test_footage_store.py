import json
import os

import numpy as np
import pytest


@pytest.fixture()
def store(tmp_path, monkeypatch):
    import footage_store as fs
    monkeypatch.setattr(fs, "FOOTAGE_DIR", str(tmp_path))
    monkeypatch.setattr(fs, "DB_PATH", str(tmp_path / "footage.db"))
    monkeypatch.setattr(fs, "LEGACY_INDEX_PATH", str(tmp_path / "index.json"))
    monkeypatch.setattr(fs, "_initialized", False)
    return fs


def _rec(i, emb=True, **extra):
    r = {"id": f"vid{i}", "file": f"fighters/x/x_vid{i}.mp4", "fighter": ["A B"], "action": ["punch"],
         "event": "UFC 1", "title": f"t{i}", "description": "", "duration": 10.0}
    if emb:
        r["embedding"] = [1.0 if j == i else 0.0 for j in range(4)]
    r.update(extra)
    return r


def test_migrates_legacy_index_json(store, tmp_path):
    legacy = tmp_path / "index.json"
    legacy.write_text(json.dumps([_rec(0), _rec(1, emb=False)]), encoding="utf-8")
    assert store.count() == 2
    assert not legacy.exists() and (tmp_path / "index.json.migrated").exists()
    assert store.embeddings_count() == 1
    recs = store.load_records()
    assert "embedding" not in recs[0]
    assert store.get_record("vid0")["embedding"] == [1.0, 0.0, 0.0, 0.0]
    assert store.ids_without_embeddings() == ["vid1"]


def test_upsert_keeps_vector_when_embedding_missing(store):
    store.upsert(_rec(2))
    v0 = store.version()
    rec = store.get_record("vid2", with_embedding=False)
    rec["reviewed"] = True
    store.upsert(rec)                       # no "embedding" key → vector untouched
    assert store.get_record("vid2")["embedding"] == [0.0, 0.0, 1.0, 0.0]
    assert store.get_record("vid2")["reviewed"] is True
    assert store.version() == v0 + 1
    store.upsert({**rec, "embedding": []})  # empty list → still untouched
    assert store.embeddings_count() == 1


def test_locate_by_id_and_filename_fragment(store):
    store.upsert(_rec(3))
    assert store.locate("vid3")["id"] == "vid3"
    assert store.locate("x_vid3.mp4")["id"] == "vid3"
    assert store.locate("fighters/x/x_vid3")["id"] == "vid3"
    assert store.locate("nope") is None


def test_delete_and_replace_all(store):
    store.upsert_many([_rec(0), _rec(1), _rec(2)])
    assert store.delete("vid1") is True and store.delete("vid1") is False
    assert store.count() == 2 and store.embeddings_count() == 2
    store.replace_all([_rec(0, emb=False), _rec(5)])
    assert sorted(r["id"] for r in store.load_records()) == ["vid0", "vid5"]
    assert store.get_record("vid0")["embedding"] == [1.0, 0.0, 0.0, 0.0]   # preserved


def test_indexed_at_is_set_once_and_orders_records(store):
    store.upsert(_rec(0))
    with store.connect() as conn:
        conn.execute("UPDATE clips SET created_at = '2024-01-01 00:00:00' WHERE id = 'vid0'")
    store.upsert(_rec(1))
    rec0 = store.get_record("vid0", with_embedding=False)
    assert rec0["indexed_at"] == "2024-01-01 00:00:00"
    rec0["reviewed"] = True
    store.upsert(rec0)                      # re-upsert keeps the original indexing time
    assert store.get_record("vid0")["indexed_at"] == "2024-01-01 00:00:00"
    assert "indexed_at" not in json.loads(
        store.connect().execute("SELECT data FROM clips WHERE id = 'vid0'").fetchone()["data"])
    assert [r["id"] for r in store.load_records()] == ["vid0", "vid1"]


def test_migration_adds_created_at_to_old_schema(store, tmp_path):
    import sqlite3
    conn = sqlite3.connect(store.DB_PATH)
    conn.executescript(store._SCHEMA.replace(",\n    created_at TEXT DEFAULT (datetime('now'))", ""))
    conn.execute("INSERT INTO clips (id, file, reviewed, data, updated_at) VALUES "
                 "('old', 'f.mp4', 0, '{\"id\": \"old\"}', '2023-05-05 10:00:00')")
    conn.commit(); conn.close()
    assert store.get_record("old", with_embedding=False)["indexed_at"] == "2023-05-05 10:00:00"


def test_embeddings_matrix_and_similarity(store):
    store.upsert_many([_rec(0), _rec(1), _rec(2, emb=False)])
    ids, mat = store.embeddings_matrix()
    assert ids == ["vid0", "vid1"] and mat.shape == (2, 4) and mat.dtype == np.dtype("<f4")
    import footage_db
    index, m = footage_db._load_search_space()
    assert [r["id"] for r in index] == ["vid0", "vid1"]
    sims = footage_db._similarities(m, [0.0, 1.0, 0.0, 0.0])
    assert list(np.round(sims, 3)) == [0.0, 1.0]
