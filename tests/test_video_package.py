"""Smoke tests for the video/ package split: every module imports and the
pure helpers behave the same as in the old monolith."""
import importlib

import pytest

MODULES = [
    "video", "video.common", "video.subtitles", "video.assemble", "video.pipeline",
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
