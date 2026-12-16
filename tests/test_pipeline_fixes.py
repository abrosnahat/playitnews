import os

import footage_db
import gemini_keys
import planner
from video import assemble
from video.common import _get_audio_duration


def test_validate_scenes_requires_order_and_verbatim():
    script = "One two three four five six. Seven eight nine ten eleven twelve."
    good = {"scenes": [{"text": "One two three four five six."}, {"text": "Seven eight nine ten eleven twelve."}]}
    assert planner._validate_scenes(good, script, "en") is not None

    swapped = {"scenes": [{"text": "Seven eight nine ten eleven twelve."}, {"text": "One two three four five six."}]}
    assert planner._validate_scenes(swapped, script, "en") is None

    paraphrased = {"scenes": [{"text": "Totally different words here."}, {"text": "Seven eight nine ten eleven twelve."}]}
    assert planner._validate_scenes(paraphrased, script, "en") is None


def test_clip_abspath_stays_inside_footage_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(footage_db, "FOOTAGE_DIR", str(tmp_path))
    ok = footage_db.clip_abspath({"file": "fighters/a.mp4"})
    assert ok == os.path.join(str(tmp_path), "fighters", "a.mp4")
    for bad in ("../outside.mp4", "..\\..\\x.mp4", "", str(tmp_path.parent / "abs.mp4")):
        assert not os.path.exists(footage_db.clip_abspath({"file": bad}))
        assert footage_db.clip_abspath({"file": bad}).startswith(os.path.join(str(tmp_path), "_invalid_"))


def test_rotate_key_skips_when_already_rotated(tmp_path, monkeypatch):
    monkeypatch.setattr(gemini_keys, "_KEYS", ["a", "b", "c"])
    monkeypatch.setattr(gemini_keys, "_STATE_PATH", str(tmp_path / "s.json"))
    monkeypatch.setattr(gemini_keys, "_LOCK_PATH", str(tmp_path / "s.json.lock"))
    assert gemini_keys.get_current_key() == "a"
    assert gemini_keys.rotate_key(failed_key="a") == "b"
    # Second worker reports the same exhausted key: no double rotation.
    assert gemini_keys.rotate_key(failed_key="a") == "b"
    assert gemini_keys.get_current_key() == "b"


def test_duration_of_missing_file_is_zero(tmp_path):
    assert _get_audio_duration(str(tmp_path / "nope.mp3")) == 0.0


def test_concat_list_escapes_apostrophes(tmp_path, monkeypatch):
    import asyncio

    seen = {}

    async def fake_run(cmd, timeout=0):
        if "concat" in cmd:
            seen["txt"] = open(cmd[cmd.index("-i") + 1], encoding="utf-8").read()
        return False   # stop after the concat step

    monkeypatch.setattr(assemble, "_run_async", fake_run)
    monkeypatch.setattr(assemble, "_get_audio_duration", lambda p: 10.0)
    monkeypatch.setattr(assemble, "_make_video_segment", lambda *a, **k: True)
    workdir = tmp_path / "it's"
    workdir.mkdir()
    asyncio.run(assemble._assemble_video([], ["c.mp4"], "a.mp3", [], str(tmp_path / "o.mp4"), str(workdir)))
    assert "it'\\''s" in seen["txt"]


def test_retention_sweep(tmp_path, monkeypatch):
    import time
    from datetime import datetime, timedelta, timezone

    import database
    from services import posts

    monkeypatch.setattr(database, "DB_PATH", str(tmp_path / "t.db"))
    database.init_db()
    img_dir, vid_dir = tmp_path / "images", tmp_path / "videos"
    img_dir.mkdir()
    vid_dir.mkdir()
    monkeypatch.setattr(posts, "IMAGES_DIR", str(img_dir))
    monkeypatch.setattr(posts, "VIDEOS_DIR", str(vid_dir))
    monkeypatch.setattr(posts, "PROJECT_ROOT", os.path.realpath(str(tmp_path)))

    old = time.time() - 30 * 86400
    stale_img, live_img, orphan = img_dir / "s.jpg", img_dir / "l.jpg", img_dir / "o.jpg"
    for p in (stale_img, live_img, orphan):
        p.write_bytes(b"x")
        os.utime(p, (old, old))

    stale_id = database.create_scheduled_post(
        article_url="u1", article_title="t", post_text="p", image_paths=[str(stale_img)],
        scheduled_at=datetime.now(timezone.utc),
    )
    live_id = database.create_scheduled_post(
        article_url="u2", article_title="t", post_text="p", image_paths=[str(live_img)],
        scheduled_at=datetime.now(timezone.utc),
    )
    with database.get_conn() as conn:
        conn.execute("UPDATE scheduled_posts SET status='cancelled', created_at=? WHERE id=?",
                     ((datetime.now() - timedelta(days=30)).strftime("%Y-%m-%d %H:%M:%S"), stale_id))

    stats = posts.cleanup_stale_files(14)
    assert stats["posts"] == 1
    assert not stale_img.exists() and not orphan.exists()
    assert live_img.exists()
    assert live_id
    # Повторный прогон: файлов уже нет — пост не считается и не логируется заново.
    assert posts.cleanup_stale_files(14)["posts"] == 0
