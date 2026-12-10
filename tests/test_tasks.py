import threading
import time

import pytest


@pytest.fixture()
def tasks_env(tmp_path, monkeypatch):
    import database
    monkeypatch.setattr(database, "DB_PATH", str(tmp_path / "t.db"))
    database.init_db()
    from services import tasks
    return database, tasks


def _wait(pred, timeout=5.0):
    end = time.time() + timeout
    while time.time() < end:
        if pred():
            return True
        time.sleep(0.02)
    return False


def test_task_lifecycle_and_status(tasks_env):
    database, tasks = tasks_env
    gate = threading.Event()

    def job(h):
        h.push("step 1")
        gate.wait(5)
        h.push("step 2")
        return {"ok": True}

    h = tasks.start(7, "video", job, params={"lang": "en"})
    assert _wait(lambda: len(tasks.status(7, "video")["logs"]) == 1)
    st = tasks.status(7, "video")
    assert st["running"] is True and st["logs"][0]["message"] == "step 1"

    with pytest.raises(tasks.TaskBusy):
        tasks.start(7, "video", job)

    gate.set()
    assert _wait(lambda: not tasks.status(7, "video")["running"])
    st = tasks.status(7, "video")
    assert [l["message"] for l in st["logs"]] == ["step 1", "step 2"]
    assert database.get_task(h.id)["status"] == "done"
    assert tasks.status(7, "publish")["running"] is False


def test_task_error_is_recorded(tasks_env):
    database, tasks = tasks_env

    def job(h):
        raise RuntimeError("boom")

    h = tasks.start(1, "video", job)
    assert _wait(lambda: database.get_task(h.id)["status"] == "error")
    logs = tasks.status(1, "video")["logs"]
    assert logs[-1]["type"] == "error" and "boom" in logs[-1]["message"]


def test_cancel_flag_and_cancelled_status(tasks_env):
    database, tasks = tasks_env
    started = threading.Event()

    def job(h):
        started.set()
        while not h.cancel_requested():
            time.sleep(0.02)
        return "stopped"

    h = tasks.start(2, "video", job)
    started.wait(5)
    assert tasks.cancel(2, "video") is True
    assert _wait(lambda: database.get_task(h.id)["status"] == "cancelled")


def test_stream_replays_and_closes(tasks_env):
    database, tasks = tasks_env
    gate = threading.Event()

    def job(h):
        h.push("a")
        gate.wait(5)
        h.push("b", "done")

    tasks.start(3, "video", job)
    assert _wait(lambda: len(tasks.status(3, "video")["logs"]) == 1)
    gen = tasks.stream(3, "video")
    first = next(gen)
    assert '"message": "a"' in first
    gate.set()
    rest = "".join(gen)
    assert '"message": "b"' in rest and '"type": "closed"' in rest


def test_stream_without_task_sends_done(tasks_env):
    _, tasks = tasks_env
    out = list(tasks.stream(99, "publish", idle_label="No active publish"))
    assert len(out) == 1 and "No active publish" in out[0]


def test_startup_cleanup_interrupts_dead_workers(tasks_env):
    database, tasks = tasks_env
    tid = database.create_task(5, "video", {}, "otherhost-not-me:1")
    # Same host but a pid that certainly does not exist → interrupted.
    import socket
    tid2 = database.create_task(6, "video", {}, f"{socket.gethostname()}:999999")
    tasks.startup_cleanup()
    assert database.get_task(tid)["status"] == "running"      # unknown host: left alone
    assert database.get_task(tid2)["status"] == "interrupted"
