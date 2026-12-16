import re
import json
import asyncio
import logging
import aiohttp
from config import (
    GEMINI_API_KEY,
    GEMINI_TEXT_MODEL,
    GEMINI_VIDEO_MODEL,
)
import gemini_keys
import decisions
from http_client import TransientHTTPError, retry_async
from settings import settings

logger = logging.getLogger(__name__)


class _GeminiQuotaExceeded(Exception):
    """Raised when a Gemini API call returns 429 / RESOURCE_EXHAUSTED."""


async def _gemini_post_with_retry(url: str, body: dict, headers: dict, timeout: int) -> dict:
    """POST to the Gemini API with up to 3 attempts on 5xx errors.

    Raises ``_GeminiQuotaExceeded`` immediately (no retry) on 429 /
    RESOURCE_EXHAUSTED — the caller handles that by rotating API keys.
    """
    async def _post() -> dict:
        try:
            async with aiohttp.ClientSession() as session:
                async with session.post(
                    url,
                    json=body,
                    headers=headers,
                    timeout=aiohttp.ClientTimeout(total=timeout),
                ) as resp:
                    if resp.status == 429:
                        raise _GeminiQuotaExceeded((await resp.text())[:500])
                    if resp.status >= 500:
                        raise TransientHTTPError(resp.status)
                    resp.raise_for_status()
                    return await resp.json()
        except aiohttp.ClientResponseError as exc:
            if exc.status == 429:
                raise _GeminiQuotaExceeded(str(exc)) from exc
            if exc.status >= 500:
                raise TransientHTTPError(exc.status) from exc
            raise

    return await retry_async(
        _post, attempts=3, label="Gemini API",
        should_retry=lambda exc: isinstance(exc, TransientHTTPError),
    )


async def _gemini_chat(payload: dict, timeout: int) -> dict:
    """Call Google's Generative Language API with a chat-style ``payload``
    (``{"messages": [...], "model": ..., "options": {...}}``).

    Returns a normalized dict ``{"message": {"content": str}}``.
    Retries up to 3 times on 5xx errors (gemma-4 preview is occasionally flaky).
    """
    messages = payload.get("messages", [])
    system_parts = [m["content"] for m in messages if m.get("role") == "system" and m.get("content")]
    contents = []
    for m in messages:
        role = m.get("role")
        if role == "system":
            continue
        g_role = "model" if role == "assistant" else "user"
        contents.append({"role": g_role, "parts": [{"text": m.get("content", "")}]})

    model = payload.get("model") or GEMINI_TEXT_MODEL
    body: dict = {"contents": contents}
    if system_parts:
        system_text = "\n\n".join(system_parts)
        # Gemma models (served via the same API) don't support systemInstruction —
        # fold the system prompt into the first user turn instead.
        if model.lower().startswith("gemma"):
            if contents and contents[0].get("parts"):
                first = contents[0]["parts"][0]
                first["text"] = f"{system_text}\n\n{first.get('text', '')}"
            else:
                contents.insert(0, {"role": "user", "parts": [{"text": system_text}]})
        else:
            body["systemInstruction"] = {"parts": [{"text": system_text}]}
    opts = payload.get("options") or {}
    num_predict = opts.get("num_predict")
    if isinstance(num_predict, int) and num_predict > 0:
        body["generationConfig"] = {"maxOutputTokens": num_predict}

    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"

    max_key_attempts = max(gemini_keys.key_count(), 1)
    data: dict | None = None
    last_exc: Exception | None = None
    for key_attempt in range(1, max_key_attempts + 1):
        api_key = gemini_keys.get_current_key() or GEMINI_API_KEY
        headers = {"x-goog-api-key": api_key, "Content-Type": "application/json"}
        try:
            data = await _gemini_post_with_retry(url, body, headers, timeout)
            break
        except _GeminiQuotaExceeded as exc:
            last_exc = exc
            if key_attempt < max_key_attempts:
                logger.warning(
                    "Gemini API quota exceeded on key #%d/%d — rotating to next key",
                    key_attempt, max_key_attempts,
                )
                gemini_keys.rotate_key(reason="429 RESOURCE_EXHAUSTED", failed_key=api_key)
                continue
            raise RuntimeError(
                f"All {max_key_attempts} Gemini API key(s) exhausted quota: {exc}"
            ) from exc
    if data is None:
        raise last_exc or RuntimeError("Gemini API request failed")

    try:
        parts = data["candidates"][0]["content"]["parts"]
        # Gemma/Gemini "thinking" models return reasoning parts flagged
        # ``"thought": true`` alongside the final answer — keep only the answer.
        text = "".join(
            p.get("text", "") for p in parts if not p.get("thought")
        )
    except (KeyError, IndexError):
        text = ""
    return {"message": {"content": text}}


def _render_prompt(template: str, **tokens) -> str:
    """Substitute {token} placeholders in a project-supplied prompt template."""
    out = template
    for k, v in tokens.items():
        out = out.replace("{" + k + "}", str(v))
    return out


def _prompt_parts(cfg, lang: str | None = None):
    """Normalize an AI-prompt override into ``(system, user)`` strings.

    Accepts a bare string (→ user), a ``{"system", "user"}`` dict, or a
    per-language ``{"en": {...}, "ru": {...}}`` mapping. Returns
    ``(None, None)`` when nothing usable is supplied so callers fall back to
    their built-in default prompts.
    """
    if cfg is None:
        return None, None
    if isinstance(cfg, str):
        return None, cfg
    if isinstance(cfg, dict):
        if lang and isinstance(cfg.get(lang), (str, dict)):
            return _prompt_parts(cfg[lang])
        return cfg.get("system"), cfg.get("user")
    return None, None



def _md_to_html(text: str) -> str:
    """Convert Markdown bold/italic to Telegram HTML tags."""
    # **bold** / __bold__  →  <b>bold</b>
    text = re.sub(r'\*\*(.+?)\*\*', r'<b>\1</b>', text, flags=re.DOTALL)
    text = re.sub(r'__(.+?)__',     r'<b>\1</b>', text, flags=re.DOTALL)
    # *italic* / _italic_  →  <i>italic</i>  (single star/underscore)
    text = re.sub(r'\*(?!\*)(.+?)(?<!\*)\*', r'<i>\1</i>', text, flags=re.DOTALL)
    text = re.sub(r'_(?!_)(.+?)(?<!_)_',    r'<i>\1</i>', text, flags=re.DOTALL)
    return text


def _sanitize_telegram_html(text: str) -> str:
    """Close any unclosed Telegram HTML tags (<b>, <i>) to prevent parse errors."""
    allowed = ("b", "i")
    stack: list[str] = []
    for m in re.finditer(r'<(/?)(\w+)[^>]*>', text):
        closing, tag = m.group(1), m.group(2).lower()
        if tag not in allowed:
            continue
        if closing:
            if stack and stack[-1] == tag:
                stack.pop()
        else:
            stack.append(tag)
    # Close remaining open tags in reverse order
    for tag in reversed(stack):
        text += f"</{tag}>"
    return text


# Telegram caption limit minus buffer for the channel footer (\n\n@channel ~15 chars) and HTML tag overhead
_CAPTION_BODY_LIMIT = 900


def _trim_post_text(text: str, limit: int = _CAPTION_BODY_LIMIT) -> str:
    """
    Hard-trim generated post text so its total length (including HTML tags)
    stays within `limit` characters.  Trims at the last complete line that
    fits, then re-closes any open HTML tags.
    """
    if len(text) <= limit:
        return text
    # Try to trim at the last newline boundary that still fits
    cut = text[:limit]
    last_nl = cut.rfind("\n")
    if last_nl > limit // 2:
        cut = cut[:last_nl]
    # Re-sanitize to close any tags split by the cut
    return _sanitize_telegram_html(cut.rstrip())

# ---------------------------------------------------------------------------
# Default prompts below are deliberately topic-neutral ("news"). The actual
# niche-specific wording (UFC, …) MUST come from projects.json → ai.* — see
# config.REQUIRED_AI_PROMPTS. These defaults only keep the pipeline working
# when a project forgot to define a prompt.
# ---------------------------------------------------------------------------

SYSTEM_PROMPT = (
    "You are an expert news editor writing for a Telegram channel. "
    "Transform Russian news articles into punchy, engaging English Telegram posts."
)

# Per-language defaults for adapt_article(). Keys: system prompt, main user
# prompt builder(title, body), simplified retry prompt builder, and the stub
# returned when the LLM fails entirely.
_ADAPT_DEFAULTS: dict[str, dict] = {
    "en": {
        "system": SYSTEM_PROMPT,
        "user": lambda title, body: (
            "Transform the following Russian news article into an English Telegram post.\n"
            "IMPORTANT: Your entire response must be in English only.\n\n"
            "Post structure (follow this order):\n"
            "1. <b>Headline</b> — punchy, captures the news. You may add 1 emoji at the end of the headline.\n"
            "2. Lead — 1–2 lines: what happened and why it matters.\n"
            "3. Details as a bullet list with em-dashes (—): key facts, dates, people involved — only facts from the article.\n"
            "4. Reactions/context (if available): quotes, audience reaction, backstory.\n"
            "5. Conclusion — 1 line with takeaway or expectations.\n"
            "6. Blank line, then 5–8 hashtags separated by spaces.\n\n"
            "Rules:\n"
            "- Telegram HTML: <b>bold</b> for headline only, <i>italic</i> for one key detail\n"
            "- Maximum 750 characters total including tags (a footer will be appended, total must stay under 900)\n"
            "- No emojis except in the headline. Do not mention the source website.\n\n"
            f"Title: {title}\n\nBody:\n{body[:4000]}\n\n"
            "Write the Telegram post now:"
        ),
        "retry": lambda title, body: (
            f"Write a Telegram post in English about this news story.\n"
            f"Start with <b>headline in bold</b>, then 3–4 sentences about the news, then hashtags.\n\n"
            f"Title: {title}\n\nBody: {body[:2000]}\n\nPost:"
        ),
        "fallback": lambda title: f"{title}\n\n[AI processing failed. Please edit before publishing.]\n\n#news",
    },
    "ru": {
        "system": (
            "Ты опытный редактор новостей. Пишешь живые, увлекательные посты "
            "для русскоязычной аудитории. Только русский язык в ответе."
        ),
        "user": lambda title, body: (
            "Перепиши следующую новость как пост для русскоязычного Telegram-канала.\n"
            "ВАЖНО: Весь ответ должен быть исключительно на русском языке.\n\n"
            "Структура поста (строго в таком порядке):\n"
            "1. <b>Заголовок</b> — цепляющий, с сутью новости. Можно добавить 1 эмодзи в конец заголовка.\n"
            "2. Лид — 1–2 строки: что произошло и почему важно.\n"
            "3. Детали списком через тире (—): ключевые факты, даты, участники — только то что есть в статье.\n"
            "4. Реакции/контекст (если есть): цитаты, реакция аудитории, предыстория.\n"
            "5. Итог — 1 строка с ожиданиями или выводом.\n"
            "6. Пустая строка, затем 5–8 хэштегов через пробел.\n\n"
            "Правила:\n"
            "- Telegram HTML: <b>жирный</b> только для заголовка, <i>курсив</i> для одной ключевой детали\n"
            "- Максимум 750 символов включая теги (будет добавлен футер, итого не более 900)\n"
            "- Без упоминания источника\n\n"
            f"Заголовок: {title}\n\nТекст:\n{body[:4000]}\n\n"
            "Напиши Telegram-пост на русском:"
        ),
        "retry": lambda title, body: (
            f"Напиши Telegram-пост об этой новости на русском языке.\n"
            f"Начни с <b>заголовка</b>, затем 3–4 предложения о сути новости, затем хэштеги.\n\n"
            f"Заголовок: {title}\n\nТекст: {body[:2000]}\n\nПост:"
        ),
        "fallback": lambda title: f"<b>{title}</b>\n\n#новости",
    },
}


async def adapt_article(title: str, body: str, lang: str = "en", prompt=None) -> str:
    """
    Turn a Russian source article into a Telegram post.

    ``lang='en'`` translates + adapts into English, ``lang='ru'`` writes a
    Russian post. ``prompt`` — the project's prompt (projects.json →
    ai.post_text_en / ai.post_text_ru). Without it a topic-neutral "news"
    prompt is used. Falls back to a simplified prompt when the model returns
    only a headline, and to a stub post when the LLM fails entirely.
    """
    defaults = _ADAPT_DEFAULTS.get(lang, _ADAPT_DEFAULTS["en"])
    tag = lang.upper()
    _sys, _user = _prompt_parts(prompt)
    if _user:
        user_message = _render_prompt(_user, title=title, body=body[:4000])
    else:
        user_message = defaults["user"](title, body)

    messages = [
        {"role": "system", "content": (_sys or defaults["system"])},
        {"role": "user", "content": user_message},
    ]

    try:
        content = await _call_llm_chat(messages, num_predict=8000, timeout=300)
        post_text = _trim_post_text(_sanitize_telegram_html(_md_to_html(content)))
        # Validate: must have more than just a headline + hashtags (>100 chars body)
        body_only = re.sub(r'<[^>]+>', '', post_text).strip()
        body_only = re.sub(r'#\S+', '', body_only).strip()
        if not post_text or len(body_only) < 100:
            logger.warning("Gemma (%s) вернул только заголовок (%d симв.), повтор с упрощённым промптом",
                           tag, len(post_text))
            raise ValueError("too short")
        logger.info("Gemma (%s) адаптировал статью: '%s' (%d симв.)", tag, title[:60], len(post_text))
        return post_text
    except ValueError:
        # Retry with a simpler prompt that the model can't misinterpret
        try:
            content = await _call_llm_chat(
                [{"role": "user", "content": defaults["retry"](title, body)}],
                num_predict=8000, timeout=300,
            )
            post_text = _trim_post_text(_sanitize_telegram_html(_md_to_html(content)))
            if post_text:
                logger.info("Gemma (%s) retry OK: '%s' (%d симв.)", tag, title[:60], len(post_text))
                return post_text
        except Exception as exc2:
            logger.error("Gemma (%s) retry failed: %s", tag, exc2)
        return defaults["fallback"](title)


# Threads posts are capped at 500 chars (emoji counted as multi-byte) — stay
# safely under that so threads_publisher never has to hard-truncate mid-word.
_THREADS_TEXT_LIMIT = 450


async def adapt_post_for_threads(title: str, body: str, lang: str = "en", prompt=None) -> str:
    """
    Rewrite an already-adapted article post (Telegram HTML) into a short,
    native-feeling Threads text post.

    ``body`` may contain Telegram HTML/markdown — it is stripped before being
    sent to the LLM and the result is always plain text (no HTML/markdown,
    no "link in bio" footer — Threads posts are text-only here). ``prompt``
    is an optional per-project override (projects.json → ai.post_text_threads,
    a per-language ``{"en": {...}, "ru": {...}}`` mapping, same convention as
    ``video_script``).
    """
    plain_body = re.sub(r'<[^>]+>', '', body or "").strip()
    _sys, _user = _prompt_parts(prompt, lang=lang)

    if lang == "ru":
        default_system = (
            "Ты — автор постов для Threads (Meta). Пишешь коротко, живо, по-разговорному, "
            "без канцелярита и без HTML. Только русский язык."
        )
        default_user = (
            "Адаптируй следующую новость в короткий нативный пост для Threads.\n\n"
            "Правила:\n"
            "- Только простой текст, БЕЗ HTML и markdown\n"
            "- Разговорный, живой тон, зацепка в первой строке\n"
            "- Максимум 400 символов вместе с хэштегами\n"
            "- В конце 2–4 релевантных хэштега через пробел\n"
            "- Не упоминай источник, не пиши ссылок\n\n"
            f"Заголовок: {title}\n\nТекст:\n{plain_body[:3000]}\n\nПост для Threads:"
        )
    else:
        default_system = (
            "You are a copywriter for Threads (Meta). You write short, punchy, conversational "
            "posts — no corporate tone, no HTML."
        )
        default_user = (
            "Adapt the following news story into a short, native-feeling Threads post.\n\n"
            "Rules:\n"
            "- Plain text only, NO HTML or markdown\n"
            "- Conversational, punchy tone, hook in the first line\n"
            "- Maximum 400 characters including hashtags\n"
            "- End with 2-4 relevant hashtags separated by spaces\n"
            "- Do not mention the source website, do not include links\n\n"
            f"Title: {title}\n\nText:\n{plain_body[:3000]}\n\nThreads post:"
        )

    system_message = _sys or default_system
    user_message = _render_prompt(_user, title=title, body=plain_body[:3000]) if _user else default_user

    messages = [
        {"role": "system", "content": system_message},
        {"role": "user", "content": user_message},
    ]

    fallback = plain_body or title
    if len(fallback) > _THREADS_TEXT_LIMIT:
        fallback = fallback[:_THREADS_TEXT_LIMIT - 1].rstrip() + "…"

    try:
        raw = await _call_llm_chat(messages, num_predict=1000, timeout=180)
        text = re.sub(r'<[^>]+>', '', raw or "")
        text = re.sub(r'[*_`~]', '', text).strip()
        if not text or len(text) < 20:
            logger.warning("adapt_post_for_threads (%s) returned empty/too-short result, using fallback", lang)
            return fallback
        if len(text) > _THREADS_TEXT_LIMIT:
            text = text[:_THREADS_TEXT_LIMIT - 1].rstrip() + "…"
        logger.info("Threads post adapted (%s): '%s' (%d симв.)", lang, title[:60], len(text))
        return text
    except Exception as exc:
        logger.warning("adapt_post_for_threads (%s) failed, falling back to trimmed original: %s", lang, exc)
        return fallback


async def is_relevant(title: str, prompt=None) -> bool:
    """
    Ask the LLM whether a news headline is on-topic for the project.
    Returns True  ? process the article.
    Returns False ? skip it.
    Falls back to True (fail-open) if the LLM is unavailable.

    ``prompt`` ? the project's relevance config (projects.json ? ai.relevance):
    either a bare user-prompt string or an object
    ``{"enabled": bool, "system": str, "user": str, "keywords": [str, ?]}``.
    ``keywords`` is an optional list of lowercase substrings that mark a title
    as relevant without an LLM call. The code has no built-in topic of its
    own, so without a usable ``user`` prompt every title is accepted.

    When ``GEMINI_DECISION_ENABLED`` is on and the config has a ``decision``
    block (``{"instructions", "true_description", "false_description",
    "threshold"}``), the title is judged by the Decisions API instead of the
    chat prompt; any Decisions failure falls through to the prompt path.
    """
    title_lower = title.lower()
    keywords = prompt.get("keywords") if isinstance(prompt, dict) else None
    for kw in keywords or []:
        if isinstance(kw, str) and kw and kw.lower() in title_lower:
            logger.info("AI ?????? [+] (keyword '%s'): '%s'", kw.strip(), title[:70])
            return True

    decision_cfg = prompt.get("decision") if isinstance(prompt, dict) else None
    if isinstance(decision_cfg, dict) and decision_cfg.get("instructions") and decisions.enabled():
        try:
            p_yes = await decisions.yes_probability(
                f"Headline: {title}",
                decision_cfg["instructions"],
                true_description=decision_cfg.get("true_description", ""),
                false_description=decision_cfg.get("false_description", ""),
            )
            threshold = float(decision_cfg.get("threshold", settings.decisions.relevance_threshold))
            result = p_yes >= threshold
            logger.info("AI relevance (decisions) [%s] p=%.3f: '%s'", "+" if result else "-", p_yes, title[:70])
            return result
        except Exception as exc:  # noqa: BLE001 — fall back to the chat prompt
            logger.warning("Decisions relevance failed (%s), falling back to the LLM prompt: %s", exc, title[:70])

    _sys, _user = _prompt_parts(prompt)
    if not _user:
        logger.debug("AI ??????: ?????? relevance ?? ?????, ?????? ???????: '%s'", title[:70])
        return True
    user_message = _render_prompt(_user, title=title)
    _messages = [{"role": "user", "content": user_message}]
    if _sys:
        _messages.insert(0, {"role": "system", "content": _sys})
    try:
        answer = (await _call_llm_chat(
            _messages, num_predict=2000, timeout=120
        )).upper()
        result = "YES" in answer
        logger.info("AI ?????? [%s]: '%s'", "+" if result else "-", title[:70])
        return result
    except Exception as exc:
        logger.warning("AI ?????? ?????????? (%s), ????????? ??????: %s", exc, title[:70])
        return True  # fail-open: ?? ????????? ???? Gemini ??????????


async def _call_llm_chat(
    messages: list[dict],
    *,
    num_predict: int = 100,
    timeout: int = 60,
    model: str | None = None,
) -> str:
    """Send a chat request to Gemini and return the model's raw content string.
    Raises on network / HTTP errors so callers can handle them individually.

    ``num_predict`` maps to Gemini ``maxOutputTokens``. ``model`` defaults to
    ``GEMINI_TEXT_MODEL``; pass ``GEMINI_VIDEO_MODEL`` for the heavier
    reasoning-grade calls (e.g. video script generation).
    """
    payload = {
        "model": model or GEMINI_TEXT_MODEL,
        "messages": messages,
        "options": {"num_predict": num_predict},
    }
    data = await _gemini_chat(payload, timeout=timeout)
    return data["message"]["content"].strip()


_DEFAULT_SEARCH_QUERY_PROMPT = (
    "Given the following news headline, write a short YouTube search query (2-5 words) "
    "that would find relevant video footage for this story.\n\n"
    "RULES:\n"
    "1. Focus on the main subject of the headline (the person, team, event or product it is about).\n"
    "2. Drop journalist names, outlet names and filler words.\n"
    "3. Return ONLY the search query, nothing else — no punctuation, no explanation.\n\n"
    "Headline: {title}\n\n"
    "Search query:"
)


async def extract_search_query(article_title: str, prompt=None) -> str:
    """
    Build a YouTube search query from a headline using the project's prompt.

    ``prompt`` — the project's prompt (projects.json → ai.search_query). When
    absent, a topic-neutral default prompt is used.
    Returns the query string, or an empty string on failure.
    """
    _sys, _user = _prompt_parts(prompt)
    user_message = _render_prompt(_user or _DEFAULT_SEARCH_QUERY_PROMPT, title=article_title)
    _messages = [{"role": "user", "content": user_message}]
    if _sys:
        _messages.insert(0, {"role": "system", "content": _sys})
    try:
        query = (await _call_llm_chat(
            _messages, num_predict=2000, timeout=120
        )).strip('"\'')
        if query and len(query) <= 80:
            logger.info("AI search query: '%s' ← '%s'", query, article_title[:60])
            return query
    except Exception as exc:
        logger.warning("extract_search_query failed: %s", exc)
    return ""


async def extract_entity_queries(script: str, prompt=None) -> list[str]:
    """
    Extract multiple short YouTube search queries — one per distinct person or
    subject actually mentioned in the narration *script* — so B-roll footage
    can be fetched to match what's being said at each point, instead of a
    single query derived only from the headline.

    ``prompt`` — required per-project override (projects.json → ai.entity_queries).
    Requires a ``{script}`` token. When absent, this feature is a no-op
    (returns an empty list) — callers should gate on the project config being
    present before calling this at all.
    Returns a list of query strings (may be empty on failure/no override).
    """
    _sys, _user = _prompt_parts(prompt)
    if not _user:
        return []
    user_message = _render_prompt(_user, script=script)
    _messages = [{"role": "user", "content": user_message}]
    if _sys:
        _messages.insert(0, {"role": "system", "content": _sys})
    try:
        raw = (await _call_llm_chat(_messages, num_predict=2000, timeout=120)).strip()
        queries: list[str] = []
        m = re.search(r"\[.*\]", raw, re.S)
        if m:
            try:
                parsed = json.loads(m.group(0))
                queries = [str(q).strip() for q in parsed if str(q).strip()]
            except Exception:
                queries = []
        if not queries:
            # Fallback: one query per non-empty line.
            queries = [ln.strip(" -•\t\"'") for ln in raw.splitlines() if ln.strip()]
        queries = [q for q in queries if q and len(q) <= 80][:4]
        if queries:
            logger.info("AI entity queries: %s", queries)
        return queries
    except Exception as exc:
        logger.warning("extract_entity_queries failed: %s", exc)
        return []


async def pick_video_segment(
    query: str, transcript_lines: list[str], duration: float,
    min_len: float = 6.0, max_len: float = 12.0,
) -> tuple[float, float] | None:
    """
    Given a timestamped YouTube auto-caption transcript and a topic/subject
    we need B-roll footage for, ask the LLM to pick the single best-matching
    segment — so only that portion needs to be downloaded, instead of the
    whole video.

    ``transcript_lines`` — list of "MM:SS text" strings (parsed captions,
    ordered by time). ``duration`` — total video duration in seconds.
    Returns (start_seconds, end_seconds), clamped to the video length and a
    sane segment length, or None on failure / no usable transcript.
    """
    if not transcript_lines or duration <= 0:
        return None
    transcript = "\n".join(transcript_lines[:500])
    user_message = (
        "You are given the auto-generated transcript of a YouTube video "
        "(timestamps in MM:SS), and a topic/subject we need short B-roll "
        "footage for.\n\n"
        f"Topic/subject: {query}\n"
        f"Video duration: {duration:.0f} seconds\n\n"
        f"Transcript:\n{transcript}\n\n"
        f"Find the single best {min_len:.0f}-{max_len:.0f} second segment of "
        "this video that best shows or discusses the topic above. Respond "
        'with ONLY a JSON object {"start": <seconds>, "end": <seconds>} — '
        "numbers only, no explanation."
    )
    try:
        raw = (await _call_llm_chat(
            [{"role": "user", "content": user_message}], num_predict=200, timeout=90
        )).strip()
        m = re.search(r"\{.*\}", raw, re.S)
        if not m:
            return None
        data = json.loads(m.group(0))
        start = float(data.get("start"))
        end = float(data.get("end"))
        if end <= start:
            return None
        start = max(0.0, min(start, max(0.0, duration - 1)))
        end = min(end, duration)
        if end - start < 5:
            return None
        if end - start > max_len + 10:
            end = start + max_len
        logger.info("AI picked video segment %.1f-%.1fs for '%s'", start, end, query)
        return (start, end)
    except Exception as exc:
        logger.warning("pick_video_segment failed: %s", exc)
        return None


async def translate_title_to_english(article_title: str) -> str:
    """
    Translate a Russian (or mixed) article headline to a concise English YouTube title.
    Returns the English title, or an empty string on failure (never returns Cyrillic).
    """
    system_content = (
        "You are a YouTube title translator. You ONLY write in ENGLISH. "
        "Never use Cyrillic. Never respond in Russian. Latin letters only."
    )
    user_message = (
        "Translate the following news headline into English. "
        "Keep it concise (max 80 characters), catchy, and suitable as a YouTube video title. "
        "IMPORTANT: Your answer must be in English only. Use Latin letters only. Never use Cyrillic. "
        "Return ONLY the translated title, nothing else.\n\n"
        f"Headline: {article_title}\n\n"
        "English title:"
    )
    try:
        translated = (await _call_llm_chat(
            [{"role": "system", "content": system_content},
             {"role": "user", "content": user_message}], num_predict=2000, timeout=120
        )).strip('"\'')
        if translated and len(translated) <= 100 and not re.search(r'[а-яёА-ЯЁ]', translated):
            logger.info("Translated title: '%s' ← '%s'", translated, article_title[:60])
            return translated
        if translated:
            logger.warning("translate_title_to_english returned Cyrillic, discarding: '%s'", translated[:60])
    except Exception as exc:
        logger.warning("translate_title_to_english failed: %s", exc)
    return ""


async def generate_thumbnail_hook(article_title: str, lang: str = "ru", prompt=None) -> str:
    """
    Generate a short, punchy, clickable thumbnail caption (2–3 words, ALL CAPS).
    lang: "ru" → Russian output, "en" → English output.
    Falls back to the original title on failure.

    ``prompt`` — the project's prompt (projects.json → ai.thumbnail_hook),
    may be per-language (``{"en": {...}, "ru": {...}}``). Without it a
    topic-neutral default is used.
    """
    _sys, _user = _prompt_parts(prompt, lang=lang)
    if lang == "en":
        system_content = "You are a thumbnail copywriter. You ONLY write in ENGLISH. Never use Cyrillic."
        lang_instruction = "Write in ENGLISH only. Use Latin letters only. Never use Cyrillic or Russian."
    else:
        system_content = "Ты копирайтер для thumbnail. Пишешь ТОЛЬКО на русском языке кириллицей."
        lang_instruction = "Пиши ТОЛЬКО на русском. Используй только кириллицу."

    if _user:
        system_content = _sys or system_content
        user_message = _render_prompt(_user, title=article_title)
    else:
        user_message = (
            "You are writing text for a news video thumbnail.\n"
            "Create a SHORT, PUNCHY caption (2–3 words) that creates curiosity or urgency "
            "and fits the topic of the news headline below.\n"
            "Rules:\n"
            "- Maximum 3 words\n"
            f"- {lang_instruction}\n"
            "- No punctuation except ! or ?\n"
            "- Write in normal case (the system will uppercase it automatically)\n"
            "- Return ONLY the caption text, nothing else\n\n"
            f"Headline: {article_title}\n\n"
            "Caption:"
        )
    try:
        hook = (await _call_llm_chat(
            [{"role": "system", "content": system_content},
             {"role": "user", "content": user_message}],
            num_predict=2000, timeout=120
        )).strip('"\'').upper()
        # Validate: for EN reject if result contains Cyrillic; for RU reject if only Latin
        if lang == "en" and re.search(r'[а-яёА-ЯЁ]', hook):
            logger.warning("Thumbnail hook for EN contained Cyrillic ('%s'), retrying…", hook)
            raise ValueError("cyrillic in en hook")
        if hook and len(hook) <= 60 and "\n" not in hook:
            logger.info("Thumbnail hook: '%s' ← '%s'", hook, article_title[:60])
            return hook
    except ValueError:
        # Retry with even more explicit prompt
        try:
            simple = f"Write a 2-word English news thumbnail caption for: {article_title}. English only, no Russian:"
            hook = (await _call_llm_chat(
                [{"role": "system", "content": "Reply in English only."},
                 {"role": "user", "content": simple}],
                num_predict=2000, timeout=120
            )).strip('"\'').upper()
            if hook and not re.search(r'[а-яёА-ЯЁ]', hook) and len(hook) <= 60:
                return hook
        except Exception:
            pass
    except Exception as exc:
        logger.warning("generate_thumbnail_hook failed: %s", exc)
    # For EN: never fall back to a Russian (Cyrillic) title — return empty string instead.
    if lang == "en" and re.search(r'[а-яёА-ЯЁ]', article_title):
        logger.warning("generate_thumbnail_hook EN: all attempts failed, refusing to return Russian title")
        return ""
    return article_title


# Cliché openers that should never start a narration script (RU + EN).
# Matches the opening sentence/clause and removes it so the script starts
# with the next sentence instead.
_CLICHE_OPENER_RE = re.compile(
    r"^\s*(?:"
    r"забудьте(?:\s+обо?)?[^.!?…]*[.!?…]+"                       # «Забудьте всё, что вы знали…»
    r"|forget\s+(?:about\s+)?(?:everything|all)[^.!?…]*[.!?…]+"   # «Forget everything you knew…»
    r")\s*",
    re.IGNORECASE,
)


def _strip_cliche_opener(script: str) -> str:
    """Remove a tired clichéd opening sentence from a narration script.

    If, after removal, nothing meaningful remains, the original script is
    returned unchanged so we never produce an empty narration.
    """
    if not script:
        return script
    stripped = _CLICHE_OPENER_RE.sub("", script, count=1).lstrip()
    if stripped and len(stripped.split()) >= 10:
        if stripped != script:
            logger.info("Removed clichéd opener from narration script")
        return stripped
    return script


# Per-language default prompts for generate_video_script(): system prompt +
# user-prompt builder(article_title, clean_text). Projects override these via
# projects.json -> ai.video_script.{en,ru}.
_SCRIPT_DEFAULTS: dict[str, dict] = {
    "ru": {
        "system": (
        "Ты — сценарист вирусных YouTube Shorts в новостной нише."
        "Твоя задача: создавать сверхдинамичные сценарии Shorts с высоким удержанием внимания."
        "Без сленга, мата и фамильярности."
        ),
        "user": lambda article_title, clean_text: (
        "Напиши ультракороткий сценарий озвучки для новости (формат Shorts/Reels) "
        "по методу «лестницы интереса» — 5 блоков, где вопросы НЕ произносятся вслух, а сами "
        "возникают в голове зрителя из-за того, как подана информация (недосказанность, интригующая деталь, обрыв мысли).\n\n"
        "СТРУКТУРА (строго 5 блоков, идут один за другим БЕЗ заголовков/нумерации и БЕЗ единого вопросительного знака в тексте):\n"
        "- Блок 1: УТВЕРЖДЕНИЕ-крючок по сути новости, которое само по себе рождает у зрителя вопрос «а что дальше?/почему?/как это возможно?» — но формулируется как факт или интригующая деталь, а не как вопрос\n"
        "- Блок 2: закрывает вопрос, возникший после блока 1 (1 факт из новости), и сразу подаёт новую деталь, которая рождает следующий невысказанный вопрос\n"
        "- Блок 3: закрывает вопрос из блока 2 (следующий факт) и подаёт деталь, рождающую ещё более острый невысказанный вопрос\n"
        "- Блок 4: закрывает вопрос из блока 3 (следующий факт) и подаёт деталь, рождающую самый острый невысказанный вопрос\n"
        "- Блок 5: закрывает последний вопрос финальным фактом-выводом — завершённое утверждение, ставит точку в истории\n\n"
        "СТРОГИЕ ПРАВИЛА:\n"
        "- Язык: ТОЛЬКО русский\n"
        "- Длина: СТРОГО 45–60 слов на весь сценарий (18–25 секунд речи) — НЕЛЬЗЯ БОЛЬШЕ\n"
        "- Только чистый текст — БЕЗ хэштегов, HTML, эмодзи, markdown, без пометок «Блок N»\n"
        "- ЗАПРЕЩЕНО использовать вопросительные знаки и прямые вопросительные конструкции («что если…», «а вы знали…», «почему…?») — только повествовательные утверждения, которые сами намекают на вопрос\n"
        "- каждый факт должен быть основан ТОЛЬКО на тексте новости\n"
        "- никакой воды, каждая фраза двигает историю вперёд и оставляет недосказанность до следующей фразы\n"
        "- Текст будет зачитан голосовым AI — пиши чёткими литературными предложениями\n"
        "- стиль эмоциональный, как у топовых новостных Shorts каналов\n"
        "- Блок 5 должен быть завершённым утвердительным предложением — НЕ обрывать на предлоге или союзе\n"
        "- ЗАПРЕЩЕНО: мат, сленг, грубые выражения, фамильярное обращение\n"
        "- ЗАПРЕЩЕНО начинать с избитых клише, особенно "
        "«Забудьте всё, что вы знали…», «Забудьте о…», «Представьте…». "
        "Крючок в блоке 1 должен быть оригинальным и конкретным по сути новости\n\n"
        f"Заголовок: {article_title}\n\n"
        f"Текст поста:\n{clean_text[:1800]}\n\n"
        "Напиши сценарий из 5 блоков подряд, слитным текстом, без вопросительных знаков (СТРОГО 45–60 слов):"
        ),
    },
    "en": {
        "system": (
        "You are a scriptwriter for viral YouTube Shorts in the news niche. "
        "Your task: create ultra-dynamic Shorts scripts with high viewer retention. "
        "No slang, no profanity, no familiar tone."
        ),
        "user": lambda article_title, clean_text: (
        "Write an ultra-short narration script for a news piece (Shorts/Reels format) "
        "using the 'curiosity ladder' method — 5 blocks where questions are NEVER spoken out loud, "
        "but arise naturally in the viewer's mind because of how the information is withheld or teased.\n\n"
        "STRUCTURE (strictly 5 blocks, run one after another, NO labels/numbering and NOT A SINGLE question mark in the text):\n"
        "- Block 1: a HOOK STATEMENT about the news that naturally makes the viewer wonder 'what happens next / why / how' — phrased as a fact or intriguing detail, never as a question\n"
        "- Block 2: resolves the implicit question from block 1 (1 fact from the article), then immediately drops a new detail that plants the next unspoken question\n"
        "- Block 3: resolves the implicit question from block 2 (next fact), then plants an even sharper unspoken question\n"
        "- Block 4: resolves the implicit question from block 3 (next fact), then plants the sharpest unspoken question\n"
        "- Block 5: resolves the final implicit question with a closing fact — a complete statement that ends the story\n\n"
        "STRICT RULES:\n"
        "- Language: ENGLISH ONLY\n"
        "- Length: STRICTLY 45–60 words for the whole script (18–25 seconds of speech) — DO NOT EXCEED\n"
        "- Plain text only — NO hashtags, HTML, emojis, markdown, no 'Block N' labels\n"
        "- FORBIDDEN to use question marks or direct question phrasing ('what if...', 'did you know...', 'why...?') — only declarative statements that imply the question\n"
        "- every fact must be based ONLY on the article text\n"
        "- no filler, every phrase must move the story forward and leave something unsaid until the next phrase\n"
        "- The text will be read aloud by a voice AI — write clean, literary sentences\n"
        "- Emotional style, like top news Shorts channels\n"
        "- Block 5 must be a COMPLETE declarative sentence — NEVER cut off on a preposition or conjunction\n"
        "- FORBIDDEN: profanity, slang, rude expressions, familiar tone\n"
        "- FORBIDDEN to open with tired clichés, especially "
        "'Forget everything you knew...', 'Forget about...', 'Imagine...'. "
        "The hook in block 1 must be original and specific to the news itself\n\n"
        f"Article title: {article_title}\n\n"
        f"Post content:\n{clean_text[:1800]}\n\n"
        "Write the 5-block script as one continuous flow of text, with no question marks (STRICTLY 45–60 words):"
        ),
    },
}


async def generate_video_script(post_text: str, article_title: str, lang: str = "en", prompt=None) -> str:
    """
    Generate a spoken narration script for TikTok/Reels/Shorts.
    lang='en' → English script; lang='ru' → Russian script.
    Target: 45–60 words (~18–25 seconds spoken at natural pace).
    Analytics show videos ≤22s average 84.8% retention vs 56.9% for ≥29s.

    ``prompt`` — the project's prompt (projects.json → ai.video_script),
    may be per-language (``{"en": {...}, "ru": {...}}``). Without it a
    topic-neutral default is used.
    """
    # Strip HTML, URLs, markdown and emoji from input text
    clean_text = re.sub(r"<[^>]+>", "", post_text)
    clean_text = re.sub(r"https?://\S+", "", clean_text)
    clean_text = re.sub(r"[*_`#]", "", clean_text)
    clean_text = re.sub(r"[\U0001F300-\U0001FAFF\U00002600-\U000027BF\U0000FE00-\U0000FEFF]", "", clean_text)
    clean_text = re.sub(r"\s{2,}", " ", clean_text).strip()

    _sys_ovr, _user_ovr = _prompt_parts(prompt, lang=lang)
    defaults = _SCRIPT_DEFAULTS.get(lang, _SCRIPT_DEFAULTS["en"])
    system_content = defaults["system"]
    user_message = defaults["user"](article_title, clean_text)

    # Per-project override (projects.json) takes precedence over the defaults.
    if _user_ovr:
        user_message = _render_prompt(_user_ovr, title=article_title, post_text=clean_text[:1800])
    if _sys_ovr:
        system_content = _sys_ovr

    messages = [
        {"role": "system", "content": system_content},
        {"role": "user", "content": user_message},
    ]
    try:
        script = await _call_llm_chat(
            messages,
            num_predict=8000,
            timeout=300,
            model=GEMINI_VIDEO_MODEL,
        )
        # --- Extract answer from thinking / reasoning blocks ---
        # Strategy: prefer content AFTER the closing thinking tag; fall back to
        # content INSIDE the block (gemma4 sometimes puts the answer there when
        # thinking suppression is incomplete).

        # Gemma 4 native format: <|channel>thought\n[reasoning]<channel|>[answer]
        _g4 = re.search(r"<\|channel>thought\n(.*?)<channel\|>(.*)", script, flags=re.DOTALL)
        if _g4:
            after = _g4.group(2).strip()
            inside = _g4.group(1).strip()
            script = after if len(after.split()) >= 5 else inside
            logger.debug("Gemma4 channel block: after=%d words, inside=%d words → used %s",
                         len(after.split()), len(inside.split()), "after" if after else "inside")

        # Standard <think>…</think> (qwen3, deepseek-r1, gemma4 via Gemini API)
        _th = re.search(r"<think>(.*?)</think>(.*)", script, flags=re.DOTALL | re.IGNORECASE)
        if _th:
            after = _th.group(2).strip()
            inside = _th.group(1).strip()
            script = after if len(after.split()) >= 5 else inside
            logger.debug("think block: after=%d words, inside=%d words → used %s",
                         len(after.split()), len(inside.split()), "after" if after else "inside")
        elif "</think>" in script.lower():
            # Closing tag without opening — drop prefix up to last </think>
            script = re.split(r"</think>", script, maxsplit=1, flags=re.IGNORECASE)[-1].strip()

        # Remove only known safe HTML tags; avoid stripping partial words that
        # happen to contain angle brackets (e.g. "mechan<ics>" → "mechan").
        script = re.sub(r"<(?:br|p|div|span|b|i|em|strong|ul|li|ol|h[1-6])[^>]*/?>", "", script, flags=re.IGNORECASE)
        script = re.sub(r"[*_`#]", "", script)
        script = script.strip()
        # Strip the overused "Forget everything you knew…" clichéd opener if the
        # model used it anyway, despite the prompt forbidding it.
        script = _strip_cliche_opener(script)
        word_count = len(script.split())
        logger.info("%s video script generated: %d words", lang.upper(), word_count)
        if word_count > 90:
            # Trim to first 75 words to stay within target duration
            script = " ".join(script.split()[:75])
            logger.info("Script trimmed to 75 words for retention target")
            word_count = 75
        # Drop a trailing incomplete sentence (model often gets cut mid-word
        # when it exceeds num_predict). Trim back to the last sentence-ending
        # punctuation if the script doesn't already end on one.
        _sentence_end = '.!?…»"\')'
        if script and script[-1] not in _sentence_end:
            last_idx = max(script.rfind(c) for c in '.!?…')
            if last_idx > 0:
                trimmed = script[: last_idx + 1].rstrip()
                trimmed_words = len(trimmed.split())
                logger.info(
                    "%s script: dropped incomplete trailing sentence (%d → %d words)",
                    lang.upper(), word_count, trimmed_words,
                )
                script = trimmed

        # Also catch "complete-looking" but unfinished cliffhangers — the model
        # sometimes ends on a short trailing clause like "This is why..." or
        # "Because..." whose LAST char *is* a period/ellipsis (so the check
        # above doesn't fire) but which never delivers the payoff it promises.
        # Heuristic: strip the trailing ellipsis itself, then look at the
        # sentence before it — if what remains after that sentence is short
        # (≤8 words), it's a dangling cliffhanger — drop it and fall back to
        # the previous (already complete) sentence.
        if re.search(r"\.{2,}\s*$", script):
            core = re.sub(r"\.{2,}\s*$", "", script).rstrip()
            prior_ends = [core.rfind(c) for c in ".!?"]
            prior_end = max((i for i in prior_ends if i >= 0), default=-1)
            tail = core[prior_end + 1:].strip() if prior_end >= 0 else core
            if prior_end >= 0 and len(tail.split()) <= 8:
                trimmed = core[: prior_end + 1].rstrip()
                if len(trimmed.split()) >= 5:
                    logger.info(
                        "%s script: dropped dangling ellipsis cliffhanger ('%s') — %d → %d words",
                        lang.upper(), tail[:40], word_count, len(trimmed.split()),
                    )
                    script = trimmed
        return script
    except Exception as exc:
        logger.error("Error generating %s video script: %s", lang.upper(), exc)
        return clean_text[:280].strip()


_INFOGRAPHIC_SYSTEM = (
    "You design short on-screen infographic cards for a vertical news video. "
    "You only use facts that literally appear in the provided texts — never invent, "
    "estimate or recall facts. Reply with a JSON array only."
)

_INFOGRAPHIC_USER = """Narration script (what the narrator says, in order):
{script}

Source article text:
{article}

Pick up to {max_items} moments where a card would help the viewer, and only if the texts contain concrete data for it. Choose the type that best fits the news.
Card types and their fields:
- "profile": one person or team. Fields: "name" (max 28 chars), "facts" = list of 2-4 objects {{"label": max 14 chars, "value": max 16 chars}} (record, rank, country, title, age ... only what the texts state).
- "stat": one key number. Fields: "value" (digits as written in the texts, e.g. "$300,000", "5", "12-0"), "label" (max 50 chars, what the number means).
- "quote": a direct quote. Fields: "text" (the words copied exactly from the texts, max 140 chars), "author" (max 28 chars).
- "list": ranking, schedule or several items. Fields: "title" (max 30 chars), "items" = 3-5 strings (max 36 chars each).
- "event": an announced event or fight night. Fields: "title" (event name, max 30 chars), "date" (max 24 chars, e.g. "28 марта 2027"), "place" (city / arena, max 34 chars). Needs "title" and at least one of "date" / "place".
- "result": the outcome of a fight. Fields: "winner" (max 28 chars), optional "loser" (max 28), "method" (max 24 chars, e.g. "Нокаут", "Сабмишен", "Решение судей"), optional "round" (max 14 chars, e.g. "2 раунд"), optional "time" (m:ss only, e.g. "0:58" ? omit if the texts give no exact time). Only what the texts state.
- "change": something that went from one value to another (ranking, title holder, weight class, date). Use it only when the texts state BOTH the old and the new value (e.g. "? 4" ? "? 2"); never invent the old one. Fields: "subject" (max 28 chars), optional "label" (max 50 chars, what changed), "before" (max 18 chars), "after" (max 18 chars).
- "bars": 2-3 comparable numbers in the SAME unit. Fields: "title" (max 30 chars), "items" = 2-3 objects {{"label": max 22 chars, "value": max 12 chars, number with its unit as in the texts}}.
- "badge": a status pill over the footage (does not replace it; does not count toward the limit). Fields: "status" = one of "official" (officially announced / confirmed), "rumor" (rumour, unconfirmed, "might"), "insider" (insider / reported by sources). It is free: add one whenever the news is clearly official ("officially announced / confirmed"), a rumour ("may / might / reportedly") or from insiders.
Every card also has "anchor": 1-3 consecutive words copied EXACTLY from the narration script, at the point where the narrator starts speaking about the card's subject.
Write all card text in {language}. Copy names, numbers and quotes exactly as they appear in the texts (keep the same spelling). Write numbers as digits. Use each type at most once.
If no card is clearly supported by the texts, return [].
Return ONLY a JSON array like [{{"type": "stat", "anchor": "...", "value": "...", "label": "..."}}]."""


async def generate_infographics(script: str, article_text: str, lang: str = "en", max_items: int = 2) -> list[dict]:
    """
    Ask the LLM for infographic cards (profile / stat / quote / list / event / result / change / bars / badge) supported by
    the narration script and article text. Returns raw dicts (unvalidated — see
    ``video.infographics.validate``); an empty list on any failure.
    """
    language = "Russian" if lang == "ru" else "English"
    user = _INFOGRAPHIC_USER.format(
        script=script.strip(), article=article_text.strip()[:3000],
        max_items=max_items, language=language,
    )
    try:
        raw = await _call_llm_chat(
            [{"role": "system", "content": _INFOGRAPHIC_SYSTEM},
             {"role": "user", "content": user}],
            num_predict=3000, timeout=120,
        )
        m = re.search(r"\[.*\]", raw, re.S)
        parsed = json.loads(m.group(0)) if m else []
        return [d for d in parsed if isinstance(d, dict)]
    except Exception as exc:
        logger.warning("generate_infographics failed: %s", exc)
        return []
