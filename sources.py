"""Pluggable per-project news sources.

Each project (see projects.json) declares a ``source`` name. This module maps
that name to an object exposing two coroutines:

    async def get_latest_links(session) -> list[{"url", "title"}]
    async def scrape_article(session, url) -> scraper.Article | None

``fighttime`` parses fighttime.ru MMA/UFC/boxing news. A project's ``source`` may
also be a list — the sources are then merged (see ``get_source``).
"""
import asyncio
import json
import logging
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
        return _SOURCES.get(kind, _SOURCES[_DEFAULT_SOURCE])
    return _SOURCES.get(spec or "", _SOURCES[_DEFAULT_SOURCE])


_built: dict[str, NewsSource] = {}


def get_source(spec) -> NewsSource:
    """Return the source for a project.

    ``spec`` is the project's ``source`` value: a source name (``"fighttime"``),
    a dict or a list of those. Defaults to fighttime.
    """
    key = json.dumps(spec, sort_keys=True, ensure_ascii=False, default=str)
    if key not in _built:
        if isinstance(spec, list) and spec:
            built = [_build_source(s) for s in spec]
            _built[key] = built[0] if len(built) == 1 else MultiSource(built)
        else:
            _built[key] = _build_source(spec)
    return _built[key]

