"""Pluggable per-project news sources.

Each project (see projects.json) declares a ``source`` name. This module maps
that name to an object exposing two coroutines:

    async def get_latest_links(session) -> list[{"url", "title"}]
    async def scrape_article(session, url) -> scraper.Article | None

``fighttime`` parses fighttime.ru MMA/UFC/boxing news; ``telegram:<channel>`` (or a
dict spec) reads a public Telegram channel. A project's ``source`` may also be a
list — the sources are then merged (see ``get_source``).
"""
import asyncio
import copy
import json
import logging
import re
from datetime import datetime, timezone
from typing import Optional, Protocol
from urllib.parse import urljoin

import aiohttp
from bs4 import BeautifulSoup

import scraper
from scraper import Article, _is_valid_image_url, fetch

logger = logging.getLogger(__name__)


class NewsSource(Protocol):
    async def get_latest_links(self, session: aiohttp.ClientSession) -> list[dict]: ...
    async def scrape_article(self, session: aiohttp.ClientSession, url: str) -> Optional[Article]: ...


class FightTimeSource:
    """fighttime.ru — MMA/UFC/boxing news listing + article scraper (Joomla/K2 site)."""

    BASE = "https://fighttime.ru"
    LISTING_URL = "https://fighttime.ru/news.html"

    def handles(self, url: str) -> bool:
        return url.startswith(self.BASE)

    async def get_latest_links(self, session: aiohttp.ClientSession) -> list[dict]:
        html = await fetch(session, self.LISTING_URL)
        if not html:
            return []
        soup = BeautifulSoup(html, "html.parser")

        articles: list[dict] = []
        seen: set[str] = set()
        for a in soup.select("a.story-item__title[href]"):
            href = a.get("href", "").strip()
            if not href:
                continue
            full = urljoin(self.BASE, href)
            title = a.get_text(strip=True)
            if title and full not in seen:
                seen.add(full)
                articles.append({"url": full, "title": title})

        logger.info("fighttime: unique=%d", len(articles))
        return articles

    async def scrape_article(self, session: aiohttp.ClientSession, url: str) -> Optional[Article]:
        html = await fetch(session, url)
        if not html:
            return None
        soup = BeautifulSoup(html, "html.parser")

        title_tag = soup.select_one("h1.story-title") or soup.find("h1")
        title = title_tag.get_text(strip=True) if title_tag else url

        body = soup.select_one("div.itemFullText")
        if body:
            for tag in body.select("script, style"):
                tag.decompose()
            paragraphs = [
                p.get_text(separator=" ", strip=True)
                for p in body.find_all(["p", "li", "blockquote"])
            ]
            text = "\n".join(p for p in paragraphs if len(p) > 20)
        else:
            text = soup.get_text(separator="\n", strip=True)[:3000]

        # Hero image: the featured image, fall back to og:image.
        image_urls: list[str] = []
        photo = soup.select_one("#feat-img-reg img.itemImage")
        if photo:
            src = (
                photo.get("src")
                or photo.get("data-src")
                or photo.get("data-lazy-src")
                or ""
            )
            if src:
                hero = urljoin(self.BASE, src.strip())
                if _is_valid_image_url(hero):
                    image_urls.append(hero)

        if not image_urls:
            og = soup.find("meta", property="og:image")
            if og and og.get("content"):
                hero = urljoin(self.BASE, og["content"].strip())
                if _is_valid_image_url(hero):
                    image_urls.append(hero)

        # Inline images inside the article body (e.g. /images/news/2026/x.jpg).
        if body:
            for img in body.select("img"):
                src = (
                    img.get("src")
                    or img.get("data-src")
                    or img.get("data-lazy-src")
                    or ""
                ).strip()
                if not src:
                    continue
                full = urljoin(self.BASE, src)
                if full not in image_urls and _is_valid_image_url(full):
                    image_urls.append(full)

        # VK video/clip players embedded as <iframe> in the article body.
        pg_embeds = scraper.extract_vk_iframe_embeds(body) if body else []
        return Article(url=url, title=title, text=text, image_urls=image_urls, pg_embeds=pg_embeds)


_DEFAULT_SOURCE = "fighttime"

_SOURCES: dict[str, NewsSource] = {
    "fighttime": FightTimeSource(),
}


class TelegramChannelSource:
    """Public Telegram channel via its web preview (https://t.me/s/<channel>).

    Spec (projects.json → ``source``): ``"telegram:<channel>"`` or
    ``{"type": "telegram", "channel": "...", "cut_markers": [...],
    "skip_markers": [...], "require_markers": [...], "min_chars": 40,
    "max_age_hours": 48}``.

    * ``require_markers`` — whitelist: if set, only posts whose raw text
      contains at least one of them are taken (e.g. the channel's signature
      that is present on news but not on ads);
    * ``cut_markers`` — the post text is cut from the first line containing
      one of them (ad / signature footers);
    * ``skip_markers`` — posts containing any of them (after cutting) are ignored;
    * ``min_chars`` — shorter posts are ignored;
    * ``max_age_hours`` — older posts are ignored (protects the first run from
      flooding the dashboard with the channel's backlog; 0 disables the check).
    """

    BASE = "https://t.me"

    def __init__(self, channel: str, cut_markers=(), skip_markers=(),
                 min_chars: int = 40, max_age_hours: float = 48, require_markers=()):
        self.channel = channel.lstrip("@").strip("/")
        self.require_markers = [m.lower() for m in require_markers if m]
        self.cut_markers = [m.lower() for m in cut_markers if m]
        self.skip_markers = [m.lower() for m in skip_markers if m]
        self.min_chars = int(min_chars)
        self.max_age_hours = float(max_age_hours)

    def handles(self, url: str) -> bool:
        return url.startswith(f"{self.BASE}/{self.channel}/")

    def _clean_text(self, node) -> str:
        if node is None:
            return ""
        node = copy.copy(node)
        for tag in node.select("i.emoji, tg-emoji, script, style"):
            tag.decompose()
        for br in node.find_all("br"):
            br.replace_with("\n")
        lines = [re.sub(r"[ \t\u00a0]+", " ", ln).strip() for ln in node.get_text("").split("\n")]
        for i, ln in enumerate(lines):
            low = ln.lower()
            if any(m in low for m in self.cut_markers):
                lines = lines[:i]
                break
        text = "\n".join(lines)
        return re.sub(r"\n{3,}", "\n\n", text).strip()

    @staticmethod
    def _title(text: str) -> str:
        for ln in text.split("\n"):
            ln = re.sub(r"^[^\w«\"“(]+", "", ln).strip()
            if ln:
                return ln if len(ln) <= 160 else ln[:157].rstrip() + "…"
        return ""

    def _parse_message(self, msg) -> Optional[dict]:
        post = msg.get("data-post", "")
        if not post:
            return None
        text_node = msg.select_one(".tgme_widget_message_text")
        raw_low = text_node.get_text(" ").lower() if text_node else ""
        text = self._clean_text(text_node)
        date_tag = msg.select_one(".tgme_widget_message_date time")
        published = None
        if date_tag and date_tag.get("datetime"):
            try:
                published = datetime.fromisoformat(date_tag["datetime"])
            except ValueError:
                pass

        image_urls: list[str] = []
        for a in msg.select("a.tgme_widget_message_photo_wrap"):
            m = re.search(r"url\(['\"]?([^'\")]+)", a.get("style", ""))
            if m and m.group(1) not in image_urls:
                image_urls.append(m.group(1))

        embeds: list[dict] = []
        for v in msg.select("video.js-message_video"):
            src = (v.get("src") or "").strip()
            if src:
                embeds.append({"type": "direct", "id": src})

        return {
            "url": f"{self.BASE}/{post}",
            "title": self._title(text),
            "text": text,
            "published": published,
            "image_urls": image_urls,
            "pg_embeds": embeds,
            "forwarded": bool(msg.select_one(".tgme_widget_message_forwarded_from")),
            "required_ok": not self.require_markers or any(m in raw_low for m in self.require_markers),
        }

    def _is_wanted(self, item: dict) -> bool:
        text = item["text"]
        if item["forwarded"] or not item["required_ok"] or len(text) < self.min_chars:
            return False
        low = text.lower()
        if any(m in low for m in self.skip_markers):
            return False
        if self.max_age_hours and item["published"]:
            age = datetime.now(timezone.utc) - item["published"]
            if age.total_seconds() > self.max_age_hours * 3600:
                return False
        return True

    async def _messages(self, session: aiohttp.ClientSession, before: int | None = None) -> list:
        url = f"{self.BASE}/s/{self.channel}"
        if before:
            url += f"?before={before}"
        html = await fetch(session, url)
        if not html:
            return []
        soup = BeautifulSoup(html, "html.parser")
        return soup.select("div.tgme_widget_message[data-post]")

    async def get_latest_links(self, session: aiohttp.ClientSession) -> list[dict]:
        items = (self._parse_message(m) for m in await self._messages(session))
        wanted = [i for i in items if i and self._is_wanted(i)]
        wanted.reverse()  # newest first, like the site listings
        logger.info("telegram %s: wanted=%d", self.channel, len(wanted))
        return [{"url": i["url"], "title": i["title"]} for i in wanted]

    async def scrape_article(self, session: aiohttp.ClientSession, url: str) -> Optional[Article]:
        m = re.search(r"/(\d+)/?(?:[?#].*)?$", url)
        if not m:
            return None
        post_id = int(m.group(1))
        # ?before=N returns the page of posts up to N-1, so ask for id+1
        for msg in await self._messages(session, before=post_id + 1):
            if msg.get("data-post") == f"{self.channel}/{post_id}":
                item = self._parse_message(msg)
                if not item:
                    return None
                return Article(url=url, title=item["title"] or url, text=item["text"],
                               image_urls=item["image_urls"], pg_embeds=item["pg_embeds"])
        logger.warning("telegram %s: пост %d не найден в превью", self.channel, post_id)
        return None


class MultiSource:
    """Several sources behind one interface: merged listings, URL-based dispatch."""

    def __init__(self, sources: list[NewsSource]):
        self.sources = sources

    async def get_latest_links(self, session: aiohttp.ClientSession) -> list[dict]:
        results = await asyncio.gather(
            *(s.get_latest_links(session) for s in self.sources), return_exceptions=True
        )
        merged: list[dict] = []
        for src, res in zip(self.sources, results):
            if isinstance(res, BaseException):
                logger.error("Источник %s: ошибка получения списка: %s", type(src).__name__, res)
                continue
            merged.extend(res)
        return merged

    async def scrape_article(self, session: aiohttp.ClientSession, url: str) -> Optional[Article]:
        for src in self.sources:
            handles = getattr(src, "handles", None)
            if handles and handles(url):
                return await src.scrape_article(session, url)
        return await self.sources[0].scrape_article(session, url)


def _build_source(spec) -> NewsSource:
    if isinstance(spec, dict):
        kind = spec.get("type") or spec.get("name") or _DEFAULT_SOURCE
        if kind == "telegram" and spec.get("channel"):
            return TelegramChannelSource(
                spec["channel"],
                cut_markers=spec.get("cut_markers") or (),
                skip_markers=spec.get("skip_markers") or (),
                require_markers=spec.get("require_markers") or (),
                min_chars=spec.get("min_chars", 40),
                max_age_hours=spec.get("max_age_hours", 48),
            )
        return _SOURCES.get(kind, _SOURCES[_DEFAULT_SOURCE])
    name = spec or ""
    if name.startswith("telegram:"):
        return TelegramChannelSource(name.split(":", 1)[1])
    return _SOURCES.get(name, _SOURCES[_DEFAULT_SOURCE])


_built: dict[str, NewsSource] = {}


def get_source(spec) -> NewsSource:
    """Return the source for a project.

    ``spec`` is the project's ``source`` value: a source name (``"fighttime"``),
    ``"telegram:<channel>"``, a dict (see TelegramChannelSource) or a list of
    those. Defaults to fighttime.
    """
    key = json.dumps(spec, sort_keys=True, ensure_ascii=False, default=str)
    if key not in _built:
        if isinstance(spec, list) and spec:
            built = [_build_source(s) for s in spec]
            _built[key] = built[0] if len(built) == 1 else MultiSource(built)
        else:
            _built[key] = _build_source(spec)
    return _built[key]

