"""``memory_recall`` asks once more when the route ran out of time."""

from __future__ import annotations

import json

import pytest

from kiro_crew.mcp_tools import learn

TIMEOUT = {"error": "Memory recall timed out.", "code": "memory_recall_timeout"}
ANSWER = {"retrieval": {"facts": [], "episodes": []}}


@pytest.fixture
def gateway(monkeypatch):
    """The answers the route gives, in order; records each path asked and each pause."""
    state: dict = {"answers": [], "paths": [], "pauses": []}
    monkeypatch.setattr(learn.mcp_core, "_resolve_session_key_strict", lambda: "dashboard:alice")

    def get(path, **_kw):
        state["paths"].append(path)
        return dict(state["answers"].pop(0))

    monkeypatch.setattr(learn.mcp_core, "_get", get)
    # raising=False: without the retry the pause does not exist, and the tests say so.
    monkeypatch.setattr(learn, "_sleep", state["pauses"].append, raising=False)
    return state


def _reply(text: str) -> dict:
    return json.JSONDecoder().raw_decode(text)[0]


def test_a_timed_out_recall_is_asked_once_more_after_a_short_pause(gateway):
    gateway["answers"] = [TIMEOUT, ANSWER]
    reply = _reply(learn.memory_recall("memory_recall", {"query": "alpha"}))
    assert reply["asked_twice"] is True
    assert "error" not in reply
    assert gateway["paths"] == ["/api/memory/recall?q=alpha"] * 2
    low, high = learn.RETRY_PAUSE_SECS
    assert len(gateway["pauses"]) == 1 and low <= gateway["pauses"][0] <= high


def test_a_second_timeout_says_searches_are_busy_not_that_there_is_no_memory(gateway):
    gateway["answers"] = [TIMEOUT, TIMEOUT]
    reply = _reply(learn.memory_recall("memory_recall", {"query": "alpha"}))
    assert reply["error"] == learn.RECALL_BUSY
    assert "does not mean there is no memory" in reply["error"]
    assert len(gateway["paths"]) == 2


def test_an_answer_in_time_is_asked_once(gateway):
    gateway["answers"] = [ANSWER]
    reply = _reply(learn.memory_recall("memory_recall", {"query": "alpha"}))
    assert "asked_twice" not in reply
    assert len(gateway["paths"]) == 1 and gateway["pauses"] == []


def test_another_error_is_not_asked_again(gateway):
    gateway["answers"] = [{"error": "Memory reads are off.", "code": "memory_reads_denied"}]
    reply = _reply(learn.memory_recall("memory_recall", {"query": "alpha"}))
    assert reply["error"] == "Memory reads are off."
    assert len(gateway["paths"]) == 1 and gateway["pauses"] == []


def test_a_mode_recall_is_asked_once_more_too(gateway):
    gateway["answers"] = [TIMEOUT, {"context": "No stored memory mentions alpha.", "ids": []}]
    text = learn.memory_recall("memory_recall", {"query": "alpha", "mode": "words"})
    assert text.startswith("No stored memory mentions alpha.")
    assert learn.ASKED_TWICE in text.splitlines()
    assert len(gateway["paths"]) == 2


def test_a_mode_recall_answered_at_once_says_nothing_of_a_second_ask(gateway):
    gateway["answers"] = [{"context": "No stored memory mentions alpha.", "ids": []}]
    text = learn.memory_recall("memory_recall", {"query": "alpha", "mode": "words"})
    assert "Asked twice" not in text


def test_an_open_answered_on_the_second_ask_says_so(gateway):
    gateway["answers"] = [TIMEOUT, {"error": "No memory with that id."}]
    text = learn.memory_recall("memory_recall", {"query": "m1", "mode": "open"})
    assert len(gateway["paths"]) == 2
    # An error on the second ask still says the first ran out of time.
    assert learn.ASKED_TWICE in text.splitlines()


@pytest.mark.parametrize("mode", ["auto", "words"])
def test_another_error_on_the_second_ask_still_says_the_first_timed_out(gateway, mode):
    gateway["answers"] = [TIMEOUT, {"error": "Memory store unavailable.", "code": "store"}]
    args = {"query": "alpha"} if mode == "auto" else {"query": "alpha", "mode": mode}
    text = learn.memory_recall("memory_recall", args)
    if mode == "auto":
        assert json.loads(text)["asked_twice"] is True
    else:
        assert learn.ASKED_TWICE in text.splitlines()


def test_a_client_send_timeout_is_worded_the_same(gateway):
    gateway["answers"] = [{"error": "<urlopen error timed out>"}]
    result, _ = learn._timed_recall({"q": "alpha"}, "dashboard:alice")
    assert "does not mean there is no memory" in result["error"]
    assert len(gateway["paths"]) == 1


def test_a_second_timeout_keeps_the_routes_other_fields(gateway):
    gateway["answers"] = [TIMEOUT, {**TIMEOUT, "took_ms": 9000}]
    result, _ = learn._timed_recall({"q": "alpha"}, "dashboard:alice")
    assert result["error"] == learn.RECALL_BUSY
    assert result["took_ms"] == 9000


def test_a_client_read_timeout_is_not_asked_again_and_says_busy(gateway):
    gateway["answers"] = [{"error": "timed out"}]
    result, _ = learn._timed_recall({"q": "alpha"}, "dashboard:alice")
    assert len(gateway["paths"]) == 1
    assert "does not mean there is no memory" in result["error"]
    assert gateway["pauses"] == []


def test_a_client_read_timeout_on_the_second_ask_says_timed_out_twice(gateway):
    gateway["answers"] = [TIMEOUT, {"error": "timed out"}]
    result, _ = learn._timed_recall({"q": "alpha"}, "dashboard:alice")
    assert len(gateway["paths"]) == 2
    assert result["error"].startswith("Memory recall timed out twice")


def test_a_mode_recall_timed_out_twice_says_searches_are_busy(gateway):
    gateway["answers"] = [TIMEOUT, TIMEOUT]
    text = learn.memory_recall("memory_recall", {"query": "alpha", "mode": "words"})
    assert text.startswith(f"Error: {learn.RECALL_BUSY}")
