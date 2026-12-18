"""A grant on an execution record: the record is the grant, its answer comes after.

Pinned for ``work_grant_mcp``: the worker's record is the commit and nothing takes it
back; the ``decide`` after it only answers the worker's question, and the next grant
call writes an answer a failure, a cancel or a crash lost. For
``spawn_continue(mcp_servers=)``: a cancelled dispatch takes its grant back and
re-raises, also under a second cancel; a raise still does; off, nothing is granted.
Every wait is bounded; no clock is read.
"""

from __future__ import annotations

import asyncio
import contextlib
import threading
from typing import Any

import pytest
from handlers_messaging_coverage_helpers import _Req, _run, _state
from test_continue_mcp_route import _mgr
from test_continue_mcp_route import grants as _grants_fixture  # noqa: F401 - by name below
from test_work_grant_mcp import (  # noqa: F401 - the world and its fixtures
    CONDUCTOR,
    WORKER_KEY,
    _grant,
    _open_item,
    _world,
    delivered,
    records,
)

from kiro_crew import work_ledger as wl

pytestmark = pytest.mark.usefixtures("runtime_fabric_on", "delivered")

_WAIT = 10.0


class _Gate:
    """A thread-side stop: ``hold`` blocks its thread until the test lets it go; the
    loop learns of ``hold`` and ``leave`` through loop events, never a parked thread."""

    def __init__(self) -> None:
        self._loop = asyncio.get_running_loop()
        self._entered = asyncio.Event()
        self._left = asyncio.Event()
        self.release = threading.Event()

    def hold(self) -> None:
        self._loop.call_soon_threadsafe(self._entered.set)
        self.release.wait(_WAIT)

    def leave(self) -> None:
        self._loop.call_soon_threadsafe(self._left.set)

    async def reached(self) -> None:
        await asyncio.wait_for(self._entered.wait(), _WAIT)

    async def gone(self) -> None:
        await asyncio.wait_for(self._left.wait(), _WAIT)


# ── the continue route: the grant's other caller ──────────────────────


@pytest.fixture
def continue_grants(request):
    """``test_continue_mcp_route``'s recorded grant and undo."""
    return request.getfixturevalue("_grants_fixture")


def _continue_cancelled(mgr: Any) -> None:
    import kiro_crew.dashboard.handlers.messaging as mod

    mgr.continue_conversation.side_effect = asyncio.CancelledError
    req = _Req(_state(subagents=mgr), {"task": "x", "mcp_servers": ["slack"]})
    req.match_info = {"agent_id": "conv1"}
    with pytest.raises(asyncio.CancelledError):
        _run(mod.api_spawn_continue, req)


def test_a_cancel_in_the_continues_dispatch_takes_the_grant_back(continue_grants):
    _continue_cancelled(_mgr())

    assert (continue_grants["granted"], continue_grants["undone"]) == (1, 1)


def test_a_raise_in_the_continues_dispatch_still_takes_it_back_once(continue_grants):
    import kiro_crew.dashboard.handlers.messaging as mod

    mgr = _mgr()
    mgr.continue_conversation.side_effect = RuntimeError("dispatch broke")
    req = _Req(_state(subagents=mgr), {"task": "x", "mcp_servers": ["slack"]})
    req.match_info = {"agent_id": "conv1"}

    resp = _run(mod.api_spawn_continue, req)

    assert resp.status == 503 and continue_grants["undone"] == 1


def test_with_the_switch_off_a_cancelled_continue_grants_and_undoes_nothing(
    continue_grants, monkeypatch
):
    monkeypatch.delenv("KIROCREW_RUNTIME_FABRIC", raising=False)

    _continue_cancelled(_mgr())

    assert (continue_grants["granted"], continue_grants["undone"]) == (0, 0)


@pytest.mark.asyncio
async def test_a_repeated_cancel_does_not_cut_the_continues_put_back(monkeypatch):
    import kiro_crew.dashboard.handlers.messaging as mod
    from kiro_crew.dashboard import continue_mcp_grant

    gate = _Gate()
    undone: list[str] = []

    from kiro_crew import mcp_grant_record

    async def grant(state, raw, conv_id, parent):
        return object(), {"mcp_servers_added": list(raw)}, None

    def restore(conv_key: str, done: Any) -> None:
        gate.hold()
        undone.append(conv_key)
        gate.leave()

    monkeypatch.setattr(continue_mcp_grant, "grant_for_continue", grant)
    monkeypatch.setattr(mcp_grant_record, "restore", restore)
    mgr = _mgr()
    mgr.continue_conversation.side_effect = asyncio.CancelledError
    req = _Req(_state(subagents=mgr), {"task": "x", "mcp_servers": ["slack"]})
    req.match_info = {"agent_id": "conv1"}
    task = asyncio.ensure_future(mod.api_spawn_continue(req))
    await gate.reached()
    task.cancel()  # the second cancel, while the put-back runs
    gate.release.set()
    with contextlib.suppress(asyncio.CancelledError):
        await asyncio.wait_for(task, _WAIT)

    await gate.gone()
    assert task.cancelled() and undone == ["subagent:conv1"]


# ── work_grant_mcp: one store, one answer after it ───────────────────


@pytest.fixture
def recs(request):
    """``test_work_grant_mcp``'s worker records, by another name (its import is the fixture)."""
    return request.getfixturevalue("records")


def _asked() -> str:
    item_id = _open_item()
    wl.apply_worker_report(CONDUCTOR, item_id, status="question", summary="need slack")
    return item_id


def _answered(item_id: str) -> bool:
    return wl._decided_after_report(wl.read_work_item(CONDUCTOR, item_id)) is not None


@pytest.mark.asyncio
async def test_a_grant_answers_the_workers_question(recs):
    item_id = _asked()

    status, body = await _grant({"item_id": item_id, "servers": ["slack"]})

    assert status == 200 and "note" not in body, body
    assert recs.by_key[WORKER_KEY].mcp_granted == ("slack",) and _answered(item_id)


@pytest.mark.asyncio
async def test_a_lost_answer_is_written_by_the_next_grant_call(recs, monkeypatch):
    """A cancel or a crash between the record write and the answer reads as this."""
    item_id = _asked()
    real = wl.apply_conductor_action
    with monkeypatch.context() as lost:
        lost.setattr(wl, "apply_conductor_action", _refuse_write)
        status, body = await _grant({"item_id": item_id, "servers": ["slack"]})
    assert status == 200 and "not recorded" in body["note"], body
    assert recs.by_key[WORKER_KEY].mcp_granted == ("slack",) and not _answered(item_id)
    assert wl.apply_conductor_action is real

    status, body = await _grant({"item_id": item_id, "servers": ["slack"]})

    assert status == 200 and body["already_granted"] == ["slack"] and "note" not in body, body
    assert _answered(item_id)
    assert "Granted MCP servers: slack" in wl.read_work_item(CONDUCTOR, item_id).decision


@pytest.mark.asyncio
async def test_an_answered_retry_writes_nothing(recs):
    item_id = _asked()
    await _grant({"item_id": item_id, "servers": ["slack"]})
    decision = wl.read_work_item(CONDUCTOR, item_id).decision

    status, body = await _grant({"item_id": item_id, "servers": ["slack"]})

    assert status == 200 and body["servers_added"] == [], body
    assert wl.read_work_item(CONDUCTOR, item_id).decision == decision


def _refuse_write(*a: Any, **k: Any) -> Any:
    raise wl.WorkLedgerError("disk full", code="io_error")
