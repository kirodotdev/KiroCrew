"""An agent's own reads of a chat carry its sub-agent reports and wakes in place.

A ``subagent`` row (a drained sub-agent report) and a ``nudge`` row (a monitor or
AutoNudge wake) each open a turn that the next assistant row answers. The session
history tool, the dashboard's counted read, the crew read, the history search
excerpt and a memory's turns read only the user, assistant and ``inject`` rows, so
an agent reading the chat back saw the replies without what they answered. A wake
steered into a running turn opened none and stays out of each, as the replay leaves
it.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from kiro_crew import mcp_core
from kiro_crew.context_assembly.replay import REPLAY_ROLES
from kiro_crew.dashboard.handlers import api_session_detail
from kiro_crew.dashboard.handlers_instances_crew_reads import _shape_read_messages
from kiro_crew.history import ConversationLog
from kiro_crew.memory_recall_open import excerpt
from kiro_crew.memory_record_position import Position

_REPORT = (
    "[Subagent completion event] The import failed because the source bucket "
    "was renamed to imports-2026."
)
_WAKE = "[auto-nudge cycle 1] Check whether the rerun finished."
_STEERED = "[auto-nudge cycle 2] Also look at the retry count."

_MESSAGES = [
    ("user", "Find why the nightly import failed.", None),
    ("assistant", "I asked a sub-agent to look.", None),
    ("subagent", _REPORT, None),
    ("assistant", "The sub-agent found the cause; I will update the job.", None),
    ("nudge", _WAKE, {"nudge": {"cycle": 1, "loop_id": "l1"}}),
    ("assistant", "Checking the rerun.", None),
    ("nudge", _STEERED, {"steer": True, "nudge": {"cycle": 2, "loop_id": "l1"}}),
    ("assistant", "The rerun finished.", None),
]
_ROWS = [
    {
        "role": role,
        "content": content,
        "ts": f"2026-12-15T10:00:{i:02d}+00:00",
        **({"meta": meta} if meta else {}),
    }
    for i, (role, content, meta) in enumerate(_MESSAGES)
]
#: What each read shows: every row but the steered wake, in order.
_SHOWN = [(role, content) for role, content, _meta in _MESSAGES if content != _STEERED]

_KEY = "dashboard_chat-1"


def _seed(log: ConversationLog) -> None:
    for role, content, meta in _MESSAGES:
        log.append(_KEY, role, content, extra_meta=meta)


@pytest.fixture(autouse=True)
def established_session(_floor_monkeypatch):
    _floor_monkeypatch.setenv("KIROCREW_SESSION_KEY", "dashboard:global-v1")


def test_the_session_history_tool_reads_a_report_and_a_wake_in_place(tmp_path, monkeypatch):
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    (tmp_path / "sessions").mkdir()
    _seed(ConversationLog(base_dir=tmp_path / "sessions"))

    out = mcp_core._call_tool_inner("get_chat_session", {"session_key": _KEY})

    in_order = [f"**{role.title()}:** {content}" for role, content in _SHOWN]
    assert [line for line in in_order if line in out] == in_order
    assert [out.index(line) for line in in_order] == sorted(out.index(line) for line in in_order)
    assert _STEERED not in out


@pytest.mark.parametrize("read", ["tail", "whole", "chained"])
def test_a_role_filtered_read_leaves_out_only_the_steered_wake(tmp_path, read: str) -> None:
    _seed(ConversationLog(base_dir=tmp_path))
    log = ConversationLog(base_dir=tmp_path)
    if read == "chained":
        rows = log.recent_chained(_KEY, max_messages=50, roles=REPLAY_ROLES)
    else:
        log._tail_reads = read == "tail"
        rows = log.recent(_KEY, max_messages=50, roles=REPLAY_ROLES)

    assert [(r["role"], r["content"]) for r in rows] == _SHOWN


@pytest.mark.asyncio
async def test_the_dashboard_counted_read_carries_a_report_and_a_wake(tmp_path) -> None:
    log = ConversationLog(base_dir=tmp_path)
    _seed(log)
    app = web.Application()
    app["state"] = SimpleNamespace(conversation_log=log, _slots={})
    app.router.add_get("/api/sessions/{key}", api_session_detail)
    async with TestClient(TestServer(app)) as client:
        resp = await client.get(f"/api/sessions/{_KEY}?exclude_incognito=1&max_messages=50")
        body = await resp.json()

    assert [(r["role"], r["content"]) for r in body] == _SHOWN


def test_the_crew_read_keeps_a_report_and_a_wake_from_a_whole_transcript() -> None:
    shaped = _shape_read_messages(_ROWS, 50)

    assert shaped is not None
    assert [(r["role"], r["content"]) for r in shaped] == _SHOWN


def test_a_search_excerpt_comes_from_a_report_but_never_a_steered_wake() -> None:
    assert "<<<imports-2026>>>" in mcp_core._extract_history_snippet(_ROWS, "imports-2026")
    assert mcp_core._extract_history_snippet(_ROWS, "retry count") == ""


def test_a_memorys_turns_carry_a_report_and_a_wake() -> None:
    position = Position(_KEY, _ROWS[0]["ts"], _ROWS[-1]["ts"], None, None)

    found = excerpt(_ROWS, position)

    assert found is not None
    turns, omitted, _head, checked = found
    assert [(t["role"], t["text"]) for t in turns] == _SHOWN
    assert omitted == 0
    assert _STEERED not in [row["content"] for row in checked]
