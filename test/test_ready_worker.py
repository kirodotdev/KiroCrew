"""A conductor's ready worker: opened at the goal record, taken by the next plain create.

A goal write opens one fresh ``kirocrew-worker`` session for the conductor, started
with no wait and left out of every session list. The conductor's next create takes it
when it asks for exactly that session and closes it otherwise. It is taken once, only
while it has run nothing, and it closes with its conductor. With pre-starts off, for a
caller the route cannot verify as owner or Global, or with no goal, nothing is opened.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request
from chat_test_helpers import _make_state
from eager_spawn_helpers import _prime, _stub_factory
from session_control_helpers import (  # noqa: F401 -- the autouse fixtures register by import
    _agent_resolves,
    _enabled_fixture,
    _fresh_create_budget,
    _fresh_stop_windows,
    _key,
    _slot,
)

from kiro_crew import conductor_patrol, crew_pause
from kiro_crew.config.loader import config_dir
from kiro_crew.dashboard import chat_handlers, chat_runner, ready_worker
from kiro_crew.dashboard import session_control as sc
from kiro_crew.dashboard.chat_utils import effective_session_key
from kiro_crew.dashboard.handlers import _shared
from kiro_crew.dashboard.handlers import session_control as handlers_sc
from kiro_crew.dashboard.handlers import work_ledger as routes
from kiro_crew.dashboard.session_control_parts import session_create as create_part
from kiro_crew.history_search import _has_user_content
from kiro_crew.testing.wait import await_until

PLAIN = {"title": "Fix the bug", "agent": "kirocrew-worker", "agent_kind": "template"}


@pytest.fixture
def started(monkeypatch) -> list[dict[str, Any]]:
    """Pre-starts on; each scheduled start is recorded, and none runs."""
    _prime(True)
    _agent_resolves(monkeypatch, "default")
    # A conductor's spec auto-approves the create, as the shipped one does, and no
    # ceiling or operator rule withholds it.
    monkeypatch.setattr(
        handlers_sc, "_caller_auto_approvals", lambda *_a: {"@kirocrew-dashboard/session_create"}
    )
    monkeypatch.setattr(ready_worker, "may_skip_gate_now", lambda ref: True)
    calls: list[dict[str, Any]] = []
    monkeypatch.setattr(
        chat_runner,
        "schedule_eager_spawn",
        lambda state, slot, **kw: calls.append({"slot": slot.key, **kw}),
    )
    return calls


@pytest.fixture
def after_create(monkeypatch) -> dict[str, list[Any]]:
    """What the create route does once a session exists: the patrol arm and the notice."""
    seen: dict[str, list[Any]] = {"patrol": [], "notice": [], "edge": []}

    async def _patrol(state, caller, **kw):
        seen["patrol"].append(caller)
        return conductor_patrol.ARMED, conductor_patrol.REASON_NO_LOOP

    async def _edge(caller_key, child):
        seen["edge"].append(child.key)
        return True

    monkeypatch.setattr(conductor_patrol, "ensure_patrol", _patrol)
    monkeypatch.setattr(sc, "_record_spawn", _edge)
    monkeypatch.setattr(routes, "holds_ledger", AsyncMock(return_value=True))
    monkeypatch.setattr(handlers_sc, "_add_worker_capabilities", AsyncMock())
    monkeypatch.setattr(
        handlers_sc,
        "_write_crew_dispatch_notice",
        lambda state, sk, result: seen["notice"].append(result["target"]),
    )
    monkeypatch.setattr(chat_handlers, "save_slot_off_loop", AsyncMock(return_value=True))
    return seen


def _req(state, conductor, body: Any = None, *, verified: bool = True) -> web.Request:
    app = web.Application()
    app["state"] = state
    req = make_mocked_request(
        "POST", "/api/session-control/create", app=app, headers={"X-Session-Key": _key(conductor)}
    )
    req["internal_auth"] = True
    if verified:
        req["peer_verified"] = True
    req.json = AsyncMock(return_value=body)  # type: ignore[method-assign]
    return req


async def _goal(state, conductor, **kw: Any) -> ready_worker.Ready | None:
    """Run the goal hook and wait for its background create."""
    await ready_worker.open_after_goal(_req(state, conductor, **kw), state)
    await asyncio.gather(*state._background_tasks)
    return state._ready_workers.get(conductor.key)


async def _create(state, conductor, body: dict[str, Any]) -> dict[str, Any]:
    resp = await handlers_sc.api_session_control_create(_req(state, conductor, body))
    return {**json.loads(resp.text), "_status": resp.status}


def _listed(state) -> set[str]:
    return {row["key"] for row in state.serialize_slots()}


@pytest.mark.asyncio
async def test_a_goal_opens_one_fresh_unlisted_worker_started_with_no_wait(
    tmp_path, started, after_create
):
    state = _make_state(tmp_path)
    conductor = _slot(state, "chat-1")

    ready = await _goal(state, conductor)
    again = await _goal(state, conductor)

    assert ready is not None and again is ready, "a second goal write opens no second one"
    worker = state.get_slot(ready.key)
    assert (worker.agent, worker.agent_kind) == ("kirocrew-worker", "template")
    assert worker._created_by == conductor.key
    assert not worker.messages and not worker.running, "it runs nothing before a bind"
    assert started == [
        {"slot": ready.key},
        {"slot": ready.key, "debounce": 0.0},
    ], "the create's delayed start is replaced by one with no wait"
    assert _listed(state) == {conductor.key}, "open, but in no session list"
    state.open_slots_restored = True
    state._persist_open_slots()
    saved = json.loads((config_dir() / "open_slots.json").read_text(encoding="utf-8"))
    assert saved["keys"] == [conductor.key], "and a restart does not reopen it"
    assert after_create == {
        "patrol": [],
        "notice": [],
        "edge": [],
    }, "no patrol, no notice, and no crew log names it a worker yet"


def test_a_ready_worker_is_unlisted_while_its_create_still_runs(tmp_path):
    state = _make_state(tmp_path)
    conductor, other = _slot(state, "chat-1"), _slot(state, "chat-2")
    opening = ready_worker.Ready({}, frozenset(state._slots), ("default", ""))
    state._ready_workers[conductor.key] = opening
    _slot(state, "chat-3")._created_by = conductor.key  # minted, its create not back yet
    _slot(state, "chat-4")._created_by = other.key

    assert _listed(state) == {"chat-1", "chat-2", "chat-4"}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "off", ["eager_spawn", "fair_admission", "unverified", "scoped", "bot_thread"]
)
async def test_nothing_is_opened_with_prestarts_off_or_for_an_unverified_caller(
    tmp_path, started, monkeypatch, off
):
    state = _make_state(tmp_path)
    conductor = _slot(state, "chat-1")
    if off == "eager_spawn":
        _prime(False)
    elif off == "fair_admission":
        monkeypatch.setattr(ready_worker, "admission_active", lambda: True)
    elif off == "scoped":
        member = _shared.MemberScope(_key(conductor), True, "member-alice")
        monkeypatch.setattr(_shared, "member_request_scope", AsyncMock(return_value=member))
    elif off == "bot_thread":
        conductor.mode = "member"

    assert await _goal(state, conductor, verified=off != "unverified") is None
    assert set(state._slots) == {conductor.key} and started == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("granted", "verdict"),
    [
        pytest.param({"@kirocrew-dashboard/session_status"}, True, id="withheld"),
        pytest.param(None, True, id="unreadable-spec"),
        pytest.param({"session_create", "@kirocrew-*"}, True, id="not-a-sure-grant"),
        pytest.param({"@kirocrew-dashboard/session_create"}, False, id="verdict-withholds"),
        pytest.param({"@kirocrew-dashboard/session_create"}, OSError("unread"), id="asking-raises"),
    ],
)
async def test_a_goal_opens_nothing_for_a_caller_not_granted_session_create(
    tmp_path, started, monkeypatch, granted, verdict
):
    # "withheld" is what a confirm rule, an auto-deny rule or a ceiling leaves in a
    # spec Kiro Crew wrote. "verdict-withholds" is a spec that still lists the grant,
    # written by hand or before the rule: the current verdict is what stops it.
    def _verdict(ref: str) -> bool:
        if isinstance(verdict, Exception):
            raise verdict
        return verdict

    monkeypatch.setattr(handlers_sc, "_caller_auto_approvals", lambda *_a: granted)
    monkeypatch.setattr(ready_worker, "may_skip_gate_now", _verdict)
    state = _make_state(tmp_path)
    conductor = _slot(state, "chat-1")

    assert await _goal(state, conductor) is None
    assert set(state._slots) == {conductor.key} and started == []


@pytest.mark.asyncio
async def test_a_matching_create_takes_the_ready_worker_once(tmp_path, started, after_create):
    state = _make_state(tmp_path)
    conductor = _slot(state, "chat-1")
    ready = await _goal(state, conductor)
    worker = state.get_slot(ready.key)
    bound_as = (effective_session_key(worker), chat_runner._slot_binding(worker))

    first = await _create(state, conductor, PLAIN)
    second = await _create(state, conductor, PLAIN)

    assert first["_status"] == 200 and first["target"] == ready.key
    assert first["title"] == worker.title == "Fix the bug"
    assert second["target"] not in (ready.key, ""), "a second create never gets it again"
    assert state._ready_workers == {}
    assert _listed(state) == {conductor.key, ready.key, second["target"]}
    # The patrol arm, the notice and the crew log edge come with the take, as with any create.
    assert after_create["notice"] == after_create["edge"] == [ready.key, second["target"]]
    assert len(after_create["patrol"]) == 2
    # The take starts nothing: the one start is the goal's, and the session key and
    # the binding a turn joins it by are unchanged.
    assert [call["slot"] for call in started[2:]] == [second["target"]]
    assert bound_as == (effective_session_key(worker), chat_runner._slot_binding(worker))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "other",
    [
        {"model": "some-model"},
        {"agent": "kirocrew-conductor"},
        {"agent_kind": ""},
        {"reasoning_effort": "high"},
        {"autocompact_pct": 50},
        {"include_memory": False},
        {"folder_id": "fold00000001"},
        {"conductor_project": "elsewhere"},
    ],
    ids=lambda other: next(iter(other)),
)
async def test_any_other_create_closes_the_ready_worker_and_opens_its_own(
    tmp_path, started, after_create, monkeypatch, other
):
    state = _make_state(tmp_path)
    state._folders.append({"id": "fold00000001", "name": "Goal", "parent_id": ""})
    conductor = _slot(state, "chat-1")
    ready = await _goal(state, conductor)
    if moved := other.get("conductor_project"):
        # The same create, after the conductor switched project: its worker works there.
        (tmp_path / moved).mkdir()
        conductor.project, other = str(tmp_path / moved), {}

    made = await _create(state, conductor, {**PLAIN, **other})

    assert made["_status"] == 200 and made["target"] != ready.key
    assert ready.key not in state._slots, "the unused ready worker is closed"
    assert state._ready_workers == {}
    assert state.get_slot(made["target"]).project == conductor.project


@pytest.mark.asyncio
async def test_a_project_switch_during_the_take_closes_the_ready_worker(
    tmp_path, started, after_create, monkeypatch
):
    state = _make_state(tmp_path)
    conductor = _slot(state, "chat-1")
    ready = await _goal(state, conductor)
    (tmp_path / "elsewhere").mkdir()

    async def _switched_meanwhile() -> None:
        # The take waits here, after it compared the conductor's project.
        conductor.project = str(tmp_path / "elsewhere")

    monkeypatch.setattr(sc, "prewarm_enabled_check", _switched_meanwhile)

    made = await _create(state, conductor, PLAIN)

    assert made["_status"] == 200 and made["target"] != ready.key
    assert ready.key not in state._slots, "the ready worker started in the old project"
    assert state.get_slot(made["target"]).project == conductor.project


def _inside_rename(monkeypatch, hook) -> None:
    """Run *hook* at the take's rename's own gate, before it reads the slot."""
    real_rename = sc.rename_target

    async def _rename(*a: Any, **kw: Any) -> Any:
        # Through the facade, so the rename's own binding of the gate is swapped too.
        monkeypatch.setattr(sc, "prewarm_enabled_check", hook)
        return await real_rename(*a, **kw)

    monkeypatch.setattr(sc, "rename_target", _rename)


@pytest.mark.asyncio
@pytest.mark.parametrize("when", ["before the take", "during its gates", "during the rename"])
async def test_a_chat_that_took_the_ready_workers_key_is_never_handed_over(
    tmp_path, started, after_create, monkeypatch, when
):
    state = _make_state(tmp_path)
    conductor = _slot(state, "chat-1")
    ready = await _goal(state, conductor)
    held: list[Any] = []

    def _replace() -> None:
        if not held:  # once: the ordinary create runs the same gate again
            del state._slots[ready.key]
            held.append(state.get_or_create_slot(ready.key))

    async def _replaced_meanwhile() -> None:
        _replace()

    if when == "before the take":
        _replace()
    elif when == "during its gates":
        monkeypatch.setattr(sc, "prewarm_enabled_check", _replaced_meanwhile)
    else:
        _inside_rename(monkeypatch, _replaced_meanwhile)

    made = await _create(state, conductor, PLAIN)

    (replacement,) = held
    assert made["_status"] == 200 and made["target"] != ready.key
    assert state._slots.get(ready.key) is replacement, "the replacement is left alone"
    assert replacement.title != "Fix the bug"
    assert state._ready_workers == {}


@pytest.mark.asyncio
async def test_a_chat_that_took_the_key_while_the_ready_worker_opened_is_never_recorded(
    tmp_path, started, after_create, monkeypatch
):
    state = _make_state(tmp_path)
    conductor = _slot(state, "chat-1")
    real_create = sc.create_session
    held: list[Any] = []

    async def _create_then_replaced(*a: Any, **kw: Any) -> dict[str, Any]:
        reply = await real_create(*a, **kw)
        if not held:  # the ready worker's own create; the take's create runs as it is
            del state._slots[reply["target"]]
            held.append(state.get_or_create_slot(reply["target"]))
        return reply

    monkeypatch.setattr(sc, "create_session", _create_then_replaced)

    assert await _goal(state, conductor) is None
    (replacement,) = held
    made = await _create(state, conductor, PLAIN)

    assert made["_status"] == 200 and made["target"] != replacement.key
    assert state._slots.get(replacement.key) is replacement, "the replacement is left alone"
    assert replacement.title != "Fix the bug"


@pytest.mark.asyncio
@pytest.mark.parametrize("when", ["during its gates", "during the rename", "during the edge write"])
async def test_a_ready_worker_sent_a_message_during_the_take_stays_open_and_is_not_handed_over(
    tmp_path, started, after_create, monkeypatch, when
):
    state = _make_state(tmp_path)
    conductor = _slot(state, "chat-1")
    ready = await _goal(state, conductor)
    worker = state.get_slot(ready.key)

    async def _sent_meanwhile(*_a: Any) -> bool:
        if not worker.messages:
            worker.append("user", "hello", "msg msg-u")
        return True

    if when == "during its gates":
        monkeypatch.setattr(sc, "prewarm_enabled_check", _sent_meanwhile)
    elif when == "during the rename":
        _inside_rename(monkeypatch, _sent_meanwhile)
    else:
        monkeypatch.setattr(sc, "_record_spawn", _sent_meanwhile)

    made = await _create(state, conductor, PLAIN)

    assert made["_status"] == 200 and made["target"] != ready.key
    assert state._slots.get(ready.key) is worker, "a chat in use is never closed"
    assert state._ready_workers == {}


@pytest.mark.asyncio
async def test_a_ready_worker_being_closed_during_the_take_is_not_handed_over(
    tmp_path, started, after_create, monkeypatch
):
    state = _make_state(tmp_path)
    conductor = _slot(state, "chat-1")
    ready = await _goal(state, conductor)
    worker = state.get_slot(ready.key)

    async def _close_began(*_a: Any) -> bool:
        if not worker.is_closing:
            worker.begin_close()
        return True

    monkeypatch.setattr(sc, "_record_spawn", _close_began)

    made = await _create(state, conductor, PLAIN)

    assert made["_status"] == 200 and made["target"] != ready.key
    assert state._ready_workers == {}


@pytest.mark.asyncio
async def test_a_take_needs_no_second_rate_token(tmp_path, started, after_create, monkeypatch):
    state = _make_state(tmp_path)
    conductor = _slot(state, "chat-1")
    ready = await _goal(state, conductor)
    # The ready worker's own create took the caller's last token of the window.
    monkeypatch.setattr(create_part, "has_create_budget", lambda *a: False)

    made = await _create(state, conductor, PLAIN)

    assert made["_status"] == 200 and made["target"] == ready.key


@pytest.mark.asyncio
@pytest.mark.parametrize("used", ["message", "turn", "item"])
async def test_a_used_ready_worker_is_never_handed_a_new_item(
    tmp_path, started, after_create, monkeypatch, used
):
    state = _make_state(tmp_path)
    conductor = _slot(state, "chat-1")
    ready = await _goal(state, conductor)
    worker = state.get_slot(ready.key)
    if used == "message":
        worker.messages.append({"role": "user", "content": "an earlier task"})
    elif used == "turn":
        worker.task = MagicMock(done=MagicMock(return_value=False))
    else:
        monkeypatch.setattr(routes, "worker_holds_open_item", lambda key: key == ready.key)

    made = await _create(state, conductor, PLAIN)

    assert made["_status"] == 200 and made["target"] != ready.key
    assert state.get_slot(ready.key) is worker, "a used session is left as it is"
    assert ready.key in _listed(state)


@pytest.mark.asyncio
async def test_a_create_main_refuses_is_still_refused_and_takes_nothing(
    tmp_path, started, after_create, monkeypatch
):
    state = _make_state(tmp_path)
    conductor = _slot(state, "chat-1")
    ready = await _goal(state, conductor)
    monkeypatch.setattr(crew_pause, "blocks_create", lambda *a, **k: True)

    refused = await _create(state, conductor, PLAIN)

    assert (refused["_status"], refused["code"]) == (409, "crew_paused")
    assert ready.key not in state._slots and after_create["notice"] == []


@pytest.mark.asyncio
async def test_a_dry_run_leaves_the_ready_worker(tmp_path, started, after_create):
    state = _make_state(tmp_path)
    conductor = _slot(state, "chat-1")
    ready = await _goal(state, conductor)

    probe = await _create(state, conductor, {**PLAIN, "dry_run": True})

    assert probe["_status"] == 200 and probe.get("dry_run") is True
    assert state._ready_workers[conductor.key] is ready


@pytest.mark.asyncio
async def test_folder_preflight_leaves_the_last_creator_slot_for_the_take(
    tmp_path, started, after_create, monkeypatch
):
    state = _make_state(tmp_path)
    conductor = _slot(state, "chat-lead")
    monkeypatch.setattr("kiro_crew.dashboard.state.max_slots_per_creator", lambda: 10)
    for i in range(9):
        _slot(state, f"held-{i}")._created_by = conductor.key
    ready = await _goal(state, conductor)

    probe = await _create(state, conductor, {**PLAIN, "dry_run": True})
    assert probe.get("dry_run") is True, probe
    assert state._ready_workers[conductor.key] is ready

    made = await _create(state, conductor, PLAIN)
    assert made["_status"] == 200 and made["target"] == ready.key
    assert state.creator_slot_count(conductor.key) == 10


@pytest.mark.asyncio
async def test_a_revive_during_the_final_stamp_read_leaves_no_seat_for_the_take(
    tmp_path, started, after_create, monkeypatch
):
    state = _make_state(tmp_path)
    conductor = _slot(state, "chat-lead")
    monkeypatch.setattr("kiro_crew.dashboard.state.max_slots_per_creator", lambda: 1)
    ready = await _goal(state, conductor)
    reads = 0

    async def _stamp_read(_ready):
        nonlocal reads
        reads += 1
        if reads == 2:
            _slot(state, "revived")._created_by = conductor.key
        return True

    monkeypatch.setattr(ready_worker, "_built_as_now", _stamp_read)
    refused = await _create(state, conductor, PLAIN)

    assert refused["code"] == "creator_slot_cap_reached"
    assert set(state._slots) == {conductor.key, "revived"}
    assert ready.key not in state._slots and not after_create["edge"]


@pytest.mark.asyncio
async def test_session_status_lists_no_untaken_ready_worker_open_or_closed(
    tmp_path, started, after_create
):
    state = _make_state(tmp_path)
    conductor = _slot(state, "chat-1")
    closed = await _goal(state, conductor)
    # A create for another effort closes that ready worker and opens a real worker.
    made = await _create(state, conductor, {**PLAIN, "reasoning_effort": "high"})
    still_open = await _goal(state, conductor)
    assert closed.key not in state._slots and still_open.key in state._slots

    status = await sc.created_session_status(state, caller_session_key=_key(conductor))

    assert {row["target"] for row in status["sessions"]} == {made["target"]}


@pytest.mark.asyncio
async def test_an_untaken_ready_worker_closes_with_its_conductor(tmp_path, started, after_create):
    state = _make_state(tmp_path)
    state.sessions.remove = AsyncMock()
    # A conductor mode root: a conductor whose close takes its workers.
    conductor = _slot(state, "chat-1", agent="kirocrew-conductor")
    conductor.agent_kind, conductor.crew_mode_agent = "template", "kirocrew-conductor"
    ready = await _goal(state, conductor)
    worker_sk = effective_session_key(state.get_slot(ready.key))

    assert state.get_slot(ready.key) is not None
    assert chat_handlers._conductor_line(state, conductor.key) is not None
    assert chat_handlers._close_preview(state, conductor.key, False) == [], "not counted"
    assert sc.broadcast_audience(state, conductor.key) == [], "and no broadcast reaches it"
    await chat_handlers.close_slot(state, conductor, conductor.key)

    assert set(state._slots) == set() and state._ready_workers == {}
    # Its empty transcript is a never-used session, which Older Sessions leaves out.
    log = state.conversation_log
    stem = log._path(worker_sk).stem
    (row,) = [row for row in log.list_sessions() if row["key"] == stem]
    assert not _has_user_content(log, row)


@pytest.mark.asyncio
async def test_a_conductor_closed_while_its_ready_worker_opens_leaves_none(
    tmp_path, started, after_create
):
    state = _make_state(tmp_path)
    state.sessions.remove = AsyncMock()
    conductor = _slot(state, "chat-1")
    await ready_worker.open_after_goal(_req(state, conductor), state)
    await chat_handlers.close_slot(state, conductor, conductor.key)
    await asyncio.gather(*state._background_tasks)

    assert set(state._slots) == set() and state._ready_workers == {}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("body", "code_channel", "opens"),
    [
        ({"action": "goal", "goal": "ship it", "round": 1}, False, True),
        (
            {"action": "create", "title": "one", "acceptance": {"kind": "human_approval"}},
            False,
            False,
        ),
        ({"action": "goal", "goal": "ship it", "round": "x"}, False, False),
        ({"action": "goal", "goal": "ship it", "round": 1}, True, False),
    ],
    ids=["goal", "no-goal", "refused-goal", "code-channel"],
)
async def test_only_a_recorded_goal_opens_a_ready_worker(
    tmp_path, monkeypatch, body, code_channel, opens
):
    monkeypatch.setattr(routes, "_code_channel_caller", lambda request: code_channel)
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(routes, "_recognize_session", AsyncMock(return_value=None))
    monkeypatch.setattr(routes, "_is_restricted_session", lambda *a: False)
    monkeypatch.setattr(routes, "reaches_a_channel", lambda state, sk: False)
    monkeypatch.setattr(routes.crew_log_emit, "enabled", lambda: True)
    monkeypatch.setattr(routes, "unit_for_session_key", lambda sessions, key: f"unit:{key}")
    monkeypatch.setattr(routes.crew_log_emit, "on_work_recorded", lambda unit, data: True)
    opened = AsyncMock()
    monkeypatch.setattr(ready_worker, "open_after_goal", opened)
    state = _make_state(tmp_path)
    conductor = _slot(state, "chat-1")

    resp = await routes.api_work_ledger_record(_req(state, conductor, body))

    assert (resp.status == 200) is (body.get("round") != "x")
    assert opened.await_count == (1 if opens else 0)


@pytest.mark.asyncio
async def test_the_seed_turn_joins_the_start_already_running():
    """A turn on a session whose pre-start is still running waits for it: one process."""
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.session import SessionManager

    cfg = KiroCrewConfig()
    cfg.agent.provider = "acp"
    cfg.session.pool_size = 0
    made: list[Any] = []
    starting = asyncio.Event()
    finish = asyncio.Event()
    stub = _stub_factory()

    def factory(*args: Any, **kw: Any):
        provider = stub(*args, **kw)

        async def _start(*a: Any, **k: Any) -> None:
            starting.set()
            await finish.wait()

        provider.start = _start
        made.append(provider)
        return provider

    mgr = SessionManager(cfg, provider_factory=factory)
    key = "dashboard:chat-ready-1"
    prestart = asyncio.ensure_future(mgr.get_or_create(key, speculative=True))
    await await_until(starting, what="the pre-start reached the provider's start")
    seed_turn = asyncio.ensure_future(mgr.get_or_create(key))
    await asyncio.sleep(0)
    assert not seed_turn.done(), "the turn waits for the start instead of starting its own"
    finish.set()
    await await_until(prestart, what="the pre-start finished")
    mgr.release(key)
    provider, was_new, _resumed = await await_until(seed_turn, what="the seed's turn got in")
    mgr.release(key)

    assert made == [provider], "one process serves the pre-start and the seed's turn"
    assert was_new is True, "and the turn is still the session's first"


@pytest.fixture
def on_the_board(tmp_path, monkeypatch):
    """Record a goal on a conductor's board, as its ``work_ledger_record`` does."""
    from kiro_crew import work_ledger
    from kiro_crew.session_ledger_layout import ledger_key

    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))

    def _record(conductor) -> None:
        work_ledger.ensure_conductor(ledger_key(_key(conductor)), goal="ship it")

    return _record


async def _settled(state) -> None:
    """Let every background step run: the next ready worker's open included."""
    for _ in range(5):
        await asyncio.gather(*list(state._background_tasks))


@pytest.mark.asyncio
async def test_the_next_ready_worker_opens_once_one_is_taken(
    tmp_path, started, after_create, on_the_board
):
    state = _make_state(tmp_path)
    conductor = _slot(state, "chat-1")
    on_the_board(conductor)
    first = await _goal(state, conductor)

    made = await _create(state, conductor, PLAIN)
    await _settled(state)

    assert made["target"] == first.key
    spare = state._ready_workers.get(conductor.key)
    assert spare is not None and spare.reply is not None, "a spare is ready for the next one"
    assert spare.key not in (first.key, made["target"])
    worker = state.get_slot(spare.key)
    assert not worker.messages and worker._created_by == conductor.key
    assert {"slot": spare.key, "debounce": 0.0} in started, "and it starts with no wait"
    assert _listed(state) == {conductor.key, made["target"]}, "still in no list"

    again = await _create(state, conductor, PLAIN)
    await _settled(state)
    assert again["target"] == spare.key, "the next dispatch takes it"
    assert len(state._ready_workers) == 1, "never more than one spare"


@pytest.mark.asyncio
@pytest.mark.parametrize("why", ["another create", "stale"])
async def test_a_ready_worker_let_go_opens_no_next_one(
    tmp_path, started, after_create, on_the_board, why
):
    """The create that let it go runs next: a refill would race it for seat and rate."""
    from kiro_crew.config import live

    state = _make_state(tmp_path)
    conductor = _slot(state, "chat-1")
    on_the_board(conductor)
    first = await _goal(state, conductor)
    body = {**PLAIN, "model": "some-model"} if why == "another create" else PLAIN
    if why == "stale":
        live.snapshot().agent.model = "another-model"

    made = await _create(state, conductor, body)
    await _settled(state)

    assert made["target"] != first.key and first.key not in state._slots
    assert state._ready_workers == {}


@pytest.mark.asyncio
async def test_a_config_edit_while_the_ready_worker_opens_keeps_none(
    tmp_path, started, after_create, monkeypatch
):
    """Its stamp would name the new setting while the session was made on the old one."""
    from kiro_crew.config import live

    state = _make_state(tmp_path)
    state.sessions.remove = AsyncMock()
    conductor = _slot(state, "chat-1")
    real_create = sc.create_session

    async def _edited_meanwhile(*a: Any, **kw: Any) -> dict[str, Any]:
        reply = await real_create(*a, **kw)
        live.snapshot().agent.model = "another-model"
        return reply

    monkeypatch.setattr(sc, "create_session", _edited_meanwhile)

    assert await _goal(state, conductor) is None
    assert set(state._slots) == {conductor.key}, "the one it made is closed"


@pytest.mark.asyncio
async def test_no_next_ready_worker_without_a_goal_on_the_board(tmp_path, started, after_create):
    state = _make_state(tmp_path)
    conductor = _slot(state, "chat-1")
    first = await _goal(state, conductor)

    made = await _create(state, conductor, PLAIN)
    await _settled(state)

    assert made["target"] == first.key and state._ready_workers == {}


@pytest.mark.asyncio
async def test_a_ready_worker_left_untaken_is_closed_after_its_wait(
    tmp_path, started, after_create, monkeypatch
):
    monkeypatch.setattr(ready_worker, "_IDLE_SECS", 0)
    state = _make_state(tmp_path)
    state.sessions.remove = AsyncMock()
    conductor = _slot(state, "chat-1")
    ready = await _goal(state, conductor)
    assert ready is not None and ready.key in state._slots
    pushed: list[set[str]] = []
    push = state.push_slots_update

    def _push(*a: Any, **kw: Any) -> Any:
        pushed.append(_listed(state))
        return push(*a, **kw)

    monkeypatch.setattr(state, "push_slots_update", _push)

    async def _gone() -> bool:
        while ready.key in state._slots:
            await asyncio.sleep(0)
        return True

    await await_until(asyncio.ensure_future(_gone()), what="the untaken ready worker closed")
    await _settled(state)
    assert state._ready_workers == {}
    assert conductor.key in state._slots, "its conductor stays"
    assert all(ready.key not in listed for listed in pushed), "never listed on its way out"


@pytest.mark.asyncio
async def test_a_ready_worker_whose_idle_close_failed_stays_the_spare(
    tmp_path, started, after_create, monkeypatch
):
    """Still open and unused, it stays hidden, holds its record and is tried again."""
    monkeypatch.setattr(ready_worker, "_IDLE_SECS", 0)
    state = _make_state(tmp_path)
    conductor = _slot(state, "chat-1")
    ready = await _goal(state, conductor)
    tried = asyncio.Event()
    attempts: list[str] = []

    async def _refused(state, slot, key, **_kw):
        attempts.append(key)
        if len(attempts) >= 2:
            tried.set()
        raise OSError("the archive write failed")

    monkeypatch.setattr(chat_handlers, "close_slot", _refused)

    await await_until(tried, what="the idle close was tried again")

    assert state._ready_workers.get(conductor.key) is ready
    assert ready.key in state._slots and ready.key not in _listed(state)


@pytest.mark.asyncio
async def test_a_dispatch_while_its_ready_worker_still_opens_waits_and_takes_it(
    tmp_path, started, after_create
):
    """A second create would need a seat the opening one already holds."""
    state = _make_state(tmp_path)
    conductor = _slot(state, "chat-1")
    await ready_worker.open_after_goal(_req(state, conductor), state)
    opening = state._ready_workers[conductor.key]
    assert opening.reply is None, "still being opened"

    made = await _create(state, conductor, PLAIN)

    assert made["_status"] == 200 and made["target"] == opening.key


@pytest.mark.asyncio
async def test_no_next_ready_worker_past_the_creator_cap(
    tmp_path, started, after_create, on_the_board, monkeypatch
):
    """Its create would be refused, after spending a create of the conductor's rate."""
    state = _make_state(tmp_path)
    conductor = _slot(state, "chat-lead")
    on_the_board(conductor)
    monkeypatch.setattr("kiro_crew.dashboard.state.max_slots_per_creator", lambda: 2)
    _slot(state, "held-0")._created_by = conductor.key
    ready = await _goal(state, conductor)
    real_create = sc.create_session
    creates: list[Any] = []

    async def _counted(*a: Any, **kw: Any) -> Any:
        creates.append(kw.get("dry_run", False))
        return await real_create(*a, **kw)

    monkeypatch.setattr(sc, "create_session", _counted)

    made = await _create(state, conductor, PLAIN)
    await _settled(state)

    assert made["target"] == ready.key
    assert state._ready_workers == {}
    assert creates == [True], "only the take's dry run: no refill create was tried"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "changed", ["default model", "worker spec file", "project worker spec", "crew member row"]
)
async def test_a_ready_worker_built_on_a_setting_changed_since_is_not_handed_over(
    tmp_path, started, after_create, monkeypatch, changed
):
    from kiro_crew import agent as spec_lookup
    from kiro_crew.config import live

    spec = tmp_path / "kirocrew-worker.json"
    spec.write_text("{}", encoding="utf-8")
    local = tmp_path / "project-kirocrew-worker.json"
    local.write_text("{}", encoding="utf-8")
    project_agents = tmp_path / ".kiro" / "agents"

    def _session_spec(name, agents_dir=None):
        # The user-level file, the project's, and none in the crewmate folder.
        if agents_dir is None:
            return spec
        return local if agents_dir == project_agents else None

    monkeypatch.setattr(spec_lookup, "session_agent_spec_path", _session_spec)
    state = _make_state(tmp_path)
    conductor = _slot(state, "chat-1")
    conductor.project = str(tmp_path)  # its worker starts there, and reads its spec there
    ready = await _goal(state, conductor)
    assert ready is not None and state.get_slot(ready.key).project == str(tmp_path)
    cfg = live.snapshot()
    if changed == "default model":
        cfg.agent.model = "another-model"
    elif changed == "worker spec file":
        spec.write_text('{"prompt": "a newer charter"}', encoding="utf-8")
    elif changed == "project worker spec":
        local.write_text('{"mcpServers": {}}', encoding="utf-8")
    else:
        from kiro_crew.config.loader import KiroCrewAgentConfig

        cfg.agents["Ada"] = KiroCrewAgentConfig(member_id="ada")

    made = await _create(state, conductor, PLAIN)

    assert made["_status"] == 200 and made["target"] != ready.key
    assert ready.key not in state._slots, "the stale one is closed"


@pytest.mark.asyncio
async def test_a_ready_worker_on_a_linked_worker_spec_whose_target_changed_is_not_handed_over(
    tmp_path, started, after_create, monkeypatch
):
    """A user-level template installed as a link: the session reads its target."""
    from kiro_crew import agent as spec_lookup
    from kiro_crew import member_essential_context

    target = {"name": "kirocrew-worker", "prompt": "the charter"}
    monkeypatch.setattr(spec_lookup, "session_agent_spec_path", lambda name, agents_dir=None: None)
    monkeypatch.setattr(
        member_essential_context,
        "linked_global_template_spec",
        lambda name, **_k: (tmp_path / "kirocrew-worker.json", target),
    )
    state = _make_state(tmp_path)
    conductor = _slot(state, "chat-1")
    ready = await _goal(state, conductor)
    target["prompt"] = "a newer charter"

    made = await _create(state, conductor, PLAIN)

    assert made["_status"] == 200 and made["target"] != ready.key


@pytest.mark.asyncio
async def test_a_setting_saved_while_the_take_asks_its_gates_closes_the_ready_worker(
    tmp_path, started, after_create, monkeypatch
):
    """The dry run then read the new setting; the claim reads it again."""
    from kiro_crew.config import live

    state = _make_state(tmp_path)
    conductor = _slot(state, "chat-1")
    ready = await _goal(state, conductor)

    async def _saved_meanwhile() -> None:
        live.snapshot().agent.model = "another-model"

    monkeypatch.setattr(sc, "prewarm_enabled_check", _saved_meanwhile)

    made = await _create(state, conductor, PLAIN)

    assert made["_status"] == 200 and made["target"] != ready.key
    assert ready.key not in state._slots


@pytest.mark.asyncio
async def test_a_ready_worker_built_on_unchanged_settings_is_still_handed_over(
    tmp_path, started, after_create
):
    state = _make_state(tmp_path)
    conductor = _slot(state, "chat-1")
    ready = await _goal(state, conductor)
    assert ready.stamp, "what its start was built on is kept"

    made = await _create(state, conductor, PLAIN)

    assert made["target"] == ready.key


def _bot_scope(conductor, member_id: str = "ada"):
    from kiro_crew.execution_context import ExecutionContext, MemoryStoreRef

    if not member_id:  # a scoped record that names no Bot
        return _shared.MemberScope(_key(conductor), True, "member-ada-store", None)
    record = ExecutionContext(
        member_id, MemoryStoreRef("member-ada-store", member_id), "member", "kirocrew-conductor"
    )
    return _shared.MemberScope(_key(conductor), True, "member-ada-store", record)


@pytest.fixture
def bot_creates(monkeypatch) -> list[dict[str, Any]]:
    """What the Bot thread's creates ask for, each opening a Bot worker as the route would."""
    from kiro_crew.dashboard import yolo_lineage
    from kiro_crew.mate_worker import MATE_WORKER_AGENT

    asked: list[dict[str, Any]] = []

    async def _create_session(state, *, caller_session_key, **kw):
        asked.append({"caller": caller_session_key, **kw})
        creator = sc.caller_slot_key(state, caller_session_key)
        slot = state.get_or_create_slot(f"chat-bot-worker-{len(asked)}")
        slot.agent, slot.agent_kind, slot._created_by = MATE_WORKER_AGENT, "template", creator
        yolo_lineage.opened(slot)
        return {"target": slot.key, "title": kw.get("title", "")}

    monkeypatch.setattr(sc, "create_session", _create_session)
    monkeypatch.setattr(sc, "member_admitted_to_scoped_surface", lambda sk, store: True)
    # No limit set on the Bot (test_ready_worker_bot.py runs the seat rule for real).
    monkeypatch.setattr(ready_worker, "_thread_bot_full", lambda state, sk: False)
    return asked


@pytest.mark.asyncio
async def test_a_bots_thread_gets_a_spare_worker_of_its_own(
    tmp_path, started, bot_creates, monkeypatch
):
    state = _make_state(tmp_path)
    conductor = _slot(state, "member-ada", mode="member")
    monkeypatch.setattr(
        _shared, "member_request_scope", AsyncMock(return_value=_bot_scope(conductor))
    )

    ready = await _goal(state, conductor)

    assert ready is not None and ready.bot is True
    (asked,) = bot_creates
    # The create its dispatch runs, as the Bot: the create route's own gates then make
    # the worker the Bot's own, on the Bot's store (``session_create`` own_worker).
    assert asked["caller"] == _key(conductor)
    assert asked["caller_fenced"] is True
    assert (asked["agent"], asked["agent_kind"]) == ("kirocrew-worker", "template")
    assert ready.want == {k: v for k, v in asked.items() if k != "caller"}
    # Started early only as a Bot's spare: on the record its create vouched.
    assert {"slot": ready.key, "debounce": 0.0, "bot_worker": True} in started
    assert _listed(state) == {conductor.key}


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["another bot's key", "not admitted", "no member id", "no thread"])
async def test_no_spare_for_a_scoped_caller_that_is_not_that_bots_thread(
    tmp_path, started, bot_creates, monkeypatch, case
):
    state = _make_state(tmp_path)
    if case == "no thread":
        conductor = _slot(state, "chat-9")
    else:
        key = "member-bob" if case == "another bot's key" else "member-ada"
        conductor = _slot(state, key, mode="member")
    scope = _bot_scope(conductor, "" if case == "no member id" else "ada")
    monkeypatch.setattr(_shared, "member_request_scope", AsyncMock(return_value=scope))
    if case == "not admitted":
        monkeypatch.setattr(sc, "member_admitted_to_scoped_surface", lambda sk, store: False)

    assert await _goal(state, conductor) is None
    assert bot_creates == [] and started == []
