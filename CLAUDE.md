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
  scrape → adapt → schedule → auto-approve (via `services.telegram`) →
  auto-Threads (via `services.publish`). Logs a warning for every required
  AI prompt a project has not defined (`config.missing_ai_prompts`).
- `webapp.py` — Flask dashboard on port `5003`: review/edit, generate video,
  publish per platform. All moderation happens here. It is a thin entry point;
  the app is assembled by `web.create_app()`.
- `launcher.py` — cross-platform launcher: kill stale processes, start `main.py`
  + `webapp.py` + optional cloudflared tunnel + optional local Telegram Bot API
  server (`start_tg_api.ps1` / `.sh`). `start.ps1` / `start.sh` are thin shims
  that run it with the venv interpreter.
- `Dockerfile` + `docker-compose.yml` — server deployment (`web`, `bot`,
  optional `tunnel` services; repo dir is bind-mounted into `/app`).

### Packages
| Package | Responsibility |
| --- | --- |
| `web/` | Flask blueprints: `routes_posts` (feed, approve/cancel/republish, media), `routes_video` (manual/career posts, generate-video + SSE), `routes_publish` (social publish + SSE), `routes_footage` (footage review), `routes_tts`. Routes validate input and shape JSON only. |
| `services/` | Business logic shared by the dashboard and `main.py`: `telegram` (publish/republish a post to the project's channels), `publish` (Instagram/YouTube/VK/Threads with structured per-platform results), `video_jobs` (the generate-video job), `posts` (feed, published-platform bookkeeping, file cleanup), `tasks` (SQLite-backed background task registry + SSE streaming + log bridge), `media` (ffprobe / Telegram transcoding), `footage_review`, `common`. |
| `video/` | Short-video generation: `common` (constants, ffmpeg helpers, encoder detection), `tts/` (`gemini` backend, `timing` word timings, `translit`, `synth` entry points), `subtitles`, `clips/` (`youtube` yt-dlp, `vision` Gemini verify, `scoring` motion/EAST smart cuts, `fetch` clip collection, `footage` local-DB scene matching), `assemble`, `hf_montage` (branded Hyperframes layout: footage in a framed window, HTML/GSAP subtitles + hook + progress bar + infographic cards; template in `video/hf/`), `infographics` (validates LLM-proposed profile / stat / quote / list / event / result / change / bars / badge cards against the script + article text and pins them to the narration by anchor words), `pipeline` (`create_short_video`). Public API is re-exported from `video/__init__.py`. |

### Modules
| File | Responsibility |
| --- | --- |
| `settings.py` | Typed, sectioned settings (`settings.tts / video / smart_clips / footage / publishing / facts / dashboard`) for every tuning / integration env var. Live proxy: re-reads `.env` when it changes on disk. **All new env vars go here, not into `os.getenv` calls.** |
| `config.py` | Core identity config + `projects.json` loader: Telegram/Gemini/platform credentials, paths, `get_project`, `project_platforms`, `required_platforms`, `platform_credentials`, `project_ai`, `missing_ai_prompts`, `REQUIRED_AI_PROMPTS`, `DEFAULT_PROJECT`. |
| `http_client.py` | Shared HTTP plumbing: `retry_async` / `retry_sync` (one back-off policy), `TransientHTTPError`, `get_text`, certifi `SSL_CONTEXT`. Use it instead of hand-rolled retry loops. |
| `meta_graph.py` | Shared Meta Graph API client for Instagram + Threads: `GraphEndpoint`, `GraphClient` (create → poll → publish), `jsdelivr_to_raw`, `public_url_for`, `wait_for_url_ready`, session with SNI override. |
| `sources.py` | Pluggable per-project news sources (`fighttime`, `telegram:<channel>` / dict spec for public Telegram channels via `t.me/s/`) — `get_latest_links` / `scrape_article`. `projects.json → source` may be a name, a dict or a **list** (merged by `MultiSource`, scrape dispatched by URL). Always resolve via `sources.get_source(project["source"])`. |
| `scraper.py` | Shared helpers: `Article`, `fetch`, image download, HLS / YouTube / VK embed video download (`yt-dlp`). Its own `scrape_article` is the legacy generic parser. |
| `ai_adapter.py` | All LLM calls (Google Gemini/Gemma): `adapt_article(lang=)`, Threads adaptation, relevance filter, search-query / entity extraction, title translation, thumbnail hook, video script, caption segment picking. Built-in prompts (`_ADAPT_DEFAULTS`, `_SCRIPT_DEFAULTS`) are **topic-neutral fallbacks only**. |
| `gemini_keys.py` | Rotates `GEMINI_API_KEY_N` keys on quota errors; state shared across processes via `gemini_key_state.json`. |
| `decisions.py` | Gemini Decisions API client (`gemini-decision-2`, plain REST, zero output tokens): `ask` / `yes_probability` return calibrated probabilities. Used (opt-in, `GEMINI_DECISION_ENABLED=1`) by `ai_adapter.is_relevant` (via `ai.relevance.decision` in `projects.json`) and `video.clips.vision` (clip-frame check), always falling back to the generative path on `DecisionError`. CLI `python -m decisions compare [frames\|relevance\|all] [--negatives FILE]` benchmarks it against the generative path. |
| `bot.py` | Telegram notifications to the admin (link to dashboard). |
| `database.py` | SQLite `data.db` (WAL) — seen articles, scheduled posts (`list_posts` feed query, media paths via `add_media_path(kind=)`, `set/get_generated_video_path(lang=)`, published platforms) and the `tasks` / `task_events` tables. Schema + migrations live in `init_db()`. |
| `footage_db.py` | Local FOOTAGE DATABASE: downloads a YouTube channel's Shorts, tags with Gemini Vision, embeddings, scene matching (`match_scenes`), maintenance (`relabel` / `retag` / `trim` / `remove`); CLI `download` / `index` / `search` / `stats`. Enabled per project via `video.footage_db`. |
| `footage_store.py` | SQLite storage for the footage index (`footage_db/footage.db`): records as JSON + float32 embedding BLOBs, `embeddings_matrix()` for scoring, version counter for change detection. Imports a legacy `index.json` on first use. |
| `planner.py` | Turns a narration script into a scene plan (subjects / actions / queries) for footage matching. |
| `fighter_facts.py` | Quote-verified fighter facts from ufc.com + Wikipedia, cached in `fighter_facts/<slug>.json`. |
| `thumbnail_generator.py` | Thumbnail rendering (hook text over a frame). |
| `instagram_publisher.py` | Instagram Graph API Reels publishing (on top of `meta_graph`). |
| `youtube_publisher.py` | YouTube Data API v3 upload; category from `YOUTUBE_CATEGORY_ID` (default `17` = Sports). |
| `vk_publisher.py`, `threads_publisher.py` | VK Clips / Threads publishing (Threads on top of `meta_graph`). |
| `github_uploader.py` | Uploads media to a public GitHub repo so Meta can fetch it by URL (Instagram / Threads). |
| `get_*_token.py` | One-shot OAuth / session helpers (YouTube, Threads, VK). |
| `redownload_active.py` | Re-download missing media for still-active posts. |

### Runtime directories (auto-created, gitignored)
- `images/` — downloaded article images
- `videos/clips_*/`, `videos/gen_*/` — per-article working dirs
- `music/` — background music pool
- `footage_db/` — local footage index + clips (`fighters/`, `events/`, `actions/`, `misc/`, `_raw/`, `footage.db`; a migrated `index.json.migrated` may remain)
- `fighter_facts/` — cached facts per fighter
- `tunnel/` — cloudflared log (docker-compose)
- `assets/` — checked in: EAST text-detection model, optional overlay images
- `static/` — dashboard frontend (`index.html` markup, `styles.css`, `app.js`; no inline handlers — markup uses `data-action` / `data-on-<event>` + `data-args`)

### Persistent state
- `data.db` (SQLite, WAL mode → `data.db-wal` / `-shm` side files) — never
  delete in production. Legacy rows may carry `project = 'gaming'`; the webapp
  maps unknown project names onto `DEFAULT_PROJECT`. Background dashboard
  jobs (video generation, publishing) live in `tasks` / `task_events`: they
  survive restarts, stale rows are marked `interrupted` on start-up, finished
  ones are pruned after 14 days.
- `footage_db/footage.db` — footage index (see `footage_store.py`).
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
Python 3.11+. `ffmpeg` and `yt-dlp` must be on `PATH`. The default
`VIDEO_MONTAGE=hyperframes` layout also needs Node.js (`npx`; Chrome is fetched
on the first render) — without it, or if a render fails, `video.assemble` falls
back to the legacy full-frame ffmpeg + Pillow montage (`VIDEO_MONTAGE=ffmpeg`
forces it). The brand text in the header comes from `projects.json →
video.brand` (default: the project `title`). All direct imports are
declared in `requirements.txt` (including `httpx`, `numpy`, `yarl`,
`google-api-python-client`, `google-auth-oauthlib`).

### Run
```powershell
.\start.ps1                              # full stack (launcher.py; --no-tunnel, --logs-to-files)
.\.venv\Scripts\python.exe main.py       # bot only
.\.venv\Scripts\python.exe webapp.py     # dashboard only
docker compose up -d --build             # server
```

### Test
```powershell
.\.venv\Scripts\python.exe -m pytest tests -q
```
Tests run against temp SQLite files (`database.DB_PATH` / `footage_store.DB_PATH`
are monkeypatched) and never touch `data.db` or `footage_db/`.

### Configuration
Secrets and core identity live in `.env` (read by `config.py`). Key vars:
- `TELEGRAM_BOT_TOKEN`, `TELEGRAM_ADMIN_CHAT_ID`, optional `TELEGRAM_LOCAL_API_URL`
- `GEMINI_API_KEY` (+ `GEMINI_API_KEY_1/2/3…`), `GEMINI_TEXT_MODEL`, `GEMINI_VIDEO_MODEL`
- `INSTAGRAM_USER_ID[_RU]`, `INSTAGRAM_ACCESS_TOKEN[_RU]`, `THREADS_USER_ID[_RU]`, `THREADS_ACCESS_TOKEN[_RU]`
- `YOUTUBE_TOKEN_FILE[_RU]`, `YOUTUBE_CATEGORY_ID`, `VK_ACCESS_TOKEN`, `VK_GROUP_ID`
- `CHECK_INTERVAL_MINUTES`, `FOOTAGE_UPDATE_HOURS`, `YT_CLIP_SKIP`, `YT_MAX_FILESIZE`

Tuning / integration vars are read **only** by `settings.py` (sectioned, with
defaults documented there): `TTS_*`, `GEMINI_TTS_*`, `CLOUDFLARE_*`,
`HOOK_CARD_SEC`, `VIDEO_ENCODER`, `YT_COOKIES_*`, `GEMINI_VISION_MODEL`,
`FRAME_MATCH_VERIFY`, `GEMINI_DECISION_*`, `SMART_*`, `FOOTAGE_*`, `GITHUB_MEDIA_*`,
`INSTAGRAM_API_SNI`, `FIGHTER_FACTS_*`, `CLOUDFLARED_LOG`,
`DASHBOARD_PUBLIC_URL`, `VIDEO_MONTAGE`, `HYPERFRAMES_CLI`, `HYPERFRAMES_TIMEOUT_S`, `VIDEO_INFOGRAPHICS_MAX` (0 disables cards), `VIDEO_FOOTAGE_ZOOM` (smooth push-in per footage shot and per inserted photo, default `0.08` = +8 %, 0 disables). `settings` re-reads `.env` when the file changes, so
tokens can be rotated without a restart.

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
  `main.py` — preserve that. INFO records of worker modules (`video`,
  publishers, `footage_db`, …) are mirrored into the running dashboard task's
  log by `services.tasks.install_log_bridge` — add new worker loggers to
  `web._DETAIL_LOGGERS`.
- **Layering**: `web/` routes contain no business logic; put it in `services/`
  so `main.py` can call the same code (no HTTP calls from the bot to the
  dashboard). Background work started from the dashboard goes through
  `services.tasks.start(...)` so it is visible / cancellable / restart-safe.
- **HTTP**: use `http_client.retry_async` / `retry_sync` instead of ad-hoc
  retry loops; Meta Graph flows go through `meta_graph.GraphClient`.
- **RU/EN pairs**: write one function with a `lang` parameter
  (`adapt_article(lang=)`, `get_generated_video_path(lang=)`,
  `telegram.republish_post(post_id, lang)`), never `_ru` / `_en` twins.
- **No new top-level scripts** unless they serve a clear pipeline role.
- **SQLite schema changes**: add migrations in `database.init_db()`; `data.db`
  is shared with the running service. The footage index schema lives in
  `footage_store._SCHEMA`.
- **Frontend**: no inline `on*=` handlers in `static/`; use
  `data-action="fn" data-args="${A(...)}"` (click) or
  `data-on-<event>` / `data-args-<event>` — handlers are global functions in
  `app.js`, dispatched by the delegation block at the top of the file.
- **Russian comments / log messages** are common — keep them when editing
  nearby code unless asked otherwise.

## Things to avoid

- Don't commit `.env`, `projects.json`, token `*.json` files, `data.db`,
  `*.log`, or media under `images/` / `videos/` / `music/` / `footage_db/` /
  `fighter_facts/`.
- Don't hardcode credentials — always read through `config.py` / `settings.py`
  (no new `os.getenv` calls in feature modules).
- Don't run the bot twice against the same Telegram token (`getUpdates`
  conflicts). The launchers handle cleanup; respect it.
- Don't switch the LLM backend without updating `ai_adapter.py` and the
  `GEMINI_*` env vars together (Ollama is no longer supported).
- Don't call `scraper.scrape_article` directly for a post — go through the
  project's source (`sources.get_source`).
