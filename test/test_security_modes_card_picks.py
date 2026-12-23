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
import contextvars
import itertools
import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_state

from kiro_crew.crew_log import session_tree_projection
from kiro_crew.dashboard import chat_trust_restart, mode_scope, yolo_migration
from kiro_crew.dashboard.approve_for_me import approve_for_me_keys
from kiro_crew.dashboard.chat_handlers import apply_approval_mode
from kiro_crew.dashboard.chat_utils_slots import effective_session_key
from kiro_crew.dashboard.state import _ChatSlot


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


def test_approve_for_me_turned_off_is_a_pick_the_boot_restore_does_not_undo(monkeypatch):
    """The kept mode of a chat still being restored never comes back over the owner's off."""
    from test_kas_approve_for_me import _route_app

    from kiro_crew.dashboard import chat_handlers
    from kiro_crew.dashboard.chat_api import slot_effort

    monkeypatch.setattr(chat_handlers, "deny_session_approval_caller", AsyncMock(return_value=None))
    monkeypatch.setattr(
        slot_effort,
        "_configured_backend_for_slot",
        AsyncMock(return_value=next(iter(chat_handlers.ACP_BACKENDS_APPROVE_FOR_ME))),
    )
    monkeypatch.setattr(chat_handlers, "_switch_target_busy", lambda *_a: False)
    monkeypatch.setattr(mode_scope, "after_pick", AsyncMock())
    slot = _ChatSlot("test")
    session = chat_handlers.effective_session_key(slot)
    app = _route_app(slot)
    state = app["state"]
    state._approve_for_me_keys = {session}

    async def _run() -> int:
        async with TestClient(TestServer(app)) as client:
            resp = await client.post("/api/chat/slots/test/approve-for-me", json={"enabled": False})
            return resp.status

    assert asyncio.run(_run()) == 200
    kept = chat_trust_restart.HeldMode("test", "approve_for_me", session, True)
    assert chat_trust_restart._restore_kept(state, slot, kept) is False
    assert state._approve_for_me_keys == set()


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
PICKS = tuple(
    itertools.product(("person", "app"), CHAIN, ("normal", "trust_reads", "trust")),
)
#: A press on All chats. Only a person can make one.
PRESSES = tuple(("person", "all chats", mode) for mode in ("normal", "trust_reads", "trust"))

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
            assert answer.status == 200
            return
        slot = state._slots[key]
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

    async def _play(modes, order, picks, *, built=None, fails=False) -> list[dict[str, str]]:
        """The modes after each pick and at the end. *built*: how many chats are back when
        each pick comes; None: all come after the restore. *fails*: the restore of the
        kept modes does not run."""
        for name in [n for n in vars(state) if n.startswith(("_chat_trust_", "_all_chats_"))]:
            delattr(state, name)
        state._slots.clear()
        policies.clear()
        approve_for_me_keys(state).clear()
        held = tuple(
            chat_trust_restart.HeldMode(
                key, modes[key], f"dashboard:{key}", keep=True, own_pick=True
            )
            for key in order
            if modes[key]
        )
        state._chat_trust_held = held
        seen: list[dict[str, str]] = []

        async def _make_picks(count: int | None) -> None:
            for pick, when in zip(picks, built or itertools.repeat(None)):
                if when == count:
                    await _pick(*pick)
                    seen.append(_shown())

        for count, key in enumerate(CHAIN, 1):
            slot = state._slots[key] = _ChatSlot(key)
            if key in CREATOR:
                slot._created_by = CREATOR[key]
                slot._posture_inherited = True
            mode_scope.note_restored(state, slot)
            await _make_picks(count)
        if not fails:
            await chat_trust_restart._restore(state, held)
        setattr(state, chat_trust_restart._RESTORED_ATTR, True)
        await mode_scope.apply_held_press(state)
        await _make_picks(None)
        seen.append(_shown())
        return seen

    return _play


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
@pytest.mark.parametrize("built", [1, 2, 3])
async def test_an_all_chats_press_in_the_window_ends_as_one_after_it(play, built) -> None:
    for modes in MIXED:
        case = dict(zip(CHAIN, modes))
        for press in PRESSES:
            later = await play(case, CHAIN, (press,))
            for order in (CHAIN, CHAIN[::-1]):
                window = await play(case, order, (press,), built=(built,))
                assert window[-1] == later[-1], (case, press, order)
                assert _wider(window, later) == [], (case, press, order)


@pytest.mark.asyncio
@pytest.mark.parametrize("built", [(1, 1), (1, 3), (2, 3), (3, 3)])
@pytest.mark.parametrize("who", ["person", "app"])
async def test_an_all_chats_press_and_a_pick_keep_their_order(play, who, built) -> None:
    picks = [pick for pick in PICKS if pick[0] == who]
    for modes in MIXED:
        case = dict(zip(CHAIN, modes))
        for press, pick in itertools.product(PRESSES, picks):
            for pair in ((press, pick), (pick, press)):
                if CHAIN.index(pick[1]) >= built[pair.index(pick)]:
                    continue
                window = await play(case, CHAIN, pair, built=built)
                later = await play(case, CHAIN, pair)
                assert _wider(window, later) == [], (case, pair)
                if who == "person":
                    # The later of the two decides in the picked chat.
                    assert window[-1][pick[1]] == pair[1][2], (case, pair)


@pytest.mark.asyncio
async def test_the_last_of_two_all_chats_presses_wins(play) -> None:
    case = dict(zip(CHAIN, ("trust", "trust_reads", "trust")))
    for first, last in itertools.permutations(PRESSES, 2):
        for built in ((1, 1), (1, 3), (3, 3)):
            window = await play(case, CHAIN, (first, last), built=built)
            assert {window[-1][key] for key in CHAIN} == {last[2]}, (first, last, built)


@pytest.mark.asyncio
async def test_an_all_chats_press_raises_no_chat_before_the_kept_modes_are_back(play) -> None:
    for press in PRESSES:
        [held, _] = await play(dict.fromkeys(CHAIN, "trust"), CHAIN, (press,), built=(3,))
        assert {held[key] for key in CHAIN} == {"normal"}


@pytest.mark.asyncio
async def test_a_failed_restore_still_applies_the_press(play) -> None:
    for press in PRESSES:
        case = dict.fromkeys(CHAIN, "trust")
        end = (await play(case, CHAIN, (press,), built=(2,), fails=True))[-1]
        # The workers follow the chat that made them.
        assert {end[key] for key in CHAIN} == {press[2]}


@pytest.mark.asyncio
async def test_a_press_as_the_restore_ends_wins_over_the_one_that_waited(tmp_path, play) -> None:
    state = _make_state(tmp_path)
    state.push_slots_update = lambda *_a, **_k: None
    state._chat_trust_held = ()
    slot = state._slots["lead"] = _ChatSlot("lead")
    await mode_scope._press_all_chats(state, "trust", None, None)
    # The step has ended, and the press that waited is not applied yet.
    await chat_trust_restart.restore_or_report(state, ())
    await mode_scope._press_all_chats(state, "normal", None, None)
    await mode_scope.apply_held_press(state)
    assert slot._trust is False
    await mode_scope._press_all_chats(state, "trust_reads", None, None)
    assert slot._trust_reads is True


def _restoring(tmp_path, *kept_trust: str):
    """A boot whose kept modes are not back yet, and the record it took."""
    state = _make_state(tmp_path)
    state.push_slots_update = lambda *_a, **_k: None
    held = tuple(
        chat_trust_restart.HeldMode(key, "trust", f"dashboard:{key}", keep=True, own_pick=True)
        for key in kept_trust
    )
    state._chat_trust_held = held
    return state, held


@pytest.mark.asyncio
@pytest.mark.parametrize("pick_meanwhile", [False, True])
async def test_the_restore_ending_while_a_press_is_saved_does_not_outlive_it(
    tmp_path, play, monkeypatch, pick_meanwhile: bool
) -> None:
    state, held = _restoring(tmp_path, "late")
    state._slots["lead"] = _ChatSlot("lead")
    pressed = "trust_reads" if pick_meanwhile else "normal"

    async def _restore_ends_now(*_a, **_k) -> bool:
        late = state._slots["late"] = _ChatSlot("late")
        mode_scope.note_restored(state, late)
        await chat_trust_restart.restore_or_report(state, held)
        if pick_meanwhile:
            await apply_approval_mode(
                state,
                mode="normal",
                slot=late,
                slot_key="late",
                request_app="",
                cron_creator="a-workflow",
                audit_caller=lambda label: label,
            )
        return True

    monkeypatch.setattr(mode_scope, "_write_default", _restore_ends_now)
    await mode_scope._press_all_chats(state, pressed, None, None)
    await mode_scope.apply_held_press(state)
    late = state._slots["late"]
    # A pick made after the press stays; else the press decides, not the kept Trust.
    assert (late._trust, late._trust_reads) == (False, False)


@pytest.mark.asyncio
async def test_a_workflow_pick_while_the_press_lowers_the_chat_stays(
    tmp_path, play, monkeypatch
) -> None:
    state, _held = _restoring(tmp_path)
    slot = state._slots["lead"] = _ChatSlot("lead")
    slot._trust = True
    real_apply = mode_scope.apply_all_chats

    async def _lower_then_workflow(*args, **kwargs) -> int:
        applied = await real_apply(*args, **kwargs)
        monkeypatch.setattr(mode_scope, "apply_all_chats", real_apply)
        # Another caller's task, as a workflow step is.
        await asyncio.create_task(
            apply_approval_mode(
                state,
                mode="normal",
                slot=slot,
                slot_key="lead",
                request_app="",
                cron_creator="a-workflow",
                audit_caller=lambda label: label,
            ),
            context=contextvars.Context(),
        )
        return applied

    monkeypatch.setattr(mode_scope, "apply_all_chats", _lower_then_workflow)
    await mode_scope._press_all_chats(state, "trust_reads", None, None)
    await mode_scope.apply_held_press(state)
    assert (slot._trust, slot._trust_reads) == (False, False)
