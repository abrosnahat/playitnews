# CLAUDE.md

Guidance for Claude Code when working in this repository.

## Project Overview

**PlayItNews** is a Python-based news automation pipeline that monitors per-project news sources (currently [fighttime.ru](https://fighttime.ru) for the `ufc` project, see `projects.json`), uses AI to translate/adapt the news (RU→EN and RU→RU), and publishes to multiple platforms:

- Telegram channels (configured per project in `projects.json`)
- Instagram (Reels, EN + RU accounts)
- YouTube (Shorts, EN + RU channels)
- VK Clips, Threads

The pipeline scrapes articles, downloads images and video clips (HLS / YouTube embeds via `yt-dlp`), generates short videos with TTS narration (`edge-tts`) and subtitles (Cloudflare Workers AI Whisper), and routes everything through an admin approval flow on Telegram.

## Architecture

### Entry points
- `main.py` — orchestrator. Boots Telegram bot, schedules periodic news checks, runs the pipeline: scrape → adapt → schedule → publish.
- `webapp.py` — Flask dashboard on port `5003` (optionally exposed via `cloudflared`).
- `start.sh` — launcher that kills stale processes, starts `main.py` + `webapp.py` + Cloudflare tunnel.

### Modules
| File | Responsibility |
| --- | --- |
| `sources.py` | Pluggable per-project news sources (`fighttime`) — listing + article scraping |
| `scraper.py` | Shared article helpers, image download, HLS / YouTube / VK embed video download |
| `ai_adapter.py` | LLM calls (Google Gemini/Gemma) for translation, adaptation, relevance check |
| `bot.py` | Telegram bot — notification-only (admin gets a link to the dashboard) |
| `database.py` | SQLite (`data.db`) — seen articles, scheduled posts, publication state |
| `config.py` | Loads `.env` + `projects.json`, defines paths and constants |
| `video_generator.py` | Composes vertical video (clips + TTS + subtitles + music) |
| `thumbnail_generator.py` | YouTube thumbnail rendering |
| `instagram_publisher.py` | Instagram Graph API Reels publishing |
| `youtube_publisher.py` | YouTube Data API v3 upload |
| `vk_publisher.py`, `threads_publisher.py` | VK Clips / Threads publishing |
| `github_uploader.py` | Uploads media to GitHub for public hosting (used by Instagram flows) |
| `get_*_token.py` | One-shot OAuth / session helpers (YouTube, Threads, VK) |

### Runtime directories (auto-created)
- `images/` — downloaded article images
- `videos/clips_*/` — per-article working dirs for downloaded YouTube clips and assembled video
- `music/` — background music pool
- `static/` — dashboard frontend (`index.html`)

### Persistent state
- `data.db` (SQLite) — never delete in production
- `playitnews.log` — rolling log
- `youtube_token.json`, `youtube_token_ru.json`, `client_secrets.json` — OAuth tokens (do **not** commit)

## Development

### Environment
```bash
source .venv/bin/activate
pip install -r requirements.txt
```
Python 3.11+. Dependencies pinned in `requirements.txt` (note: `python-telegram-bot[job-queue]==21.9`).

### Run
```bash
# Full stack (bot + dashboard + tunnel)
./start.sh

# Bot only
python3 main.py

# Dashboard only
python3 webapp.py
```

### Configuration
All secrets live in `.env` (loaded by `config.py` via `python-dotenv`). Key vars:
- `TELEGRAM_BOT_TOKEN`, `TELEGRAM_ADMIN_CHAT_ID` (publishing channels live in `projects.json`)
- `GEMINI_API_KEY` (+ `GEMINI_API_KEY_1/2/3...` for rotation), `GEMINI_TEXT_MODEL`, `GEMINI_VIDEO_MODEL` (Gemini/Gemma cloud LLM for adaptation)
- `INSTAGRAM_USER_ID[_RU]`, `INSTAGRAM_ACCESS_TOKEN[_RU]`
- `YOUTUBE_TOKEN_FILE[_RU]` (`YOUTUBE_CLIENT_SECRETS` is read only by `get_youtube_token.py`)
- `PIXABAY_API_KEY`
- `CHECK_INTERVAL_MINUTES`, `YT_CLIP_SKIP`, `YT_MAX_FILESIZE`

## Conventions

- **Async-first**: scraping, downloads, Telegram I/O all use `asyncio` + `aiohttp`. Use `aiofiles` for disk I/O inside coroutines.
- **Logging**: get a module logger via `logging.getLogger(__name__)`. Logs go to stdout + `playitnews.log`. Third-party loggers (`httpx`, `apscheduler`, `telegram*`) are silenced in `main.py` — preserve that.
- **No new top-level scripts** unless they serve a clear pipeline role; prefer extending an existing module.
- **SQLite schema changes**: update `database.py` migrations carefully; `data.db` is shared with the running service.
- **Russian comments / log messages** are common in this codebase — keep them when editing nearby code unless the user asks otherwise.

## Things to avoid

- Don't commit `.env`, `*.json` token files, `data.db`, `*.log`, or media under `images/` / `videos/` / `music/` / `footage_db/`.
- Don't hardcode credentials — always read through `config.py`.
- Don't run the bot twice against the same Telegram token (causes `getUpdates` conflicts). `start.sh` handles cleanup; respect it.
- Don't switch the LLM backend without updating `ai_adapter.py` and the `GEMINI_*` env vars together (Ollama is no longer supported).
