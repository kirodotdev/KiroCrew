"""A conductor's Approve for me reaches the workers it creates and the turns it sends them.

Each test pins one rule of ``approve_for_me_lineage``: a worker born while the
conductor's owner turn holds the mode starts with it, the conductor's own send keeps it
on in the worker, a lowering is at once, a raise waits for an idle restart, and every
check the owner test makes still holds the worker off.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_state
from session_control_helpers import (  # noqa: F401 -- the autouse fixtures register by import
    _agent_resolves,
    _busy,
    _enabled_fixture,
    _fresh_create_budget,
    _fresh_stop_windows,
    _key,
    _slot,
)

from kiro_crew.acp import kas_approve_for_me as engine
from kiro_crew.acp.types import ACP_BACKENDS_APPROVE_FOR_ME
from kiro_crew.dashboard import approve_for_me as afm
from kiro_crew.dashboard import approve_for_me_lineage as lineage
from kiro_crew.dashboard import session_control as sc
from kiro_crew.dashboard.chat_handlers import (
    _apply_inherited_postures,
    _approve_for_me_field,
    api_chat_mode,
    effective_session_key,
)

_KAS = next(iter(ACP_BACKENDS_APPROVE_FOR_ME))


@web.middleware
async def _owner(request: web.Request, handler):
    request["app"] = ""
    request["user"] = "local-app"
    return await handler(request)


def _set_mode(state, slot_key: str, mode: str) -> None:
    async def go() -> None:
        app = web.Application(middlewares=[_owner])
        app["state"] = state
        app.router.add_post("/api/chat/mode", api_chat_mode)
        async with TestClient(TestServer(app)) as client:
            resp = await client.post("/api/chat/mode", json={"mode": mode, "slot": slot_key})
            assert resp.status == 200, await resp.text()
        await _settled(state)

    asyncio.run(go())


async def _settled(state) -> None:
    """Wait for every restart task the walk started."""
    while tasks := lineage.tasks_of(state):
        await asyncio.gather(*tasks)


def _walk(state, root) -> None:
    """*root*'s workers take its mode, as a pick on it hands it down, and every restart ends."""

    async def go() -> None:
        _apply_inherited_postures(state, root, may_raise=True, audit_caller=lambda c: c)
        await _settled(state)

    asyncio.run(go())


def _create(state, caller):
    created = asyncio.run(
        sc.create_session(
            state, caller_session_key=_key(caller), caller_turn=_entry(state, _key(caller))
        )
    )
    child = state.get_slot(created["target"])
    assert child is not None
    return child


def _entry(state, caller_session_key: str):
    """What a session-control route keeps of the caller's turn when its request arrives."""
    return lineage.entry_turn(state, caller_session_key)


def _keys(state) -> set[str]:
    return afm.approve_for_me_keys(state)


def _on(state, slot) -> bool:
    return effective_session_key(slot) in _keys(state)


def _on_harness(monkeypatch, backend: str) -> None:
    """Every chat starts on *backend*."""
    from kiro_crew.dashboard import chat_handlers
    from kiro_crew.dashboard.chat_api import slot_effort

    monkeypatch.setattr(chat_handlers, "configured_backend_for_session", lambda *_a: backend)
    pick = AsyncMock(return_value=backend)
    monkeypatch.setattr(slot_effort, "_configured_backend_for_slot", pick)
    monkeypatch.setattr(chat_handlers, "_configured_backend_for_slot", pick)


@pytest.fixture
def state(tmp_path, monkeypatch):
    return lineage_state(tmp_path, monkeypatch)


def lineage_state(tmp_path, monkeypatch):
    """A dashboard state where Approve for me can run, on a harness that holds it."""
    monkeypatch.setattr(afm, "approve_for_me_permitted", lambda: True)
    monkeypatch.setattr(afm, "profile_binds", lambda _key, _agent="": False)
    monkeypatch.setattr(engine, "_ENGINE_SUPPORT", [True])
    _on_harness(monkeypatch, _KAS)
    st = _make_state(tmp_path)
    # The session store folds no key, as for the dashboard keys these tests use.
    st.sessions._fold_key = lambda key: key
    st.broadcast_ws = MagicMock()
    st.push_slots_update = MagicMock()
    st.owner_id = ""
    return st


def _conductor(state, *, owner_turn: bool = True):
    """A conductor holding Approve for me, its owner's turn running."""
    conductor = _slot(state, "chat-root")
    _keys(state).add(effective_session_key(conductor))
    _busy(conductor)
    conductor._turn_owner_sent = owner_turn
    return conductor


def _idle(slot) -> None:
    slot.task = None
    slot._turn_owner_sent = False


def _creator_turn(worker, conductor, people: tuple[str, ...] = ()) -> None:
    """*worker* runs a turn its conductor's owner turn sent."""
    _busy(worker)
    worker._turn_owner_sent = False
    worker._turn_mode_opener = True
    lineage.note_turn_sender(worker, lineage.CreatorSend(conductor.key, people))


def _sent_now(state, conductor) -> str:
    """What a send from *conductor*'s running turn carries."""
    return lineage.live_sender(conductor.key, lineage.entry_turn(state, _key(conductor)))


def _worker_on_creators_send(state):
    conductor = _conductor(state)
    worker = _create(state, conductor)
    _idle(conductor)
    _creator_turn(worker, conductor)
    return conductor, worker


# -- at birth --


def test_a_worker_born_under_approve_for_me_reports_it_on(state):
    conductor = _conductor(state)
    worker = _create(state, conductor)

    assert _on(state, worker) and worker._posture_inherited is True
    assert _approve_for_me_field(state, worker, _KAS) == {"approve_for_me": True}
    assert lineage.hands_on(state, conductor)


def test_a_create_reads_the_turn_that_asked_not_one_that_started_during_its_awaits(state):
    conductor = _conductor(state, owner_turn=False)
    snapshot = _entry(state, _key(conductor))
    conductor._turn_owner_sent = True  # an owner turn starts during the create's awaits

    created = asyncio.run(
        sc.create_session(state, caller_session_key=_key(conductor), caller_turn=snapshot)
    )

    assert snapshot is None and not _on(state, state.get_slot(created["target"]))


def test_a_create_given_no_snapshot_hands_nothing_on(state):
    """A caller that is no session-control request (a workflow's, a channel's) passes none."""
    conductor = _conductor(state)

    created = asyncio.run(sc.create_session(state, caller_session_key=_key(conductor)))

    assert not _on(state, state.get_slot(created["target"]))


def test_a_send_carries_the_turn_that_wrote_it_not_one_that_started_during_its_awaits(
    state, monkeypatch
):
    from kiro_crew.dashboard import chat_runner

    started: list[dict] = []

    async def capture(*_args, **kwargs) -> None:
        started.append(kwargs)

    monkeypatch.setattr(chat_runner, "_run_chat", capture)
    conductor = _conductor(state, owner_turn=False)
    worker = _create(state, conductor)
    snapshot = _entry(state, _key(conductor))
    conductor._turn_owner_sent = True  # an owner turn starts during the send's awaits

    async def send() -> None:
        await sc.send_to_target(
            state,
            caller_session_key=_key(conductor),
            target=worker.key,
            message="go",
            caller_turn=snapshot,
        )
        await asyncio.sleep(0)

    asyncio.run(send())

    assert not isinstance(started[0].get("_live_sender_key", ""), lineage.CreatorSend)


def test_a_teammate_removed_before_the_birth_grant_hands_nothing_on(state, monkeypatch):
    from kiro_crew.shared_crew import turn_sender

    conductor = _conductor(state)
    snapshot = lineage.CreatorTurn(("alice",), "dashboard:mode:alice")
    monkeypatch.setattr(turn_sender, "rights_hold", lambda people: "alice" not in people)

    created = asyncio.run(
        sc.create_session(state, caller_session_key=_key(conductor), caller_turn=snapshot)
    )

    assert not _on(state, state.get_slot(created["target"]))


class _Request(dict):
    """A session-control request from *caller*'s session, as the routes read it."""

    def __init__(self, state, caller) -> None:
        super().__init__()
        self.app = {"state": state}
        self.headers = {"X-Session-Key": _key(caller)}


@pytest.mark.parametrize("owner_turn_at_entry", [False, True])
def test_a_creates_first_message_carries_the_turn_that_asked_for_the_create(
    state, monkeypatch, owner_turn_at_entry
):
    """The create's first message is read from the turn the request arrived in, whichever
    turn runs once the create's awaits are over: an owner turn that starts meanwhile gives
    nothing, and an outside steer meanwhile takes nothing back."""
    from kiro_crew.dashboard import chat_runner
    from kiro_crew.dashboard.handlers import session_control as routes

    started: list[dict] = []

    async def capture(*_args, **kwargs) -> None:
        started.append(kwargs)

    monkeypatch.setattr(chat_runner, "_run_chat", capture)
    conductor = _conductor(state, owner_turn=owner_turn_at_entry)
    worker = _create(state, conductor)
    request = _Request(state, conductor)
    routes._note_sender(request)
    routes._note_caller_turn(request)
    # During the create's awaits the conductor's turn changes the other way.
    if owner_turn_at_entry:
        conductor._turn_foreign_steered = True
    else:
        conductor._turn_owner_sent = True

    async def deliver() -> None:
        await routes._deliver_first_message(request, state, {"target": worker.key}, "go")
        await asyncio.sleep(0)

    asyncio.run(deliver())

    sent = started[0].get("_live_sender_key", "")
    assert isinstance(sent, lineage.CreatorSend) is owner_turn_at_entry


def test_a_worker_born_in_a_turn_the_owner_did_not_send_starts_off(state):
    """A cron delivery or a loop wake that opened the conductor's turn hands nothing on."""
    conductor = _conductor(state, owner_turn=False)
    worker = _create(state, conductor)

    assert not _on(state, worker)


# -- the conductor's sends --


def test_a_conductors_send_keeps_it_on_in_the_worker(state):
    _conductor_slot, worker = _worker_on_creators_send(state)

    assert afm.owner_allows(state, effective_session_key(worker)) is True


def test_a_send_from_a_turn_without_the_owners_rights_is_a_plain_key(state):
    """A cron-opened conductor turn's send carries no rights, so the worker's turn ends off."""
    conductor = _conductor(state, owner_turn=False)
    sent = _sent_now(state, conductor)
    assert sent == conductor.key and not isinstance(sent, lineage.CreatorSend)

    conductor._turn_owner_sent = True
    assert isinstance(_sent_now(state, conductor), lineage.CreatorSend)


def test_a_worker_turn_no_creator_send_opened_holds_it_off(state):
    """A cron delivery, a loop wake or a sub-agent completion carries no creator send."""
    conductor, worker = _worker_on_creators_send(state)
    lineage.note_turn_sender(worker, conductor.key)  # a plain key: not from an owner's turn

    assert afm.owner_allows(state, effective_session_key(worker)) is False


@pytest.mark.parametrize("flag", ["_turn_channel_narrowed", "_turn_channel_origin"])
def test_channel_text_in_the_worker_turn_holds_it_off(state, flag):
    _conductor_slot, worker = _worker_on_creators_send(state)
    setattr(worker, flag, True)

    assert afm.owner_allows(state, effective_session_key(worker)) is False


def test_a_steer_from_anyone_but_the_creators_owner_turn_ends_the_creator_send(state):
    conductor, worker = _worker_on_creators_send(state)
    lineage.note_steer(worker, lineage.CreatorSend(conductor.key, ("tm",)))
    assert worker._turn_creator_sent.people == ("tm",)

    lineage.note_steer(worker, conductor.key)

    assert worker._turn_creator_sent is None
    assert afm.owner_allows(state, effective_session_key(worker)) is False


def test_a_card_turn_on_the_worker_holds_it_off(state):
    from kiro_crew.dashboard import card_send

    _conductor_slot, worker = _worker_on_creators_send(state)
    key = effective_session_key(worker)
    with card_send.card_turn(key):
        assert afm.owner_allows(state, key) is False
    assert afm.owner_allows(state, key) is True


def test_a_governance_profile_bound_to_the_workers_agent_holds_it_off(state, monkeypatch):
    _conductor_slot, worker = _worker_on_creators_send(state)
    worker.agent = "bound-agent"
    monkeypatch.setattr(afm, "profile_binds", lambda _key, agent="": agent == "bound-agent")

    assert afm.owner_allows(state, effective_session_key(worker)) is False


def test_a_workers_own_normal_pick_is_kept(state):
    conductor, worker = _worker_on_creators_send(state)
    _idle(worker)

    _set_mode(state, worker.key, "normal")
    assert not _on(state, worker) and worker._posture_inherited is False

    _walk(state, conductor)
    assert not _on(state, worker)


def test_an_unverified_creation_edge_keeps_the_send_from_counting(state):
    conductor = _conductor(state)
    _idle(conductor)
    claimer = _slot(state, "chat-claimer")
    claimer._created_by = conductor.key  # as a restored metadata line would set it
    claimer._posture_inherited = True
    _keys(state).add(effective_session_key(claimer))
    _creator_turn(claimer, conductor)

    assert afm.owner_allows(state, effective_session_key(claimer)) is False


@pytest.mark.parametrize("admitted", [True, False])
def test_a_teammates_send_counts_only_while_they_are_admitted(state, monkeypatch, admitted):
    """A send from an admitted teammate's conductor turn keeps it on; one who lost access does not."""
    from kiro_crew.shared_crew import turn_sender

    conductor = _conductor(state)
    worker = _create(state, conductor)
    _idle(conductor)
    _creator_turn(worker, conductor, people=("teammate:tm",))
    monkeypatch.setattr(turn_sender, "_admitted", lambda _key: admitted)

    assert afm.owner_allows(state, effective_session_key(worker)) is admitted


def test_the_conductor_turned_off_ends_the_send(state):
    conductor, worker = _worker_on_creators_send(state)
    _keys(state).discard(effective_session_key(conductor))

    assert afm.owner_allows(state, effective_session_key(worker)) is False


def test_a_batch_carries_the_rights_only_when_every_entry_does():
    owners = lineage.CreatorSend("chat-root", ("a",))
    assert lineage.batch_sender([owners, lineage.CreatorSend("chat-root", ("b",))]).people == (
        "a",
        "b",
    )
    # Mixed with a plain send it gives no Approve for me, and vouches for the wake mark as
    # a plain send does only when its own send arrived vouched.
    assert lineage.batch_sender([owners, "chat-root"]) == ""
    clean = lineage.CreatorSend("chat-root", clean=True)
    mixed = lineage.batch_sender([clean, "chat-root"])
    assert mixed == "chat-root" and not isinstance(mixed, lineage.CreatorSend)
    assert lineage.batch_sender([owners, "chat-other"]) == ""


# -- later picks --


def test_turning_the_conductor_to_normal_turns_its_workers_off_at_once(state):
    conductor = _conductor(state)
    worker = _create(state, conductor)
    _idle(conductor)
    _busy(worker)  # mid-turn: the lowering does not wait for it

    _set_mode(state, conductor.key, "normal")

    assert not _on(state, worker) and not _on(state, conductor)


def test_reads_to_approve_for_me_raises_no_worker_on_an_unverified_edge(state):
    conductor = _slot(state, "chat-root")
    conductor._trust_reads = True
    claimer = _slot(state, "chat-claimer")
    claimer._created_by = conductor.key
    claimer._posture_inherited = True
    claimer._trust_reads = True
    real = _create(state, conductor)
    assert real._trust_reads is True

    conductor._trust_reads = False
    _keys(state).add(effective_session_key(conductor))
    _walk(state, conductor)

    assert _on(state, real) and real._trust_reads is False
    assert not _on(state, claimer)


def test_a_bot_worker_is_never_raised(state, monkeypatch):
    from kiro_crew.dashboard import background_tasks

    conductor = _slot(state, "chat-root")
    worker = _create(state, conductor)
    monkeypatch.setattr(background_tasks, "is_bot_slot", lambda slot: slot is worker)
    _keys(state).add(effective_session_key(conductor))

    _walk(state, conductor)

    assert not _on(state, worker)


def test_all_chats_approve_for_me_reaches_the_conductors_workers(state):
    from kiro_crew.dashboard import mode_scope

    conductor = _slot(state, "chat-root")
    worker = _create(state, conductor)

    async def press() -> None:
        await mode_scope.apply_all_chats(state, "approve_for_me")
        await _settled(state)

    asyncio.run(press())
    assert _on(state, conductor) and _on(state, worker)


def test_a_worker_on_a_harness_without_approve_for_me_never_takes_it(state, monkeypatch):
    _on_harness(monkeypatch, "not-a-kas-harness")
    conductor = _conductor(state)
    born = _create(state, conductor)
    assert not _on(state, born)

    _idle(conductor)
    _walk(state, conductor)
    assert not _on(state, born)


def test_ending_the_conductors_approve_for_me_ends_its_workers(state):
    """A per-chat YOLO pick (or any caller of ``end_approve_for_me``) lowers its workers."""
    from kiro_crew.dashboard.chat_handlers import end_approve_for_me

    conductor = _conductor(state)
    worker = _create(state, conductor)
    grandchild = _create(state, worker)
    _idle(conductor)
    assert _on(state, worker)

    async def end() -> None:
        await end_approve_for_me(state, [conductor])
        await _settled(state)

    asyncio.run(end())
    assert not _on(state, worker) and not _on(state, grandchild)


@pytest.mark.parametrize("how", ["trust", "closed", "profile"])
def test_an_inherited_key_counts_only_while_the_conductor_holds_the_mode(state, monkeypatch, how):
    """However the conductor's mode ended, an owner turn in the worker gets nothing."""
    conductor = _conductor(state)
    worker = _create(state, conductor)
    _idle(conductor)
    _busy(worker)
    worker._turn_owner_sent = True
    key = effective_session_key(worker)
    assert afm.owner_allows(state, key) is True

    if how == "trust":
        conductor._trust = True
    elif how == "closed":
        del state._slots[conductor.key]
    else:
        root_key = effective_session_key(conductor)
        monkeypatch.setattr(afm, "profile_binds", lambda k, _agent="": k == root_key)

    assert afm.owner_allows(state, key) is False


def test_a_conductor_turn_an_outside_text_steered_hands_nothing_on(state):
    conductor = _conductor(state)
    conductor._turn_foreign_steered = True

    sent = _sent_now(state, conductor)
    assert not isinstance(sent, lineage.CreatorSend)
    assert not _on(state, _create(state, conductor))


def test_a_fork_made_under_approve_for_me_starts_with_it_and_is_audited(state, monkeypatch):
    from kiro_crew import sel as sel_mod
    from kiro_crew.dashboard import chat_fork
    from kiro_crew.dashboard.chat_persistence import _save_slot_to_history
    from kiro_crew.dashboard.chat_utils_slots import slot_history_key

    rows: list[dict] = []
    log = SimpleNamespace(log_api_access=lambda **row: rows.append(row))
    monkeypatch.setattr(sel_mod, "sel", lambda: log)
    monkeypatch.setattr(chat_fork, "sel", lambda: MagicMock())
    conductor = _conductor(state)
    conductor.append("user", "question", "msg msg-u")
    conductor.append("assistant", "answer", "msg msg-a")
    conductor.drain()
    _save_slot_to_history(state, conductor, closed=False)

    result = asyncio.run(
        sc.fork_session(
            state,
            caller_session_key=slot_history_key(conductor),
            caller_turn=_entry(state, slot_history_key(conductor)),
        )
    )

    fork = state.get_slot(result["target"])
    assert _on(state, fork) and fork._posture_inherited is True
    assert [r["resources"] for r in rows if r["operation"] == "mode_change:inherited"] == [
        f"{fork.key}=approve_for_me|from:{conductor.key}"
    ]


def test_a_worker_born_with_approve_for_me_is_audited(state, monkeypatch):
    from kiro_crew import sel as sel_mod

    rows: list[dict] = []
    log = SimpleNamespace(log_api_access=lambda **row: rows.append(row))
    monkeypatch.setattr(sel_mod, "sel", lambda: log)
    conductor = _conductor(state)
    worker = _create(state, conductor)

    assert [r["resources"] for r in rows if r["operation"] == "mode_change:inherited"] == [
        f"{worker.key}=approve_for_me|from:{conductor.key}"
    ]


def _route(state):
    from kiro_crew.dashboard.chat_handlers import api_chat_slot_approve_for_me

    app = web.Application(middlewares=[_owner])
    app["state"] = state
    app.router.add_post("/api/chat/slots/{slot}/approve-for-me", api_chat_slot_approve_for_me)
    return app


def _pick_approve_for_me(state, monkeypatch, slot) -> None:
    from kiro_crew.dashboard import chat_handlers, mode_scope

    monkeypatch.setattr(chat_handlers, "approve_for_me_refresh_engine_support", lambda: True)
    monkeypatch.setattr(mode_scope, "save_widening", AsyncMock(return_value=True))

    async def go() -> None:
        async with TestClient(TestServer(_route(state))) as client:
            resp = await client.post(
                f"/api/chat/slots/{slot.key}/approve-for-me", json={"enabled": True}
            )
            assert resp.status == 200, await resp.text()
        await _settled(state)

    asyncio.run(go())


def test_picking_approve_for_me_on_a_reads_conductor_keeps_a_busy_workers_reads(state, monkeypatch):
    conductor = _slot(state, "chat-root")
    conductor._trust_reads = True
    worker = _create(state, conductor)
    _busy(worker)

    _pick_approve_for_me(state, monkeypatch, conductor)

    assert _on(state, conductor)
    assert worker._trust_reads is True and not _on(state, worker)


def test_all_chats_approve_for_me_on_a_reads_conductor_keeps_a_busy_workers_reads(state):
    from kiro_crew.dashboard import mode_scope

    conductor = _slot(state, "chat-root")
    conductor._trust_reads = True
    worker = _create(state, conductor)
    _busy(worker)

    async def press() -> None:
        await mode_scope.apply_all_chats(state, "approve_for_me")
        await _settled(state)

    asyncio.run(press())
    assert _on(state, conductor)
    assert worker._trust_reads is True and not _on(state, worker)


def test_a_person_re_picking_an_inherited_approve_for_me_makes_it_the_workers_own(
    state, monkeypatch
):
    conductor = _conductor(state)
    worker = _create(state, conductor)
    _idle(conductor)
    assert _on(state, worker) and worker._posture_inherited is True

    _pick_approve_for_me(state, monkeypatch, worker)
    _set_mode(state, conductor.key, "normal")

    assert worker._posture_inherited is False and _on(state, worker)


def _pick_rows(rows: list[dict]) -> list[str]:
    return [r["resources"] for r in rows if r["operation"] == "mode_change:approve_for_me"]


def test_re_picking_an_inherited_approve_for_me_audits_the_change_to_the_workers_own(
    state, monkeypatch
):
    rows = _rows(monkeypatch)
    conductor = _conductor(state)
    worker = _create(state, conductor)
    _idle(conductor)
    rows.clear()

    _pick_approve_for_me(state, monkeypatch, worker)

    assert worker._posture_inherited is False and _pick_rows(rows) == [worker.key]


def test_a_teammate_revoked_while_a_re_pick_waits_does_not_make_the_mode_the_workers_own(
    state, monkeypatch
):
    from kiro_crew.dashboard import chat_handlers, mode_scope

    conductor = _conductor(state)
    worker = _create(state, conductor)
    _idle(conductor)
    revoked: list[bool] = []

    async def revoke_meanwhile(_state) -> None:
        revoked.append(True)

    monkeypatch.setattr(chat_handlers, "_shared_crew_teammate", lambda _r: True)
    monkeypatch.setattr(
        "kiro_crew.dashboard.deny_override.teammate_still_acting",
        lambda _request, _slot=None: not revoked,
    )
    monkeypatch.setattr(mode_scope, "until_kept_is_read", revoke_meanwhile)
    monkeypatch.setattr(chat_handlers, "approve_for_me_refresh_engine_support", lambda: True)

    async def go() -> int:
        async with TestClient(TestServer(_route(state))) as client:
            resp = await client.post(
                f"/api/chat/slots/{worker.key}/approve-for-me", json={"enabled": True}
            )
            return resp.status

    assert asyncio.run(go()) != 200
    assert revoked and worker._posture_inherited is True and _on(state, worker)


def test_re_picking_a_workers_own_approve_for_me_writes_no_row(state, monkeypatch):
    rows = _rows(monkeypatch)
    conductor = _conductor(state)
    worker = _create(state, conductor)
    _idle(conductor)
    _pick_approve_for_me(state, monkeypatch, worker)
    rows.clear()

    _pick_approve_for_me(state, monkeypatch, worker)

    assert _pick_rows(rows) == []


def test_a_worker_a_governance_profile_binds_is_born_without_the_key(state, monkeypatch):
    conductor = _conductor(state)
    root_key = effective_session_key(conductor)
    monkeypatch.setattr(afm, "profile_binds", lambda key, _agent="": key != root_key)

    worker = _create(state, conductor)

    assert not _on(state, worker)


def test_an_admitted_teammates_steer_in_a_session_keeps_the_creator_send(state):
    conductor, worker = _worker_on_creators_send(state)

    lineage.note_steer(worker, "", teammate=True)

    assert isinstance(worker._turn_creator_sent, lineage.CreatorSend)
    lineage.note_steer(worker, "")
    assert worker._turn_creator_sent is None


def test_a_set_all_chats_press_reaches_the_workers_of_a_chat_already_on_it(state):
    """A worker born on Normal (a cron turn made it) follows when All chats picks the mode."""
    from kiro_crew.dashboard import mode_scope

    conductor = _conductor(state, owner_turn=False)
    worker = _create(state, conductor)
    _idle(conductor)
    assert not _on(state, worker)

    async def press() -> None:
        await mode_scope.apply_all_chats(state, "approve_for_me")
        await _settled(state)

    asyncio.run(press())
    assert _on(state, worker)


def test_a_teammate_written_conductors_send_still_carries_its_owner_turn(state, monkeypatch):
    """The send's rights come from the conductor's turn, not its wake mark."""
    from kiro_crew.dashboard import chat_runner

    started: list[dict] = []

    async def capture(*_args, **kwargs) -> None:
        started.append(kwargs)

    monkeypatch.setattr(chat_runner, "_run_chat", capture)
    conductor = _conductor(state)
    worker = _create(state, conductor)
    conductor._wake_foreign_wrote = True  # a teammate's turn in a session marks it
    snapshot = _entry(state, _key(conductor))

    async def send() -> None:
        await sc.send_to_target(
            state,
            caller_session_key=_key(conductor),
            target=worker.key,
            message="go",
            caller_turn=snapshot,
        )
        await asyncio.sleep(0)

    asyncio.run(send())
    sent = started[0]["_live_sender_key"]
    assert isinstance(sent, lineage.CreatorSend) and sent.clean is False


@pytest.mark.parametrize("busy", [False, True])
def test_a_trust_worker_raised_to_approve_for_me_stops_storing_auto(state, monkeypatch, busy):
    """Its sub-agents and channel cards read the stored policy, which must not stay "auto"."""
    conductor = _slot(state, "chat-root")
    conductor._trust = True
    worker = _create(state, conductor)
    assert worker._trust is True
    if busy:
        _busy(worker)
    state.sessions.set_approval_policy.reset_mock()

    _pick_approve_for_me(state, monkeypatch, conductor)

    stored = [
        c.args[1]
        for c in state.sessions.set_approval_policy.call_args_list
        if c.args[0] == effective_session_key(worker)
    ]
    assert worker._trust is False and stored and stored[-1] == ""


def test_a_fork_holds_its_key_before_anything_runs_and_a_withdrawn_one_gives_it_back(
    state, monkeypatch
):
    from kiro_crew.dashboard import approval_news, chat_fork
    from kiro_crew.dashboard.chat_persistence import _save_slot_to_history
    from kiro_crew.dashboard.chat_utils_slots import slot_history_key

    held: list[bool] = []
    monkeypatch.setattr(
        approval_news, "tell_fork", lambda _src, child: held.append(_on(state, child))
    )
    monkeypatch.setattr(chat_fork, "sel", lambda: MagicMock())
    conductor = _conductor(state)
    conductor.append("user", "question", "msg msg-u")
    conductor.drain()
    _save_slot_to_history(state, conductor, closed=False)

    result = asyncio.run(
        sc.fork_session(
            state,
            caller_session_key=slot_history_key(conductor),
            caller_turn=_entry(state, slot_history_key(conductor)),
        )
    )

    assert held == [True]  # before the transcript copy and the fork's save
    fork = state.get_slot(result["target"])
    asyncio.run(chat_fork._withdraw_fork_child(state, fork, announced=False))
    assert not _on(state, fork)


def test_a_failed_birth_leaves_no_key_and_no_audit_row(state, monkeypatch):
    from kiro_crew import sel as sel_mod

    rows: list[dict] = []
    monkeypatch.setattr(sel_mod, "sel", lambda: SimpleNamespace(log_api_access=rows.append))
    conductor = _conductor(state)
    before = set(_keys(state))
    monkeypatch.setattr(
        state.conversation_log, "update_metadata", MagicMock(side_effect=OSError("disk"))
    )

    with pytest.raises(OSError):
        asyncio.run(
            sc.create_session(
                state,
                caller_session_key=_key(conductor),
                caller_turn=_entry(state, _key(conductor)),
            )
        )

    assert _keys(state) == before
    assert not rows


@pytest.mark.parametrize("via,carries", [("session_create", True), ("session_broadcast", False)])
def test_a_creates_first_message_carries_the_owner_turn_and_a_broadcast_does_not(
    state, monkeypatch, via, carries
):
    from kiro_crew.dashboard import chat_runner

    started: list[dict] = []

    async def capture(*_args, **kwargs) -> None:
        started.append(kwargs)

    monkeypatch.setattr(chat_runner, "_run_chat", capture)
    conductor = _conductor(state)
    worker = _create(state, conductor)

    async def send() -> None:
        await sc.send_to_target(
            state,
            caller_session_key=_key(conductor),
            target=worker.key,
            message="go",
            via=via,
            caller_turn=_entry(state, _key(conductor)),
        )
        await asyncio.sleep(0)

    asyncio.run(send())
    assert isinstance(started[0].get("_live_sender_key", ""), lineage.CreatorSend) is carries


def test_a_send_that_arrived_unvouched_never_vouches_for_the_wake_later(state):
    from kiro_crew.dashboard.background_tasks import creator_vouches

    conductor = _conductor(state)
    worker = _create(state, conductor)
    conductor._wake_foreign_wrote = False  # the mark the owner's Trust pick later clears

    assert creator_vouches(state, worker, lineage.CreatorSend(conductor.key, clean=True))
    assert not creator_vouches(state, worker, lineage.CreatorSend(conductor.key, clean=False))
    sent = lineage.batch_sender(
        [lineage.CreatorSend(conductor.key, clean=True), lineage.CreatorSend(conductor.key)]
    )
    assert sent.clean is False


def test_ending_a_conductors_mode_lowers_its_workers_before_any_restart(state, monkeypatch):
    """An on-pick made during the off-pick's restart is not undone by it."""
    from kiro_crew.dashboard import chat_handlers
    from kiro_crew.dashboard.chat_handlers import end_approve_for_me

    conductor = _conductor(state)
    worker = _create(state, conductor)
    _idle(conductor)
    seen: list[bool] = []

    async def restart(_state, slot, _key) -> bool:
        if slot is conductor:
            seen.append(_on(state, worker))
            _keys(state).add(effective_session_key(worker))  # the newer pick's grant
        return True

    monkeypatch.setattr(chat_handlers, "_restart_for_approve_for_me", restart)
    asyncio.run(end_approve_for_me(state, [conductor]))

    assert seen == [False] and _on(state, worker)


def _raise_during(monkeypatch, worker, during) -> None:
    """The worker's restart runs *during*, then answers with what it returns or raises."""
    from kiro_crew.dashboard import chat_handlers

    async def restart(_state, slot, _key):
        return during() if slot is worker else True

    monkeypatch.setattr(chat_handlers, "_restart_for_approve_for_me", restart)


def test_a_revived_worker_holds_its_key_before_it_is_published(state, monkeypatch):
    from session_control_revive_helpers import _archive

    conductor = _conductor(state)
    peer = _slot(state, "chat-2")
    peer._created_by = conductor.key
    key = _archive(state, conductor, peer)
    monkeypatch.setattr(sc, "_slot_tree_parent", lambda k: (True, conductor.key, {}))
    monkeypatch.setattr(sc, "_creation_parent", lambda k: conductor.key)
    seen: list[bool] = []

    class Building(set):
        """The slots still being built: the revived worker is published when it leaves."""

        def discard(self, name):
            if name == key and name in self:
                seen.append(_on(state, state._slots[name]))
            super().discard(name)

    state._slots_under_construction = Building(state._slots_under_construction)
    # A delete that lands after the last check withdraws the revive before it is published.
    in_flight = state.conversation_log.delete_in_flight
    monkeypatch.setattr(state.conversation_log, "delete_in_flight", lambda _key: True)
    with pytest.raises(sc.SessionControlError):
        asyncio.run(
            sc.revive_session(
                state,
                caller_session_key=_key(conductor),
                target=key,
                caller_turn=_entry(state, _key(conductor)),
            )
        )
    assert f"dashboard:{key}" not in _keys(state)

    monkeypatch.setattr(state.conversation_log, "delete_in_flight", in_flight)
    asyncio.run(
        sc.revive_session(
            state,
            caller_session_key=_key(conductor),
            target=key,
            caller_turn=_entry(state, _key(conductor)),
        )
    )
    assert seen[-1] is True and _on(state, state._slots[key])


def test_lowering_a_conductors_workers_is_audited(state, monkeypatch):
    from kiro_crew.dashboard.chat_handlers import end_approve_for_me

    conductor = _conductor(state)
    worker = _create(state, conductor)
    _idle(conductor)
    rows = _rows(monkeypatch)

    asyncio.run(end_approve_for_me(state, [conductor], "dashboard:chat_yolo"))

    assert [
        (r["caller"], r["resources"]) for r in rows if r["operation"] == "mode_change:inherited"
    ] == [("dashboard:chat_yolo", f"{worker.key}=normal|from:{conductor.key}")]


def _reads_worker(state, *, busy: bool):
    """A worker on Reads under a conductor that just moved from Reads to Approve for me."""
    conductor = _slot(state, "chat-root")
    conductor._trust_reads = True
    worker = _create(state, conductor)
    if busy:
        _busy(worker)
    conductor._trust_reads = False
    _keys(state).add(effective_session_key(conductor))
    return conductor, worker


def test_a_busy_worker_is_skipped_and_keeps_what_it_holds(state):
    """As a busy chat refuses its own pick and All chats skips it."""
    conductor, worker = _reads_worker(state, busy=True)

    _walk(state, conductor)

    assert worker._trust_reads is True and not _on(state, worker)


def test_a_busy_trust_worker_ends_on_normal_under_an_approve_for_me_pick(state):
    conductor = _slot(state, "chat-root")
    conductor._trust = True
    worker = _create(state, conductor)
    _busy(worker)
    conductor._trust = False
    _keys(state).add(effective_session_key(conductor))

    _walk(state, conductor)

    assert (worker._trust, worker._trust_reads) == (False, False) and not _on(state, worker)


def test_an_idle_worker_is_raised_and_audited_when_its_restart_lands(state, monkeypatch):
    from kiro_crew import sel as sel_mod
    from kiro_crew.dashboard import chat_handlers

    rows: list[dict] = []
    log = SimpleNamespace(log_api_access=lambda **row: rows.append(row))
    monkeypatch.setattr(sel_mod, "sel", lambda: log)
    monkeypatch.setattr(chat_handlers, "sel", lambda: log)
    conductor, worker = _reads_worker(state, busy=False)

    _walk(state, conductor)

    assert worker._trust_reads is False and _on(state, worker)
    assert [r["resources"] for r in rows if r["operation"] == "mode_change:inherited"] == [
        f"{worker.key}=approve_for_me|from:{conductor.key}"
    ]


def test_a_worker_busy_at_one_pick_takes_the_next_once_its_turn_ended(state):
    conductor, worker = _reads_worker(state, busy=True)
    _walk(state, conductor)
    assert not _on(state, worker)

    _idle(worker)
    _walk(state, conductor)

    assert worker._trust_reads is False and _on(state, worker)


def test_a_worker_whose_harness_cannot_hold_it_stays_on_normal(state, monkeypatch):
    from kiro_crew.dashboard import mode_scope

    conductor, worker = _reads_worker(state, busy=False)
    monkeypatch.setattr(mode_scope, "approve_for_me_applies", AsyncMock(return_value=False))

    _walk(state, conductor)

    assert worker._trust_reads is False and not _on(state, worker)


def _restart_runs(monkeypatch, worker, during) -> None:
    """The worker's restart runs *during*, then answers with what it returns or raises."""
    from kiro_crew.dashboard import chat_handlers

    async def restart(_state, slot, _key):
        return during() if slot is worker else True

    monkeypatch.setattr(chat_handlers, "_restart_for_approve_for_me", restart)


@pytest.mark.parametrize("pick", ["normal", "trust"])
def test_a_pick_during_a_raises_restart_stands(state, monkeypatch, pick):
    conductor, worker = _reads_worker(state, busy=False)
    picks: list[int] = []

    def pick_now() -> bool:
        if not picks:
            picks.append(1)
            _keys(state).discard(effective_session_key(conductor))
            conductor._trust = pick == "trust"
            _apply_inherited_postures(state, conductor, may_raise=True, audit_caller=lambda c: c)
        return True

    _restart_runs(monkeypatch, worker, pick_now)
    _walk(state, conductor)

    assert (worker._trust, worker._trust_reads) == (pick == "trust", False)
    assert not _on(state, worker)


@pytest.mark.parametrize("restarted", [True, False])
def test_a_persons_pick_during_a_raises_restart_waits_for_it(state, monkeypatch, restarted):
    """A pick on the worker waits for the raise, then answers from what it left: the
    mode already on (the raise landed), or a pick of its own with its own restart."""
    from kiro_crew.dashboard import chat_handlers, mode_scope

    rows = _rows(monkeypatch)
    conductor, worker = _reads_worker(state, busy=False)
    monkeypatch.setattr(chat_handlers, "approve_for_me_refresh_engine_support", lambda: True)
    monkeypatch.setattr(mode_scope, "save_widening", AsyncMock(return_value=True))
    seen: dict[str, Any] = {}
    restarts: list[bool] = []

    async def go() -> None:
        async with TestClient(TestServer(_route(state))) as client:

            async def pick() -> int:
                resp = await client.post(
                    f"/api/chat/slots/{worker.key}/approve-for-me", json={"enabled": True}
                )
                return resp.status

            async def restart(_state, slot, _key):
                if slot is not worker:
                    return True
                restarts.append(True)
                if len(restarts) == 1:
                    seen["pick"] = asyncio.ensure_future(pick())
                    # The pick runs until it ends or waits on the worker's lock.
                    while not seen["pick"].done() and not worker._lock._waiters:
                        await asyncio.sleep(0)
                    seen["waited"] = not seen["pick"].done()
                    return restarted
                return True

            monkeypatch.setattr(chat_handlers, "_restart_for_approve_for_me", restart)
            _apply_inherited_postures(state, conductor, may_raise=True, audit_caller=lambda c: c)
            await _settled(state)
            seen["status"] = await seen["pick"]

    asyncio.run(go())

    assert seen["waited"] is True and seen["status"] == 200
    assert _on(state, worker) and worker._posture_inherited is False
    raised = [r for r in _inherited_rows(rows) if "=approve_for_me|" in r]
    # A landed raise is audited and the pick finds it on; one that did not land leaves
    # the pick to restart the worker itself.
    assert (len(raised), len(restarts)) == ((1, 1) if restarted else (0, 2))


def test_a_closed_conductors_workers_pickers_are_told_at_once(state, monkeypatch):
    from kiro_crew.dashboard import chat_handlers, yolo_lineage

    async def restart(_state, _slot, _key):
        return True

    monkeypatch.setattr(chat_handlers, "_restart_for_approve_for_me", restart)
    conductor = _conductor(state)
    worker = _create(state, conductor)
    _idle(conductor)
    pushed: list[bool] = []
    state.push_slots_update = MagicMock(side_effect=lambda: pushed.append(_on(state, worker)))

    async def close() -> None:
        state._slots.pop(conductor.key)
        yolo_lineage.note_close_ended(state, conductor.key, conductor, True)
        await _settled(state)

    asyncio.run(close())

    assert pushed[:1] == [False]


def test_a_workers_engine_starts_with_the_switch_while_its_conductors_card_turn_runs(
    state, monkeypatch
):
    """Only the worker's own card turn holds its switch off, as a chat's own does."""
    from kiro_crew.dashboard import card_send

    conductor = _conductor(state)
    worker = _create(state, conductor)
    _idle(conductor)
    afm.install(state)
    root, own = effective_session_key(conductor), effective_session_key(worker)
    running: set[str] = {root}
    monkeypatch.setattr(card_send, "card_turn_running", lambda key: key in running)

    assert engine.session_env(own, {}) == {engine.CLASSIFIER_MODE_ENV: engine.CLASSIFIER_MODE_ON}
    running.add(own)
    assert engine.CLASSIFIER_MODE_ENV not in (engine.session_env(own, {}) or {})


@pytest.mark.parametrize("outcome", ["turn_started", "raised"])
def test_a_restart_that_does_not_run_leaves_no_key(state, monkeypatch, outcome):
    conductor, worker = _reads_worker(state, busy=False)

    def restart() -> bool:
        if outcome == "raised":
            raise RuntimeError("reset failed")
        return False

    _restart_runs(monkeypatch, worker, restart)
    _walk(state, conductor)

    assert worker._trust_reads is False and not _on(state, worker)


def test_a_teammate_written_conductors_steer_proves_itself_for_approve_for_me(state, monkeypatch):
    """Its wake mark stays dirty, and the steer still keeps the worker's creator send."""
    from kiro_crew.dashboard import chat_delivery
    from kiro_crew.dashboard.deny_override import _crew_is_owners_alone  # noqa: F401

    monkeypatch.setattr("kiro_crew.dashboard.deny_override._crew_is_owners_alone", lambda: False)
    conductor, worker = _worker_on_creators_send(state)
    conductor._wake_foreign_wrote = True
    sent = lineage.CreatorSend(conductor.key, clean=False)
    worker._turn_creator_sent = lineage.CreatorSend(conductor.key, clean=False)
    worker._acp_client = MagicMock(supports_steer=True, steer_needs_loss_recovery=False)
    worker._acp_client.steer = AsyncMock(return_value=None)

    asyncio.run(chat_delivery.steer_into_running_turn(state, worker, "and this", sender_key=sent))

    assert worker._turn_foreign_steered is True and worker._wake_foreign_wrote is True
    assert afm.owner_allows(state, effective_session_key(worker)) is True


def _proving_steer(state, monkeypatch):
    """A worker whose turn a teammate-written creator's steer alone took its chat mode from."""
    monkeypatch.setattr("kiro_crew.dashboard.deny_override._crew_is_owners_alone", lambda: False)
    conductor, worker = _worker_on_creators_send(state)
    worker._turn_creator_sent = lineage.CreatorSend(conductor.key, clean=False)
    worker._acp_client = MagicMock(supports_steer=True, steer_needs_loss_recovery=False)
    worker._acp_client.steer = AsyncMock(return_value=True)  # accepted, not yet consumed
    _steer(state, worker, "and this", lineage.CreatorSend(conductor.key, clean=False))
    assert afm.owner_allows(state, effective_session_key(worker)) is True
    return conductor, worker


def _steer(state, worker, text, sender, *, outside_text=False) -> None:
    from kiro_crew.dashboard import chat_delivery

    asyncio.run(
        chat_delivery.steer_into_running_turn(
            state, worker, text, sender_key=sender, outside_text=outside_text
        )
    )


def test_an_outside_text_steer_after_a_proving_creator_steer_ends_the_creator_send(
    state, monkeypatch
):
    """A workflow's or sub-agent's text the creator's key carries ends it, proof or not."""
    conductor, worker = _proving_steer(state, monkeypatch)

    _steer(
        state, worker, "outside", lineage.CreatorSend(conductor.key, clean=False), outside_text=True
    )

    assert worker._turn_creator_sent is None
    assert afm.owner_allows(state, effective_session_key(worker)) is False


def _requeued(state, worker) -> list[dict]:
    from kiro_crew.dashboard.chat_turn.steer_queue import _requeue_unconsumed_steers

    _requeue_unconsumed_steers(state, worker)
    return [
        dict(item.get("meta") or {}, _live=item.get("_live_sender", "")) for item in worker._queue
    ]


@pytest.mark.parametrize("outside_steer", [False, True])
def test_a_requeued_proving_creator_steer_keeps_its_sender_unless_outside_text_came(
    state, monkeypatch, outside_steer
):
    from kiro_crew.dashboard.deny_override import OUTSIDE_TEXT_META_KEY

    conductor, worker = _proving_steer(state, monkeypatch)
    if outside_steer:
        _steer(state, worker, "outside", "", outside_text=True)

    entries = _requeued(state, worker)

    creator_entry = entries[0]
    assert creator_entry.get(OUTSIDE_TEXT_META_KEY, False) is outside_steer
    assert str(creator_entry["_live"]) == conductor.key
    if outside_steer:
        assert entries[1].get(OUTSIDE_TEXT_META_KEY) is True


def test_a_per_chat_yolo_lowers_the_workers_under_the_actors_name(state, monkeypatch):
    from kiro_crew.dashboard import chat_handlers, chat_yolo, mode_scope

    conductor = _conductor(state)
    worker = _create(state, conductor)
    _idle(conductor)
    rows = _rows(monkeypatch)
    monkeypatch.setattr(chat_yolo, "arm", lambda *_a, **_k: True)
    monkeypatch.setattr(chat_yolo, "live", lambda _s: False)
    monkeypatch.setattr(chat_handlers, "_restart_for_approve_for_me", AsyncMock(return_value=True))

    asyncio.run(
        mode_scope.chat_yolo_pick(
            state, conductor, owner_set=True, audit_caller=lambda label: f"{label}:tm"
        )
    )

    assert not _on(state, worker)
    assert [r["caller"] for r in rows if r["operation"] == "mode_change:inherited"] == [
        "dashboard:mode:tm"
    ]


def test_a_pick_whose_restart_raises_hands_its_workers_nothing(state, monkeypatch):
    from kiro_crew.dashboard import chat_handlers

    conductor = _slot(state, "chat-root")
    worker = _create(state, conductor)

    async def restart(_state, slot, _key):
        if slot is conductor:
            raise RuntimeError("reset failed")
        return True

    monkeypatch.setattr(chat_handlers, "_restart_for_approve_for_me", restart)
    monkeypatch.setattr(chat_handlers, "approve_for_me_refresh_engine_support", lambda: True)

    async def go() -> None:
        async with TestClient(TestServer(_route(state))) as client:
            resp = await client.post(
                f"/api/chat/slots/{conductor.key}/approve-for-me", json={"enabled": True}
            )
            assert resp.status == 500
        await _settled(state)

    asyncio.run(go())
    assert not _on(state, conductor) and not _on(state, worker)


@pytest.mark.parametrize("why", ["refused", "turn_started"])
def test_nothing_below_a_worker_that_did_not_take_the_mode_moves(state, monkeypatch, why):
    """As the walk stops below a worker it does not change, a grandchild takes nothing."""
    from kiro_crew.dashboard import mode_scope

    conductor = _slot(state, "chat-root")
    worker = _create(state, conductor)
    grandchild = _create(state, worker)
    _keys(state).add(effective_session_key(conductor))
    if why == "refused":
        real = mode_scope.approve_for_me_applies

        async def applies(st, slot):
            return slot is not worker and await real(st, slot)

        monkeypatch.setattr(mode_scope, "approve_for_me_applies", applies)
    else:
        _restart_runs(monkeypatch, worker, lambda: False)

    _walk(state, conductor)

    assert not _on(state, worker) and not _on(state, grandchild)


def test_a_grandchild_takes_the_mode_after_its_creator_does(state):
    conductor = _slot(state, "chat-root")
    worker = _create(state, conductor)
    grandchild = _create(state, worker)
    _keys(state).add(effective_session_key(conductor))

    _walk(state, conductor)

    assert _on(state, worker) and _on(state, grandchild)


def test_the_creation_edge_is_read_once_a_turn_not_at_each_verdict(state, monkeypatch):
    from kiro_crew.crew_log import session_tree_projection

    conductor, worker = _worker_on_creators_send(state)
    worker._lineage_minted = False  # as after a restart: the crew log's record decides
    reads: list[str] = []

    def creator_of(key: str) -> str:
        reads.append(key)
        return conductor.key

    monkeypatch.setattr(session_tree_projection, "recorded_creator", creator_of)
    lineage.note_turn_sender(worker, lineage.CreatorSend(conductor.key))
    assert len(reads) == 1

    for _ in range(3):
        assert afm.owner_allows(state, effective_session_key(worker)) is True
    assert len(reads) == 1


def test_a_turn_whose_sender_is_not_its_recorded_creator_holds_nothing(state, monkeypatch):
    from kiro_crew.crew_log import session_tree_projection

    conductor, worker = _worker_on_creators_send(state)
    worker._lineage_minted = False
    monkeypatch.setattr(session_tree_projection, "recorded_creator", lambda _key: "chat-other")

    lineage.note_turn_sender(worker, lineage.CreatorSend(conductor.key))

    assert worker._turn_creator_sent is None
    assert afm.owner_allows(state, effective_session_key(worker)) is False


def test_a_turn_open_reads_one_creator_and_copies_no_creator_map():
    from kiro_crew.crew_log.session_tree_projection import SessionTreeProjection

    proj = SessionTreeProjection.__new__(SessionTreeProjection)
    import threading

    proj._lock = threading.Lock()
    proj._nodes = {}
    proj._created = (proj._nodes, {"chat-w": ("chat-root", 1)})
    copies: list[int] = []
    real = SessionTreeProjection.created

    def counted(self):
        copies.append(1)
        return real(self)

    SessionTreeProjection.created = counted  # type: ignore[method-assign]
    try:
        assert proj.creator_record("chat-w") == "chat-root"
        assert proj.creator_record("chat-x") == ""
    finally:
        SessionTreeProjection.created = real  # type: ignore[method-assign]
    assert copies == []

    # A change since the map was built: no answer, and no scan of the records for one.
    proj._nodes = None
    SessionTreeProjection.created = counted  # type: ignore[method-assign]
    try:
        assert proj.creator_record("chat-w") == ""
    finally:
        SessionTreeProjection.created = real  # type: ignore[method-assign]
    assert copies == []


def test_a_worker_whose_creator_already_holds_the_mode_takes_it_with_no_lowering_row(
    state, monkeypatch
):
    from kiro_crew import sel as sel_mod

    conductor = _slot(state, "chat-root")
    worker = _create(state, conductor)
    _keys(state).add(effective_session_key(conductor))
    _walk(state, conductor)
    assert _on(state, worker)
    grandchild = _create(state, worker)  # made by a turn not the owner's: on Normal
    assert not _on(state, grandchild)
    rows: list[dict] = []
    log = SimpleNamespace(log_api_access=lambda **row: rows.append(row))
    monkeypatch.setattr(sel_mod, "sel", lambda: log)

    _walk(state, conductor)

    assert _on(state, grandchild)
    assert not [r for r in rows if "=normal" in r["resources"]]


def test_a_normal_pick_on_the_creator_during_a_grandchilds_raise_gives_it_nothing(
    state, monkeypatch
):
    conductor = _slot(state, "chat-root")
    worker = _create(state, conductor)
    grandchild = _create(state, worker)
    _keys(state).add(effective_session_key(conductor))
    picks: list[int] = []

    def pick_normal_on_worker() -> bool:
        if not picks:
            picks.append(1)
            _keys(state).discard(effective_session_key(worker))
            worker._posture_inherited = False
        return True

    _restart_runs(monkeypatch, grandchild, pick_normal_on_worker)
    _walk(state, conductor)

    assert not _on(state, worker) and not _on(state, grandchild)


def test_a_worker_started_before_its_birth_record_lands_takes_no_key(state, monkeypatch):
    conductor = _conductor(state)
    real = state.conversation_log.update_metadata

    def started_meanwhile(key, metadata):
        state.sessions.get_provider = MagicMock(return_value=object())
        return real(key, metadata)

    monkeypatch.setattr(state.conversation_log, "update_metadata", started_meanwhile)
    worker = _create(state, conductor)

    assert not _on(state, worker)


@pytest.mark.parametrize("via", ["pick", "all_chats"])
def test_a_trust_workers_trust_ends_with_the_conductors_before_any_await(state, monkeypatch, via):
    """Picking Approve for me on a Trust conductor lowers its workers' Trust at once."""
    from kiro_crew.dashboard import chat_handlers, mode_scope

    conductor = _slot(state, "chat-root")
    conductor._trust = True
    worker = _create(state, conductor)
    assert worker._trust is True
    seen: list[tuple[bool, str]] = []
    real_end = chat_handlers.end_approve_for_me

    async def end(st, slots, *args, **kwargs):
        stored = [
            c.args[1]
            for c in state.sessions.set_approval_policy.call_args_list
            if c.args[0] == effective_session_key(worker)
        ]
        seen.append((worker._trust, stored[-1] if stored else "?"))
        return await real_end(st, slots, *args, **kwargs)

    monkeypatch.setattr(chat_handlers, "end_approve_for_me", end)
    state.sessions.set_approval_policy.reset_mock()
    if via == "pick":
        _pick_approve_for_me(state, monkeypatch, conductor)
    else:

        async def press() -> None:
            await mode_scope.apply_all_chats(state, "approve_for_me")
            await _settled(state)

        asyncio.run(press())

    assert seen and seen[0] == (False, "")


def test_a_revived_worker_cancelled_after_it_is_live_keeps_its_key(state, monkeypatch):
    from session_control_revive_helpers import _archive

    from kiro_crew.dashboard.chat_api import resume

    conductor = _conductor(state)
    peer = _slot(state, "chat-2")
    peer._created_by = conductor.key
    key = _archive(state, conductor, peer)
    monkeypatch.setattr(sc, "_slot_tree_parent", lambda k: (True, conductor.key, {}))
    monkeypatch.setattr(sc, "_creation_parent", lambda k: conductor.key)
    real = resume.resume_slot_from_history

    async def published_then_cancelled(*args, **kwargs):
        await real(*args, **kwargs)
        raise asyncio.CancelledError

    monkeypatch.setattr(resume, "resume_slot_from_history", published_then_cancelled)
    from kiro_crew.dashboard import chat_handlers

    monkeypatch.setattr(chat_handlers, "resume_slot_from_history", published_then_cancelled)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(
            sc.revive_session(
                state,
                caller_session_key=_key(conductor),
                target=key,
                caller_turn=_entry(state, _key(conductor)),
            )
        )

    assert _on(state, state._slots[key])


def test_a_teammates_conductor_turn_that_makes_a_worker_is_audited_under_their_name(
    state, monkeypatch
):
    from kiro_crew import sel as sel_mod
    from kiro_crew.shared_crew import turn_sender

    rows: list[dict] = []
    monkeypatch.setattr(
        sel_mod, "sel", lambda: SimpleNamespace(log_api_access=lambda **r: rows.append(r))
    )
    monkeypatch.setattr(turn_sender, "_admitted", lambda _key: True)
    conductor = _conductor(state, owner_turn=False)
    conductor._turn_teammate_sent = True
    conductor._turn_teammate_who = ("teammate:tm",)
    worker = _create(state, conductor)

    assert _on(state, worker)
    assert [r["caller"] for r in rows if r["operation"] == "mode_change:inherited"] == [
        "dashboard:mode:teammate:tm"
    ]


def _rows(monkeypatch) -> list[dict]:
    from kiro_crew import sel as sel_mod
    from kiro_crew.dashboard import chat_handlers

    rows: list[dict] = []
    log = SimpleNamespace(log_api_access=lambda **row: rows.append(row))
    monkeypatch.setattr(sel_mod, "sel", lambda: log)
    monkeypatch.setattr(chat_handlers, "sel", lambda: log)
    return rows


def _inherited_rows(rows: list[dict]) -> list[str]:
    return [r["resources"] for r in rows if r["operation"] == "mode_change:inherited"]


def test_a_reads_worker_whose_turn_starts_before_its_raise_gets_one_normal_row(state, monkeypatch):
    from kiro_crew.dashboard import mode_scope

    rows = _rows(monkeypatch)
    conductor, worker = _reads_worker(state, busy=False)

    async def turn_starts(_state, slot):
        _busy(slot)
        return True

    monkeypatch.setattr(mode_scope, "approve_for_me_applies", turn_starts)
    _walk(state, conductor)

    assert worker._trust_reads is False and not _on(state, worker)
    assert _inherited_rows(rows) == [f"{worker.key}=normal|from:{conductor.key}"]


def test_a_reads_worker_whose_creator_loses_the_mode_during_its_restart_gets_one_normal_row(
    state, monkeypatch
):
    rows = _rows(monkeypatch)
    conductor, worker = _reads_worker(state, busy=False)

    def conductor_loses_it() -> bool:
        _keys(state).discard(effective_session_key(conductor))
        return True

    _restart_runs(monkeypatch, worker, conductor_loses_it)
    _walk(state, conductor)

    assert worker._trust_reads is False and not _on(state, worker)
    assert _inherited_rows(rows) == [f"{worker.key}=normal|from:{conductor.key}"]


def test_a_normal_worker_whose_raise_is_overtaken_writes_no_row(state, monkeypatch):
    from kiro_crew.dashboard import mode_scope

    rows = _rows(monkeypatch)
    conductor = _slot(state, "chat-root")
    worker = _create(state, conductor)
    _keys(state).add(effective_session_key(conductor))

    async def turn_starts(_state, slot):
        _busy(slot)
        return True

    monkeypatch.setattr(mode_scope, "approve_for_me_applies", turn_starts)
    _walk(state, conductor)

    assert not _on(state, worker) and _inherited_rows(rows) == []


def test_a_raise_overtaken_by_a_later_pick_to_the_same_mode_is_audited_under_the_later_caller(
    state, monkeypatch
):
    """A picks Approve for me; B picks Normal, then Approve for me, before A's raise lands."""
    from kiro_crew.dashboard import mode_scope

    rows = _rows(monkeypatch)
    conductor = _slot(state, "chat-root")
    worker = _create(state, conductor)
    root_key = effective_session_key(conductor)
    _keys(state).add(root_key)
    calls: list[int] = []

    def walk_as(who: str) -> None:
        _apply_inherited_postures(
            state, conductor, may_raise=True, audit_caller=lambda _c, who=who: who
        )

    async def b_picks_meanwhile(_state, _slot):
        if not calls:
            calls.append(1)
            _keys(state).discard(root_key)
            walk_as("dashboard:mode:B")
            _keys(state).add(root_key)
            walk_as("dashboard:mode:B")
        return True

    monkeypatch.setattr(mode_scope, "approve_for_me_applies", b_picks_meanwhile)

    async def go() -> None:
        walk_as("dashboard:mode:A")
        await _settled(state)

    asyncio.run(go())

    assert _on(state, worker)
    raised = [
        r["caller"]
        for r in rows
        if r["operation"] == "mode_change:inherited" and "=approve_for_me|" in r["resources"]
    ]
    assert raised == ["dashboard:mode:B"]


@pytest.mark.parametrize("why", ["refused", "restart_did_not_run"])
def test_a_normal_worker_whose_raise_does_not_land_writes_no_row(state, monkeypatch, why):
    """A worker already on Normal that stays there changed nothing, so nothing is audited."""
    from kiro_crew.dashboard import mode_scope

    rows = _rows(monkeypatch)
    conductor = _slot(state, "chat-root")
    worker = _create(state, conductor)
    _keys(state).add(effective_session_key(conductor))
    if why == "refused":
        monkeypatch.setattr(mode_scope, "approve_for_me_applies", AsyncMock(return_value=False))
    else:
        _restart_runs(monkeypatch, worker, lambda: False)

    _walk(state, conductor)

    assert not _on(state, worker) and _inherited_rows(rows) == []


def test_a_closed_conductors_workers_lose_its_key_and_a_revived_pick_raises_them(
    state, monkeypatch
):
    """A closed conductor's workers do not keep a key their next start would not honour."""
    from kiro_crew.dashboard import chat_handlers, yolo_lineage

    rows = _rows(monkeypatch)
    restarted: list[str] = []

    async def restart(_state, slot, _key):
        restarted.append(slot.key)
        return True

    monkeypatch.setattr(chat_handlers, "_restart_for_approve_for_me", restart)
    conductor = _conductor(state)
    worker = _create(state, conductor)
    _idle(conductor)
    assert _on(state, worker)
    rows.clear()

    async def close() -> None:  # as the close's own teardown runs it, on the loop
        state._slots.pop(conductor.key)
        yolo_lineage.note_close_ended(state, conductor.key, conductor, True)
        await _settled(state)

    asyncio.run(close())

    assert not _on(state, worker) and restarted == [worker.key]
    assert _inherited_rows(rows) == [f"{worker.key}=normal|from:{conductor.key}"]

    state._slots[conductor.key] = conductor  # revived, and it picks Approve for me again
    _walk(state, conductor)

    assert _on(state, worker) and restarted == [worker.key, worker.key]
    assert _inherited_rows(rows)[-1] == f"{worker.key}=approve_for_me|from:{conductor.key}"


# -- over a restart --


def test_a_kept_approve_for_me_reaches_the_inheriting_worker_and_it_still_follows(state):
    from kiro_crew.dashboard import chat_trust_restart

    conductor = _slot(state, "chat-root")
    worker = _create(state, conductor)
    session = effective_session_key(conductor)
    _keys(state).add(session)  # as the restore put it back
    entry = chat_trust_restart.HeldMode(conductor.key, "approve_for_me", session, keep=True)

    async def restore() -> None:
        chat_trust_restart._hand_to_workers(state, entry)
        await _settled(state)

    asyncio.run(restore())
    assert _on(state, worker) and worker._posture_inherited is True

    _set_mode(state, conductor.key, "trust")
    assert worker._trust is True and not _on(state, worker)


# -- the call itself --


def test_a_call_the_engine_approves_in_a_conductors_send_asks_nobody(monkeypatch):
    """The worker's call runs with no card and an SEL row ``reason=approve_for_me``."""
    from turn_harness import UNANSWERED, Do, SlotSpec, TurnScript, run_turn

    from kiro_crew.acp.types import (
        EVENT_COMPLETE,
        EVENT_PERMISSION_REQUEST,
        STOP_REASON_END_TURN,
        AcpEvent,
    )

    monkeypatch.setattr(afm, "approve_for_me_permitted", lambda: True)
    monkeypatch.setattr(afm, "profile_binds", lambda _key, _agent="": False)
    monkeypatch.setattr(engine, "_ENGINE_SUPPORT", [True])
    monkeypatch.setattr("kiro_crew.acp.kas_pin.engine_checks_auto_approvals", lambda _v: True)
    monkeypatch.setattr("kiro_crew.platform.governance.confirm_tools_unknown_now", lambda: False)

    def _as_worker(ctx: Any) -> None:
        from kiro_crew.hooks import HookManager, HooksConfig

        ctx.state.context_builder = SimpleNamespace(hooks=HookManager(HooksConfig()))
        conductor = ctx.state.get_or_create_slot("chat-root")
        worker = ctx.slot
        worker._created_by = conductor.key
        worker._lineage_minted = True
        afm.approve_for_me_keys(ctx.state).update(
            {effective_session_key(conductor), effective_session_key(worker)}
        )
        worker._turn_owner_sent = False
        worker._turn_teammate_sent = False
        worker._turn_mode_opener = True
        lineage.note_turn_sender(worker, lineage.CreatorSend(conductor.key))

    prompt = AcpEvent(
        kind=EVENT_PERMISSION_REQUEST,
        request_id="req-afm-1",
        title="ls",
        tool_kind="execute",
        kas_auto_approval="classifier",
    )
    done = AcpEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_END_TURN)
    record = asyncio.run(
        run_turn(
            TurnScript(events=[Do(_as_worker), prompt, done], answers={"req-afm-1": UNANSWERED}),
            slot=SlotSpec(),
        )
    )

    assert record.approval_cards == []
    rows = record.audits(tool_name="ls")
    assert any((r.get("metadata") or {}).get("reason") == "approve_for_me" for r in rows), rows
