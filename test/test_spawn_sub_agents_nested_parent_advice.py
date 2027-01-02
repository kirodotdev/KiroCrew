"""spawn_sub_agents never promises completion events to a ``subagent:`` caller.

Such a parent has no tab, channel or cron session to inject into (``spawn``'s
``_SUBAGENT_RECEIPT``), so its ``queued``, ``still_running`` and abandon notes, and a
reply cut for it, point it at ``spawn_status``. Every other caller reads as before.
No clock: the gateway is a fake answering at once.
"""

from __future__ import annotations

import json
from unittest.mock import MagicMock

import pytest

from kiro_crew import mcp_core
from kiro_crew.mcp_tools.spawn import _SubAgentsStep
from kiro_crew.validation import MAX_RESPONSE_LEN, build_tool_response

DEFERRED = {
    "done": False,
    "queued": True,
    "reason": "memory",
    "reason_detail": "Waiting for memory: 1.2 GB free, 2.0 GB needed.",
}
#: A final read that failed: the member is reported ``still_running`` as ``unread``.
UNREAD = {"error": "timed out"}

NO_EVENTS = ["subagent:0123456789ab"]
#: Every other parent reads as before, an unresolved (empty) one included.
EVENTS = ["dashboard:chat-1", "cron:job1:run1", "slack:C1:1700000000.1", ""]


def _reply(monkeypatch, parent: str, second: dict) -> dict[str, dict]:
    status = {"a1": {"done": True, "result": "report one"}, "a2": second}
    answers = iter([{"id": "a1"}, {"id": "a2"}])

    def post(path, body=None, **_kw):
        return next(answers) if path == "/api/spawn" else {"ok": True}

    def get(path, **_kw):
        if path.split("?")[0].endswith("/resume"):
            return {"known": False}
        return status[path.split("?")[0].rsplit("/", 1)[-1]]

    monkeypatch.setattr(mcp_core, "_post", post)
    monkeypatch.setattr(mcp_core, "_get", get)
    monkeypatch.setattr(mcp_core, "sel", MagicMock())
    monkeypatch.setattr(mcp_core, "_resolve_session_key", lambda: parent)
    text = mcp_core._call_tool(
        "spawn_sub_agents", {"agents": [{"prompt": "task 1"}, {"prompt": "task 2"}]}
    )
    return {json.loads(b)["status"]: json.loads(b) for b in text.split("\n\n")}


def _abandon_note(parent: str) -> str:
    step = _SubAgentsStep(
        sa_ids=["a1"],
        sa_errors=[],
        parent_session=parent,
        max_wait=60.0,
        inline_result=lambda _p, raw: raw,
    )
    return json.loads(step.abandon().split("\n\n")[0])["note"]


@pytest.mark.parametrize("parent", NO_EVENTS)
def test_a_deferred_member_is_not_promised_a_completion_event(monkeypatch, parent):
    note = _reply(monkeypatch, parent, DEFERRED)["queued"]["note"]
    assert "messages arrive as usual" not in note, note
    assert "spawn_status" in note and "Do not spawn them again" in note, note


@pytest.mark.parametrize("parent", NO_EVENTS)
def test_an_unsettled_member_is_not_promised_a_completion_event(monkeypatch, parent):
    record = _reply(monkeypatch, parent, UNREAD)["still_running"]
    assert record["states"] == {"a2": "unread"}
    assert "still arrive" not in record["note"], record["note"]
    assert "spawn_status" in record["note"], record["note"]


@pytest.mark.parametrize("parent", NO_EVENTS)
def test_an_abandoned_wait_does_not_promise_completion_events(parent):
    note = _abandon_note(parent)
    assert "still arrive" not in note, note
    assert "Do not spawn them again" in note and "spawn_status" in note, note


@pytest.mark.parametrize("parent", EVENTS)
def test_a_parent_that_gets_completion_events_is_told_so_as_before(monkeypatch, parent):
    assert _reply(monkeypatch, parent, DEFERRED)["queued"]["note"] == (
        "Queued, not started: accepted, and waiting for the reason given. They start on "
        "their own once it clears and their [Subagent completion event] messages arrive "
        "as usual; nothing was cancelled. Do not spawn them again."
    )
    assert _reply(monkeypatch, parent, UNREAD)["still_running"]["note"] == (
        "The blocking wait ended; these sub-agents were NOT cancelled and keep running on "
        "their own budget. Their [Subagent completion event] messages still arrive; poll "
        "spawn_list or spawn_status for progress."
    )
    assert _abandon_note(parent) == (
        "This wait could not be continued; these sub-agents were already spawned, were "
        "NOT cancelled and keep running. Do not spawn them again. Their [Subagent "
        "completion event] messages still arrive; poll spawn_list or spawn_status for "
        "progress."
    )


#: Under the inline threshold; seven, JSON-escaped, pass the reply cap.
REPORT = ("调研结论：该模块的接口设计合理，但缓存失效策略需要改进。" * 200)[:2900]


def _wide_reply(monkeypatch, parent: str) -> tuple[str, list[str]]:
    """Seven finished members past the cap: the framed reply and the ids it carries."""
    ids = [f"a{i}" for i in range(1, 8)]
    answers = iter([{"id": aid} for aid in ids])
    monkeypatch.setattr(
        mcp_core,
        "_post",
        lambda path, body=None, **_kw: next(answers) if path == "/api/spawn" else {"ok": True},
    )
    monkeypatch.setattr(
        mcp_core,
        "_get",
        lambda path, **_kw: (
            {"known": False}
            if path.split("?")[0].endswith("/resume")
            else {"done": True, "result": REPORT}
        ),
    )
    monkeypatch.setattr(mcp_core, "sel", MagicMock())
    monkeypatch.setattr(mcp_core, "_resolve_session_key", lambda: parent)
    raw = mcp_core._call_tool("spawn_sub_agents", {"agents": [{"prompt": a} for a in ids]})
    return build_tool_response(raw)["content"][0]["text"], ids


def _blocks(text: str) -> list[dict]:
    return [json.loads(b) for b in text.split("\n\n") if b.startswith("{") and b.endswith("}")]


@pytest.mark.parametrize("parent", NO_EVENTS)
def test_a_result_past_the_cut_is_named_to_a_sub_agent(monkeypatch, parent):
    framed, ids = _wide_reply(monkeypatch, parent)
    blocks = _blocks(framed)
    whole = [b["id"] for b in blocks if b.get("status") == "completed"]
    (past,) = [b for b in blocks if b.get("status") == "past_the_cut"]
    assert whole and past["task_ids"]
    assert sorted(whole + past["task_ids"]) == sorted(ids)
    assert "spawn_status" in past["note"], past["note"]
    assert len(framed) <= MAX_RESPONSE_LEN


@pytest.mark.parametrize("parent", EVENTS)
def test_a_parent_that_gets_completion_events_reads_the_cut_as_before(monkeypatch, parent):
    framed, _ = _wide_reply(monkeypatch, parent)
    assert not [b for b in _blocks(framed) if b.get("status") == "past_the_cut"]
    assert framed.endswith("…[response truncated]")
