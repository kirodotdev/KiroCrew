"""A conductor's ``session_broadcast`` hands each waiting worker's item back, as a send does.

``session_send`` from a work-ledger conductor to a worker it bound stamps the
item's ``decide`` (``work_ledger_handback``): a ``blocked`` / ``question`` item goes
back to the worker, and a steer after ``done`` lets the worker's next ``done``
wake the conductor instead of reading as a repeat (``ledger_wake.repeats_status``).
The goal-conductor skill sends a fleet's relays with ``session_broadcast``
(``references/worker-debate.md``, ``references/round-close.md``), and the spec says
a broadcast "calls ``send_to_target`` once per target, so every bound above holds
per delivery unchanged". These tests drive the real broadcast route and the real
``broadcast_to_targets`` over a real board, with only the delivery itself stubbed.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request
from chat_test_helpers import _make_state

from kiro_crew import ledger_wake
from kiro_crew import work_ledger as wl
from kiro_crew.dashboard import session_control as sc
from kiro_crew.dashboard.handlers import session_control as send_routes
from kiro_crew.dashboard.handlers import work_ledger as routes
from kiro_crew.dashboard.session_control_parts import session_messaging

CONDUCTOR = "chat-41-conductor"
WORKERS = ("chat-42-worker", "chat-43-worker")


class _Slot:
    def __init__(self, created_by: str = "") -> None:
        self._created_by = created_by
        self.workspace = "default"
        self.running = False


def _req(path: str, body: dict[str, Any], sk: str, state: Any) -> web.Request:
    app = web.Application()
    app["state"] = state
    req = make_mocked_request("POST", path, app=app, headers={"X-Session-Key": sk})
    req["internal_auth"] = True
    req.json = AsyncMock(return_value=body)  # type: ignore[method-assign]
    return req


def _ledger_state(slots: dict[str, _Slot]) -> Any:
    state = MagicMock()
    state.get_slot = MagicMock(side_effect=lambda key: slots.get(key))
    return state


async def _board(tmp_path, monkeypatch, recorded: list[dict[str, Any]]) -> dict[str, str]:
    """goal + one item per worker, each bound and reporting ``done``, through the real routes."""
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    routes._BOARD_LOCKS._locks.clear()

    async def _recognized(*a: Any, **k: Any) -> None:
        return None

    monkeypatch.setattr(routes, "_recognize_session", _recognized)
    monkeypatch.setattr(routes, "_is_restricted_session", lambda *a: False)
    monkeypatch.setattr(routes, "reaches_a_channel", lambda state, sk: False)
    monkeypatch.setattr(routes.crew_log_emit, "enabled", lambda: True)
    monkeypatch.setattr(routes, "unit_for_session_key", lambda sessions, key: f"unit:{key}")

    def _capture(unit: str, data: dict[str, Any]) -> bool:
        recorded.append(data)
        return True

    monkeypatch.setattr(routes.crew_log_emit, "on_work_recorded", _capture)
    slots = {worker: _Slot(created_by=CONDUCTOR) for worker in WORKERS}
    ledger_state = _ledger_state(slots)

    async def record(body: dict[str, Any]) -> dict[str, Any]:
        resp = await routes.api_work_ledger_record(
            _req("/api/work-ledger/record", body, CONDUCTOR, ledger_state)
        )
        assert resp.status == 200, resp.text
        return json.loads(resp.text or "")

    await record({"action": "goal", "goal": "settle the design question", "round": 1})
    items: dict[str, str] = {}
    for worker in WORKERS:
        created = await record(
            {
                "action": "create",
                "title": f"round 1 for {worker}",
                "acceptance": {"kind": "file_exists", "path": f"/x/{worker}.md"},
            }
        )
        item_id = created["item"]["item_id"]
        await record({"action": "bind", "item_id": item_id, "worker_session_key": worker})
        items[worker] = item_id
    return items


async def _report(worker: str, body: dict[str, Any]) -> None:
    slots = {w: _Slot(created_by=CONDUCTOR) for w in WORKERS}
    resp = await routes.api_work_report(
        _req("/api/work-ledger/report", body, worker, _ledger_state(slots))
    )
    assert resp.status == 200, resp.text


async def _broadcast(
    tmp_path,
    monkeypatch,
    message: str,
    targets: tuple[str, ...] = WORKERS,
    on_delivered: Any = None,
) -> dict[str, Any]:
    """The real broadcast route and ``broadcast_to_targets``; each delivery steers."""
    monkeypatch.setattr(sc, "session_control_enabled", lambda: True)
    state = _make_state(tmp_path)
    state.get_or_create_slot(CONDUCTOR)
    for worker in WORKERS:
        state.get_or_create_slot(worker)._created_by = CONDUCTOR
    delivered: list[str] = []

    async def _deliver(state: Any, **kwargs: Any) -> dict[str, Any]:
        delivered.append(kwargs["target"])
        if on_delivered is not None:
            on_delivered()
        return {"ok": True, "target": kwargs["target"], "started": False, "steered": True}

    monkeypatch.setattr(sc, "send_to_target", _deliver)

    async def _scope(request: Any, operation: str) -> tuple[Any, Any]:
        return None, None

    monkeypatch.setattr(send_routes, "internal_memory_scope", _scope)
    resp = await send_routes.api_session_control_broadcast(
        _req(
            "/api/session-control/broadcast",
            {"message": message, "mode": "steer", "targets": list(targets)},
            CONDUCTOR,
            state,
        )
    )
    assert resp.status == 200, resp.text
    out = json.loads(resp.text or "")
    assert delivered == list(targets)
    assert out["delivered"] == len(targets)
    return out


def _newest_done_repeats(item_id: str) -> bool:
    """``ledger_wake.repeats_status`` over the real event log, on the newest report."""
    events = wl.read_events(CONDUCTOR, item_id)
    newest = max(i for i, e in enumerate(events) if e.kind == "report")
    before = events[newest - 1]
    return ledger_wake.repeats_status(before.kind, before.status, events[newest].status)


@pytest.mark.asyncio
async def test_a_broadcast_relay_after_done_makes_each_next_done_wake(tmp_path, monkeypatch):
    """The debate round: every participant reports ``done``, the conductor relays the
    next round with ``session_broadcast mode: steer``, and each participant's next
    ``done`` must wake the conductor. Without a ``decide`` stamp between them the
    second ``done`` reads as a repeat and the conductor is never woken for it."""
    recorded: list[dict[str, Any]] = []
    items = await _board(tmp_path, monkeypatch, recorded)
    for worker in WORKERS:
        await _report(
            worker,
            {"status": "done", "summary": "round 1 written", "artifacts": {"commit": "abc123"}},
        )

    relay = "round 2: answer critic ids C1-C3 in round-2-a.md, then report done"
    await _broadcast(tmp_path, monkeypatch, relay)

    stamped = [d for d in recorded if d.get("action") == "decide"]
    assert len(stamped) == len(WORKERS)
    for worker, item_id in items.items():
        item = wl.read_work_item(CONDUCTOR, item_id)
        assert item is not None and item.decision == relay and item.decided_at is not None
        await _report(
            worker,
            {"status": "done", "summary": "round 2 written", "artifacts": {"commit": "def456"}},
        )
        assert _newest_done_repeats(item_id) is False


@pytest.mark.asyncio
async def test_a_broadcast_answer_hands_a_blocked_item_back(tmp_path, monkeypatch):
    """Two workers blocked on the same missing fact, answered with one broadcast:
    each item goes back to its worker, as two ``session_send`` answers would."""
    recorded: list[dict[str, Any]] = []
    items = await _board(tmp_path, monkeypatch, recorded)
    for worker in WORKERS:
        await _report(worker, {"status": "blocked", "summary": "which base branch?"})

    answer = "base on release-12, not main"
    await _broadcast(tmp_path, monkeypatch, answer)

    assert len([d for d in recorded if d.get("action") == "decide"]) == len(WORKERS)
    for item_id in items.values():
        item = wl.read_work_item(CONDUCTOR, item_id)
        assert item is not None and item.decision == answer and item.decided_at is not None


@pytest.mark.asyncio
async def test_a_broadcast_to_working_items_writes_no_decision(tmp_path, monkeypatch):
    """An ordinary fleet note to workers that wait on nobody stamps nothing, as a send."""
    recorded: list[dict[str, Any]] = []
    items = await _board(tmp_path, monkeypatch, recorded)
    for worker in WORKERS:
        await _report(worker, {"status": "progress", "summary": "drafting"})

    await _broadcast(tmp_path, monkeypatch, "the base moved; rebase before you push")

    assert [d for d in recorded if d.get("action") == "decide"] == []
    for item_id in items.values():
        item = wl.read_work_item(CONDUCTOR, item_id)
        assert item is not None and not item.decision


@pytest.mark.asyncio
@pytest.mark.parametrize("stuck", ["read", "stamp"])
async def test_stuck_handback_bookkeeping_stays_inside_the_broadcast_budget(
    tmp_path, monkeypatch, stuck
):
    """A hand-back read or stamp that never returns (a board lock another write
    holds) is cut off at the broadcast's own budget, so the report still comes
    back with the delivery row. A cut-off stamp is left to finish, not cancelled
    half-committed."""
    worker = WORKERS[0]
    left = 0.01
    released = asyncio.Event()
    stamped: list[str] = []
    stamp_tasks: list["asyncio.Task[Any]"] = []

    async def _read(caller_key: str, target_key: str) -> str:
        if stuck == "read":
            await released.wait()
        return target_key

    async def _stamp(state: Any, handback: str, delivered_to: str, message: str) -> bool:
        task = asyncio.current_task()
        assert task is not None
        stamp_tasks.append(task)
        if stuck == "stamp":
            await released.wait()
        stamped.append(handback)
        return True

    monkeypatch.setattr(routes, "read_send_handback", _read)
    monkeypatch.setattr(routes, "stamp_send_handback", _stamp)
    budget = session_messaging.BROADCAST_DELIVERY_BUDGET_SECS
    allowance = session_messaging.BROADCAST_TARGET_ALLOWANCE_SECS
    # The first read is the broadcast's start; every later one is ``now``. A stuck
    # read starts with ``left`` seconds beyond one allowance, a stuck stamp with
    # ``left`` seconds of budget once its delivery has landed.
    now = [budget - allowance - left if stuck == "read" else 0.0]
    ticks = iter([0.0])
    monkeypatch.setattr(
        session_messaging,
        "time",
        SimpleNamespace(monotonic=lambda: next(ticks, now[0])),
        raising=False,
    )

    def _delivered() -> None:
        if stuck == "stamp":
            now[0] = budget - left

    out = await asyncio.wait_for(
        _broadcast(tmp_path, monkeypatch, "rebase", targets=(worker,), on_delivered=_delivered),
        timeout=allowance,
    )

    assert [row["ok"] for row in out["results"]] == [True]
    assert stamped == []
    released.set()
    if stuck == "stamp":
        assert len(stamp_tasks) == 1 and not stamp_tasks[0].cancelled()
        assert await asyncio.wait_for(stamp_tasks[0], timeout=allowance) is True
        assert stamped == [worker]
    else:
        assert stamp_tasks == []
