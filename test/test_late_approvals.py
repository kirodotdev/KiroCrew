"""A sub-agent's approval card stays open while the run goes on, and its answer is used once.

The run is driven for real (``SubagentManager._run_impl``'s turn) with a scripted provider;
the person is a future the approver waits on.
"""

from __future__ import annotations

import asyncio
import functools
import threading
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from kiro_crew import late_approvals, subagent, tool_permission
from kiro_crew.agent_sdk import background_settle
from kiro_crew.agent_sdk.spec_hooks import TurnSpecHooks
from kiro_crew.dashboard import (
    approval_posture,
    child_deny_override,
    deferred_approvals,
    deny_override,
)
from kiro_crew.deny_notice import DENY_CAUSE_APPROVAL_DEFERRED
from kiro_crew.execution_context import execution_for_store
from kiro_crew.hooks import TOOL_ALLOW, TOOL_DENY, ToolHookResult
from kiro_crew.late_approvals import ApprovalDeferred, LateApprovals
from kiro_crew.llm_helpers import note_approval_expired
from kiro_crew.providers.base import (
    EVENT_COMPLETE,
    EVENT_PERMISSION_REQUEST,
    EVENT_TEXT_CHUNK,
    LLMEvent,
)
from kiro_crew.subagent import SubagentInfo, SubagentManager
from kiro_crew.subagent_manager import limit_bail, turn_support, usage_row
from kiro_crew.testing.wait import async_wait_until
from kiro_crew.tool_permission import Answer, Ask, Refusal

pytestmark = pytest.mark.usefixtures("close_subagent_managers")


def _wait_for_a_card(patch, secs: float) -> None:
    patch.setattr(deferred_approvals, "APPROVAL_FOREGROUND_SECS", secs)


def _read_the_window_by(patch, read) -> None:
    patch.setattr(deferred_approvals, "foreground_secs", read)


@pytest.fixture(autouse=True)
def _short_wait(_floor_monkeypatch):
    _wait_for_a_card(_floor_monkeypatch, 0.01)


def _request(command: str = "make deploy", **fields) -> LLMEvent:
    marks = {
        "kind": EVENT_PERMISSION_REQUEST,
        "title": f"Running: {command}",
        "request_id": "r1",
        "tool_call_id": "t1",
        "tool_name": "execute_bash",
        "is_shell": True,
        "shell_classified": True,
        "raw_params_trusted": True,
        "child_calls_marked": True,
        "raw_tool_params": {"command": command},
        "tool_input": command,
    }
    return LLMEvent(**{**marks, **fields})  # type: ignore[arg-type]


# ── The open cards of one run ────────────────────────────────────────────────


class _Person:
    """An approver whose person answers when the test says so."""

    def __init__(self) -> None:
        self.asked = 0
        self.closed = 0
        self.answers: list[asyncio.Future[Answer]] = []
        self.asked_in: asyncio.Task | None = None

    async def __call__(self) -> Answer:
        self.asked += 1
        self.asked_in = asyncio.current_task()
        answer = asyncio.get_running_loop().create_future()
        self.answers.append(answer)
        try:
            return await answer
        except asyncio.CancelledError:
            self.closed += 1
            raise


def _late(authority=lambda: "") -> tuple[LateApprovals, list[bool]]:
    waits: list[bool] = []
    return LateApprovals(waiting=waits.append, authority=authority), waits


async def _ask(late: LateApprovals, person, event=None, kind="card", client=None) -> Answer:
    return await late.ask(
        event or _request(), client, kind, person, lambda a: a.approved and not a.by_host
    )


@pytest.mark.asyncio
async def test_a_yes_that_comes_late_is_used_once_by_the_same_call():
    late, waits = _late()
    person = _Person()
    with pytest.raises(ApprovalDeferred):
        await _ask(late, person)
    assert waits == [False]
    with pytest.raises(ApprovalDeferred):
        await _ask(late, person)
    assert person.asked == 1, "the same call must not draw a second card"
    person.answers[0].set_result(Answer(approved=True))
    told = await late.next_prompt()
    assert told is not None and "approved the call" in told and "make deploy" in told
    assert (await _ask(late, person, _request(tool_call_id="t2"))).approved
    assert person.asked == 1
    with pytest.raises(ApprovalDeferred):
        await _ask(late, person, _request(tool_call_id="t3"))
    assert person.asked == 2, "a yes is for one call"
    late.close()


@pytest.mark.asyncio
async def test_another_call_does_not_take_the_yes():
    late, _ = _late()
    person = _Person()
    with pytest.raises(ApprovalDeferred):
        await _ask(late, person)
    person.answers[0].set_result(Answer(approved=True))
    await late.next_prompt()
    for other in (_request("make destroy"), _request()):
        kind = "card" if other.raw_tool_params["command"] == "make destroy" else "card|limit"
        with pytest.raises(ApprovalDeferred):
            await _ask(late, person, other, kind)
    assert person.asked == 3
    late.close()


@pytest.mark.asyncio
async def test_a_yes_is_not_used_once_another_persons_text_reached_the_run():
    whose = ["owner"]
    late, _ = _late(lambda: whose[0])
    person = _Person()
    with pytest.raises(ApprovalDeferred):
        await _ask(late, person)
    person.answers[0].set_result(Answer(approved=True))
    await late.next_prompt()
    whose[0] = "mixed"
    with pytest.raises(ApprovalDeferred):
        await _ask(late, person)
    assert person.asked == 2
    late.close()


@pytest.mark.asyncio
async def test_an_old_yes_draws_a_new_card(monkeypatch):
    late, _ = _late()
    person = _Person()
    with pytest.raises(ApprovalDeferred):
        await _ask(late, person)
    monkeypatch.setattr(deferred_approvals, "LATE_ANSWER_TTL_SECS", -1.0)  # flake-ok: already over
    person.answers[0].set_result(Answer(approved=True))
    await late.next_prompt()
    with pytest.raises(ApprovalDeferred):
        await _ask(late, person)
    assert person.asked == 2
    late.close()


@pytest.mark.asyncio
async def test_a_mode_turned_on_leaves_no_yes_behind():
    late, _ = _late()
    asked = []
    swept = asyncio.Event()

    async def approver() -> Answer:
        asked.append(1)
        await swept.wait()
        late_approvals.note_answered_by_mode()
        return Answer(approved=True)

    with pytest.raises(ApprovalDeferred):
        await _ask(late, approver)
    swept.set()
    told = await late.next_prompt() or ""
    assert "is allowed now" in told and "person" not in told
    swept.clear()
    with pytest.raises(ApprovalDeferred):
        await _ask(late, approver)
    assert len(asked) == 2
    late.close()


@pytest.mark.asyncio
async def test_a_session_yes_on_another_card_leaves_no_yes_behind(monkeypatch):
    from kiro_crew.dashboard import answering_mode, session_approvals

    monkeypatch.setattr(answering_mode, "chat_trusts", lambda slot, granted: True)
    late, _ = _late()
    chat = SimpleNamespace(_session_approvals=set())
    cards = []

    async def approver() -> Answer:
        answer = asyncio.get_running_loop().create_future()
        cards.append(answer)
        settle = functools.partial(answer.set_result, Answer(approved=True))
        with session_approvals.answered_with(chat, ["limit:a"], settle):
            return await answer

    with pytest.raises(ApprovalDeferred):
        await _ask(late, approver)
    session_approvals.remember(chat, ["limit:a"])
    assert "is allowed now" in (await late.next_prompt() or "")
    chat._session_approvals = set()  # Trust ended, and with it what was allowed under it
    with pytest.raises(ApprovalDeferred):
        await _ask(late, approver)
    assert len(cards) == 2
    late.close()


@pytest.mark.parametrize("answered_first", [True, False])
@pytest.mark.asyncio
async def test_each_steer_by_somebody_else_ends_the_yeses_asked_for_before_it(answered_first):
    late, _ = _late()
    info = SimpleNamespace(_deny_follows_chat_mode=False, _late_approvals=late)
    state = SimpleNamespace(subagents=SimpleNamespace(_agents={"a1": info}))
    person = _Person()
    with pytest.raises(ApprovalDeferred):
        await _ask(late, person)
    steps = [
        lambda: person.answers[0].set_result(Answer(approved=True)),
        lambda: deny_override.stop_following_chat_mode(state, "a1"),
    ]
    for step in steps if answered_first else reversed(steps):
        step()
    await late.next_prompt()
    with pytest.raises(ApprovalDeferred):
        await _ask(late, person)
    assert person.asked == 2
    late.close()


def test_every_card_a_mode_answers_is_marked():
    state = SimpleNamespace(_pending_approvals={"a": {"source": "subagent"}})
    approval_posture.note_mode_answer(state, "a", "trust")
    assert not approval_posture.was_mode_answered(state, "b")
    assert approval_posture.was_mode_answered(state, "a")
    assert not approval_posture.was_mode_answered(state, "a")


@pytest.mark.parametrize(
    "answer, says",
    [
        ({}, "rejected the call"),
        ({"expired": True, "by_host": True}, "Nobody answered the call"),
        ({"by_host": True}, "Not the user: Kiro Crew refused"),
        (
            {"expired": True, "cause": "approval_undeliverable"},
            "approval prompt could not be delivered",
        ),
        (
            {"by_host": True, "cause": "answer_failed"},
            "failed while it carried out the person's approval",
        ),
        (RuntimeError("the approver broke"), "Reason: asking for approval failed"),
    ],
)
@pytest.mark.asyncio
async def test_a_no_and_an_expiry_are_told_and_approve_nothing(answer, says):
    late, _ = _late()
    person = _Person()
    with pytest.raises(ApprovalDeferred):
        await _ask(late, person)
    if isinstance(answer, dict):
        person.answers[0].set_result(Answer(approved=False, **answer))
    else:
        person.answers[0].set_exception(answer)
    assert says in (await late.next_prompt() or "")
    assert await late.next_prompt() is None
    with pytest.raises(ApprovalDeferred):
        await _ask(late, person)
    assert person.asked == 2
    late.close()


@pytest.mark.asyncio
async def test_a_yes_told_in_the_turn_is_told_again_only_when_unused():
    late, _ = _late()
    person = _Person()
    client = SimpleNamespace(supports_refusal_steer=True, steer=AsyncMock(return_value=True))
    for used in (True, False):
        with pytest.raises(ApprovalDeferred):
            await _ask(late, person, client=client)
        person.answers[-1].set_result(Answer(approved=True))
        await async_wait_until(lambda: client.steer.await_count == 1)
        client.steer.reset_mock()
        if used:
            assert (await _ask(late, person, client=client)).approved
            assert await late.next_prompt() is None
        else:
            assert "approved the call" in (await late.next_prompt() or "")
            assert await late.next_prompt() is None
    late.close()


@pytest.mark.asyncio
async def test_a_call_approved_by_another_route_closes_its_card():
    late, _ = _late()
    person = _Person()
    with pytest.raises(ApprovalDeferred):
        await _ask(late, person)
    late.note_approved(_request("something else"), None)
    assert late._cards
    late.note_approved(_request(), None)
    await async_wait_until(lambda: person.closed == 1)
    assert await late.next_prompt() is None


@pytest.mark.asyncio
async def test_the_wait_at_the_turns_end_is_marked_and_ending_the_run_closes_the_card():
    late, waits = _late()
    person = _Person()
    with pytest.raises(ApprovalDeferred):
        await _ask(late, person)
    ending = asyncio.ensure_future(late.next_prompt())
    await async_wait_until(lambda: waits[-1] is True)
    ending.cancel()
    await asyncio.wait({ending})
    assert waits[-1] is False
    late.close()
    await async_wait_until(lambda: person.closed == 1)


@pytest.mark.asyncio
async def test_a_stop_during_the_short_wait_closes_the_card(monkeypatch):
    _wait_for_a_card(monkeypatch, 60.0)
    late, _ = _late()
    person = _Person()
    asking = asyncio.ensure_future(_ask(late, person))
    await async_wait_until(lambda: person.asked == 1)
    asking.cancel()
    await asyncio.wait({asking})
    await async_wait_until(lambda: person.closed == 1)


@pytest.mark.parametrize(
    "fields",
    [
        {"raw_params_trusted": False},
        {"child_calls_marked": False},
        {"sub_session_id": "native-child"},
    ],
)
@pytest.mark.asyncio
async def test_a_call_that_cannot_be_named_waits_its_card_out(fields):
    late, _ = _late()
    person = _Person()
    asking = asyncio.ensure_future(_ask(late, person, _request(**fields)))
    await async_wait_until(lambda: person.asked == 1)
    assert person.asked_in is asking, "the call itself waits; its card has no task of its own"
    person.answers[0].set_result(Answer(approved=True))
    assert (await asking).approved


@pytest.mark.asyncio
async def test_the_config_is_read_off_the_event_loop(monkeypatch):
    read_in = []

    def window(whole: float) -> float:
        read_in.append(threading.current_thread())
        return whole

    _read_the_window_by(monkeypatch, window)
    late, _ = _late()
    person = _Person()
    asking = asyncio.ensure_future(_ask(late, person))
    await async_wait_until(lambda: person.asked == 1)
    person.answers[0].set_result(Answer(approved=True))
    await asking
    assert read_in and threading.current_thread() not in read_in


def test_closing_a_card_the_run_went_on_from_does_not_end_its_wait_at_another():
    from kiro_crew.subagent_manager.run import _ApprovalPrompt, _late_approvals_of

    info = SubagentInfo(
        execution_context=execution_for_store(""), id="a1", task="t", parent_session_key=""
    )
    info._late_approvals = _late_approvals_of(info)
    prompt = _ApprovalPrompt(MagicMock(), info)
    first = prompt.opened(Ask(_request(), MagicMock(), "k"))
    info._late_approvals.held_at = None
    second = prompt.opened(Ask(_request("make other"), MagicMock(), "k"))
    prompt.closed(first, "approved", "", "")
    assert info._awaiting_approval, "the run still waits at the second card"
    prompt.closed(second, "approved", "", "")
    assert not info._awaiting_approval


@pytest.mark.asyncio
async def test_a_window_the_owner_chose_is_waited_out(monkeypatch):
    _read_the_window_by(monkeypatch, lambda whole: whole)
    late, _ = _late()
    person = _Person()
    asking = asyncio.ensure_future(_ask(late, person))
    await async_wait_until(lambda: person.asked == 1)
    assert person.asked_in is asking, "the call itself waits; its card has no task of its own"
    person.answers[0].set_result(Answer(approved=False))
    assert not (await asking).approved


@pytest.mark.asyncio
async def test_the_yeses_a_call_already_had_are_kept_when_its_next_card_is_put_off():
    """A command can break a rule and meet a held limit: a yes to each, then it runs."""
    late, _ = _late()
    person = _Person()
    for kind in ("rule|a", "rule|a", "card|b"):
        try:
            await _ask(late, person, kind=kind)
        except ApprovalDeferred:
            person.answers[-1].set_result(Answer(approved=True))
            await late.next_prompt()
    assert person.asked == 2
    assert (await _ask(late, person, kind="rule|a")).approved
    assert (await _ask(late, person, kind="card|b")).approved
    assert person.asked == 2
    late.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("answer", [Answer(approved=False), Answer(approved=False, expired=True)])
async def test_a_no_to_a_calls_next_card_ends_the_yeses_it_had(answer):
    late, _ = _late()
    person = _Person()
    with pytest.raises(ApprovalDeferred):
        await _ask(late, person, kind="rule|a")
    person.answers[0].set_result(Answer(approved=True))
    await late.next_prompt()
    assert (await _ask(late, person, kind="rule|a")).approved
    with pytest.raises(ApprovalDeferred):
        await _ask(late, person, kind="card|b")
    with pytest.raises(ApprovalDeferred):  # its card is open: nothing is asked twice
        await _ask(late, person, kind="rule|a")
    assert person.asked == 2
    person.answers[1].set_result(answer)
    await late.next_prompt()
    with pytest.raises(ApprovalDeferred):
        await _ask(late, person, kind="rule|a")
    assert person.asked == 3
    late.close()


@pytest.mark.asyncio
async def test_a_yes_waiting_on_the_next_card_ends_when_its_call_is_approved_another_way():
    late, _ = _late()
    person = _Person()
    at_once = AsyncMock(return_value=Answer(approved=True))
    assert (await _ask(late, at_once, _request("a"), kind="rule|a")).approved
    with pytest.raises(ApprovalDeferred):
        await _ask(late, person, _request("folder"), kind="card")
    (card,) = late._cards
    assert len(card.earlier) == 1
    late.note_approved(_request("a"), None)
    assert late._cards == [card] and not card.earlier
    late.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("in_turn", [True, False])
@pytest.mark.parametrize(
    "said, kept",
    [
        (Answer(approved=False), False),
        (Answer(approved=False, expired=True), True),
        (Answer(approved=False, by_host=True), True),
    ],
)
async def test_only_a_persons_no_ends_the_yeses_kept_for_its_call(in_turn, said, kept, monkeypatch):
    late, _ = _late()
    person = _Person()
    for command in ("make deploy", "make docs"):
        with pytest.raises(ApprovalDeferred):
            await _ask(late, person, _request(command), kind="card|a")
        person.answers[-1].set_result(Answer(approved=True))
        await async_wait_until(lambda: not late._cards)
    if in_turn:
        _wait_for_a_card(monkeypatch, 30)
        assert not (await _ask(late, AsyncMock(return_value=said), kind="card|b")).approved
        _wait_for_a_card(monkeypatch, 0.01)
    else:
        with pytest.raises(ApprovalDeferred):
            await _ask(late, person, kind="card|b")
        person.answers[-1].set_result(said)
        await async_wait_until(lambda: not late._cards)
    asked = person.asked
    told = await late.next_prompt() or ""
    assert told.count("approved the call") == 1 + kept, "a yes that ended is told no more"
    if kept:
        assert (await _ask(late, person, kind="card|a")).approved
    else:
        with pytest.raises(ApprovalDeferred):
            await _ask(late, person, kind="card|a")
    assert person.asked == asked + (not kept)
    assert (await _ask(late, person, _request("make docs"), kind="card|a")).approved
    late.close()


# ── The ladder ───────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_a_late_yes_to_a_deny_rule_marks_the_call_made_again_as_the_first(monkeypatch):
    offered = ["push"]
    monkeypatch.setattr(child_deny_override, "offered_key", lambda tier, reason: offered[0])
    late, _ = _late()
    allow = asyncio.Event()
    asked = []

    async def deny_pass(ask, refusal):
        asked.append(1)
        await allow.wait()
        ask.deny_waived_by_person = True
        ask.deny_waiver_scope = "session"
        ask.deny_kinds = frozenset({"deny:push"})
        ask.deny_commit = lambda: True
        return frozenset({"push"})

    policy = SimpleNamespace(late=late, deny_pass=deny_pass)
    refusal = Refusal.host("hook_deny", "no push", "policy")
    wire = SimpleNamespace(client=None)
    with pytest.raises(ApprovalDeferred):
        await tool_permission._pass_rule(Ask(_request(), wire, "k"), policy, refusal)
    allow.set()
    await async_wait_until(lambda: bool(late._yeses))
    kept = [yes.answer for yes in late._yeses.values()]
    assert not any(isinstance(held, Ask) for one in kept for held in vars(one).values())
    await late.next_prompt()
    again = Ask(_request(), wire, "k")
    assert await tool_permission._pass_rule(again, policy, refusal) == {"push"}
    assert len(asked) == 1
    assert again.deny_waived_by_person and again.deny_waiver_scope == "session"
    assert again.deny_kinds == {"deny:push"} and again.deny_commit is not None

    # The owner turns overrides off between the yes and the call made again.
    allow.clear()
    with pytest.raises(ApprovalDeferred):
        later = Ask(_request(tool_call_id="t2"), wire, "k")
        await tool_permission._pass_rule(later, policy, refusal)
    allow.set()
    await late.next_prompt()
    offered[0] = None
    refused = Ask(_request(), wire, "k")
    assert await tool_permission._pass_rule(refused, policy, refusal) == frozenset()
    assert not refused.deny_waived_by_person and refused.deny_commit is None
    late.close()


def test_what_a_card_asks_for_is_told_apart_whatever_the_limits_say():
    named = tool_permission.asked_for
    assert named("card", "a|b") != named("card", "a", "b")
    assert len(named("rule", "x" * 9999)) == len(named("card"))


@pytest.mark.asyncio
async def test_a_deny_rules_card_nobody_answered_is_told_so():
    late, _ = _late()
    over = asyncio.Event()

    async def deny_pass(ask, refusal):
        await over.wait()
        note_approval_expired()
        return frozenset()

    policy = SimpleNamespace(late=late, deny_pass=deny_pass)
    wire = SimpleNamespace(client=None)
    refusal = Refusal.host("hook_deny", "no push", "policy")
    with pytest.raises(ApprovalDeferred):
        await tool_permission._pass_rule(Ask(_request(), wire, "k"), policy, refusal)
    over.set()
    assert "Nobody answered the call" in (await late.next_prompt() or "")


# ── A whole run ──────────────────────────────────────────────────────────────


class _Provider:
    """Asks for the same call in each of the first *asks* prompts, then answers."""

    supports_refusal_steer = False

    def __init__(self, asks: int, *, completes: bool = True) -> None:
        self.prompts: list[str] = []
        self.approved = 0
        self.rejected = 0
        self.last_prompt_stats = None
        self._asks = asks
        self._completes = completes

    @property
    def cwd(self) -> str:
        return ""

    async def start(self) -> None:
        pass

    async def shutdown(self) -> None:
        pass

    def context_usage_pct(self) -> float:
        return 0.0

    async def stream(self, message: str, **_kw):
        self.prompts.append(str(message))
        if len(self.prompts) <= self._asks:
            yield _request(tool_call_id=f"t{len(self.prompts)}")
        yield LLMEvent(kind=EVENT_TEXT_CHUNK, text=f"answer {len(self.prompts)}")
        if self._completes:
            yield LLMEvent(kind=EVENT_COMPLETE, stop_reason="end_turn")

    async def approve_tool(self, request_id, **_kw) -> None:
        self.approved += 1

    async def reject_tool(self, request_id) -> None:
        self.rejected += 1

    def __getattr__(self, name: str):
        if name.startswith("__"):
            raise AttributeError(name)
        return MagicMock(name=name)


class _Run:
    def __init__(self, provider: _Provider, *, max_turns: int = 0) -> None:
        self.provider = provider
        self.answers: list[asyncio.Future[bool]] = []
        self.closed = 0
        self.hook = ToolHookResult(action=TOOL_ALLOW)
        self.info = SubagentInfo(
            execution_context=execution_for_store(""),
            id="a1",
            task="t",
            parent_session_key="dashboard:chat-1",
            max_turns=max_turns,
        )

    async def _approve(self, event, parent="") -> bool:
        answer = asyncio.get_running_loop().create_future()
        self.answers.append(answer)
        try:
            return await answer
        except asyncio.CancelledError:
            self.closed += 1
            raise

    def waits_at_its_end(self) -> bool:
        late = self.info._late_approvals
        return late is not None and not late.prompt_runs and self.info._awaiting_approval

    async def go(self) -> None:
        sessions = MagicMock()
        sessions.get_or_create = AsyncMock(return_value=(self.provider, True, False))
        sessions.get_approval_policy = MagicMock(return_value="ask")
        sessions.get_agent = MagicMock(return_value="")
        sessions.get_agent_selection = MagicMock(return_value=("template", ""))
        sessions.release_subagent_runtime = AsyncMock()
        sessions._sessions = {}
        ctx = MagicMock()
        ctx.build_message = MagicMock(return_value=("msg", None))
        ctx.hooks.auto_approve_subagent_tools = False
        ctx.hooks.on_tool_call = MagicMock(side_effect=lambda *a, **k: self.hook)
        manager = SubagentManager(
            sessions=sessions,
            ctx_builder=ctx,
            default_turn_limit=20,
            on_tool_approval=self._approve,
        )
        manager._agents[self.info.id] = self.info
        manager._log_spawned(self.info)
        no_hooks = TurnSpecHooks([], None, False, False)
        with (
            patch.object(subagent, "Stats"),
            patch.object(subagent, "sel", MagicMock()) as self.sel,
            patch.object(subagent, "update_state"),
            patch.object(subagent, "create_agent_folder", MagicMock()),
            patch.object(subagent, "turn_spec_hooks", AsyncMock(return_value=no_hooks)),
            patch(
                "kiro_crew.subagent_manager.run.permission_pre_tool_block",
                AsyncMock(return_value=None),
            ),
            patch.object(manager, "_write_tombstone"),
        ):
            await manager._run_inner(self.info, "subagent:a1")


@pytest.mark.asyncio
async def test_a_run_goes_on_waits_at_its_end_and_makes_the_approved_call():
    run = _Run(_Provider(asks=2))
    going = asyncio.ensure_future(run.go())
    await async_wait_until(run.waits_at_its_end)
    assert run.info._awaiting_approval and len(run.provider.prompts) == 1
    assert not going.done() and run.provider.rejected == 1
    run.answers[0].set_result(True)
    await going
    assert len(run.provider.prompts) == 2 and "approved the call" in run.provider.prompts[1]
    assert run.provider.approved == 1 and len(run.answers) == 1
    assert "answer 2" in (run.info.result or "")
    assert not run.info._awaiting_approval
    rows = [c.kwargs for c in run.sel.return_value.log_tool_invocation.call_args_list]
    reasons = [(r.get("metadata") or {}).get("reason") for r in rows]
    assert DENY_CAUSE_APPROVAL_DEFERRED in reasons


@pytest.mark.asyncio
async def test_the_gate_judges_the_call_made_again():
    run = _Run(_Provider(asks=2))
    going = asyncio.ensure_future(run.go())
    await async_wait_until(run.waits_at_its_end)
    run.hook = ToolHookResult(action=TOOL_DENY, reason="blocked since")
    run.answers[0].set_result(True)
    await going
    assert run.provider.approved == 0 and run.provider.rejected == 2


def _rows_of(patched) -> list[float]:
    """When the prompt of each usage row written from now on began, as the row has it."""
    began: list[float] = []
    patched.setattr(usage_row, "persist_usage_row", lambda *args: began.append(args[-1][0]))
    return began


@pytest.mark.parametrize("completes", [True, False])
@pytest.mark.asyncio
async def test_a_stop_during_the_wait_keeps_the_ended_prompts_usage_row(monkeypatch, completes):
    rows = _rows_of(monkeypatch)
    run = _Run(_Provider(asks=1, completes=completes))
    going = asyncio.ensure_future(run.go())
    await async_wait_until(run.waits_at_its_end)
    assert len(rows) == 1
    going.cancel()
    await asyncio.wait({going})
    assert len(rows) == 1


@pytest.mark.parametrize("completes", [True, False])
@pytest.mark.asyncio
async def test_each_prompt_has_one_usage_row_and_none_counts_the_wait(monkeypatch, completes):
    rows = _rows_of(monkeypatch)
    run = _Run(_Provider(asks=1, completes=completes))
    going = asyncio.ensure_future(run.go())
    await async_wait_until(run.waits_at_its_end)
    answered = time.monotonic()
    run.answers[0].set_result(True)
    await going
    assert len(run.provider.prompts) == len(rows) == 2
    assert rows[1] >= answered


@pytest.mark.asyncio
@pytest.mark.parametrize("answer", [True, False])
async def test_an_answer_ends_the_wait_for_background_jobs(monkeypatch, answer):
    waits_for_jobs, waits = asyncio.Event(), []

    async def jobs(*_args, **_kw):
        waits.append(_kw)
        if len(waits) == 1:
            waits_for_jobs.set()
            await asyncio.Event().wait()  # a job that waits for what the call does
        return False, ""

    monkeypatch.setattr(background_settle, "run_next_wake", jobs)
    provider = _Provider(asks=1)
    provider.supports_refusal_steer = True
    provider.steer = AsyncMock(return_value=True)
    run = _Run(provider)
    going = asyncio.ensure_future(run.go())
    await async_wait_until(lambda: waits_for_jobs.is_set() or going.done())
    assert not going.done()
    provider.steer.reset_mock()
    run.answers[0].set_result(answer)
    await going
    provider.steer.assert_not_awaited()
    assert len(provider.prompts) == 2 and "make deploy" in provider.prompts[1]
    assert len(waits) == 2, "the jobs are waited for again after that prompt"


@pytest.mark.asyncio
async def test_a_jobs_turn_goes_first_and_the_answer_is_kept():
    late, _ = _late()
    person = _Person()
    with pytest.raises(ApprovalDeferred):
        await _ask(late, person)
    late.prompt_runs = False

    async def jobs():
        person.answers[0].set_result(Answer(approved=True))
        return True, ""

    assert await late.unless_answered(jobs()) == (True, "")
    assert "approved the call" in (await late.next_prompt() or "")


@pytest.mark.asyncio
async def test_an_answer_told_and_used_ends_no_wait_for_jobs():
    late, _ = _late()
    person = _Person()
    client = SimpleNamespace(supports_refusal_steer=True, steer=AsyncMock(return_value=True))
    with pytest.raises(ApprovalDeferred):
        await _ask(late, person, client=client)
    person.answers[0].set_result(Answer(approved=True))
    await async_wait_until(lambda: client.steer.await_count == 1)
    assert (await _ask(late, person, client=client)).approved
    late.prompt_runs = False

    async def jobs():
        for _ in range(9):  # longer than it takes to see that no card is open
            await asyncio.sleep(0)
        return False, "the jobs' own line"

    assert await late.unless_answered(jobs()) == (False, "the jobs' own line")


@pytest.mark.asyncio
async def test_a_no_the_running_prompt_still_takes_ends_no_wait_for_jobs():
    late, _ = _late()
    person = _Person()
    taken = asyncio.Event()

    async def steer(*_args, **_kw):
        await taken.wait()
        return True

    client = SimpleNamespace(supports_refusal_steer=True, steer=steer)
    with pytest.raises(ApprovalDeferred):
        await _ask(late, person, client=client)
    person.answers[0].set_result(Answer(approved=False))
    await async_wait_until(lambda: bool(late._steers))
    late.prompt_runs = False

    async def jobs():
        taken.set()
        for _ in range(9):  # longer than it takes to see that the no was told
            await asyncio.sleep(0)
        return False, "the jobs' own line"

    assert await late.unless_answered(jobs()) == (False, "the jobs' own line")
    assert await late.next_prompt() is None


@pytest.mark.asyncio
async def test_what_a_run_keeps_is_bounded(monkeypatch):
    monkeypatch.setattr(deferred_approvals, "LATE_ANSWERS_MAX", 2)
    late, _ = _late()
    yes = AsyncMock(return_value=Answer(approved=True))
    no = AsyncMock(return_value=Answer(approved=False))
    for n in range(3):
        await _ask(late, no, _request(f"no {n}", tool_call_id=f"n{n}"))
    assert not late._had
    await _ask(late, yes, _request("yes", tool_call_id="y"))
    assert list(late._had) == ["y"]
    limit_bail.OwnCalls().finished("y", late)
    assert not late._had
    person = _Person()
    for n in range(2):
        with pytest.raises(ApprovalDeferred):
            await _ask(late, person, _request(f"card {n}", tool_call_id=f"c{n}"))
    third = asyncio.ensure_future(_ask(late, person, _request("card 2", tool_call_id="c2")))
    await async_wait_until(lambda: person.asked == 3)
    person.answers[2].set_result(Answer(approved=True))
    assert (await third).approved and len(late._cards) == 2
    late.close()


@pytest.mark.asyncio
async def test_a_prompt_runs_from_its_first_event_to_its_completion():
    late, _ = _late()
    info = SimpleNamespace(_late_approvals=late)

    async def prompt():
        yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="a")
        yield LLMEvent(kind=EVENT_COMPLETE, runtime_global=True)  # another session's
        yield LLMEvent(kind=EVENT_COMPLETE, stop_reason="end_turn")

    late.prompt_runs = False  # an earlier prompt ended
    runs = [late.prompt_runs async for _ in turn_support.counted(prompt(), [0], info)]
    assert runs == [True, True, False]

    async def dies():
        yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="a")
        raise ConnectionError

    with pytest.raises(ConnectionError):
        async for _ in turn_support.counted(dies(), [0], info):
            assert late.prompt_runs
    assert not late.prompt_runs


@pytest.mark.asyncio
async def test_a_run_at_its_turn_limit_makes_the_call_approved_late():
    run = _Run(_Provider(asks=2), max_turns=1)
    going = asyncio.ensure_future(run.go())
    await async_wait_until(run.waits_at_its_end)
    run.answers[0].set_result(True)
    await going
    assert run.provider.approved == 1 and run.info.turns == 1
    assert not run.info.error


@pytest.mark.asyncio
async def test_only_a_late_approval_makes_the_call_free_and_only_once():
    late, _ = _late()
    person = _Person()
    for approved in (False, True):
        with pytest.raises(ApprovalDeferred):
            await _ask(late, person)
        assert not late.counted(_request(), None)  # its card is open
        person.answers[-1].set_result(Answer(approved=approved))
        await late.next_prompt()
        assert not late.counted(_request("something else"), None)
        assert late.counted(_request(), None) is approved
        assert not late.counted(_request(), None)
    late.close()


class _AsksTwice(_Provider):
    """One call that asks for its command and then for its folder, as KAS does."""

    async def stream(self, message: str, **_kw):
        self.prompts.append(str(message))
        for command in ("make deploy", "List Directory"):
            yield _request(command, tool_call_id=f"t{len(self.prompts)}")
        yield LLMEvent(kind=EVENT_COMPLETE, stop_reason="end_turn")


@pytest.mark.asyncio
async def test_a_late_yes_to_a_calls_second_question_counts_the_call_once():
    run = _Run(_AsksTwice(asks=0), max_turns=1)
    ask_a_person = run._approve

    async def approve(event, parent=""):
        return "make deploy" in event.tool_input or await ask_a_person(event, parent)

    run._approve = approve
    going = asyncio.ensure_future(run.go())
    await async_wait_until(run.waits_at_its_end)
    run.answers[0].set_result(True)
    await going
    assert not run.info.error and run.info.turns == 1
    assert run.provider.approved == 3 and len(run.answers) == 1


@pytest.mark.asyncio
async def test_the_usage_row_is_written_before_a_wait_for_jobs_with_a_card_open(monkeypatch):
    rows = _rows_of(monkeypatch)
    waits_for_jobs = asyncio.Event()

    async def jobs(*_args, **_kw):
        waits_for_jobs.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(background_settle, "run_next_wake", jobs)
    run = _Run(_Provider(asks=1))
    going = asyncio.ensure_future(run.go())
    await async_wait_until(lambda: waits_for_jobs.is_set() or going.done())
    assert not going.done()
    assert len(rows) == 1
    going.cancel()
    await asyncio.wait({going})
    assert len(rows) == 1


@pytest.mark.asyncio
async def test_where_a_call_was_counted_is_kept_for_open_calls_only(monkeypatch):
    monkeypatch.setattr(deferred_approvals, "LATE_ANSWERS_MAX", 2)
    late, _ = _late()
    for n in range(3):
        late.counted(_request(f"call {n}", tool_call_id=f"c{n}"), None)
    assert list(late._asked) == ["c1", "c2"]
    late.finished("c1")
    assert list(late._asked) == ["c2"]
    await late.next_prompt()
    assert not late._asked


def test_a_long_title_is_cut_where_the_agent_is_told_of_the_call():
    most = deferred_approvals.ANSWER_INPUT_MAX
    event = _request("make deploy", title="x" * (most + 5))
    named = late_approvals._named(event)
    assert named.startswith("x" * most + "… [+5 characters not shown]")
    assert "make deploy" in named
