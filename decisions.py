"""
Gemini Decisions API client (``gemini-decision-2``): typed questions over text /
images / video / audio / PDF answered with calibrated probabilities and ZERO
output tokens — a cheap, fast replacement for "ask an LLM and parse YES/NO".

    import decisions

    if decisions.enabled():
        p = await decisions.yes_probability(
            [decisions.text_block("Headline: ..."), decisions.image_block(jpeg_bytes)],
            "Does this frame show footage of the described topic?",
        )

Plain REST (like ``ai_adapter``) — the installed ``google-genai`` SDK does not
need to be upgraded. Quota errors rotate the API key through ``gemini_keys``;
5xx / network errors go through ``http_client.retry_async``. Every failure
surfaces as ``DecisionError`` so callers can fall back to the generative path.

Question types: ``noul`` (yes/no), ``choice``, ``score`` — see ``ask``.
"""
from __future__ import annotations

import asyncio
import base64
import logging
from typing import Any

import aiohttp

import config
import gemini_keys
from http_client import SSL_CONTEXT, TransientHTTPError, retry_async
from settings import settings

logger = logging.getLogger(__name__)

DECISIONS_URL = "https://generativelanguage.googleapis.com/v1beta/decisions"


class DecisionError(RuntimeError):
    """The Decisions API call failed (network, quota, bad request, no key)."""


class _QuotaExceeded(DecisionError):
    pass


def enabled() -> bool:
    """True when Decisions are switched on (``GEMINI_DECISION_ENABLED``) and a key exists."""
    return settings.decisions.enabled and bool(gemini_keys.get_current_key() or config.GEMINI_API_KEY)


def text_block(text: str) -> dict:
    return {"type": "text", "text": text}


def image_block(data: bytes, mime_type: str = "image/jpeg", resolution: str = "low") -> dict:
    return {
        "type": "image",
        "data": base64.b64encode(data).decode("ascii"),
        "mime_type": mime_type,
        "resolution": resolution,
    }


def yes_no_question(instructions: str, true_description: str = "", false_description: str = "") -> dict:
    q: dict[str, Any] = {"type": "noul", "instructions": instructions}
    criteria = {}
    if true_description:
        criteria["true_description"] = true_description
    if false_description:
        criteria["false_description"] = false_description
    if criteria:
        q["criteria"] = criteria
    return q


async def _post(body: dict, api_key: str, timeout: float) -> dict:
    async def _once() -> dict:
        async with aiohttp.ClientSession() as session:
            async with session.post(
                DECISIONS_URL,
                json=body,
                headers={"x-goog-api-key": api_key, "Content-Type": "application/json"},
                timeout=aiohttp.ClientTimeout(total=timeout),
                ssl=SSL_CONTEXT,
            ) as resp:
                if resp.status == 429:
                    raise _QuotaExceeded((await resp.text())[:300])
                if resp.status >= 500:
                    raise TransientHTTPError(resp.status)
                if resp.status >= 400:
                    raise DecisionError(f"HTTP {resp.status}: {(await resp.text())[:300]}")
                return await resp.json()

    try:
        return await retry_async(
            _once, attempts=3, label="Gemini Decisions",
            should_retry=lambda exc: isinstance(exc, (TransientHTTPError, aiohttp.ClientConnectionError, TimeoutError)),
        )
    except DecisionError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise DecisionError(f"{exc.__class__.__name__}: {exc}") from exc


async def ask(
    input_blocks: list[dict] | str,
    questions: dict[str, dict],
    *,
    model: str | None = None,
    timeout: float | None = None,
    usage: dict | None = None,
) -> dict[str, dict]:
    """Evaluate ``questions`` over a shared input; returns ``{name: answer}``.

    ``answer`` is the raw API object, e.g. ``{"type": "noul", "noul": 0.93,
    "confidence": 0.93}``. If ``usage`` is given it is filled with the API's
    token usage. Raises ``DecisionError``.
    """
    cfg = settings.decisions
    body = {"model": model or cfg.model, "input": input_blocks, "questions": questions}
    max_keys = max(gemini_keys.key_count(), 1)
    data: dict | None = None
    for attempt in range(1, max_keys + 1):
        api_key = gemini_keys.get_current_key() or config.GEMINI_API_KEY
        if not api_key:
            raise DecisionError("GEMINI_API_KEY is not set")
        try:
            data = await _post(body, api_key, timeout or cfg.timeout_s)
            break
        except _QuotaExceeded as exc:
            if attempt >= max_keys:
                raise DecisionError(f"all {max_keys} Gemini key(s) exhausted quota: {exc}") from exc
            logger.warning("Gemini Decisions quota exceeded on key #%d/%d — rotating", attempt, max_keys)
            gemini_keys.rotate_key(reason="429 RESOURCE_EXHAUSTED (decisions)", failed_key=api_key)
    answers = (data or {}).get("answers")
    if not isinstance(answers, dict):
        raise DecisionError(f"unexpected response: {str(data)[:200]}")
    if usage is not None:
        usage.update((data or {}).get("usage") or {})
    return answers


async def yes_probability(
    input_blocks: list[dict] | str,
    instructions: str,
    *,
    true_description: str = "",
    false_description: str = "",
    usage: dict | None = None,
) -> float:
    """P(yes) in [0, 1] for a single yes/no question."""
    answers = await ask(
        input_blocks,
        {"q": yes_no_question(instructions, true_description, false_description)},
        usage=usage,
    )
    try:
        return float(answers["q"]["noul"])
    except (KeyError, TypeError, ValueError) as exc:
        raise DecisionError(f"no yes/no answer in response: {answers}") from exc


# ---------------------------------------------------------------------------
# CLI: ``python -m decisions compare`` — Decisions vs the current generative
# path on labelled data (clip frames from the footage index, news headlines).
# ---------------------------------------------------------------------------

def _percentile(values: list[float], pct: float) -> float:
    if not values:
        return float("nan")
    s = sorted(values)
    return s[min(len(s) - 1, int(round(pct / 100 * (len(s) - 1))))]


def _auc(labels: list[int], scores: list[float]) -> float:
    """Rank-based ROC-AUC (ties count half)."""
    pos = [s for l, s in zip(labels, scores) if l]
    neg = [s for l, s in zip(labels, scores) if not l]
    if not pos or not neg:
        return float("nan")
    wins = sum((p > n) + 0.5 * (p == n) for p in pos for n in neg)
    return wins / (len(pos) * len(neg))


def _confusion(labels: list[int], preds: list[bool]) -> dict:
    tp = sum(1 for l, p in zip(labels, preds) if l and p)
    tn = sum(1 for l, p in zip(labels, preds) if not l and not p)
    pos = sum(labels)
    neg = len(labels) - pos
    return {
        "acc": (tp + tn) / len(labels) if labels else float("nan"),
        "tpr": tp / pos if pos else float("nan"),
        "tnr": tn / neg if neg else float("nan"),
    }


async def _timed(coro) -> tuple[Any, float, Exception | None]:
    import time
    t0 = time.perf_counter()
    try:
        return await coro, time.perf_counter() - t0, None
    except Exception as exc:  # noqa: BLE001
        return None, time.perf_counter() - t0, exc


def _print_report(title: str, labels: list[int], legacy: list[tuple], dec: list[tuple], dec_threshold: float) -> None:
    ok_l = [(l, r) for l, r in zip(labels, legacy) if r[2] is None]
    ok_d = [(l, r) for l, r in zip(labels, dec) if r[2] is None]
    print(f"\n=== {title}: {len(labels)} cases ({sum(labels)} positive) ===")
    print(f"{'':22}{'legacy (generative)':>22}{'Decision':>14}")
    cl = _confusion([l for l, _ in ok_l], [bool(r[0]) for _, r in ok_l])
    cd = _confusion([l for l, _ in ok_d], [r[0] >= dec_threshold for _, r in ok_d])
    for name, key in (("accuracy", "acc"), ("TPR (keep good)", "tpr"), ("TNR (drop bad)", "tnr")):
        print(f"{name:22}{cl[key]:>22.2f}{cd[key]:>14.2f}")
    print(f"{'errors':22}{sum(1 for r in legacy if r[2]):>22}{sum(1 for r in dec if r[2]):>14}")
    for name, pct in (("latency p50, s", 50), ("latency p95, s", 95)):
        print(f"{name:22}{_percentile([r[1] for r in legacy if r[2] is None], pct):>22.2f}"
              f"{_percentile([r[1] for r in dec if r[2] is None], pct):>14.2f}")
    tokens = [r[3] for r in dec if r[2] is None and len(r) > 3 and r[3]]
    if tokens:
        print(f"{'Decision tokens/call':22}{'':>22}{sum(tokens) / len(tokens):>14.0f}")
    dl = [l for l, _ in ok_d]
    ds = [r[0] for _, r in ok_d]
    print(f"Decision ROC-AUC: {_auc(dl, ds):.3f}   threshold sweep (P(yes) >= t):")
    for t in (0.05, 0.1, 0.2, 0.3, 0.5, 0.7, 0.9):
        c = _confusion(dl, [s >= t for s in ds])
        print(f"  t={t:<4} acc={c['acc']:.2f} TPR={c['tpr']:.2f} TNR={c['tnr']:.2f}")


async def _compare_frames(n: int, seed: int, concurrency: int) -> None:
    import os
    import random
    import tempfile
    import footage_store
    from video.clips import vision

    rng = random.Random(seed)
    by_fighter: dict[str, list[dict]] = {}
    for rec in footage_store.load_records():
        fighters = rec.get("fighter") or []
        path = os.path.join(footage_store.FOOTAGE_DIR, rec.get("file") or "")
        if len(fighters) == 1 and rec.get("file") and os.path.isfile(path):
            by_fighter.setdefault(fighters[0], []).append(rec)
    names = sorted(by_fighter)
    if len(names) < 2:
        print("footage index has too few single-fighter clips on disk")
        return
    picked = rng.sample(names, min(n, len(names)))
    cases: list[tuple[str, str, int]] = []   # (clip path, query subject, label)
    for name in picked:
        rec = rng.choice(by_fighter[name])
        path = os.path.join(footage_store.FOOTAGE_DIR, rec["file"])
        other = rng.choice([x for x in names if x != name])
        cases.append((path, name, 1))
        cases.append((path, other, 0))

    sem = asyncio.Semaphore(concurrency)
    with tempfile.TemporaryDirectory() as tmp:
        frames: dict[str, bytes] = {}
        for path, _, _ in cases:
            if path not in frames:
                out = os.path.join(tmp, f"{len(frames)}.jpg")
                if await asyncio.to_thread(vision._extract_mid_frame, path, out):
                    with open(out, "rb") as fh:
                        frames[path] = fh.read()
        cases = [c for c in cases if c[0] in frames]

        async def legacy(path: str, subject: str):
            async with sem:
                async def call() -> bool:
                    answer = await vision._gemini_vision_generate(vision._match_prompt(f"{subject} best moments"), frames[path])
                    return answer.strip().upper().startswith("Y")
                return await _timed(call())

        async def dec(path: str, subject: str):
            async with sem:
                usage: dict = {}
                val, dt, err = await _timed(vision._decision_frame_probability(f"{subject} best moments", frames[path], usage))
                return val, dt, err, usage.get("total_tokens", 0)

        legacy_res = await asyncio.gather(*(legacy(p, s) for p, s, _ in cases))
        dec_res = await asyncio.gather(*(dec(p, s) for p, s, _ in cases))
    labels = [c[2] for c in cases]
    _print_report("clip frame vs query (label = fighter tagged in the footage index)",
                  labels, list(legacy_res), list(dec_res), settings.decisions.frame_match_threshold)


async def _compare_relevance(project: str, n: int, negatives_path: str, concurrency: int) -> None:
    import sqlite3
    import ai_adapter
    import database

    cfg = config.project_ai(project, "relevance")
    decision_cfg = (cfg or {}).get("decision") if isinstance(cfg, dict) else None
    if not decision_cfg or not (cfg or {}).get("user"):
        print(f"project '{project}': ai.relevance needs both 'user' (legacy prompt) and 'decision' blocks")
        return
    with sqlite3.connect(f"file:{database.DB_PATH}?mode=ro", uri=True) as conn:
        positives = [r[0] for r in conn.execute(
            "SELECT title FROM seen_articles WHERE project = ? AND COALESCE(title, '') <> '' ORDER BY rowid DESC LIMIT ?",
            (project, n),
        )]
    negatives: list[str] = []
    if negatives_path:
        with open(negatives_path, encoding="utf-8") as fh:
            negatives = [ln.strip() for ln in fh if ln.strip()]
    titles = [(t, 1) for t in positives] + [(t, 0) for t in negatives]
    legacy_cfg = {k: v for k, v in cfg.items() if k not in ("decision", "keywords")}
    sem = asyncio.Semaphore(concurrency)

    async def legacy(title: str):
        async with sem:
            return await _timed(ai_adapter.is_relevant(title, prompt=legacy_cfg))

    async def dec(title: str):
        async with sem:
            usage: dict = {}
            val, dt, err = await _timed(yes_probability(
                f"Headline: {title}", decision_cfg["instructions"],
                true_description=decision_cfg.get("true_description", ""),
                false_description=decision_cfg.get("false_description", ""),
                usage=usage,
            ))
            return val, dt, err, usage.get("total_tokens", 0)

    legacy_res = await asyncio.gather(*(legacy(t) for t, _ in titles))
    dec_res = await asyncio.gather(*(dec(t) for t, _ in titles))
    _print_report("headline relevance (positives = recent scraped titles, negatives = --negatives file)",
                  [l for _, l in titles], list(legacy_res), list(dec_res),
                  float(decision_cfg.get("threshold", settings.decisions.relevance_threshold)))


def _main(argv: list[str] | None = None) -> None:
    import argparse
    parser = argparse.ArgumentParser(prog="decisions", description="Gemini Decisions API tools")
    sub = parser.add_subparsers(dest="cmd", required=True)
    cmp_p = sub.add_parser("compare", help="benchmark Decisions vs the generative path")
    cmp_p.add_argument("what", choices=["frames", "relevance", "all"], default="all", nargs="?")
    cmp_p.add_argument("--n", type=int, default=20, help="cases per positive/negative class")
    cmp_p.add_argument("--seed", type=int, default=1)
    cmp_p.add_argument("--concurrency", type=int, default=3)
    cmp_p.add_argument("--project", default=config.DEFAULT_PROJECT)
    cmp_p.add_argument("--negatives", default="", help="file with off-topic headlines, one per line")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.WARNING)

    async def run() -> None:
        if args.what in ("frames", "all"):
            await _compare_frames(args.n, args.seed, args.concurrency)
        if args.what in ("relevance", "all"):
            await _compare_relevance(args.project, args.n, args.negatives, args.concurrency)

    asyncio.run(run())


if __name__ == "__main__":
    _main()
