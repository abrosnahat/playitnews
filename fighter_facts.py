"""
fighter_facts.py — проверяемые «интересные факты» о бойце (для форматов вроде
«Career So Far»).

Источники:
  * ufc.com/athlete/<slug>  — Fighter Facts (рекорд, способы побед, серии), UFC History, bio;
  * en.wikipedia.org        — рассказ: детство, семья, рекорды, необычные случаи
    (текст CC BY-SA — в ролике пересказ + указание источника, не копия).

Анти-галлюцинации: LLM выбирает факты ТОЛЬКО из переданного текста и обязана
приложить дословную цитату. Факт отбрасывается, если цитаты нет в источнике или
цифры факта не встречаются в цитате.

    facts = await get_facts("Islam Makhachev", lang="ru", limit=6)
    facts["facts"] -> [{"fact", "quote", "source": "ufc"|"wikipedia", "url"}]

Кэш: fighter_facts/<slug>.json — пул проверенных фактов (EN + переводы с теми же
цитатами) и счётчики использования; каждый вызов берёт наименее использованные
(TTL источников FIGHTER_FACTS_TTL_DAYS, по умолчанию 14).

    python fighter_facts.py "Islam Makhachev" [--lang ru] [--limit 6] [--refresh] [--no-rotate]
"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import random
import re
import sys
import time
import unicodedata
import urllib.parse

import aiohttp
from bs4 import BeautifulSoup

import ai_adapter
import config
from planner import _parse_scene_json

logger = logging.getLogger(__name__)

FACTS_DIR = os.path.join(config.BASE_DIR, "fighter_facts")
TTL_SEC = float(os.getenv("FIGHTER_FACTS_TTL_DAYS", "14")) * 86400
_POOL_SIZE = int(os.getenv("FIGHTER_FACTS_POOL", "14"))
_CACHE_VERSION = 2
_WIKI_MAX_CHARS = 14000

_BROWSER_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126 Safari/537.36"
)
# Wikimedia отдаёт 403 без контакта в User-Agent
_WIKI_UA = "PlayItNewsFacts/1.0 (" + os.getenv("FIGHTER_FACTS_CONTACT", "https://t.me/playitnews") + ")"

# Разделы статьи, которые не несут «историй» (или спорные для BLP)
_WIKI_SKIP = {
    "see also", "references", "external links", "notes", "further reading",
    "mixed martial arts record", "professional record breakdown", "pay-per-view bouts",
    "network television (non-ppv)", "viewership", "championships and accomplishments",
    "kickboxing record", "boxing record", "controversies", "legal issues",
}
_LANG_NAME = {"en": "English", "ru": "Russian"}


def _slug(name: str) -> str:
    s = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")


def _norm(s: str) -> str:
    s = unicodedata.normalize("NFKC", s).casefold()
    s = s.replace("’", "'").replace("‘", "'").replace("“", '"').replace("”", '"')
    s = s.replace("–", "-").replace("—", "-")
    return re.sub(r"\s+", " ", s).strip()


async def _get(session: aiohttp.ClientSession, url: str, *, ua: str, **params) -> str | None:
    try:
        async with session.get(
            url, params=params or None, headers={"User-Agent": ua},
            timeout=aiohttp.ClientTimeout(total=30),
        ) as resp:
            if resp.status != 200:
                logger.debug("GET %s -> %s", url, resp.status)
                return None
            return await resp.text()
    except Exception as e:
        logger.warning("GET %s failed: %s", url, e)
        return None


# ───────────────────────────── UFC.com ─────────────────────────────

def _block_lines(node) -> list[str]:
    if node is None:
        return []
    items = node.find_all(["li", "p"]) or [node]
    out: list[str] = []
    for it in items:
        for line in it.get_text("\n").split("\n"):
            line = re.sub(r"\s+", " ", line.replace("\xa0", " ")).strip(" \t•-–")
            if len(line) > 3:
                out.append(line)
    return out


async def _fetch_ufc(session: aiohttp.ClientSession, name: str, slug: str | None) -> dict | None:
    slug = slug or _slug(name)
    url = f"https://www.ufc.com/athlete/{slug}"
    html = await _get(session, url, ua=_BROWSER_UA)
    if not html:
        return None
    soup = BeautifulSoup(html, "html.parser")
    facts = _block_lines(soup.select_one(".field--name-qna-facts"))
    history = _block_lines(soup.select_one(".field--name-qna-ufc"))
    bio: dict[str, str] = {}
    for lab in soup.select(".c-bio__label"):
        val = lab.find_next_sibling(class_="c-bio__text")
        v = val.get_text(" ", strip=True) if val else ""
        if v:
            bio[lab.get_text(" ", strip=True)] = v
    m = re.search(r"(\d+-\d+-\d+)\s*\(W-L-D\)", soup.get_text(" "))
    if not (facts or history or bio):
        return None
    return {
        "url": url, "record": m.group(1) if m else "", "bio": bio,
        "facts": facts, "history": history,
    }


# ───────────────────────────── Wikipedia ─────────────────────────────

def _wiki_trim(text: str) -> str:
    parts = re.split(r"(?m)^(=+)\s*(.+?)\s*\1\s*$", text)
    out = [parts[0].strip()]
    skip_level = 0
    for i in range(1, len(parts) - 2, 3):
        level, title, body = len(parts[i]), parts[i + 1], parts[i + 2]
        if skip_level and level > skip_level:
            continue
        skip_level = level if title.strip().lower() in _WIKI_SKIP else 0
        if not skip_level and body.strip():
            out.append(f"[{title}] {body.strip()}")
    return "\n".join(out)[:_WIKI_MAX_CHARS]


async def _fetch_wikipedia(session: aiohttp.ClientSession, name: str) -> dict | None:
    api = "https://en.wikipedia.org/w/api.php"
    raw = await _get(
        session, api, ua=_WIKI_UA, action="query", list="search",
        srsearch=f"{name} mixed martial artist", srlimit=1, format="json",
    )
    try:
        title = json.loads(raw)["query"]["search"][0]["title"]
    except Exception:
        return None
    # Защита от омонимов: фамилия должна быть в заголовке статьи
    if _slug(name.split()[-1]) not in _slug(title):
        return None
    raw = await _get(
        session, api, ua=_WIKI_UA, action="query", prop="extracts", explaintext=1,
        exsectionformat="wiki", titles=title, redirects=1, format="json",
    )
    try:
        page = next(iter(json.loads(raw)["query"]["pages"].values()))
        text = _wiki_trim(page["extract"])
    except Exception:
        return None
    if len(text) < 300:
        return None
    return {
        "url": "https://en.wikipedia.org/wiki/" + urllib.parse.quote(title.replace(" ", "_")),
        "title": title, "text": text,
    }


# ───────────────────────────── LLM-отбор ─────────────────────────────

_SYSTEM = (
    "You extract verifiable, interesting facts about MMA fighters from a provided source "
    "text. You never use outside knowledge. You reply with STRICT JSON only."
)

_USER = """Fighter: {name}

From the SOURCE below extract {n} concrete, shareable facts, most surprising first
(childhood, unusual events, records and firsts, family, charity/money, origin of a nickname,
quirks, notable fights and opponents, UFC bullets). Return all {n} if the SOURCE supports them; a
fact need not be shocking, just specific. Skip allegations and legal/political/religious controversies.

Rules:
- "quote": ONE exact verbatim excerpt copied from SOURCE (a sentence or a UFC bullet) that proves the fact. Do not edit it.
- "fact": one sentence in {lang_name}, max 20 words, saying ONLY what the quote says. Keep names and numbers exactly. Do not add "current", "undefeated", "champion" or any claim absent from the quote.
- Each fact must stand alone: name the fighter and any opponent or event it needs; never write "this fight", "that bout", "he" without a name, or a bare day/month without its year.
- Cover different periods and themes; no two facts about the same thing.

Return STRICT JSON only: {{"facts": [{{"quote": "...", "fact": "..."}}]}}

SOURCE:
{source}

JSON:"""


def _build_source(ufc: dict | None, wiki: dict | None) -> tuple[str, str, str]:
    """(текст для LLM, текст UFC-части, текст Wikipedia-части)."""
    ufc_text = ""
    if ufc:
        ufc_text = "\n".join(ufc["facts"] + ufc["history"])
    wiki_text = wiki["text"] if wiki else ""
    parts = []
    if ufc_text:
        parts.append("UFC.COM FIGHTER FACTS AND HISTORY:\n" + ufc_text)
    if wiki_text:
        parts.append("WIKIPEDIA:\n" + wiki_text)
    return "\n\n".join(parts), ufc_text, wiki_text


def _verify(items: list, ufc_text: str, wiki_text: str, ufc: dict | None, wiki: dict | None) -> list[dict]:
    ufc_n, wiki_n = _norm(ufc_text), _norm(wiki_text)
    out: list[dict] = []
    for it in items:
        if not isinstance(it, dict):
            continue
        quote = str(it.get("quote") or "").strip()
        fact = str(it.get("fact") or "").strip()
        qn = _norm(quote)
        if len(qn) < 15 or not fact:
            continue
        if qn in ufc_n:
            src, url = "ufc", ufc["url"] if ufc else ""
        elif qn in wiki_n:
            src, url = "wikipedia", wiki["url"] if wiki else ""
        else:
            logger.info("fighter_facts: quote not in source, dropped: %.80s", quote)
            continue
        quote_digits = re.sub(r"(?<=\d)[,.](?=\d)", "", quote)
        if any(d not in quote_digits for d in re.findall(r"\d+", re.sub(r"(?<=\d)[,.](?=\d)", "", fact))):
            logger.info("fighter_facts: number mismatch, dropped: %.80s", fact)
            continue
        out.append({"fact": fact, "quote": quote, "source": src, "url": url})
    return out


async def _llm_facts(name: str, n: int, ufc: dict | None, wiki: dict | None) -> list[dict]:
    """Базовый пул фактов (всегда на английском, цитаты из источника)."""
    source, ufc_text, wiki_text = _build_source(ufc, wiki)
    if not source:
        return []
    user = _USER.format(name=name, n=n, lang_name="English", source=source)
    for attempt in (1, 2):
        try:
            raw = await ai_adapter._call_llm_chat(
                [{"role": "system", "content": _SYSTEM}, {"role": "user", "content": user}],
                num_predict=8000, num_ctx=16384, timeout=180,
            )
            items = _parse_scene_json(raw).get("facts") or []
            return _verify(items, ufc_text, wiki_text, ufc, wiki)
        except Exception as e:
            logger.warning("fighter_facts LLM attempt %d failed: %s", attempt, e)
    return []


_TRANSLATE = """Translate each numbered fact into {lang_name}. Keep every number and year exactly; \
transliterate names conventionally; add nothing and drop nothing.
Return STRICT JSON only: {{"facts": [{{"i": 0, "fact": "..."}}]}}

FACTS:
{items}

JSON:"""


def _numbers(s: str) -> set[str]:
    return set(re.findall(r"\d+", re.sub(r"(?<=\d)[,.](?=\d)", "", s)))


async def _translate_facts(facts: list[dict], lang: str) -> list[dict]:
    """Перевод пула без изменения quote/source — так все языки делят один набор фактов."""
    items = "\n".join(f"{i}. {f['fact']}" for i, f in enumerate(facts))
    user = _TRANSLATE.format(lang_name=_LANG_NAME.get(lang, lang), items=items)
    for attempt in (1, 2):
        try:
            raw = await ai_adapter._call_llm_chat(
                [{"role": "system", "content": _SYSTEM}, {"role": "user", "content": user}],
                num_predict=6000, num_ctx=8192, timeout=120,
            )
            out = []
            for it in _parse_scene_json(raw).get("facts") or []:
                i, text = it.get("i"), str(it.get("fact") or "").strip()
                if not isinstance(i, int) or not 0 <= i < len(facts) or not text:
                    continue
                if not _numbers(text) <= _numbers(facts[i]["fact"]):
                    logger.info("fighter_facts: translation changed numbers, dropped: %.80s", text)
                    continue
                out.append({**facts[i], "fact": text})
            return out
        except Exception as e:
            logger.warning("fighter_facts translate attempt %d failed: %s", attempt, e)
    return []


# ───────────────────────────── API + кэш ─────────────────────────────

def _cache_path(name: str) -> str:
    return os.path.join(FACTS_DIR, _slug(name) + ".json")


def _read_cache(name: str) -> dict:
    try:
        with open(_cache_path(name), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def _save_cache(name: str, data: dict) -> None:
    os.makedirs(FACTS_DIR, exist_ok=True)
    tmp = _cache_path(name) + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    os.replace(tmp, _cache_path(name))


async def get_facts_multi(
    name: str, langs: list[str], limit: int = 6, *,
    refresh: bool = False, ufc_slug: str | None = None, rotate: bool = True,
) -> dict[str, dict]:
    """Один и тот же набор из `limit` фактов на каждом языке из `langs`.

    В кэше лежит пул проверенных фактов (_POOL_SIZE); каждый вызов берёт
    наименее использованные (при равенстве — случайные), так что от генерации
    к генерации набор меняется. rotate=False — всегда первые по порядку пула.
    Никогда не бросает исключение; без источников facts пустые.
    """
    raw = _read_cache(name)
    fresh = time.time() - raw.get("fetched_at", 0) < TTL_SEC and "sources" in raw
    if refresh or not fresh:
        async with aiohttp.ClientSession() as session:
            ufc, wiki = await asyncio.gather(
                _fetch_ufc(session, name, ufc_slug), _fetch_wikipedia(session, name),
            )
        cache = {
            "fetched_at": time.time(), "version": _CACHE_VERSION,
            "sources": {"ufc": ufc, "wiki": wiki}, "pool": {}, "used": raw.get("used", {}),
        }
    else:
        cache = raw
        if cache.get("version") != _CACHE_VERSION:
            cache.update(version=_CACHE_VERSION, pool={}, used=cache.get("used", {}))
            cache.pop("facts", None)
    ufc, wiki = cache["sources"]["ufc"], cache["sources"]["wiki"]
    pool: dict[str, list[dict]] = cache.setdefault("pool", {})
    used: dict[str, int] = cache.setdefault("used", {})

    if not ufc and not wiki:
        logger.warning("fighter_facts: no sources found for %r", name)
    else:
        if not pool.get("en"):
            facts = await _llm_facts(name, _POOL_SIZE, ufc, wiki)
            if facts:  # пустой результат не кэшируем — повторим в следующий раз
                pool["en"] = facts
        for lg in langs:
            if lg != "en" and pool.get("en") and not pool.get(lg):
                tr = await _translate_facts(pool["en"], lg)
                if tr:
                    pool[lg] = tr

    by_lang = {lg: {f["quote"]: f for f in pool.get(lg, [])} for lg in langs}
    avail = [f["quote"] for f in pool.get("en", []) if all(f["quote"] in by_lang[lg] for lg in langs)]
    if rotate:
        # пул отсортирован «самое удивительное первым» — джиттер даёт разнообразие, не теряя качества
        rank = {q: i for i, q in enumerate(avail)}
        order = sorted(avail, key=lambda q: (used.get(q, 0), rank[q] + random.uniform(0, 5)))
        chosen = set(order[:limit])
    else:
        chosen = set(avail[:limit])
    picked = [q for q in avail if q in chosen]  # порядок пула сохраняем
    for q in picked:
        used[q] = used.get(q, 0) + 1
    if ufc or wiki:
        _save_cache(name, cache)

    common = {
        "fighter": name,
        "record": (ufc or {}).get("record", ""),
        "bio": (ufc or {}).get("bio", {}),
        "history": (ufc or {}).get("history", []),
        "sources": {k: v["url"] for k, v in (("ufc", ufc), ("wikipedia", wiki)) if v},
        "pool_size": len(avail),
    }
    return {lg: {**common, "lang": lg, "facts": [by_lang[lg][q] for q in picked]} for lg in langs}


async def get_facts(
    name: str, lang: str = "en", limit: int = 8, *,
    refresh: bool = False, ufc_slug: str | None = None, rotate: bool = True,
) -> dict:
    res = await get_facts_multi(
        name, [lang], limit, refresh=refresh, ufc_slug=ufc_slug, rotate=rotate,
    )
    return res[lang]


_TITLE = """Write ONE catchy video title in {lang_name} for a short UFC/MMA video about {name}, \
built around the single most intriguing fact below.

Rules:
- Start with the fighter's name (surname or full name, as spelled in {lang_name}).
- 35-65 characters, a curiosity hook that makes people want to watch, not a summary.
- Use ONLY the facts below. Do not add titles, records, opinions or claims not stated there; \
never imply a fact is bigger than it is.
- No quotes, no emoji, no hashtags, no ALL CAPS words, no trailing period, no "Career So Far".
- Return ONLY the title text.

FACTS:
{facts}

Title:"""


async def make_title(name: str, facts: list[dict], lang: str = "ru") -> str:
    """Кликабельный заголовок по фактам; при любой неудаче — запасной вариант."""
    fallback = f"{name} — Career So Far"
    if not facts:
        return fallback
    user = _TITLE.format(
        lang_name=_LANG_NAME.get(lang, "English"), name=name,
        facts="\n".join(f"- {f['fact']}" for f in facts),
    )
    try:
        raw = await ai_adapter._call_llm_chat(
            [{"role": "system", "content": "You write honest, punchy video titles."},
             {"role": "user", "content": user}],
            num_predict=400, num_ctx=4096, timeout=60,
        )
    except Exception as e:
        logger.warning("fighter_facts title failed: %s", e)
        return fallback
    title = re.sub(r"\s+", " ", (raw or "").strip().splitlines()[0] if (raw or "").strip() else "")
    title = title.strip(" \"'«»“”.")
    if not 15 <= len(title) <= 80:
        logger.info("fighter_facts: bad title %r, using fallback", title)
        return fallback
    return title


def format_for_prompt(data: dict, *, tags: bool = True) -> str:
    """Блок текста для промпта сценария: только проверенные факты (+ [источник], если tags)."""
    def line(text: str, src: str) -> str:
        return f"- {text} [{src}]" if tags else f"- {text}"

    lines = [line(f["fact"], f["source"]) for f in data.get("facts", [])]
    if data.get("record"):
        lines.insert(0, line(f"Professional MMA record (W-L-D): {data['record']}", "ufc"))
    return "\n".join(lines)


def main() -> None:
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
        except Exception:
            pass
    ap = argparse.ArgumentParser(description="Verified fighter facts")
    ap.add_argument("name")
    ap.add_argument("--lang", default="en", choices=sorted(_LANG_NAME))
    ap.add_argument("--limit", type=int, default=6)
    ap.add_argument("--refresh", action="store_true")
    ap.add_argument("--no-rotate", action="store_true")
    ap.add_argument("--ufc-slug", default=None)
    a = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    data = asyncio.run(get_facts(
        a.name, a.lang, a.limit, refresh=a.refresh, ufc_slug=a.ufc_slug, rotate=not a.no_rotate,
    ))
    print(json.dumps(data, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
