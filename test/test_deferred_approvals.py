"""An approval card its turn does not wait out.

The turn goes on after ``APPROVAL_FOREGROUND_SECS``, the card stays answerable, and a late
answer reaches the agent and the same call made again, once.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import os
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
import remove_slot_for_history_key_helpers as remove_slot_helpers
from aiohttp.test_utils import TestClient, TestServer
from aws_vend_fakes import (  # noqa: F401 - fixtures
    ACCOUNT,
    ROLE,
    event_from_wire,
    fake_aws_fixture,
    temp_data_home_fixture,
)
from chat_test_helpers import _make_app, _make_state
from test_deny_session_override import _CHMOD_777, _no_pins, _scripted_gate
from turn_harness import (
    APPROVED,
    Do,
    ScriptedProvider,
    SlotSpec,
    TurnContext,
    TurnRecord,
    TurnScript,
    Wait,
    run_turn,
)

from kiro_crew import name_grant, platform_compat
from kiro_crew.acp.types import (
    EVENT_COMPLETE,
    EVENT_PERMISSION_REQUEST,
    EVENT_TEXT_CHUNK,
    STOP_REASON_END_TURN,
    AcpEvent,
)
from kiro_crew.agent_sdk.backends import ACP_BACKEND_CLAUDE, ACP_BACKEND_KAS
from kiro_crew.agent_sdk.capabilities import capabilities_for
from kiro_crew.dashboard import (
    approval_opener,
    chat_handlers,
    chat_regenerate,
    chat_rewind,
    chat_runner,
    chat_tool_data,
    deferred_approvals,
    gateway_wake,
    session_approvals,
    slot_retention,
    stop_report_hold,
    terminal_run_wake,
)
from kiro_crew.dashboard.chat_delivery import EXPANSIONS_OFF_META_KEY
from kiro_crew.dashboard.chat_utils_injected_rows import APPROVAL_ANSWERED_PROMPT_KIND
from kiro_crew.dashboard.deny_override import DENY_OVERRIDE_ONCE, DENY_OVERRIDE_SESSION
from kiro_crew.dashboard.state import (
    APPROVAL_ANSWERED_RECOVERY_PREFIX,
    _ChatSlot,
    _mark_permission_resolved,
)
from kiro_crew.deny_notice import DENY_CAUSE_APPROVAL_DEFERRED
from kiro_crew.hooks import HookManager, HooksConfig
from kiro_crew.testing.clock import ManualClock

_AFTER = AcpEvent(kind=EVENT_TEXT_CHUNK, text="on with the rest")
_DONE = AcpEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_END_TURN)
_WAIT = deferred_approvals.APPROVAL_FOREGROUND_SECS


def _own_turn(events: list[Any], **script: Any) -> TurnScript:
    """A turn the chat's owner started: the kind whose card may outlive it."""
    return TurnScript(events=events, run_kwargs={"_directive_owner_origin": True}, **script)


def _ask(
    request_id: str = "req-1",
    command: str = "make deploy",
    *,
    tool: str = "shell",
    call_id: str = "",
    **words: Any,
) -> AcpEvent:
    return AcpEvent(
        kind=EVENT_PERMISSION_REQUEST,
        request_id=request_id,
        tool_call_id=call_id,
        title=command,
        tool_kind="execute",
        tool_name=tool,
        is_shell=True,
        tool_input=command,
        raw_tool_params={"command": command, **words},
        raw_params_trusted=True,
        child_calls_marked=True,
    )


def _mcp_ask(**arguments: Any) -> AcpEvent:
    return AcpEvent(
        kind=EVENT_PERMISSION_REQUEST,
        request_id="r",
        title="send",
        tool_name="send",
        mcp_server_name="kirocrew-core",
        tool_input=json.dumps(arguments, indent=2),
        raw_tool_params=arguments,
        raw_params_trusted=True,
        child_calls_marked=True,
    )


def _click(request_id: str = "req-1", approved: bool = True, reason: str = "") -> Do:
    """A person's click on *request_id*'s card, by the resolver every surface uses."""

    def click(ctx: TurnContext) -> None:
        future = ctx.slot._approval_futures[request_id]
        if reason:
            ctx.slot.set_rejection_reason(request_id, future, reason)
        ctx.state.resolve_slot_approval(ctx.slot, request_id, approved, expected_future=future)

    return Do(click)


def _click_later(secs: float, step: Do) -> Do:
    return Do(
        lambda ctx: asyncio.get_running_loop().call_later(secs, lambda: step.action(ctx)) and None
    )


def _deadline_clock(monkeypatch: pytest.MonkeyPatch, **start: float) -> ManualClock:
    """Drive the clock that counts a host's sleep, and no other: an awake-only one stays put."""
    clock = ManualClock(**start)
    monkeypatch.setattr(platform_compat, "deadline_now", clock.monotonic)
    return clock


def _answered(record: TurnRecord, name: str) -> list[tuple[Any, float]]:
    return [(call.args[0], call.at) for call in record.calls(name)]


def _cards(slot: Any) -> list[dict[str, Any]]:
    return [json.loads(row["cls"]) for row in slot.messages if row["role"] == "permission"]


@pytest.fixture
def prompts(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str]]:
    """The gateway prompts a chat was handed: ``(kind, text)``."""
    sent: list[tuple[str, str]] = []

    def record(
        self: Any,
        text: str,
        run: Callable[..., Any],
        state: Any,
        *,
        extra_meta: dict[str, Any],
        author: dict[str, Any] | None,
        gateway_prompt_kind: str = "",
    ) -> None:
        # No mark of whose turn it is: the chat's own has none.
        assert (extra_meta, author) == ({EXPANSIONS_OFF_META_KEY: True}, None)
        sent.append((gateway_prompt_kind, text))

    monkeypatch.setattr(_ChatSlot, "enqueue_or_run_prompt", record)
    return sent


@pytest.mark.asyncio
async def test_the_turn_goes_on_and_the_card_stays_open(prompts: list) -> None:
    seen: list[Any] = []
    look = Do(
        lambda ctx: seen.append(
            (_cards(ctx.slot), dict(ctx.slot._approval_futures), ctx.slot.to_dict())
        )
    )
    record = await run_turn(_own_turn(events=[_ask(), _AFTER, look, _DONE]))

    assert _answered(record, "reject_tool") == [("req-1", _WAIT)]
    [(cards, futures, chat)] = seen
    shown = chat["pending_approval_info"]["card"]
    named = {**cards[0], "approval_id": "req-1"}
    del named["request_id"]
    assert shown == named, "a page that does not hold the row draws the same card"
    assert [(card.get("resolved"), card["outlives_turn"]) for card in cards] == [(None, "1")]
    assert not record.rows("error"), "nothing expired, so no expiry card"
    assert [row["content"] for row in record.rows("tool")] == [
        "Refused: make deploy (waiting for approval)"
    ]
    [notice] = [call.args[0] for call in record.calls("steer")]
    assert "approval card is still open" in notice
    assert record.stop_reason == STOP_REASON_END_TURN
    assert list(futures) == ["req-1"]


@pytest.mark.asyncio
async def test_a_yes_during_the_turn_lets_the_same_call_run_once(prompts: list) -> None:
    record = await run_turn(
        _own_turn(
            events=[
                Do(lambda ctx: setattr(ctx.slot, "_acp_client", ctx.provider)),
                _ask(description="ship it"),
                Wait(60),
                _click(),
                Wait(1),
                _ask("req-2", description="ship it now"),
                Wait(1),
                _ask("req-3"),
                _DONE,
            ]
        )
    )
    told = [
        call.args[0]
        for call in record.calls("steer")
        if APPROVAL_ANSWERED_RECOVERY_PREFIX in call.args[0]
    ]
    assert len(told) == 1 and "make deploy" in told[0]
    assert [request for request, _ in _answered(record, "approve_tool")] == ["req-2"]
    # One answer, one run: the third identical call asks again.
    assert [request for request, _ in _answered(record, "reject_tool")] == ["req-1", "req-3"]
    assert prompts == []


@pytest.mark.asyncio
async def test_a_yes_after_the_turn_starts_one_that_can_use_it(prompts: list) -> None:
    record = await run_turn(
        _own_turn(
            events=[_ask(), _click_later(20, _click()), _DONE],
            then=_own_turn(events=[_ask("req-9"), _DONE], user_row=False),
        )
    )
    [(kind, text)] = prompts
    assert kind == APPROVAL_ANSWERED_PROMPT_KIND
    assert text.startswith(APPROVAL_ANSWERED_RECOVERY_PREFIX) and "make deploy" in text
    assert record.then is not None
    assert [request for request, _ in _answered(record.then, "approve_tool")] == ["req-9"]


def _flagged(request_id: str = "req-1") -> AcpEvent:
    """The call as Kiro Agent sends it on a turn that Approve for me judges."""
    return dataclasses.replace(_ask(request_id), kas_flagged="Kiro flagged this: it deploys.")


def _asked(slot: Any) -> list[tuple[str, str, bool]]:
    """Each card: its request, how it ended, and whether it said that the call is flagged."""
    return [
        (card["request_id"], card.get("resolved", ""), card.get("safety_flagged") == "1")
        for card in _cards(slot)
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("again", [_ask, _flagged], ids=["unflagged there", "flagged again"])
async def test_a_late_yes_to_a_flagged_call_runs_it_once_in_the_turn_it_starts(
    prompts: list, again: Callable[[str], AcpEvent]
) -> None:
    """That turn is not the owner's own, so the engine sends the same call unflagged there."""
    slots: list[Any] = []
    record = await run_turn(
        _own_turn(
            events=[_flagged(), Do(lambda ctx: slots.append(ctx.slot)), _click(), _DONE],
            then=_own_turn(
                events=[again("req-2"), _flagged("req-3"), Wait(1), _DONE], user_row=False
            ),
        )
    )
    assert [kind for kind, _ in prompts] == [APPROVAL_ANSWERED_PROMPT_KIND]
    assert record.then is not None
    assert [request for request, _ in _answered(record.then, "approve_tool")] == ["req-2"]
    # The yes is used up: made once more, the call asks once more.
    assert [request for request, _ in _answered(record.then, "reject_tool")] == ["req-3"]
    first, second, third = _asked(slots[0])
    assert first == ("req-1", "approved", True)
    assert second == ("req-2", "approved", again is _flagged)
    assert third[0] == "req-3" and third[2] and slots[0]._late_answers == {}


@pytest.mark.asyncio
async def test_an_open_flagged_card_is_the_one_card_of_the_call(prompts: list) -> None:
    slots: list[Any] = []
    look = Do(lambda ctx: slots.append(ctx.slot))
    record = await run_turn(_own_turn(events=[_flagged(), _ask("req-2"), look, _DONE]))
    assert [request for request, _ in _answered(record, "reject_tool")] == ["req-1", "req-2"]
    assert [request for request, _, _ in _asked(slots[0])] == ["req-1"]


@pytest.mark.asyncio
@pytest.mark.parametrize("card_open", [True, False])
async def test_no_rule_answers_a_call_whose_flagged_card_waits(
    prompts: list, card_open: bool
) -> None:
    """The person's own auto-approve list lets the same call through when it comes unflagged."""
    slots: list[Any] = []

    def own_list(ctx: TurnContext) -> None:
        slots.append(ctx.slot)
        hooks = HookManager(HooksConfig(auto_approve_tools=["notes_send"]))
        ctx.state.context_builder = SimpleNamespace(hooks=hooks)

    def note(call: AcpEvent) -> AcpEvent:
        kind = {"title": "notes_send", "tool_name": "notes_send", "tool_kind": "other"}
        return dataclasses.replace(call, is_shell=False, **kind)

    first = [note(_flagged())] if card_open else []
    record = await run_turn(_own_turn(events=[Do(own_list), *first, note(_ask("req-2")), _DONE]))
    ran = [request for request, _ in _answered(record, "approve_tool")]
    assert ran == ([] if card_open else ["req-2"])
    assert [request for request, _, _ in _asked(slots[0])] == (["req-1"] if card_open else [])


@pytest.mark.asyncio
@pytest.mark.parametrize("card_open", [True, False])
async def test_approve_for_me_passes_no_rule_whose_flagged_card_waits(
    prompts: list, monkeypatch: pytest.MonkeyPatch, card_open: bool
) -> None:
    """It passes a deny rule that stops at Normal, but not while the card on that rule, of
    this same call, is open and says that the call is flagged."""
    _no_pins(monkeypatch)
    monkeypatch.setattr("kiro_crew.dashboard.deny_override._overlay_patterns", lambda: set())
    monkeypatch.setattr("kiro_crew.security.deny_scope.rule_stop", lambda _key: "normal")
    mode = ["normal"]
    monkeypatch.setattr("kiro_crew.dashboard.grant_answers.deny_rule_mode", lambda *_: mode[0])
    slots: list[Any] = []

    def start(ctx: TurnContext) -> None:
        ctx.state.context_builder = _scripted_gate([_CHMOD_777])
        slots.append(ctx.slot)

    first = dataclasses.replace(_ask("req-1", "chmod 777 a"), kas_flagged="It opens a file.")
    record = await run_turn(
        _own_turn(
            setup=start,
            provider=_WaiverProvider,
            events=[
                *([first] if card_open else []),
                Do(lambda _ctx: mode.__setitem__(0, "approve_for_me")),
                _ask("req-2", "chmod 777 a"),
                _DONE,
            ],
        )
    )
    ran = [request for request, _ in _answered(record, "approve_tool")]
    assert ran == ([] if card_open else ["req-2"])
    assert [request for request, _, _ in _asked(slots[0])] == (["req-1"] if card_open else [])


@pytest.mark.asyncio
@pytest.mark.parametrize(("first", "second"), [(True, False), (True, True), (False, True)])
async def test_a_call_keeps_one_open_card_when_its_deny_rule_is_turned_off(
    prompts: list, monkeypatch: pytest.MonkeyPatch, first: bool, second: bool
) -> None:
    """The card on the rule is still that call's: an open flagged one answers it, and a
    flagged call takes the place of one that said nothing."""
    _no_pins(monkeypatch)
    monkeypatch.setattr("kiro_crew.dashboard.deny_override._overlay_patterns", lambda: set())
    seen: list[Any] = []

    def ask(request_id: str, flag: bool) -> AcpEvent:
        note = "It opens a file." if flag else ""
        return dataclasses.replace(_ask(request_id, "chmod 777 a"), kas_flagged=note)

    def rules(*keys: str) -> Do:
        return Do(lambda ctx: setattr(ctx.state, "context_builder", _scripted_gate([*keys])))

    await run_turn(
        _own_turn(
            provider=_WaiverProvider,
            events=[
                rules(_CHMOD_777),
                ask("req-1", first),
                rules(),
                ask("req-2", second),
                Do(lambda ctx: seen.append(_asked(ctx.slot))),
                _DONE,
            ],
        )
    )
    replaced = [("req-1", "stale", False), ("req-2", "", True)]
    assert seen == [[("req-1", "", True)] if first else replaced]


@pytest.mark.asyncio
@pytest.mark.parametrize("flag", ["", "It opens a file."])
async def test_a_no_on_a_flagged_card_leaves_no_yes_given_on_a_deny_rule(
    prompts: list, monkeypatch: pytest.MonkeyPatch, flag: str
) -> None:
    """The rule was off while the call came flagged, and is on again."""
    _no_pins(monkeypatch)
    monkeypatch.setattr("kiro_crew.dashboard.deny_override._overlay_patterns", lambda: set())
    seen: list[Any] = []

    def rules(*keys: str) -> Do:
        return Do(lambda ctx: setattr(ctx.state, "context_builder", _scripted_gate([*keys])))

    def allow(ctx: TurnContext) -> None:
        _mark_permission_resolved(ctx.slot.messages, "req-1", "approved")
        ctx.slot._approval_futures["req-1"].set_result(DENY_OVERRIDE_ONCE)

    def kept(ctx: TurnContext) -> None:
        seen.append([answer.allowed for answer in ctx.slot._late_answers.values()])

    call = _ask("req-1", "chmod 777 a")
    record = await run_turn(
        _own_turn(
            provider=_WaiverProvider,
            events=[
                rules(_CHMOD_777),
                dataclasses.replace(call, kas_flagged=flag),
                Do(allow),
                Wait(1),
                Do(kept),
                rules(),
                _click_later(5, _click("req-2", approved=False)),
                dataclasses.replace(call, request_id="req-2", kas_flagged="It opens a file."),
                Wait(6),
                _AFTER,
                rules(_CHMOD_777),
                dataclasses.replace(call, request_id="req-3"),
                _DONE,
            ],
        )
    )
    assert seen == [[True]] and not record.calls("approve_tool")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("action", "flagged", "status"),
    [
        ("trust_reads", {"safety_flagged": "1"}, 400),
        ("trust_reads", {}, 200),
        ("approved_trust_reads", {}, 400),
    ],
    ids=["flagged", "not flagged", "the route's own name for it"],
)
async def test_a_flagged_card_takes_no_reads(
    tmp_path: Any, action: str, flagged: dict, status: int
) -> None:
    """It offers none; one from a client that sends it anyway changes no mode."""
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("src")
    row = slot.append("permission", "make deploy", json.dumps({"request_id": "req-1", **flagged}))
    future = asyncio.get_running_loop().create_future()
    slot.register_approval("req-1", future, row)
    async with TestClient(TestServer(_make_app(state))) as client:
        body = {"action": action, "request_id": "req-1"}
        answer = await client.post("/api/chat/slots/src/approve", json=body)
        assert answer.status == status, await answer.text()
    assert future.done() is (status == 200)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("yes_before", "allowed"),
    [(True, False), (False, False), (False, True)],
    ids=["yes kept, then a no", "card open, then a no", "card open, then a yes"],
)
async def test_a_card_that_said_nothing_of_a_flag_answers_no_flagged_call(
    prompts: list, yes_before: bool, allowed: bool
) -> None:
    """The flagged call asks for itself, on a card that takes the place of the earlier one."""
    slots: list[Any] = []
    record = await run_turn(
        _own_turn(
            events=[
                Do(lambda ctx: slots.append(ctx.slot)),
                _ask(),
                _AFTER,
                *([_click(), Wait(1)] if yes_before else []),
                _click_later(5, _click("req-2", approved=allowed)),
                _flagged("req-2"),
                Wait(6),
                _AFTER,
                _ask("req-3"),
                _DONE,
            ]
        )
    )
    first, second, third = _asked(slots[0])
    assert first == ("req-1", "approved" if yes_before else "stale", False)
    assert second == ("req-2", "approved" if allowed else "rejected", True)
    # The last word counts: a no leaves nothing of the earlier card, a yes runs the call once.
    ran = [request for request, _ in _answered(record, "approve_tool")]
    assert third[0] == "req-3" and ran == (["req-3"] if allowed else [])


@pytest.mark.asyncio
async def test_work_waits_on_the_card_until_the_agent_is_told_the_answer(
    prompts: list, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The desktop run ends with its work: no moment between the card and the turn its answer
    starts may look like the end of it, and a yes the agent has not used is no work."""
    seen: list[tuple[str, bool]] = []
    slots: list[Any] = []

    def look(name: str) -> Do:
        def note(ctx: TurnContext) -> None:
            slots[:] = [ctx.slot]
            seen.append((name, deferred_approvals.work_waits_on_card(ctx.slot)))

        return Do(note)

    enqueue = _ChatSlot.enqueue_or_run_prompt

    def told(self: Any, *args: Any, **kwargs: Any) -> None:
        seen.append(("told", deferred_approvals.work_waits_on_card(self)))
        enqueue(self, *args, **kwargs)

    monkeypatch.setattr(_ChatSlot, "enqueue_or_run_prompt", told)
    await run_turn(
        _own_turn(events=[look("asked"), _ask(), look("open"), _click(), look("answered"), _DONE])
    )
    assert seen == [("asked", False), ("open", True), ("answered", True), ("told", True)]
    assert len(prompts) == 1
    assert slots[0]._late_answers and not deferred_approvals.work_waits_on_card(slots[0])


@pytest.mark.asyncio
async def test_a_plain_no_after_the_turn_is_told_in_the_next_prompt(prompts: list) -> None:
    """The agent was told that the card is open: it hears that it is not."""
    held: list[TurnContext] = []
    await run_turn(
        _own_turn(
            events=[_ask(), Do(held.append), _click_later(20, _click(approved=False)), _DONE],
            then=_own_turn(events=[Wait(30), _DONE], user_row=False),
        )
    )
    [told] = held[0].slot._pending_subagent_failures or [""]
    assert told.startswith(APPROVAL_ANSWERED_RECOVERY_PREFIX)
    assert "The person rejected the call" in told and "make deploy" in told
    assert prompts == [], "no turn starts by itself"


@pytest.mark.asyncio
async def test_a_call_of_several_steps_holds_up_only_the_step_that_waits() -> None:
    record = await run_turn(_own_turn(events=[_ask(), _AFTER, _DONE]))
    [notice] = [call.args[0] for call in record.calls("steer")]
    assert "no part of it ran" in notice
    assert "do the others now, in calls of their own" in notice
    # Where every call asks, the agent cannot see which step the card is about.
    assert "it is the one that deletes something or cannot be undone" in notice
    # A split must not become a second card, or a way around the first one.
    assert "do not put the step that waits in any other call" in notice
    assert "do not look for another way to do it" in notice


def test_a_yes_does_not_repeat_the_steps_done_meanwhile() -> None:
    told = deferred_approvals.answer_text("make deploy", True)
    nothing, rest, exact = (
        told.index("If nothing it does is left to do, do not run it again."),
        told.index("make one call for only the steps that are left."),
        told.index("In every other case make the same call now, with exactly the same arguments"),
    )
    assert nothing < rest < exact, "the exact call is what is left when no other case fits"


def _channel_joins(slot: Any) -> None:
    """What a linked channel's message steered into the running turn leaves on the chat."""
    slot._turn_channel_narrowed = True


@pytest.mark.asyncio
async def test_a_turn_a_channel_joins_while_the_card_is_prepared_leaves_the_late_yes(
    prompts: list, monkeypatch: pytest.MonkeyPatch
) -> None:
    prepare = chat_tool_data.ask

    async def joined(turn: Any, event: AcpEvent) -> Any:
        if event.request_id == "req-2":
            _channel_joins(turn.slot)
        return await prepare(turn, event)

    monkeypatch.setattr(chat_tool_data, "ask", joined)
    seen: list[Any] = []
    look = Do(lambda ctx: seen.append((_cards(ctx.slot), len(ctx.slot._late_answers))))
    record = await run_turn(
        _own_turn(events=[_ask(), Wait(5), _click(), Wait(1), _ask("req-2"), look, _DONE])
    )
    assert _answered(record, "approve_tool") == []
    [(_, first_at), (second, second_at)] = _answered(record, "reject_tool")
    assert second == "req-2" and second_at - first_at >= 600
    [(cards, kept)] = seen
    assert kept == 1, "the owner's yes is not this turn's to use"
    assert [card.get("outlives_turn") for card in cards] == ["1", None]


@pytest.mark.asyncio
@pytest.mark.parametrize("answered", [True, False])
async def test_a_turn_a_channel_joins_during_the_wait_waits_the_window_out(
    prompts: list, answered: bool
) -> None:
    join = Do(lambda ctx: _channel_joins(ctx.slot))
    click = [_click_later(_WAIT + 60, _click())] if answered else []
    seen: list[Any] = []
    look = Do(lambda ctx: seen.append(dict(ctx.slot._deferred_approvals)))
    record = await run_turn(_own_turn(events=[_click_later(5, join), *click, _ask(), look, _DONE]))
    assert seen == [{}], "no card stays open past its wait"
    if answered:
        assert _answered(record, "approve_tool") == [("req-1", _WAIT + 60)]
    else:
        assert _answered(record, "approve_tool") == []
        [(_, at)] = _answered(record, "reject_tool")
        assert at >= 600


@pytest.mark.asyncio
@pytest.mark.skipif(platform_compat.IS_WINDOWS, reason="needs the POSIX execute bit")
@pytest.mark.parametrize("late", [True, False])
async def test_a_late_yes_records_no_program_file(
    prompts: list, tmp_path: Any, monkeypatch: pytest.MonkeyPatch, late: bool
) -> None:
    """The agent can replace the file while the card is open: nobody approved the new one."""
    program = tmp_path / "shipit"
    program.write_bytes(b"\x7fELF the one on the card")
    program.chmod(0o700)
    monkeypatch.setattr(name_grant, "_PINS", type(name_grant._PINS)())
    monkeypatch.setattr(name_grant, "_agent_search_path", lambda: str(tmp_path))
    monkeypatch.setattr(name_grant, "_agent_writable_roots", lambda: ())
    monkeypatch.setattr(name_grant, "_path_is_ambiguous", lambda: False)

    def ask(request_id: str) -> AcpEvent:
        event = _ask(request_id, "shipit now")
        event.shell_loads_no_profile = True
        return event

    replace = Do(lambda _ctx: program.write_bytes(b"\x7fELF another one") and None)
    if late:
        events = [ask("req-1"), replace, _click(), Wait(1), ask("req-2"), _DONE]
    else:
        events = [_click_later(5, _click()), ask("req-1"), _DONE]
    record = await run_turn(_own_turn(events=events))

    assert len(_answered(record, "approve_tool")) == 1
    refused = name_grant.name_grant_refusal("shipit later", shell_loads_no_profile=True)
    assert (refused is not None) is late


def _screen_ask(server: str, tool: str, raw: dict[str, Any], request_id: str = "req-1") -> AcpEvent:
    return dataclasses.replace(
        _mcp_ask(**raw), request_id=request_id, mcp_server_name=server, tool_name=tool
    )


_CLICK = {"op": "click", "args": {"ref": "e5"}}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("server", "tool", "raw"),
    [
        ("kirocrew-core", "browser", _CLICK),
        ("playwright-mcp", "browser_click", {"element": "Send", "ref": "e5"}),
    ],
)
async def test_a_click_on_a_page_waits_at_its_card_and_asks_again(
    prompts: list, server: str, tool: str, raw: dict[str, Any]
) -> None:
    """The agent cannot leave the page while its card is open, and no late yes is kept."""
    slots: list[Any] = []
    record = await run_turn(
        _own_turn(
            events=[
                Do(lambda ctx: slots.append(ctx.slot)),
                _screen_ask(server, tool, raw),
                _click_later(5, _click("req-2", approved=False)),
                _screen_ask(server, tool, raw, "req-2"),
                _DONE,
            ]
        )
    )
    assert _answered(record, "approve_tool") == []
    [(first, first_at), (second, _)] = _answered(record, "reject_tool")
    assert (first, second) == ("req-1", "req-2") and first_at >= 600
    cards = _cards(slots[0])
    assert len(cards) == 2 and not any("outlives_turn" in card for card in cards)


@pytest.mark.parametrize(
    ("server", "tool", "raw", "kept"),
    [
        ("kirocrew-core", "browser", _CLICK, False),
        ("kirocrew-core", "browser", {"op": "press_key", "args": {"key": "Enter"}}, False),
        ("kirocrew-core", "browser", {"op": "cdp", "args": {"method": "x"}}, False),
        ("kirocrew-core", "browser", {"op": "tabs", "args": {"action": "close"}}, False),
        ("kirocrew-core", "browser", {"args": "unreadable"}, False),
        ("", "mcp__kirocrew-core__browser", _CLICK, False),
        ("", "@kirocrew-core/browser", _CLICK, False),
        ("", "tool_call", {"tool_id": "kirocrew-core::browser", "arguments": _CLICK}, False),
        ("x", "y", {"server": "kirocrew-core", "tool": "browser", "arguments": _CLICK}, False),
        ("kirocrew-computer", "computer_click", {"x": 4, "y": 5}, False),
        ("", "tool_call", {"tool_id": "tool::kirocrew-computer::computer_click"}, False),
        ("playwright-mcp", "browser_click", {"ref": "e5"}, False),
        ("playwright-mcp", "browser_press_key", {"key": "Enter"}, False),
        ("chrome-devtools", "evaluate_script", {"function": "x"}, False),
        ("mail", "send", {"text": "hi"}, False),
        ("", "mcp__playwright-mcp__browser_click", {"ref": "e5"}, False),
        ("", "playwright-mcp__browser_click", {"ref": "e5"}, False),
        ("", "@playwright-mcp/browser_click", {"ref": "e5"}, False),
        ("", "mcp_playwright_mcp_browser_click", {"ref": "e5"}, False),
        ("", "tool_call", {"tool_id": "playwright-mcp::browser_click", "arguments": {}}, False),
        ("", "tool_call", {"tool_id": "browser_click", "arguments": {}}, False),
        ("", "y", {"server": "playwright-mcp", "tool": "browser_click", "arguments": {}}, False),
        ("kirocrew-core", "", {"ref": "e5"}, False),
        ("kirocrew-core", "browser", {"op": "navigate", "args": {"url": "https://a.test"}}, True),
        ("kirocrew-core", "browser", {"op": "tabs", "args": {"action": "new"}}, True),
        ("kirocrew-core", "send_message", {"text": "browser"}, True),
        ("", "web_fetch", {"url": "https://a.test"}, True),
    ],
)
def test_a_call_on_what_the_screen_shows_has_no_key(
    server: str, tool: str, raw: dict[str, Any], kept: bool
) -> None:
    ask = _screen_ask(server, tool, raw)
    assert bool(deferred_approvals.call_key(ask)) is kept
    if tool and not server:
        named_by_id = dataclasses.replace(ask, tool_name="", harness_tool_id=f"claude#{tool}")
        assert bool(deferred_approvals.call_key(named_by_id)) is kept


@pytest.mark.asyncio
@pytest.mark.parametrize("first_in_time", [True, False])
async def test_a_call_asked_about_twice_runs_on_one_yes_to_each(
    prompts: list, first_in_time: bool
) -> None:
    """The first yes is not used up by a try whose second ask nobody answered."""

    def folder(request_id: str, call_id: str) -> AcpEvent:
        return _ask(request_id, tool="list_directory", call_id=call_id)

    if first_in_time:
        asked = [_click_later(5, _click()), _ask(call_id="c1"), folder("req-2", "c1")]
    else:
        asked = [_ask(call_id="c0"), _click(), Wait(1), _ask("req-x", call_id="c1")]
        asked.append(folder("req-2", "c1"))
    record = await run_turn(
        _own_turn(
            events=[
                *asked,
                Wait(1),
                _click("req-2"),
                Wait(1),
                _ask("req-3", call_id="c2"),
                folder("req-4", "c2"),
                Wait(1),
                _ask("req-5", call_id="c3"),
                _DONE,
            ]
        )
    )
    approved = [request for request, _ in _answered(record, "approve_tool")]
    assert approved == ["req-1" if first_in_time else "req-x", "req-3", "req-4"]
    assert _answered(record, "reject_tool")[-1][0] == "req-5", "the call ran: it asks again"


@pytest.mark.asyncio
async def test_the_answer_to_a_second_question_names_it_and_then_the_command(prompts: list) -> None:
    folder = _ask("req-2", command="List Directory", tool="list_directory", call_id="c1")
    asked = [_click_later(5, _click()), _ask(call_id="c1"), folder]
    await run_turn(_own_turn(events=[*asked, _click_later(20, _click("req-2")), _DONE]))
    [(_, text)] = prompts
    # The page shows the first of these lines on the row, beside "Approved".
    assert text.split("\n")[2:4] == [
        "List Directory",
        "It is a further question about this call: make deploy",
    ]


@pytest.mark.asyncio
@pytest.mark.usefixtures("temp_data_home", "fake_aws")
@pytest.mark.skipif(os.name != "posix", reason="no masked child exists on Windows")
@pytest.mark.parametrize("approved", [True, False])
@pytest.mark.parametrize("turn_runs", [True, False])
async def test_the_answer_to_an_aws_card_keeps_the_account_and_role_from_the_agent(
    prompts: list, approved: bool, turn_runs: bool
) -> None:
    ask = dataclasses.replace(event_from_wire(), request_id="req-1", child_calls_marked=True)
    click = _click_later(20, _click(approved=approved, reason="" if approved else "not that one"))
    waits = [Wait(40)] if turn_runs else []
    joined = Do(lambda ctx: setattr(ctx.slot, "_acp_client", ctx.provider))
    record = await run_turn(_own_turn(events=[joined, ask, click, *waits, _DONE]))
    [card] = [json.loads(row["cls"]) for row in record.approval_cards]
    assert ACCOUNT in card["tool_input"] and ROLE in card["tool_input"], "the person reads them"
    assert _answered(record, "reject_tool") == [("req-1", _WAIT)]
    steers = [str(call) for call in record.calls("steer")]
    told = [*steers, *(text for _, text in prompts)]
    assert any("list the made-up buckets" in text for text in told), "named as the agent asked it"
    assert not any(ACCOUNT in text or ROLE in text for text in told)


@pytest.mark.asyncio
@pytest.mark.parametrize(("reason", "started"), [("", 0), ("use staging", 1)])
async def test_a_no_after_the_turn_starts_one_only_to_pass_on_words(
    prompts: list, reason: str, started: int
) -> None:
    record = await run_turn(
        _own_turn(
            events=[_ask(), _click_later(20, _click(approved=False, reason=reason)), _DONE],
            then=_own_turn(events=[_ask("req-9"), _DONE], user_row=False),
        )
    )
    assert len(prompts) == started
    assert all(f"\nThey wrote: {reason}\n" in text for _, text in prompts)
    # A later ask for the call is a question of its own: it draws a card and waits.
    assert record.then is not None
    assert not record.then.calls("approve_tool")
    assert [request for request, _ in _answered(record.then, "reject_tool")] == ["req-9"]
    assert [json.loads(card["cls"])["request_id"] for card in record.then.approval_cards] == [
        "req-9"
    ]


@pytest.mark.asyncio
async def test_the_same_call_while_its_card_is_open_draws_no_second_card(prompts: list) -> None:
    seen: list[Any] = []
    record = await run_turn(
        _own_turn(
            events=[
                _ask(),
                _ask("req-2"),
                Do(lambda ctx: seen.append(_cards(ctx.slot)) and None),
                _DONE,
            ]
        )
    )
    assert _answered(record, "reject_tool") == [("req-1", _WAIT), ("req-2", _WAIT)]
    assert [card["request_id"] for card in seen[0]] == ["req-1"]


@pytest.mark.asyncio
async def test_a_further_card_is_not_waited_for_until_a_person_answers(prompts: list) -> None:
    record = await run_turn(
        _own_turn(
            events=[
                _ask(),
                _ask("req-2", "make a"),
                _click(),
                Wait(1),
                _ask("req-3", "make b"),
                _DONE,
            ]
        )
    )
    assert _answered(record, "reject_tool") == [
        ("req-1", _WAIT),
        ("req-2", _WAIT),
        ("req-3", 2 * _WAIT + 1),
    ]


@pytest.mark.asyncio
async def test_a_new_request_under_an_open_cards_id_takes_the_card_down(prompts: list) -> None:
    seen: list[Any] = []
    record = await run_turn(
        _own_turn(
            events=[
                _ask(),
                _ask("req-1", "make other"),
                Wait(1),
                Do(lambda ctx: seen.append(_cards(ctx.slot)) and None),
                _click(),
                Wait(1),
                _ask("req-3", "make deploy"),
                _DONE,
            ]
        )
    )
    assert [card.get("resolved") for card in seen[0]] == ["stale", None]
    # The click answered the second request; the first call was never approved.
    assert not record.calls("approve_tool")
    # Logged as the host's, and before the request that took its id.
    log = [
        (call.name, call.kwargs.get("by"))
        for call in record.crew_log
        if call.kwargs.get("approval_id") == "req-1"
    ]
    assert log[:3] == [
        ("on_approval_requested", None),
        ("on_approval_decided", "host"),
        ("on_approval_requested", None),
    ]


@pytest.mark.asyncio
async def test_stop_settles_the_card_and_forgets_its_answer(prompts: list) -> None:
    slots: list[Any] = []

    def stop(ctx: TurnContext) -> None:
        slots.append(ctx.slot)
        chat_handlers._unblock_pending_waits(ctx.state, ctx.slot)

    record = await run_turn(_own_turn(events=[_ask(), Do(stop), Wait(1), _DONE]))
    [slot] = slots
    assert [card["resolved"] for card in _cards(slot)] == ["rejected"]
    assert not slot._deferred_approvals and not slot._late_answers
    assert prompts == []
    [note] = slot._pending_subagent_failures
    assert "closed because the chat was stopped" in note and "did not run" in note
    # The card outlives its turn on every page, so only this frame takes it down.
    [frame] = record.frames("approval_resolved")
    assert (frame.payload["id"], frame.payload["approved"]) == ("req-1", False)


def _reject(request_id: str, *, once: bool = False) -> Do:
    """The card's "Reject all", or "Reject once"."""

    def press(ctx: TurnContext) -> None:
        ctx.state.resolve_slot_approval(ctx.slot, request_id, False, rejected_once=once)

    return Do(press)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("press", "agent_went_on", "ends"),
    [
        (_reject("req-1"), False, ["rejected", "rejected", "rejected"]),
        (_reject("req-1", once=True), False, ["rejected_once", None, None]),
        (_reject("req-1"), True, ["rejected", "rejected", None]),
    ],
    ids=["all", "once", "all-after-the-agent-went-on"],
)
async def test_reject_all_on_an_open_card_covers_its_group(
    prompts: list, press: Do, agent_went_on: bool, ends: list[str | None]
) -> None:
    """The button says the rest is refused without asking: open cards and calls to come."""
    seen: list[Any] = []
    record = await run_turn(
        _own_turn(
            events=[
                _ask(),
                _ask("req-2", "make other"),
                *([_AFTER] if agent_went_on else []),
                press,
                Wait(1),
                _ask("req-3", "make third"),
                Do(lambda ctx: seen.append(_cards(ctx.slot))),
                _DONE,
            ]
        )
    )
    [cards] = seen
    # The last is born rejected, or a person is asked about it.
    assert [card.get("resolved") for card in cards] == ends
    assert not record.calls("approve_tool")


class _WaiverProvider(ScriptedProvider):
    """A transport that carries an override to its own floor, as Kiro Agent's does."""

    async def approve_tool(
        self, request_id: Any, *, always: bool = False, deny_waivers: frozenset[str] = frozenset()
    ) -> bool:
        assert deny_waivers == {_CHMOD_777}
        return await super().approve_tool(request_id, always=always)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("answer", "flag", "ends", "for_the_session"),
    [
        (DENY_OVERRIDE_ONCE, "", ["approved", None, "approved"], set()),
        (DENY_OVERRIDE_SESSION, "", ["approved", None, "approved"], {_CHMOD_777}),
        (DENY_OVERRIDE_SESSION, "It opens a file.", ["approved", None, "approved"], set()),
        ("rejected", "", ["rejected", None, None], set()),
    ],
    ids=["once", "session", "session on a flagged card", "reject"],
)
async def test_a_late_answer_on_a_security_rule_card_counts_as_the_button_says(
    prompts: list,
    monkeypatch: pytest.MonkeyPatch,
    answer: str,
    flag: str,
    ends: list[str | None],
    for_the_session: set[str],
) -> None:
    """Its allow is an answer of its own, and its reject refuses that one command. A card
    whose call is flagged offers that one call only, and gives no more."""
    _no_pins(monkeypatch)
    monkeypatch.setattr("kiro_crew.dashboard.deny_override._overlay_patterns", lambda: set())
    slots: list[Any] = []
    seen: list[Any] = []

    def start(ctx: TurnContext) -> None:
        ctx.state.context_builder = _scripted_gate([_CHMOD_777])

    def press(ctx: TurnContext) -> None:
        slots.append(ctx.slot)
        ctx.slot._acp_client = ctx.provider
        shown = answer if answer == "rejected" else "approved"
        _mark_permission_resolved(ctx.slot.messages, "req-1", shown)
        ctx.slot._approval_futures["req-1"].set_result(answer)

    record = await run_turn(
        _own_turn(
            setup=start,
            provider=_WaiverProvider,
            events=[
                dataclasses.replace(_ask("req-1", "chmod 777 a"), kas_flagged=flag),
                _ask("req-2", "chmod 777 b"),
                Do(press),
                Wait(1),
                _ask("req-3", "chmod 777 a"),
                Do(lambda ctx: seen.append(_cards(ctx.slot))),
                _DONE,
            ],
        )
    )
    [cards] = seen
    allowed = answer != "rejected"
    assert all(card["deny_override_rule"] for card in cards)
    assert cards[0].get("deny_override_once_only") == ("1" if flag else None)
    assert [card.get("resolved") for card in cards] == ends
    approved = [request for request, _ in _answered(record, "approve_tool")]
    assert approved == (["req-3"] if allowed else [])
    assert slots[0]._deny_waivers == for_the_session
    told = " ".join(str(call.args[0]) for call in record.calls("steer"))
    assert ("The person approved the call" in told) is allowed
    assert ("The person rejected the call" in told) is not allowed


@pytest.mark.parametrize(
    ("backend", "shell", "kept"),
    [
        (ACP_BACKEND_CLAUDE, True, False),
        (ACP_BACKEND_CLAUDE, False, True),
        (ACP_BACKEND_KAS, True, True),
    ],
)
def test_a_shell_that_stays_in_the_folder_it_moved_to_has_no_key(
    monkeypatch: pytest.MonkeyPatch, backend: str, shell: bool, kept: bool
) -> None:
    """The request names the session's folder, not the one an earlier ``cd`` left it in."""
    monkeypatch.setattr(approval_opener, "takes_answers", lambda *_a: True)
    client = MagicMock(capabilities=capabilities_for(backend))
    turn = MagicMock(client=client, _call_yeses={})
    call = _ask(command="rm -rf dist") if shell else _mcp_ask(text="hi")
    key = deferred_approvals.deferral_key(_ChatSlot("chat-1"), turn, call)
    assert bool(key) is kept


@pytest.mark.asyncio
@pytest.mark.parametrize("pressed", ["req-1", "req-3"])
async def test_reject_all_reaches_the_card_the_turn_waits_at_and_back(
    prompts: list, pressed: str
) -> None:
    seen: list[Any] = []
    record = await run_turn(
        _own_turn(
            events=[
                _ask(),
                _ask("req-2", "make other"),
                _click("req-2"),  # someone is back: the next card is waited for
                Wait(1),
                _click_later(5, _reject(pressed)),
                _ask("req-3", "make third"),
                Do(lambda ctx: seen.append(_cards(ctx.slot))),
                _DONE,
            ]
        )
    )
    assert [card.get("resolved") for card in seen[0]] == ["rejected", "approved", "rejected"]
    assert _answered(record, "reject_tool")[-1] == ("req-3", _WAIT + 6)


def _retire(ctx: TurnContext) -> None:
    deferred_approvals.retire_cut_cards(ctx.slot, [])


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("end", "logged"),
    [
        (_click(), ("approved", {"reason": "late_answer"})),
        (_click(approved=False), ("rejected", {"reason": "late_answer"})),
        (
            Do(lambda ctx: chat_handlers._unblock_pending_waits(ctx.state, ctx.slot) and None),
            ("rejected", {"reason": "stopped", "by": "host"}),
        ),
        (Do(_retire), ("rejected", {"reason": "card_retired", "by": "host"})),
    ],
    ids=["yes", "no", "stop", "rewind"],
)
async def test_the_security_log_says_once_how_an_open_card_ended(
    prompts: list, end: Do, logged: tuple[str, dict[str, str]]
) -> None:
    slots: list[Any] = []
    look = Do(lambda ctx: slots.append(ctx.slot))
    record = await run_turn(_own_turn(events=[_ask(), end, Wait(1), look, _DONE]))
    rows = [(row["outcome"], row["metadata"]) for row in record.audits(request_id="req-1")]
    assert rows == [("rejected", {"reason": DENY_CAUSE_APPROVAL_DEFERRED}), logged]
    # Counted for who looks at the chat only now and then: each end but a yes.
    refused = logged[0] == "rejected"
    assert slots[0]._cards_refused == refused and not slots[0]._deferred_approvals


@pytest.mark.asyncio
async def test_a_yes_older_than_its_hour_is_not_renewed_by_the_turns_end(
    prompts: list, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = _deadline_clock(monkeypatch)
    an_hour_on = Do(lambda _ctx: clock.advance(deferred_approvals.LATE_ANSWER_TTL_SECS + 60))
    record = await run_turn(
        _own_turn(
            events=[_ask(), _click(), Wait(1), an_hour_on, _DONE],
            then=_own_turn(events=[_ask("req-9"), _DONE], user_row=False),
        )
    )
    assert len(prompts) == 1
    assert record.then is not None
    assert _answered(record.then, "approve_tool") == [], "the call made again asks again"


@pytest.mark.asyncio
async def test_a_yes_to_the_second_question_leaves_the_first_ones_hour_alone(
    prompts: list, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = _deadline_clock(monkeypatch)
    an_hour_on = Do(lambda _ctx: clock.advance(deferred_approvals.LATE_ANSWER_TTL_SECS + 60))
    folder = _ask("req-2", command="List Directory", tool="list_directory", call_id="c1")
    again = _ask("req-4", command="List Directory", tool="list_directory", call_id="c2")
    record = await run_turn(
        _own_turn(
            events=[
                _click_later(5, _click()),
                _ask(call_id="c1"),
                folder,
                an_hour_on,
                _click("req-2"),
                Wait(1),
                _ask("req-3", call_id="c2"),
                again,
                _DONE,
            ]
        )
    )
    approved = [request for request, _ in _answered(record, "approve_tool")]
    assert approved == ["req-1", "req-4"], "the command's own hour is over: it asks again"


@pytest.mark.asyncio
async def test_a_late_yes_used_before_a_second_question_keeps_its_own_hour(
    prompts: list, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = _deadline_clock(monkeypatch)
    most_of_an_hour = Do(
        lambda _ctx: clock.advance(deferred_approvals.LATE_ANSWER_TTL_SECS * 0.75) and None
    )

    def folder(request_id: str, call_id: str) -> AcpEvent:
        return _ask(request_id, command="List Directory", tool="list_directory", call_id=call_id)

    record = await run_turn(
        _own_turn(
            events=[
                _ask(call_id="c1"),
                _click(),
                Wait(1),
                most_of_an_hour,
                _ask("req-2", call_id="c2"),
                folder("req-3", "c2"),
                most_of_an_hour,
                _click("req-3"),
                Wait(1),
                _ask("req-4", call_id="c3"),
                folder("req-5", "c3"),
                _DONE,
            ]
        )
    )
    approved = [request for request, _ in _answered(record, "approve_tool")]
    assert approved == ["req-2", "req-5"], "the command's only click is an hour and a half old"


def _stop_on_slack(ctx: TurnContext) -> None:
    """A Stop from the linked thread: the session counts it and the chat hears nothing."""
    ctx.state.sessions.stop_generation.side_effect = lambda _key: 1


def _stop_here(ctx: TurnContext) -> None:
    chat_handlers._unblock_pending_waits(ctx.state, ctx.slot)
    _stop_on_slack(ctx)  # the chat's own Stop goes on to the session as well


@pytest.mark.asyncio
async def test_a_press_that_stopped_nothing_leaves_the_card_open(
    prompts: list, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A refused "Run now" and a Stop declined for a compaction claim the chat's Stop."""

    def refused(ctx: TurnContext) -> None:
        ctx.slot._stop_state = "soft_pending"
        ctx.slot._stop_state = "idle"

    at_the_end: list[Any] = []
    close = chat_runner._leave_open_cards

    def look(turn: Any) -> None:
        close(turn)
        at_the_end.extend(card.get("resolved") for card in _cards(turn.slot))

    monkeypatch.setattr(chat_runner, "_leave_open_cards", look)
    await run_turn(_own_turn(events=[_ask(), Do(refused), _DONE]))
    assert at_the_end == [None]


@pytest.mark.asyncio
@pytest.mark.parametrize("stop", [_stop_on_slack, _stop_here])
async def test_a_stopped_turn_leaves_no_card_or_yes_behind(
    prompts: list, stop: Callable[[TurnContext], None]
) -> None:
    """Nor one drawn by a request that was on its way when Stop was pressed."""
    slots: list[Any] = []
    record = await run_turn(
        _own_turn(
            events=[
                Do(lambda ctx: slots.append(ctx.slot)),
                _ask(),
                _ask("req-2", command="make test"),
                _click("req-2"),
                Wait(1),
                Do(stop),
                _ask("req-3", command="make test"),
                _ask("req-4", command="make clean"),
                _DONE,
            ]
        )
    )
    [slot] = slots
    await asyncio.sleep(0)
    assert _answered(record, "approve_tool") == []
    assert all(card.get("resolved") for card in _cards(slot))
    assert not slot._deferred_approvals and not slot._late_answers
    assert prompts == []


@pytest.mark.asyncio
async def test_a_stop_right_after_the_yes_drops_it(prompts: list) -> None:
    """The press comes before the card's waiter has seen the answer."""

    def yes_then_stop(ctx: TurnContext) -> None:
        _click().action(ctx)
        chat_handlers._unblock_pending_waits(ctx.state, ctx.slot)

    record = await run_turn(
        _own_turn(events=[_ask(), Do(yes_then_stop), Wait(1), _ask("req-2"), _DONE])
    )
    assert _answered(record, "approve_tool") == []
    assert prompts == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("linked", "outcome", "closed"),
    [(False, "", True), (True, "soft", True), (True, "compacting", False)],
)
async def test_a_stop_with_no_turn_of_the_chats_own_closes_its_open_cards(
    tmp_path: Any,
    monkeypatch: pytest.MonkeyPatch,
    linked: bool,
    outcome: str,
    closed: bool,
) -> None:
    monkeypatch.setattr(_ChatSlot, "linked_turn_running", linked)
    state = _make_state(tmp_path)
    state.sessions.stop_turn = AsyncMock(return_value=outcome)
    slot, row = _chat_with_a_card(1, 1)
    state._slots[slot.key] = slot
    future = _leave_open(slot, row)
    slot._late_answers["other"] = answer = MagicMock()
    elsewhere: asyncio.Future[str] = asyncio.get_running_loop().create_future()
    slot._approval_futures["sub-agent"] = elsewhere

    reply = await chat_handlers.stop_slot_turn(state, slot)

    assert reply["ok"] is True
    assert future.done() is closed
    assert json.loads(row["cls"]).get("resolved") == ("rejected" if closed else None)
    assert slot._late_answers == ({} if closed else {"other": answer})
    assert not elsewhere.done(), "a card a running call waits on is not this Stop's"


@pytest.mark.asyncio
async def test_an_answer_whose_work_ends_while_its_card_closes_is_dropped(
    prompts: list, monkeypatch: pytest.MonkeyPatch
) -> None:
    close = chat_runner._close_approval

    async def close_during_a_stop(card: Any, *args: Any, **kwargs: Any) -> Any:
        closed = await close(card, *args, **kwargs)
        deferred_approvals.drop_late_answers(card.slot)
        return closed

    monkeypatch.setattr(chat_runner, "_close_approval", close_during_a_stop)
    record = await run_turn(_own_turn(events=[_ask(), _click_later(40, _click()), _DONE]))
    assert _answered(record, "approve_tool") == []
    assert prompts == []


@pytest.mark.asyncio
async def test_a_card_whose_row_an_edit_takes_away_is_closed_and_the_call_asks_again(
    prompts: list,
) -> None:
    def cut(ctx: TurnContext) -> None:
        # What an edit, a rewind and a Regenerate do to the rows after the message.
        ctx.slot.messages = [row for row in ctx.slot.messages if row["role"] != "permission"]
        deferred_approvals.retire_cut_cards(ctx.slot, ctx.slot.messages)

    seen: list[Any] = []
    look = Do(lambda ctx: seen.append(_cards(ctx.slot)) and None)
    record = await run_turn(
        _own_turn(events=[_ask(), Do(cut), Wait(1), _ask("req-2"), look, _DONE])
    )
    assert record.frames("approval_resolved")[0].payload["id"] == "req-1"
    assert [(card["request_id"], card.get("resolved")) for card in seen[0]] == [("req-2", None)]
    assert prompts == []


@pytest.mark.asyncio
async def test_a_card_above_the_cut_stays_open(prompts: list) -> None:
    seen: list[Any] = []

    def cut(ctx: TurnContext) -> None:
        deferred_approvals.retire_cut_cards(ctx.slot, ctx.slot.messages)
        seen.append([card.get("resolved") for card in _cards(ctx.slot)])

    record = await run_turn(
        _own_turn(events=[_ask(), Do(cut), _click(), Wait(1), _ask("req-2"), _DONE])
    )
    assert seen == [[None]]
    approved = [request for request, _ in _answered(record, "approve_tool")]
    assert approved == ["req-2"], "its answer still counts"


@pytest.mark.asyncio
async def test_an_open_card_holds_no_restart_but_keeps_its_tab(prompts: list) -> None:
    seen: list[Any] = []

    def look(ctx: TurnContext) -> None:
        ctx.state.pending_coordinator_approvals = lambda _key: []
        seen.append(
            (
                slot_retention.has_pending_approval(ctx.state, ctx.slot, count_deferred=True),
                slot_retention.has_pending_approval(ctx.state, ctx.slot),
            )
        )

    await run_turn(_own_turn(events=[_ask(), Do(look), _DONE]))
    assert seen == [(True, False)]


@pytest.mark.asyncio
async def test_a_yes_for_the_session_answers_the_other_open_cards_of_its_kind(
    prompts: list,
) -> None:
    def session_yes(ctx: TurnContext) -> None:
        future = ctx.slot._approval_futures["req-1"]
        session_approvals.note_session_yes(future)
        ctx.state.resolve_slot_approval(ctx.slot, "req-1", True, expected_future=future)

    seen: list[Any] = []
    record = await run_turn(
        _own_turn(
            events=[
                _ask("req-1", "aws s3 rb s3://bucket-a --force"),
                _ask("req-2", "aws s3 rb s3://bucket-b --force"),
                Do(session_yes),
                Wait(1),
                Do(lambda ctx: seen.append(_cards(ctx.slot)) and None),
                _DONE,
            ]
        ),
        slot=SlotSpec(trust=True),
    )
    assert [(card["request_id"], card.get("resolved")) for card in seen[0]] == [
        ("req-1", "approved"),
        ("req-2", "approved"),
    ]
    last = [record.audits(request_id=request)[-1] for request in ("req-1", "req-2")]
    assert [(row["outcome"], row["metadata"].get("answered_by")) for row in last] == [
        ("approved", None),
        ("auto_approved", "session"),
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("grants", [0, 2])
async def test_a_yes_for_the_session_ends_with_trust_for_the_cards_it_answered(
    prompts: list, grants: int
) -> None:
    """Nobody clicked the second command's own card, so with Trust off it asks again."""

    def session_yes(ctx: TurnContext) -> None:
        future = ctx.slot._approval_futures["req-1"]
        session_approvals.note_session_yes(future)
        ctx.state.resolve_slot_approval(ctx.slot, "req-1", True, expected_future=future)
        for _ in range(grants):
            # A second yes for the session finds the other card answered and not yet closed.
            session_approvals.remember(ctx.slot, [session_approvals.cloud_kind("aws s3")])

    record = await run_turn(
        _own_turn(
            events=[
                _ask("req-1", "aws s3 rb s3://bucket-a --force"),
                _ask("req-2", "aws s3 rb s3://bucket-b --force"),
                Do(session_yes),
                Wait(1),
                Do(lambda ctx: setattr(ctx.slot, "_trust", False)),
                _ask("req-3", "aws s3 rb s3://bucket-b --force"),
                _ask("req-4", "aws s3 rb s3://bucket-a --force"),
                _DONE,
            ]
        ),
        slot=SlotSpec(trust=True),
    )
    approved = [request for request, _ in _answered(record, "approve_tool")]
    assert approved == ["req-4"], "only the command the person clicked keeps its yes"


@pytest.mark.asyncio
@pytest.mark.parametrize("by_session", [False, True])
async def test_a_question_answered_by_another_cards_session_yes_is_the_modes_answer(
    by_session: bool,
) -> None:
    """Answered while its turn waited: a later question of that call may still be put off."""
    turn = MagicMock(_call_yeses={})
    clicked = asyncio.get_running_loop().create_future()
    clicked.set_result("approved")
    chat_runner._hold_yes(turn, _ask(call_id="t1"), "k", {}, clicked, None, by_session)
    [(_, yes)] = turn._call_yeses["t1"]
    assert yes.by_mode is by_session


@pytest.mark.asyncio
@pytest.mark.parametrize("theirs", ["", "started", "steered"])
async def test_only_a_turn_of_the_owners_alone_is_told_by_a_steer(
    prompts: list, tmp_path: Any, theirs: str
) -> None:
    """A linked channel's message can start the turn that runs next, or reach the card's own."""
    steer = AsyncMock(return_value=True)
    state = _make_state(tmp_path)
    slot = _ChatSlot("chat-1")
    slot._acp_client = MagicMock(supports_refusal_steer=True, steer=steer)
    state._slots[slot.key] = slot
    running = asyncio.Event()
    slot.task = asyncio.ensure_future(running.wait())
    no = dataclasses.replace(_yes(), outcome="rejected", allowed=False, reason="use staging")
    deferred_approvals.keep_late_answer(slot, "k", no)
    slot._turn_owner_sent = True
    slot._turn_channel_narrowed = theirs == "steered"
    turn = MagicMock(_over=False, _card_origin=False)
    if theirs == "started":
        chat_runner._leave_open_cards(turn)
    entry = MagicMock(key="k", asked_by=approval_opener.OpenerMarks(), saves_nothing=False)
    passing = asyncio.ensure_future(
        chat_runner._pass_on_answer(turn, state, slot, entry, no, "use staging")
    )
    asyncio.get_running_loop().call_soon(running.set)
    await passing
    assert steer.await_count == (0 if theirs else 1)
    assert len(prompts) == (1 if theirs else 0), "the reason reaches the agent once, either way"


@pytest.mark.asyncio
async def test_a_call_approved_another_way_closes_the_card_still_open_for_it(prompts: list) -> None:
    seen: list[Any] = []

    def approve(ctx: TurnContext) -> None:
        deferred_approvals.note_call_approved(ctx.slot, _ask("req-2"))
        seen.append([card.get("resolved") for card in _cards(ctx.slot)])

    await run_turn(_own_turn(events=[_ask(), Do(approve), Wait(1), _DONE]))
    assert seen == [["stale"]]
    assert prompts == []


@pytest.mark.asyncio
async def test_a_window_the_owner_chose_is_waited_in_full(prompts: list) -> None:
    record = await run_turn(
        _own_turn(events=[_ask(), _DONE]), config={"agent": {"tool_approval_timeout_secs": 120}}
    )
    assert _answered(record, "reject_tool") == [("req-1", 120)]
    assert not record.rows("error")


@pytest.mark.asyncio
async def test_the_wait_is_read_from_the_config_file_off_the_event_loop(
    prompts: list, monkeypatch: pytest.MonkeyPatch
) -> None:
    on_the_loop: list[bool] = []

    class Config(deferred_approvals.KiroCrewConfig):
        @classmethod
        def load(cls, *args: Any, **kwargs: Any) -> Any:
            try:
                asyncio.get_running_loop()
            except RuntimeError:
                on_the_loop.append(False)
            else:
                on_the_loop.append(True)
            return super().load(*args, **kwargs)

    monkeypatch.setattr(deferred_approvals, "KiroCrewConfig", Config)
    record = await run_turn(_own_turn(events=[_ask(), _DONE]))
    assert _answered(record, "reject_tool") == [("req-1", _WAIT)]
    assert on_the_loop == [False]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "mark",
    [{"child_calls_marked": False}, {"native_child_call": True}, {"sub_session_id": "child-1"}],
)
async def test_a_call_that_may_be_a_sub_agents_is_waited_for_in_full(
    prompts: list, mark: dict[str, Any]
) -> None:
    ask = dataclasses.replace(_ask(), **mark)
    record = await run_turn(_own_turn(events=[ask, _DONE]))
    assert _answered(record, "reject_tool") == [("req-1", 600)]


@pytest.mark.asyncio
async def test_a_finished_terminal_command_starts_its_turn_past_an_open_card(
    prompts: list, monkeypatch: pytest.MonkeyPatch
) -> None:
    idle: list[bool] = []

    def look(ctx: TurnContext) -> None:
        # As once the turn is over: only the card is left.
        ctx.state.pending_coordinator_approvals = lambda _key: []
        monkeypatch.setattr(gateway_wake, "free", lambda _slot: True)
        monkeypatch.setattr(chat_handlers, "subagents_hold_user_messages", lambda *_a: False)
        monkeypatch.setattr(chat_runner, "idle_slot_admits_drain", lambda *_a: True)
        idle.append(terminal_run_wake._idle(ctx.state, ctx.slot))
        with monkeypatch.context() as patch:
            patch.setattr(ctx.slot, "_deferred_approvals", {})
            idle.append(terminal_run_wake._idle(ctx.state, ctx.slot))

    await run_turn(_own_turn(events=[_ask(), Do(look), _DONE]))
    assert idle == [True, False]


@pytest.mark.asyncio
async def test_a_loop_on_the_chat_is_held_when_the_window_would_have_ended(prompts: list) -> None:
    record = await run_turn(
        _own_turn(events=[_ask(), Wait(700), _DONE]), slot=SlotSpec(autonudge=True)
    )
    assert [
        (c.args, c.at) for c in record.autonudge_calls if c.name == "notify_approval_stalled"
    ] == [(("chat-1",), 600)]


@pytest.mark.asyncio
async def test_an_answer_in_time_changes_nothing(prompts: list) -> None:
    record = await run_turn(_own_turn(events=[_ask(), _AFTER, _DONE], answers={"req-1": APPROVED}))
    assert [request for request, _ in _answered(record, "approve_tool")] == ["req-1"]
    assert not record.calls("steer")
    assert prompts == []


@pytest.mark.asyncio
async def test_the_chat_of_one_api_request_keeps_the_window(prompts: list) -> None:
    """Its chat is taken away when the request returns, so no later answer could reach it."""
    one_shot = Do(lambda ctx: setattr(ctx.slot, "_dashboard_card_exempt", True))
    record = await run_turn(_own_turn(events=[one_shot, _ask(), _DONE]))
    assert _answered(record, "reject_tool") == [("req-1", 600)]
    assert record.rows("error")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("route", "body"),
    [
        ("rewind", {"ts": "2026-05-21T16:00:02Z", "content": "edited"}),
        ("edit-resend", {"index": 2, "content": "edited"}),
        ("regenerate", {}),
        ("reset-conversation", {"replay": False}),
    ],
)
async def test_each_way_back_closes_the_card_it_leaves_behind(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch, route: str, body: dict[str, Any]
) -> None:
    for module in (chat_rewind, chat_regenerate):
        monkeypatch.setattr(module, "_run_chat", AsyncMock(return_value=None))
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("src")
    for role, content, second in (
        ("user", "first", 0),
        ("assistant", "answer", 1),
        ("user", "deploy", 2),
        ("permission", "make deploy", 3),
        ("assistant", "waiting for you", 4),
    ):
        cls = json.dumps({"request_id": "req-1"}) if role == "permission" else f"msg msg-{role[:1]}"
        slot.append(role, content, cls, ts=f"2026-05-21T16:00:0{second}Z")
    slot.drain()
    state.sessions.discard_conversation = AsyncMock(return_value=True)
    state.sessions.get_provider = MagicMock(return_value=None)
    row = slot.messages[3]
    future = _leave_open(slot, row)
    app = _make_app(state)
    for path, handler in (
        ("reset-conversation", chat_handlers.api_chat_slot_reset_conversation),
        ("edit-resend", chat_regenerate.api_chat_slot_edit_resend),
    ):
        app.router.add_post(f"/api/chat/slots/{{slot}}/{path}", handler)
    async with TestClient(TestServer(app)) as client:
        answer = await client.post(f"/api/chat/slots/src/{route}", json=body)
        assert answer.status == 200, await answer.text()
    assert future.done() and not slot._deferred_approvals
    assert json.loads(row["cls"])["resolved"] == "stale"


def _yes(expires_at: float = 1e12) -> deferred_approvals.LateAnswer:
    return deferred_approvals.LateAnswer(
        "approved", True, "approved", False, False, "", expires_at, title="make deploy"
    )


def _leave_open(slot: Any, row: dict[str, Any]) -> asyncio.Future[str]:
    """Put *slot* where a turn that went on without an answer to the card of *row* leaves it."""
    future = asyncio.get_running_loop().create_future()
    slot.register_approval("req-1", future, row)
    card = MagicMock(crew_log_session="", crew_log_turn=0)
    slot._deferred_approvals["req-1"] = deferred_approvals.DeferredApproval(
        "req-1", future, "k", row, card, slot._late_answers, MagicMock(), object()
    )
    return future


def _chat_with_a_card(rows_before: int, rows_after: int) -> tuple[_ChatSlot, dict[str, Any]]:
    slot = _ChatSlot("chat-1")
    for at in range(rows_before):
        slot.append("assistant", f"before {at}")
    row = slot.append("permission", "make deploy", json.dumps({"request_id": "req-1"}))
    for at in range(rows_after):
        slot.append("assistant", f"after {at}")
    return slot, row


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("key", "first_flagged", "waits", "closed"),
    [
        ("k", False, False, True),
        ("first", False, False, True),
        ("first", True, True, False),
        ("other", False, False, False),
    ],
)
async def test_a_card_for_a_second_question_answers_the_first_by_what_that_card_said(
    key: str, first_flagged: bool, waits: bool, closed: bool
) -> None:
    """The open card carries the yes its call's first question got."""
    slot, row = _chat_with_a_card(1, 1)
    future = _leave_open(slot, row)
    first = dataclasses.replace(_yes(), flagged=first_flagged)
    slot._deferred_approvals["req-1"].earlier.append(("first", first))
    assert deferred_approvals.is_waiting(slot, key) is (key != "other")
    assert deferred_approvals.is_waiting(slot, key, flagged=True) is waits
    if not waits:
        deferred_approvals.close_replaced_card(slot, key)
    assert future.done() is closed and ("req-1" not in slot._deferred_approvals) is closed


@pytest.mark.asyncio
async def test_a_chat_deleted_from_history_leaves_no_card_waiting() -> None:
    """The card's turn is over, so ending the chat's running task does not end its wait."""
    slot, row = _chat_with_a_card(1, 1)
    future = _leave_open(slot, row)
    slot._late_answers["other"] = _yes()
    state = remove_slot_helpers._make_state({slot.key: slot})
    await remove_slot_helpers._remove_slot_for_history_key(state, f"dashboard:{slot.key}")
    assert slot.key not in state._slots
    assert future.done() and future.result() == "rejected"
    assert json.loads(row["cls"])["resolved"] == "rejected"
    assert not slot._late_answers


@pytest.mark.asyncio
@pytest.mark.parametrize("replaced", [True, False])
async def test_a_switched_model_or_agent_leaves_the_open_cards_and_late_answers(
    tmp_path: Any, replaced: bool
) -> None:
    """The conversation goes on in the next session, or nothing was reset at all."""
    state = _make_state(tmp_path)
    state.sessions.reset = AsyncMock(return_value=replaced)
    slot, row = _chat_with_a_card(1, 1)
    state._slots[slot.key] = slot
    future = _leave_open(slot, row)
    slot._late_answers["other"] = yes = _yes()
    waited: asyncio.Future[str] = asyncio.get_running_loop().create_future()
    slot._approval_futures["waited"] = waited

    key = f"dashboard:{slot.key}"
    assert await chat_handlers._reset_slot_session(state, slot, key) is replaced

    assert not future.done() and "resolved" not in json.loads(row["cls"])
    assert slot._late_answers == {"other": yes}
    assert slot._approval_stopped == {"waited"}
    assert waited.result() == "rejected", "the turn that waits on this one is unblocked"


@pytest.mark.asyncio
async def test_regenerate_never_runs_the_request_before_a_late_answer_again(tmp_path: Any) -> None:
    """The answer can be about a call of an earlier request than the one right above it."""
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("src")
    for role, content in (("user", "deploy"), ("assistant", "waiting for you")):
        slot.append(role, content)
    for role, content in (("user", "send the mail"), ("assistant", "sent")):
        slot.append(role, content)
    slot.enqueue_or_run_prompt(
        f"{APPROVAL_ANSWERED_RECOVERY_PREFIX}\napproved: make deploy",
        AsyncMock(return_value=None),
        state,
        gateway_prompt_kind=APPROVAL_ANSWERED_PROMPT_KIND,
    )
    await slot.task
    slot.task = None
    slot.append("assistant", "deployed")
    before = [row["content"] for row in slot.messages]
    async with TestClient(TestServer(_make_app(state))) as client:
        answer = await client.post("/api/chat/slots/src/regenerate", json={})
        assert (answer.status, (await answer.json())["code"]) == (400, "automated_turn_reply")
    assert [row["content"] for row in slot.messages] == before


@pytest.mark.asyncio
async def test_a_discarded_conversation_takes_its_cards_and_late_answers(tmp_path: Any) -> None:
    slot, row = _chat_with_a_card(1, 1)
    future = _leave_open(slot, row)
    slot._late_answers["other"] = MagicMock()
    stop_report_hold.drop(_make_state(tmp_path), slot)
    assert future.done() and not slot._deferred_approvals and not slot._late_answers
    assert json.loads(row["cls"])["resolved"] == "stale"


@pytest.mark.asyncio
async def test_a_new_turn_of_a_linked_tab_keeps_its_cards_and_late_answers(tmp_path: Any) -> None:
    """Every turn of a tab bound to another session ends the Stop hold as it starts."""
    slot, row = _chat_with_a_card(1, 1)
    slot.linked_session_key = "cron:job-1"
    future = _leave_open(slot, row)
    slot._late_answers["other"] = answer = _yes()
    stop_report_hold.release(_make_state(tmp_path), slot)
    assert not future.done() and "req-1" in slot._deferred_approvals
    assert slot._late_answers == {"other": answer}


@pytest.mark.asyncio
async def test_an_idle_release_keeps_an_open_cards_row() -> None:
    """The marks that keep Trust from answering the card are read off that row."""
    slot, row = _chat_with_a_card(3, 6)
    future = _leave_open(slot, row)
    slot._dirty = False
    slot._disk_window_len = len(slot.messages)
    slot._append_basis = (None, None, slot._disk_older_count, None, slot.messages[:])
    assert slot.release_saved_head(2) == 3
    assert slot.messages[0] is row and not future.done()


@pytest.mark.asyncio
async def test_a_full_window_closes_the_card_whose_row_it_drops(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("kiro_crew.dashboard.state._MAX_SLOT_MESSAGES", 5)
    slot, row = _chat_with_a_card(0, 4)
    future = _leave_open(slot, row)
    slot._late_answers["newer"] = _yes()
    slot.append("assistant", "one more")
    assert row not in slot.messages
    assert future.done() and not slot._deferred_approvals
    assert "newer" in slot._late_answers, "a call still in the chat keeps its yes"


def test_the_key_names_what_runs_and_not_how_it_is_described() -> None:
    key = deferred_approvals.call_key
    assert key(_ask(description="a")) == key(_ask(description="b"))
    assert key(_ask(__tool_use_purpose="a")) == key(_ask(__purpose="b"))
    unnamed = dataclasses.replace(_mcp_ask(id=7), tool_name="", mcp_server_name="")
    assert key(unnamed) == "", "another tool with these arguments would look the same"
    archive, delete = (
        dataclasses.replace(unnamed, harness_tool_id=f"claude#mcp__kirocrew-core__{verb}")
        for verb in ("archive", "delete")
    )
    assert key(archive) and key(archive) != key(delete)
    assert key(_mcp_ask(__purpose="a")) == key(_mcp_ask(__tool_use_purpose="b"))
    assert key(_mcp_ask(purpose="a")) != key(_mcp_ask(purpose="b"))
    assert key(_ask()) != key(_ask(command="make deploy PROD=1"))
    assert key(_ask()) != key(_ask(run_in_background=True))
    assert key(AcpEvent(kind=EVENT_PERMISSION_REQUEST, request_id="r", title="t")) == ""


@pytest.mark.parametrize("raw", [None, {"text": "same start"}, {}])
def test_arguments_not_seen_whole_name_no_call(raw: dict[str, Any] | None) -> None:
    """What is shown, or sent with the request alone, can be cut: two calls look the same."""
    cut = dataclasses.replace(
        _mcp_ask(text="same start"), raw_tool_params=raw, raw_params_trusted=False
    )
    assert cut.tool_input and deferred_approvals.call_key(cut) == ""


def test_a_yes_to_one_rule_is_no_answer_to_another_and_all_go_once_the_call_is_approved(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(approval_opener, "takes_answers", lambda *_a: True)
    slot = _ChatSlot("chat-1")
    keys = [deferred_approvals.deferral_key(slot, None, _ask(), rule) for rule in ("", "a", "b:c")]
    assert len(set(keys)) == 3
    for key in keys:
        slot._late_answers[key] = MagicMock()
    deferred_approvals.note_call_approved(slot, _ask())
    assert not slot._late_answers


@pytest.mark.parametrize("mode", ["yolo", "trust"])
def test_a_modes_answer_ends_with_the_mode(mode: str) -> None:
    """While the mode is on it approves the call itself, before a kept answer is read."""
    row = {"cls": json.dumps({"resolved": mode})}
    slot = _ChatSlot("chat-1")
    for answered, kept in (("approved", False), ("approved_trust_reads", True)):
        answer = chat_runner._answer_kept(row, MagicMock(), answered, allowed=True)
        deferred_approvals.keep_late_answer(slot, "k", answer)
        assert (deferred_approvals.take_late_answer(slot, "k") is not None) is kept


def test_an_answer_nobody_used_in_time_is_dropped(monkeypatch: pytest.MonkeyPatch) -> None:
    slot = _ChatSlot("chat-1")
    clock = _deadline_clock(monkeypatch, monotonic_start=100.0)
    answer = deferred_approvals.LateAnswer("approved", True, "approved", False, False, "", 200.0)
    deferred_approvals.keep_late_answer(slot, "k", answer)
    clock.advance(100)
    assert deferred_approvals.take_late_answer(slot, "k") is None
    assert not slot._late_answers


def test_a_chat_keeps_a_bounded_number_of_late_answers(monkeypatch: pytest.MonkeyPatch) -> None:
    slot = _ChatSlot("chat-1")
    clock = _deadline_clock(monkeypatch, monotonic_start=100.0)
    most = deferred_approvals.LATE_ANSWERS_MAX
    deferred_approvals.keep_late_answer(slot, "short", _yes(expires_at=150.0))
    clock.advance(60)
    deferred_approvals.keep_late_answer(slot, "k0", _yes())
    assert list(slot._late_answers) == ["k0"], "past its hour: gone"
    for at in range(1, most):
        deferred_approvals.keep_late_answer(slot, f"k{at}", _yes())
    assert len(slot._late_answers) == most
    deferred_approvals.keep_late_answer(slot, "k0", _yes())
    deferred_approvals.keep_late_answer(slot, "last", _yes())
    assert len(slot._late_answers) == most
    assert "k1" not in slot._late_answers and {"k0", "last"} <= set(slot._late_answers)
    assert not any(kept.title for kept in slot._late_answers.values())


@pytest.mark.asyncio
@pytest.mark.parametrize("stopped", [False, True])
async def test_the_agent_hears_of_a_yes_dropped_before_its_turn_ended(
    prompts: list, monkeypatch: pytest.MonkeyPatch, stopped: bool
) -> None:
    clock = _deadline_clock(monkeypatch)

    def an_hour_on(ctx: TurnContext) -> None:
        clock.advance(deferred_approvals.LATE_ANSWER_TTL_SECS + 60)
        expires_at = clock.monotonic() + 60
        deferred_approvals.keep_late_answer(ctx.slot, "other", _yes(expires_at))
        assert list(ctx.slot._late_answers) == ["other"]
        if stopped:
            deferred_approvals.drop_late_answers(ctx.slot)

    await run_turn(_own_turn(events=[_ask(), _click(), Wait(1), Do(an_hour_on), _DONE]))
    assert len(prompts) == (0 if stopped else 1)


@pytest.mark.asyncio
async def test_a_second_question_that_looks_like_the_first_is_waited_for(prompts: list) -> None:
    """One call, asked about twice with the same tool and arguments: two paths it names."""
    record = await run_turn(
        _own_turn(
            events=[
                _click_later(5, _click()),
                _ask(call_id="c1"),
                _click_later(5 * _WAIT, _click("req-2")),
                _ask("req-2", call_id="c1"),
                _DONE,
            ]
        )
    )
    assert _answered(record, "approve_tool") == [("req-1", 5), ("req-2", 5 + 5 * _WAIT)]


@pytest.mark.asyncio
@pytest.mark.parametrize("reason", ["", "use staging"])
async def test_a_no_is_not_kept_once_it_was_passed_on(prompts: list, reason: str) -> None:
    kept: list[Any] = []
    record = await run_turn(
        _own_turn(
            events=[_ask(), _click_later(20, _click(approved=False, reason=reason)), _DONE],
            then=_own_turn(
                events=[Do(lambda ctx: kept.append(dict(ctx.slot._late_answers)) and None), _DONE],
                user_row=False,
            ),
        )
    )
    assert record.then is not None and kept == [{}]


@pytest.mark.asyncio
@pytest.mark.parametrize("approved", [True, False])
async def test_the_call_made_again_while_its_answered_card_closes(
    prompts: list, monkeypatch: pytest.MonkeyPatch, approved: bool
) -> None:
    """The close can wait on Slack: a yes is still the call's, and its hour already runs."""
    close = chat_runner._close_approval
    kept: list[float] = []
    slack_done = asyncio.Event()
    clock = _deadline_clock(monkeypatch, monotonic_start=100.0)

    async def slow_close(card: Any, *args: Any, **kwargs: Any) -> Any:
        closed = await close(card, *args, **kwargs)
        if card.request_id == "req-1":
            clock.advance(20)
            await slack_done.wait()
        return closed

    monkeypatch.setattr(chat_runner, "_close_approval", slow_close)
    look = Do(
        lambda ctx: kept.extend(had.expires_at for had in ctx.slot._late_answers.values()) and None
    )
    again: list[Any] = []
    record = await run_turn(
        _own_turn(
            events=[
                _ask(),
                _click(approved=approved),
                Wait(5),
                _ask("req-2"),
                Do(lambda ctx: again.append(_cards(ctx.slot)) and None),
                Do(lambda _ctx: slack_done.set()),
                Wait(1),
                look,
                _ask("req-3"),
                _DONE,
            ]
        )
    )
    drawn = [card["request_id"] for card in again[0]]
    approvals = [request for request, _ in _answered(record, "approve_tool")]
    if approved:
        assert drawn == ["req-1"], "no second card for a call a person just approved"
        assert approvals == ["req-3"]
        assert kept == [100.0 + deferred_approvals.LATE_ANSWER_TTL_SECS]
    else:
        assert drawn == ["req-1", "req-2"], "a no answers only its own card"
        assert approvals == []


@pytest.mark.asyncio
async def test_a_call_approved_another_way_drops_the_yes_of_a_card_still_closing() -> None:
    slot, row = _chat_with_a_card(1, 1)
    future = _leave_open(slot, row)
    entry = slot._deferred_approvals["req-1"]
    entry.key = deferred_approvals.call_key(_ask())
    future.set_result("approved")
    assert deferred_approvals.is_waiting(slot, entry.key)
    deferred_approvals.note_call_approved(slot, _ask())
    assert entry.answers is not slot._late_answers
    assert not deferred_approvals.is_waiting(slot, entry.key)
