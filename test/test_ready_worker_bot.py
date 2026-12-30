# SPDX-License-Identifier: Apache-2.0
"""A Bot's thread gets a spare worker of its own, through the create its dispatch runs.

The spare is opened as the Bot by ``session_create`` itself, so it is the Bot's
worker template on the Bot's store, with a record this process vouched. That
record is what its early start reads (``bot_thread_start.settled_worker_execution``).
While open it holds a seat under the Bot's ``max_workers`` like every session
opened as the Bot. It opens only when a create as the Bot would fit, its take hands
over its own seat, and a create, revive or fork as the Bot the cap would refuse first
closes it.
"""

from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import AsyncMock

import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request
from test_bot_worker_cap import _set_cap
from test_mate_worker_dispatch import _fresh_create_budget, crewmate  # noqa: F401

from kiro_crew.config import live
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.dashboard import bot_thread_start, chat_runner, ready_worker
from kiro_crew.dashboard import session_control as sc
from kiro_crew.dashboard.chat_utils import effective_session_key, slot_history_key
from kiro_crew.dashboard.handlers import _shared
from kiro_crew.dashboard.handlers import session_control as handlers_sc
from kiro_crew.dashboard.session_control import SessionControlError
from kiro_crew.execution_context import read_vouched_session_execution
from kiro_crew.mate_worker import MATE_WORKER_AGENT


def _adopt() -> None:
    """Adopt the Bot's config on the config watcher, with pre-starts on."""
    cfg = KiroCrewConfig.load()
    cfg.session.eager_spawn = True
    live.watch().prime(cfg)


@pytest.fixture
def bot_goal(crewmate, monkeypatch):  # noqa: F811
    """The Bot thread's goal write, as the record route verified it."""
    state, caller, execution = crewmate
    _adopt()
    monkeypatch.setattr(
        handlers_sc, "_caller_auto_approvals", lambda *_a: {"@kirocrew-dashboard/session_create"}
    )
    monkeypatch.setattr(ready_worker, "may_skip_gate_now", lambda ref: True)
    started: list[dict[str, Any]] = []
    monkeypatch.setattr(
        chat_runner,
        "schedule_eager_spawn",
        lambda state, slot, **kw: started.append({"slot": slot.key, **kw}),
    )
    scope = _shared.MemberScope(
        slot_history_key(caller), True, execution.store.legacy_name, execution
    )
    monkeypatch.setattr(_shared, "member_request_scope", AsyncMock(return_value=scope))

    async def _goal() -> ready_worker.Ready | None:
        app = web.Application()
        app["state"] = state
        req = make_mocked_request(
            "POST",
            "/api/work-ledger/record",
            app=app,
            headers={"X-Session-Key": slot_history_key(caller)},
        )
        req["internal_auth"] = True
        await ready_worker.open_after_goal(req, state)
        await asyncio.gather(*state._background_tasks)
        return state._ready_workers.get(caller.key)

    return state, caller, execution, started, _goal


@pytest.mark.asyncio
async def test_a_bots_spare_is_its_own_worker_on_its_own_store(bot_goal):
    state, caller, execution, started, goal = bot_goal

    ready = await goal()

    assert ready is not None and ready.bot is True
    worker = state.get_slot(ready.key)
    assert worker.agent == MATE_WORKER_AGENT and worker._created_by == caller.key
    assert not worker.running
    vouched = read_vouched_session_execution(effective_session_key(worker))
    assert vouched is not None
    assert (vouched.member_id, vouched.store) == (execution.member_id, execution.store)
    assert vouched.store.store_id != "default", "never the owner's Global memory"
    assert {"slot": ready.key, "debounce": 0.0, "bot_worker": True} in started
    # The record its early start reads is that one, while the thread and config agree.
    bindings = chat_runner.resolve_session_agent_bindings(
        chat_runner.resolve_agent_bindings,
        KiroCrewConfig.load(),
        effective_session_key(worker),
        worker.agent or None,
        worker.project or None,
        agent_kind=worker.agent_kind,
    )
    settled = bot_thread_start.settled_worker_execution(
        worker, caller, effective_session_key(worker), KiroCrewConfig.load(), bindings
    )
    assert settled is not None and settled.member_id == execution.member_id


@pytest.mark.asyncio
async def test_a_create_as_the_bot_at_its_cap_closes_its_untaken_spare(bot_goal, tmp_path):
    """The spare holds a seat while open, and gives it up for real work."""
    state, caller, _execution, _started, goal = bot_goal
    _set_cap(tmp_path, 1)
    _adopt()
    ready = await goal()
    assert ready is not None and ready.key in state._slots

    made = await sc.create_session(state, caller_session_key=slot_history_key(caller))

    assert made["target"] != ready.key and made["target"] in state._slots
    assert ready.key not in state._slots, "never two open past a limit of one"
    assert state._ready_workers == {}
    with pytest.raises(SessionControlError) as refused:
        await sc.create_session(state, caller_session_key=slot_history_key(caller))
    assert refused.value.code == "bot_worker_cap_reached"


@pytest.mark.asyncio
async def test_a_dry_run_at_the_cap_previews_the_create_and_keeps_the_spare(bot_goal, tmp_path):
    state, caller, _execution, _started, goal = bot_goal
    _set_cap(tmp_path, 1)
    _adopt()
    ready = await goal()
    assert ready is not None

    preview = await sc.create_session(
        state, caller_session_key=slot_history_key(caller), dry_run=True
    )

    assert preview == {"dry_run": True}
    assert state._ready_workers[caller.key] is ready and ready.key in state._slots


@pytest.mark.asyncio
async def test_a_bots_spare_take_at_its_cap_hands_over_its_own_seat(bot_goal, tmp_path):
    """The take opens no other session: the spare's seat becomes the worker's."""
    state, caller, _execution, _started, goal = bot_goal
    _set_cap(tmp_path, 1)
    _adopt()
    ready = await goal()
    assert ready is not None

    taken = await ready_worker.take(state, slot_history_key(caller), "Task", ready.want)

    assert taken is not None and taken["target"] == ready.key
    assert ready.key in state._slots and state._ready_workers == {}
    with pytest.raises(SessionControlError) as refused:
        await sc.create_session(state, caller_session_key=slot_history_key(caller))
    assert refused.value.code == "bot_worker_cap_reached"


@pytest.mark.asyncio
async def test_a_revive_or_fork_as_the_bot_frees_the_spares_seat_first(bot_goal, tmp_path):
    """Revive and fork ask the cap of a record as the Bot after freeing the spare."""
    from kiro_crew.dashboard.state import worker_cap_refusal

    state, caller, _execution, _started, goal = bot_goal
    _set_cap(tmp_path, 1)
    _adopt()
    ready = await goal()
    assert ready is not None
    record = read_vouched_session_execution(effective_session_key(state.get_slot(ready.key)))
    assert record is not None and record.member_id

    assert worker_cap_refusal(state, record) is not None, "the open spare holds its seat"
    await ready_worker.free_bot_spare_seat(state, record)

    assert worker_cap_refusal(state, record) is None
    assert ready.key not in state._slots and state._ready_workers == {}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "cap,running,opens", [(1, 0, True), (1, 1, False), (2, 1, True), (2, 2, False)]
)
async def test_a_bots_spare_opens_only_when_a_create_would_fit(
    bot_goal, tmp_path, cap, running, opens
):
    state, caller, _execution, _started, goal = bot_goal
    _set_cap(tmp_path, cap)
    _adopt()
    for _ in range(running):
        await sc.create_session(state, caller_session_key=slot_history_key(caller))

    assert (await goal() is not None) is opens


@pytest.mark.asyncio
async def test_no_next_spare_once_the_surface_is_closed_to_bots(bot_goal, monkeypatch):
    from kiro_crew import work_ledger
    from kiro_crew.session_ledger_layout import ledger_key

    state, caller, _execution, _started, goal = bot_goal
    work_ledger.ensure_conductor(ledger_key(slot_history_key(caller)), goal="ship it")
    ready = await goal()
    assert ready is not None

    monkeypatch.setattr(sc, "member_admitted_to_scoped_surface", lambda sk, store: False)
    taken = await ready_worker.take(state, slot_history_key(caller), "Task", ready.want)
    for _ in range(5):
        await asyncio.gather(*list(state._background_tasks))

    assert taken is not None and state._ready_workers == {}


@pytest.mark.asyncio
async def test_the_next_spare_opens_for_a_bot_while_its_goal_is_on_the_board(bot_goal):
    from kiro_crew import work_ledger
    from kiro_crew.session_ledger_layout import ledger_key

    state, caller, _execution, started, goal = bot_goal
    work_ledger.ensure_conductor(ledger_key(slot_history_key(caller)), goal="ship it")
    ready = await goal()
    assert ready is not None

    taken = await ready_worker.take(state, slot_history_key(caller), "Task", ready.want)
    for _ in range(5):
        await asyncio.gather(*list(state._background_tasks))

    assert taken is not None and taken["target"] == ready.key
    spare = state._ready_workers.get(caller.key)
    assert spare is not None and spare.bot and spare.key != ready.key
    assert state.get_slot(spare.key).agent == MATE_WORKER_AGENT
    assert {"slot": spare.key, "debounce": 0.0, "bot_worker": True} in started


@pytest.mark.asyncio
async def test_a_bots_spare_built_on_its_older_crewmate_file_is_not_handed_over(bot_goal):
    """The worker takes its Bot's kit from that file when it starts."""
    from kiro_crew.agent import session_agent_spec_path
    from kiro_crew.config import paths as paths_mod

    state, caller, _execution, _started, goal = bot_goal
    folder = paths_mod.mate_agents_dir()
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "pixel.json").write_text('{"name": "pixel"}', encoding="utf-8")
    own = session_agent_spec_path("pixel", agents_dir=folder)
    assert own is not None, "the Bot's own crewmate file"
    ready = await goal()
    assert ready is not None

    own.write_text(own.read_text(encoding="utf-8") + "\n", encoding="utf-8")
    taken = await ready_worker.take(state, slot_history_key(caller), "Task", ready.want)

    assert taken is None and ready.key not in state._slots


@pytest.mark.asyncio
async def test_a_bots_bare_create_takes_its_spare(bot_goal):
    """A Bot's create that names no agent opens the same worker: it takes the spare."""
    state, caller, _execution, _started, goal = bot_goal
    ready = await goal()
    assert ready is not None

    bare = {**ready.want, "agent": "", "agent_kind": ""}
    taken = await ready_worker.take(state, slot_history_key(caller), "Task", bare)

    assert taken is not None and taken["target"] == ready.key


def test_a_bots_bare_create_does_not_match_a_stock_spare(bot_goal):
    state, caller, _execution, _started, _goal = bot_goal
    slot = state.get_or_create_slot("stock-spare")
    slot.agent = "kirocrew-worker"
    want = {"agent": slot.agent, "agent_kind": "template"}
    ready = ready_worker.Ready(want, frozenset(), (caller.workspace, ""), slot=slot, bot=True)

    assert ready_worker._same_create(ready, want)
    assert not ready_worker._same_create(ready, {"agent": "", "agent_kind": ""})


@pytest.mark.asyncio
async def test_another_create_while_the_spare_opens_closes_it(bot_goal, tmp_path):
    state, caller, _execution, _started, _goal = bot_goal
    _set_cap(tmp_path, 1)
    _adopt()
    app = web.Application()
    app["state"] = state
    req = make_mocked_request(
        "POST",
        "/api/work-ledger/record",
        app=app,
        headers={"X-Session-Key": slot_history_key(caller)},
    )
    req["internal_auth"] = True
    await ready_worker.open_after_goal(req, state)
    opening = state._ready_workers[caller.key]
    other = {**opening.want, "reasoning_effort": "high"}

    assert await ready_worker.take(state, slot_history_key(caller), "Task", other) is None
    made = await sc.create_session(
        state, caller_session_key=slot_history_key(caller), title="Task", **other
    )

    assert made["target"] != opening.key and opening.key not in state._slots
    assert state._ready_workers == {}
