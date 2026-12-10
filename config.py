import json
import os
from dotenv import load_dotenv

load_dotenv()

# Telegram
TELEGRAM_BOT_TOKEN: str = os.getenv("TELEGRAM_BOT_TOKEN", "")
# Publishing channels are configured per project in projects.json
# (platforms.telegram-en / telegram-ru → "channel").
TELEGRAM_ADMIN_CHAT_ID: int = int(os.getenv("TELEGRAM_ADMIN_CHAT_ID", "0"))

# --- Local Bot API server (optional) ---
# Telegram's official cloud Bot API caps uploads at 50 MB. Running your own
# `telegram-bot-api` server (https://github.com/tdlib/telegram-bot-api) raises
# that limit to 2000 MB. To enable:
#   1) Get api_id / api_hash on https://my.telegram.org/apps and put them
#      into .env as TELEGRAM_API_ID / TELEGRAM_API_HASH (read by the
#      start_tg_api.* launcher scripts only, not by Python code)
#   2) Run: telegram-bot-api --local --api-id=XXXX --api-hash=YYYY --dir=/tmp/tgbotapi
#      (or use ./start_tg_api.sh / start_tg_api.ps1 — see start.sh / start.ps1)
#   3) One-time switch the bot from cloud to local:
#        curl https://api.telegram.org/bot<TOKEN>/logOut
#   4) Set TELEGRAM_LOCAL_API_URL in .env (default below points at localhost).
# Leave TELEGRAM_LOCAL_API_URL empty to keep using the official cloud API.
TELEGRAM_LOCAL_API_URL: str = os.getenv("TELEGRAM_LOCAL_API_URL", "").rstrip("/")
# File-download endpoint of the same server. Defaults are derived from the API URL.
TELEGRAM_LOCAL_API_FILE_URL: str = os.getenv("TELEGRAM_LOCAL_API_FILE_URL", "").rstrip("/")
if TELEGRAM_LOCAL_API_URL and not TELEGRAM_LOCAL_API_FILE_URL:
    # Convention: same host, path /file/bot<token>/...
    TELEGRAM_LOCAL_API_FILE_URL = TELEGRAM_LOCAL_API_URL.replace("/bot", "/file/bot") \
        if "/bot" in TELEGRAM_LOCAL_API_URL else TELEGRAM_LOCAL_API_URL + "/file"

TELEGRAM_LOCAL_MODE: bool = bool(TELEGRAM_LOCAL_API_URL)

# Telegram upload size cap. 50 MB on cloud, 2000 MB on local Bot API server.
TG_MAX_BYTES: int = (2000 if TELEGRAM_LOCAL_MODE else 50) * 1024 * 1024

# Google Gemini API (https://aistudio.google.com/apikey)
GEMINI_API_KEY: str = os.getenv("GEMINI_API_KEY", "")
# Cloud model for text generation.
# Gemma 4 models (served via Gemini API): gemma-4-31b-it, gemma-4-27b-it, gemma-4-9b-it
# Gemini models: gemini-2.5-flash (stable), gemini-2.5-pro (best quality)
GEMINI_TEXT_MODEL: str = os.getenv("GEMINI_TEXT_MODEL", "gemma-4-31b-it")
# Optional separate model for video-script generation (defaults to the text model).
GEMINI_VIDEO_MODEL: str = os.getenv("GEMINI_VIDEO_MODEL", GEMINI_TEXT_MODEL)

# Monitoring
CHECK_INTERVAL_MINUTES: int = int(os.getenv("CHECK_INTERVAL_MINUTES", "30"))

# Auto-approve newly-created posts (publish to Telegram immediately, no admin
# click needed). Set AUTO_APPROVE_TELEGRAM=0 in .env to go back to manual
# approval via the dashboard.
AUTO_APPROVE_TELEGRAM: bool = os.getenv("AUTO_APPROVE_TELEGRAM", "1") == "1"
# Auto-publish newly-created posts to Threads immediately (EN/RU, whichever
# has credentials configured) — Threads posts are text+image only, so unlike
# Instagram/YouTube/VK they don't need to wait for video generation. Set
# AUTO_PUBLISH_THREADS=0 in .env to go back to manual publishing only.
AUTO_PUBLISH_THREADS: bool = os.getenv("AUTO_PUBLISH_THREADS", "1") == "1"
# Local dashboard base URL used by main.py to call the approve endpoint.
WEBAPP_LOCAL_URL: str = os.getenv("WEBAPP_LOCAL_URL", "http://localhost:5003").rstrip("/")

# Paths
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
IMAGES_DIR = os.path.join(BASE_DIR, "images")
VIDEOS_DIR = os.path.join(BASE_DIR, "videos")
DB_PATH = os.path.join(BASE_DIR, "data.db")

# Instagram Graph API — English account
# Required: Business/Creator account connected to a Facebook Page
# Graph API app must have instagram_content_publish permission
INSTAGRAM_USER_ID: str = os.getenv("INSTAGRAM_USER_ID", "")
INSTAGRAM_ACCESS_TOKEN: str = os.getenv("INSTAGRAM_ACCESS_TOKEN", "")

# Instagram Graph API — Russian account (separate channel)
INSTAGRAM_USER_ID_RU: str = os.getenv("INSTAGRAM_USER_ID_RU", "")
INSTAGRAM_ACCESS_TOKEN_RU: str = os.getenv("INSTAGRAM_ACCESS_TOKEN_RU", "")

# Threads API (Meta) — English account
# Requires a Meta app created with the "Threads" use case + a user access
# token granted with threads_basic + threads_content_publish permissions.
# Use get_threads_token.py to obtain THREADS_USER_ID / THREADS_ACCESS_TOKEN.
THREADS_USER_ID: str = os.getenv("THREADS_USER_ID", "")
THREADS_ACCESS_TOKEN: str = os.getenv("THREADS_ACCESS_TOKEN", "")

# Threads API — Russian account (separate channel)
THREADS_USER_ID_RU: str = os.getenv("THREADS_USER_ID_RU", "")
THREADS_ACCESS_TOKEN_RU: str = os.getenv("THREADS_ACCESS_TOKEN_RU", "")

# YouTube Data API v3
# client_secrets.json (downloaded from Google Cloud Console) is only needed by
# get_youtube_token.py, which reads YOUTUBE_CLIENT_SECRETS from the env itself.
# OAuth token file (auto-created by get_youtube_token.py)
YOUTUBE_TOKEN_FILE: str = os.getenv("YOUTUBE_TOKEN_FILE", os.path.join(BASE_DIR, "youtube_token.json"))
# YouTube video category. 17 = Sports (UFC/MMA); 20 = Gaming; 25 = News & Politics.
YOUTUBE_CATEGORY_ID: str = os.getenv("YOUTUBE_CATEGORY_ID", "17")

# YouTube — Russian channel (separate Google account / channel)
# Run get_youtube_token.py once logged in as the RU account, then point this variable at the saved token.
YOUTUBE_TOKEN_FILE_RU: str = os.getenv("YOUTUBE_TOKEN_FILE_RU", os.path.join(BASE_DIR, "youtube_token_ru.json"))

# VK API — загрузка коротких видео (VK Клипы)
# Требуется access token со scope `video` (выдаётся по запросу в devsupport@corp.vk.com).
# VK_GROUP_ID — числовой ID сообщества без минуса; если пусто, видео грузится в профиль владельца токена.
VK_ACCESS_TOKEN: str = os.getenv("VK_ACCESS_TOKEN", "")
VK_GROUP_ID: str = os.getenv("VK_GROUP_ID", "")
# Версия VK API
VK_API_VERSION: str = os.getenv("VK_API_VERSION", "5.199")
# Публиковать ли запись с клипом на стене сообщества после загрузки (1 — да, 0 — нет).
VK_WALLPOST: bool = os.getenv("VK_WALLPOST", "1") == "1"

# Video generation — YouTube clip settings
YT_CLIP_SKIP: int = int(os.getenv("YT_CLIP_SKIP", "5"))            # skip intro seconds
YT_MAX_FILESIZE: int = int(os.getenv("YT_MAX_FILESIZE", "1500"))      # MB per clip (yt-dlp limit)

# FOOTAGE DATABASE — автоподкачка новых Shorts (часы между проверками; 0 = откл.)
FOOTAGE_UPDATE_HOURS: int = int(os.getenv("FOOTAGE_UPDATE_HOURS", "24"))


def setup_dirs() -> None:
    """Create required runtime directories. Call once at application startup."""
    os.makedirs(IMAGES_DIR, exist_ok=True)
    os.makedirs(VIDEOS_DIR, exist_ok=True)


# ---------------------------------------------------------------------------
# Multi-project configuration
# ---------------------------------------------------------------------------
# Each "project" (ufc / … ) has its own news source, AI prompts and its own
# set of social platforms. The structure lives in projects.json; secrets stay
# in environment variables (projects.json only references their names / paths).

PROJECTS_FILE: str = os.path.join(BASE_DIR, "projects.json")
# Used only when projects.json is missing/malformed or names a project that
# doesn't exist. Legacy DB rows tagged with an unknown project (e.g. the old
# 'gaming' project) are treated as belonging to the default project.
DEFAULT_PROJECT: str = "ufc"

# AI prompt keys every project is expected to define under ``ai`` in
# projects.json. The built-in prompts in ai_adapter.py are topic-neutral
# fallbacks only — niche wording (UFC, …) must live in the project config.
# ``post_text_threads`` and ``entity_queries`` are optional, ``relevance`` is
# opt-in (no filtering when absent).
REQUIRED_AI_PROMPTS: tuple[str, ...] = (
    "post_text_en",
    "post_text_ru",
    "video_script",
    "thumbnail_hook",
    "search_query",
)


def _load_projects() -> tuple[dict, str]:
    """Load projects.json → (projects_dict, default_project_name).

    Falls back to a minimal single-project config if the file is missing or
    malformed, so the app keeps working exactly as before.
    """
    try:
        with open(PROJECTS_FILE, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (FileNotFoundError, json.JSONDecodeError):
        return {DEFAULT_PROJECT: {}}, DEFAULT_PROJECT
    projects = data.get("projects", {}) if isinstance(data, dict) else {}
    default = data.get("default_project", DEFAULT_PROJECT) if isinstance(data, dict) else DEFAULT_PROJECT
    if default not in projects:
        default = next(iter(projects), DEFAULT_PROJECT)
    return projects or {DEFAULT_PROJECT: {}}, default


PROJECTS, DEFAULT_PROJECT = _load_projects()


def _projects_mtime() -> float:
    try:
        return os.path.getmtime(PROJECTS_FILE)
    except OSError:
        return 0.0


_projects_loaded_mtime = _projects_mtime()


def _refresh_projects() -> None:
    """Reload projects.json in place if it changed on disk (e.g. a new token),
    so long-running processes pick up edits without a restart."""
    global DEFAULT_PROJECT, _projects_loaded_mtime
    mtime = _projects_mtime()
    if mtime == _projects_loaded_mtime:
        return
    try:
        projects, default = _load_projects()
    except Exception:
        return
    PROJECTS.clear()
    PROJECTS.update(projects)
    DEFAULT_PROJECT = default
    _projects_loaded_mtime = mtime


def get_project(name: str | None) -> dict:
    """Return a project's config dict (with its name injected as ``name``).

    Unknown / missing names fall back to the default project.
    """
    _refresh_projects()
    if name and name in PROJECTS:
        return {"name": name, **PROJECTS[name]}
    return {"name": DEFAULT_PROJECT, **PROJECTS.get(DEFAULT_PROJECT, {})}


def project_names() -> list[str]:
    """Ordered list of configured project names."""
    return list(PROJECTS.keys())


def project_platforms(name: str | None) -> dict:
    """Return the ``platforms`` mapping of a project (key → config dict)."""
    return get_project(name).get("platforms", {}) or {}


def required_platforms(name: str | None) -> set[str]:
    """Platform keys that must be published for a post to count as fully done.

    A platform counts unless its config sets ``"counts_as_published": false``
    (used for Telegram channels, which are tracked via the post's ``sent``
    status rather than the ``published_platforms`` list).
    """
    return {
        key
        for key, cfg in project_platforms(name).items()
        if (cfg or {}).get("counts_as_published", True)
    }


def platform_credentials(project: str | None, platform_key: str) -> dict:
    """Resolve a project's platform config (projects.json) into concrete values.

    Mapping rules for each key in the platform's config object:
      - keys ending in ``_env`` are read from the environment and the ``_env``
        suffix is dropped (``user_id_env`` → ``user_id``, ``token_env`` →
        ``token``, ``channel_env`` → ``channel``, ``group_env`` → ``group``).
      - ``token_file`` is resolved to an absolute path relative to BASE_DIR.
      - any other key (``label``, ``footer``, ``counts_as_published``) is passed
        through unchanged.

    Returns an empty dict if the project/platform is unknown.
    """
    cfg = project_platforms(project).get(platform_key, {}) or {}
    out: dict = {}
    for key, value in cfg.items():
        if isinstance(key, str) and key.endswith("_env"):
            out[key[:-4]] = os.getenv(value, "") if isinstance(value, str) else ""
        elif key == "token_file":
            sval = str(value)
            out["token_file"] = sval if os.path.isabs(sval) else os.path.join(BASE_DIR, sval)
        else:
            out[key] = value
    return out


def project_ai(project: str | None, key: str, default=None):
    """Return the per-project AI prompt config for a step, from projects.json.

    Looks up ``projects.<name>.ai.<key>``. The value may be a string (a bare
    user-prompt template) or an object (e.g. ``{"system": ..., "user": ...}`` or
    a per-language mapping ``{"en": {...}, "ru": {...}}``). Returns ``default``
    when the project has no ``ai`` section or no such key, so callers fall back
    to their built-in default prompts.
    """
    ai = (get_project(project).get("ai") or {})
    val = ai.get(key)
    return val if val is not None else default


def missing_ai_prompts(project: str | None) -> list[str]:
    """Return the REQUIRED_AI_PROMPTS keys a project has not defined.

    A key counts as defined when ``ai.<key>`` is a non-empty string or an object
    that resolves to a user prompt for every language (``en`` / ``ru``) where
    a per-language mapping is used. Callers log the result at startup so a
    project silently running on the neutral built-in prompts is noticed.
    """
    ai = (get_project(project).get("ai") or {})
    missing: list[str] = []
    for key in REQUIRED_AI_PROMPTS:
        val = ai.get(key)
        if isinstance(val, str) and val.strip():
            continue
        if isinstance(val, dict):
            if "en" in val or "ru" in val:
                if all(_has_user_prompt(val.get(lang)) for lang in ("en", "ru")):
                    continue
                missing.append(f"{key} ({'/'.join(l for l in ('en', 'ru') if not _has_user_prompt(val.get(l)))})")
                continue
            if _has_user_prompt(val):
                continue
        missing.append(key)
    return missing


def _has_user_prompt(val) -> bool:
    if isinstance(val, str):
        return bool(val.strip())
    if isinstance(val, dict):
        user = val.get("user")
        return isinstance(user, str) and bool(user.strip())
    return False



