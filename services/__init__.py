"""Application services shared by the dashboard (web/) and the bot (main.py).

    common      — run_async, clean_text, inside_project
    media       — ffprobe helpers, Telegram-safe transcoding
    telegram    — publish / republish a post to the project's Telegram channels
    posts       — feed queries, published-platform bookkeeping, file cleanup
    tasks       — SQLite-backed background task registry + SSE streaming
    video_jobs  — the "generate video" job
    publish     — publishing a post to Instagram / YouTube / VK / Threads
"""
