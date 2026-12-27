"""``session_broadcast`` hands each bound worker's waiting item back, as ``session_send`` does.

A conductor's ``session_send`` to a worker it bound records the conductor's
``decide`` on that worker's item (``work_ledger_handback``): a ``blocked`` item goes
back to its worker, and a steer after ``done`` lets the worker's next ``done`` wake
the conductor instead of reading as a repeat (``ledger_wake.repeats_status``). A
broadcast delivers through the same ``send_to_target`` once per target, so it makes
the same hand-back per target. The route cases drive the real broadcast route and
``broadcast_to_targets`` over a real board with two bound workers; only the delivery
itself is stubbed.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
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
from kiro_crew.testing.wait import await_until

CONDUCTOR = "chat-51-conductor"
WORKERS = ("chat-52-worker", "chat-53-worker")
ANSWER = "base it on the release branch, not main"


class _Slot:
    """The slot fields the work-ledger routes read for a worker."""

    def __init__(self) -> None:
        self._created_by = CONDUCTOR
        self.workspace = "default"
        self.running = False


def _req(path: str, body: dict[str, Any], sk: str, state: Any) -> web.Request:
    app = web.Application()
    app["state"] = state
    req = make_mocked_request("POST", path, app=app, headers={"X-Session-Key": sk})
    req["internal_auth"] = True
    req.json = AsyncMock(return_value=body)  # type: ignore[method-assign]
    return req


def _ledger_state() -> Any:
    slots = {worker: _Slot() for worker in WORKERS}
    state = MagicMock()
    state.get_slot = MagicMock(side_effect=lambda key: slots.get(key))
    return state


async def _report(worker: str, body: dict[str, Any]) -> None:
    resp = await routes.api_work_report(
        _req("/api/work-ledger/report", body, worker, _ledger_state())
    )
    assert resp.status == 200, resp.text


async def _board(
    tmp_path, monkeypatch, first_report: dict[str, Any]
) -> tuple[dict[str, str], list[dict[str, Any]]]:
    """A goal and one bound item per worker, each worker filing *first_report*.

    Through the real record and report routes. Returns each worker's item id and
    the list every recorded work entry lands in."""
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    routes._BOARD_LOCKS._locks.clear()

    async def _recognized(*a: Any, **k: Any) -> None:
        return None

    monkeypatch.setattr(routes, "_recognize_session", _recognized)
    monkeypatch.setattr(routes, "_is_restricted_session", lambda *a: False)
    monkeypatch.setattr(routes, "reaches_a_channel", lambda state, sk: False)
    monkeypatch.setattr(routes.crew_log_emit, "enabled", lambda: True)
    monkeypatch.setattr(routes, "unit_for_session_key", lambda sessions, key: f"unit:{key}")
    recorded: list[dict[str, Any]] = []

    def _capture(unit: str, data: dict[str, Any]) -> bool:
        recorded.append(data)
        return True

    monkeypatch.setattr(routes.crew_log_emit, "on_work_recorded", _capture)
    state = _ledger_state()

    async def record(body: dict[str, Any]) -> dict[str, Any]:
        resp = await routes.api_work_ledger_record(
            _req("/api/work-ledger/record", body, CONDUCTOR, state)
        )
        assert resp.status == 200, resp.text
        return json.loads(resp.text or "")

    await record({"action": "goal", "goal": "ship the release in two stages", "round": 1})
    items: dict[str, str] = {}
    for worker in WORKERS:
        created = await record(
            {
                "action": "create",
                "title": f"stage one for {worker}",
                "acceptance": {"kind": "file_exists", "path": f"/x/{worker}.md"},
            }
        )
        items[worker] = created["item"]["item_id"]
        await record({"action": "bind", "item_id": items[worker], "worker_session_key": worker})
        await _report(worker, first_report)
    return items, recorded


async def _broadcast(
    tmp_path,
    monkeypatch,
    message: str,
    refused: tuple[str, ...] = (),
    on_deliver: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """The real broadcast route to both workers, each delivery stubbed as a steer.

    A worker in *refused* answers with the refusal its gate would return.
    *on_deliver* runs with each target while its message is in flight."""
    monkeypatch.setattr(sc, "session_control_enabled", lambda: True)
    state = _make_state(tmp_path)
    state.get_or_create_slot(CONDUCTOR)
    for worker in WORKERS:
        state.get_or_create_slot(worker)._created_by = CONDUCTOR

    async def _deliver(_state: Any, **kwargs: Any) -> dict[str, Any]:
        if kwargs["target"] in refused:
            raise sc.SessionControlError("the target is closing", code="target_closing")
        if on_deliver is not None:
            on_deliver(kwargs["target"])
        return {"ok": True, "target": kwargs["target"], "started": False, "steered": True}

    monkeypatch.setattr(sc, "send_to_target", _deliver)

    async def _scope(request: Any, operation: str) -> tuple[Any, Any]:
        return None, None

    monkeypatch.setattr(send_routes, "internal_memory_scope", _scope)
    resp = await send_routes.api_session_control_broadcast(
        _req(
            "/api/session-control/broadcast",
            {"message": message, "mode": "steer", "targets": list(WORKERS)},
            CONDUCTOR,
            state,
        )
    )
    assert resp.status == 200, resp.text
    return json.loads(resp.text or "")


def _decides(recorded: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [d for d in recorded if d.get("action") == "decide"]


def _newest_done_repeats(item_id: str) -> bool:
    """``ledger_wake.repeats_status`` on the newest report and the event before it."""
    events = wl.read_events(CONDUCTOR, item_id)
    newest = max(i for i, e in enumerate(events) if e.kind == "report")
    before = events[newest - 1]
    return ledger_wake.repeats_status(before.kind, before.status, events[newest].status)


@pytest.mark.asyncio
async def test_a_broadcast_relay_after_done_lets_each_next_done_wake(tmp_path, monkeypatch):
    """Both workers report ``done`` and the conductor relays the next stage to both in
    one broadcast: each worker's next ``done`` then follows a conductor write, so the
    wake gate reads it as news, as it would after a ``session_send`` relay."""
    items, recorded = await _board(
        tmp_path, monkeypatch, {"status": "done", "summary": "stage one", "artifacts": {"c": "1"}}
    )

    relay = "stage two: run the migration on staging, then report done"
    out = await _broadcast(tmp_path, monkeypatch, relay)

    assert out["delivered"] == len(WORKERS)
    assert len(_decides(recorded)) == len(WORKERS)
    for worker, item_id in items.items():
        await _report(worker, {"status": "done", "summary": "stage two", "artifacts": {"c": "2"}})
        assert _newest_done_repeats(item_id) is False


@pytest.mark.asyncio
async def test_a_broadcast_answer_hands_each_blocked_item_back(tmp_path, monkeypatch):
    """Two workers blocked on the same question, answered by one broadcast: each item
    carries the answer as its decision, as two ``session_send`` answers would."""
    items, recorded = await _board(
        tmp_path, monkeypatch, {"status": "blocked", "summary": "which base branch?"}
    )

    await _broadcast(tmp_path, monkeypatch, ANSWER)

    assert len(_decides(recorded)) == len(WORKERS)
    for item_id in items.values():
        item = wl.read_work_item(CONDUCTOR, item_id)
        assert item is not None
        assert item.decision == ANSWER and item.decided_at is not None


@pytest.mark.parametrize(
    ("first", "kept"),
    [("[hold] waits for the other stage to merge", ANSWER), ("go ahead", "go ahead")],
)
@pytest.mark.asyncio
async def test_a_message_to_a_held_worker_ends_the_hold(tmp_path, monkeypatch, first, kept):
    """A hold keeps the move with the conductor, so a message to the held worker is
    the conductor resuming it and stamps the hand-back. An ordinary answer is not
    replaced by a later message: one answer per report."""
    items, _recorded = await _board(
        tmp_path, monkeypatch, {"status": "blocked", "summary": "waits for the other stage"}
    )
    for item_id in items.values():
        wl.apply_conductor_action(CONDUCTOR, "decide", item_id=item_id, decision=first)

    await _broadcast(tmp_path, monkeypatch, ANSWER)

    for item_id in items.values():
        item = wl.read_work_item(CONDUCTOR, item_id)
        assert item is not None
        assert item.decision == kept
        assert wl._worker_owns_next_move(item) is True


@pytest.mark.asyncio
async def test_a_hold_recorded_while_a_message_is_in_flight_stays(tmp_path, monkeypatch):
    """The stamp answers what the conductor saw before delivery. A hold the conductor
    records while the message is in flight is newer than that message, so the stamp
    leaves the hold in place."""
    hold = "[hold] waits for the other stage to merge"
    items, recorded = await _board(
        tmp_path, monkeypatch, {"status": "blocked", "summary": "waits for the other stage"}
    )

    def _hold(target: str) -> None:
        wl.apply_conductor_action(CONDUCTOR, "decide", item_id=items[target], decision=hold)

    await _broadcast(tmp_path, monkeypatch, ANSWER, on_deliver=_hold)

    assert _decides(recorded) == []
    for item_id in items.values():
        item = wl.read_work_item(CONDUCTOR, item_id)
        assert item is not None
        assert item.decision == hold
        assert wl._is_held(item) is True


@pytest.mark.asyncio
async def test_a_refused_delivery_hands_its_item_nothing(tmp_path, monkeypatch):
    """Only a delivery that succeeded is a hand-back: the worker the broadcast never
    reached keeps its item waiting on the conductor."""
    items, recorded = await _board(
        tmp_path, monkeypatch, {"status": "blocked", "summary": "which base branch?"}
    )
    reached, missed = WORKERS

    out = await _broadcast(tmp_path, monkeypatch, ANSWER, refused=(missed,))

    assert [(row["target"], row["ok"]) for row in out["results"]] == [
        (reached, True),
        (missed, False),
    ]
    assert [d["item_id"] for d in _decides(recorded)] == [items[reached]]
    item = wl.read_work_item(CONDUCTOR, items[missed])
    assert item is not None
    assert item.status == "blocked" and item.decided_at is None


@pytest.mark.asyncio
async def test_a_stamp_past_the_budget_finishes_after_the_report(tmp_path, monkeypatch):
    """A stamp still writing when the delivery budget runs out does not hold the
    report back, and it is left to finish rather than cancelled partway."""
    monkeypatch.setattr(sc, "session_control_enabled", lambda: True)
    state = _make_state(tmp_path)
    state.get_or_create_slot(CONDUCTOR)
    worker = WORKERS[0]
    state.get_or_create_slot(worker)._created_by = CONDUCTOR
    now = [0.0]
    monkeypatch.setattr(
        session_messaging, "time", SimpleNamespace(monotonic=lambda: now[0]), raising=False
    )

    async def _deliver(_state: Any, **kwargs: Any) -> dict[str, Any]:
        # The delivery spends the whole budget, so the stamp gets none of it.
        now[0] = session_messaging.BROADCAST_DELIVERY_BUDGET_SECS
        return {"ok": True, "target": kwargs["target"], "started": True, "steered": False}

    monkeypatch.setattr(sc, "send_to_target", _deliver)
    release = asyncio.Event()
    stamps: list[asyncio.Task[Any]] = []
    stamped: list[tuple[Any, str]] = []

    async def _read(target: str) -> str:
        return f"report of {target}"

    async def _stamp(answered: Any, sent: dict[str, Any]) -> bool:
        task = asyncio.current_task()
        assert task is not None
        stamps.append(task)
        await release.wait()
        stamped.append((answered, sent["target"]))
        return True

    out = await await_until(
        asyncio.ensure_future(
            sc.broadcast_to_targets(
                state,
                caller_session_key=CONDUCTOR,
                message="rebase before you push",
                mode="queue",
                targets=[worker],
                before_delivery=_read,
                after_delivery=_stamp,
            )
        ),
        what="the broadcast report while its stamp is held",
    )

    assert [(row["target"], row["ok"]) for row in out["results"]] == [(worker, True)]
    assert stamped == []
    assert len(stamps) == 1 and stamps[0] in state._background_tasks
    release.set()
    assert await await_until(stamps[0], what="the stamp left to finish") is True
    assert stamped == [(f"report of {worker}", worker)]
