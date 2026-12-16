"""Smoke tests for the video/ package split: every module imports and the
pure helpers behave the same as in the old monolith."""
import importlib

import pytest

MODULES = [
    "video", "video.common", "video.subtitles", "video.assemble", "video.pipeline", "video.hf_montage",
    "video.tts.gemini", "video.tts.timing", "video.tts.translit", "video.tts.synth",
    "video.clips.youtube", "video.clips.vision", "video.clips.fetch",
    "video.clips.scoring", "video.clips.footage",
]


@pytest.mark.parametrize("name", MODULES)
def test_module_imports(name):
    importlib.import_module(name)


def test_public_api_reexports():
    import video
    for attr in ("create_short_video", "fetch_footage_clips", "download_full_yt_video",
                 "synthesize_gemini_tts_standalone", "GEMINI_VOICE_NAMES", "HOOK_CARD_SEC"):
        assert hasattr(video, attr), attr


def test_vtt_parsing(tmp_path):
    from video.subtitles import _parse_vtt_cues, _vtt_ts_to_sec
    assert _vtt_ts_to_sec("00:01:02.500") == pytest.approx(62.5)
    assert _vtt_ts_to_sec("01:02,250") == pytest.approx(62.25)
    vtt = tmp_path / "a.vtt"
    vtt.write_text("WEBVTT\n\n00:00:00.000 --> 00:00:01.000\nHello\n\n00:00:01.000 --> 00:00:02.500\nworld\n",
                   encoding="utf-8")
    cues = _parse_vtt_cues(str(vtt))
    assert [(round(s, 2), round(e, 2), t) for s, e, t in cues] == [(0.0, 1.0, "Hello"), (1.0, 2.5, "world")]


def test_ru_transliteration_replaces_known_brands():
    from video.tts.translit import _RU_BRAND_MAP, _transliterate_for_ru_tts
    latin, cyr = _RU_BRAND_MAP[0]
    out = _transliterate_for_ru_tts(f"Смотри {latin} сегодня")
    assert cyr in out and latin not in out
    assert _transliterate_for_ru_tts("без брендов") == "без брендов"


def test_best_window_start_prefers_high_motion():
    from video.clips.scoring import _best_window_start
    scores = [(t * 0.5, 0.01 if t < 10 else 0.2) for t in range(40)]   # motion starts at 5 s
    starts = _best_window_start(scores, lo=0.0, hi=18.0, clip_dur=2.0, top_n=1)
    assert starts and starts[0][0] >= 4.5


def test_encoder_args_shape():
    from video.common import _video_encoder_args
    args = _video_encoder_args()
    assert args[0] == "-c:v" and len(args) > 2


def test_hyperframes_project_is_generated(tmp_path):
    from video import hf_montage
    footage = tmp_path / "raw.mp4"
    footage.write_bytes(b"x")
    cues = [(0.0, 0.4, "Hi <b>"), (0.4, 0.9, "there"), (30.0, 31.0, "late")]
    proj = tmp_path / "proj"
    hf_montage.write_project(str(proj), str(footage), [3.0], cues, 5.0, "UFC NEWS", "Big </script> hook")
    page = (proj / "index.html").read_text(encoding="utf-8")
    assert (proj / "media" / "footage.mp4").exists() and (proj / "gsap.min.js").exists()
    assert 'data-duration="5.000"' in page
    assert "Hi &lt;b&gt;" in page and "<span>late</span>" not in page   # escaped; cues past the end dropped
    assert 'id="hook"' in page and "Big &lt;/script&gt; hook" in page
    assert '<span class="b1">UFC</span><span class="b2">NEWS</span>' in page
    assert "{{" not in page                                          # every placeholder filled


def test_brand_falls_back_to_project_title(monkeypatch):
    import config
    from video import hf_montage
    monkeypatch.setitem(config.PROJECTS, "t", {"title": "Some News", "video": {}})
    assert hf_montage.brand_for({"project": "t"}) == "SOME NEWS"
    monkeypatch.setitem(config.PROJECTS, "t", {"title": "Some News", "video": {"brand": "Xx Yy"}})
    assert hf_montage.brand_for({"project": "t"}) == "XX YY"


# ── infographic cards ────────────────────────────────────────────────────────

_SRC = ("Усман Нурмагомедов заявил: «Я всю жизнь такой». UFC введет бонус 300 000 долларов "
        "за бой года. Махачев и Топурия встретятся на UFC 335, рекорд Махачева 27-1.")
_CUES = [(i * 0.4, i * 0.4 + 0.4, w) for i, w in enumerate(
    "Махачев встретится с Топурией а бонус за бой года составит 300 000 долларов".split() * 2)]


def _validate(cards, **kw):
    from video.infographics import validate
    return validate(cards, _SRC, _CUES, kw.get("dur", 20.0), kw.get("hook", 0.0), kw.get("max_items", 2))


def test_infographic_keeps_supported_cards_and_times_them():
    cards = _validate([
        {"type": "stat", "anchor": "300 000", "value": "300 000 $", "label": "бонус"},
        {"type": "profile", "anchor": "Махачев", "name": "Махачев",
         "facts": [{"label": "Рекорд", "value": "27-1"}, {"label": "Бой", "value": "UFC 335"}]},
    ])
    assert [c["type"] for c in cards] == ["profile", "stat"]          # ordered by narration time
    assert cards[0]["start"] == 0.0 and cards[1]["start"] > cards[0]["start"] + cards[0]["duration"]


@pytest.mark.parametrize("card", [
    {"type": "stat", "anchor": "300", "value": "500 000", "label": "бонус"},            # number not in text
    {"type": "profile", "anchor": "Махачев", "name": "Чимаев",                            # unknown name
     "facts": [{"label": "Рекорд", "value": "27-1"}, {"label": "Бой", "value": "UFC 335"}]},
    {"type": "profile", "anchor": "Махачев", "name": "Махачев",                           # invented record
     "facts": [{"label": "Рекорд", "value": "30-0"}, {"label": "Бой", "value": "UFC 335"}]},
    {"type": "quote", "anchor": "Махачев", "text": "Я всю жизнь другой", "author": "Усман Нурмагомедов"},
    {"type": "stat", "anchor": "нет такого слова", "value": "300 000", "label": "ничего общего"},   # nothing spoken
    {"type": "list", "anchor": "Махачев", "title": "Карт", "items": ["a", "b"]},            # too few items
    {"type": "bogus", "anchor": "Махачев"},
])
def test_infographic_rejects_unsupported_cards(card):
    assert _validate([card]) == []


def test_infographic_quote_must_be_verbatim_and_hook_is_respected():
    cards = _validate([{"type": "quote", "anchor": "Махачев", "text": "Я всю жизнь такой",
                        "author": "Усман Нурмагомедов"}], hook=1.8)
    assert len(cards) == 1 and cards[0]["start"] >= 2.0


def test_infographic_html_and_count_spec(tmp_path):
    from video import hf_montage
    assert hf_montage._count_spec("$300,000") == {"prefix": "$", "suffix": "", "sep": ",", "to": 300000}
    assert hf_montage._count_spec("12-0") is None and hf_montage._count_spec("1") is None
    footage = tmp_path / "raw.mp4"
    footage.write_bytes(b"x")
    card = {"type": "stat", "value": "300 000", "label": "<b>bonus</b>", "start": 3.0, "duration": 2.5}
    hf_montage.write_project(str(tmp_path / "p"), str(footage), [], [], 10.0, "X", None, None, [card])
    page = (tmp_path / "p" / "index.html").read_text(encoding="utf-8")
    assert 'id="ig-0"' in page and "&lt;b&gt;bonus" in page and '"to": 300000' in page


# ── number words, anchors and the extra card types ───────────────────────────

def test_number_words_back_digits():
    from video.infographics import _numbers
    assert {"2", "10"} <= _numbers("во втором раунде, спустя десять лет")
    assert {"2", "3"} <= _numbers("two minutes, third round")
    assert _numbers("две с половиной минуты") >= {"2"}


_SRC2 = ("UFC вернётся в Японию: 28 марта 2027 года в Нагое пройдёт турнир UFC Fight Night 302. "
         "Диего Лопес нокаутировал Чарльза Оливейру во втором раунде на 58-й секунде. "
         "Алекс Перейра поднялся с четвёртого места на второе. Источники сообщают о слухах. "
         "Просмотры: 21 млн против 65 млн.")
_CUES2 = [(i * 0.4, i * 0.4 + 0.4, w) for i, w in enumerate(
    "Лопес нокаутировал Оливейру Перейра поднялся в рейтинге турнир в Нагое пройдёт скоро просмотры".split() * 2)]


def _validate2(cards, **kw):
    from video.infographics import validate
    return validate(cards, _SRC2, _CUES2, 30.0, 0.0, kw.get("max_items", 5), "ru")


def test_infographic_new_types_accepted():
    cards = _validate2([
        {"type": "event", "anchor": "Нагое", "title": "UFC Fight Night 302", "date": "28 марта 2027", "place": "Нагоя"},
        {"type": "result", "anchor": "нокаутировал", "winner": "Диего Лопес", "method": "Нокаут",
         "round": "2 раунд", "time": "0:58", "loser": "Чарльз Оливейра"},
        {"type": "change", "anchor": "поднялся", "subject": "Алекс Перейра", "before": "4", "after": "2"},
        {"type": "bars", "anchor": "просмотры", "title": "Просмотры",
         "items": [{"label": "Фьюри", "value": "21 млн"}, {"label": "Пол", "value": "65 млн"}]},
    ])
    assert {c["type"] for c in cards} == {"event", "result", "change", "bars"}
    bars = next(c for c in cards if c["type"] == "bars")
    assert bars["pcts"][1] == 1.0 and 0.3 < bars["pcts"][0] < 0.35


@pytest.mark.parametrize("card", [
    {"type": "event", "anchor": "Нагое", "title": "UFC Fight Night 302", "date": "30 марта 2027", "place": "Нагоя"},
    {"type": "result", "anchor": "Лопес", "winner": "Диего Лопес", "method": "Нокаут", "round": "3 раунд"},
    {"type": "change", "anchor": "Перейра", "subject": "Алекс Перейра", "before": "4", "after": "1"},
    {"type": "bars", "anchor": "просмотры", "title": "x",
     "items": [{"label": "a", "value": "21 млн"}, {"label": "b", "value": "65 %"}]},      # mixed units
    {"type": "badge", "anchor": "Лопес", "status": "official"},                            # no such words…
])
def test_infographic_new_types_rejected(card):
    src = _SRC2.replace("Источники сообщают о слухах.", "")
    from video.infographics import validate
    if card["type"] == "badge":
        src = src.replace("UFC вернётся", "UFC вернётся")      # keep: no official/confirm wording
    assert validate([card], src, _CUES2, 30.0, 0.0, 5, "ru") == []


def test_infographic_badge_does_not_use_a_slot():
    cards = _validate2([
        {"type": "badge", "anchor": "скоро", "status": "rumor"},
        {"type": "stat", "anchor": "просмотры", "value": "21 млн", "label": "просмотры"},
    ], max_items=1)
    assert sorted(c["type"] for c in cards) == ["badge", "stat"]
    assert next(c for c in cards if c["type"] == "badge")["label"] == "СЛУХИ"


def test_infographic_anchor_falls_back_to_key_words():
    from video.infographics import _locate
    cues = [(1.0, 1.4, "Лопес"), (1.4, 1.8, "вырубил"), (1.8, 2.2, "Оливейру")]
    assert _locate("Лопеса нокаутировал", cues) == 1.0                  # longest word, ignoring endings
    assert _locate("совсем другое", cues, ("Чарльз Оливейра",)) == 1.8  # card's own key word
    assert _locate("ничего общего", cues) is None


def test_infographic_result_time_must_be_m_ss():
    cards = _validate2([{"type": "result", "anchor": "Лопес", "winner": "Диего Лопес", "method": "Нокаут",
                         "time": "58-й", "round": "2 раунд"}])
    assert len(cards) == 1 and "time" not in cards[0]
    cards = _validate2([{"type": "result", "anchor": "Лопес", "winner": "Диего Лопес", "method": "Нокаут",
                         "time": "0:58"}])
    assert cards[0]["time"] == "0:58"


def test_change_card_stacks_long_values():
    from video.hf_montage import _card_body
    short = _card_body({"type": "change", "subject": "X", "before": "№ 4", "after": "№ 1"})
    long = _card_body({"type": "change", "subject": "X", "before": "2 позиция", "after": "Обошел Волкова"})
    assert 'class="ch-row"' in short and 'class="ch-row stack"' in long
