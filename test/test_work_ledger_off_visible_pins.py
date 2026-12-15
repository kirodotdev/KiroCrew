"""With the Runtime Fabric off, what a user or a log sees of the work ledger is main's.

Each pin reads one surface whose fabric part sits behind a seam: the read's body, the
header a client is shown, the open-item cap, the evaluator's path screen, the death
report's repeat rule and ``work_dispatch``'s create and reply. Every expected value
is main's (B=41b3bb88f3c), and this file passes unchanged on main's tree.
"""

from __future__ import annotations

import json

import pytest
from mcp_dashboard_folders_helpers import _call
from test_work_ledger_tools import (  # noqa: F401 - the autouse fixtures register by import
    CONDUCTOR_A,
    _clean_slots,
    _isolated_home,
    _open_route,
    _read,
    _record,
    two_by_two,
)

from kiro_crew import conductor_wake, mcp_session_once, mcp_work
from kiro_crew import work_ledger as wl

#: B=41b3bb88f3c value: the top-level keys of a plain ``GET /api/work-ledger``.
MAINS_READ_KEYS = ["accept_batch", "conductor", "items"]

#: B=41b3bb88f3c value: the header keys a client is shown.
MAINS_CONDUCTOR_KEYS = [
    "concurrency_cap",
    "created_at",
    "created_total",
    "depth",
    "generation",
    "goal",
    "goal_id",
    "goal_items_base",
    "goal_items_used",
    "goal_version",
    "max_depth",
    "parent_item",
    "recorded_at",
    "round",
    "round_started_at",
    "schema",
    "slot_key",
]


@pytest.fixture(autouse=True)
def _no_resend_pause(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    _floor_monkeypatch.setattr(mcp_session_once, "LOST_REPLY_PAUSE_SECS", 0.0)


@pytest.mark.asyncio
async def test_off_a_plain_read_answers_mains_body():
    await two_by_two()
    status, reply = await _read(CONDUCTOR_A)
    assert status == 200
    assert sorted(reply) == MAINS_READ_KEYS
    assert sorted(reply["conductor"]) == MAINS_CONDUCTOR_KEYS


@pytest.mark.asyncio
async def test_off_a_header_an_on_run_marked_shows_no_mark_to_a_client(monkeypatch):
    """An on run stores ``concurrency_cap_set`` in the header; off, no reply shows it."""
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    await two_by_two()
    header = wl.conductor_dir(CONDUCTOR_A) / wl._CONDUCTOR_FILE
    raw = json.loads(header.read_text("utf-8"))
    header.write_text(json.dumps({**raw, "concurrency_cap_set": True}), encoding="utf-8")
    _status, reply = await _read(CONDUCTOR_A)
    assert sorted(reply["conductor"]) == MAINS_CONDUCTOR_KEYS
    status, written = await _record(CONDUCTOR_A, {"action": "goal", "goal": "g2"})
    assert status == 200
    assert "concurrency_cap_set" not in written["conductor"]


def test_off_the_open_item_cap_is_thirty_two_on_a_board_with_no_goal(monkeypatch):
    """No goal is recorded, so the goal's concurrency cap cannot refuse first."""
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    wl.ensure_conductor(CONDUCTOR_A, depth=0, parent_item=None)
    for index in range(32):
        wl.apply_conductor_action(CONDUCTOR_A, "create", title=f"t{index}", acceptance={})
    with pytest.raises(wl.WorkLedgerError) as caught:
        wl.apply_conductor_action(CONDUCTOR_A, "create", title="one too many", acceptance={})
    # B=41b3bb88f3c value: the open-item refusal
    assert caught.value.code == wl.CODE_ITEM_CAP_EXCEEDED
    assert "the cap is 32" in str(caught.value)


def test_off_a_relative_file_path_is_not_refused_for_being_relative(monkeypatch):
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    item = {"id": "a", "accept": {"kind": "file", "path": "notes/out.txt"}}
    _screened, refused = mcp_work._screen_file_item(item)
    # B=41b3bb88f3c value: main has no relative-path refusal
    assert refused is None or "relative path" not in refused["evidence"]


def test_off_a_death_report_after_the_same_wait_repeats_as_on_main(monkeypatch):
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    death = "Automatic resume gave up after 3 tries. The worker is stopped."
    item = {
        "events": [
            {"kind": "report", "status": "blocked", "text": "waiting on CI"},
            {"kind": "report", "status": "blocked", "text": death},
        ]
    }
    # B=41b3bb88f3c value: a blocked after a blocked repeats, whatever its text
    assert conductor_wake._repeats_status(item) is True


def test_off_work_dispatch_sends_mains_create_and_says_nothing_of_mcp_servers(monkeypatch):
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    item = "it_0000abcd"
    record = "POST /api/work-ledger/record"
    create = "POST /api/session-control/create"
    worker = "chat-9-900"

    def _ledger(req):  # type: ignore[no-untyped-def]
        return {"action": req.body["action"], "item": {"item_id": item}}

    routes = {
        "GET /api/chat/slots": [{"key": "chat-1-100", "title": "C", "agent": "kirocrew-conductor"}],
        record: _ledger,
        create: {"target": worker, "title": "t", "mcp_servers_note": "NOTE-TEXT"},
        "POST /api/session-control/close": {"target": worker},
        "POST /api/session-control/send": {"target": worker, "started": True},
    }
    args = {
        "title": "Fix the flaky test",
        "acceptance": {"kind": "pr_checks", "pr": "TBD", "repo": "o/r"},
        "agent": "kirocrew-worker",
        "agent_kind": "template",
        "seed": "Call work_brief first.",
    }
    out, dash = _call("work_dispatch", args, routes)
    (sent,) = dash.sent(create)
    # B=41b3bb88f3c value: the create's fields
    assert sorted(sent.body) == ["agent", "agent_kind", "request_attempt", "request_id", "title"]
    # B=41b3bb88f3c value: the reply, with no MCP servers line
    assert out == (
        f"📌 Dispatched item `{item}` to `{worker}`: created, opened, bound, and seeded "
        f"(started a turn).\nitem_id={item} worker_session_key={worker} patrol=unknown. "
        "No patrol runs on your session. Arm one yourself with monitor_start "
        'watch="work-ledger" before you end this turn, or your workers\' reports go unread.'
    )


class _Reached(Exception):
    """The wake went past the slot checks to build its turn."""


class _Loop:
    id = "loop-1"

    @property
    def cycle_count(self) -> int:
        raise _Reached


@pytest.mark.asyncio
async def test_off_a_running_slot_does_not_refuse_the_wake_at_the_slot_checks(monkeypatch):
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    from types import SimpleNamespace

    from kiro_crew.slack.gateway_runtime import nudge_dashboard_fire

    async def _admits(_loop, _slot):  # type: ignore[no-untyped-def]
        return True

    orch = SimpleNamespace(_dashboard_mode_admits=_admits, _work_ledger_wake_loop=lambda *_: None)
    slot = SimpleNamespace(key="dashboard:chat-1-100", running=True)
    # B=41b3bb88f3c value: main checks only Pause all here, so a running slot goes on
    with pytest.raises(_Reached):
        await nudge_dashboard_fire._start_dashboard_wake_turn(
            orch, _Loop(), slot, None, "tagged", "visible", None, 0
        )


#: A header an on run wrote: fixed fields, its goal cap 8 marked as set.
_MARKED_HEADER = {
    "schema": 1,
    "slot_key": "chat-1-1",
    "goal": "g",
    "round": 1,
    "depth": 0,
    "parent_item": None,
    "created_at": "2026-12-14T00:00:00+00:00",
    "generation": "0123456789abcdef",
    "goal_version": 1,
    "recorded_at": "",
    "created_total": 0,
    "concurrency_cap": 8,
    "concurrency_cap_set": True,
    "goal_items_base": 0,
    "goal_id": "fedcba9876543210",
    "round_started_at": "2026-12-14T00:00:00+00:00",
}


_MAINS_LEDGER_DIGEST_SCRIPT = """
import json, sys
from kiro_crew import work_ledger as wl
from kiro_crew.dashboard.warm_task_brief_inputs import ledger_digest
print(ledger_digest(wl.ConductorRecord.from_dict(json.loads(sys.argv[1])), [], {}))
"""


def test_off_the_welcome_digest_of_a_marked_header_is_mains(monkeypatch, tmp_path):
    """The warm brief hashes the header as a reader gets it; off, the mark is not in it."""
    from runtime_fabric_main_parent import main_value

    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    from kiro_crew.dashboard.warm_task_brief_inputs import ledger_digest

    record = wl.ConductorRecord.from_dict(_MARKED_HEADER)
    # main a0c32180523 value: ledger_digest of this header, the mark dropped by from_dict
    pin = "8570b73f223410aa35ab487b08c0b5b99cc684dcfcab7d6776190f10fcec6ccb"
    header = json.dumps(_MARKED_HEADER)
    ours = ledger_digest(record, [], {})
    assert ours == main_value(
        tmp_path, _MAINS_LEDGER_DIGEST_SCRIPT, pin, header, ours=ours, what="welcome digest"
    )
    assert "concurrency_cap_set" not in record.to_dict()
