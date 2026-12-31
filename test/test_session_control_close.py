"""Tests for ``close_target``, the session-control close that archives a tab.

Covers closing a peer and the caller itself, including a fenced session whose
``_created_by`` names another, the channel-link refusal that still holds when a
caller closes itself, and a ``SlotCloseError`` surfacing as a
``SessionControlError`` with the same code and status, audited as denied, and the
one ``target_not_found`` text a closed session and an unknown key share.

Also pins the SEL prewarm before authorization, no ``await`` between
``authorize_target`` and ``close_slot``, and the pre-pop re-check: a target that
gains a channel mirror is refused and kept, a key re-minted onto another session
aborts with ``target_replaced``, and in ``chat_handlers.close_slot`` an abort
leaves the slot unpopped and the check runs synchronously after nudge retirement.
"""

from __future__ import annotations

import asyncio
from unittest.mock import MagicMock

import pytest
from chat_test_helpers import _make_state
from session_control_helpers import (  # noqa: F401 -- the autouse fixtures register by import
    _busy,
    _enabled_fixture,
    _fresh_create_budget,
    _fresh_stop_windows,
    _key,
    _peer_target,
    _slot,
)

from kiro_crew.dashboard import session_control as sc
from kiro_crew.dashboard.chat_utils import slot_history_key
from kiro_crew.members import DM_SLOT_MODE

# ── Close (archive) ──────────────────────────────────────────────────────────


def test_close_archives_a_peer_and_removes_the_slot(tmp_path):
    """The happy path end to end: a peer in the caller's workspace is closed via
    the real ``close_slot`` extraction, so the slot leaves ``_slots`` and the
    per-tab session is torn down — exactly what the tab ✕ does."""
    state = _make_state(tmp_path)
    caller = _slot(state, "chat-1")
    target = _peer_target(state, "chat-2", caller)

    result = asyncio.run(sc.close_target(state, caller_session_key=_key(caller), target=target.key))

    assert result == {"ok": True, "target": target.key}
    assert target.key not in state._slots
    # The per-tab kiro-cli session is torn down through the shared close path.
    state.sessions.remove.assert_awaited()


def test_close_archives_the_caller_itself(tmp_path):
    """A session that has finished its one job can close its own tab: close waives
    the self-target refusal, on its admission gate AND its pre-pop re-check, and
    runs the same archival a peer close does. Its own running turn is the turn
    asking for the close, and it is cancelled through the shared teardown."""
    state = _make_state(tmp_path)
    caller = _busy(_slot(state, "chat-1"))
    running_turn = caller.task

    result = asyncio.run(sc.close_target(state, caller_session_key=_key(caller), target=caller.key))

    assert result == {"ok": True, "target": caller.key}
    assert caller.key not in state._slots
    running_turn.cancel.assert_called()
    state.sessions.remove.assert_awaited()


def test_close_lets_a_session_another_session_created_close_itself(tmp_path):
    """The reported case: a session opened by another one (``_created_by`` names
    its creator) and fenced to what it created can still close ITSELF, because
    addressing itself reaches no peer -- the same waiver release relies on."""
    state = _make_state(tmp_path)
    parent = _slot(state, "chat-1")
    child = _slot(state, "chat-2")
    child._created_by = parent.key

    result = asyncio.run(
        sc.close_target(state, caller_session_key=_key(child), target=child.key, caller_fenced=True)
    )

    assert result == {"ok": True, "target": child.key}
    assert child.key not in state._slots
    assert parent.key in state._slots


def test_close_still_refuses_a_channel_linked_caller_closing_itself(tmp_path):
    """The self waiver is the self-target refusal only: a caller that may not use
    session control at all is still refused, and its slot survives."""
    state = _make_state(tmp_path)
    caller = _slot(state, "chat-1")
    caller.linked_session_key = "slack:1786300000.000200"

    with pytest.raises(sc.SessionControlError) as exc:
        asyncio.run(sc.close_target(state, caller_session_key=_key(caller), target=caller.key))
    # The caller IS the target, so the target-side link refusal answers first.
    assert exc.value.code == "linked_session_target"
    assert caller.key in state._slots


def test_a_closed_session_and_an_unknown_key_get_the_same_next_step(tmp_path):
    """A read, send or repeat close of a session closed a moment ago is a 404 that
    names the way back (session_history_list, then session_revive), so the agent does
    not retry the same call. A key that never existed gets the same words: the reply
    must not tell the two apart."""
    state = _make_state(tmp_path)
    caller = _slot(state, "chat-1")
    closed = _peer_target(state, "chat-2", caller)
    asyncio.run(sc.close_target(state, caller_session_key=_key(caller), target=closed.key))

    async def _refusal(target: str, operation: str) -> sc.SessionControlError:
        with pytest.raises(sc.SessionControlError) as exc:
            if operation == "close":
                await sc.close_target(state, caller_session_key=_key(caller), target=target)
            else:
                sc.authorize_target(
                    state, caller_session_key=_key(caller), target=target, operation=operation
                )
        return exc.value

    reasons = set()
    for target in (closed.key, "chat-404"):
        for operation in ("read", "send", "close"):
            refused = asyncio.run(_refusal(target, operation))
            assert (refused.status, refused.code) == (404, "target_not_found")
            reasons.add(refused.message.replace(repr(target), "<target>"))
    (reason,) = reasons
    assert "session_history_list" in reason and "session_revive" in reason


def _mate_thread(state):
    """A crewmate's DM thread, the caller the member grant set auto-approves."""
    return _slot(state, "member-radar", mode=DM_SLOT_MODE)


def test_a_crewmate_closes_a_worker_it_created(tmp_path):
    """``session_close`` is auto-approved for a crewmate, so its cleanup of a
    finished worker it dispatched goes through the fenced close."""
    state = _make_state(tmp_path)
    mate = _mate_thread(state)
    worker = _slot(state, "chat-2")
    worker._created_by = mate.key

    result = asyncio.run(
        sc.close_target(state, caller_session_key=_key(mate), target=worker.key, caller_fenced=True)
    )

    assert result == {"ok": True, "target": worker.key}
    assert worker.key not in state._slots


def test_a_crewmate_cannot_close_a_session_it_did_not_create(tmp_path):
    """The fence the auto-approved grant rests on: a crewmate's close of a session
    it neither created nor manages is refused ``not_creator`` and the session stays."""
    state = _make_state(tmp_path)
    mate = _mate_thread(state)
    persons_chat = _slot(state, "chat-2")
    other_worker = _slot(state, "chat-3")
    other_worker._created_by = "member-other"

    for target in (persons_chat, other_worker):
        with pytest.raises(sc.SessionControlError) as exc:
            asyncio.run(
                sc.close_target(
                    state, caller_session_key=_key(mate), target=target.key, caller_fenced=True
                )
            )
        assert exc.value.code == "not_creator"
        assert target.key in state._slots


def test_a_crewmate_cannot_close_its_own_thread(tmp_path):
    """Only the person dismisses a crewmate's thread: the self-close waiver every
    other session gets does not reach a crewmate's DM slot."""
    state = _make_state(tmp_path)
    mate = _mate_thread(state)

    with pytest.raises(sc.SessionControlError) as exc:
        asyncio.run(
            sc.close_target(
                state, caller_session_key=_key(mate), target=mate.key, caller_fenced=True
            )
        )
    assert exc.value.code == "member_thread_self_close"
    assert exc.value.status == 403
    assert mate.key in state._slots


def test_close_maps_a_close_failure_to_its_code(tmp_path, monkeypatch):
    """A ``SlotCloseError`` from the shared path surfaces as a
    ``SessionControlError`` carrying the SAME code and status — so a caller can
    tell "history could not be saved" from a generic failure — and the failed
    close is audited as denied."""
    state = _make_state(tmp_path)
    caller = _slot(state, "chat-1")
    target = _peer_target(state, "chat-2", caller)

    from kiro_crew.dashboard import chat_handlers

    async def _boom(_state, _slot, _name, *, pre_pop_check=None, **_kw):
        raise chat_handlers.SlotCloseError("failed to notify the app", code="app_close_hook_failed")

    audited: list[tuple[str, str]] = []
    real_audit = sc._audit

    def _audit(*, caller_session_key, operation, slot_key, outcome, detail=None):
        audited.append((operation, outcome))
        return real_audit(
            caller_session_key=caller_session_key,
            operation=operation,
            slot_key=slot_key,
            outcome=outcome,
            detail=detail,
        )

    monkeypatch.setattr("kiro_crew.dashboard.chat_handlers.close_slot", _boom)
    monkeypatch.setattr(sc, "_audit", _audit)

    with pytest.raises(sc.SessionControlError) as exc:
        asyncio.run(sc.close_target(state, caller_session_key=_key(caller), target=target.key))
    assert exc.value.code == "app_close_hook_failed"
    assert exc.value.status == 500
    # The target was NOT removed — the failing close rolled back, and the trail
    # records the attempt as denied.
    assert target.key in state._slots
    assert ("close", "denied") in audited


def test_close_authorizes_then_acts_with_nothing_in_between(tmp_path, monkeypatch):
    """Same adjacency contract stop keeps: the SEL prewarm precedes authorization,
    and no ``await`` separates the gate from the act it authorizes.

    Mutation guard: moving the prewarm below the gate, or slipping an await
    between ``authorize_target`` and ``close_slot``, reorders this list."""
    state = _make_state(tmp_path)
    caller = _slot(state, "chat-1")
    target = _peer_target(state, "chat-2", caller)
    order: list[str] = []

    def _sel():
        order.append("sel")
        return MagicMock()

    real_authorize = sc.authorize_target

    def _authorize(*a, **kw):
        order.append("authorize")
        return real_authorize(*a, **kw)

    async def _fake_close(_state, _slot, _name, *, pre_pop_check=None, **_kw):
        order.append("close")

    monkeypatch.setattr(sc, "sel", _sel)
    monkeypatch.setattr(sc, "authorize_target", _authorize)
    monkeypatch.setattr("kiro_crew.dashboard.chat_handlers.close_slot", _fake_close)

    asyncio.run(sc.close_target(state, caller_session_key=_key(caller), target=target.key))

    assert order[:1] == ["sel"], f"the prewarm must precede authorization; got {order}"
    assert (
        order.index("close") - order.index("authorize") == 1
    ), f"something ran between the gate and the act it authorizes: {order}"


def test_close_reauthorizes_at_the_point_of_no_return(tmp_path, monkeypatch):
    """A target that gains a channel mirror DURING close_slot's awaits is refused
    at the pre-pop re-check, so the now-channel-backed session is not archived.

    This is the GPT-flagged race: `authorize_target` runs before `close_slot`,
    whose nudge-retirement + app-hook awaits are a window in which the target can
    gain a mirror link — the same class `create_session` re-gates for.
    """
    state = _make_state(tmp_path)
    caller = _slot(state, "chat-1")
    target = _peer_target(state, "chat-2", caller)

    async def _fake_close(_state, _slot, _name, *, pre_pop_check=None, **_kw):
        # Simulate the race: the target gains an outbound channel mirror while
        # close_slot is mid-await, then the point-of-no-return check runs.
        state.sessions.set_mirror_link(slot_history_key(target), "C123", "T1")
        assert pre_pop_check is not None, "close_target must arm a pre-pop re-check"
        pre_pop_check()  # re-runs authorize_target -> raises for the new mirror
        raise AssertionError("close must not reach the pop after a stale-auth abort")

    monkeypatch.setattr("kiro_crew.dashboard.chat_handlers.close_slot", _fake_close)

    with pytest.raises(sc.SessionControlError) as exc:
        asyncio.run(sc.close_target(state, caller_session_key=_key(caller), target=target.key))
    # The re-check's mirrored_target refusal round-trips with its own 403, not a
    # generic close failure, and the session survives.
    assert exc.value.code == "mirrored_target"
    assert exc.value.status == 403
    assert target.key in state._slots


def test_close_slot_pre_pop_abort_rolls_back_and_does_not_pop(tmp_path):
    """A `pre_pop_check` that raises `SlotCloseError` aborts the close at the point
    of no return: the slot stays in `_slots` and the per-tab session is never torn
    down. The human ✕ path (pre_pop_check=None) is unaffected."""
    from kiro_crew.dashboard import chat_handlers

    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("chat-1")

    def _abort():
        raise chat_handlers.SlotCloseError(
            "target became unreachable", code="mirrored_target", status=403
        )

    with pytest.raises(chat_handlers.SlotCloseError) as exc:
        asyncio.run(chat_handlers.close_slot(state, slot, slot.key, pre_pop_check=_abort))

    assert exc.value.code == "mirrored_target"
    assert slot.key in state._slots  # not popped
    assert slot.is_closing is False  # failed close must not fence future monitor admission
    state.sessions.remove.assert_not_awaited()  # teardown never ran


def test_close_aborts_if_the_key_was_reminted_during_the_close(tmp_path, monkeypatch):
    """A concurrent close+reopen re-mints the same key onto a DIFFERENT session
    while close_slot awaits. The pre-pop re-check compares slot identity (not mere
    presence) and aborts with `target_replaced`, so close_slot never pops the
    replacement — the GPT-flagged data-corruption race."""
    state = _make_state(tmp_path)
    caller = _slot(state, "chat-1")
    target = _peer_target(state, "chat-2", caller)
    original_key = target.key

    async def _fake_close(_state, _slot, _name, *, pre_pop_check=None, **_kw):
        # Simulate the re-mint: drop the original and put a fresh slot object
        # under the SAME key, then run the point-of-no-return check.
        state._slots.pop(original_key, None)
        replacement = state.get_or_create_slot(original_key)
        assert replacement is not target
        assert pre_pop_check is not None
        pre_pop_check()  # authorize_target resolves the replacement -> identity mismatch
        raise AssertionError("close must not pop after a re-mint abort")

    monkeypatch.setattr("kiro_crew.dashboard.chat_handlers.close_slot", _fake_close)

    with pytest.raises(sc.SessionControlError) as exc:
        asyncio.run(sc.close_target(state, caller_session_key=_key(caller), target=original_key))
    assert exc.value.code == "target_replaced"
    assert exc.value.status == 409
    # The replacement survives.
    assert original_key in state._slots


def test_close_slot_runs_the_pre_pop_check_synchronously_after_retirement(tmp_path, monkeypatch):
    """`pre_pop_check` runs SYNCHRONOUSLY after the (awaited) nudge retirement and
    immediately before the pop, so there is no suspension between the last
    retirement, the re-check, and the removal — a concurrent `monitor_start`
    cannot arm a loop in a window that would leave a timer to rehydrate the
    archived tab, and a mirror/link cannot land between the re-authorization and
    the archival.

    Asserted by the call order (retire is the last AWAIT; the sync check follows,
    then the pop) and by the callback being a plain synchronous function."""
    import inspect

    from kiro_crew.dashboard import chat_handlers

    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("chat-1")
    order: list[str] = []

    async def _retire(_name):
        order.append("retire")

    def _check():  # synchronous by contract — no await before the pop
        order.append("check")

    assert not inspect.iscoroutinefunction(_check)
    monkeypatch.setattr(chat_handlers, "_retire_slot_nudge_loop", _retire)

    asyncio.run(chat_handlers.close_slot(state, slot, slot.key, pre_pop_check=_check))

    # Retirement (the last await) then the synchronous check, then the pop. No
    # second retirement is needed because the check itself suspends nothing.
    assert order == ["retire", "check"], order
    assert slot.key not in state._slots  # closed


# ── A message the person typed there ─────────────────────────────────────────


def _refused_close(state, caller, target):
    with pytest.raises(sc.SessionControlError) as exc:
        asyncio.run(sc.close_target(state, caller_session_key=_key(caller), target=target.key))
    assert exc.value.code == "person_message_open"
    assert exc.value.status == 409
    assert "the user typed a message" in exc.value.message
    assert state._slots[target.key] is target
    state.sessions.remove.assert_not_awaited()


def test_close_keeps_a_worker_whose_running_turn_the_person_asked_something(tmp_path):
    state = _make_state(tmp_path)
    caller = _slot(state, "chat-1")
    target = _busy(_peer_target(state, "chat-2", caller))
    target._turn_person_asked = True

    _refused_close(state, caller, target)
    target.task.cancel.assert_not_called()


def test_close_keeps_a_worker_that_holds_a_queued_message_of_the_person(tmp_path):
    state = _make_state(tmp_path)
    caller = _slot(state, "chat-1")
    target = _busy(_peer_target(state, "chat-2", caller))
    target._queue.append({"id": "q1", "content": "one more", "_directive_user_origin": True})

    _refused_close(state, caller, target)
    assert [entry["id"] for entry in target._queue] == ["q1"]


def test_close_keeps_a_worker_while_a_steer_of_the_person_is_on_its_way(tmp_path):
    state = _make_state(tmp_path)
    caller = _slot(state, "chat-1")
    target = _busy(_peer_target(state, "chat-2", caller))
    target._pending_steers.append("one more")
    target._steer_user_origin["one more"] = True

    _refused_close(state, caller, target)


def test_close_still_cancels_a_turn_no_person_asked_for(tmp_path):
    """The conductor's own work, a message it sent, and what the person asked in an
    earlier turn do not hold the close."""
    state = _make_state(tmp_path)
    caller = _slot(state, "chat-1")
    target = _busy(_peer_target(state, "chat-2", caller))
    target.messages.append({"role": "user", "content": "hello", "ts": "2023-11-14T22:00:00+00:00"})
    target._queue.append({"id": "q1", "content": "conductor's own", "kind": ""})

    result = asyncio.run(sc.close_target(state, caller_session_key=_key(caller), target=target.key))

    assert result == {"ok": True, "target": target.key}
    assert target.key not in state._slots


def test_close_reads_the_persons_message_again_at_the_point_of_no_return(tmp_path, monkeypatch):
    """Typed after the first check, while ``close_slot`` awaited its hooks."""
    from kiro_crew.dashboard import chat_handlers

    state = _make_state(tmp_path)
    caller = _slot(state, "chat-1")
    target = _peer_target(state, "chat-2", caller)

    async def _late(_state, slot, _name, *, pre_pop_check, **_kw):
        slot._queue.append({"id": "q1", "content": "late", "_directive_user_origin": True})
        pre_pop_check()
        raise AssertionError("the close went on over the person's message")

    monkeypatch.setattr(chat_handlers, "close_slot", _late)
    _refused_close(state, caller, target)


@pytest.mark.parametrize("steer", [False, True])
def test_a_session_closing_itself_keeps_only_a_message_that_still_waits(tmp_path, steer):
    state = _make_state(tmp_path)
    caller = _busy(_slot(state, "chat-1"))
    caller._turn_person_asked = True
    if steer:
        caller._pending_steers.append("one more")
        caller._steer_user_origin["one more"] = True
    else:
        caller._queue.append({"id": "q1", "content": "one more", "_directive_user_origin": True})
    _refused_close(state, caller, caller)

    caller._queue.clear()
    caller._pending_steers.clear()
    result = asyncio.run(sc.close_target(state, caller_session_key=_key(caller), target=caller.key))
    assert result == {"ok": True, "target": caller.key}
