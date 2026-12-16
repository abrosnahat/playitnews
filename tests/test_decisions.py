import asyncio

import pytest

import ai_adapter
import decisions
import gemini_keys
from video.clips import vision


def _enable(monkeypatch):
    monkeypatch.setattr(decisions, "enabled", lambda: True)


def test_yes_probability_reads_noul_and_usage(monkeypatch):
    seen = {}

    async def fake_post(body, api_key, timeout):
        seen["body"] = body
        return {"answers": {"q": {"type": "noul", "noul": 0.004, "confidence": 0.996}},
                "usage": {"total_tokens": 75}}

    monkeypatch.setattr(decisions, "_post", fake_post)
    monkeypatch.setattr(gemini_keys, "get_current_key", lambda: "k")
    usage: dict = {}
    p = asyncio.run(decisions.yes_probability("text", "Is it?", true_description="yes", usage=usage))
    assert p == pytest.approx(0.004)
    assert usage == {"total_tokens": 75}
    q = seen["body"]["questions"]["q"]
    assert q["type"] == "noul" and q["criteria"] == {"true_description": "yes"}


def test_quota_error_rotates_key_then_succeeds(monkeypatch):
    keys = ["a", "b"]
    state = {"i": 0}
    monkeypatch.setattr(gemini_keys, "key_count", lambda: 2)
    monkeypatch.setattr(gemini_keys, "get_current_key", lambda: keys[state["i"]])
    monkeypatch.setattr(gemini_keys, "rotate_key", lambda **_kw: state.update(i=1))

    async def fake_post(body, api_key, timeout):
        if api_key == "a":
            raise decisions._QuotaExceeded("429")
        return {"answers": {"q": {"type": "noul", "noul": 0.9}}}

    monkeypatch.setattr(decisions, "_post", fake_post)
    assert asyncio.run(decisions.yes_probability("t", "q?")) == pytest.approx(0.9)


def test_malformed_response_raises_decision_error(monkeypatch):
    async def fake_post(body, api_key, timeout):
        return {"unexpected": True}

    monkeypatch.setattr(decisions, "_post", fake_post)
    monkeypatch.setattr(gemini_keys, "get_current_key", lambda: "k")
    with pytest.raises(decisions.DecisionError):
        asyncio.run(decisions.yes_probability("t", "q?"))


_REL = {"enabled": True, "user": "legacy {title}",
        "decision": {"instructions": "On topic?", "threshold": 0.5}}


def test_is_relevant_uses_decision_threshold(monkeypatch):
    _enable(monkeypatch)

    async def fake_yes(_input, _instr, **_kw):
        return 0.3

    monkeypatch.setattr(decisions, "yes_probability", fake_yes)
    assert asyncio.run(ai_adapter.is_relevant("some title", prompt=_REL)) is False


def test_is_relevant_falls_back_to_llm_when_decisions_fail(monkeypatch):
    _enable(monkeypatch)

    async def boom(*_a, **_kw):
        raise decisions.DecisionError("down")

    async def fake_chat(messages, **_kw):
        return "YES"

    monkeypatch.setattr(decisions, "yes_probability", boom)
    monkeypatch.setattr(ai_adapter, "_call_llm_chat", fake_chat)
    assert asyncio.run(ai_adapter.is_relevant("some title", prompt=_REL)) is True


def test_clip_frame_check_uses_decision_threshold_and_falls_back(monkeypatch, tmp_path):
    _enable(monkeypatch)
    monkeypatch.setattr(vision, "_FRAME_MATCH_VERIFY", True)
    monkeypatch.setattr(vision, "_extract_mid_frame", lambda _src, out: open(out, "wb").write(b"jpg") > 0)
    clip = str(tmp_path / "c.mp4")

    async def low(_q, _img, usage=None):
        return 0.05

    monkeypatch.setattr(vision, "_decision_frame_probability", low)
    assert asyncio.run(vision._clip_matches_query(clip, "q", str(tmp_path))) is False

    async def boom(_q, _img, usage=None):
        raise decisions.DecisionError("down")

    async def vision_yes(_prompt, _img, **_kw):
        return "YES"

    monkeypatch.setattr(vision, "_decision_frame_probability", boom)
    monkeypatch.setattr(vision, "_gemini_vision_generate", vision_yes)
    assert asyncio.run(vision._clip_matches_query(clip, "q", str(tmp_path))) is True
