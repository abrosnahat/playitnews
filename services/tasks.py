"""Background task registry for dashboard jobs (video generation, publishing).

SQLite (``tasks`` / ``task_events``, see database.init_db) is the single
source of truth: whether a job is running for a post, its progress log and
cancel requests all live there, so

* the state survives dashboard restarts (stale rows are marked
  ``interrupted`` on start-up instead of silently vanishing),
* the log does not grow in process memory — finished tasks are pruned,
* a second "start" for a post that is already running is rejected instead of
  overwriting the queue of the live worker,
* any process can observe progress (SSE readers poll the table; an in-process
  condition variable wakes them up immediately).

Usage::

    handle = tasks.start(post_id, "video", lambda h: run_job(h, ...), params={...})
    handle.push("Step 1/4 …")                 # progress event
    if handle.cancel_requested(): ...

    tasks.status(post_id, "video")            # {"running": bool, "logs": [...]}
    tasks.stream(post_id, "video")            # generator of SSE lines
"""
from __future__ import annotations

import json
import logging
import os
import socket
import threading
import time
from typing import Callable, Iterator

import database as db

logger = logging.getLogger(__name__)

WORKER = f"{socket.gethostname()}:{os.getpid()}"

_cond = threading.Condition()
_current = threading.local()          # .handle → TaskHandle of the running job thread


class TaskBusy(RuntimeError):
    """A task of this kind is already running for the post."""


class TaskHandle:
    def __init__(self, task_id: int, post_id: int, kind: str, params: dict) -> None:
        self.id = task_id
        self.post_id = post_id
        self.kind = kind
        self.params = params
        self._cancel_seen = False

    def push(self, message: str, type_: str = "progress") -> None:
        db.add_task_event(self.id, type_, message)
        with _cond:
            _cond.notify_all()

    def cancel_requested(self) -> bool:
        """True once a cancel was requested (sticky after the first positive check)."""
        if not self._cancel_seen and db.task_cancel_requested(self.id):
            self._cancel_seen = True
        return self._cancel_seen

    def __repr__(self) -> str:
        return f"TaskHandle(#{self.id} {self.kind} post={self.post_id})"


def _thread_name(kind: str, post_id: int, task_id: int) -> str:
    return f"task-{kind}-{post_id}-{task_id}"


def _thread_alive(name: str) -> bool:
    return any(t.name == name for t in threading.enumerate())


def _pid_alive(pid: int) -> bool:
    if pid == os.getpid():
        return True
    if os.name == "nt":
        import ctypes
        SYNCHRONIZE = 0x00100000
        handle = ctypes.windll.kernel32.OpenProcess(SYNCHRONIZE, False, pid)
        if not handle:
            return False
        ctypes.windll.kernel32.CloseHandle(handle)
        return True
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def _worker_alive(worker: str) -> bool:
    """Is the process that owns ``worker`` ('host:pid') still running on this host?"""
    host, _, pid = (worker or "").rpartition(":")
    if host != socket.gethostname() or not pid.isdigit():
        return True   # another host — can't tell, assume alive
    return _pid_alive(int(pid))


def _is_live(task: dict) -> bool:
    """Running row AND its worker still exists (thread here, or process elsewhere)."""
    if task["status"] != db.TASK_RUNNING:
        return False
    if task["worker"] != WORKER:
        return _worker_alive(task["worker"])
    return _thread_alive(_thread_name(task["kind"], task["post_id"], task["id"]))


def startup_cleanup(prune_days: int = 14) -> None:
    """Mark tasks left 'running' by dead processes as interrupted, prune old ones."""
    n = 0
    for task in db.list_running_tasks():
        if not _worker_alive(task["worker"]):
            db.finish_task(task["id"], "interrupted")
            n += 1
    if n:
        logger.warning("Marked %d stale running task(s) as interrupted", n)
    pruned = db.prune_tasks(prune_days)
    if pruned:
        logger.info("Pruned %d finished task(s) older than %d days", pruned, prune_days)


def start(post_id: int, kind: str, fn: Callable[[TaskHandle], object],
          params: dict | None = None, *, allow_duplicate: bool = False) -> TaskHandle:
    """Run ``fn(handle)`` in a daemon thread registered as task ``kind`` for ``post_id``.

    Raises :class:`TaskBusy` if such a task is already live, unless
    ``allow_duplicate``. ``fn`` may raise: the task ends as ``error`` and the
    message is pushed as an ``error`` event; return value is stored as result.
    """
    running = db.get_running_task(post_id, kind)
    if running is not None:
        if _is_live(running):
            if not allow_duplicate:
                raise TaskBusy(f"{kind} task already in progress for post #{post_id}")
        else:
            db.finish_task(running["id"], "interrupted")

    task_id = db.create_task(post_id, kind, params, WORKER)
    handle = TaskHandle(task_id, post_id, kind, dict(params or {}))

    def _run() -> None:
        _current.handle = handle
        status, result = "done", None
        try:
            result = fn(handle)
            if handle.cancel_requested():
                status = "cancelled"
        except Exception as exc:  # noqa: BLE001 — surfaced to the dashboard
            status, result = "error", str(exc)
            handle.push(f"Fatal error: {exc}", "error")
            logger.exception("Task #%d (%s, post #%d) failed", task_id, kind, post_id)
        finally:
            _current.handle = None
            db.finish_task(task_id, status, result)
            with _cond:
                _cond.notify_all()

    threading.Thread(target=_run, daemon=True, name=_thread_name(kind, post_id, task_id)).start()
    return handle


def current() -> TaskHandle | None:
    """Handle of the task running in the calling thread (None outside a job)."""
    return getattr(_current, "handle", None)


def status(post_id: int, kind: str) -> dict:
    """``{"running": bool, "logs": [{"type", "message"}, ...], "task_id", "last_event_id"}``."""
    task = db.get_latest_task(post_id, kind)
    if task is None:
        return {"running": False, "logs": [], "task_id": None, "last_event_id": 0}
    running = _is_live(task)
    if task["status"] == db.TASK_RUNNING and not running:
        db.finish_task(task["id"], "interrupted")
    events = db.get_task_events(task["id"])
    return {
        "running": running,
        "logs": [{"type": e["type"], "message": e["message"]} for e in events],
        "task_id": task["id"],
        "last_event_id": events[-1]["id"] if events else 0,
    }


def cancel(post_id: int, kind: str) -> bool:
    task = db.get_running_task(post_id, kind)
    if task is None:
        return False
    db.request_task_cancel(task["id"])
    db.add_task_event(task["id"], "progress", "⛔ Cancellation requested…")
    with _cond:
        _cond.notify_all()
    return True


def reset(post_id: int, kind: str) -> bool:
    """Force-clear a stuck task (marks it interrupted; the thread, if any, keeps running)."""
    task = db.get_running_task(post_id, kind)
    if task is None:
        return False
    db.request_task_cancel(task["id"])
    db.finish_task(task["id"], "interrupted")
    with _cond:
        _cond.notify_all()
    return True


def _sse(obj: dict) -> str:
    return f"data: {json.dumps(obj, ensure_ascii=False)}\n\n"


def stream(post_id: int, kind: str, *, after: int = 0, heartbeat: float = 30.0,
           idle_label: str = "No active task") -> Iterator[str]:
    """Server-Sent-Events generator for the post's latest ``kind`` task.

    Replays events with id > ``after`` and then follows the task until it
    reaches a terminal state, emitting ``heartbeat`` while idle and ``closed``
    at the end. If no task is running, a single ``done`` event is sent (same
    contract as the old in-memory queues).
    """
    task = db.get_latest_task(post_id, kind)
    if task is None or not _is_live(task):
        yield _sse({"type": "done", "message": idle_label})
        return
    task_id = task["id"]
    last_id = after
    last_beat = time.monotonic()
    while True:
        events = db.get_task_events(task_id, after_id=last_id)
        for e in events:
            last_id = e["id"]
            yield _sse({"type": e["type"], "message": e["message"], "id": e["id"]})
        if events:
            last_beat = time.monotonic()
        current_task = db.get_task(task_id)
        if current_task is None or current_task["status"] != db.TASK_RUNNING:
            # Drain anything pushed between the last fetch and the status flip.
            for e in db.get_task_events(task_id, after_id=last_id):
                last_id = e["id"]
                yield _sse({"type": e["type"], "message": e["message"], "id": e["id"]})
            yield _sse({"type": "closed"})
            return
        with _cond:
            _cond.wait(timeout=1.0)
        if time.monotonic() - last_beat >= heartbeat:
            yield _sse({"type": "heartbeat"})
            last_beat = time.monotonic()


class _DetailLogBridge(logging.Handler):
    """Mirror INFO records from worker modules into the running task's log.

    While a job thread is active, every record emitted by the heavy worker
    modules (video assembly, whisper timing, Instagram/YouTube/CDN upload) is
    pushed as a ``detail`` event so the dashboard can show sub-steps live.
    """

    def emit(self, record: logging.LogRecord) -> None:
        handle = current()
        if handle is None:
            return
        try:
            handle.push(record.getMessage(), "detail")
        except Exception:  # noqa: BLE001 — logging must never break the job
            pass


_bridge: _DetailLogBridge | None = None


def install_log_bridge(logger_names: tuple[str, ...]) -> None:
    """Attach the detail bridge to the given loggers (idempotent).

    They still propagate to the root handlers for stdout / file logging.
    """
    global _bridge
    if _bridge is None:
        _bridge = _DetailLogBridge()
        _bridge.setLevel(logging.INFO)
    for name in logger_names:
        lg = logging.getLogger(name)
        if _bridge not in lg.handlers:
            lg.addHandler(_bridge)
