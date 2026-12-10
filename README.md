# PlayItNews — Multi-Project News-to-Video Automation Pipeline

Monitors news sources, uses AI to translate/rewrite articles, generates short
vertical videos (TikTok/Reels/Shorts style) with TTS narration and burned-in
subtitles, and publishes everything across Telegram, Instagram, YouTube and
VK — with every post gated behind a human approval step in a local web
dashboard.

The pipeline is **multi-project**: each project (currently `ufc` — MMA/UFC news
from fighttime.ru) has its own news source, its own AI prompts, and its own set
of social-media targets, all declared in [projects.json](projects.json).

---

## What it does

1. **Scrape** — periodically checks each project's news source for new
   articles (`sources.py` → `scraper.py`).
2. **Adapt** — an LLM (Google Gemini/Gemma, see
   [ai_adapter.py](ai_adapter.py)) translates/rewrites the article into EN and
   RU Telegram posts, checks topical relevance, and later generates a short
   video narration script.
3. **Schedule + notify** — the post is stored in SQLite
   ([database.py](database.py)) and a Telegram notification is sent to the
   admin ([bot.py](bot.py)).
4. **Review** — all actual moderation (approve/edit/cancel, generate video,
   publish to each platform) happens in the local **web dashboard**
   ([webapp.py](webapp.py) → [web/](web) blueprints + [services/](services), frontend in [static/](static)), not via
   Telegram buttons — the bot is notification-only.
5. **Video generation** ([video/](video) package) — builds a
   1080×1920 vertical video per post: TTS narration (`edge-tts` or Gemini
   TTS), Cloudflare Workers AI Whisper word-level subtitle timing, YouTube/Pixabay
   b-roll clips selected and ordered to match the script (via Gemini Vision
   frame tagging), optional per-project overlays (e.g. UFC mid-roll ad / banner), burned-in subtitles.
6. **Publish** — pushes the finished post/video to whichever platforms the
   project enables: Telegram channels, Instagram Reels, YouTube Shorts,
   VK Clips, Threads.

---

## Architecture

### Entry points
| File | Role |
| --- | --- |
| [main.py](main.py) | Orchestrator — boots the Telegram bot, schedules a periodic news check per project, runs scrape → adapt → schedule for each new article; also schedules the periodic footage-DB refresh. |
| [webapp.py](webapp.py) | Flask dashboard (port `5003`) — the primary control surface: review/edit posts, generate videos, publish to each platform. Thin entry point; the app is built by `web.create_app()`. |
| [launcher.py](launcher.py) | Cross-platform launcher — kills stale processes, starts `main.py` + `webapp.py` (+ optional Cloudflare tunnel / local Telegram Bot API server via [start_tg_api.ps1](start_tg_api.ps1) / [start_tg_api.sh](start_tg_api.sh)). [start.ps1](start.ps1) and [start.sh](start.sh) are thin shims around it. |
| [Dockerfile](Dockerfile), [docker-compose.yml](docker-compose.yml) | Server deployment: `web` (dashboard), `bot` (`main.py`) and optional `tunnel` (cloudflared) services; code, `.env`, `data.db`, tokens and media are bind-mounted from the host. |

### Packages
| Package | Responsibility |
| --- | --- |
| [web/](web) | Flask blueprints (`routes_posts`, `routes_video`, `routes_publish`, `routes_footage`, `routes_tts`) — input validation + JSON shaping only. |
| [services/](services) | Business logic shared by the dashboard and the bot: `telegram` (publish/republish), `publish` (Instagram/YouTube/VK/Threads with per-platform results), `video_jobs`, `posts` (feed, published-platform state, cleanup), `tasks` (SQLite-backed background jobs + SSE), `media`, `footage_review`. |
| [video/](video) | Short-video generation: `common`, `tts/` (Gemini backend, word timing, RU transliteration, synth), `subtitles`, `clips/` (YouTube, Gemini Vision verify, smart scoring, clip collection, footage-DB matching), `assemble`, `pipeline` (`create_short_video`). |

### Core modules
| File | Responsibility |
| --- | --- |
| [settings.py](settings.py) | Typed, sectioned settings for all tuning / integration env vars (`tts`, `video`, `smart_clips`, `footage`, `publishing`, `facts`, `dashboard`); re-reads `.env` when it changes. |
| [http_client.py](http_client.py) | Shared retry policy (`retry_async` / `retry_sync`), `get_text`, certifi SSL context. |
| [meta_graph.py](meta_graph.py) | Shared Meta Graph API client (create → poll → publish) used by the Instagram and Threads publishers. |
| [sources.py](sources.py) | Pluggable per-project news sources (currently `fighttime`) — each exposes `get_latest_links` / `scrape_article`. |
| [scraper.py](scraper.py) | Shared article/HTML helpers (`Article`, `fetch`), image download, HLS/YouTube/VK-embed video download (`yt-dlp`). |
| [ai_adapter.py](ai_adapter.py) | All LLM calls — translation/adaptation, relevance filter, search-query / entity extraction, thumbnail hook text, video scripts, caption segment picking. Calls the Google Gemini/Gemma API. Built-in prompts are **topic-neutral**; the niche wording comes from `projects.json → ai`. |
| [gemini_keys.py](gemini_keys.py) | Rotates across multiple `GEMINI_API_KEY_N` keys on 429/quota errors, persists the active key across the `main.py`/`webapp.py` processes. |
| [bot.py](bot.py) | Telegram — sends admin notifications with a link to the dashboard (no inline moderation buttons). |
| [database.py](database.py) | SQLite (`data.db`, WAL) — seen articles, scheduled posts, publication state, per-post project tag, and the dashboard `tasks` / `task_events` tables. |
| [config.py](config.py) | Loads `.env`, path constants, and the `projects.json` loader (`get_project`, `project_platforms`, `required_platforms`, `platform_credentials`, `project_ai`, `missing_ai_prompts`). |
| [projects.json](projects.json) | Per-project source, check interval, platform credentials/labels, video options and AI prompts (gitignored — contains channel names). |
| [footage_db.py](footage_db.py) | Local **FOOTAGE DATABASE**: downloads Shorts from a YouTube channel, tags them with Gemini Vision (fighters / actions / events), stores records + embeddings in `footage_db/footage.db` (see [footage_store.py](footage_store.py)); CLI `download` / `index` / `search` / `stats`. Enabled per project via `video.footage_db`. |
| [footage_store.py](footage_store.py) | SQLite storage for the footage index (JSON records + float32 embedding BLOBs, one numpy matrix for scoring). Imports a legacy `index.json` automatically. |
| [planner.py](planner.py) | Splits a narration script into a structured scene plan (subjects, actions, search queries) used to match footage-DB clips to what is being said. |
| [fighter_facts.py](fighter_facts.py) | Verified "fighter facts" (ufc.com + Wikipedia, quote-checked) cached in `fighter_facts/<slug>.json` for "Career So Far"-style videos. |
| [thumbnail_generator.py](thumbnail_generator.py) | Renders the YouTube/Instagram thumbnail (hook text over a frame). |
| [instagram_publisher.py](instagram_publisher.py) | Instagram Graph API — Reels publishing. |
| [youtube_publisher.py](youtube_publisher.py) | YouTube Data API v3 upload (Shorts). Category from `YOUTUBE_CATEGORY_ID` (default `17` = Sports). |
| [vk_publisher.py](vk_publisher.py) | VK API — Clips upload + optional wall post. |
| [threads_publisher.py](threads_publisher.py) | Threads API — text / image+text posts (text adapted by `ai_adapter.adapt_post_for_threads`). |
| [github_uploader.py](github_uploader.py) | Uploads media to a public GitHub repo so Meta (Instagram/Threads) can fetch it by URL. |
| [get_youtube_token.py](get_youtube_token.py), [get_vk_token.py](get_vk_token.py), [get_threads_token.py](get_threads_token.py) | One-shot OAuth/session helpers, run manually once per account. |
| [redownload_active.py](redownload_active.py) | Utility to re-download missing/expired media for still-active posts. |

### Runtime directories / files (auto-created, gitignored)
- `images/` — downloaded article images
- `videos/` — per-article working dirs (`clips_*/`, `gen_*/`) with downloaded clips and assembled videos; `tts_manual/` for the dashboard's standalone TTS tool
- `music/` — background music pool for video generation
- `footage_db/` — local footage database (`fighters/`, `events/`, `actions/`, `misc/`, `_raw/`, `footage.db`)
- `fighter_facts/` — cached verified fighter facts (JSON per fighter)
- `tunnel/` — cloudflared log when running under docker-compose
- `assets/` — static assets checked into the repo: EAST text-detection model, optional mid-roll ad/banner overlays for video generation
- `data.db` (SQLite in WAL mode — `data.db-wal` / `-shm` alongside; never delete in production), `playitnews.log`, `gemini_key_state.json`
- `youtube_token.json`, `youtube_token_ru.json`, `client_secrets.json` — OAuth tokens (**not committed**)

---

## Setup

### 1. Python environment
Python 3.11+ (dependencies pinned in [requirements.txt](requirements.txt)).

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\pip install -r requirements.txt
```

`ffmpeg` and `yt-dlp` must be available on `PATH` for video generation.

### 2. Telegram bot
1. `@BotFather` → `/newbot`, copy the token.
2. Add the bot as **Administrator** with *Post Messages* permission in each channel referenced by your projects.
3. Message `@userinfobot` to get your numeric admin chat ID.

### 3. LLM (Gemini)
All AI text generation ([ai_adapter.py](ai_adapter.py)) goes through Google's Gemini/Gemma API ([aistudio.google.com/apikey](https://aistudio.google.com/apikey)). Set `GEMINI_API_KEY` in `.env` (or `GEMINI_API_KEY_1`, `_2`, `_3`, … for multiple keys rotated automatically on quota errors — see [gemini_keys.py](gemini_keys.py)). `GEMINI_TEXT_MODEL` / `GEMINI_VIDEO_MODEL` select the models used for regular text vs. the heavier video-script generation.

### 4. Publishing platform credentials
Configure whichever platforms a project needs. `projects.json` must only
reference credentials by env-var name (`user_id_env`, `token_env`,
`group_env`) — never inline secrets; the values live in `.env`:
- **Instagram Graph API**: Business/Creator account + Facebook Page, app with `instagram_content_publish` permission → `INSTAGRAM_USER_ID` / `INSTAGRAM_ACCESS_TOKEN` (+ `_RU` variants), obtained as a long-lived token from the Meta App Dashboard (Instagram → API Setup).
- **YouTube Data API v3**: `client_secrets.json` from Google Cloud Console + `get_youtube_token.py` to produce `youtube_token.json` (`_ru` variant for a second channel). `YOUTUBE_CATEGORY_ID` defaults to `17` (Sports); set `20` for Gaming, `25` for News & Politics.
- **VK API**: `VK_ACCESS_TOKEN` with `video` scope + `VK_GROUP_ID`. Helper: `get_vk_token.py`.
- **Threads API**: `THREADS_USER_ID` / `THREADS_ACCESS_TOKEN` (+ `_RU`). Helper: `get_threads_token.py`. Image posts need `GITHUB_MEDIA_TOKEN` / `GITHUB_MEDIA_REPO` (see `github_uploader.py`).

### 5. Configure `.env`
There is no `.env.example` in this repo — create `.env` in the project root and fill in the variables referenced in [config.py](config.py): Telegram tokens/IDs, `GEMINI_API_KEY` (+ platform credentials above), plus optional tuning knobs (`CHECK_INTERVAL_MINUTES`, `YT_CLIP_SKIP`, `YT_MAX_FILESIZE`, `PIXABAY_API_KEY`, `SMART_FRAME_MATCH`, `TTS_BACKEND`, `TTS_PODCAST_POLISH`, etc. — see `config.py` / `settings.py`).

### 6. Configure `projects.json`
Add/edit a project block: `title`, `source` (a key from `sources.py`'s
`_SOURCES`), `check_interval_minutes`, `platforms` (one entry per publish
target, referencing env vars or inline credentials, `counts_as_published`
to exclude Telegram from the "fully published" count), optional
`video.footage_db: true` to use the local footage database, and the `ai`
prompt block.

**AI prompts are part of the project, not the code.** The built-in prompts in
`ai_adapter.py` are deliberately topic-neutral ("news"); everything that makes
the output sound like UFC coverage lives in `projects.json → ai`. Required keys
(`config.REQUIRED_AI_PROMPTS`, checked at `main.py` startup — a warning is
logged for each missing one): `post_text_en`, `post_text_ru`, `video_script`
(`en`/`ru`), `thumbnail_hook` (`en`/`ru`), `search_query`. Optional:
`post_text_threads` (`en`/`ru`), `entity_queries`, `relevance`
(`{"enabled": true, "user": "...", "keywords": [...]}` — no filtering when
absent). Each value is a bare user-prompt string, `{"system", "user"}`, or a
per-language `{"en": {...}, "ru": {...}}` mapping; templates use `{title}`,
`{body}`, `{post_text}`, `{script}` placeholders.

### 7. (Optional) Docker
```bash
docker compose up -d --build     # web (dashboard) + bot (+ tunnel)
```
The image only contains dependencies; the repo directory is bind-mounted into
`/app`, so `.env`, `data.db`, tokens and media stay on the host.

---

## Running

```powershell
# Full stack: Telegram bot + dashboard (+ Cloudflare tunnel if configured)
.\start.ps1                 # or ./start.sh — both run launcher.py (flags: --no-tunnel, --logs-to-files)

# Or individually
.\.venv\Scripts\python.exe main.py      # bot only
.\.venv\Scripts\python.exe webapp.py    # dashboard only, http://localhost:5003

# Tests (temp SQLite files; never touch data.db / footage_db)
.\.venv\Scripts\python.exe -m pytest tests -q
```

`launcher.py` kills any stale `main.py`/`webapp.py`/`cloudflared` processes
first to avoid Telegram `getUpdates` conflicts and port clashes on `:5003`.

---

## Dashboard workflow

Open `http://localhost:5003`. Each detected article becomes a post card:
review/edit the EN and RU text, generate a short video (with optional
project-specific overlays),
preview it, then publish per-platform (Telegram / Instagram / YouTube / VK /
Threads)
— separately for EN and RU where applicable. A
project tab bar filters posts by project. A standalone "paste text → TTS
audio" tool is also available from the dashboard header.

The Telegram bot only sends a notification when a new article is queued —
approval/editing/publishing all happens in the dashboard.

---

## Conventions

- **Async-first**: scraping, downloads, Telegram I/O use `asyncio` + `aiohttp`; `aiofiles` for disk I/O inside coroutines.
- **Logging**: `logging.getLogger(__name__)` per module → stdout + `playitnews.log`. Noisy third-party loggers (`httpx`, `apscheduler`, `telegram*`) are silenced in `main.py` — preserve that.
- **Multi-project**: never hardcode project-specific values (channel names, prompts, topic words, credentials) in code — add them to `projects.json` / `.env` and read them via `config.py`. Code-level defaults must stay topic-neutral.
- **SQLite schema changes**: add migrations carefully in `database.py`; `data.db` is shared with the running service.
- Russian comments/log messages are common in this codebase — keep them when editing nearby code unless asked otherwise.

## Things to avoid

- Don't commit `.env`, `projects.json`, `*.json` token files, `data.db`, `playitnews.log`, `gemini_key_state.json`, or media under `images/` / `videos/` / `music/` / `footage_db/` / `fighter_facts/`.
- Don't hardcode credentials — always read through `config.py` / `projects.json`.
- Don't run the bot twice against the same Telegram token (causes `getUpdates` conflicts); `start.ps1`/`start.sh` handle cleanup — respect it.
- Don't switch the LLM backend without keeping `ai_adapter.py` and the `GEMINI_*` env vars consistent (Ollama support has been removed — Gemini/Gemma is the only backend).

