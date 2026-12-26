"""A fork keeps the rows that opened a turn without the person (``history.md``, "Fork point
identity"): beside the user and assistant rows its index counts, each sub-agent report, wake
and turn-opening ``inject`` row, in place. A system row, a wake steered into a running turn
and an ``inject`` row that opened no turn stay out."""

from __future__ import annotations

import asyncio
import json
from unittest.mock import MagicMock

import pytest
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_app, _make_state

from kiro_crew.context import build_session_replay
from kiro_crew.dashboard.chat_utils import _history_key_for

REPORT = "[Subagent completion event] ci-probe finished: test_login_redirect fails"
WAKE = "[Monitor wake] the deploy finished"
CRON = "[Cron notification: nightly] the nightly build is green"
ROWS = [
    ("user", "Spawn a worker to find why CI fails", "msg msg-u", None),
    ("assistant", "Started worker ci-probe.", "msg msg-a", None),
    ("subagent", REPORT, "msg msg-u", None),
    ("assistant", "I'll patch the redirect.", "msg msg-a", None),
    ("system", "Stopped", "msg msg-system", None),
    ("nudge", WAKE, "msg msg-nudge", {"nudge": {"kind": "monitor"}}),
    ("subagent", "[Subagent completion event] a steered report", "msg msg-u", {"steer": True}),
    ("assistant", "The deploy is done.", "msg msg-a", None),
    ("inject", CRON, json.dumps({"cronLabel": "nightly"}), {"injectKind": "cron"}),
    ("inject", "recovered context", "msg msg-inject", {"injectKind": "recovery"}),
    ("assistant", "Nightly is green.", "msg msg-a", None),
]


async def _fork(tmp_path, monkeypatch, body: dict, rows=ROWS):
    cfg = MagicMock(**{"dashboard.tail_fork_enabled": True})
    monkeypatch.setattr("kiro_crew.dashboard.chat_fork.KiroCrewConfig.load", lambda: cfg)
    state = _make_state(tmp_path)
    parent = state.get_or_create_slot("src")
    for i, (role, content, cls, meta) in enumerate(rows):
        parent.append(role, content, cls, ts=f"2026-12-15T01:00:{i:02d}Z", meta=meta)
    parent.drain()
    async with TestClient(TestServer(_make_app(state))) as client:
        resp = await client.post("/api/chat/slots/src/fork", json=body)
        assert resp.status == 200, await resp.text()
        data = await resp.json()
    return state, parent, state._slots[data["key"]], data


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("count", "body", "cap", "kept", "omitted"),
    [
        (len(ROWS), {}, None, [0, 1, 2, 3, 5, 7, 8, 10], 0),
        (len(ROWS), {"at_message_index": 2}, None, [0, 1, 2, 3], 0),
        (len(ROWS), {"at_message_index": 2, "direction": "tail"}, None, [5, 7, 8, 10], 0),
        (2, {}, None, [0, 1], 0),
        # At the row cap the oldest openers (the report, the wake) give way, never a message.
        (len(ROWS), {}, 6, [0, 1, 3, 7, 8, 10], 2),
    ],
    ids=["whole", "head", "tail", "no-reports", "at-the-row-cap"],
)
async def test_a_fork_keeps_the_rows_that_opened_its_turns_in_order(
    tmp_path, monkeypatch, count, body, cap, kept, omitted
):
    audit = MagicMock()
    monkeypatch.setattr("kiro_crew.dashboard.chat_fork.sel", lambda: audit)
    if cap is not None:
        monkeypatch.setattr("kiro_crew.dashboard.chat_fork._MAX_SLOT_MESSAGES", cap)
    _, parent, child, data = await _fork(tmp_path, monkeypatch, body, ROWS[:count])

    assert [(m["role"], m["content"]) for m in child.messages] == [ROWS[i][:2] for i in kept]
    assert [m["cls"] for m in child.messages] == [ROWS[i][2] for i in kept]
    mids = [m["meta"]["mid"] for m in parent.messages]
    assert [m["meta"]["mid"] for m in child.messages] == [mids[i] for i in kept]
    assert data["messages"] == sum(ROWS[i][0] in ("user", "assistant") for i in kept)
    assert data["openers_omitted"] == omitted
    assert f"openers_omitted={omitted}," in audit.log_api_access.call_args.kwargs["resources"]


@pytest.mark.asyncio
async def test_a_forks_first_turn_replays_what_its_source_would(tmp_path, monkeypatch):
    """The cold start reads each copied opener once (the cron row, the report, the wake)
    for the source and its fork alike, and the steered report in neither."""
    state, parent, child, data = await _fork(tmp_path, monkeypatch, {})

    def _replay(key: str, slot) -> str:
        return build_session_replay(
            state.conversation_log, _history_key_for(key), pending_messages=list(slot.messages)
        )

    source = await asyncio.to_thread(_replay, "src", parent)
    fork = await asyncio.to_thread(_replay, data["key"], child)

    for text in (CRON, REPORT, WAKE):
        assert source.count(text) == 1 and fork.count(text) == 1
    assert "a steered report" not in source + fork
