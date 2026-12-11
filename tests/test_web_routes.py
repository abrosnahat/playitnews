from datetime import datetime, timezone

import pytest


@pytest.fixture()
def client(tmp_path, monkeypatch):
    import database
    monkeypatch.setattr(database, "DB_PATH", str(tmp_path / "t.db"))
    from web import create_app
    app = create_app()
    app.config["TESTING"] = True
    pid = database.create_scheduled_post(
        article_url="https://x/1", article_title="Hello", post_text="<b>Hi</b> #tag",
        image_paths=[], scheduled_at=datetime.now(timezone.utc), ru_post_text="Привет",
    )
    return app.test_client(), pid


def test_feed_and_single_post(client):
    c, pid = client
    r = c.get("/api/posts?status=active")
    assert r.status_code == 200
    data = r.get_json()
    assert data["total"] == 1 and data["posts"][0]["id"] == pid
    assert data["posts"][0]["en_video_exists"] is False
    r = c.get(f"/api/posts/{pid}")
    assert r.get_json()["published_platforms"] == []
    assert c.get("/api/posts/424242").status_code == 404


def test_projects_endpoint(client):
    c, _ = client
    data = c.get("/api/projects").get_json()
    assert "projects" in data and "default" in data


def test_task_status_and_stream_idle(client):
    c, pid = client
    assert c.get(f"/api/posts/{pid}/task-status").get_json()["running"] is False
    r = c.get(f"/api/posts/{pid}/video-stream")
    assert r.mimetype == "text/event-stream"
    assert b"No active task" in r.data


def test_publish_validates_platform(client):
    c, pid = client
    assert c.post(f"/api/posts/{pid}/publish/myspace").status_code == 400


def test_generate_video_validation(client):
    c, pid = client
    assert c.post(f"/api/posts/{pid}/generate-video", json={"lang": "de"}).status_code == 400
    assert c.post("/api/posts/999/generate-video", json={"lang": "en"}).status_code == 404


def test_media_route_is_sandboxed(client):
    c, _ = client
    assert c.get("/api/media?path=C:/Windows/win.ini").status_code == 403
    assert c.get("/api/media?path=").status_code == 403


def test_mark_done_records_required_platforms(client):
    c, pid = client
    import database
    database.update_post_status(pid, "sent")
    assert c.post(f"/api/posts/{pid}/mark-done").status_code == 200
    plats = set(database.get_published_platforms(pid))
    assert plats  # every required platform is now recorded
    assert c.get("/api/posts?status=active").get_json()["total"] == 0


def test_bad_pagination_params_do_not_500(client):
    c, _ = client
    assert c.get("/api/posts?page=abc&per_page=x").status_code == 200


def test_upload_too_large_returns_413(client):
    c, _ = client
    c.application.config["MAX_CONTENT_LENGTH"] = 10
    r = c.post("/api/posts/manual", data={"title": "t", "body": "x" * 100})
    assert r.status_code == 413
    assert "error" in r.get_json()
