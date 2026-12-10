import os
import sqlite3
from datetime import datetime, timezone

import pytest


@pytest.fixture()
def db(tmp_path, monkeypatch):
    import database
    monkeypatch.setattr(database, "DB_PATH", str(tmp_path / "t.db"))
    database.init_db()
    pid = database.create_scheduled_post(
        article_url="https://x/1", article_title="T", post_text="en", image_paths=["a.jpg"],
        scheduled_at=datetime.now(timezone.utc), ru_post_text="ru",
    )
    return database, pid


def test_generated_video_path_per_lang(db):
    database, pid = db
    database.set_generated_video_path(pid, "en.mp4")
    database.set_generated_video_path(pid, "ru.mp4", lang="ru")
    assert database.get_generated_video_path(pid) == "en.mp4"
    assert database.get_generated_video_path(pid, lang="ru") == "ru.mp4"
    with pytest.raises(ValueError):
        database.get_generated_video_path(pid, lang="de")


def test_add_and_remove_media_path(db):
    database, pid = db
    database.add_media_path(pid, "video", "v.mp4")
    database.add_media_path(pid, "video", "v.mp4")   # dedup
    database.add_media_path(pid, "image", "b.jpg")
    post = database.get_scheduled_post(pid)
    assert post["video_paths"] == ["v.mp4"]
    assert post["image_paths"] == ["a.jpg", "b.jpg"]
    assert database.remove_media_path(pid, "image", "a.jpg") is True
    assert database.remove_media_path(pid, "image", "a.jpg") is False
    assert database.get_scheduled_post(pid)["image_paths"] == ["b.jpg"]
    with pytest.raises(ValueError):
        database.add_media_path(pid, "audio", "x")
