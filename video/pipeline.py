"""create_short_video(): TTS -> subtitles -> footage -> assemble."""
from __future__ import annotations

import asyncio
import logging
import os
import re
import shutil
import tempfile
import uuid
from typing import Optional
import aiohttp

from config import VIDEOS_DIR
from config import YT_CLIP_SKIP
import scraper as _scraper
from settings import settings
from video import hf_montage
from video.assemble import _assemble_video
from video.clips.footage import _clips_via_footage_db
from video.clips.scoring import _cut_clips_from_video
from video.clips.youtube import _download_multiple_yt_videos
from video.common import HOOK_CARD_SEC, _article_source, _get_audio_duration
from video.infographics import plan_infographics
from video.tts.gemini import TTS_BACKEND
from video.tts.synth import TTS_VOICE, TTS_VOICE_RU, _synthesize_voice

logger = logging.getLogger(__name__)


# Optional call-to-action appended to the narration (opt-in via UI checkbox).
# Drives viewers from Shorts/Reels to the Telegram channels. The hook is the
# "full story" — something the short clip doesn't fully cover.
CTA_PHRASE    = "Full story is in our Telegram, link in bio!"
CTA_PHRASE_RU = "Подробности в нашем Telegram канале, ссылка в профиле!"


async def create_short_video(
    post: dict,
    script: str,
    search_query: str,
    yt_skip: int = 0,
    lang: str = "en",
    prefetched_clips: list[str] | None = None,
    n_article_clips: int = 0,
    include_article_images: bool = False,
    add_cta: bool = False,
    skip_footage_db: bool = False,
    hook_text: str | None = None,
) -> Optional[str]:
    """
    Generate a TikTok/Reels/Shorts video for an approved post.

    Args:
        post:              DB post dict (needs id, image_paths, article_title).
        script:            Pre-generated narration (~60–70 words, plain text).
        search_query:      Keywords for the YouTube footage search.
        lang:              'en' for English TTS, 'ru' for Russian TTS.
        prefetched_clips:  Already-downloaded clip paths to reuse (skip download).
        include_article_images: If True, append article still images after the
            video clips. Defaults to False (clips/footage only).
        skip_footage_db:   If True, never pull scene-matched clips from the local
            footage database — used when the user pasted a custom search query
            or a direct video link, so their explicit choice of source footage
            (``prefetched_clips``) is honored instead of being overridden.
        hook_text:         Short headline burned as an opening card over the
            first ``HOOK_CARD_SEC`` seconds (None/empty → no card).

    Returns:
        Absolute path to the generated .mp4 file, or None on failure.
    """
    workdir = tempfile.mkdtemp(dir=VIDEOS_DIR, prefix="gen_")
    logger.info("Video workdir: %s", workdir)

    tts_voice = TTS_VOICE_RU if lang == "ru" else TTS_VOICE
    if TTS_BACKEND == "gemini":
        # Translate edge-tts style "ru-RU"/"en-US" hint for the Gemini backend
        # so _synthesize_voice_gemini picks the right voice config.
        tts_voice = "ru-RU" if lang == "ru" else "en-US"

    # Optionally append a Telegram call-to-action to the end of the narration.
    if add_cta:
        cta = CTA_PHRASE_RU if lang == "ru" else CTA_PHRASE
        script = f"{script.rstrip()} {cta}"
        logger.info("Appended Telegram CTA to narration (%s)", lang)

    try:
        # 1. TTS voice + word-level subtitle cues (from WordBoundary events)
        logger.info("Synthesizing voice with edge-tts (%s)...", tts_voice)
        audio_path, cues = await _synthesize_voice(script, workdir, voice=tts_voice)
        audio_dur = _get_audio_duration(audio_path)

        # 2. Article images — may have been cleaned up after publish; re-fetch from source if needed
        # Article images are opt-in via `include_article_images` (default off).
        if include_article_images:
            article_images = [p for p in post.get("image_paths", []) if os.path.exists(p)]
        else:
            article_images = []

        # Article videos (HLS / VK embeds downloaded at scrape time) — same check
        article_videos = [p for p in post.get("video_paths", []) if os.path.exists(p)]

        # Re-fetch from source if any stored files are missing on disk
        images_missing = include_article_images and not article_images and bool(post.get("image_paths"))
        videos_missing = not article_videos and bool(post.get("video_paths"))
        if images_missing or videos_missing or (not article_videos and include_article_images and not article_images):
            article_url = post.get("article_url", "")
            if article_url:
                logger.info("Re-downloading article media from %s", article_url)
                try:
                    async with aiohttp.ClientSession() as _sess:
                        article = await _article_source(post).scrape_article(_sess, article_url)
                        if article:
                            if include_article_images and article.image_urls and not article_images:
                                article_images = await _scraper.download_images(_sess, article.image_urls)
                                logger.info("Re-fetched %d article images", len(article_images))
                            if article.pg_embeds and not article_videos:
                                _, article_videos = await _scraper.download_videos(_sess, article.pg_embeds)
                                logger.info("Re-fetched %d article videos", len(article_videos))
                        else:
                            logger.info("Article returned nothing at source URL")
                except Exception as exc:
                    logger.warning("Could not re-fetch article media: %s", exc)
            else:
                logger.info("No article_url in post — cannot re-fetch media")

        # 3. Media collection: footage DB → article videos → YouTube search clips

        # ── Priority 0: local footage DB (scene-matched, per-language plan) ──
        fdb_clips: list[str] | None = None
        fdb_durations: list[float] | None = None
        if skip_footage_db:
            logger.info("[FOOTAGE] skipping local DB — user supplied a custom query/link")
        else:
            try:
                _fdb_result = await _clips_via_footage_db(post, script, cues, audio_dur, lang)
                if _fdb_result:
                    fdb_clips, fdb_durations = _fdb_result
                    logger.info("[FOOTAGE] using %d scene-matched clips from local DB", len(fdb_clips))
            except Exception as exc:
                logger.warning("[FOOTAGE] matching failed — falling back to YouTube: %s", exc)

        # ── Primary: article videos (HLS / VK embeds downloaded at scrape time) ──
        # ── Secondary: YouTube search footage ────────────────────────────────
        if fdb_clips:
            all_clips = fdb_clips
        elif prefetched_clips is not None:
            # Reuse already-downloaded clips (shared between EN and RU renders).
            # prefetched_clips already contains article_videos + yt_clips —
            # do NOT add article_videos again from post.get("video_paths").
            all_clips = prefetched_clips
        else:
            # Fallback: download 4 YT videos and cut random 3–4 s clips from each.
            _N_YT  = 4
            _N_CUT = 3
            _yt_videos = await _download_multiple_yt_videos(
                search_query, _N_YT, workdir, skip=yt_skip,
            )
            all_clips = []
            for _vi, _vid in enumerate(_yt_videos):
                _segs = await asyncio.to_thread(
                    _cut_clips_from_video,
                    _vid, _N_CUT, workdir, float(YT_CLIP_SKIP), f"yt{_vi}_clip",
                )
                all_clips.extend(_segs)

        if not all_clips:
            logger.error("No video media available for post #%s", post.get("id"))
            return None

        # Images appended after clips so video always starts with motion footage.
        # article_images is populated above by re-fetch logic if needed.
        all_images: list[str] = article_images

        # 4. Assemble
        out_name    = f"short_{post['id']}_{uuid.uuid4().hex[:6]}.mp4"
        output_path = os.path.join(VIDEOS_DIR, out_name)
        logger.info(
            "Assembling video: %d images, %d clips, %.1f s audio",
            len(all_images), len(all_clips), audio_dur,
        )
        # Infographic cards (vs / profile / stat / quote / list) — only for the
        # Hyperframes layout, and only data the narration / article really contain.
        infographics: list[dict] = []
        if (settings.video.montage == "hyperframes" and hf_montage.available()
                and settings.video.infographics_max > 0):
            article_text = re.sub(
                r"<[^>]+>", "",
                (post.get("ru_post_text") or post.get("post_text", "")) if lang == "ru"
                else post.get("post_text", ""),
            )
            infographics = await plan_infographics(
                script, article_text, cues, audio_dur,
                HOOK_CARD_SEC if (hook_text or "").strip() else 0.0,
                lang, settings.video.infographics_max,
            )

        ok = await _assemble_video(
            all_images, all_clips, audio_path, cues, output_path, workdir,
            n_article_clips=n_article_clips,
            clip_durations=fdb_durations,
            hook_text=hook_text,
            brand=hf_montage.brand_for(post),
            logo_path=hf_montage.logo_for(post),
            infographics=infographics,
        )
        return output_path if ok else None

    except RuntimeError as exc:
        logger.error("Video creation error (post #%s): %s", post.get("id"), exc)
        return None
    except Exception as exc:
        logger.error(
            "Unexpected error in video creation (post #%s): %s",
            post.get("id"), exc, exc_info=True,
        )
        return None
    finally:
        shutil.rmtree(workdir, ignore_errors=True)
