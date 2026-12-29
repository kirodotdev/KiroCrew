"""A user row a crash recovery rebuilds keeps every mark the live row carried.

A send is accepted through the real ``POST /api/chat`` route with Shared Crew
admission on, so its work payload is the one the handler wrote. A gateway crash
before the session saved the row is then played through the real
``reconcile_note`` and its delivery, and the rebuilt row is compared with the
live row the handler wrote: same meta, apart from the row id.

Real ``TaskStore`` in ``tmp_path``, ``ManualClock``; the turn itself is held on
an event so its payload is still stored when it is read.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_state, drain_background_tasks
from dashboard_owner_helpers import as_owner

from kiro_crew.config import KiroCrewConfig
from kiro_crew.config.sections import KiroCrewAgentConfig
from kiro_crew.config.sections_shared_crew import effective_limits, shared_crew_config_from
from kiro_crew.dashboard import card_send, chat_handlers, chat_runner
from kiro_crew.shared_crew import admission_gate as ag
from kiro_crew.shared_crew import host_hooks
from kiro_crew.shared_crew.admission import Liveness, OperationKind, OperationState
from kiro_crew.shared_crew.work_store import WorkStore
from kiro_crew.taskq.store import TaskStore
from kiro_crew.testing.clock import ManualClock

BOUND = 30.0
# Spelled out rather than imported, so this file also runs against a build
# that predates the payload key.
TEXT_INJECTED = "textInjected"
CARD_ORIGIN = "cardOrigin"
HUMAN_TURN = "human"
TURN_ACTOR = "turnActor"
BANNER = "banner"


def _service(path, clock) -> ag.AdmissionService:
    store = WorkStore(TaskStore(path, clock=clock.time).open(), clock=clock.time)
    limits = effective_limits(
        shared_crew_config_from(
            {"admission_enabled": True, "principal_concurrency": 4, "crew_concurrency": 4}
        ),
        auto_crew_concurrency=8,
    )
    return ag.AdmissionService(
        store, limits=limits, clock=clock.time, liveness=lambda ref: Liveness.STOPPED
    )


@pytest.fixture
def env(tmp_path, monkeypatch):
    card_send._reset_rate_limit_for_tests()
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    state = _make_state(tmp_path)
    state.owner_id = ""
    slot = state.get_or_create_slot("member-default", agent="default", mode="member")
    slot._titled = True
    slot._auto_tagged = True
    cfg = KiroCrewConfig()
    cfg.agents = {"default": KiroCrewAgentConfig(dashboard_card_send=True)}
    monkeypatch.setattr(KiroCrewConfig, "load", lambda: cfg)
    binding = {"member": "default", "slot_key": slot.key, "memory_store": ""}
    monkeypatch.setattr(chat_handlers.members_mod, "read_dm_binding_for_slot", lambda key: binding)
    monkeypatch.setattr("kiro_crew.dashboard.chat_delivery.start_queue_persist", lambda *a: None)
    monkeypatch.setattr(chat_runner, "_gateway_shutdown_requested", lambda state: False)
    monkeypatch.setattr(chat_runner, "_memory_preparation_pending", lambda state: False)
    release = asyncio.Event()

    async def held_run_chat(state, slot, message, **kwargs):
        await asyncio.wait_for(release.wait(), BOUND)

    monkeypatch.setattr(chat_handlers, "_run_chat", held_run_chat)
    svc = _service(tmp_path / "work.db", ManualClock(start=90_000.0))

    async def current():
        return svc

    monkeypatch.setattr(ag, "current_service", current)
    monkeypatch.setattr(ag, "_SERVICE", svc)
    app = as_owner(web.Application())
    app["state"] = state
    app.router.add_post("/api/chat", chat_handlers.api_chat)
    return state, slot, svc, app, release


def _lost_turn(session_key: str):
    return SimpleNamespace(
        operation=OperationKind.CHAT_TURN,
        state=OperationState.UNKNOWN_OUTCOME,
        extra={},
        reason=None,
        session_key=session_key,
    )


def _without_row_id(meta: dict) -> dict:
    return {key: value for key, value in meta.items() if key != "mid"}


async def _live_and_rebuilt(env, body: dict) -> tuple[dict, dict]:
    """The live user row a send wrote, and the row a crash recovery rebuilds from its work."""
    state, slot, svc, app, release = env
    try:
        async with TestClient(TestServer(app)) as client:
            resp = await client.post("/api/chat?ws=1", json=body)
            assert resp.status == 200, await resp.text()
        (live,) = [row for row in slot.messages if row["role"] == "user"]
        (work,) = [w for w in await svc.list_work() if w.operation is OperationKind.CHAT_TURN]
        payload = await asyncio.to_thread(svc._store.payload_sync, work.work_id)
        assert payload is not None
    finally:
        release.set()
        await asyncio.wait_for(drain_background_tasks(state), BOUND)
    # The crash: a session that never saved the row, given the accepted work's payload.
    lost = state.get_or_create_slot("rebuilt")
    assert lost.messages == []
    note = host_hooks.reconcile_note(state)
    note(_lost_turn("dashboard:rebuilt"), payload)
    host_hooks.mark_sessions_restored(state)
    await asyncio.wait_for(getattr(state, "_shared_crew_note_delivery"), BOUND)
    (rebuilt,) = [row for row in lost.messages if row["role"] == "user"]
    assert rebuilt["content"] == live["content"]
    return live["meta"], rebuilt["meta"]


@pytest.mark.asyncio
async def test_a_card_row_rebuilt_after_a_crash_keeps_its_card_and_injected_marks(env):
    slot = env[1]
    body = {"slot": slot.key, "message": "Approve the plan", "origin": card_send.CARD_ORIGIN}
    live, rebuilt = await _live_and_rebuilt(env, body)
    assert live[CARD_ORIGIN] is True and live[TEXT_INJECTED] is True
    assert rebuilt.get(CARD_ORIGIN) is True
    # Its text is not the person's, on a Regenerate of the rebuilt row too.
    assert rebuilt.get(TEXT_INJECTED) is True
    assert HUMAN_TURN not in rebuilt
    assert _without_row_id(rebuilt) == _without_row_id(live)


@pytest.mark.asyncio
async def test_a_typed_row_rebuilt_after_a_crash_still_counts_as_the_persons_turn(env):
    slot = env[1]
    live, rebuilt = await _live_and_rebuilt(env, {"slot": slot.key, "message": "hello"})
    assert live[HUMAN_TURN] is True
    assert rebuilt.get(HUMAN_TURN) is True
    assert _without_row_id(rebuilt) == _without_row_id(live)


@pytest.mark.asyncio
async def test_an_agent_sent_row_rebuilt_after_a_crash_keeps_its_turn_actor(env):
    slot = env[1]
    body = {"slot": slot.key, "message": "status?", "turn_origin": "conductor"}
    live, rebuilt = await _live_and_rebuilt(env, body)
    assert live[TURN_ACTOR] == "crew"
    assert rebuilt.get(TURN_ACTOR) == "crew"
    # Not a person's turn, so it can never name the session.
    assert HUMAN_TURN not in rebuilt
    assert _without_row_id(rebuilt) == _without_row_id(live)


@pytest.mark.asyncio
async def test_a_rebuilt_row_keeps_its_banner(env):
    slot = env[1]
    body = {"slot": slot.key, "message": "a long prompt", "banner": "Short label"}
    live, rebuilt = await _live_and_rebuilt(env, body)
    assert live[BANNER] == "Short label"
    assert rebuilt.get(BANNER) == "Short label"


@pytest.mark.asyncio
async def test_a_rebuilt_row_keeps_its_attachment_list(env, tmp_path):
    slot = env[1]
    path = str(tmp_path / "notes.txt")
    body = {"slot": slot.key, "message": "read this", "meta": {"files": [path]}}
    live, rebuilt = await _live_and_rebuilt(env, body)
    assert live["files"] == [path]
    # The title reads the row's files, so the rebuilt row names the same ones.
    assert rebuilt.get("files") == [path]


@pytest.mark.asyncio
async def test_an_oversized_row_meta_keeps_its_marks_and_leaves_out_its_largest_entry(
    env, tmp_path
):
    slot = env[1]
    bulk = "x" * (70 * 1024)
    path = str(tmp_path / "notes.txt")
    body = {"slot": slot.key, "message": "hello", "meta": {"bulk": bulk, "files": [path]}}
    live, rebuilt = await _live_and_rebuilt(env, body)
    assert live["bulk"] == bulk and live[HUMAN_TURN] is True
    # The work store keeps the payload outside the request-size cap, so the
    # largest entry stays out of it, and the marks and the smaller entries come back.
    assert "bulk" not in rebuilt
    assert rebuilt.get(HUMAN_TURN) is True
    assert rebuilt.get("files") == [path]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("extra", "mark", "value"),
    [({}, HUMAN_TURN, True), ({"turn_origin": "conductor"}, TURN_ACTOR, "crew")],
    ids=["typed", "agent-sent"],
)
async def test_a_row_meta_of_many_tiny_entries_keeps_its_marks(env, extra, mark, value):
    slot = env[1]
    tiny = {f"k{index:05d}": 0 for index in range(7000)}
    body = {"slot": slot.key, "message": "hello", "meta": tiny, **extra}
    live, rebuilt = await _live_and_rebuilt(env, body)
    assert live[mark] == value
    assert len(tiny.keys() & live.keys()) == len(tiny)
    # Together the entries are past the cap, so some stay out of the payload,
    # and each is smaller than the marks: the marks the server writes come back.
    assert len(tiny.keys() & rebuilt.keys()) < len(tiny)
    assert rebuilt.get(mark) == value


@pytest.mark.asyncio
async def test_control_a_typed_rows_rebuild_gains_no_mark_it_did_not_have(env):
    slot = env[1]
    live, rebuilt = await _live_and_rebuilt(env, {"slot": slot.key, "message": "plain"})
    for mark in (CARD_ORIGIN, TEXT_INJECTED, TURN_ACTOR, BANNER):
        assert mark not in live
        assert mark not in rebuilt
