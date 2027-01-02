"""A reason typed with Reject on a channel approval card reaches the model.

The approve endpoint takes the reason only with a rejection, refuses it (before
any side effect) when it is not text or is over the cap, and keeps it on the agent
just before it settles the pending Future; a click on a card that is over keeps it
nowhere. The card takes it with the answer, only for a request that takes one
(``AcpEvent.takes_rejection_reason``, which the card's meta tells the page): on
time it rides the reject, and after the member went on, the late answer the member
is told quotes it. With no reason, both sides behave as they did before.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from test_channel_late_approvals import _Member
from test_late_approvals import _request, _wait_for_a_card

from kiro_crew.dashboard.handlers_channel import api_channel_approve_agent
from kiro_crew.providers.base import EVENT_COMPLETE, EVENT_TEXT_CHUNK, LLMEvent
from kiro_crew.rejection_reason import REJECTION_REASON_MAX_CHARS
from kiro_crew.testing.wait import async_wait_until


def _pending_agent():
    agent = MagicMock()
    agent.id = "a1"
    agent.session_key = "channel:ch1:a1"
    agent._pending_approval_command = ""
    agent._pending_approval_id = "c2"  # the open card's id, which the page sends back
    agent._rejection_reason = ""
    agent._trusted_commands = set()
    agent._approval_future = asyncio.get_running_loop().create_future()
    return agent


async def _approve(body: dict, agent):
    ch = MagicMock(id="ch1", members={"a1": agent}, trusted=False)
    request = MagicMock()
    request.get = {}.get  # no claims: a caller with no app claim
    request.match_info = {"id": "ch1", "aid": "a1"}
    request.json = AsyncMock(return_value=body)
    request.app = {"state": MagicMock()}
    with (
        patch(
            "kiro_crew.dashboard.handlers_channel._mgr",
            return_value=MagicMock(get=MagicMock(return_value=ch)),
        ),
        patch("kiro_crew.dashboard.handlers_channel.sel", return_value=MagicMock()),
    ):
        return await api_channel_approve_agent(request)


class TestApproveEndpoint:
    @pytest.mark.asyncio
    async def test_a_rejection_keeps_its_cleaned_reason_before_the_future_settles(self):
        agent = _pending_agent()
        seen: list[str] = []
        agent._approval_future.add_done_callback(lambda _f: seen.append(agent._rejection_reason))
        body = {"action": "rejected", "reason": "  list /var\u0007 instead ", "approval_id": "c2"}
        resp = await _approve(body, agent)
        assert resp.status == 200
        assert agent._approval_future.result() == "rejected"
        # The waiter the settlement wakes runs after the endpoint returns, and finds it.
        await asyncio.sleep(0)
        assert seen == ["list /var instead"]

    @pytest.mark.asyncio
    async def test_a_rejection_with_no_reason_keeps_none(self):
        agent = _pending_agent()
        resp = await _approve({"action": "rejected", "approval_id": "c2"}, agent)
        assert resp.status == 200
        assert agent._approval_future.result() == "rejected"
        assert agent._rejection_reason == ""

    @pytest.mark.parametrize(
        "body",
        [
            {"action": "approved", "reason": "why"},
            {"action": "trust", "reason": "why"},
            {"action": "rejected", "reason": "r" * (REJECTION_REASON_MAX_CHARS + 1)},
            {"action": "rejected", "reason": ["not", "text"]},
        ],
        ids=["approve", "trust", "over-cap", "not-text"],
    )
    @pytest.mark.asyncio
    async def test_a_reason_it_cannot_send_is_refused_before_any_side_effect(self, body):
        agent = _pending_agent()
        resp = await _approve({**body, "approval_id": "c2"}, agent)
        assert resp.status == 400
        assert json.loads(resp.body)["code"] == "invalid_rejection_reason"
        assert not agent._approval_future.done()
        assert agent._rejection_reason == ""

    @pytest.mark.parametrize(
        "body",
        [
            {"action": "rejected", "reason": "list /var instead", "approval_id": "c1"},
            {"action": "rejected", "reason": "list /var instead"},
        ],
        ids=["earlier-card", "card-with-no-id"],
    )
    @pytest.mark.asyncio
    async def test_a_reason_from_a_card_that_is_over_is_kept_nowhere(self, body):
        # Card c1 was answered and the agent then posted c2 for its next call: c1's
        # Reject, still open in another reader's view, must not settle c2's call.
        agent = _pending_agent()
        resp = await _approve(body, agent)
        assert resp.status == 400
        assert json.loads(resp.body)["code"] == "approval_superseded"
        assert not agent._approval_future.done()
        assert agent._rejection_reason == ""


@pytest.fixture
def room(_floor_monkeypatch: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    """What a member's real turn needs here, as in ``test_channel_late_approvals``."""
    _floor_monkeypatch.setattr("kiro_crew.permission_floor.refusal_for", lambda event, **kw: None)
    _floor_monkeypatch.setattr("kiro_crew.sel.sel", lambda: MagicMock())
    _floor_monkeypatch.setattr("kiro_crew.name_grant.pin_human_approval", MagicMock())
    return _floor_monkeypatch


class _Asker(_Member):
    """A member whose calls take a reason or not, with what each reject carried."""

    def __init__(self, *turns: list[str], takes_reason: bool) -> None:
        super().__init__(*turns)
        self.takes_reason = takes_reason
        self.reject_kwargs: list[dict[str, Any]] = []

    async def _stream(self, prompt: str):
        self.prompts.append(prompt)
        number = len(self.prompts)
        for i, command in enumerate(self.turns[number - 1]):
            call = f"{command}|{number}.{i}"
            yield _request(
                command,
                request_id=call,
                tool_call_id=call,
                takes_rejection_reason=self.takes_reason,
            )
        yield LLMEvent(kind=EVENT_TEXT_CHUNK, text=f"answer {number}")
        yield LLMEvent(kind=EVENT_COMPLETE, stop_reason="end_turn")

    async def _reject(self, request_id: str, **kw: Any) -> None:
        self.reject_kwargs.append(kw)
        await super()._reject(request_id, **kw)

    def reject_with(self, reason: str) -> None:
        """Answer the open card as the approve endpoint answers a Reject with *reason*."""
        self.agent._rejection_reason = reason
        self.answer("rejected")

    def meta(self) -> dict[str, str]:
        (meta,) = [m.meta for m in self.channel.messages if m.msg_type == "approval"]
        return meta


async def _on_time(room: pytest.MonkeyPatch, reason: str, *, takes_reason: bool) -> _Asker:
    _wait_for_a_card(room, 30)
    member = _Asker(["make deploy"], takes_reason=takes_reason)
    going = member.start()
    await async_wait_until(member.waits)
    member.reject_with(reason)
    await going
    return member


class TestTheCard:
    @pytest.mark.asyncio
    async def test_the_reason_rides_the_reject_where_the_request_takes_one(self, room):
        member = await _on_time(room, "read docs/ instead", takes_reason=True)
        assert member.reject_kwargs == [{"reason": "read docs/ instead"}]
        assert member.meta()["rejection_reason_accepted"] == "1"
        assert member.agent._rejection_reason == ""

    @pytest.mark.asyncio
    async def test_a_request_that_takes_no_reason_keeps_the_bare_reject_and_meta(self, room):
        member = await _on_time(room, "read docs/ instead", takes_reason=False)
        assert member.reject_kwargs == [{}]
        assert "rejection_reason_accepted" not in member.meta()

    @pytest.mark.asyncio
    async def test_an_empty_reason_is_the_bare_reject(self, room):
        member = await _on_time(room, "", takes_reason=True)
        assert member.reject_kwargs == [{}]

    @pytest.mark.parametrize("takes_reason", [True, False], ids=["takes-one", "takes-none"])
    @pytest.mark.asyncio
    async def test_a_late_reject_quotes_its_reason_only_where_the_request_takes_one(
        self, room, takes_reason
    ):
        _wait_for_a_card(room, 0.01)
        member = _Asker(["make deploy"], [], takes_reason=takes_reason)
        going = member.start()
        await member.went_on(1, "make deploy")  # its reject went out: declined for now
        member.reject_with("use the staging target")
        await going
        told = member.prompts[1]
        assert "rejected the call" in told
        assert ("They wrote: use the staging target" in told) is takes_reason
        assert all("use the staging target" not in str(kw) for kw in member.reject_kwargs)
        assert member.agent._rejection_reason == ""
