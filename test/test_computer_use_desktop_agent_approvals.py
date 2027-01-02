"""A desktop agent request's approval prompt once its run is not running.

An approval request from a desktop session is asked only while the run is running or
paused for that session's own desktop chat. Once the person pressed Stop, or the run
ended, or it is another chat's run, the request is declined at once, as a stop declines
the prompts already pending: before this, a request that reached the runner just after
the Stop's reject of the pending prompts waited the whole approval window, the agent
could not answer the cancel, and the stop fell to the hard reset.

The decision is read off :func:`desktop_agent.approval_declined` on a hold built on
fakes; the turns are real ``_run_chat`` turns on virtual time (``turn_harness``), with
the desktop chat named the way the gateway names it: the slot's ``desktop_agent``
origin, read through the dashboard's own lookups.
"""

from __future__ import annotations

from typing import Any, Iterator
from unittest.mock import Mock

import pytest
from test_deferred_approvals import prompts as _prompts_fixture
from turn_harness import (
    APPROVED,
    Do,
    SlotSpec,
    TurnContext,
    TurnRecord,
    TurnScript,
    Wait,
    run_turn,
)

from kiro_crew.acp.types import (
    EVENT_COMPLETE,
    EVENT_PERMISSION_REQUEST,
    EVENT_TEXT_CHUNK,
    STOP_REASON_END_TURN,
    AcpEvent,
)
from kiro_crew.computer_use import desktop_agent
from kiro_crew.computer_use.desktop_agent import hold as hold_mod
from kiro_crew.computer_use.desktop_agent import identity
from kiro_crew.computer_use.desktop_agent.hold import REASON_PERSON, Hold

prompts = _prompts_fixture

DESKTOP = "dashboard:desk-1"
OTHER_DESKTOP = "dashboard:desk-2"
SUB_AGENT = "subagent:abc"
CHAT = "dashboard:chat-1"

_PROMPT = AcpEvent(
    kind=EVENT_PERMISSION_REQUEST, request_id="req-1", title="fs_write", tool_kind="edit"
)
_AFTER = AcpEvent(kind=EVENT_TEXT_CHUNK, text="after the answer")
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


def _lookups(origins: dict[str, str], parents: dict[str, str] | None = None) -> None:
    identity.install_lookups(
        slot_origin=lambda key: origins.get(key, ""),
        parent_of=lambda key: (parents or {}).get(key, ""),
    )


def _declined(session_key: str) -> bool:
    # Read off the package at call time, so a tree without it fails here and not at
    # collection.
    return desktop_agent.approval_declined(session_key)


def _declined_as_ended(session_key: str) -> bool:
    return desktop_agent.approval_declined_as_ended(session_key)


# ── the decision ──


def test_a_session_that_is_not_a_desktop_session_is_never_declined(held: Hold) -> None:
    _lookups({DESKTOP: "desktop_agent"})
    held.start_run(DESKTOP)
    held.stop(REASON_PERSON)
    assert _declined(CHAT) is False


def test_the_running_runs_own_desktop_chat_is_asked(held: Hold) -> None:
    _lookups({DESKTOP: "desktop_agent"})
    held.start_run(DESKTOP)
    assert _declined(DESKTOP) is False


def test_a_paused_runs_own_desktop_chat_is_still_asked(held: Hold) -> None:
    # The person can Resume and answer: a pause is theirs to end.
    _lookups({DESKTOP: "desktop_agent"})
    held.start_run(DESKTOP)
    held.pause(REASON_PERSON)
    assert _declined(DESKTOP) is False


def test_a_sub_agent_of_the_running_desktop_chat_is_asked(held: Hold) -> None:
    _lookups({DESKTOP: "desktop_agent"}, {SUB_AGENT: DESKTOP})
    held.start_run(DESKTOP)
    assert _declined(SUB_AGENT) is False


def test_a_stopped_run_declines_its_desktop_chat_and_its_sub_agents(held: Hold) -> None:
    _lookups({DESKTOP: "desktop_agent"}, {SUB_AGENT: DESKTOP})
    held.start_run(DESKTOP)
    held.stop(REASON_PERSON)
    assert _declined(DESKTOP) is True
    assert _declined(SUB_AGENT) is True


def test_a_run_that_ended_declines_its_desktop_chat(held: Hold) -> None:
    _lookups({DESKTOP: "desktop_agent"})
    held.start_run(DESKTOP)
    held.turn_ended(DESKTOP)
    assert _declined(DESKTOP) is True


def test_a_desktop_chat_with_no_run_is_declined(held: Hold) -> None:
    _lookups({DESKTOP: "desktop_agent"})
    assert _declined(DESKTOP) is True


def test_a_desktop_chat_is_declined_while_another_desktop_chats_run_is_running(
    held: Hold,
) -> None:
    _lookups({DESKTOP: "desktop_agent", OTHER_DESKTOP: "desktop_agent"})
    held.start_run(OTHER_DESKTOP)
    assert _declined(DESKTOP) is True
    assert _declined(OTHER_DESKTOP) is False


def test_a_desktop_chat_whose_run_is_set_aside_at_its_card_is_asked(held: Hold) -> None:
    """What the person allows there late may still be done, also while the other one works."""
    _lookups({DESKTOP: "desktop_agent", OTHER_DESKTOP: "desktop_agent"}, {SUB_AGENT: DESKTOP})
    _set_aside(held, DESKTOP)
    assert [_declined(key) for key in (DESKTOP, SUB_AGENT, OTHER_DESKTOP)] == [False] * 3
    held.turn_ended(DESKTOP)
    assert [_declined(key) for key in (DESKTOP, SUB_AGENT, OTHER_DESKTOP)] == [True, True, False]


def _set_aside(held: Hold, key: str) -> None:
    """*key*'s run waits at an open card, and a routine in OTHER_DESKTOP goes before it."""
    if not held.snapshot().turn_open:
        held.start_run(key)
    waits = held.turn_left_helpers(held.snapshot().run_id)
    assert held.start_run(OTHER_DESKTOP, past=waits.run_id).session_key == OTHER_DESKTOP


def test_a_hold_that_cannot_be_read_declines_a_desktop_chat(
    held: Hold, monkeypatch: pytest.MonkeyPatch
) -> None:
    _lookups({DESKTOP: "desktop_agent"})
    held.start_run(DESKTOP)
    calls = {"n": 0}
    real = held.snapshot

    def snapshot() -> Any:
        # The identity walk reads the hold first; the decision's own read is the
        # one that fails.
        calls["n"] += 1
        if calls["n"] > 1:
            raise RuntimeError("unreadable")
        return real()

    monkeypatch.setattr(held, "snapshot", snapshot)
    assert _declined(DESKTOP) is True


# ── why it is declined ──


def test_a_request_that_is_asked_is_not_declined_as_ended(held: Hold) -> None:
    _lookups({DESKTOP: "desktop_agent"})
    held.start_run(DESKTOP)
    assert _declined_as_ended(DESKTOP) is False
    assert _declined_as_ended(CHAT) is False


def test_a_stop_for_this_chat_declines_as_that_stop_and_not_as_ended(held: Hold) -> None:
    _lookups({DESKTOP: "desktop_agent"}, {SUB_AGENT: DESKTOP})
    held.start_run(DESKTOP)
    held.stop(REASON_PERSON)
    assert _declined_as_ended(DESKTOP) is False
    assert _declined_as_ended(SUB_AGENT) is False


def test_computer_use_turned_off_declines_as_that_stop_and_not_as_ended(held: Hold) -> None:
    _lookups({DESKTOP: "desktop_agent"})
    held.start_run(DESKTOP)
    held.computer_use_off()
    assert _declined_as_ended(DESKTOP) is False


def test_a_run_that_ended_declines_its_chat_and_sub_agents_as_ended(held: Hold) -> None:
    _lookups({DESKTOP: "desktop_agent"}, {SUB_AGENT: DESKTOP})
    held.start_run(DESKTOP)
    held.turn_ended(DESKTOP)
    assert _declined_as_ended(DESKTOP) is True
    assert _declined_as_ended(SUB_AGENT) is True


def test_no_run_or_another_chats_run_declines_as_ended(held: Hold) -> None:
    _lookups({DESKTOP: "desktop_agent", OTHER_DESKTOP: "desktop_agent"})
    assert _declined_as_ended(DESKTOP) is True
    held.start_run(OTHER_DESKTOP)
    held.stop(REASON_PERSON)
    # Stopped, but for the other chat: this chat's own request had ended.
    assert _declined_as_ended(DESKTOP) is True


def test_a_hold_that_cannot_be_read_declines_as_ended(
    held: Hold, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Nobody's refusal can be shown, so the decline is the host's.
    _lookups({DESKTOP: "desktop_agent"})
    held.start_run(DESKTOP)
    held.stop(REASON_PERSON)

    def snapshot() -> Any:
        raise RuntimeError("unreadable")

    monkeypatch.setattr(held, "snapshot", snapshot)
    assert _declined_as_ended(DESKTOP) is True


# ── through a real turn ──


def _desktop_slot(ctx: TurnContext, *, stopped: bool) -> str:
    """Make *ctx*'s slot the desktop chat, its run started (and stopped)."""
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
    key = effective_session_key(ctx.slot)
    hold = hold_mod.get_hold()
    hold.start_run(key)
    if stopped:
        hold.stop(REASON_PERSON)
    return key


def _rejected_at(record: TurnRecord) -> list[float]:
    return [call.at for call in record.calls("reject_tool") if call.args == ("req-1",)]


@pytest.mark.asyncio
async def test_a_desktop_request_after_the_stop_is_declined_at_once(held: Hold) -> None:
    record = await run_turn(
        TurnScript(
            events=[_PROMPT, _AFTER, _DONE],
            setup=lambda ctx: _desktop_slot(ctx, stopped=True),
        ),
        slot=SlotSpec(key="desk-1"),
    )
    # Declined the moment it arrived, not after the approval window.
    assert _rejected_at(record) == [0.0]
    # Born declined, so the card arrives settled and plays no prompt sound.
    [card] = record.approval_cards
    assert card["meta"]["resolved"] == "rejected"
    # The host declined it, as a stop does, with no cause and no timeout card.
    [decision] = record.approval_decisions
    assert decision["decision"] == "rejected"
    assert decision["by"] == "host"
    assert decision["cause"] == ""
    assert record.calls("steer") == []
    assert record.rows("error") == []
    assert record.stop_reason == STOP_REASON_END_TURN


@pytest.mark.asyncio
async def test_a_desktop_request_after_its_run_ended_is_declined_as_nobodys_refusal(
    held: Hold,
) -> None:
    def setup(ctx: TurnContext) -> None:
        hold_mod.get_hold().turn_ended(_desktop_slot(ctx, stopped=False))

    record = await run_turn(
        TurnScript(events=[_PROMPT, _AFTER, _DONE], setup=setup),
        slot=SlotSpec(key="desk-1"),
    )
    assert _rejected_at(record) == [0.0]
    [decision] = record.approval_decisions
    assert decision["decision"] == "rejected"
    assert decision["by"] == "host"
    # The recorded cause (``deny_notice.DENY_CAUSE_DESKTOP_RUN_ENDED``).
    assert decision["cause"] == "desktop_run_ended"
    # The model reads that the request had ended, before the reject that says
    # "User denied" goes out.
    [steer] = record.calls("steer")
    assert "NOT a user action" in steer.args[0]
    assert "desktop request it belongs to had already ended" in steer.args[0]
    names = [call.name for call in record.provider_calls]
    assert names.index("steer") < names.index("reject_tool")
    [declined] = [row for row in record.window if row.get("role") == "tool"]
    assert "(declined: the desktop request had already ended)" in declined["content"]
    assert record.rows("error") == []


@pytest.mark.asyncio
async def test_a_desktop_request_the_stop_overtook_on_its_way_to_the_row_is_declined(
    held: Hold, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.dashboard import chat_handlers, chat_runner

    turn_state: dict[str, Any] = {}

    async def stop_lands(_turn: Any, slot: Any) -> bool:
        # The person's Stop, landing on this await: the run stops and the pending
        # prompts are rejected, before this request has its own.
        hold_mod.get_hold().stop(REASON_PERSON)
        chat_handlers._unblock_pending_waits(turn_state["state"], slot)
        return True

    monkeypatch.setattr(chat_runner, "slack_approval_withheld", stop_lands)

    def setup(ctx: TurnContext) -> None:
        from unittest.mock import AsyncMock

        turn_state["state"] = ctx.state
        _desktop_slot(ctx, stopped=False)
        # A linked thread is what makes the runner await before the row.
        ctx.state.slack_client = AsyncMock()
        ctx.slot._slack_linked = True
        ctx.slot._slack_channel = "C1"
        ctx.slot._slack_thread_ts = "1700000000.000100"

    record = await run_turn(
        TurnScript(events=[_PROMPT, _AFTER, _DONE], setup=setup),
        slot=SlotSpec(key="desk-1"),
    )
    assert _rejected_at(record) == [0.0]
    [decision] = record.approval_decisions
    assert decision["decision"] == "rejected"
    assert decision["by"] == "host"
    assert record.rows("error") == []


@pytest.mark.asyncio
async def test_a_running_desktop_runs_request_is_asked_and_answered(held: Hold) -> None:
    record = await run_turn(
        TurnScript(
            events=[_PROMPT, _AFTER, _DONE],
            answers={"req-1": APPROVED},
            setup=lambda ctx: _desktop_slot(ctx, stopped=False),
        ),
        slot=SlotSpec(key="desk-1"),
    )
    [card] = record.approval_cards
    assert "resolved" not in card["meta"]
    [decision] = record.approval_decisions
    assert decision["decision"] == "approved"
    assert decision["by"] == ""
    assert _rejected_at(record) == []


@pytest.mark.asyncio
async def test_another_chats_request_is_asked_while_a_desktop_run_is_stopped(
    held: Hold,
) -> None:
    def setup(_ctx: TurnContext) -> None:
        _lookups({DESKTOP: "desktop_agent"})
        held.start_run(DESKTOP)
        held.stop(REASON_PERSON)

    record = await run_turn(
        TurnScript(events=[_PROMPT, _AFTER, _DONE], answers={"req-1": APPROVED}, setup=setup),
        slot=SlotSpec(key="chat-1"),
    )
    [decision] = record.approval_decisions
    assert decision["decision"] == "approved"
    assert decision["by"] == ""


@pytest.mark.asyncio
@pytest.mark.parametrize("other", ["works", "is over", "waits at a card"])
async def test_a_late_yes_is_done_after_a_routine_went_before_the_card(
    held: Hold, monkeypatch: pytest.MonkeyPatch, prompts: list[tuple[str, str]], other: str
) -> None:
    from test_deferred_approvals import _answered, _ask, _click, _click_later, _own_turn

    from kiro_crew.dashboard import desktop_run_end
    from kiro_crew.dashboard.chat_utils_slots import effective_session_key
    from kiro_crew.dashboard.handlers.computer_use_desktop_agent import DesktopAgent
    from kiro_crew.dashboard.state import SlotOrigin
    from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

    # The turn that hears the yes starts with it. *prompts* only records it, and the script
    # starts it later, so the watch must not take the time between them for the run's end.
    monkeypatch.setattr(desktop_run_end, "WATCH_SECS", FALLBACK_TIMEOUT_SECS)
    seen: list[Any] = []
    went: list[bool] = []

    def goes_before(ctx: TurnContext) -> None:
        assert held.snapshot().helpers and held.snapshot().session_key == DESKTOP
        _set_aside(held, DESKTOP)
        if other == "is over":
            held.turn_ended(OTHER_DESKTOP)
        elif other == "waits at a card":
            card = ctx.state.get_or_create_slot("desk-2", origin=SlotOrigin.DESKTOP_AGENT)
            assert effective_session_key(card) == OTHER_DESKTOP
            card._deferred_approvals["r"] = Mock(future=Mock(done=lambda: False))
            held.turn_left_helpers(held.snapshot().run_id)
        went.append(True)

    def setup(ctx: TurnContext) -> None:
        ctx.state._desktop_agent = DesktopAgent(ctx.state, is_macos=lambda: True, hold=held)
        ctx.state.subagents = None
        _desktop_slot(ctx, stopped=False)

    record = await run_turn(
        _own_turn(
            events=[
                _ask(),
                _click_later(20, Do(goes_before)),
                _click_later(30, _click()),
                _AFTER,
                _DONE,
            ],
            setup=setup,
            then=_own_turn(
                events=[
                    Do(lambda _ctx: seen.append(held.snapshot())),
                    _ask("req-9"),
                    _AFTER,
                    _DONE,
                ],
                user_row=False,
            ),
        ),
        slot=SlotSpec(key="desk-1"),
    )
    assert went and len(prompts) == 1 and record.then is not None
    # The yes is done, with no second card, whoever has the screen meanwhile.
    assert [request for request, _ in _answered(record.then, "approve_tool")] == ["req-9"]
    [run] = seen
    assert run.session_key == (OTHER_DESKTOP if other == "works" else DESKTOP)
    assert held.is_aside(OTHER_DESKTOP) is (other == "waits at a card")


@pytest.mark.asyncio
@pytest.mark.parametrize("turned_off", [False, True])
async def test_a_kept_yes_is_not_used_once_computer_use_was_turned_off(
    held: Hold, prompts: list[tuple[str, str]], turned_off: bool
) -> None:
    """The person turns it off while the grant that gave the yes is read for its use."""
    from test_crew_api_owner_remote import CREDENTIAL
    from test_deferred_approvals import _answered, _ask, _click

    from kiro_crew.dashboard import crew_api_owner_remote, deferred_approvals

    def works_now(_grant_id: str) -> bool:
        if turned_off:
            held.computer_use_off()
        return True

    grants = Mock(spec=["works_now", "stopped_in_memory", "_clock"])
    grants.works_now.side_effect = works_now
    grants.stopped_in_memory.return_value = False
    grants._clock.side_effect = lambda: CREDENTIAL.expires_at - 60

    def held_to(ctx: TurnContext) -> None:
        deferred_approvals.yes_holds_while(
            ctx.slot._approval_futures["req-1"],
            crew_api_owner_remote.yes_holds(CREDENTIAL, grants),
        )

    def setup(ctx: TurnContext) -> None:
        _desktop_slot(ctx, stopped=False)
        ctx.slot._acp_client = ctx.provider

    record = await run_turn(
        TurnScript(
            events=[
                _ask(),
                _AFTER,
                Wait(60),
                Do(held_to),
                _click(),
                Wait(1),
                _ask("req-2"),
                _DONE,
            ],
            setup=setup,
            user_row=False,
            run_kwargs={"_directive_user_origin": True, "_directive_owner_origin": True},
        ),
        slot=SlotSpec(key="desk-1"),
    )
    # A yes left unused is told in a turn of its own, which would read the grant again: that
    # turn is recorded in *prompts* and not run, so the one read here is this turn's.
    assert len(prompts) == int(turned_off)
    grants.works_now.assert_called_once()
    approved = [request_id for request_id, _at in _answered(record, "approve_tool")]
    rejected = [request_id for request_id, _at in _answered(record, "reject_tool")]
    assert approved == ([] if turned_off else ["req-2"])
    assert ("req-2" in rejected) is turned_off
