"""A channel member's approval card stays open while its turn goes on.

The member's real turn (``channel._stream_task``) runs with a scripted provider; the person
answers through the member's waiting card, as the approve endpoint does.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from test_late_approvals import _request, _wait_for_a_card

from kiro_crew import channel_approval_card
from kiro_crew.channel import Channel, ChannelAgent, _stream_task
from kiro_crew.deny_notice import DENY_CAUSE_APPROVAL_DEFERRED
from kiro_crew.providers.base import EVENT_COMPLETE, EVENT_TEXT_CHUNK, LLMEvent
from kiro_crew.testing.wait import async_wait_until


@pytest.fixture(autouse=True)
def audit(_floor_monkeypatch) -> MagicMock:
    log = MagicMock()
    _wait_for_a_card(_floor_monkeypatch, 0.01)
    _floor_monkeypatch.setattr("kiro_crew.permission_floor.refusal_for", lambda event, **kw: None)
    _floor_monkeypatch.setattr("kiro_crew.sel.sel", lambda: log)
    _floor_monkeypatch.setattr("kiro_crew.name_grant.pin_human_approval", MagicMock())
    return log


class _Member:
    """One member's turn: *turns* lists the commands each of its prompts asks for."""

    def __init__(self, *turns: list[str]) -> None:
        self.turns = turns
        self.prompts: list[str] = []
        self.approved: list[str] = []
        self.rejected: list[str] = []
        self.yolo = False
        self.agent = ChannelAgent(
            id="a1", role="dev", agent_name="dev", task="", session_key="channel:c1:a1"
        )
        self.channel = Channel(id="c1", topic="t", _broadcast_fn=lambda _kind, _data: None)
        self.channel.members["a1"] = self.agent
        self.client = SimpleNamespace(
            stream=self._stream, approve_tool=self._approve, reject_tool=self._reject
        )

    async def _stream(self, prompt: str):
        self.prompts.append(prompt)
        number = len(self.prompts)
        for i, command in enumerate(self.turns[number - 1]):
            call = f"{command}|{number}.{i}"
            yield _request(command, request_id=call, tool_call_id=call)
        yield LLMEvent(kind=EVENT_TEXT_CHUNK, text=f"answer {number}")
        yield LLMEvent(kind=EVENT_COMPLETE, stop_reason="end_turn")

    async def _approve(self, request_id: str) -> bool:
        self.approved.append(request_id.partition("|")[0])
        return True

    async def _reject(self, request_id: str, **_kw) -> None:
        self.rejected.append(request_id.partition("|")[0])

    def start(self) -> asyncio.Task[str]:
        return asyncio.ensure_future(
            _stream_task(self.agent, self.channel, self.client, "go", is_yolo=lambda: self.yolo)
        )

    def cards(self) -> list[str]:
        return [
            (m.meta or {})["tool_title"].removeprefix("Running: ")
            for m in self.channel.messages
            if m.msg_type == "approval"
        ]

    def said(self) -> list[str]:
        return [m.content for m in self.channel.messages if m.msg_type == "progress"]

    async def went_on(self, calls: int, card: str) -> None:
        """*calls* calls were declined for now, and *card* is the one open card."""
        await async_wait_until(lambda: len(self.rejected) == calls and self.waits())
        await async_wait_until(lambda: bool(self.cards()))
        assert self.cards() == [card]

    async def shows(self, count: int) -> None:
        await async_wait_until(lambda: len(self.cards()) == count and self.waits())

    def waits(self) -> bool:
        future = self.agent._approval_future
        return future is not None and not future.done()

    def answer(self, decision: str) -> None:
        assert self.agent._approval_future is not None
        self.agent._approval_future.set_result(decision)


@pytest.mark.asyncio
async def test_the_member_goes_on_and_a_late_yes_runs_the_call_made_again_once(audit):
    member = _Member(["make deploy", "make deploy"], ["make deploy", "make deploy"], [])
    going = member.start()
    await member.went_on(2, "make deploy")  # the same call draws no second card
    await async_wait_until(lambda: member.said() == ["answer 1"])
    assert not going.done() and member.waits(), "the reply so far is out during the wait"
    member.answer("approved")
    await member.shows(2)
    assert member.approved == ["make deploy"], "a yes is for one call"
    assert "approved the call" in member.prompts[1] and "make deploy" in member.prompts[1]
    await async_wait_until(lambda: len(member.rejected) == 3)
    member.answer("rejected")
    await going
    assert "rejected" in member.prompts[2] and member.approved == ["make deploy"]
    assert member.said() == ["answer 1", "answer 2", "answer 3"]
    reasons = [
        (c.kwargs["outcome"], (c.kwargs.get("metadata") or {}).get("reason"))
        for c in audit.log_tool_invocation.call_args_list
    ]
    assert reasons.count(("rejected", DENY_CAUSE_APPROVAL_DEFERRED)) == 3
    late = {"reason": "answered_late", "human_decision": "approved"}
    assert late in [c.kwargs.get("metadata") for c in audit.log_tool_invocation.call_args_list]
    assert ("approved", "answered_late") in reasons and ("rejected", "answered_late") in reasons


@pytest.mark.asyncio
async def test_a_second_call_shows_its_card_once_the_first_is_answered():
    member = _Member(["make a", "make b"], [], [])
    going = member.start()
    await member.went_on(2, "make a")  # the endpoint answers the member, not a card
    member.answer("rejected")
    await member.shows(2)
    assert member.cards() == ["make a", "make b"]
    assert member.agent._pending_approval_command == "make b"
    member.answer("rejected")
    await going
    assert not member.approved


@pytest.mark.asyncio
@pytest.mark.parametrize("by", ["trust", "yolo", "base"])
async def test_a_grant_given_on_the_first_card_answers_the_waiting_call_with_no_card(
    by, _floor_monkeypatch
):
    async def _vouched(_command, **_kw):
        return None

    _floor_monkeypatch.setattr("kiro_crew.name_grant.refusal_for_command_off_loop", _vouched)
    member = _Member(["make a", "make b"], ["make a"], [])
    going = member.start()
    await member.went_on(2, "make a")
    if by == "yolo":  # as the mode sweep does
        member.yolo, member.agent._approval_answered_by = True, "yolo"
    elif by == "base":  # as the approve endpoint does
        member.agent._trusted_bases.add("make")
    member.answer("trust" if by == "trust" else "approved")
    await going
    assert member.cards() == ["make a"]
    assert member.approved == ["make a"] and "make b" in "".join(member.prompts[1:])
    assert member.channel.trusted is (by == "trust")


@pytest.mark.asyncio
@pytest.mark.parametrize("by", ["trust", "base"])
async def test_a_held_call_that_waited_for_a_card_still_shows_its_own(by, _floor_monkeypatch):
    async def _vouched(_command, **_kw):
        return None

    _floor_monkeypatch.setattr("kiro_crew.name_grant.refusal_for_command_off_loop", _vouched)
    _floor_monkeypatch.setattr(
        "kiro_crew.mate_held_rules.held_for",
        lambda event, **_kw: ["a limit"] if "make b" in str(event.raw_tool_params) else [],
    )
    member = _Member(["make a", "make b"], [], [])
    going = member.start()
    await member.went_on(2, "make a")
    if by == "base":
        member.agent._trusted_bases.add("make")
    member.answer("trust" if by == "trust" else "approved")
    await member.shows(2)
    assert member.cards() == ["make a", "make b"] and not member.approved
    member.answer("rejected")
    await going


@pytest.mark.asyncio
async def test_a_call_a_grant_approves_meanwhile_closes_its_card():
    member = _Member(["make a", "make a"])
    # The second request comes after a teammate trusted the channel elsewhere.
    asked = member.client.reject_tool

    async def _reject(request_id: str, **kw) -> None:
        await asked(request_id, **kw)
        member.channel.trusted = True

    member.client.reject_tool = _reject
    await member.start()
    assert member.approved == ["make a"] and len(member.prompts) == 1
    assert member.agent._approval_future is None, "nothing is left to answer"


@pytest.mark.asyncio
async def test_a_dismissed_member_leaves_no_open_card():
    member = _Member(["make a"])
    going = member.start()
    await async_wait_until(lambda: bool(member.rejected))
    going.cancel()
    await asyncio.wait({going})
    await async_wait_until(lambda: member.agent._approval_future is None)
    assert going.cancelled() and member.agent._pending_approval_command == ""


@pytest.mark.asyncio
async def test_a_turn_that_fails_leaves_no_open_card():
    member = _Member(["make a"])
    stream = member.client.stream

    async def _breaks(prompt: str):
        async for event in stream(prompt):
            if event.kind == EVENT_COMPLETE:
                await member.shows(1)
                raise RuntimeError("the backend went away")
            yield event

    member.client.stream = _breaks
    await member.start()
    await async_wait_until(lambda: member.agent._approval_future is None)
    assert member.cards() == ["make a"] and len(member.prompts) == 1


@pytest.mark.asyncio
async def test_a_card_nobody_answers_ends_the_wait(monkeypatch, audit):
    monkeypatch.setattr(
        channel_approval_card, "_APPROVAL_TIMEOUT_SECS", 0.05  # flake-ok: nobody answers it
    )
    member = _Member(["make a"], [])
    await member.start()
    assert "Nobody answered" in member.prompts[1] and not member.approved
    assert audit.log_tool_invocation.call_args_list[-1].kwargs["metadata"] == {
        "reason": "approval_expired"
    }


@pytest.mark.asyncio
async def test_a_window_the_operator_chose_is_waited_in_the_turn(monkeypatch):
    monkeypatch.setattr(
        "kiro_crew.dashboard.deferred_approvals.foreground_secs", lambda window: window
    )
    member = _Member(["make a"])
    going = member.start()
    await member.shows(1)
    assert not member.rejected
    member.answer("approved")
    await going
    assert member.approved == ["make a"] and len(member.prompts) == 1


@pytest.mark.asyncio
async def test_each_card_has_a_name_of_its_own_and_only_the_open_one_is_waited_on():
    member = _Member(["make a", "make b"], [], [])
    going = member.start()
    await member.went_on(2, "make a")
    first = member.agent._pending_approval_id
    member.answer("rejected")
    await member.shows(2)
    second = member.agent._pending_approval_id
    named = [m.meta["approval_id"] for m in member.channel.messages if m.msg_type == "approval"]
    assert first and first != second and named == [first, second]
    member.answer("rejected")
    await going
    assert member.agent._pending_approval_id == ""


@pytest.mark.asyncio
@pytest.mark.parametrize("by", ["person", "yolo"])
async def test_only_a_persons_answer_pins_the_program_and_is_audited_as_one(
    by, monkeypatch, audit, _floor_monkeypatch
):
    pinned = MagicMock()
    monkeypatch.setattr("kiro_crew.name_grant.pin_human_approval", pinned)
    _wait_for_a_card(_floor_monkeypatch, 30)
    member = _Member(["make a"])
    going = member.start()
    await member.shows(1)
    if by == "yolo":  # as the mode sweep does
        member.agent._approval_answered_by = "yolo"
    member.answer("approved")
    await going
    assert member.approved == ["make a"]
    said = [c.kwargs.get("metadata") or {} for c in audit.log_tool_invocation.call_args_list]
    if by == "yolo":
        assert not pinned.called and {"answered_by": "yolo"} in said
        assert not any("human_decision" in row for row in said)
    else:
        assert pinned.call_count == 1 and {"human_decision": "approved"} in said
