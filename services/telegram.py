"""Publishing a post to the project's Telegram channels.

Used by the dashboard (approve / republish buttons) and by main.py's
auto-approve — one implementation of channel resolution, media formatting
and retries.
"""
from __future__ import annotations

import asyncio
import logging
from io import BytesIO

import database as db
from config import (
    DEFAULT_PROJECT,
    TELEGRAM_BOT_TOKEN,
    TELEGRAM_LOCAL_API_FILE_URL,
    TELEGRAM_LOCAL_API_URL,
    TELEGRAM_LOCAL_MODE,
    platform_credentials,
)
from services.common import clean_text, existing
from services.media import prepare_videos_for_tg, probe_video_dims

logger = logging.getLogger(__name__)

MAX_RETRIES = 3
CAPTION_LIMIT = 1024


def make_bot():
    """Create a Telegram Bot with timeouts large enough for media uploads.

    PTB has TWO write timeouts:
    - `write_timeout` — for plain API calls (default ~5s).
    - `media_write_timeout` — used by upload methods (send_photo / send_video /
      send_media_group). Default is 20s, which is too short for multipart
      uploads of photos+videos and is the actual cause of the
      `httpx.WriteTimeout` we kept seeing on send_media_group.
    Both are bumped here so a single multipart upload can finish even on a slow
    uplink.
    """
    from telegram import Bot
    from telegram.request import HTTPXRequest
    import certifi
    request = HTTPXRequest(
        httpx_kwargs={"verify": certifi.where()},
        connect_timeout=30,
        read_timeout=600,
        write_timeout=600,
        media_write_timeout=600,
        pool_timeout=60,
    )
    bot_kwargs = {"token": TELEGRAM_BOT_TOKEN, "request": request}
    if TELEGRAM_LOCAL_MODE:
        bot_kwargs["base_url"] = f"{TELEGRAM_LOCAL_API_URL}/bot"
        bot_kwargs["base_file_url"] = f"{TELEGRAM_LOCAL_API_FILE_URL}/bot"
        bot_kwargs["local_mode"] = True
    return Bot(**bot_kwargs)


def channel_for(project: str, lang: str) -> tuple[str, str]:
    """(channel, footer) of the project's ``telegram-<lang>`` platform ('' if unset)."""
    cr = platform_credentials(project, f"telegram-{lang}")
    channel = cr.get("channel") or ""
    return channel, (cr.get("footer") or channel)


async def send_post_to_channel(bot, chat_id: str, caption: str, footer: str,
                               images: list, videos: list, post_id: int | None = None) -> None:
    """Send a single post (caption + optional images/videos) to a Telegram channel
    as ONE Telegram message (text, photo, video, or media group).

    To avoid httpx WriteTimeout from streaming large files, all media bytes are
    pre-read into memory and re-uploaded as a single multipart request per attempt.
    The send is retried up to MAX_RETRIES times on TimedOut/NetworkError.
    """
    from telegram import InputMediaPhoto, InputMediaVideo
    from telegram.error import TimedOut, NetworkError, TelegramError
    from telegram.constants import ParseMode

    def _fit_caption(raw: str) -> str:
        full = raw.rstrip()
        if footer:
            full = full + f"\n\n{footer}"
        if len(full) <= CAPTION_LIMIT:
            return full
        cut = full[:CAPTION_LIMIT]
        last_nl = cut.rfind("\n")
        return cut[:last_nl].rstrip() if last_nl > CAPTION_LIMIT // 2 else cut.rstrip()

    full_caption_html = _fit_caption(caption)
    full_caption_plain = _fit_caption(clean_text(caption))
    use_html = True

    # Pre-read everything into memory so each retry can rebuild the multipart
    # body without re-streaming from disk (which is what trips WriteTimeout).
    image_blobs: list[tuple[str, bytes]] = []
    for p in images:
        with open(p, "rb") as fh:
            image_blobs.append((p, fh.read()))
    video_blobs: list[tuple[str, bytes, int | None, int | None]] = []
    for p in videos:
        with open(p, "rb") as fh:
            data = fh.read()
        w, h = probe_video_dims(p)
        video_blobs.append((p, data, w, h))

    async def _attempt(active_caption: str, html_mode: bool) -> None:
        parse_mode = ParseMode.HTML if html_mode else None
        if not image_blobs and not video_blobs:
            kwargs = {
                "chat_id": chat_id,
                "text": active_caption,
                "disable_web_page_preview": True,
            }
            if parse_mode:
                kwargs["parse_mode"] = parse_mode
            await bot.send_message(**kwargs)
            return

        total = len(image_blobs) + len(video_blobs)
        if total == 1:
            if image_blobs:
                _, data = image_blobs[0]
                kwargs = {
                    "chat_id": chat_id,
                    "photo": BytesIO(data),
                    "caption": active_caption,
                }
                if parse_mode:
                    kwargs["parse_mode"] = parse_mode
                await bot.send_photo(**kwargs)
            else:
                _, data, w, h = video_blobs[0]
                kwargs = {
                    "chat_id": chat_id,
                    "video": BytesIO(data),
                    "caption": active_caption,
                    "width": w,
                    "height": h,
                    "supports_streaming": True,
                }
                if parse_mode:
                    kwargs["parse_mode"] = parse_mode
                await bot.send_video(**kwargs)
            return

        media = []
        for i, (_, data) in enumerate(image_blobs):
            media.append(InputMediaPhoto(
                media=BytesIO(data),
                caption=active_caption if i == 0 else None,
                parse_mode=parse_mode if i == 0 and parse_mode else None,
            ))
        for j, (_, data, w, h) in enumerate(video_blobs):
            media.append(InputMediaVideo(
                media=BytesIO(data),
                caption=active_caption if not image_blobs and j == 0 else None,
                parse_mode=parse_mode if not image_blobs and j == 0 and parse_mode else None,
                width=w, height=h, supports_streaming=True,
            ))
        await bot.send_media_group(chat_id=chat_id, media=media)

    last_exc: Exception | None = None
    for attempt in range(1, MAX_RETRIES + 1):
        try:
            await _attempt(full_caption_html if use_html else full_caption_plain, use_html)
            return
        except TelegramError as exc:
            if use_html and "can't parse entities" in str(exc).lower():
                use_html = False
                logger.warning(
                    "Post #%s: malformed Telegram HTML for %s, fallback to plain text",
                    post_id, chat_id,
                )
                continue
            raise
        except (TimedOut, NetworkError) as exc:
            last_exc = exc
            logger.warning(
                "Post #%s: Telegram send to %s failed (attempt %d/%d): %s",
                post_id, chat_id, attempt, MAX_RETRIES, exc,
            )
            if attempt < MAX_RETRIES:
                await asyncio.sleep(3 * attempt)
    # Exhausted retries — re-raise the last network error
    assert last_exc is not None
    raise last_exc


def _post_media(post: dict) -> tuple[list[str], list[str]]:
    images = existing(post.get("image_paths"))
    videos = prepare_videos_for_tg(existing(post.get("video_paths")), post_id=post.get("id"))
    return images, videos


async def publish_post(post_id: int) -> None:
    """Send a pending post to the project's EN and RU channels and mark it 'sent'.

    The step is skipped for a language whose channel is not configured; a
    failure on the RU channel is logged but does not poison the EN result.
    """
    from telegram.error import TelegramError

    post = db.get_scheduled_post(post_id)
    if not post:
        raise ValueError(f"Post #{post_id} not found")

    project = post.get("project") or DEFAULT_PROJECT
    texts = {"en": post.get("post_text"), "ru": post.get("ru_post_text")}
    images, videos = _post_media(post)

    async with make_bot() as bot:
        for lang in ("en", "ru"):
            channel, footer = channel_for(project, lang)
            text = texts[lang]
            if not channel:
                logger.info(
                    "Post #%d: пропуск публикации в Telegram %s (канал не настроен для проекта '%s')",
                    post_id, lang.upper(), project,
                )
                continue
            if not text:
                continue
            try:
                await send_post_to_channel(bot, channel, text, footer, images, videos, post_id=post_id)
            except TelegramError:
                if lang == "en":
                    raise
                # Second RU channel — failure here must not poison status of the first one
                logger.exception("Second channel publish failed for #%d", post_id)
        db.update_post_status(post_id, "sent")


async def republish_post(post_id: int, lang: str) -> None:
    """Re-send a post's text + media to the project's Telegram channel for ``lang``."""
    post = db.get_scheduled_post(post_id)
    if not post:
        raise ValueError(f"Post #{post_id} not found")
    project = post.get("project") or DEFAULT_PROJECT
    text = post.get("ru_post_text") if lang == "ru" else post.get("post_text")
    if not text:
        raise ValueError(f"No {lang.upper()} text for post #{post_id}")
    channel, footer = channel_for(project, lang)
    if not channel:
        raise ValueError(f"No Telegram {lang.upper()} channel configured for project '{project}'")
    images, videos = _post_media(post)
    async with make_bot() as bot:
        await send_post_to_channel(bot, channel, text, footer, images, videos, post_id=post_id)
    logger.info("Post #%d republished to %s", post_id, channel)
