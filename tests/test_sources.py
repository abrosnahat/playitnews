import asyncio
from datetime import datetime, timedelta, timezone

import sources

_NOW = datetime.now(timezone.utc)


def _msg(post_id, text_html, *, age_h=1, photo=None, video=None, fwd=False):
    dt = (_NOW - timedelta(hours=age_h)).isoformat()
    media = ""
    if photo:
        media += f'<a class="tgme_widget_message_photo_wrap" style="width:800px;background-image:url(\'{photo}\')"></a>'
    if video:
        media += f'<video class="tgme_widget_message_video js-message_video" src="{video}"></video>'
    fwd_html = '<div class="tgme_widget_message_forwarded_from">x</div>' if fwd else ""
    return (
        f'<div class="tgme_widget_message" data-post="chan/{post_id}">{fwd_html}{media}'
        f'<div class="tgme_widget_message_text">{text_html}</div>'
        f'<span class="tgme_widget_message_date"><time datetime="{dt}"></time></span></div>'
    )


_EMOJI = '<i class="emoji"><b>🧨</b></i>'
_FOOTER = '<br/><br/><i class="emoji"><b>🦘</b></i><b>Roobet</b> — играй<br/>Промокоды'

_PAGE = "".join([
    _msg(1, f"{_EMOJI}<b>Старый пост про бой чемпионов октагона</b>{_FOOTER}", age_h=200),
    _msg(2, f"{_EMOJI}<b>Новость про бой чемпионов октагона:</b><br/><br/><i>«цитата»</i>{_FOOTER}",
         photo="https://cdn.example/p.jpg", video="https://cdn.example/v.mp4?t=1"),
    _msg(3, f"Реклама магазина одежды и брендов https://t.me/+abc{_FOOTER}"),
    _msg(4, "коротко"),
    _msg(5, f"{_EMOJI}Репост чужой новости про бой чемпионов", fwd=True),
])


def _source():
    return sources.TelegramChannelSource(
        "@chan", cut_markers=["roobet"], skip_markers=["t.me/+"], min_chars=20, max_age_hours=48,
    )


def _patch_fetch(monkeypatch):
    urls = []

    async def fake_fetch(session, url):
        urls.append(url)
        return _PAGE

    monkeypatch.setattr(sources, "fetch", fake_fetch)
    return urls


def test_listing_filters_and_titles(monkeypatch):
    _patch_fetch(monkeypatch)
    links = asyncio.run(_source().get_latest_links(None))
    assert links == [{
        "url": "https://t.me/chan/2",
        "title": "Новость про бой чемпионов октагона:",
    }]


def test_require_markers_whitelist(monkeypatch):
    _patch_fetch(monkeypatch)
    src = sources.TelegramChannelSource("chan", require_markers=["Промокоды"], min_chars=20, max_age_hours=48)
    assert [l["url"] for l in asyncio.run(src.get_latest_links(None))] == [
        "https://t.me/chan/3", "https://t.me/chan/2",
    ]
    src = sources.TelegramChannelSource("chan", require_markers=["нет такого"], min_chars=20)
    assert asyncio.run(src.get_latest_links(None)) == []


def test_scrape_cuts_footer_and_collects_media(monkeypatch):
    urls = _patch_fetch(monkeypatch)
    art = asyncio.run(_source().scrape_article(None, "https://t.me/chan/2"))
    assert urls == ["https://t.me/s/chan?before=3"]
    assert "Roobet" not in art.text and "🧨" not in art.text
    assert art.text.endswith("«цитата»")
    assert art.image_urls == ["https://cdn.example/p.jpg"]
    assert art.pg_embeds == [{"type": "direct", "id": "https://cdn.example/v.mp4?t=1"}]


def test_get_source_variants():
    assert isinstance(sources.get_source("fighttime"), sources.FightTimeSource)
    assert isinstance(sources.get_source("telegram:chan"), sources.TelegramChannelSource)
    multi = sources.get_source(["fighttime", {"type": "telegram", "channel": "chan"}])
    assert isinstance(multi, sources.MultiSource) and len(multi.sources) == 2


def test_multi_source_dispatch_and_error_isolation():
    class Bad:
        async def get_latest_links(self, session):
            raise RuntimeError("boom")

    class Good:
        async def get_latest_links(self, session):
            return [{"url": "https://t.me/chan/9", "title": "t"}]

        def handles(self, url):
            return url.startswith("https://t.me/chan/")

        async def scrape_article(self, session, url):
            return "scraped"

    multi = sources.MultiSource([Bad(), Good()])
    assert asyncio.run(multi.get_latest_links(None)) == [{"url": "https://t.me/chan/9", "title": "t"}]
    assert asyncio.run(multi.scrape_article(None, "https://t.me/chan/9")) == "scraped"
