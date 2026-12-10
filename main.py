"""
Main entry point.
Starts the Telegram bot and schedules the periodic news check.
"""
import asyncio
import logging
import sys
import time
import warnings

# Silence harmless shutdown warning from python-telegram-bot on Ctrl+C:
# "coroutine 'Updater.stop' was never awaited" — internal PTB shutdown
# path occasionally drops the coroutine on macOS; bot still stops cleanly.
warnings.filterwarnings(
    "ignore",
    message=r"coroutine 'Updater\.stop' was never awaited",
    category=RuntimeWarning,
)
from datetime import datetime, timezone

import aiohttp
import certifi
from telegram.ext import Application
from telegram.request import HTTPXRequest

import database as db
from ai_adapter import adapt_article, is_relevant
from bot import error_handler, send_admin_notification
from config import (
    AUTO_APPROVE_TELEGRAM,
    AUTO_PUBLISH_THREADS,
    CHECK_INTERVAL_MINUTES,
    DEFAULT_PROJECT,
    FOOTAGE_UPDATE_HOURS,
    TELEGRAM_BOT_TOKEN,
    TELEGRAM_ADMIN_CHAT_ID,
    TELEGRAM_LOCAL_API_URL,
    TELEGRAM_LOCAL_API_FILE_URL,
    TELEGRAM_LOCAL_MODE,
    THREADS_USER_ID,
    THREADS_ACCESS_TOKEN,
    THREADS_USER_ID_RU,
    THREADS_ACCESS_TOKEN_RU,
    WEBAPP_LOCAL_URL,
    get_project,
    missing_ai_prompts,
    platform_credentials,
    project_ai,
    project_names,
    setup_dirs,
)
from scraper import download_images, download_videos
from sources import get_source

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-5s  %(name)-12s  %(message)s",
    datefmt="%d.%m %H:%M:%S",
    handlers=[
        logging.StreamHandler(sys.stdout),
        logging.FileHandler("playitnews.log", encoding="utf-8"),
    ],
)
# Убираем шумные логгеры сторонних библиотек
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("apscheduler").setLevel(logging.WARNING)
logging.getLogger("telegram").setLevel(logging.WARNING)
logging.getLogger("telegram.ext").setLevel(logging.WARNING)
logging.getLogger("telegram.ext._updater").setLevel(logging.CRITICAL)  # suppress disconnect noise
logger = logging.getLogger(__name__)


async def _auto_approve_post(post_id: int) -> None:
    """Immediately approve/publish a freshly-created post to Telegram, via the
    dashboard's own approve endpoint (webapp.py), so we reuse its exact
    publish logic (channel resolution, media formatting, retries) instead of
    duplicating it here. Best-effort: logs and continues on any failure —
    the post simply stays 'pending' and can still be approved manually from
    the dashboard.
    """
    url = f"{WEBAPP_LOCAL_URL}/api/posts/{post_id}/approve"
    try:
        async with aiohttp.ClientSession() as session:
            async with session.post(url, timeout=aiohttp.ClientTimeout(total=120)) as resp:
                if resp.status == 200:
                    logger.info("Пост #%d автоматически апрувлен и опубликован в Telegram", post_id)
                else:
                    body = await resp.text()
                    logger.warning(
                        "Автоапрув поста #%d не удался (HTTP %d): %s",
                        post_id, resp.status, body[:300],
                    )
    except Exception as exc:
        logger.warning("Автоапрув поста #%d не удался (dashboard недоступен?): %s", post_id, exc)


async def _auto_publish_threads(post_id: int, project_name: str) -> None:
    """Immediately publish a freshly-created post to Threads (EN and/or RU,
    whichever has credentials configured), via the dashboard's own publish
    endpoint (webapp.py) — same reuse pattern as _auto_approve_post. Threads
    posts are text+image only (see threads_publisher.py), so unlike
    Instagram/YouTube/VK they don't need to wait for video generation and can
    publish right at article-intake time. Best-effort/non-fatal per platform:
    any failure is just logged, the post can still be published manually from
    the dashboard.
    """
    _global_creds = {
        "threads": (THREADS_USER_ID, THREADS_ACCESS_TOKEN),
        "threads-ru": (THREADS_USER_ID_RU, THREADS_ACCESS_TOKEN_RU),
    }
    for platform, (global_uid, global_tok) in _global_creds.items():
        creds = platform_credentials(project_name, platform)
        if not ((creds.get("user_id") or global_uid) and (creds.get("token") or global_tok)):
            continue  # no credentials configured anywhere for this platform — skip silently
        url = f"{WEBAPP_LOCAL_URL}/api/posts/{post_id}/publish/{platform}"
        try:
            async with aiohttp.ClientSession() as session:
                async with session.post(url, timeout=aiohttp.ClientTimeout(total=30)) as resp:
                    if resp.status == 200:
                        logger.info("Пост #%d автопубликация в %s запущена", post_id, platform)
                    else:
                        body = await resp.text()
                        logger.warning(
                            "Автопубликация поста #%d в %s не удалась (HTTP %d): %s",
                            post_id, platform, resp.status, body[:300],
                        )
        except Exception as exc:
            logger.warning(
                "Автопубликация поста #%d в %s не удался (dashboard недоступен?): %s",
                post_id, platform, exc,
            )


# ---------------------------------------------------------------------------
# Core pipeline: check news → scrape → adapt → schedule
# ---------------------------------------------------------------------------

async def process_article(app: Application, article_url: str, article_title: str,
                          project_name: str = DEFAULT_PROJECT) -> None:
    """Full pipeline for a single new article."""
    logger.info("Обрабатываем статью [%s]: %s", project_name, article_url)

    source = get_source(get_project(project_name).get("source"))
    async with aiohttp.ClientSession() as session:
        article = await source.scrape_article(session, article_url)
        if not article:
            logger.warning("Не удалось спарсить статью: %s", article_url)
            return

        # Download images
        image_paths = await download_images(session, article.image_urls)
        logger.info("Скачано картинок: %d  [%s]", len(image_paths), article_url)

        # Download videos (article HLS / VK embeds) and collect YouTube links
        youtube_urls, video_paths = await download_videos(session, article.pg_embeds)
        if video_paths:
            logger.info("Скачано видео: %d  [%s]", len(video_paths), article_url)
        if youtube_urls:
            logger.info("YouTube ссылок: %d  [%s]", len(youtube_urls), article_url)

    # Adapt via AI (English for main channel, Russian for second channel)
    post_text, ru_post_text = await asyncio.gather(
        adapt_article(article.title, article.text, lang="en", prompt=project_ai(project_name, "post_text_en")),
        adapt_article(article.title, article.text, lang="ru", prompt=project_ai(project_name, "post_text_ru")),
    )

    # Schedule the post (no delay — admin approves to publish immediately)
    scheduled_at = datetime.now(timezone.utc)
    post_id = db.create_scheduled_post(
        article_url=article_url,
        article_title=article.title,
        post_text=post_text,
        image_paths=image_paths,
        scheduled_at=scheduled_at,
        video_paths=video_paths,
        ru_post_text=ru_post_text,
        project=project_name,
    )
    db.mark_article_seen(article_url, article.title, project_name)

    logger.info("Пост #%d создан, ожидает проверки", post_id)

    # Notify admin
    await send_admin_notification(
        bot=app.bot,
        post_id=post_id,
        article_title=article.title,
        article_url=article_url,
        post_text=post_text,
        image_paths=image_paths,
        video_paths=video_paths,
        scheduled_at=scheduled_at,
    )

    if AUTO_APPROVE_TELEGRAM:
        await _auto_approve_post(post_id)

    if AUTO_PUBLISH_THREADS:
        await _auto_publish_threads(post_id, project_name)


async def check_news(app: Application, project_name: str = DEFAULT_PROJECT) -> None:
    """Check a single project's news source for new articles."""
    proj = get_project(project_name)
    source = get_source(proj.get("source"))
    logger.info("Проверка новых статей проекта '%s'...", project_name)
    try:
        async with aiohttp.ClientSession() as session:
            articles = await source.get_latest_links(session)

        new_count = 0
        # Relevance filter is opt-in via projects.json → ai.relevance (a prompt
        # string, or {"enabled": bool, "system", "user", "keywords"}). Without
        # it every article from the source is processed — topic-specific
        # sources are already on-topic.
        relevance = project_ai(project_name, "relevance")
        if relevance is None:
            do_relevance = False
        elif isinstance(relevance, dict):
            do_relevance = bool(relevance.get("enabled", True))
        else:
            do_relevance = bool(relevance)
        for art in articles:
            if db.is_article_seen(art["url"]):
                continue
            # AI relevance check (if enabled for this project).
            if do_relevance and not await is_relevant(art["title"], prompt=relevance):
                logger.info("AI: не по теме проекта, пропускаем: %s", art["title"])
                db.mark_article_seen(art["url"], art["title"], project_name)
                continue
            new_count += 1
            await process_article(app, art["url"], art["title"], project_name)
            # Small delay between articles to avoid hammering the site or the LLM API
            await asyncio.sleep(3)

        logger.info("Проверка '%s' завершена. Новых статей: %d", project_name, new_count)
    except Exception as exc:
        logger.exception("Ошибка при проверке новостей проекта '%s': %s", project_name, exc)


# ---------------------------------------------------------------------------
# Periodic job wrappers
# ---------------------------------------------------------------------------

async def job_check_news(context) -> None:
    project_name = context.job.data if context.job and context.job.data else DEFAULT_PROJECT
    await check_news(context.application, project_name)


_footage_alert_sig: str = ""
_footage_alert_at: float = 0.0
_FOOTAGE_ALERT_COOLDOWN = 6 * 3600


async def _alert_footage(context, text: str) -> None:
    """Шлёт админу сообщение об ошибке footage DB (одинаковое — не чаще раза в 6 ч)."""
    global _footage_alert_sig, _footage_alert_at
    now = time.time()
    if text == _footage_alert_sig and now - _footage_alert_at < _FOOTAGE_ALERT_COOLDOWN:
        return
    try:
        await context.bot.send_message(
            chat_id=TELEGRAM_ADMIN_CHAT_ID, text=text[:4000], disable_web_page_preview=True,
        )
        _footage_alert_sig, _footage_alert_at = text, now
    except Exception:
        logger.exception("Не удалось отправить алерт о footage DB")


async def job_update_footage(context) -> None:
    """Периодическая подкачка новых Shorts в FOOTAGE DATABASE + индексация.

    Быстрая операция: yt-dlp с --break-on-existing останавливается на первом
    уже скачанном ролике, индексируются только новые файлы (обычно 1-5/день).
    """
    try:
        import footage_db
        downloaded, indexed = await footage_db.update()
        if downloaded or indexed:
            logger.info(
                "Footage DB обновлена: скачано %d, проиндексировано %d, всего %d клипов",
                downloaded, indexed, footage_db.index_size(),
            )
        else:
            logger.info("Footage DB: новых роликов нет")
        if footage_db.LAST_ERRORS:
            await _alert_footage(
                context, "⚠️ Footage DB: ошибки подкачки\n\n" + "\n\n".join(footage_db.LAST_ERRORS),
            )
    except Exception as exc:
        logger.exception("Ошибка обновления footage DB")
        await _alert_footage(context, f"❌ Footage DB: обновление упало\n\n{type(exc).__name__}: {exc}")


# ---------------------------------------------------------------------------
# Application bootstrap
# ---------------------------------------------------------------------------

def validate_config() -> None:
    errors = []
    if not TELEGRAM_BOT_TOKEN:
        errors.append("TELEGRAM_BOT_TOKEN is not set")
    if not TELEGRAM_ADMIN_CHAT_ID:
        errors.append("TELEGRAM_ADMIN_CHAT_ID is not set")
    if errors:
        for e in errors:
            logger.error("Ошибка конфигурации: %s", e)
        sys.exit(1)


def main() -> None:
    validate_config()
    setup_dirs()
    db.init_db()
    logger.info("База данных инициализирована")

    app = (
        Application.builder()
        .token(TELEGRAM_BOT_TOKEN)
        .request(HTTPXRequest(
            httpx_kwargs={"verify": certifi.where()},
            connect_timeout=15,
            read_timeout=60,
            write_timeout=300,   # large file uploads (video) can take time
            pool_timeout=30,
        ))
    )
    if TELEGRAM_LOCAL_MODE:
        # Use a self-hosted telegram-bot-api server (raises the 50 MB upload cap to 2 GB).
        app = (
            app
            .base_url(f"{TELEGRAM_LOCAL_API_URL}/bot")
            .base_file_url(f"{TELEGRAM_LOCAL_API_FILE_URL}/bot")
            .local_mode(True)
        )
        logger.info("Telegram: local Bot API server at %s", TELEGRAM_LOCAL_API_URL)
    app = app.build()

    # The bot is notification-only: no update handlers, Application is kept
    # alive for its JobQueue.
    app.add_error_handler(error_handler)

    job_queue = app.job_queue

    # On startup: schedule one repeating news-check per project, each with its
    # own interval (falls back to the global CHECK_INTERVAL_MINUTES).
    names = project_names() or [DEFAULT_PROJECT]
    for offset, name in enumerate(names):
        proj = get_project(name)
        missing = missing_ai_prompts(name)
        if missing:
            logger.warning(
                "Проект '%s': в projects.json не заданы AI-промпты %s — "
                "используются нейтральные встроенные промпты без тематики проекта",
                name, ", ".join(missing),
            )
        try:
            interval_min = int(proj.get("check_interval_minutes", CHECK_INTERVAL_MINUTES))
        except (TypeError, ValueError):
            interval_min = CHECK_INTERVAL_MINUTES
        job_queue.run_repeating(
            job_check_news,
            interval=interval_min * 60,
            first=15 + offset * 5,  # stagger project checks a few seconds apart
            name=f"check-{name}",
            data=name,
        )
        logger.info("Проект '%s': проверка каждые %d мин", name, interval_min)

    # FOOTAGE DATABASE: автоподкачка новых Shorts, если хоть один проект
    # использует локальную базу футажа (projects.json → video.footage_db).
    footage_enabled = any(
        (get_project(n).get("video") or {}).get("footage_db") for n in names
    )
    if footage_enabled and FOOTAGE_UPDATE_HOURS > 0:
        job_queue.run_repeating(
            job_update_footage,
            interval=FOOTAGE_UPDATE_HOURS * 3600,
            first=60,  # через 1 мин после старта (не мешаем первой проверке новостей)
            name="footage-update",
        )
        logger.info(
            "Footage DB: первый запуск через 1 мин, далее автоподкачка каждые %d ч",
            FOOTAGE_UPDATE_HOURS,
        )

    logger.info(
        "Бот запущен. Проектов: %d. Публикация по Approve.",
        len(names),
    )

    app.run_polling(drop_pending_updates=True)


if __name__ == "__main__":
    main()
