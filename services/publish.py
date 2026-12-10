"""Publishing a post's generated shorts / text to the social platforms.

:func:`publish` returns a list of :class:`PlatformResult` — one per platform
actually attempted — so callers record success per platform without parsing
log strings. ``platform`` may be a single key (``instagram``, ``youtube-ru``,
``vk``, ``threads`` …) or a bulk key (``all`` = EN, ``all-ru`` = RU,
``all-combined`` = both); bulk uploads run concurrently.
"""
from __future__ import annotations

import asyncio
import logging
import os
import re
from dataclasses import dataclass
from typing import Awaitable, Callable, Optional

import ai_adapter
import config
import database as db
import instagram_publisher
import threads_publisher
import thumbnail_generator
import vk_publisher
import youtube_publisher
from config import (
    DEFAULT_PROJECT,
    INSTAGRAM_ACCESS_TOKEN_RU,
    INSTAGRAM_USER_ID_RU,
    THREADS_ACCESS_TOKEN_RU,
    THREADS_USER_ID_RU,
    platform_credentials,
)
from services.common import clean_text, existing

logger = logging.getLogger(__name__)

PLATFORM_LABELS = {
    "instagram": "Instagram EN", "instagram-ru": "Instagram RU",
    "youtube": "YouTube EN", "youtube-ru": "YouTube RU",
    "vk": "VK",
    "threads": "Threads EN", "threads-ru": "Threads RU",
}
BULK = {"all": ("en",), "all-ru": ("ru",), "all-combined": ("en", "ru")}
VALID_PLATFORMS = set(PLATFORM_LABELS) | set(BULK)

_CTA = {
    "en": "\n\nMore news in the telegram channel, link in the bio",
    "ru": "\n\nБольше новостей в telegram-канале, ссылка в био",
}
_CYRILLIC = re.compile(r'[а-яёА-ЯЁ]')

ProgressFn = Callable[[str], None]


@dataclass
class PlatformResult:
    key: str
    ok: bool
    detail: str

    @property
    def label(self) -> str:
        return PLATFORM_LABELS.get(self.key, self.key)

    def line(self) -> str:
        return f"{'✅' if self.ok else '❌'} {self.label}: {self.detail}"


def summary(results: list[PlatformResult]) -> str:
    return " | ".join(r.line() for r in results) or "No platforms configured"


class _Context:
    """Per-post helpers shared by the platform publishers."""

    def __init__(self, post_id: int, post: dict, progress: ProgressFn) -> None:
        self.post_id = post_id
        self.post = post
        self.progress = progress
        self.project = post.get("project") or DEFAULT_PROJECT
        self.video = {
            "en": db.get_generated_video_path(post_id),
            "ru": db.get_generated_video_path(post_id, lang="ru"),
        }
        self._en_title: Optional[str] = None

    # -- credentials / titles -------------------------------------------------

    def creds(self, key: str) -> dict:
        return platform_credentials(self.project, key)

    def project_title(self) -> str:
        return (config.get_project(self.project).get("title") or "News").strip()

    def default_title(self) -> str:
        return self.post.get("article_title") or f"{self.project_title()} #{self.post_id}"

    async def translated_title(self) -> Optional[str]:
        """Article title translated to English, or None if the LLM left Cyrillic in it."""
        if self._en_title is None:
            raw = await ai_adapter.translate_title_to_english(self.default_title())
            self._en_title = raw if raw and not _CYRILLIC.search(raw) else ""
        return self._en_title or None

    async def en_title(self) -> str:
        """English title for YouTube — falls back to the project title."""
        return (await self.translated_title()) or self.project_title()

    # -- text ------------------------------------------------------------------

    def text(self, lang: str) -> str:
        if lang == "ru":
            return self.post.get("ru_post_text") or self.post.get("post_text", "")
        return self.post.get("post_text", "")

    def caption(self, lang: str) -> str:
        src = self.text(lang)
        raw = clean_text(src)
        ht = " ".join(re.findall(r'#\w+', re.sub(r'<[^>]+>', '', src)))
        if ht and ht not in raw:
            raw = raw.rstrip() + "\n\n" + ht
        return raw.rstrip() + _CTA[lang]

    def description(self, lang: str) -> str:
        return clean_text(self.text(lang)).rstrip() + _CTA[lang]

    def tags(self, lang: str) -> list[str]:
        src = re.sub(r'<[^>]+>', '', self.text(lang))
        return [h.lstrip("#") for h in re.findall(r'#\w+', src)]

    def first_image(self) -> Optional[str]:
        imgs = existing(self.post.get("image_paths"))
        return imgs[0] if imgs else None

    # -- media -----------------------------------------------------------------

    def require_video(self, lang: str) -> str:
        path = self.video.get(lang)
        if not path or not os.path.exists(path):
            raise ValueError(f"{lang.upper()} video not found — generate video first.")
        return path

    async def thumb(self, path: str, lang: str, title: Optional[str] = None) -> Optional[str]:
        """Render (or reuse) the hook thumbnail next to the video. None on failure."""
        try:
            out_path = f"{os.path.splitext(path)[0]}_thumb_{lang}.jpg"
            # Reuse an already-rendered thumbnail (no repeated LLM / render).
            if title is None and os.path.exists(out_path):
                return out_path
            images = existing(self.post.get("image_paths"))
            if not images:
                logger.warning("thumb(%s): no article images for post %s — no thumbnail", lang, self.post_id)
                return None
            raw_title = title or self.post.get("article_title", "")
            if lang == "en" and (not title or _CYRILLIC.search(raw_title)):
                translated = await ai_adapter.translate_title_to_english(raw_title)
                if translated and not _CYRILLIC.search(translated):
                    raw_title = translated
            hook = await ai_adapter.generate_thumbnail_hook(
                raw_title, lang=lang, prompt=config.project_ai(self.project, "thumbnail_hook")
            )
            # Final safety net: never burn Cyrillic text onto an EN thumbnail.
            if lang == "en" and (not hook or _CYRILLIC.search(hook)):
                logger.warning("thumb EN: hook is empty or contains Cyrillic ('%s') — skipping", (hook or "")[:60])
                return None
            ok = thumbnail_generator.generate_instagram_thumbnail(images[0], hook, out_path)
            if not ok:
                logger.warning("thumb(%s): render failed for post %s", lang, self.post_id)
            return out_path if ok else None
        except Exception:
            logger.exception("thumb(%s) failed for post %s", lang, self.post_id)
            return None


# ---------------------------------------------------------------------------
# One coroutine per platform key. Each returns the human detail string.
# ---------------------------------------------------------------------------

async def _instagram(ctx: _Context, lang: str, thumb: Optional[str] = None) -> str:
    path = ctx.require_video(lang)
    key = "instagram" if lang == "en" else "instagram-ru"
    if thumb is None:
        title = None
        if lang == "en":
            ctx.progress("Translating title to English…")
            title = await ctx.translated_title()
        ctx.progress("Generating thumbnail…")
        thumb = await ctx.thumb(path, lang, title)
    ctx.progress(f"Uploading reel to Instagram{' RU' if lang == 'ru' else ''}…")
    cr = ctx.creds(key)
    fallback_uid = INSTAGRAM_USER_ID_RU if lang == "ru" else None
    fallback_tok = INSTAGRAM_ACCESS_TOKEN_RU if lang == "ru" else None
    media_id = await instagram_publisher.publish_reel(
        video_path=path, caption=ctx.caption(lang),
        user_id=cr.get("user_id") or fallback_uid, access_token=cr.get("token") or fallback_tok,
        cover_image_path=thumb,
    )
    return f"Media ID: {media_id}"


async def _youtube(ctx: _Context, lang: str, thumb: Optional[str] = None,
                   title: Optional[str] = None, description: Optional[str] = None) -> str:
    path = ctx.require_video(lang)
    key = "youtube" if lang == "en" else "youtube-ru"
    if title is None:
        if lang == "en":
            ctx.progress("Translating title to English…")
        title = (await ctx.en_title()) if lang == "en" else ctx.default_title()
    title = title[:100]
    if thumb is None:
        ctx.progress("Generating thumbnail…")
        thumb = await ctx.thumb(path, lang, title if lang == "en" else None)
    ctx.progress(f"Uploading Short to YouTube{' RU' if lang == 'ru' else ''}…")
    cr = ctx.creds(key)
    default_token = config.YOUTUBE_TOKEN_FILE if lang == "en" else config.YOUTUBE_TOKEN_FILE_RU
    video_id = await youtube_publisher.upload_short(
        video_path=path, title=title, description=description or ctx.description(lang),
        tags=ctx.tags(lang),
        token_file=cr.get("token_file") or default_token,
        thumbnail_path=thumb,
    )
    return f"https://youtu.be/{video_id}"


async def _vk(ctx: _Context, thumb: Optional[str] = None, description: Optional[str] = None) -> str:
    path = ctx.require_video("ru")
    title = ctx.default_title()[:128]
    if thumb is None:
        ctx.progress("Generating thumbnail…")
        thumb = await ctx.thumb(path, "ru")
    ctx.progress("Uploading video to VK…")
    cr = ctx.creds("vk")
    url = await vk_publisher.upload_video(
        video_path=path, title=title, description=description or ctx.description("ru"),
        cover_image_path=thumb,
        access_token=cr.get("token") or None, group_id=cr.get("group") or None,
    )
    return str(url)


async def _threads(ctx: _Context, lang: str) -> str:
    key = "threads" if lang == "en" else "threads-ru"
    ctx.progress(f"Adapting post for Threads{' RU' if lang == 'ru' else ''}…")
    text = await ai_adapter.adapt_post_for_threads(
        ctx.post.get("article_title", ""), ctx.text(lang), lang=lang,
        prompt=config.project_ai(ctx.project, "post_text_threads"),
    )
    ctx.progress(f"Publishing post to Threads{' RU' if lang == 'ru' else ''}…")
    cr = ctx.creds(key)
    fallback_uid = THREADS_USER_ID_RU if lang == "ru" else None
    fallback_tok = THREADS_ACCESS_TOKEN_RU if lang == "ru" else None
    media_id = await threads_publisher.publish_post(
        text=text, image_path=ctx.first_image(),
        user_id=cr.get("user_id") or fallback_uid, access_token=cr.get("token") or fallback_tok,
    )
    return f"Media ID: {media_id}"


_SINGLE: dict[str, Callable[[_Context], Awaitable[str]]] = {
    "instagram":    lambda c: _instagram(c, "en"),
    "instagram-ru": lambda c: _instagram(c, "ru"),
    "youtube":      lambda c: _youtube(c, "en"),
    "youtube-ru":   lambda c: _youtube(c, "ru"),
    "vk":           lambda c: _vk(c),
    "threads":      lambda c: _threads(c, "en"),
    "threads-ru":   lambda c: _threads(c, "ru"),
}


async def _bulk(ctx: _Context, langs: tuple[str, ...]) -> list[PlatformResult]:
    """Instagram + YouTube (+ VK for RU) for each language, uploads in parallel.

    Threads is intentionally NOT part of the bulk flow — it auto-publishes via
    Meta's Instagram cross-post integration, so a separate Threads post here
    would duplicate it. Use the standalone Threads buttons when needed.
    """
    tasks: dict[str, asyncio.Task] = {}
    for lang in langs:
        path = ctx.video.get(lang)
        if not path or not os.path.exists(path):
            continue
        if lang == "en":
            ctx.progress("Translating EN title…")
            title = (await ctx.en_title())[:100]
        else:
            title = ctx.default_title()[:100]
        ctx.progress(f"Generating {lang.upper()} thumbnail…")
        thumb = await ctx.thumb(path, lang, title if lang == "en" else None)

        ig_key, yt_key = ("instagram", "youtube") if lang == "en" else ("instagram-ru", "youtube-ru")
        cr_ig = ctx.creds(ig_key)
        if cr_ig.get("user_id") and cr_ig.get("token"):
            ctx.progress(f"Starting Instagram {lang.upper()} upload…")
            tasks[ig_key] = asyncio.create_task(_instagram(ctx, lang, thumb=thumb))
        cr_yt = ctx.creds(yt_key)
        if cr_yt.get("token_file"):
            ctx.progress(f"Starting YouTube {lang.upper()} upload…")
            # EN keeps the plain description; RU historically used the caption (with hashtags).
            desc = ctx.description("en") if lang == "en" else ctx.caption("ru")
            tasks[yt_key] = asyncio.create_task(_youtube(ctx, lang, thumb=thumb, title=title, description=desc))
        if lang == "ru" and ctx.creds("vk").get("token"):
            ctx.progress("Starting VK upload…")
            tasks["vk"] = asyncio.create_task(_vk(ctx, thumb=thumb, description=ctx.caption("ru")))

    results: list[PlatformResult] = []
    for key, task in tasks.items():
        try:
            results.append(PlatformResult(key, True, await task))
        except Exception as exc:  # noqa: BLE001 — reported per platform
            results.append(PlatformResult(key, False, str(exc)))
            logger.error("%s failed for post #%d: %s", PLATFORM_LABELS[key], ctx.post_id, exc)
    return results


async def publish(post_id: int, platform: str, post: dict,
                  progress: ProgressFn | None = None) -> list[PlatformResult]:
    """Publish ``post`` to ``platform``. Single-platform errors propagate;
    bulk flows report each platform's outcome in the result list."""
    if platform not in VALID_PLATFORMS:
        raise ValueError(f"Unknown platform '{platform}'")
    ctx = _Context(post_id, post, progress or (lambda _m: None))
    if platform in BULK:
        return await _bulk(ctx, BULK[platform])
    detail = await _SINGLE[platform](ctx)
    return [PlatformResult(platform, True, detail)]


TASK_KIND = "publish"


def run_job(handle, platform: str, post: dict) -> str:
    """Task-runner entry point (see services.tasks): publish, log, record outcome."""
    from services.common import run_async
    from services.posts import record_published

    post_id = handle.post_id

    def progress(msg: str, type_: str = "progress") -> None:
        handle.push(msg, type_)
        logger.info("[publish #%d %s] %s", post_id, platform, msg)

    progress(f"Publishing to {platform}…")
    try:
        results = run_async(publish(post_id, platform, post, progress))
    except Exception as exc:
        progress(f"❌ Error: {exc}", "error")
        logger.exception("Social publish failed: post #%d platform %s", post_id, platform)
        raise
    text = summary(results)
    progress(f"✅ Done: {text}", "done")
    record_published(post_id, [r.key for r in results if r.ok])
    return text


def start_task(post_id: int, platform: str, post: dict):
    """Run :func:`run_job` as a registered background task; returns the handle."""
    from services import tasks
    return tasks.start(post_id, TASK_KIND, lambda h: run_job(h, platform, post),
                       params={"platform": platform}, allow_duplicate=True)
