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
from kiro_crew.subagent_manager import spawn_tree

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
@pytest.mark.parametrize("helpers", [False, True], ids=["over", "helpers-work"])
async def test_guidance_a_turn_never_read_acts_on_the_desktop_only_under_a_run(
    held: Hold, monkeypatch: pytest.MonkeyPatch, helpers: bool
) -> None:
    """It becomes a message of the chat, and a turn of its own, by the chat's own rules. That
    turn starts no run: with the run over it has no desktop, and while sub-agents keep the
    run going it is under that run's Stop."""
    from kiro_crew.dashboard import desktop_run_end

    keys: dict[str, str] = {}
    refusals: list[str | None] = []

    async def left(*_args: Any) -> bool:
        return helpers

    monkeypatch.setattr(desktop_run_end, "_work_left", left)

    def steer(ctx: TurnContext) -> None:
        ctx.slot._pending_steers.append("and close it")
        ctx.slot._steer_send_ids["and close it"] = "panel-steer"
        ctx.slot._steer_user_origin["and close it"] = True
        ctx.slot._steer_owner_origin["and close it"] = True

    record = await run_turn(
        TurnScript(events=[Do(steer), _REPLY, _DONE], setup=lambda ctx: _desktop_run(ctx, keys)),
        slot=SlotSpec(key="desk-1"),
    )
    assert len(record.successors) == 1
    ended = held.snapshot()
    assert ended.state == (RUN_RUNNING if helpers else RUN_IDLE)

    def acts(_ctx: TurnContext) -> None:
        refusals.append(held.refusal_for("computer_click", keys["desk"]))
        held.stop()
        refusals.append(held.refusal_for("computer_click", keys["desk"]))

    def leftover(ctx: TurnContext) -> None:
        from kiro_crew.dashboard.state import SlotOrigin

        ctx.slot._origin = SlotOrigin.DESKTOP_AGENT

    row = {"role": "user", "content": "and close it", "meta": {"sendId": "panel-steer"}}
    person = {"_directive_owner_origin": True, "_directive_user_origin": True}
    record = await run_turn(
        TurnScript(
            events=[Do(acts), _REPLY, _DONE],
            message="and close it",
            setup=leftover,
            run_kwargs={**person, "_current_message": row},
        ),
        slot=SlotSpec(key="desk-1"),
    )
    assert record.provider_calls
    assert refusals == [None if helpers else hold_mod.REFUSAL_NOT_RUNNING, hold_mod.REFUSAL_STOPPED]
    assert held.snapshot().run_id == ended.run_id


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


@pytest.mark.asyncio
@pytest.mark.parametrize("readable", [True, False], ids=["helper-works", "nobody-can-tell"])
async def test_a_turn_that_leaves_a_sub_agent_at_work_keeps_the_desktop_run(
    held: Hold, monkeypatch: pytest.MonkeyPatch, readable: bool
) -> None:
    keys: dict[str, str] = {}

    class _Manager:
        """A sub-agent manager with nothing of its own to say."""

        def running_agents_for(self, _key: str) -> Any:
            return []

        def _queued_depth(self, _key: str) -> int:
            return 0

    async def at_work(_manager: Any, _root: str) -> set[str]:
        if not readable:
            raise RuntimeError("store")
        return {"a"}

    monkeypatch.setattr(spawn_tree, "tree_at_work", at_work)

    def desktop(ctx: TurnContext) -> None:
        _desktop_run(ctx, keys)
        ctx.state.subagents = _Manager()

    await run_turn(TurnScript(events=[_REPLY, _DONE], setup=desktop), slot=SlotSpec(key="desk-1"))
    run = held.snapshot()
    if readable:
        assert (run.state, run.helpers) == (RUN_RUNNING, True)
        assert desktop_agent.approval_declined(keys["desk"]) is False
    else:
        assert (run.state, run.reason) == (RUN_IDLE, hold_mod.REASON_UNREADABLE)


@pytest.mark.asyncio
async def test_no_turn_starts_in_a_chat_whose_stop_is_not_over(held: Hold) -> None:
    def stopping(ctx: TurnContext) -> None:
        ctx.slot._desktop_stopping = True

    script = TurnScript(events=[_REPLY, _DONE], setup=stopping)
    record = await run_turn(script, slot=SlotSpec(key="desk-1"))
    assert record.provider_calls == ()


@pytest.mark.asyncio
async def test_computer_use_turned_off_and_on_again_leaves_no_run_behind(held: Hold) -> None:
    """A caller no transport attests (the CLI, an app's backend) is a desktop caller only
    while a desktop run is open: one left open would refuse its calls until the next ask."""

    def desktop(ctx: TurnContext) -> None:
        _desktop_run(ctx, {})
        held.computer_use_off()
        assert desktop_agent.desktop_caller("app-backend", attested=False).desktop

    await run_turn(TurnScript(events=[_REPLY, _DONE], setup=desktop), slot=SlotSpec(key="desk-1"))
    assert not desktop_agent.desktop_caller("app-backend", attested=False).desktop
    assert held.snapshot().state == hold_mod.RUN_STOPPED
