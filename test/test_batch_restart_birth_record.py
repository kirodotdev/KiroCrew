"""A batch start a gateway kill cut before its seed goes on from the worker's birth record.

``test_batch_restart_reseed`` drives the orphan sweep with doubles for the create,
the restore and the send. Here none of the three is one: the batch start's own
``sc.create_session`` writes the worker's birth metadata into the conversation log
on a temp data home, the seed dies where it would enter the worker (``kill -9``: a
``BaseException``), and the next boot is a fresh ``DashboardState`` over the same
log, with no slot flushed and the start queue empty. ``worker_orphans.report_orphans``
hands the item to ``work_dispatch_batch.carry_on``, which restores the worker through
``rehydrate_slot_from_history_async`` and sends its stored seed again through
``sc.send_to_target`` as the conductor. Only what would start a model turn is
recorded instead: the delivery into the restored slot (``session_deliver.deliver``)
and a seeded worker's resume (``worker_recovery.recovery``). The conductor calls with
its history key, as the MCP process does, so the bind and the reseed meet the key's
two spellings. No clock, no sleep.
"""

from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import AsyncMock

import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request
from chat_test_helpers import _make_state
from session_control_helpers import (  # noqa: F401 -- the autouse fixtures register by import
    _agent_resolves,
    _enabled_fixture,
    _fresh_create_budget,
    _fresh_stop_windows,
    _key,
)
from test_batch_restart_real_writes import (  # noqa: F401 - autouse fixtures
    CONDUCTOR,
    UNIT,
    _live_crew_log,
)

from kiro_crew import crew_log as lg
from kiro_crew import session_ledger
from kiro_crew import work_ledger as wl
from kiro_crew.crew_log import CrewLog
from kiro_crew.crew_log import emit as crew_log_emit
from kiro_crew.dashboard import session_deliver
from kiro_crew.dashboard import work_dispatch_batch as batch
from kiro_crew.dashboard import worker_orphans
from kiro_crew.dashboard import worker_recovery as wr
from kiro_crew.dashboard.chat_persistence import rehydrate_slot_from_history_async
from kiro_crew.dashboard.chat_utils import slot_transcript_key
from kiro_crew.dashboard.handlers import work_ledger as routes
from kiro_crew.history import ConversationLog
from kiro_crew.history_files import _sessions_dir

pytestmark = pytest.mark.usefixtures("runtime_fabric_on")


class _Killed(BaseException):
    """``kill -9`` of the gateway: nothing in the process answers it."""


def _lead(state: Any) -> Any:
    """The conductor's live slot, holding its first turn."""
    slot = state.get_or_create_slot(CONDUCTOR)
    slot.messages.append({"role": "user", "content": "run the fleet"})
    return slot


def _kill_at_the_seed(monkeypatch) -> tuple[str, str]:
    """One batch item started by the real create, its gateway killed at the seed.

    The kill lands where the seed would enter the worker (``session_deliver``), past
    the send's own checks. ``(item_id, worker)``: the item is bound to *worker*,
    whose birth record is on disk and whose seed never reached it.
    """
    first = _make_state(_sessions_dir())
    key = _key(_lead(first))

    async def killed(state, slot, text: str, origin: Any, **_kw: Any) -> str:
        raise _Killed

    monkeypatch.setattr(session_deliver, "deliver", killed)
    monkeypatch.setattr(
        routes,
        "unit_for_session_key",
        lambda sessions, k: UNIT if session_ledger.ledger_key(k) == CONDUCTOR else "",
    )
    _agent_resolves(monkeypatch, first.get_slot(CONDUCTOR).workspace)
    CrewLog.create(lg.KIND_SESSION, UNIT, owner="owner", agent="lead", slot=CONDUCTOR)
    app = web.Application()
    app["state"] = first

    def req(path: str, body: dict) -> web.Request:
        r = make_mocked_request("POST", path, app=app, headers={"X-Session-Key": key})
        r["internal_auth"] = True
        r.json = AsyncMock(return_value=body)  # type: ignore[method-assign]
        return r

    async def run() -> None:
        resp = await routes.api_work_ledger_record(
            req("/api/work-ledger/record", {"action": "goal", "goal": "fleet", "round": 1})
        )
        assert resp.status == 200, resp.text
        resp = await routes.api_work_dispatch_batch(
            req(
                "/api/work-ledger/dispatch",
                {
                    "title": "w {{n}}",
                    "acceptance": {"kind": "human_approval"},
                    "agent": "kirocrew-worker",
                    "seed": "do {{n}}",
                    "items": [{"n": "0"}],
                },
            )
        )
        assert resp.status == 200, resp.text
        await asyncio.gather(*list(batch._TASKS))

    try:
        with pytest.raises(_Killed):
            asyncio.run(run())
    finally:
        crew_log_emit.flush()
    (item,) = wl.list_work_items(CONDUCTOR)
    assert item.worker_session_key and item.status is None and not item.decision
    worker = item.worker_session_key
    assert first.conversation_log.get_metadata(slot_transcript_key(worker)), "no birth record"
    return item.item_id, worker


class _Boot:
    """The next start: a fresh state over the same log; the deliveries and resumes it makes."""

    def __init__(self, monkeypatch) -> None:
        self.state = _make_state(_sessions_dir())
        _lead(self.state)
        self.delivered: list[tuple[str, str, Any]] = []
        self.scheduled: list[tuple[str, str]] = []
        monkeypatch.setattr(batch, "STARTS", batch._Starts())
        batch._TASKS.clear()
        monkeypatch.setattr(worker_orphans, "ORPHAN_GRACE_SECS", 0.0)
        monkeypatch.setattr(session_deliver, "deliver", self.deliver)
        boot = self

        class _Rec:
            def schedule(self, name: str, reason: str, detail: str, delay: float) -> None:
                boot.scheduled.append((name, reason))

        monkeypatch.setattr(wr, "recovery", lambda state: _Rec())

    async def deliver(self, state, slot, text: str, origin: Any, **_kw: Any) -> str:
        self.delivered.append((slot.key, text, origin))
        return session_deliver.DELIVERED_TURN

    def sweep(self) -> int:
        """``resume_after_start``'s last two steps: the orphan sweep, then the start pass."""

        async def run() -> int:
            told = await worker_orphans.report_orphans(self.state)
            await batch.restart_unstarted(self.state)
            await asyncio.gather(*list(batch._TASKS))
            return told

        try:
            return asyncio.run(run())
        finally:
            crew_log_emit.flush()


def _starts(item_id: str) -> int:
    return batch.start_counts(wl.conductor_dir(CONDUCTOR))[item_id]


@pytest.mark.parametrize("worker_back", [False, True], ids=["session-gone", "session-unseeded"])
def test_a_batch_start_the_kill_cut_is_carried_on_from_its_birth_record(
    monkeypatch, worker_back
) -> None:
    item_id, worker = _kill_at_the_seed(monkeypatch)
    boot = _Boot(monkeypatch)
    assert worker not in boot.state._slots, "a fresh process starts with an empty slot table"
    if worker_back:  # restored at the boot (its open-slot row was flushed), with no row
        assert asyncio.run(rehydrate_slot_from_history_async(boot.state, worker)) is not None
    assert boot.sweep() == 0  # nothing told: it went on
    item = wl.read_work_item(CONDUCTOR, item_id)
    assert (item.state, item.status, item.worker_session_key) == ("open", None, worker)
    assert not item.summary, item.summary
    assert worker in boot.state._slots, "the worker's session must be restored"
    restored = boot.state._slots[worker]
    assert (restored.agent, restored.title) == ("kirocrew-worker", "w 0"), "not the worker made"
    ((target, text, origin),) = boot.delivered
    assert target == worker and origin.kind == "peer"
    assert session_ledger.ledger_key(origin.sender) == CONDUCTOR
    assert text.endswith(batch.RESEED_PREFACE + "do 0")
    assert boot.scheduled == []
    assert _starts(item_id) == 2  # the reseed is counted, against auto_resume_tries


def test_a_worker_whose_seed_row_reached_the_disk_is_resumed_not_reseeded(monkeypatch) -> None:
    item_id, worker = _kill_at_the_seed(monkeypatch)
    ConversationLog(base_dir=_sessions_dir()).append(slot_transcript_key(worker), "user", "do 0")
    boot = _Boot(monkeypatch)
    assert boot.sweep() == 0
    assert boot.scheduled == [(worker, "restart")]  # the restored worker's own resume
    assert boot.delivered == [] and _starts(item_id) == 1
    assert wl.read_work_item(CONDUCTOR, item_id).status is None
