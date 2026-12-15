# SPDX-License-Identifier: Apache-2.0
"""spawn_sub_agents: a member whose POST failed in transport is not reported as refused.

``POST /api/spawn`` answering a transport failure (``transport_error``: a read
timeout after the gateway accepted the spawn, a reset connection) means the
member's acceptance is UNKNOWN: it may already be running. ``spawn_run`` says so,
and ``spawn_sub_agents``' own ``abandon()`` names such a member under
``unknown_acceptance``. The call's ordinary reply must not tell the Bot the same
member failed to start, or the Bot spawns it again and the work runs twice.

No clock: the gateway is a fake answering at once, and every member is done.
"""

from __future__ import annotations

import json
from unittest.mock import MagicMock

import pytest

from kiro_crew import mcp_core

_TIMED_OUT = {"error": "timed out", "transport_error": True}


def _run(
    monkeypatch, post_answers: list[dict], parent: str = "dashboard:chat-1"
) -> tuple[str, int]:
    answers = iter(post_answers)
    spawns: list[str] = []

    def post(path, body=None, **_kw):
        if path == "/api/spawn":
            spawns.append(path)
            return next(answers)
        return {"ok": True}

    monkeypatch.setattr(mcp_core, "_post", post)
    monkeypatch.setattr(mcp_core, "_get", MagicMock(return_value={"done": True, "result": "ok"}))
    monkeypatch.setattr(mcp_core, "sel", MagicMock())
    monkeypatch.setenv("KIROCREW_SESSION_KEY", parent)
    agents = [{"prompt": f"task {i + 1}"} for i in range(len(post_answers))]
    return mcp_core._call_tool("spawn_sub_agents", {"agents": agents}), len(spawns)


def _records(text: str) -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = {}
    for block in text.split("\n\n"):
        try:
            record = json.loads(block)
        except ValueError:
            continue
        out.setdefault(record.get("status", ""), []).append(record)
    return out


def test_a_mixed_wave_names_each_member_as_what_it_is(monkeypatch):
    """Member 1 accepted, member 2 refused, member 3's POST timed out (may run)."""
    text, spawns = _run(monkeypatch, [{"id": "a1"}, {"error": "capacity reached"}, _TIMED_OUT])
    records = _records(text)
    assert spawns == 3
    assert len(records["completed"]) == 1, text
    assert records["spawn_errors"] == [
        {"status": "spawn_errors", "errors": ["task 2: capacity reached"]}
    ], text
    (unknown,) = records["unknown_acceptance"]
    assert unknown["members"] == ["task 3: timed out"], text
    assert "Do not resubmit" in unknown["note"]


def test_an_accepted_and_a_timed_out_member_list_no_refusal(monkeypatch):
    text, _ = _run(monkeypatch, [{"id": "a1"}, _TIMED_OUT])
    records = _records(text)
    assert "spawn_errors" not in records, text
    assert records["unknown_acceptance"][0]["count"] == 1, text


def test_a_wave_with_no_confirmed_member_says_acceptance_is_unknown(monkeypatch):
    text, spawns = _run(monkeypatch, [_TIMED_OUT])
    assert spawns == 1
    assert text.startswith("Error: acceptance status is unknown for 1 sub-agent(s):"), text
    assert "Do not retry automatically" in text, text
    assert "Error spawning sub-agents" not in text, text
    assert "wait for completion events" in text, text


@pytest.mark.parametrize("parent", ["subagent:abc123", ""], ids=["sub-agent", "no-parent"])
def test_a_parent_without_completion_events_is_not_told_to_wait_for_them(monkeypatch, parent):
    """A ``subagent:`` parent's completions end in the bell; no parent gets none."""
    text, _ = _run(monkeypatch, [_TIMED_OUT], parent=parent)
    assert text.startswith("Error: acceptance status is unknown for 1 sub-agent(s):"), text
    assert "completion event" not in text, text
    assert "spawn_status" in text, text


def test_a_refusal_beside_an_unknown_member_is_listed_apart(monkeypatch):
    text, _ = _run(monkeypatch, [{"error": "capacity reached"}, _TIMED_OUT])
    refused, unknown = text.split("Error: acceptance status is unknown for 1 sub-agent(s):")
    assert refused == "Error spawning sub-agents:\n  - task 1: capacity reached\n", text
    assert "task 2: timed out" in unknown and "task 1" not in unknown, text


def test_a_definite_refusal_is_still_reported_as_one(monkeypatch):
    text, _ = _run(monkeypatch, [{"id": "a1"}, {"error": "capacity reached"}])
    records = _records(text)
    assert records["spawn_errors"][0]["errors"] == ["task 2: capacity reached"], text
    assert "unknown_acceptance" not in records, text
    text, _ = _run(monkeypatch, [{"error": "capacity reached"}])
    assert text == "Error spawning sub-agents:\n  - task 1: capacity reached", text
