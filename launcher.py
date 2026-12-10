"""
Cross-platform launcher for PlayItNews (used by start.ps1 / start.sh).

    .venv/bin/python launcher.py            # bot + dashboard + optional tunnel / bot-api
    .venv/bin/python launcher.py --no-tunnel

Steps (same on Windows, macOS and Linux):
  1. stop stale main.py / webapp.py / cloudflared instances (port & getUpdates conflicts)
  2. if TELEGRAM_LOCAL_API_URL is set: make sure a telegram-bot-api server is
     listening (start ./start_tg_api.* when the binary is available)
  3. start main.py and webapp.py with this interpreter
  4. start a cloudflared quick tunnel (if installed) and print the public URL;
     the log path is shared with bot.py (settings.dashboard.cloudflared_log)
  5. supervise: exit when a child dies, Ctrl+C stops everything
"""
from __future__ import annotations

import argparse
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import time

from dotenv import dotenv_values

ROOT = os.path.dirname(os.path.abspath(__file__))
os.chdir(ROOT)
IS_WIN = os.name == "nt"
ENV = {k: (v or "") for k, v in dotenv_values(os.path.join(ROOT, ".env")).items()}
PORT = 5003
TUNNEL_RE = re.compile(r"https://[a-z0-9-]+\.trycloudflare\.com")


def log(msg: str) -> None:
    print(msg, flush=True)


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

def port_listening(port: int, host: str = "127.0.0.1") -> bool:
    with socket.socket() as s:
        s.settimeout(0.3)
        return s.connect_ex((host, port)) == 0


def wait_for_port(port: int, seconds: float) -> bool:
    end = time.time() + seconds
    while time.time() < end:
        if port_listening(port):
            return True
        time.sleep(0.5)
    return False


def kill_matching(pattern: str) -> None:
    """Terminate processes whose command line matches ``pattern`` (regex)."""
    if IS_WIN:
        ps = (
            "Get-CimInstance Win32_Process | Where-Object { $_.ProcessId -ne %d -and $_.CommandLine -and "
            "$_.CommandLine -match '%s' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force "
            "-ErrorAction SilentlyContinue }" % (os.getpid(), pattern.replace("'", "''"))
        )
        subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True)
    else:
        subprocess.run(["pkill", "-f", pattern], capture_output=True)


def kill_port(port: int) -> None:
    if IS_WIN:
        ps = ("Get-NetTCPConnection -LocalPort %d -State Listen -ErrorAction SilentlyContinue | "
              "Select-Object -ExpandProperty OwningProcess -Unique | ForEach-Object { "
              "Stop-Process -Id $_ -Force -ErrorAction SilentlyContinue }" % port)
        subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True)
    elif shutil.which("lsof"):
        out = subprocess.run(["lsof", "-tnP", "-i", f":{port}"], capture_output=True, text=True).stdout
        for pid in out.split():
            try:
                os.kill(int(pid), signal.SIGTERM)
            except (ValueError, ProcessLookupError, PermissionError):
                pass


def spawn(args: list[str], log_path: str | None = None, hidden: bool = False) -> subprocess.Popen:
    kwargs: dict = {"cwd": ROOT}
    if log_path:
        fh = open(log_path, "ab", buffering=0)
        kwargs.update(stdout=fh, stderr=subprocess.STDOUT)
    if IS_WIN:
        flags = subprocess.CREATE_NEW_PROCESS_GROUP
        if hidden:
            flags |= subprocess.CREATE_NO_WINDOW
        kwargs["creationflags"] = flags
    else:
        kwargs["start_new_session"] = True
    return subprocess.Popen(args, **kwargs)


def stop(proc: subprocess.Popen | None) -> None:
    if proc is None or proc.poll() is not None:
        return
    try:
        proc.terminate()
        proc.wait(timeout=5)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


# ---------------------------------------------------------------------------
# steps
# ---------------------------------------------------------------------------

def cleanup_stale() -> None:
    kill_matching(r"[Pp]ython.*[/\\ ]webapp\.py( |$)")
    kill_matching(r"[Pp]ython.*[/\\ ]main\.py( |$)")
    kill_matching(r"cloudflared.*tunnel")
    kill_port(PORT)
    time.sleep(0.7)


def ensure_bot_api() -> subprocess.Popen | None:
    if not ENV.get("TELEGRAM_LOCAL_API_URL"):
        return None
    port = int(ENV.get("TELEGRAM_LOCAL_API_PORT") or 8088)
    if port_listening(port):
        log(f"  [ok] telegram-bot-api already running on :{port} (external/Docker)")
        return None
    if shutil.which("telegram-bot-api"):
        log("Starting local telegram-bot-api server...")
        script = os.path.join(ROOT, "start_tg_api.ps1" if IS_WIN else "start_tg_api.sh")
        cmd = ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", script] if IS_WIN else ["bash", script]
        proc = spawn(cmd, hidden=True)
        if not wait_for_port(port, 15):
            log("  [fail] telegram-bot-api did not start.")
            stop(proc)
            sys.exit(1)
        log(f"  [ok] telegram-bot-api ready on :{port}")
        return proc
    home = "$env:USERPROFILE" if IS_WIN else "$HOME"
    log(f"[fail] TELEGRAM_LOCAL_API_URL is set but nothing is listening on :{port}\n"
        "       and the telegram-bot-api binary is missing. Options:\n"
        "         * run the Docker image:\n"
        "             docker run -d --name tg-bot-api --restart unless-stopped \\\n"
        f"               -p 127.0.0.1:{port}:8081 -e TELEGRAM_API_ID=... -e TELEGRAM_API_HASH=... \\\n"
        f"               -e TELEGRAM_LOCAL=1 -v {home}/.tgbotapi:/var/lib/telegram-bot-api \\\n"
        "               aiogram/telegram-bot-api:latest\n"
        "         * or remove TELEGRAM_LOCAL_API_URL from .env to use the cloud API (50 MB cap).")
    sys.exit(1)


def start_tunnel(cloudflared_log: str) -> subprocess.Popen | None:
    if not shutil.which("cloudflared"):
        hint = "winget install -e --id Cloudflare.cloudflared" if IS_WIN else "brew install cloudflared"
        log(f"  [info] cloudflared not found. Install: {hint}")
        return None
    log("Starting Cloudflare tunnel...")
    try:
        os.remove(cloudflared_log)
    except OSError:
        pass
    null_cfg = "NUL" if IS_WIN else "/dev/null"
    proc = spawn(["cloudflared", "--config", null_cfg, "tunnel", "--url", f"http://localhost:{PORT}",
                  "--no-autoupdate"], log_path=cloudflared_log, hidden=True)
    url = None
    for _ in range(15):
        time.sleep(1)
        try:
            with open(cloudflared_log, "rb") as fh:
                m = TUNNEL_RE.search(fh.read().decode(errors="ignore"))
            if m:
                url = m.group(0)
                break
        except OSError:
            pass
    if url:
        log(f"\n  [ok] Cloudflare public URL: {url}")
    else:
        log(f"  [warn] cloudflared started but URL not ready - check {cloudflared_log}")
    return proc


def main() -> int:
    ap = argparse.ArgumentParser(description="Start the PlayItNews bot + dashboard")
    ap.add_argument("--no-tunnel", action="store_true", help="do not start cloudflared")
    ap.add_argument("--logs-to-files", action="store_true",
                    help="write bot/web output to <tmp>/playitnews_{bot,web}.log instead of this console")
    args = ap.parse_args()

    os.environ.setdefault("PYTHONIOENCODING", "utf-8")
    os.environ.setdefault("PYTHONUTF8", "1")

    from settings import settings
    cloudflared_log = settings.dashboard.cloudflared_log
    tmp = os.path.dirname(cloudflared_log)

    cleanup_stale()
    procs: dict[str, subprocess.Popen | None] = {}
    procs["tg-api"] = ensure_bot_api()

    bot_log = os.path.join(tmp, "playitnews_bot.log") if args.logs_to_files else None
    web_log = os.path.join(tmp, "playitnews_web.log") if args.logs_to_files else None
    log("Starting Telegram bot (main.py)...")
    procs["bot"] = spawn([sys.executable, "-u", "main.py"], log_path=bot_log)
    log("Starting web dashboard (webapp.py)...")
    procs["web"] = spawn([sys.executable, "-u", "webapp.py"], log_path=web_log)
    procs["tunnel"] = None if args.no_tunnel else start_tunnel(cloudflared_log)

    log(f"\n  Local:   http://localhost:{PORT}")
    log(f"  Bot PID: {procs['bot'].pid}  |  Web PID: {procs['web'].pid}")
    if bot_log:
        log(f"  Bot log: {bot_log}\n  Web log: {web_log}")
    log("\nPress Ctrl+C to stop all.")

    code = 0
    try:
        while True:
            for name in ("bot", "web"):
                p = procs[name]
                if p and p.poll() is not None:
                    log(f"[fail] {name} exited (code {p.returncode})")
                    code = p.returncode or 1
                    raise SystemExit(code)
            time.sleep(1)
    except (KeyboardInterrupt, SystemExit):
        pass
    finally:
        log("Stopping...")
        for p in procs.values():
            stop(p)
        kill_matching(r"cloudflared.*tunnel")
    return code


if __name__ == "__main__":
    sys.exit(main())
