"""The desktop agent's run across a turn that queued its own retry.

A turn that hit a throttle or a transient error before it answered queues a retry of
itself, which the hand-off starts as the slot's next turn. That retry is the same
request, so the desktop run stays running through it: ended at the first turn's end,
the retry's approval prompts would be declined at once, and the model would read the
decline as the person's. The run ends when the queue cycle ends, which is also where a
retry that did not start leaves it.

The turns are real ``_run_chat`` turns on virtual time (``turn_harness``), in the
desktop chat as the gateway names it; the hold is one on fakes.
"""

from __future__ import annotations

import asyncio
from typing import Any, Iterator

import pytest
from turn_harness import Do, Raise, SlotSpec, TurnContext, TurnScript, run_turn

from kiro_crew.acp.transport_errors import AcpError
from kiro_crew.acp.types import EVENT_COMPLETE, EVENT_TEXT_CHUNK, STOP_REASON_END_TURN, AcpEvent
from kiro_crew.computer_use import desktop_agent
from kiro_crew.computer_use.desktop_agent import hold as hold_mod
from kiro_crew.computer_use.desktop_agent import identity
from kiro_crew.computer_use.desktop_agent.hold import (
    REASON_DONE,
    RUN_IDLE,
    RUN_RUNNING,
    Hold,
)
from kiro_crew.dashboard.chat_utils_injected_rows import is_synthetic_recovery_item

_REPLY = AcpEvent(kind=EVENT_TEXT_CHUNK, text="done")
_DONE = AcpEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_END_TURN)


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def held(monkeypatch: pytest.MonkeyPatch) -> Iterator[Hold]:
    """The gateway's hold, on fakes: no input is ever read and no poll thread starts."""
    fresh = Hold(idle_reader=lambda _type: 3600.0, frontmost=lambda _pid: True, clock=_Clock())
    monkeypatch.setattr(fresh, "_start_poller_locked", lambda: None)
    monkeypatch.setattr(hold_mod, "_HOLD", fresh)
    try:
        yield fresh
    finally:
        fresh.reset()
        identity.clear_lookups()


def _throttle() -> AcpError:
    # Kiro's per-user rate limit, before any token: the turn backs off and queues
    # itself again.
    err = AcpError("model is unavailable on the backend (rate limit)", transient=True)
    err.throttle = True  # type: ignore[attr-defined]
    err.user_rate_limit = True  # type: ignore[attr-defined]
    return err


def _server_error() -> AcpError:
    return AcpError("Internal server error", transient=True)


def _desktop_run(ctx: TurnContext, keys: dict[str, str]) -> None:
    """Make *ctx*'s slot the desktop chat, with its run started."""
    from kiro_crew.dashboard.chat_utils_slots import effective_session_key
    from kiro_crew.dashboard.handlers.computer_use_desktop_agent import (
        parent_lookup,
        slot_origin_lookup,
    )
    from kiro_crew.dashboard.state import SlotOrigin

    ctx.slot._origin = SlotOrigin.DESKTOP_AGENT
    identity.install_lookups(
        slot_origin=slot_origin_lookup(ctx.state),
        parent_of=parent_lookup(ctx.state),
    )
    keys["desk"] = effective_session_key(ctx.slot)
    hold_mod.get_hold().start_run(keys["desk"])


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [_throttle, _server_error], ids=["rate-limit", "server-error"])
async def test_a_turn_that_queued_its_own_retry_keeps_the_desktop_run(
    held: Hold, error: Any
) -> None:
    keys: dict[str, str] = {}
    record = await run_turn(
        TurnScript(events=[Raise(error())], setup=lambda ctx: _desktop_run(ctx, keys)),
        slot=SlotSpec(key="desk-1"),
    )
    [retry] = record.successors
    assert retry.kwargs["_synthetic_recovery_turn"] is True
    run = held.snapshot()
    assert (run.state, run.session_key) == (RUN_RUNNING, keys["desk"])
    # So the retry's approval prompts are asked, not declined.
    assert desktop_agent.approval_declined(keys["desk"]) is False


@pytest.mark.asyncio
async def test_a_turn_that_answered_ends_the_desktop_run(held: Hold) -> None:
    keys: dict[str, str] = {}
    record = await run_turn(
        TurnScript(events=[_REPLY, _DONE], setup=lambda ctx: _desktop_run(ctx, keys)),
        slot=SlotSpec(key="desk-1"),
    )
    assert record.successors == ()
    run = held.snapshot()
    assert (run.state, run.reason) == (RUN_IDLE, REASON_DONE)


@pytest.mark.asyncio
async def test_a_turn_with_another_message_queued_behind_it_ends_the_desktop_run(
    held: Hold,
) -> None:
    keys: dict[str, str] = {}
    record = await run_turn(
        TurnScript(
            events=[Do(lambda ctx: ctx.slot.queue_append("and close it")), _REPLY, _DONE],
            setup=lambda ctx: _desktop_run(ctx, keys),
        ),
        slot=SlotSpec(key="desk-1"),
    )
    # The hand-off starts that message as a turn of its own, not as this one again.
    [successor] = record.successors
    assert not successor.kwargs.get("_synthetic_recovery_turn")
    run = held.snapshot()
    assert (run.state, run.reason) == (RUN_IDLE, REASON_DONE)


@pytest.mark.asyncio
async def test_a_retry_that_did_not_start_ends_the_desktop_run(held: Hold) -> None:
    seen: dict[str, Any] = {}

    def setup(ctx: TurnContext) -> None:
        _desktop_run(ctx, seen)
        seen["slot"] = ctx.slot

    def memory_still_preparing(ctx: TurnContext) -> None:
        # The drain leaves the retry queued until memory is ready, and the cycle ends.
        ctx.state.memory_startup_task = asyncio.get_running_loop().create_future()

    record = await run_turn(
        TurnScript(events=[Do(memory_still_preparing), Raise(_throttle())], setup=setup),
        slot=SlotSpec(key="desk-1"),
    )
    assert record.successors == ()
    [queued] = seen["slot"]._queue
    assert is_synthetic_recovery_item(queued)
    run = held.snapshot()
    assert (run.state, run.reason) == (RUN_IDLE, REASON_DONE)
