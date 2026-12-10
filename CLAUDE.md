# CLAUDE.md

Guidance for Claude Code when working in this repository.

## Project Overview

**PlayItNews** is a Python news-to-video automation pipeline. It is
**multi-project**: each project in `projects.json` (currently `ufc` —
MMA/UFC news from [fighttime.ru](https://fighttime.ru)) declares its own news
source, its own AI prompts and its own set of publishing targets. The code is
topic-neutral; everything UFC-specific lives in `projects.json`, the
`footage_db/` index and `fighter_facts/` cache.

Per article the pipeline: scrapes → adapts with an LLM (RU→EN and RU→RU
Telegram posts) → stores the post in SQLite → notifies the admin on Telegram →
(from the web dashboard) generates a 1080×1920 short video with TTS narration,
word-level subtitles and scene-matched footage → publishes to:

- Telegram channels (EN + RU)
- Instagram Reels (EN + RU accounts)
- YouTube Shorts (EN + RU channels)
- VK Clips, Threads (EN + RU)

## Architecture

### Entry points
- `main.py` — orchestrator. Boots the notification-only Telegram bot, schedules
  a news check per project (+ periodic footage-DB refresh), runs
  scrape → adapt → schedule → auto-approve. Logs a warning for every required
  AI prompt a project has not defined (`config.missing_ai_prompts`).
- `webapp.py` — Flask dashboard on port `5003`: review/edit, generate video,
  publish per platform. All moderation happens here.
- `start.ps1` / `start.sh` — launchers: kill stale processes, start `main.py` +
  `webapp.py` + optional cloudflared tunnel + optional local Telegram Bot API
  server (`start_tg_api.ps1` / `.sh`).
- `Dockerfile` + `docker-compose.yml` — server deployment (`web`, `bot`,
  optional `tunnel` services; repo dir is bind-mounted into `/app`).

### Modules
| File | Responsibility |
| --- | --- |
| `sources.py` | Pluggable per-project news sources (`fighttime`) — `get_latest_links` / `scrape_article`. Always resolve via `sources.get_source(project["source"])`. |
| `scraper.py` | Shared helpers: `Article`, `fetch`, image download, HLS / YouTube / VK embed video download (`yt-dlp`). Its own `scrape_article` is the legacy generic parser. |
| `ai_adapter.py` | All LLM calls (Google Gemini/Gemma): post adaptation EN/RU, Threads adaptation, relevance filter, search-query / entity extraction, title translation, thumbnail hook, video script, caption segment picking. Built-in prompts are **topic-neutral fallbacks only**. |
| `gemini_keys.py` | Rotates `GEMINI_API_KEY_N` keys on quota errors; state shared across processes via `gemini_key_state.json`. |
| `bot.py` | Telegram notifications to the admin (link to dashboard). |
| `database.py` | SQLite `data.db` — seen articles, scheduled posts, publication state, project tag. |
| `config.py` | `.env` + `projects.json` loader: `get_project`, `project_platforms`, `required_platforms`, `platform_credentials`, `project_ai`, `missing_ai_prompts`, `REQUIRED_AI_PROMPTS`, `DEFAULT_PROJECT`. |
| `video_generator.py` | Builds the short: TTS (edge-tts / Gemini TTS), subtitles, footage selection (footage DB → article video → YouTube search → Pixabay), overlays, hook card, CTA, ffmpeg assembly. |
| `footage_db.py` | Local FOOTAGE DATABASE: downloads a YouTube channel's Shorts, tags with Gemini Vision, embeddings, `footage_db/index.json`; CLI `download` / `index` / `search` / `stats`. Enabled per project via `video.footage_db`. |
| `planner.py` | Turns a narration script into a scene plan (subjects / actions / queries) for footage matching. |
| `fighter_facts.py` | Quote-verified fighter facts from ufc.com + Wikipedia, cached in `fighter_facts/<slug>.json`. |
| `thumbnail_generator.py` | Thumbnail rendering (hook text over a frame). |
| `instagram_publisher.py` | Instagram Graph API Reels publishing. |
| `youtube_publisher.py` | YouTube Data API v3 upload; category from `YOUTUBE_CATEGORY_ID` (default `17` = Sports). |
| `vk_publisher.py`, `threads_publisher.py` | VK Clips / Threads publishing. |
| `github_uploader.py` | Uploads media to a public GitHub repo so Meta can fetch it by URL (Instagram / Threads). |
| `get_*_token.py` | One-shot OAuth / session helpers (YouTube, Threads, VK). |
| `redownload_active.py` | Re-download missing media for still-active posts. |

### Runtime directories (auto-created, gitignored)
- `images/` — downloaded article images
- `videos/clips_*/`, `videos/gen_*/` — per-article working dirs
- `music/` — background music pool
- `footage_db/` — local footage index + clips (`fighters/`, `events/`, `actions/`, `misc/`, `_raw/`, `index.json`)
- `fighter_facts/` — cached facts per fighter
- `tunnel/` — cloudflared log (docker-compose)
- `assets/` — checked in: EAST text-detection model, optional overlay images
- `static/` — dashboard frontend (`index.html`)

### Persistent state
- `data.db` (SQLite) — never delete in production. Legacy rows may carry
  `project = 'gaming'`; the webapp maps unknown project names onto
  `DEFAULT_PROJECT`.
- `playitnews.log` — rolling log
- `gemini_key_state.json` — active Gemini key
- `youtube_token.json`, `youtube_token_ru.json`, `client_secrets.json`,
  `projects.json` — do **not** commit

## Development

### Environment
```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\pip install -r requirements.txt
```
Python 3.11+. `ffmpeg` and `yt-dlp` must be on `PATH`. All direct imports are
declared in `requirements.txt` (including `httpx`, `numpy`, `yarl`,
`google-api-python-client`, `google-auth-oauthlib`).

### Run
```powershell
.\start.ps1                              # full stack
.\.venv\Scripts\python.exe main.py       # bot only
.\.venv\Scripts\python.exe webapp.py     # dashboard only
docker compose up -d --build             # server
```

### Configuration
Secrets live in `.env` (read by `config.py`). Key vars:
- `TELEGRAM_BOT_TOKEN`, `TELEGRAM_ADMIN_CHAT_ID`, optional `TELEGRAM_LOCAL_API_URL`
- `GEMINI_API_KEY` (+ `GEMINI_API_KEY_1/2/3…`), `GEMINI_TEXT_MODEL`, `GEMINI_VIDEO_MODEL`
- `INSTAGRAM_USER_ID[_RU]`, `INSTAGRAM_ACCESS_TOKEN[_RU]`, `THREADS_USER_ID[_RU]`, `THREADS_ACCESS_TOKEN[_RU]`
- `YOUTUBE_TOKEN_FILE[_RU]`, `YOUTUBE_CATEGORY_ID`, `VK_ACCESS_TOKEN`, `VK_GROUP_ID`
- `GITHUB_MEDIA_TOKEN`, `GITHUB_MEDIA_REPO`, `PIXABAY_API_KEY`
- `CHECK_INTERVAL_MINUTES`, `FOOTAGE_UPDATE_HOURS`, `YT_CLIP_SKIP`, `YT_MAX_FILESIZE`, `TTS_BACKEND`

Everything project-specific lives in `projects.json` (gitignored): `title`,
`source`, `check_interval_minutes`, `platforms` (env-var *names* only),
`video.footage_db`, and the `ai` prompt block. Required prompt keys
(`config.REQUIRED_AI_PROMPTS`): `post_text_en`, `post_text_ru`, `video_script`
(`en`/`ru`), `thumbnail_hook` (`en`/`ru`), `search_query`. Optional:
`post_text_threads`, `entity_queries`, `relevance` (opt-in filter with optional
`keywords`). Templates use `{title}`, `{body}`, `{post_text}`, `{script}`.

## Conventions

- **Topic-neutral code**: never put niche wording (UFC, gaming, channel names,
  fallback titles) into Python. Add it to `projects.json → ai` / `platforms`
  and read it through `config.project_ai` / `platform_credentials` /
  `get_project(...)["title"]`. Project names must not be compared against
  string literals; use `config.DEFAULT_PROJECT` for the fallback.
- **Async-first**: scraping, downloads, Telegram I/O use `asyncio` + `aiohttp`;
  `aiofiles` for disk I/O inside coroutines.
- **Logging**: `logging.getLogger(__name__)` → stdout + `playitnews.log`.
  Third-party loggers (`httpx`, `apscheduler`, `telegram*`) are silenced in
  `main.py` — preserve that.
- **No new top-level scripts** unless they serve a clear pipeline role.
- **SQLite schema changes**: add migrations in `database.init_db()`; `data.db`
  is shared with the running service.
- **Russian comments / log messages** are common — keep them when editing
  nearby code unless asked otherwise.

## Things to avoid

- Don't commit `.env`, `projects.json`, token `*.json` files, `data.db`,
  `*.log`, or media under `images/` / `videos/` / `music/` / `footage_db/` /
  `fighter_facts/`.
- Don't hardcode credentials — always read through `config.py`.
- Don't run the bot twice against the same Telegram token (`getUpdates`
  conflicts). The launchers handle cleanup; respect it.
- Don't switch the LLM backend without updating `ai_adapter.py` and the
  `GEMINI_*` env vars together (Ollama is no longer supported).
- Don't call `scraper.scrape_article` directly for a post — go through the
  project's source (`sources.get_source`).
