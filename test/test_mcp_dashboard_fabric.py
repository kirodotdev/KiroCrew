"""The ``kirocrew-dashboard`` server's runtime-fabric part (``mcp_dashboard_fabric``).

Off, the server is main's: main's table, main's create call and main's texts. On, the
table adds ``work_grant_mcp`` and the batch route, and ``work_dispatch``'s create carries
the item id, waits the create window and the abandoned item keeps the error.
"""

from __future__ import annotations

import sys

import pytest
from mcp_dashboard_folders_helpers import _call

from kiro_crew import mcp_session_once

_ITEM = "it_0000abcd"
_ARGS = {
    "title": "Fix the flaky test",
    "acceptance": {"kind": "pr_checks", "pr": "TBD", "repo": "o/r"},
    "agent": "kirocrew-worker",
    "agent_kind": "template",
    "seed": "Call work_brief first.",
}
_RECORD = "POST /api/work-ledger/record"
_CREATE = "POST /api/session-control/create"


@pytest.fixture(autouse=True)
def _no_resend_pause(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    _floor_monkeypatch.setattr(mcp_session_once, "LOST_REPLY_PAUSE_SECS", 0.0)


def _routes(create: object) -> dict[str, object]:
    def _ledger(req):  # type: ignore[no-untyped-def]
        return {"action": req.body["action"], "item": {"item_id": _ITEM}}

    return {
        "GET /api/chat/slots": [{"key": "chat-1-100", "title": "C", "agent": "kirocrew-conductor"}],
        _RECORD: _ledger,
        _CREATE: create,
    }


def _refused_create() -> tuple[str, list]:
    out, dash = _call("work_dispatch", dict(_ARGS), _routes({"error": "no", "code": "x"}))
    (close,) = [r for r in dash.sent(_RECORD) if r.body["action"] == "close"]
    # B=41b3bb88f3c value: main's decision on an abandoned dispatch
    assert (
        close.body["decision"] == "work_dispatch failed at step session_create; nothing was sent."
    )
    return out, dash.sent(_CREATE)


def test_off_the_table_create_and_cleanup_are_mains() -> None:
    from kiro_crew import mcp_dashboard as md

    assert md._table() is md.TABLE
    assert "work_grant_mcp" not in md.TABLE.names()
    assert "POST /api/work-ledger/dispatch" not in md.TABLE._by_name["work_dispatch"].routes
    _out, creates = _refused_create()
    assert all("ledger_item_id" not in r.body for r in creates)
    assert {r.timeout for r in creates} == {None}
    assert "kiro_crew.mcp_dashboard_fabric" not in sys.modules


@pytest.mark.usefixtures("runtime_fabric_on")
def test_on_the_table_adds_the_grant_row_and_the_batch_route() -> None:
    from kiro_crew import mcp_dashboard as md

    on = md._table()
    assert set(on.names()) - set(md.TABLE.names()) == {"work_grant_mcp"}
    assert "work_grant_mcp" in on.names("strict")
    assert "POST /api/work-ledger/dispatch" in on._by_name["work_dispatch"].routes


@pytest.mark.usefixtures("runtime_fabric_on")
def test_on_the_create_carries_the_item_waits_and_the_item_keeps_the_error() -> None:
    from kiro_crew.mcp_dashboard_fabric import CREATE_TIMEOUT_SECS

    out, dash = _call("work_dispatch", dict(_ARGS), _routes({"error": "no", "code": "x"}))
    creates = dash.sent(_CREATE)
    assert [r.body.get("ledger_item_id") for r in creates] == [_ITEM] * len(creates)
    assert {r.timeout for r in creates} == {CREATE_TIMEOUT_SECS}
    (close,) = [r for r in dash.sent(_RECORD) if r.body["action"] == "close"]
    decision = close.body["decision"]
    assert (
        decision.startswith("work_dispatch failed at step session_create: ") and ": no" in decision
    )
    assert decision.endswith("; nothing was sent.")
