"""``work_brief`` waits as long as the other calls that queue on the same board lock.

The brief route reads its item under ``_board_lock(conductor_key)``, the lock every
``work_report``, ``work_ledger_record`` and the ledger read take. Those calls get 30 s
per request; a brief sent with the client's 10 s default fails on a board that the
worker's own report would still have reached.

The socket is the only fake: it answers when the wait it is given covers the time the
route is held, and otherwise raises the ``TimeoutError`` a real read timeout raises.
"""

from __future__ import annotations

import inspect
import json

import pytest
from test_session_ledger import _TimingUrlopen

from kiro_crew import mcp_core, mcp_work, mcp_work_once
from kiro_crew.mcp_core_parts import gateway

_BRIEF = {
    "brief": {"item_id": "it_00c0ffee", "title": "t", "acceptance": {"kind": "file", "path": "x"}}
}

#: ``_get``'s own default wait, the one a brief that names no budget is given.
_GET_DEFAULT_S = float(inspect.signature(gateway._get).parameters["timeout"].default)


def _install(monkeypatch, held_for: float) -> _TimingUrlopen:
    socket = _TimingUrlopen(held_for, _BRIEF)
    monkeypatch.setattr(mcp_core, "_resolve_session_key_strict", lambda: "chat-worker-1")
    monkeypatch.setattr(mcp_core, "_internal_secret", lambda: "secret")
    monkeypatch.setattr(mcp_core, "_resolve_api_target", lambda: ("http://127.0.0.1:9", ""))
    monkeypatch.setattr(mcp_core, "_api_urlopen", socket)
    return socket


@pytest.mark.parametrize(
    "held_for",
    [_GET_DEFAULT_S + 1, mcp_work._LEDGER_READ_TIMEOUT_S - 1],
    ids=["just-past-the-get-default", "just-inside-the-ledger-read"],
)
def test_brief_answers_while_the_board_is_held_less_than_a_report_waits(monkeypatch, held_for):
    socket = _install(monkeypatch, held_for)

    out = mcp_work._call_tool_inner("work_brief", {})

    assert not out.startswith("Error:"), f"waits={socket.timeouts}: {out}"
    assert json.loads(out)["item_id"] == "it_00c0ffee"


def test_brief_wait_is_never_below_a_report_post_or_the_ledger_read(monkeypatch):
    socket = _install(monkeypatch, 0.0)

    mcp_work._call_tool_inner("work_brief", {})

    assert socket.timeouts, "the brief made no request"
    assert min(socket.timeouts) >= mcp_work_once.POST_TIMEOUT_S
    assert min(socket.timeouts) >= mcp_work._LEDGER_READ_TIMEOUT_S


def test_brief_still_reports_a_board_held_past_its_wait(monkeypatch):
    _install(monkeypatch, mcp_work._LEDGER_READ_TIMEOUT_S + 1)

    out = mcp_work._call_tool_inner("work_brief", {})

    assert out.startswith("Error: could not read your work brief")
