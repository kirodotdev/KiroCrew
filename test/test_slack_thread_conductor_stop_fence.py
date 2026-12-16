"""A Conductor thread's Stop also fences dispatch from the stopped turn (RFC part D).

A code channel's Stop refuses the stopped turn's further ``session_create`` and
``send`` through its channel-wide stop fence. A thread's turns never record their
start in that fence, so a thread's Stop narrows the conductor's running turn and
drops its recorded Slack authors instead: the exemption's author clause then
refuses dispatch from the unwinding turn (no worker born after Stop, no stopped
worker started again by a ``send``), until the owner, or the thread's opener who
stopped it, writes again. Driven through the real exemption
(``session_control.create_session``) with code channels off.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest
import test_slack_thread_conductor_identity as identity
from test_session_control_owner_dm import _state

from kiro_crew.dashboard.session_control_parts import code_channel_exemption as cce
from kiro_crew.slack import shared_access
from kiro_crew.slack.code_channels import routing, stop_helpers, thread_stop_gate

# The identity suite's autouse setup (code channels off, thread runtime built), reused here.
_enabled = identity._enabled
OWNER, _create, _owner_turn, _refused, _thread = (
    identity.OWNER,
    identity._create,
    identity._owner_turn,
    identity._refused,
    identity._thread,
)


def _stop(state: Any, binding: Any, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Run the thread's Stop (``routing._stop_bound``) with a fake Slack client."""
    posts: list[str] = []

    async def post_message(channel: str, text: str, thread_ts: Any = None) -> str:
        posts.append(text)
        return "1.0"

    monkeypatch.setattr(routing, "_dashboard_state", lambda: state)
    orch = SimpleNamespace(slack=SimpleNamespace(post_message=post_message))
    # The thread's real Stop path (thread_stop_gate.decide calls this directly).
    asyncio.run(
        stop_helpers.stop_channel(
            orch, binding, OWNER, binding.channel_id, source="test.stop", say_idle=True
        )
    )
    return posts


def test_the_stopped_turn_dispatches_nothing_more(tmp_path, monkeypatch) -> None:
    state = _state(tmp_path, monkeypatch)
    slot, store = _thread(state, tmp_path)
    _owner_turn(slot)
    assert _create(state, slot)["target"]  # dispatch works before the Stop

    binding = store.thread_bindings()[0]
    _stop(state, binding, monkeypatch)

    # The same turn, still unwinding: refused by the exemption.
    exc = _refused(state, slot)
    assert "was stopped" in exc.message


def test_the_owners_next_message_dispatches_again(tmp_path, monkeypatch) -> None:
    state = _state(tmp_path, monkeypatch)
    slot, store = _thread(state, tmp_path)
    _owner_turn(slot)
    _stop(state, store.thread_bindings()[0], monkeypatch)
    cce.note_channel_sender(slot, OWNER)  # the owner writes in the thread again
    assert _create(state, slot)["target"]


def test_a_stop_keeps_the_record_of_a_non_owner_who_drove_the_thread(tmp_path, monkeypatch) -> None:
    """Stop only removes work: it never forgets who drove the conversation, so a
    non-owner's text still in the model's context keeps dispatch refused."""
    state = _state(tmp_path, monkeypatch)
    slot, store = _thread(state, tmp_path)
    _owner_turn(slot)
    cce.note_channel_sender(slot, "U0OTHERMEM1")
    _stop(state, store.thread_bindings()[0], monkeypatch)
    cce.note_channel_sender(slot, OWNER)  # the owner writes again: the fence lifts
    exc = _refused(state, slot)
    assert "someone other than the owner" in exc.message


def test_the_fence_ends_with_the_turn() -> None:
    """Only the running turn is narrowed: the turn runner clears the flag at the
    turn's end and the next turn's start, so a new dashboard turn is not narrowed."""
    cce.forget_senders()

    class _Slot:  # a plain class: a dashboard slot is weak-referenceable
        key = "chat-x"
        _turn_channel_narrowed = False

    slot = _Slot()
    stop_helpers.fence_thread_dispatch(slot, OWNER)
    assert slot._turn_channel_narrowed is True
    assert "was stopped" in cce._sender_refusal(slot)
    cce.forget_senders()


# ── the thread's opener may stop it too ───────────────────────────────────

OPENER, OTHER_SHARED = identity.SHARED, "U0SHARED002"


def _shared(monkeypatch: pytest.MonkeyPatch, *confirmed: str) -> None:
    """*confirmed* are the shared users ``slack.shared_access`` still confirms."""
    monkeypatch.setattr(
        shared_access, "still_confirmed", lambda cfg, user, owner: owner or user in confirmed
    )


def _opened(state: Any, tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> tuple[Any, Any]:
    """A thread the shared user OPENER started, driven by both of them."""
    _shared(monkeypatch, OPENER, OTHER_SHARED)
    slot, store = _thread(state, tmp_path, opener=OPENER)
    _owner_turn(slot)
    cce.note_channel_sender(slot, OPENER)
    assert _create(state, slot)["target"]  # dispatch works before any Stop
    return slot, store.thread_bindings()[0]


def _press(state: Any, binding: Any, sender: str, monkeypatch: pytest.MonkeyPatch) -> tuple:
    """*sender*'s ``!stop`` through the thread's gate: ``(stopped keys, SEL outcomes)``."""
    stopped: list[str] = []

    async def stop_slot_turn(state: Any, slot: Any, **kwargs: Any) -> dict[str, Any]:
        stopped.append(slot.key)
        return {"ok": True, "info": "stopping"}

    sel = MagicMock()
    monkeypatch.setattr(routing, "sel", lambda: sel)
    monkeypatch.setattr(routing, "_dashboard_state", lambda: state)
    monkeypatch.setattr("kiro_crew.dashboard.chat_handlers.stop_slot_turn", stop_slot_turn)

    async def post_message(channel: str, text: str, thread_ts: Any = None) -> str:
        return "1.0"

    orch = SimpleNamespace(slack=SimpleNamespace(post_message=post_message))
    asyncio.run(
        thread_stop_gate.decide(
            orch, identity._cfg(), binding, text="!stop", sender_id=sender, from_trusted_bot=False
        )
    )
    outcomes = [
        c.kwargs["outcome"]
        for c in sel.log_api_access.call_args_list
        if c.kwargs["operation"] == thread_stop_gate.OPERATION
    ]
    return sorted(stopped), outcomes


def _running_worker(state: Any, binding: Any) -> Any:
    from kiro_crew.slack.code_channels.store import store

    worker = state.get_or_create_slot("chat-thread-worker")
    worker._turn_admission_reserved = True  # mid-turn
    store().record_worker(worker.key, binding.session_key)
    return worker


def test_the_openers_stop_stops_the_conductor_and_its_workers(tmp_path, monkeypatch) -> None:
    state = _state(tmp_path, monkeypatch)
    slot, binding = _opened(state, tmp_path, monkeypatch)
    slot._turn_admission_reserved = True  # the conductor's (owner-started) turn runs
    worker = _running_worker(state, binding)
    stopped, outcomes = _press(state, binding, OPENER, monkeypatch)
    assert stopped == sorted([slot.key, worker.key])
    assert outcomes[0] == "allowed"
    assert "was stopped" in _refused(state, slot).message


@pytest.mark.parametrize("who", ["another shared user", "a removed opener"])
def test_anyone_else_s_stop_stops_nothing_and_is_audited_denied(
    who: str, tmp_path, monkeypatch
) -> None:
    state = _state(tmp_path, monkeypatch)
    slot, binding = _opened(state, tmp_path, monkeypatch)
    sender = OTHER_SHARED
    if who == "a removed opener":
        _shared(monkeypatch, OTHER_SHARED)  # the opener is taken off the list
        sender = OPENER
    slot._turn_admission_reserved = True
    _running_worker(state, binding)
    assert _press(state, binding, sender, monkeypatch) == ([], ["denied"])
    slot._turn_admission_reserved = False
    _shared(monkeypatch, OPENER, OTHER_SHARED)
    assert _create(state, slot)["target"]  # nothing fenced


@pytest.mark.parametrize("writer", [OPENER, OWNER])
def test_the_openers_stop_lifts_when_the_opener_or_the_owner_writes(
    writer: str, tmp_path, monkeypatch
) -> None:
    state = _state(tmp_path, monkeypatch)
    slot, binding = _opened(state, tmp_path, monkeypatch)
    _press(state, binding, OPENER, monkeypatch)
    assert "was stopped" in _refused(state, slot).message
    cce.note_channel_sender(slot, writer)
    assert _create(state, slot)["target"]


def test_the_openers_write_never_lifts_the_owners_stop(tmp_path, monkeypatch) -> None:
    """Owner Stop, then opener Stop: the owner stays on record."""
    state = _state(tmp_path, monkeypatch)
    slot, binding = _opened(state, tmp_path, monkeypatch)
    _press(state, binding, OWNER, monkeypatch)
    _press(state, binding, OPENER, monkeypatch)
    cce.note_channel_sender(slot, OPENER)
    assert "was stopped" in _refused(state, slot).message
    cce.note_channel_sender(slot, OWNER)
    assert _create(state, slot)["target"]


def test_the_owners_stop_after_the_openers_puts_the_owner_on_record(tmp_path, monkeypatch) -> None:
    state = _state(tmp_path, monkeypatch)
    slot, binding = _opened(state, tmp_path, monkeypatch)
    _press(state, binding, OPENER, monkeypatch)
    _press(state, binding, OWNER, monkeypatch)
    cce.note_channel_sender(slot, OPENER)
    assert "was stopped" in _refused(state, slot).message


def test_the_refusal_names_who_may_lift_the_fence(tmp_path, monkeypatch) -> None:
    state = _state(tmp_path, monkeypatch)
    slot, binding = _opened(state, tmp_path, monkeypatch)
    _press(state, binding, OPENER, monkeypatch)
    assert "the person who stopped it, or its owner, must write" in _refused(state, slot).message
