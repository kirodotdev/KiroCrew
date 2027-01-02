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
from test_mcp_restart_to_load_notice import _Provider

from kiro_crew import conductor_patrol, crew_pause
from kiro_crew.config.loader import config_dir
from kiro_crew.dashboard import chat_handlers, chat_runner, ready_worker
from kiro_crew.dashboard import session_control as sc
from kiro_crew.dashboard.chat_utils import effective_session_key
from kiro_crew.dashboard.handlers import _shared
from kiro_crew.dashboard.handlers import session_control as handlers_sc
from kiro_crew.dashboard.handlers import work_ledger as routes
from kiro_crew.dashboard.session_control_parts import session_create as create_part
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
    assert not state.conversation_log.has_log(worker_sk), "and it leaves no record of itself"


@pytest.mark.asyncio
@pytest.mark.parametrize("meanwhile", [False, True], ids=["before-it", "while-it-is-judged"])
async def test_a_ready_worker_started_before_an_mcp_change_is_not_handed_over(
    tmp_path, started, after_create, monkeypatch, meanwhile
):
    """Its session may keep the servers it started with, and a worker started now has the new ones."""
    state = _make_state(tmp_path)
    state.sessions.prestart_stamp = lambda: (0.0, len(changes))
    changes: list[str] = []
    conductor = _slot(state, "chat-1")
    ready = await _goal(state, conductor)
    create = sc.create_session

    async def changed_in_the_dry_run(*args: Any, **how: Any) -> Any:
        reply = await create(*args, **how)
        if how.get("dry_run"):
            changes.append("weather")
        return reply

    if meanwhile:
        monkeypatch.setattr(sc, "create_session", changed_in_the_dry_run)
    else:
        changes.append("weather")

    made = await _create(state, conductor, PLAIN)

    assert made["_status"] == 200 and made["target"] != ready.key and changes == ["weather"]
    assert _listed(state) == {conductor.key, made["target"]} and ready.key not in state._slots


@pytest.mark.asyncio
@pytest.mark.parametrize("when", ["during the rename", "during the edge write"])
async def test_a_worker_told_of_an_mcp_change_after_its_claim_is_closed(
    tmp_path, started, after_create, monkeypatch, when
):
    """Claimed, it is in the lists: left open, it is a second worker with the same title."""
    state = _make_state(tmp_path)
    conductor = _slot(state, "chat-1")
    ready = await _goal(state, conductor)
    worker = state.get_slot(ready.key)
    provider, of_worker = _Provider(), effective_session_key(worker)
    state.sessions.get_provider = lambda key: provider if key == of_worker else None
    told: list[int] = []

    async def _changed_meanwhile(*_a: Any) -> bool:
        if not told:
            told.append(chat_runner.notice_mcp_restart_to_load(state, ["weather"]))
        return True

    if when == "during the rename":
        _inside_rename(monkeypatch, _changed_meanwhile)
    else:
        monkeypatch.setattr(sc, "_record_spawn", _changed_meanwhile)

    made = await _create(state, conductor, PLAIN)

    assert told == [1] and [row["role"] for row in worker.messages] == ["notice"]
    assert made["_status"] == 200 and made["target"] != ready.key
    assert _listed(state) == {conductor.key, made["target"]} and ready.key not in state._slots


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
