"""A steer sent while its turn is still starting waits for the turn's prompt.

Until the turn's stream yields an event a new chat may have no client yet, the turn
may be building its context, or a handed-off prompt may not be active yet, so the
client reports no prompt in flight. The steer holds until the prompt is in flight
and then joins it, rather than queueing as a second turn. A turn whose stream has
yielded an event, a turn that ends, is stopped or replaced, and the bound still queue.
"""

from __future__ import annotations

import asyncio
import re
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
import steer_requeue_helpers
from chat_test_helpers import _make_state

from kiro_crew.dashboard import chat_delivery
from kiro_crew.dashboard import chat_delivery_turn_probes as probes
from kiro_crew.dashboard.chat_delivery import (
    STEER_STEERED,
    STEER_UNAVAILABLE,
    steer_into_running_turn,
)
from kiro_crew.dashboard.prompt_handoff import (
    prompt_answered,
    prompt_handed_off,
    prompt_has_run,
)
from kiro_crew.shared_crew.admission_entry import mark_admission_pending
from kiro_crew.testing.wait import async_wait_until, await_until

# The shared fixture, bound here by name so pytest registers it for this module.
_patch_sel = steer_requeue_helpers._patch_sel


def _client(*, active: bool) -> MagicMock:
    client = MagicMock()
    client.supports_steer = True
    client.steer_needs_loss_recovery = False
    client.steer = AsyncMock(return_value=True)
    client.has_active_turn = MagicMock(return_value=active)
    client.native_turn_running = MagicMock(return_value=False)
    return client


@pytest.fixture
def _starting_turn(tmp_path, monkeypatch, _patch_sel):
    """A slot whose real turn task runs but has not reached its handoff, and a hold mark."""
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    monkeypatch.setattr(probes, "STEER_HOLD_POLL_SECS", 0)
    state = _make_state(tmp_path)
    state.broadcast_ws = MagicMock()
    slot = state.get_or_create_slot("test")
    held = asyncio.Event()

    async def _marked_hold(target):
        held.set()
        await probes.hold_until_prompt_in_flight(target)

    monkeypatch.setattr(chat_delivery, "hold_until_prompt_in_flight", _marked_hold)
    return state, slot, held


async def _run_with_turn(slot, body):
    gate = asyncio.Event()
    task = slot.task = asyncio.ensure_future(gate.wait())
    try:
        return await body(task)
    finally:
        gate.set()
        await await_until(task, what="the stand-in turn task")


@pytest.mark.asyncio
async def test_a_steer_before_the_new_chats_client_waits_and_steers(_starting_turn):
    state, slot, held = _starting_turn
    assert slot._acp_client is None
    client = _client(active=True)

    async def _body(_task):
        steer = asyncio.ensure_future(
            steer_into_running_turn(state, slot, "also Bern", user_origin=True)
        )
        await await_until(held, what="the steer entering its hold")
        assert not steer.done()
        slot._acp_client = client
        return await await_until(steer, what="the held steer")

    assert await _run_with_turn(slot, _body) == STEER_STEERED
    client.steer.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("handed_off", [False, True])
@pytest.mark.parametrize("unwritten", [False, True])
async def test_a_steer_before_the_prompt_is_active_waits_for_it(
    _starting_turn, handed_off, unwritten
):
    """During the context build, after the handoff before the engine marks it active, and
    while a shared-session handle reads active before its prompt is written."""
    state, slot, held = _starting_turn
    client = _client(active=unwritten)
    client._handle._prompt_written = not unwritten
    slot._acp_client = client

    async def _body(_task):
        if handed_off:
            prompt_handed_off(slot)
        steer = asyncio.ensure_future(
            steer_into_running_turn(state, slot, "also Bern", user_origin=True)
        )
        await async_wait_until(lambda: client.has_active_turn.call_count >= 1)
        assert not steer.done()
        client.has_active_turn.return_value = True
        client._handle._prompt_written = True
        return await await_until(steer, what="the held steer")

    assert await _run_with_turn(slot, _body) == STEER_STEERED
    client.steer.assert_awaited_once()


@pytest.mark.asyncio
async def test_a_turn_that_ends_during_the_hold_sends_the_steer_to_the_queue(_starting_turn):
    state, slot, held = _starting_turn
    gate = asyncio.Event()
    slot.task = asyncio.ensure_future(gate.wait())
    try:
        steer = asyncio.ensure_future(
            steer_into_running_turn(state, slot, "also Bern", user_origin=True)
        )
        await await_until(held, what="the steer entering its hold")
        gate.set()
        assert await await_until(steer, what="the held steer") == STEER_UNAVAILABLE
    finally:
        gate.set()
        await await_until(slot.task, what="the stand-in turn task")


@pytest.mark.asyncio
@pytest.mark.parametrize("fence", ["stop", "replaced", "next_generation"])
async def test_a_stop_or_a_replaced_turn_ends_the_hold_without_steering(
    _starting_turn, monkeypatch, fence
):
    """Unbounded here, so a fence that does not end the hold fails the wait below."""
    state, slot, held = _starting_turn
    monkeypatch.setattr(probes, "STEER_HOLD_SECS", 3600)  # flake-ok: past the wait's bound
    client = _client(active=False)
    slot._acp_client = client
    successor_gate = asyncio.Event()
    successor = None

    async def _body(_task):
        nonlocal successor
        steer = asyncio.ensure_future(
            steer_into_running_turn(state, slot, "also Bern", user_origin=True)
        )
        await await_until(held, what="the steer entering its hold")
        if fence == "stop":
            slot._stop_generation += 1
        elif fence == "replaced":
            successor = slot.task = asyncio.ensure_future(successor_gate.wait())
        else:
            slot._turn_generation += 1
        outcome = await await_until(steer, what="the held steer")
        # The successor's prompt goes active: the ended hold must not reach it.
        client.has_active_turn.return_value = True
        return outcome

    try:
        assert await _run_with_turn(slot, _body) == STEER_UNAVAILABLE
    finally:
        successor_gate.set()
        if successor is not None:
            await await_until(successor, what="the successor turn task")
    client.steer.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("answered", [True, False])
async def test_a_turn_whose_prompt_ran_or_the_bound_is_not_held(
    _starting_turn, monkeypatch, answered
):
    state, slot, _held = _starting_turn
    client = _client(active=False)
    slot._acp_client = client
    if not answered:
        monkeypatch.setattr(probes, "STEER_HOLD_SECS", 0)

    async def _body(_task):
        if answered:
            # The turn's stream yielded an event and its prompt has since returned.
            prompt_handed_off(slot)
            prompt_answered(slot)
        return await steer_into_running_turn(state, slot, "also Bern", user_origin=True)

    assert await _run_with_turn(slot, _body) == STEER_UNAVAILABLE
    client.steer.assert_not_awaited()
    assert client.has_active_turn.call_count <= 2


@pytest.mark.asyncio
async def test_a_prompt_that_runs_and_returns_during_the_hold_ends_it(_starting_turn, monkeypatch):
    """Unbounded here, so a hold that misses the first-event mark fails the wait below."""
    state, slot, held = _starting_turn
    monkeypatch.setattr(probes, "STEER_HOLD_SECS", 3600)  # flake-ok: past the wait's bound
    client = _client(active=False)
    slot._acp_client = client

    async def _body(_task):
        steer = asyncio.ensure_future(
            steer_into_running_turn(state, slot, "also Bern", user_origin=True)
        )
        await await_until(held, what="the steer entering its hold")
        # The prompt ran and returned between two looks: the task lives on, the client is idle.
        prompt_handed_off(slot)
        prompt_answered(slot)
        return await await_until(steer, what="the held steer")

    assert await _run_with_turn(slot, _body) == STEER_UNAVAILABLE
    client.steer.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_turn_still_waiting_for_admission_is_not_held_for(_starting_turn, monkeypatch):
    """Unbounded here, so a hold that waits out admission fails the wait below."""
    state, slot, _held = _starting_turn
    monkeypatch.setattr(probes, "STEER_HOLD_SECS", 3600)  # flake-ok: past the wait's bound
    client = _client(active=False)
    slot._acp_client = client

    async def _body(_task):
        mark_admission_pending(slot.key, True)
        try:
            steer = asyncio.ensure_future(
                steer_into_running_turn(state, slot, "also Bern", user_origin=True)
            )
            return await await_until(
                steer,
                what="the steer on a turn awaiting admission",
            )
        finally:
            mark_admission_pending(slot.key, False)

    assert await _run_with_turn(slot, _body) == STEER_UNAVAILABLE
    client.steer.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_steer_no_person_sent_is_not_held(_starting_turn):
    """A peer or automation steer keeps its own hold or queue path."""
    state, slot, held = _starting_turn
    client = _client(active=False)
    slot._acp_client = client

    async def _body(_task):
        return await steer_into_running_turn(state, slot, "also Bern", user_origin=False)

    assert await _run_with_turn(slot, _body) == STEER_UNAVAILABLE
    assert not held.is_set()
    client.steer.assert_not_awaited()


def test_a_stand_in_slot_without_weak_references_reads_as_not_run():
    class _Bare:
        __slots__ = ("_turn_generation",)

    bare = _Bare()
    bare._turn_generation = 1
    prompt_answered(bare)
    assert prompt_has_run(bare) is False


def _transport_ms(name: str) -> int:
    ts = Path(__file__).resolve().parents[1] / "website/src/chat-core/transport/sendTurn.ts"
    match = re.search(rf"export const {name} = ([0-9_]+)", ts.read_text(encoding="utf-8"))
    assert match, f"{name} not found in sendTurn.ts"
    return int(match.group(1).replace("_", ""))


def test_the_composer_waits_for_a_steer_longer_than_the_gateway_holds_it():
    """A person's steer is answered only after the hold and then the take-back's clear
    gate, so the composer's steer deadline leaves a whole plain deadline after both.
    Shorter, the composer hands the text back while the steer still lands."""
    from kiro_crew.dashboard.steer_retract import CLEAR_GATE_WAIT_SECS

    held_ms = (probes.STEER_HOLD_SECS + CLEAR_GATE_WAIT_SECS) * 1000
    assert held_ms + _transport_ms("SEND_ABORT_MS") <= _transport_ms("STEER_SEND_ABORT_MS")
