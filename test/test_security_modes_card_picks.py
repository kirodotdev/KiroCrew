"""A mode the owner picks on an approval card is that chat's own pick.

An All chats press reaches every chat the owner drives, own picks included
(``mode_scope.all_chats_targets``), and yields to a pick that began after it read
its targets. The picker starts its pick with ``mode_scope.begin_pick``; a Reads
or Trust chosen on a tool card (``api_chat_slot_approve``) starts one the same
way, so a press in flight yields to the card, a later press still reaches it,
and only the owner's press is the chat's own pick. As a picker pick is, it is on
disk before it is answered: a card's Trust before the press gets its reply, a
card's Reads when the chat's turn takes the card's answer
(``mode_scope.record_or_notify``).

A mode picked while the chats come back never ends wider than the same pick made later.
The session list shows the chats before their kept approval modes are back, so a person
or an app can pick a mode in that window. The cases with ``play`` play the picks twice:
in the window, and after the restore has ended.
"""

from __future__ import annotations

import asyncio
import itertools
import json
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_state

from kiro_crew.crew_log import session_tree_projection
from kiro_crew.dashboard import chat_handlers, chat_trust_restart, mode_scope
from kiro_crew.dashboard import server as srv
from kiro_crew.dashboard import yolo_migration
from kiro_crew.dashboard.approve_for_me import approve_for_me_keys
from kiro_crew.dashboard.chat_handlers import apply_approval_mode
from kiro_crew.dashboard.chat_utils_slots import effective_session_key
from kiro_crew.dashboard.state import _ChatSlot
from kiro_crew.messaging.session_trust import clear_trusted_sessions
from kiro_crew.slack import handler as slack_handler
from kiro_crew.testing.wait import async_wait_until, await_until


def _make_app(state) -> web.Application:
    from kiro_crew.dashboard.chat import api_chat_slot_approve

    @web.middleware
    async def _as_the_owner(request: web.Request, handler):
        request["app"] = ""
        request["user"] = "local-app"
        return await handler(request)

    app = web.Application(middlewares=[_as_the_owner])
    app["state"] = state
    app.router.add_post("/api/chat/slots/{slot}/approve", api_chat_slot_approve)
    return app


def _chat_with_a_card(tmp_path):
    state = _make_state(tmp_path)
    slot = _ChatSlot(key="slot-1")
    state._slots["slot-1"] = slot
    state.sessions.set_approval_policy = MagicMock()
    fut: asyncio.Future[str] = asyncio.get_running_loop().create_future()
    slot._approval_futures["req-1"] = fut
    slot.messages.append(
        {
            "role": "permission",
            "content": "Tool",
            "cls": json.dumps({"request_id": "req-1", "trust_grantable": "1"}),
        }
    )
    return state, slot, fut


async def _press(state, action: str) -> int:
    async with TestClient(TestServer(_make_app(state))) as client:
        resp = await client.post(
            "/api/chat/slots/slot-1/approve", json={"action": action, "request_id": "req-1"}
        )
        return resp.status


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("action", "outcome"), [("trust_reads", "approved_trust_reads"), ("trust", "approved")]
)
async def test_a_later_all_chats_press_reaches_a_card_pick_too(
    tmp_path, action: str, outcome: str
) -> None:
    state, slot, fut = _chat_with_a_card(tmp_path)
    assert slot in mode_scope.all_chats_targets(state)
    assert await _press(state, action) == 200
    assert fut.result() == outcome
    assert slot._mode_own_pick is True
    # A later All chats press reaches every chat the owner drives, own picks included.
    assert slot in mode_scope.all_chats_targets(state)


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["trust_reads", "trust"])
async def test_a_card_pick_that_took_effect_leaves_no_provisional_share(
    tmp_path, action: str
) -> None:
    state, slot, _fut = _chat_with_a_card(tmp_path)
    assert await _press(state, action) == 200
    assert slot._mode_own_pick is True
    assert mode_scope._provisional_picks(state) == {}


def _kept_before_the_restart(slot) -> chat_trust_restart.HeldMode:
    return chat_trust_restart.HeldMode(slot.key, "trust_reads", mode_scope._session_of(slot), True)


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["trust", "trust_reads"])
async def test_a_card_pick_during_the_boot_restore_wins_over_the_kept_mode(
    tmp_path, action: str
) -> None:
    state, slot, _fut = _chat_with_a_card(tmp_path)
    assert await _press(state, action) == 200
    # The restore reaches this chat, or another one of its session, after the press.
    assert chat_trust_restart._restore_kept(state, slot, _kept_before_the_restart(slot)) is False
    assert slot._trust is (action == "trust")


@pytest.mark.asyncio
async def test_a_slack_card_trust_during_the_boot_restore_wins_over_the_kept_mode(tmp_path) -> None:
    from kiro_crew.messaging.session_trust import clear_trusted_sessions
    from kiro_crew.slack import handler

    state, slot, _fut = _chat_with_a_card(tmp_path)
    card = handler._LinkedApproval(
        request_id="req-1",
        session_key=mode_scope._session_of(slot),
        trust_grantable=True,
        slot_key=slot.key,
    )
    try:
        with patch.object(handler, "_dashboard_state", state):
            assert handler._grant_linked_trust(card, MagicMock()) is True
    finally:
        clear_trusted_sessions()
    assert chat_trust_restart._restore_kept(state, slot, _kept_before_the_restart(slot)) is False
    assert slot._trust is True


@pytest.mark.asyncio
@pytest.mark.parametrize("place", ["trust", "trust_reads", "slack"])
async def test_a_card_pick_is_answered_after_the_record_it_overrides_is_gone(
    tmp_path, monkeypatch, place: str
) -> None:
    from kiro_crew.messaging.session_trust import clear_trusted_sessions
    from kiro_crew.slack import handler

    state, slot, _fut = _chat_with_a_card(tmp_path)
    record = frozenset({_kept_before_the_restart(slot)})
    state._chat_trust_record = chat_trust_restart._Writer(written=record, pending=record)
    begun, go = threading.Event(), threading.Event()
    threads: list[threading.Thread] = []

    def _slow_remove(_name) -> bool:
        threads.append(threading.current_thread())
        begun.set()
        return threading.current_thread() is threading.main_thread() or go.wait(30)

    monkeypatch.setattr(chat_trust_restart.kept_grants, "remove_record", _slow_remove)
    monkeypatch.setattr(chat_trust_restart, "record_acknowledged", lambda _state: True)
    monkeypatch.setattr(handler, "_dashboard_state", state)
    monkeypatch.setattr(handler, "is_allowed_user", lambda _user: True)
    card = handler._LinkedApproval(
        request_id="req-1",
        session_key=mode_scope._session_of(slot),
        trust_grantable=True,
        slot_key=slot.key,
    )
    monkeypatch.setitem(handler._linked_approvals, "D1:TS1", card)
    press = asyncio.create_task(
        handler.handle_interaction(
            "D1", "TS1", handler._ACTION_TRUST, user_id="U1", sessions=MagicMock()
        )
        if place == "slack"
        else _press(state, place)
    )
    try:
        await async_wait_until(begun.is_set)
        assert threading.main_thread() not in threads
        # The loop turns while the disk waits; the pick already keeps the old mode away.
        assert chat_trust_restart._restore_kept(state, slot, *record) is False
        assert not press.done()
        go.set()
        assert await press == (handler._ACTION_TRUST if place == "slack" else 200)
    finally:
        go.set()
        clear_trusted_sessions()
    assert state._chat_trust_record.written == frozenset()


@pytest.mark.parametrize("disk_ok", [True, False])
@pytest.mark.parametrize("place", ["on again", "still to come", "not read yet", "kept trust"])
def test_approve_for_me_turned_off_stays_off_after_the_boot_restore(monkeypatch, place, disk_ok):
    """An off the owner was told about holds, also when the chat still showed as off."""
    from test_kas_approve_for_me import _route_app

    from kiro_crew.dashboard.chat_api import slot_effort

    monkeypatch.setattr(chat_handlers, "deny_session_approval_caller", AsyncMock(return_value=None))
    monkeypatch.setattr(
        slot_effort,
        "_configured_backend_for_slot",
        AsyncMock(return_value=next(iter(chat_handlers.ACP_BACKENDS_APPROVE_FOR_ME))),
    )
    monkeypatch.setattr(chat_handlers, "_switch_target_busy", lambda *_a: False)
    monkeypatch.setattr(chat_trust_restart.kept_grants, "remove_record", lambda _name: disk_ok)
    monkeypatch.setattr(
        chat_trust_restart,
        "record_acknowledged",
        lambda state: not state._chat_trust_record.written,
    )
    slot = _ChatSlot("test")
    session = chat_handlers.effective_session_key(slot)
    app = _route_app(slot)
    state = app["state"]
    state._approve_for_me_keys = {session} if place == "on again" else set()
    mode = "trust" if place == "kept trust" else "approve_for_me"
    kept = chat_trust_restart.HeldMode("test", mode, session, True)
    record = frozenset({kept})
    state._chat_trust_record = chat_trust_restart._Writer(written=record, pending=record)
    state._chat_trust_held = None if place == "not read yet" else (kept,)
    state._chat_trust_restored = False
    state.notify = MagicMock()

    async def _run() -> int:
        async with TestClient(TestServer(app)) as client:
            resp = await client.post("/api/chat/slots/test/approve-for-me", json={"enabled": False})
            return resp.status

    assert asyncio.run(_run()) == 200
    back = place == "kept trust"  # another mode, which this off does not end
    assert chat_trust_restart._restore_kept(state, slot, kept) is back
    assert slot._trust is back and state._approve_for_me_keys == set()
    assert state._chat_trust_record.written == (frozenset() if disk_ok and not back else record)
    saved = disk_ok or back
    assert _not_saved(state) == ([] if saved else [chat_trust_restart.kept_grants.NOT_SAVED])


@pytest.mark.asyncio
async def test_yolo_ends_a_kept_approve_for_me_the_boot_has_yet_to_give_back(tmp_path) -> None:
    """As it ends one already on (``end_approve_for_me``); a kept Trust stays."""
    from kiro_crew.dashboard.chat_api.slot_effort import end_approve_for_me

    for one_chat in (True, False):
        state = _make_state(tmp_path)
        state._slots["one"] = _ChatSlot("one")
        held = {
            key: chat_trust_restart.HeldMode(key, mode, f"dashboard:{key}", True)
            for key, mode in (("one", "approve_for_me"), ("two", "approve_for_me"), ("3", "trust"))
        }
        state._chat_trust_held = tuple(held.values())
        if one_chat:
            await end_approve_for_me(state, [state._slots["one"]])
        else:
            chat_trust_restart.end_kept_approve_for_me(state)
        # "two" and "3" are not back yet when it ends.
        came_back = {
            key: chat_trust_restart._restore_kept(
                state, state._slots.setdefault(key, _ChatSlot(key)), entry
            )
            for key, entry in held.items()
        }
        assert came_back == {"one": False, "two": one_chat, "3": True}


@pytest.mark.asyncio
async def test_an_all_chats_press_in_flight_yields_to_a_card_pick(tmp_path) -> None:
    state, slot, _fut = _chat_with_a_card(tmp_path)
    key = mode_scope._session_of(slot)
    # The press read its targets with this generation (``apply_all_chats``).
    seen = mode_scope._pick_gens(state).get(key, 0)
    assert await _press(state, "trust_reads") == 200
    assert mode_scope._pick_gens(state).get(key, 0) != seen


@pytest.mark.asyncio
async def test_a_teammates_card_pick_is_not_the_chats_own_pick(tmp_path) -> None:
    state = _make_state(tmp_path)
    slot = _ChatSlot(key="slot-1")
    state._slots["slot-1"] = slot
    state.sessions.set_approval_policy = MagicMock()
    fut: asyncio.Future[str] = asyncio.get_running_loop().create_future()
    meta = json.dumps({"request_id": "req-1", "trust_grantable": "1"})
    slot.register_approval("req-1", fut, slot.append("permission", "Tool", meta))
    # A teammate names the card it clicked (a strict native decide).
    body = {
        "action": "trust",
        "request_id": "req-1",
        "origin": "native",
        "request_mid": slot.approval_instance("req-1"),
    }
    with patch("kiro_crew.dashboard.chat_handlers._shared_crew_teammate", return_value=True):
        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.post("/api/chat/slots/slot-1/approve", json=body)
            assert resp.status == 200, await resp.text()
    assert fut.result() == "approved" and slot._trust is True
    assert slot._mode_own_pick is False and slot._trust_owner_set is False
    assert slot in mode_scope.all_chats_targets(state)


@pytest.mark.asyncio
async def test_a_card_pick_that_settles_nothing_leaves_no_own_pick(tmp_path) -> None:
    state, slot, fut = _chat_with_a_card(tmp_path)
    with patch(
        "kiro_crew.shared_crew.decisions.resolve_slot_approval",
        return_value=MagicMock(applied=False, decision=None),
    ):
        await _press(state, "trust_reads")
    assert not fut.done()
    assert slot._mode_own_pick is False


def _recorded(monkeypatch, slot, attr: str, disk_ok: bool) -> list[bool]:
    """Stub the chats-record write: note what *slot* held when it ran, answer *disk_ok*."""
    from kiro_crew.dashboard import chat_trust_restart

    seen: list[bool] = []

    def _record(_state) -> bool:
        seen.append(getattr(slot, attr))
        return disk_ok

    monkeypatch.setattr(chat_trust_restart, "record_acknowledged", _record)
    return seen


def _not_saved(state) -> list[str]:
    return [c.args[2] for c in state.notify.call_args_list if c.args[:1] == ("safety",)]


@pytest.mark.asyncio
@pytest.mark.parametrize("disk_ok", [True, False])
async def test_a_card_trust_is_on_disk_before_the_press_is_answered(
    tmp_path, monkeypatch, disk_ok: bool
) -> None:
    from kiro_crew import kept_grants

    state, slot, fut = _chat_with_a_card(tmp_path)
    state.notify = MagicMock()
    seen = _recorded(monkeypatch, slot, "_trust", disk_ok)
    assert await _press(state, "trust") == 200
    # Written while the chat held the Trust; a refused write is reported, not refused.
    assert seen == [True] and fut.result() == "approved" and slot._trust is True
    assert _not_saved(state) == ([] if disk_ok else [kept_grants.NOT_SAVED])


@pytest.mark.asyncio
@pytest.mark.parametrize("disk_ok", [True, False])
async def test_a_card_reads_is_on_disk_once_the_turn_takes_the_answer(
    tmp_path, monkeypatch, disk_ok: bool
) -> None:
    from chat_runner_coverage_helpers import (
        _answer_card,
        _complete,
        _drive,
        _permission,
        _runner_state,
        _set_stream,
        _slot,
    )

    from kiro_crew import kept_grants

    state, client = _runner_state(tmp_path)
    slot = _slot()
    state._slots[slot.key] = slot
    state.notify = MagicMock()
    seen = _recorded(monkeypatch, slot, "_trust_reads", disk_ok)
    _set_stream(client, [_permission(), _complete()])
    state.push_slots_update.side_effect = lambda: _answer_card(slot, "approved_trust_reads")
    await _drive(state, slot)
    # Written while the chat held Reads; a refused write still approves the call.
    assert seen == [True] and slot._trust_reads is True
    client.approve_tool.assert_awaited_once_with("req-cov-1")
    assert _not_saved(state) == ([] if disk_ok else [kept_grants.NOT_SAVED])


#: Each chat created the next one.
CHAIN = ("lead", "worker", "helper")
CREATOR = dict(zip(CHAIN[1:], CHAIN))
RANK = {"normal": 0, "approve_for_me": 1, "trust_reads": 2, "trust": 3}
#: What the record holds for a chat; "" is a chat that follows its creator.
KEPT = ("", "normal", "approve_for_me", "trust_reads", "trust")
PICKS = (
    *itertools.product(("person", "app"), CHAIN, ("normal", "trust_reads", "trust")),
    # Trust on the chat's Slack card; Approve for me turned off, which ends no other mode.
    *itertools.product(("person",), CHAIN, ("slack trust", "approve for me off")),
)
#: The ones the gateway takes before it has read the kept modes (``save_widening``).
EARLY_PICKS = tuple(p for p in PICKS if p[2] not in ("trust", "trust_reads"))
#: Kept modes for the cases with an All chats press.
MIXED = (
    ("trust", "", ""),
    ("trust", "trust_reads", ""),
    ("normal", "trust", "trust_reads"),
    ("", "approve_for_me", "trust"),
)


@pytest.fixture
def play(tmp_path, monkeypatch):
    monkeypatch.setattr(session_tree_projection, "creator_of", lambda key: CREATOR.get(key, ""))
    monkeypatch.setattr(chat_trust_restart.kept_grants, "remove_record", lambda _name: True)
    state = _make_state(tmp_path)
    state.push_slots_update = lambda *_a, **_k: None
    policies: dict[str, str] = {}
    state.sessions.set_approval_policy = policies.__setitem__

    async def _no_restart(*_a) -> None:
        return None

    monkeypatch.setattr(chat_trust_restart, "_restart_for_approve_for_me", _no_restart)

    async def _default_written(*_a, **_k) -> bool:
        return True

    monkeypatch.setattr(mode_scope, "_write_default", _default_written)
    monkeypatch.setattr(yolo_migration, "cancel", lambda: True)
    monkeypatch.setattr(chat_trust_restart, "_profile_modes", lambda _slots: {})
    monkeypatch.setattr(slack_handler, "_dashboard_state", state)
    monkeypatch.setattr(chat_handlers, "deny_session_approval_caller", AsyncMock(return_value=None))
    monkeypatch.setattr(
        chat_handlers, "read_bounded_json", AsyncMock(return_value=({"enabled": False}, None))
    )
    monkeypatch.setattr(
        chat_handlers,
        "_configured_backend_for_slot",
        AsyncMock(return_value=next(iter(chat_handlers.ACP_BACKENDS_APPROVE_FOR_ME))),
    )
    monkeypatch.setattr(chat_handlers, "_restart_for_approve_for_me", AsyncMock(return_value=True))
    monkeypatch.setattr(chat_handlers, "_switch_target_busy", lambda *_a: False)

    def _shown() -> dict[str, str]:
        shown = {}
        for key, slot in state._slots.items():
            mode = chat_trust_restart._held_mode(slot)
            if not mode and effective_session_key(slot) in approve_for_me_keys(state):
                mode = "approve_for_me"
            shown[key] = mode or "normal"
            # What the chat's sub-agents run under.
            auto = policies.get(effective_session_key(slot)) == "auto"
            shown[f"{key}'s agents"] = "trust" if auto else "normal"
        return shown

    async def _pick(who: str, key: str, mode: str) -> None:
        if key == "all chats":
            answer = await mode_scope._press_all_chats(state, mode, None, None)
            assert answer.status == 409
            return
        slot = state._slots[key]
        if mode == "slack trust":
            card = slack_handler._LinkedApproval(
                request_id="req-1",
                session_key=effective_session_key(slot),
                trust_grantable=True,
                slot_key=key,
            )
            assert slack_handler._grant_linked_trust(card, state.sessions) is True
            return
        if mode == "approve for me off":
            request = MagicMock(app={"state": state}, match_info={"slot": key})
            request.get = {}.get
            answer = await chat_handlers.api_chat_slot_approve_for_me(request)
            assert answer.status == 200
            return
        answer = await apply_approval_mode(
            state,
            mode=mode,
            slot=slot,
            slot_key=key,
            request_app="" if who == "person" else "an-app",
            cron_creator="",
            audit_caller=lambda label: label,
            owner_set=who == "person",
        )
        assert answer.status == 200
        if who == "person":
            mode_scope.note_own_pick(state, slot, True)

    waits = asyncio.Event()
    removed = chat_trust_restart.overridden_record_removed

    async def _removed(state) -> None:
        waits.set()
        await removed(state)

    monkeypatch.setattr(chat_trust_restart, "overridden_record_removed", _removed)
    verdict = chat_trust_restart.kept_grants.VERDICT_KEPT
    monkeypatch.setattr(chat_trust_restart.kept_grants, "boot_verdict", lambda: verdict)
    monkeypatch.setattr(chat_trust_restart, "record_acknowledged", lambda _state: True)

    async def _read(held, early, when, seen) -> tuple:
        """The boot reads the record; the *early* picks come before or during that."""
        loop, answers = asyncio.get_running_loop(), []

        async def _press() -> None:
            for pick in early:
                waits.clear()
                answers.append(asyncio.create_task(_pick(*pick)))
                blocked = asyncio.create_task(waits.wait())
                await asyncio.wait({answers[-1], blocked}, return_when=asyncio.FIRST_COMPLETED)
                blocked.cancel()
                seen.append(_shown())

        def _body(name, *_a) -> dict:
            if name != chat_trust_restart.kept_grants.CHATS_RECORD:
                return {}  # a pick reads the chats' YOLO record
            if when == "during":
                asyncio.run_coroutine_threadsafe(_press(), loop).result(30)
            return chat_trust_restart._chats_body(frozenset(held)) or {}

        monkeypatch.setattr(chat_trust_restart.kept_grants, "read_record", _body)
        if when == "before":
            await _press()
        read = await asyncio.to_thread(chat_trust_restart.arm, state)
        await asyncio.gather(*answers)
        # The cases give the record's order; the file holds it sorted.
        order = [entry.key for entry in held]
        return tuple(sorted(read, key=lambda entry: order.index(entry.key)))

    async def _play(modes, order, picks, *, built=None, read="") -> list[dict[str, str]]:
        """The modes after each pick and at the end. *built*: how many chats are back when
        each pick comes; None: all come after the restore. *read*: the picks at the lowest
        count come "before" or "during" the boot's read of the kept modes."""
        for name in [n for n in vars(state) if n.startswith("_chat_trust_")]:
            delattr(state, name)
        state._slots.clear()
        clear_trusted_sessions()
        policies.clear()
        approve_for_me_keys(state).clear()
        held = tuple(
            chat_trust_restart.HeldMode(
                key, modes[key], f"dashboard:{key}", keep=True, own_pick=True
            )
            for key in order
            if modes[key]
        )
        if not read:
            state._chat_trust_held = held
        state.begin_slot_list_rebuild()
        chat_trust_restart.expect_record(state)
        seen: list[dict[str, str]] = []

        async def _make_picks(count: int | None) -> None:
            for pick, when in zip(picks, built or itertools.repeat(None)):
                if when == count and when != early:
                    await _pick(*pick)
                    seen.append(_shown())

        early = min(built) if read else 0
        for count, key in enumerate(CHAIN, 1):
            slot = state._slots[key] = _ChatSlot(key)
            if key in CREATOR:
                slot._created_by = CREATOR[key]
                slot._posture_inherited = True
            if count == early:
                first = [pick for pick, when in zip(picks, built) if when == early]
                held = await _read(held, first, read, seen)
            await _make_picks(count)
        await chat_trust_restart._restore(state, held)
        setattr(state, chat_trust_restart._RESTORED_ATTR, True)
        await _make_picks(None)
        seen.append(_shown())
        return seen

    yield _play
    clear_trusted_sessions()


def _wider(window: list[dict[str, str]], later: list[dict[str, str]]) -> list[tuple]:
    return [
        (step, key, mode, after[key])
        for step, (now, after) in enumerate(zip(window, later))
        for key, mode in now.items()
        if key in after and RANK[mode] > RANK[after[key]]
    ]


@pytest.mark.asyncio
async def test_kept_modes_come_back_the_same_in_every_record_order(play) -> None:
    [end] = await play({"lead": "trust", "worker": "trust_reads", "helper": ""}, CHAIN, ())
    assert [end[key] for key in CHAIN] == ["trust", "trust_reads", "trust_reads"]
    for modes in itertools.product(KEPT, repeat=3):
        case = dict(zip(CHAIN, modes))
        first = await play(case, CHAIN, ())
        for order in itertools.permutations(CHAIN):
            assert await play(case, order, ()) == first, (case, order)


@pytest.mark.asyncio
@pytest.mark.parametrize("built", [1, 2, 3])
@pytest.mark.parametrize("who", ["person", "app"])
async def test_one_pick_in_the_window_ends_no_wider_than_after_it(play, who, built) -> None:
    for modes in itertools.product(("", "trust_reads", "trust"), repeat=3):
        case = dict(zip(CHAIN, modes))
        for pick in PICKS:
            if pick[0] == who and CHAIN.index(pick[1]) < built:
                window = await play(case, CHAIN, (pick,), built=(built,))
                assert _wider(window, await play(case, CHAIN, (pick,))) == [], (case, pick)


@pytest.mark.asyncio
@pytest.mark.parametrize("read", ["before", "during"])
async def test_one_pick_before_the_boot_read_the_modes_ends_no_wider(play, read) -> None:
    for modes in itertools.product(("", "approve_for_me", "trust_reads", "trust"), repeat=3):
        case = dict(zip(CHAIN, modes))
        for pick, built in itertools.product(EARLY_PICKS, (1, 3)):
            if CHAIN.index(pick[1]) < built:
                window = await play(case, CHAIN, (pick,), built=(built,), read=read)
                assert _wider(window, await play(case, CHAIN, (pick,))) == [], (case, pick, built)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "modes, picks",
    [
        # The helper's app pick would outlast the lead's lower one.
        (("trust", "", ""), (("app", "helper", "trust"), ("app", "lead", "trust_reads"))),
        # The lead's kept Trust would lift both again.
        (("trust", "", ""), (("app", "helper", "normal"), ("app", "worker", "normal"))),
        # The person's Trust on the lead would lift a helper with its own kept Reads.
        (
            ("normal", "", "trust_reads"),
            (("person", "lead", "trust"), ("person", "helper", "trust_reads")),
        ),
        (("trust", "trust_reads", "trust"), (("app", "worker", "normal"),) * 2),
    ],
)
async def test_two_picks_in_the_window_end_no_wider_than_after_it(play, modes, picks) -> None:
    case = dict(zip(CHAIN, modes))
    for order in itertools.permutations(CHAIN):
        window = await play(case, order, picks, built=(3, 3))
        assert _wider(window, await play(case, order, picks)) == [], order


@pytest.mark.asyncio
async def test_a_slack_trust_reaches_the_chats_agents_over_an_app_pick_below_it(play) -> None:
    picks = (("app", "worker", "trust"), ("person", "lead", "slack trust"))
    for modes in itertools.product(KEPT, repeat=3):
        end = (await play(dict(zip(CHAIN, modes)), CHAIN, picks, built=(3, 3)))[-1]
        assert end["lead"] == end["lead's agents"] == "trust", modes


@pytest.mark.asyncio
async def test_approve_for_me_off_in_the_window_ends_only_approve_for_me(play) -> None:
    for modes in itertools.product(KEPT, repeat=3):
        case = dict(zip(CHAIN, modes))
        off = (("person", "lead", "approve for me off"),)
        window = await play(case, CHAIN, off, built=(1,))
        assert window[-1] == (await play(case, CHAIN, off))[-1], case


@pytest.mark.asyncio
async def test_an_all_chats_press_in_the_window_is_refused_and_changes_nothing(play) -> None:
    for modes in MIXED:
        case = dict(zip(CHAIN, modes))
        [unpressed] = await play(case, CHAIN, ())
        for mode, built in itertools.product(mode_scope.ALL_CHATS_MODES, (1, 3)):
            window = await play(case, CHAIN, (("person", "all chats", mode),), built=(built,))
            assert set(window[0].values()) == {"normal"}, (case, mode)
            assert window[-1] == unpressed, (case, mode)


def _restoring(tmp_path, *kept_trust: str):
    """A boot whose kept modes are not back yet, and the record it took."""
    state = _make_state(tmp_path)
    state.push_slots_update = lambda *_a, **_k: None
    state.begin_slot_list_rebuild()
    chat_trust_restart.expect_record(state)
    state._chat_trust_held = tuple(
        chat_trust_restart.HeldMode(key, "trust", f"dashboard:{key}", keep=True, own_pick=True)
        for key in kept_trust
    )
    slot = state._slots["lead"] = _ChatSlot("lead")
    slot._trust = True
    return state, slot


async def _press_normal(state) -> tuple[int, str]:
    answer = await mode_scope._press_all_chats(state, "normal", None, None)
    return answer.status, json.loads(answer.text).get("code", "")


@pytest.mark.asyncio
@pytest.mark.parametrize("ends", ["restored", "fails at its first step", "cancelled midway"])
async def test_all_chats_works_again_once_the_restore_is_over(
    tmp_path, play, monkeypatch, ends
) -> None:
    state, slot = _restoring(tmp_path)
    midway = asyncio.Event()

    async def _open_tabs(*_a, **_k) -> int:
        midway.set()
        if ends == "cancelled midway":
            await asyncio.Event().wait()
        return 0

    monkeypatch.setattr(srv.cautious_boot, "pause_before", AsyncMock(return_value=None))
    monkeypatch.setattr(srv.chat, "restore_open_slots_async", _open_tabs)
    monkeypatch.setattr(srv.chat, "restore_recent_sessions_async", AsyncMock(return_value=0))
    if ends == "fails at its first step":
        monkeypatch.setattr(chat_trust_restart, "arm", MagicMock(side_effect=RuntimeError("died")))
    dashboard = SimpleNamespace(
        restore_window_minutes=30,
        restore_sessions=True,
        idle_slot_sweep_days=0,
        surface_channel_sessions=False,
    )
    assert await _press_normal(state) == (409, "chats_loading")
    boot = asyncio.create_task(
        srv._restore_dashboard_sessions(state, SimpleNamespace(dashboard=dashboard))
    )
    if ends == "cancelled midway":
        await await_until(midway, what="the open-tab pass")
        assert await _press_normal(state) == (409, "chats_loading")
        boot.cancel()
    [error] = await asyncio.gather(boot, return_exceptions=True)
    expected = {"fails at its first step": RuntimeError, "cancelled midway": asyncio.CancelledError}
    assert type(error) is expected.get(ends, type(None))
    assert midway.is_set() is (ends != "fails at its first step")
    assert slot._trust is True

    assert await _press_normal(state) == (200, "")
    assert slot._trust is False


@pytest.mark.asyncio
async def test_a_restore_that_hangs_holds_all_chats_for_ten_minutes_only(
    tmp_path, play, monkeypatch
) -> None:
    state, slot = _restoring(tmp_path, "late")
    began = state._slot_list_rebuild_began
    clock = MagicMock(wraps=chat_trust_restart.time)
    monkeypatch.setattr(chat_trust_restart, "time", clock)
    clock.monotonic = lambda: began + 599
    assert await _press_normal(state) == (409, "chats_loading")
    assert slot._trust is True
    clock.monotonic = lambda: began + 601
    assert await _press_normal(state) == (200, "")
    assert slot._trust is False
    # A chat that comes back after the press still takes its own kept mode.
    late = state._slots["late"] = _ChatSlot("late")
    await chat_trust_restart.restore_or_report(state, state._chat_trust_held)
    assert late._trust is True
