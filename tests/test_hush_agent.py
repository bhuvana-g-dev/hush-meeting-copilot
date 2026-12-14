"""Tests for Hush's own code: transcript parsing, tools, the guard, the wingman and the server."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from strands.interventions import Confirm, Deny, Guide, Proceed

from decider_kit.client import Decision
from fakes import FakeDecider

# ───────────────────────────────────────────────────────── transcript ───


def test_parse_turn_handles_bracketed_plain_and_untagged_lines():
    from agent.transcript import parse_turn

    assert parse_turn("[Alice]: hello there") == ("Alice", "hello there")
    assert parse_turn("Alice: hello there") == ("Alice", "hello there")
    assert parse_turn("[Dr. O'Neil-2]: hi") == ("Dr. O'Neil-2", "hi")
    assert parse_turn("[Zoë]: bonjour") == ("Zoë", "bonjour")
    # Untagged lines keep their first word (it used to be stripped as a "speaker").
    assert parse_turn("Hello world, we start now") == (None, "Hello world, we start now")
    assert parse_turn("see you at 10:30") == (None, "see you at 10:30")


def test_contains_phrase_matches_whole_words_only():
    from agent.transcript import contains_any, contains_phrase

    assert contains_phrase("we will ship it", "will")
    assert not contains_phrase("he is willing to help", "will")
    assert not contains_phrase("the pipeline broke", "pip")
    assert contains_any("it is a PIP review", ["pip"])


# ─────────────────────────────────────────────────────────────── tools ───


@pytest.fixture
def tool_state():
    import agent.tools as t

    t._notes.clear()
    t._interjections.clear()
    yield t
    t._notes.clear()
    t._interjections.clear()


def test_take_note_normalises_category_and_validates(tool_state):
    t = tool_state
    ok = t.take_note(note="  ship by Friday ", category="Action Item")
    assert ok["noted"] and ok["entry"] == {"note": "ship by Friday", "category": "action_item"}
    assert "error" in t.take_note(note="x", category="nonsense")
    assert "error" in t.take_note(note="   ", category="general")
    assert len(t._notes) == 1


def test_interject_validates_and_state_is_bounded(tool_state):
    t = tool_state
    assert "error" in t.interject(suggestion="  ", reason="r")
    for i in range(t.MAX_ENTRIES + 25):
        t.interject(suggestion=f"s{i}", reason="r")
    assert len(t._interjections) == t.MAX_ENTRIES
    assert t._interjections[-1]["suggestion"] == f"s{t.MAX_ENTRIES + 24}"


def test_analyse_transcript_uses_whole_word_topics():
    from agent.tools import analyse_transcript

    out = analyse_transcript(segment="[Al]: I am willing to help with the pipeline")
    assert out["topics"] == ["general discussion"]
    assert out["turns"] == [{"speaker": "Al", "text": "I am willing to help with the pipeline"}]
    legal = analyse_transcript(segment="[Al]: the NDA is a liability")
    assert "legal" in legal["topics"]


# ──────────────────────────────────────────────────────────── the guard ───


def _event(tool: str = "interject", args: dict | None = None) -> Any:
    return SimpleNamespace(
        tool_use={"name": tool, "input": args or {"suggestion": "s", "reason": "r"}},
        agent=SimpleNamespace(messages=[{"role": "user", "content": [{"text": "[Al]: hello"}]}]),
    )


def _guard(action: str, sensitive: float = 0.1):
    from agent.decision import TranscriptGuard

    return TranscriptGuard(FakeDecider(lambda s, n, q: action if n == "action" else sensitive))


class _LowConfidenceDecider(FakeDecider):
    def ask(self, state, questions, images=None):
        out = super().ask(state, questions)
        out["action"] = Decision.parse({
            "type": "choice", "choice": "INTERJECT", "confidence": 0.3,
            "probabilities": {"INTERJECT": 0.4, "TAKE_NOTE": 0.3, "STAY_SILENT": 0.3},
        })
        return out


class _BrokenDecider:
    last_latency_ms = 0

    def ask(self, *a, **k):
        raise ConnectionError("decider down")


def test_guard_proceeds_when_decider_agrees_with_the_tool():
    g = _guard("INTERJECT")
    assert isinstance(g.before_tool_call(_event("interject")), Proceed)
    assert g.log[-1]["verdict"] == "proceed"


def test_guard_ignores_unguarded_tools():
    g = _guard("INTERJECT")
    assert isinstance(g.before_tool_call(_event("summarise_segment", {"segment": "x"})), Proceed)
    assert g.log == []


def test_guard_guides_a_mismatch_then_denies_an_unchanged_retry():
    g = _guard("TAKE_NOTE")
    ev = _event("interject")
    assert isinstance(g.before_tool_call(ev), Guide)
    assert isinstance(g.before_tool_call(ev), Deny)
    assert [r["verdict"] for r in g.log] == ["guide", "deny"]


def test_guard_guide_memory_resets_each_turn():
    g = _guard("STAY_SILENT")
    ev = _event("take_note", {"note": "n", "category": "general"})
    assert isinstance(g.before_tool_call(ev), Guide)
    g.before_invocation(None)
    assert isinstance(g.before_tool_call(ev), Guide)


def test_guard_flags_sensitive_content_when_decider_would_stay_silent():
    g = _guard("STAY_SILENT", sensitive=0.95)
    result = g.before_tool_call(_event("interject"))
    assert isinstance(result, Confirm)
    assert g.log[-1]["verdict"] == "confirm" and g.log[-1]["auto_approved"] is True


def test_guard_flags_low_confidence_decisions():
    from agent.decision import TranscriptGuard

    g = TranscriptGuard(_LowConfidenceDecider())
    assert isinstance(g.before_tool_call(_event("interject")), Confirm)
    assert g.log[-1]["reason"].startswith("low confidence")


def test_guard_survives_a_decider_outage():
    from agent.decision import TranscriptGuard

    g = TranscriptGuard(_BrokenDecider())
    assert isinstance(g.before_tool_call(_event("interject")), Confirm)
    assert "decider unavailable" in g.log[-1]["reason"]


# ──────────────────────────────────────────────────────── the wingman ───


def _agent(decider):
    from agent.agent import HackathonAgent

    return HackathonAgent(decider=decider, model_id="test-model")


def test_wingman_empty_segment_raises_value_error():
    with pytest.raises(ValueError):
        _agent(FakeDecider()).evaluate_wingman("   ", "learn react")


def test_wingman_without_goal_stays_silent_in_full_shape():
    out = _agent(FakeDecider()).evaluate_wingman("[Al]: hello", "")
    assert out["nudge_type"] == "STAY_SILENT" and out["goal_relevance"] == "NONE"
    assert out["suggested_questions"] == [] and out["extracted_notes"] == []


def test_wingman_relevant_segment_uses_the_decider_cue_and_extracts_notes():
    decider = FakeDecider(lambda s, n, q: 0.9 if q["type"] == "noul" else "ASK_DOUBT")
    out = _agent(decider).evaluate_wingman(
        "[Alice]: React hooks run on every render.\n[Bob]: We need to migrate the class components by Friday.",
        "Learn React hooks",
    )
    assert out["nudge_type"] == "ASK_DOUBT" and out["speaker"] == "Bob"
    assert out["decision_source"] == "decider" and out["decisions"][0]["pattern"] == "#wingman"
    assert out["suggested_doubt"] and len(out["suggested_questions"]) == 3
    assert "React hooks" in out["suggested_questions"][1]  # "Learn" lead-in stripped, "hooks" intact
    notes = {(n["category"], n["speaker"]) for n in out["extracted_notes"]}
    assert ("Action Item", "Bob") in notes and ("Core Concept", "Alice") in notes


def test_wingman_irrelevant_segment_overrides_the_cue_to_silent():
    decider = FakeDecider(lambda s, n, q: 0.1 if q["type"] == "noul" else "FOCUS_ALERT")
    out = _agent(decider).evaluate_wingman("[Al]: lunch is at noon", "Learn React")
    assert out["nudge_type"] == "STAY_SILENT" and out["goal_relevance"] == "NONE"


def test_wingman_resolved_cue_sets_goal_status():
    decider = FakeDecider(lambda s, n, q: 0.9 if q["type"] == "noul" else "GOAL_RESOLVED")
    out = _agent(decider).evaluate_wingman("[Al]: deploys go through the pipeline", "deploys pipeline")
    assert out["nudge_type"] == "GOAL_RESOLVED" and out["goal_status"] == "resolved"


def test_wingman_falls_back_to_keywords_when_the_decider_is_down():
    agent = _agent(_BrokenDecider())
    asked = agent.evaluate_wingman("[Al]: Any thoughts on React hooks?", "React hooks")
    assert asked["nudge_type"] == "ASK_DOUBT" and asked["decision_source"] == "heuristic-fallback"
    quiet = agent.evaluate_wingman("[Al]: lunch is at noon", "React hooks")
    assert quiet["nudge_type"] == "STAY_SILENT"


def test_untagged_lines_keep_their_first_word_in_quotes():
    decider = FakeDecider(lambda s, n, q: 0.9 if q["type"] == "noul" else "FOCUS_ALERT")
    out = _agent(decider).evaluate_wingman("Hooks are now the standard approach", "React hooks")
    assert "Hooks are now" in out["wake_up_summary"] and out["speaker"] == "The speaker"


def test_session_cache_is_bounded(monkeypatch):
    import agent.agent as mod

    monkeypatch.setattr(mod, "MAX_SESSIONS", 3)
    monkeypatch.setattr(mod, "Agent", lambda **kw: object())
    monkeypatch.setattr(mod, "agent_model", lambda model_id: object())
    a = _agent(FakeDecider())
    for i in range(6):
        a._session(f"s{i}")
    assert list(a.sessions) == ["s3", "s4", "s5"]


# ───────────────────────────────────────────────────────── the server ───


@pytest.fixture
def server(monkeypatch):
    from fastapi.testclient import TestClient

    import demo.server as srv

    monkeypatch.setattr(srv, "_goals", {})
    monkeypatch.setattr(srv, "_agent", None)
    return srv, TestClient(srv.app, raise_server_exceptions=False)


class _FakeWingmanAgent:
    def __init__(self):
        self.calls: list[tuple] = []
        self.error: Exception | None = None

    def evaluate_wingman(self, segment, goal, session_id, context):
        self.calls.append((segment, goal, session_id, context))
        if self.error:
            raise self.error
        return {"nudge_type": "STAY_SILENT", "goal_relevance": "NONE", "decisions": []}


def test_server_limits_reject_oversized_or_malformed_input(server):
    srv, c = server
    srv._agent = _FakeWingmanAgent()
    too_long = "x" * (srv.MAX_SEGMENT_CHARS + 1)
    assert c.post("/api/wingman", json={"segment": too_long}).status_code == 422
    assert c.post("/api/wingman", json={"segment": "ok", "session_id": "../etc"}).status_code == 422
    assert c.post("/api/wingman", json={"segment": "ok", "goal": "g" * (srv.MAX_GOAL_CHARS + 1)}).status_code == 422
    assert c.post("/api/chat", json={"message": "m", "images": ["a"] * (srv.MAX_IMAGES + 1)}).status_code == 422
    assert c.post("/api/wingman", json={"segment": "ok"}).status_code == 200


def test_server_empty_segment_is_a_400(server):
    srv, c = server
    srv._agent = _FakeWingmanAgent()
    assert c.post("/api/wingman", json={"segment": "   "}).status_code == 400


def test_server_does_not_leak_exception_text(server):
    srv, c = server
    fake = _FakeWingmanAgent()
    fake.error = RuntimeError("arn:aws:secret-internal-detail")
    srv._agent = fake
    r = c.post("/api/wingman", json={"segment": "hello"})
    assert r.status_code == 500
    assert "secret-internal-detail" not in r.text and "RuntimeError" not in r.text


def test_server_maps_value_error_to_400(server):
    srv, c = server
    fake = _FakeWingmanAgent()
    fake.error = ValueError("segment is empty")
    srv._agent = fake
    assert c.post("/api/wingman", json={"segment": "hello"}).status_code == 400


def test_server_goals_are_per_session_with_a_shared_fallback(server):
    srv, c = server
    fake = _FakeWingmanAgent()
    srv._agent = fake
    c.post("/api/goal", json={"goal": "alpha", "session_id": "a"})
    c.post("/api/goal", json={"goal": "fallback"})  # default session
    c.post("/api/wingman", json={"segment": "hi", "session_id": "a"})
    c.post("/api/wingman", json={"segment": "hi", "session_id": "b"})
    c.post("/api/wingman", json={"segment": "hi", "session_id": "a", "goal": "explicit"})
    assert [call[1] for call in fake.calls] == ["alpha", "fallback", "explicit"]
    assert c.get("/api/goal", params={"session_id": "a"}).json() == {"goal": "alpha"}


def test_server_goal_store_is_bounded(server):
    srv, _ = server
    for i in range(srv.MAX_GOALS + 10):
        srv._remember_goal(f"s{i}", "g")
    assert len(srv._goals) == srv.MAX_GOALS and "s0" not in srv._goals


def test_server_reset_clears_goals_agent_and_tool_state(server):
    srv, c = server
    import agent.tools as tools

    srv._agent = _FakeWingmanAgent()
    c.post("/api/goal", json={"goal": "alpha"})
    tools._notes.append({"note": "n", "category": "general"})
    assert c.post("/api/reset").json() == {"ok": True}
    assert srv._agent is None and srv._goals == {} and len(tools._notes) == 0


def test_server_cors_allows_the_extension_but_not_arbitrary_sites(server):
    _, c = server
    ext = "chrome-extension://" + "a" * 32
    for origin, allowed in [(ext, True), ("https://meet.google.com", True), ("http://localhost:8501", True),
                            ("https://evil.example", False), ("http://localhost.evil.example", False)]:
        r = c.options("/api/wingman", headers={"Origin": origin, "Access-Control-Request-Method": "POST",
                                              "Access-Control-Request-Headers": "content-type"})
        assert (r.headers.get("access-control-allow-origin") == origin) is allowed, origin
        assert "access-control-allow-credentials" not in r.headers


def test_agentcore_target_without_arn_is_a_clear_error(server, monkeypatch):
    srv, _ = server
    monkeypatch.setenv("DEMO_TARGET", "agentcore")
    monkeypatch.delenv("AGENTCORE_ARN", raising=False)
    with pytest.raises(RuntimeError, match="AGENTCORE_ARN"):
        srv.agent()
