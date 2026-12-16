"""Infographic cards for the branded Hyperframes layout.

The LLM (``ai_adapter.generate_infographics``) proposes cards — ``profile``,
``stat``, ``quote``, ``list``, ``event``, ``result``, ``change``, ``bars`` and
the small ``badge`` status pill — but this module is the gatekeeper:
a card is kept only if every number, name and quote in it literally occurs in
the narration script / article text (numbers written as words count: "второй"
= 2), it fits the length limits, and it can be pinned to the narration (anchor
words, falling back to the card's own key words). Anything else is dropped, so a
video simply gets no card instead of a wrong one.
"""
from __future__ import annotations

import logging
import re

import ai_adapter

logger = logging.getLogger(__name__)

# Field limits (kept in sync with the LLM prompt in ai_adapter).
_MAX_LEN = {
    "name": 28, "label": 50, "value": 16, "text": 140, "author": 28, "title": 30,
    "date": 24, "place": 34, "winner": 28, "loser": 28, "method": 24, "round": 14,
    "time": 10, "subject": 28, "before": 18, "after": 18,
}
_ITEM_MAX_LEN = 36
_PROFILE_FACT_LABEL, _PROFILE_FACT_VALUE = 14, 16
_BAR_LABEL, _BAR_VALUE = 22, 12

_NAME_FIELDS = {"profile": ("name",), "quote": ("author",), "result": ("winner", "loser")}
_TYPES = ("profile", "stat", "quote", "list", "event", "result", "change", "bars", "badge")

# badge status → (pill label per language, words of the source that justify it)
_BADGES = {
    "official": ({"ru": "ОФИЦИАЛЬНО", "en": "OFFICIAL"},
                 ("официал", "подтвержд", "объявил", "анонсир", "officially", "confirm", "announce")),
    "rumor": ({"ru": "СЛУХИ", "en": "RUMOR"},
              ("слух", "rumor", "rumour", "unconfirmed", "может", "возможно", "might", "could",
               "reportedly", "предполага", "якобы")),
    "insider": ({"ru": "ИНСАЙД", "en": "INSIDER"},
                ("инсайд", "insider", "источник", "sources", "по данным", "по информации",
                 "сообща", "report")),
}
_BADGE_SEC = 3.0

_START_GAP = 0.8          # min pause between two cards
_TAIL_GUARD = 0.5         # keep clear of the very end of the video
_MIN_SHOWN = 1.6          # a card clipped shorter than this is dropped
_WORD_RE = re.compile(r"[^\W_]+", re.UNICODE)
_NUM_RE = re.compile(r"\d+(?:[.,]\d+)*")

# Numbers written as words → digits, so "второй раунд" backs a card saying "2 раунд".
_NUM_WORDS = {
    "один": 1, "одна": 1, "одно": 1, "одну": 1, "одного": 1,
    "два": 2, "две": 2, "двух": 2, "двум": 2, "двумя": 2, "двое": 2,
    "три": 3, "трех": 3, "трем": 3, "тремя": 3,
    "пять": 5, "пяти": 5, "шесть": 6, "шести": 6, "семь": 7, "семи": 7,
    "восемь": 8, "восьми": 8, "девять": 9, "девяти": 9, "десять": 10, "десяти": 10,
    "сто": 100, "ста": 100, "сорок": 40,
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
    "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14,
    "fifteen": 15, "twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "hundred": 100,
    "thousand": 1000, "first": 1, "second": 2, "third": 3, "fourth": 4, "fifth": 5,
    "sixth": 6, "seventh": 7, "eighth": 8, "ninth": 9, "tenth": 10,
}
_NUM_STEMS = sorted({
    "перв": 1, "втор": 2, "трет": 3, "четвер": 4, "четыр": 4, "пят": 5, "шест": 6,
    "седьм": 7, "восьм": 8, "девят": 9, "десят": 10, "одиннадц": 11, "двенадц": 12,
    "тринадц": 13, "четырнадц": 14, "пятнадц": 15, "шестнадц": 16, "семнадц": 17,
    "восемнадц": 18, "девятнадц": 19, "двадц": 20, "тридц": 30, "пятидесят": 50,
    "шестидесят": 60, "семидесят": 70, "восьмидесят": 80, "девяност": 90, "тысяч": 1000,
}.items(), key=lambda kv: -len(kv[0]))


def _norm_words(text: str) -> list[str]:
    return _WORD_RE.findall((text or "").lower().replace("ё", "е"))


def _norm_text(text: str) -> str:
    return " ".join(_norm_words(text))


def _word_number(word: str) -> int | None:
    if word in _NUM_WORDS:
        return _NUM_WORDS[word]
    for stem, val in _NUM_STEMS:
        if word.startswith(stem):
            return val
    return None


def _numbers(text: str) -> set[str]:
    """Digit-only forms of every number in *text* — digits and number words
    ("300 000" / "$300,000" → "300000"; "второй" → "2")."""
    text = text or ""
    squeezed = re.sub(r"(?<=\d)[\s\u00a0](?=\d{3}(?!\d))", "", text)
    out = {re.sub(r"\D", "", m) for m in _NUM_RE.findall(squeezed)}
    for word in _norm_words(text):
        val = _word_number(word)
        if val is not None:
            out.add(str(val))
    return out


def _stem(word: str) -> str:
    return word[: max(3, len(word) - 2)] if len(word) >= 5 else word[:3]


def _same_word(a: str, b: str) -> bool:
    """Same word up to a case ending: they share a prefix of all but ?2 letters."""
    common = 0
    for x, y in zip(a, b):
        if x != y:
            break
        common += 1
    return common >= max(3, min(len(a), len(b)) - 2)


def _name_in(name: str, source_norm: str) -> bool:
    """The surname (last word, ≥3 letters), allowing case endings, occurs in the source."""
    words = [w for w in _norm_words(name) if len(w) >= 3]
    return bool(words) and _stem(words[-1]) in source_norm


def _words_in(text: str, source_norm: str) -> bool:
    """Every word of *text* with ≥4 letters (case endings allowed) occurs in the source."""
    return all(_stem(w) in source_norm for w in _norm_words(text) if len(w) >= 4)


def _texts(card: dict) -> list[str]:
    """All user-visible strings of a card (for the number check)."""
    out: list[str] = []
    for key, val in card.items():
        if key in ("type", "anchor", "status"):
            continue
        if isinstance(val, str):
            out.append(val)
        elif isinstance(val, list):
            for item in val:
                if isinstance(item, str):
                    out.append(item)
                elif isinstance(item, dict):
                    out.extend(str(v) for v in item.values())
    return out


def _clean_str(val, limit: int) -> str | None:
    if not isinstance(val, str):
        return None
    val = " ".join(val.split())
    return val if 0 < len(val) <= limit else None


def _parse_amount(value: str) -> float | None:
    m = _NUM_RE.search(value)
    if not m:
        return None
    raw = m.group(0)
    if re.fullmatch(r"\d{1,3}(?:[.,]\d{3})+", raw):
        raw = re.sub(r"[.,]", "", raw)
    try:
        return float(raw.replace(",", "."))
    except ValueError:
        return None


def _clean_card(raw: dict, lang: str = "ru") -> dict | None:
    """Shape + length validation; returns the normalised card or None."""
    kind = str(raw.get("type", "")).strip().lower()
    if kind not in _TYPES:
        return None
    card: dict = {"type": kind, "anchor": str(raw.get("anchor", "")).strip()}

    def need(*keys: str) -> bool:
        for key in keys:
            val = _clean_str(raw.get(key), _MAX_LEN[key])
            if val is None:
                return False
            card[key] = val
        return True

    def opt(*keys: str) -> None:
        for key in keys:
            val = _clean_str(raw.get(key), _MAX_LEN[key])
            if val:
                card[key] = val

    if kind == "profile":
        if not need("name"):
            return None
        facts = []
        for f in raw.get("facts") or []:
            if not isinstance(f, dict):
                continue
            label = _clean_str(f.get("label"), _PROFILE_FACT_LABEL)
            value = _clean_str(f.get("value"), _PROFILE_FACT_VALUE)
            if label and value:
                facts.append({"label": label, "value": value})
        if not 2 <= len(facts) <= 4:
            return None
        card["facts"] = facts
    elif kind == "stat":
        if not need("value", "label") or not _NUM_RE.search(card["value"]):
            return None
    elif kind == "quote":
        if not need("text", "author"):
            return None
    elif kind == "list":
        if not need("title"):
            return None
        items = [_clean_str(i, _ITEM_MAX_LEN) for i in (raw.get("items") or [])]
        items = [i for i in items if i]
        if not 3 <= len(items) <= 5:
            return None
        card["items"] = items
    elif kind == "event":
        if not need("title"):
            return None
        opt("date", "place")
        if "date" not in card and "place" not in card:
            return None
    elif kind == "result":
        if not need("winner", "method"):
            return None
        opt("loser", "round")
        t = _clean_str(raw.get("time"), _MAX_LEN["time"])
        if t and re.fullmatch(r"\d{1,2}:\d{2}", t):     # "0:58"; anything else is dropped, not shown
            card["time"] = t
    elif kind == "change":
        if not need("subject", "before", "after"):
            return None
        opt("label")
    elif kind == "bars":
        if not need("title"):
            return None
        items = []
        for it in raw.get("items") or []:
            if not isinstance(it, dict):
                continue
            label = _clean_str(it.get("label"), _BAR_LABEL)
            value = _clean_str(it.get("value"), _BAR_VALUE)
            if label and value and (_parse_amount(value) or 0) > 0:
                items.append({"label": label, "value": value})
        if not 2 <= len(items) <= 3:
            return None
        units = {re.sub(r"[\d\s.,]", "", i["value"]).lower() for i in items}
        if len(units) != 1:       # 21 млн vs 65 % can't share one scale
            return None
        card["items"] = items
    else:  # badge
        status = str(raw.get("status", "")).strip().lower()
        if status not in _BADGES:
            return None
        card["status"] = status
        card["label"] = _BADGES[status][0].get(lang, _BADGES[status][0]["en"])
    return card


def _supported(card: dict, source: str) -> bool:
    """Every number / name / quote of the card occurs in the source text."""
    source_norm = _norm_text(source)
    kind = card["type"]
    if kind == "badge":
        return any(k in source_norm for k in _BADGES[card["status"]][1])
    known = _numbers(source) | {"0"}          # "0:58", "0-0": a zero invents nothing
    for text in _texts(card):
        if not _numbers(text) <= known:
            return False
    for field in _NAME_FIELDS.get(kind, ()):
        if field in card and not _name_in(card[field], source_norm):
            return False
    if kind == "quote" and _norm_text(card["text"]) not in source_norm:
        return False
    if kind == "event":
        return all(_words_in(card.get(f, ""), source_norm) for f in ("title", "date", "place"))
    if kind == "change":
        return all(_words_in(card[f], source_norm) for f in ("subject", "before", "after"))
    return True


def _with_derived(card: dict) -> dict:
    """Fields computed after validation (kept out of the text check)."""
    if card["type"] == "bars":
        amounts = [_parse_amount(i["value"]) or 0.0 for i in card["items"]]
        top = max(amounts) or 1.0
        card["pcts"] = [round(max(0.06, a / top), 3) for a in amounts]
    return card


def _flat_words(cues: list[tuple[float, float, str]]) -> list[tuple[str, float]]:
    flat: list[tuple[str, float]] = []
    for start, _end, text in cues:
        flat.extend((w, start) for w in _norm_words(text))
    return flat


def _locate(anchor: str, cues: list[tuple[float, float, str]], keys: tuple[str, ...] = ()) -> float | None:
    """Start time where the narrator reaches *anchor* (word-level cues).

    Tries the exact word sequence, then the same sequence ignoring case endings,
    then the longest anchor word alone, then the card's own key words.
    """
    flat = _flat_words(cues)
    words = [w for w, _ in flat]
    want = _norm_words(anchor)
    if want:
        for i in range(len(words) - len(want) + 1):
            if words[i:i + len(want)] == want:
                return flat[i][1]
        for i in range(len(words) - len(want) + 1):
            if all(_same_word(words[i + j], want[j]) for j in range(len(want))):
                return flat[i][1]
    candidates = sorted({w for text in (anchor, *keys) for w in _norm_words(text) if len(w) >= 4},
                        key=lambda w: -len(w))
    for cand in candidates:
        for i, w in enumerate(words):
            if _same_word(w, cand):
                return flat[i][1]
    return None


def _card_keys(card: dict) -> tuple[str, ...]:
    fields = ("name", "winner", "loser", "subject", "title", "author", "label", "place", "date")
    return tuple(card[f] for f in fields if isinstance(card.get(f), str))


def _duration(card: dict) -> float:
    kind = card["type"]
    if kind in ("profile", "event", "result"):
        return 2.8
    if kind == "stat":
        return 2.5
    if kind == "change":
        return 2.6
    if kind == "bars":
        return 3.0
    if kind == "quote":
        return min(4.2, 1.4 + len(card["text"].split()) * 0.3)
    if kind == "badge":
        return _BADGE_SEC
    return 1.7 + 0.45 * len(card["items"])


def validate(
    raw_cards: list[dict],
    source: str,
    cues: list[tuple[float, float, str]],
    audio_dur: float,
    hook_sec: float,
    max_items: int,
    lang: str = "ru",
) -> list[dict]:
    """Keep the supported cards, add ``start`` / ``duration`` (seconds) and order them.

    At most *max_items* full-window cards; one extra ``badge`` pill may come on top.
    """
    placed: list[dict] = []
    seen: set[str] = set()
    for raw in raw_cards:
        card = _clean_card(raw, lang)
        if not card or card["type"] in seen:
            continue
        if not _supported(card, source):
            logger.info("Infographic %s dropped: not backed by the text (%s)", card["type"], _texts(card)[:2])
            continue
        start = _locate(card["anchor"], cues, _card_keys(card))
        if start is None:
            logger.info("Infographic %s dropped: anchor %r not in narration", card["type"], card["anchor"])
            continue
        card["start"] = max(start, hook_sec + 0.2 if hook_sec > 0 else 0.0)
        card["duration"] = _duration(card)
        seen.add(card["type"])
        placed.append(_with_derived(card))

    placed.sort(key=lambda c: c["start"])
    result: list[dict] = []
    prev_end = 0.0
    full = 0
    for card in placed:
        if card["type"] == "badge":
            end = min(card["start"] + card["duration"], audio_dur - _TAIL_GUARD)
            if end - card["start"] >= 1.2:
                card["duration"] = round(end - card["start"], 3)
                card["start"] = round(card["start"], 3)
                result.append(card)
            continue
        if full >= max_items:
            continue
        start = max(card["start"], prev_end + _START_GAP if full else 0.0)
        end = min(start + card["duration"], audio_dur - _TAIL_GUARD)
        if end - start < _MIN_SHOWN:
            continue
        card.update(start=round(start, 3), duration=round(end - start, 3))
        result.append(card)
        prev_end = end
        full += 1
    result.sort(key=lambda c: c["start"])
    return result


async def plan_infographics(
    script: str, article_text: str, cues: list[tuple[float, float, str]],
    audio_dur: float, hook_sec: float, lang: str, max_items: int,
) -> list[dict]:
    """LLM proposal → validated, timed cards. Never raises; [] when nothing is supported."""
    if max_items <= 0 or not cues:
        return []
    try:
        raw = await ai_adapter.generate_infographics(script, article_text, lang, max_items + 1)
        cards = validate(raw, f"{script}\n{article_text}", cues, audio_dur, hook_sec, max_items, lang)
    except Exception as exc:  # noqa: BLE001 — infographics are best-effort
        logger.warning("Infographic planning failed: %s", exc)
        return []
    if cards:
        logger.info("Infographics: %s", [(c["type"], c["start"], c["duration"]) for c in cards])
    return cards
