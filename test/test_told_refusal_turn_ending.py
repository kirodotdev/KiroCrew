"""A turn whose blocked calls were explained in-band keeps the ordinary end-of-turn recoveries.

The refusal recovery is not queued once the model read the notice, so unless another recovery
takes such a turn, a model that then ends with nothing said leaves the chat idle: no card, no
continuation.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from dashboard_approval_helpers import (
    _complete_event,
    _context_builder,
    _make_slot,
    _make_state,
    _patch_stats,
    _permission_event,
)

from kiro_crew import session_directive
from kiro_crew.acp.client import AcpAuthRequired
from kiro_crew.acp.types import EVENT_COMPACTION_STATUS, EVENT_STEER_CONSUMED
from kiro_crew.config import KiroCrewConfig
from kiro_crew.dashboard import chat_runner
from kiro_crew.dashboard.chat import _run_chat
from kiro_crew.dashboard.chat_api.turn_stop import stop_slot_turn
from kiro_crew.dashboard.chat_utils import (
    _SYNTHETIC_RECOVERY_MSGS,
    EMPTY_TURN_NOTICE_KIND,
    effective_session_key,
)
from kiro_crew.dashboard.recovery_replays import ENTRY_FAMILIES, ReplayFamily
from kiro_crew.dashboard.session_control import containment_meta
from kiro_crew.dashboard.state import (
    EMPTY_RESPONSE_RECOVERY_PREFIX,
    HOOK_CONTINUATION_RECOVERY_PREFIX,
    REFUSAL_RECOVERY_PREFIX,
    DashboardState,
    _ChatSlot,
)
from kiro_crew.hooks import HOOK_EVENT_STOP, ToolHookResult
from kiro_crew.messaging.empty_turn_copy import EMPTY_TURN_NOTICE_AFTER_WORK
from kiro_crew.providers.base import (
    EVENT_TEXT_CHUNK,
    EVENT_THINKING_CHUNK,
    EVENT_TOOL_CALL,
    EVENT_TOOL_RESULT,
    LLMEvent,
)
from kiro_crew.recovery.ladder import L1_TOOL_CALL, InfraError, default_ladder

_PROMPT = "commit it and push the branch"
_REASON = "Blocked by security policy: git push"
#: A quiet end the applier refuses, because a person opened the turn.
_QUIET_END = [
    LLMEvent(
        kind=EVENT_TOOL_CALL,
        tool_call_id="tc-quiet",
        title="nothing_to_do",
        tool_name="nothing_to_do",
        mcp_server_name=session_directive.CORE_MCP_SERVER,
    ),
    LLMEvent(
        kind=EVENT_TOOL_RESULT,
        tool_call_id="tc-quiet",
        tool_output=session_directive.encode("nothing_to_do", {}, "Quiet end requested."),
        tool_final=True,
    ),
]

#: What a Stop hook prints to keep the session going.
_HOOK_BLOCK = json.dumps({"decision": "block", "reason": "run the gate"})

_COMPACTED = [
    LLMEvent(kind=EVENT_COMPACTION_STATUS, text="started"),
    LLMEvent(kind=EVENT_COMPACTION_STATUS, text="completed"),
]


async def _drive(
    tmp_path,
    tail: list[LLMEvent],
    *,
    echo: bool = True,
    refuse_every_turn: bool = False,
    silent_unless_continued: bool = False,
    silent_recoveries: int = 0,
    signed_out_at: int = 0,
    blocked: bool = True,
    no_capacity: bool = False,
    preamble: str = "",
    on_ended: Callable[[DashboardState, _ChatSlot], None] | None = None,
    then: str = "",
    direct: bool = False,
    marks: list[bool] | None = None,
):
    """Run ``_PROMPT`` against a model whose call is blocked, then ends with *tail*.

    ``preamble`` is text shown before the call. ``echo`` is the backend's report that the
    in-band notice was read. The first ``silent_recoveries`` recovery turns end with nothing and make no call. ``blocked=False``
    runs an ordinary tool call instead, ``no_capacity`` has the gateway refuse the first
    turn's last call for capacity, ``on_ended`` runs just before that turn's terminal, and
    ``then`` is a second message sent once the chat is idle. ``silent_unless_continued``
    has every turn blocked and silent, except that a runner's continuation is answered, and
    ``signed_out_at`` is the number of the prompt that finds the CLI signed out.
    ``direct`` sends ``_PROMPT`` as the owner typing it here, and ``marks`` collects
    each turn's direct-owner mark.
    Returns the slot and every prompt the model received, the recovery turns'
    included.
    """
    builder = _context_builder(ToolHookResult.deny(_REASON))
    builder.build_message.side_effect = lambda message, *_a, **_k: (message, None)
    state, client = _make_state(tmp_path, context_builder=builder)
    state.sessions.get_slack_link = MagicMock(return_value=("", ""))
    slot = _make_slot()
    # The capacity ladder is process-wide and keyed by the slot, which other files reuse.
    default_ladder().forget(L1_TOOL_CALL, slot.key)
    client.context_usage_pct = MagicMock(return_value=0.0)
    client._client = client
    client.last_prompt_stats = None
    client.supports_refusal_steer = True
    client.undelivered_host_refusals = ()
    client.last_infra_error = (
        InfraError(error_class="capacity", retry_after_secs=0.0) if no_capacity else None
    )
    client.steer = AsyncMock(return_value=True)
    prompts: list[str] = []

    async def _stream(message, *_args, **_kwargs):
        prompts.append(str(message))
        if marks is not None:
            marks.append(slot._turn_direct_owner_sent)
        assert len(prompts) < 20, "the turns keep each other going"
        # Only what still waits can be taken back, never the prompt that was sent.
        armed = {slot.replays.entry_id(f) for f in ENTRY_FAMILIES} - {""}
        assert armed <= {item["id"] for item in slot._queue}
        if len(prompts) == signed_out_at:
            raise AcpAuthRequired("Please sign in")
        if len(prompts) > 1:
            client.last_infra_error = None
        answers = not refuse_every_turn
        if silent_unless_continued:
            answers = prompts[-1] in _SYNTHETIC_RECOVERY_MSGS
        if len(prompts) > 1 and answers:
            if len(prompts) > 1 + silent_recoveries:
                yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="Pushed the branch on its own.")
            yield _complete_event()
            return
        if preamble:
            yield LLMEvent(kind=EVENT_TEXT_CHUNK, text=preamble)
        if blocked:
            yield _permission_event(title="git commit && git push")
            if echo:
                yield LLMEvent(kind=EVENT_STEER_CONSUMED, text=client.steer.await_args.args[0])
        else:
            yield LLMEvent(kind=EVENT_TOOL_CALL, tool_call_id="tc-ls", title="ls")
            yield LLMEvent(
                kind=EVENT_TOOL_RESULT, tool_call_id="tc-ls", tool_output="a.txt", tool_final=True
            )
        for event in tail:
            yield event
        if on_ended is not None and len(prompts) == 1:
            on_ended(state, slot)
        yield _complete_event()

    client.stream = _stream
    with _patch_stats():
        await _run_chat(
            state,
            slot,
            _PROMPT,
            _directive_user_origin=True,
            **(
                {"_directive_owner_origin": True, "_directive_direct_owner": True} if direct else {}
            ),
        )
        while slot.task and not slot.task.done():
            await slot.task
        if then:
            await _run_chat(state, slot, then, _directive_user_origin=True)
            while slot.task and not slot.task.done():
                await slot.task
    assert client.reject_tool.called is blocked
    return slot, prompts


def _assert_continued(prompts: list[str], times: int = 1) -> None:
    """Every continuation tells the truth about the blocked call, never the prompt again."""
    assert len(prompts) == 1 + times, prompts
    for body in prompts[1:]:
        assert body.startswith(EMPTY_RESPONSE_RECOVERY_PREFIX)
        assert "No part of a blocked call ran" in body
        assert "NOT a user action" in body
        # What the continuation for an ordinary reply-less turn says, false of a blocked call.
        assert "Everything above already happened" not in body


def _empty_turn_cards(slot) -> list[str]:
    return [
        m["content"]
        for m in slot.messages
        if m.get("role") == "notice" and (m.get("meta") or {}).get("kind") == EMPTY_TURN_NOTICE_KIND
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "tail",
    [
        pytest.param([], id="nothing-after-the-block"),
        pytest.param([LLMEvent(kind=EVENT_THINKING_CHUNK, text="split it")], id="thinking-only"),
        pytest.param(_QUIET_END, id="refused-quiet-end"),
    ],
)
async def test_a_silent_end_after_a_told_refusal_is_continued(tmp_path, tail) -> None:
    slot, prompts = await _drive(tmp_path, tail)

    _assert_continued(prompts)
    assert len(_empty_turn_cards(slot)) == 1


@pytest.mark.asyncio
async def test_a_second_continuation_still_says_the_call_was_blocked(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(chat_runner, "_empty_max_auto_continues", lambda: 2)
    slot, prompts = await _drive(tmp_path, [], silent_recoveries=1)

    _assert_continued(prompts, times=2)
    # The reply ended the episode, so the next request's turns are not told of this block.
    assert slot._empty_episode_refused is False


@pytest.mark.asyncio
async def test_a_told_refusal_the_model_answered_gets_no_extra_turn(tmp_path) -> None:
    answer = LLMEvent(kind=EVENT_TEXT_CHUNK, text="The push is blocked here, so run it yourself.")
    slot, prompts = await _drive(tmp_path, [answer])

    assert len(prompts) == 1
    assert _empty_turn_cards(slot) == []


@pytest.mark.asyncio
async def test_an_unconfirmed_notice_still_takes_the_refusal_recovery_alone(tmp_path) -> None:
    slot, prompts = await _drive(tmp_path, [], echo=False)

    assert len(prompts) == 2
    assert prompts[1].startswith(REFUSAL_RECOVERY_PREFIX)
    assert _empty_turn_cards(slot) == []


@pytest.mark.asyncio
async def test_the_refusal_recovery_turn_is_never_the_owners_direct_send(tmp_path) -> None:
    """The recovery carries hook reasons, not the owner's words, so a monitor directive
    it leads to records no owner-credential grant."""
    marks: list[bool] = []
    _slot, prompts = await _drive(tmp_path, [], echo=False, direct=True, marks=marks)

    assert prompts[1].startswith(REFUSAL_RECOVERY_PREFIX)
    assert marks == [True, False]


@pytest.mark.asyncio
async def test_a_model_that_stays_silent_after_every_block_stops_with_a_card(tmp_path) -> None:
    slot, prompts = await _drive(tmp_path, [], refuse_every_turn=True)

    _assert_continued(prompts)
    assert _empty_turn_cards(slot)[-1] == EMPTY_TURN_NOTICE_AFTER_WORK


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "claim",
    [
        pytest.param("I'm continuing with the gate run now.", id="progress-claim"),
        # The promise-only continuation orders the announced call, which is the blocked one.
        pytest.param("I'll push the branch now.", id="announces-the-blocked-call"),
    ],
)
async def test_a_told_refusal_keeps_the_unfinished_work_notice(tmp_path, claim) -> None:
    slot, prompts = await _drive(tmp_path, [LLMEvent(kind=EVENT_TEXT_CHUNK, text=claim)])

    assert len(prompts) == 1
    assert any(
        m.get("role") == "notice" and "work was still in progress" in m["content"]
        for m in slot.messages
    )


_FOLLOW_UP = "leave it as is and summarize"


def _follow_up(state, slot) -> None:
    """Queue what the person typed, stamped as the dashboard's send stamps it."""
    slot.queue_append(_FOLLOW_UP, meta=containment_meta(state, slot), directive_user_origin=True)


_blocked_or_not = pytest.mark.parametrize(
    "blocked", [pytest.param(True, id="blocked-call"), pytest.param(False, id="ordinary-call")]
)


@pytest.mark.asyncio
@_blocked_or_not
async def test_a_message_the_user_queued_during_the_turn_runs_instead(tmp_path, blocked) -> None:
    _slot, prompts = await _drive(tmp_path, [], blocked=blocked, on_ended=_follow_up)

    assert prompts == [_PROMPT, _FOLLOW_UP]


@pytest.mark.asyncio
@_blocked_or_not
async def test_a_message_queued_after_the_continuation_takes_over(
    tmp_path, monkeypatch, blocked
) -> None:
    queue_insert = _ChatSlot.queue_insert

    def _type_after_the_next_insert(state, _slot) -> None:
        def _insert(slot, *args, **kwargs):
            queue_id = queue_insert(slot, *args, **kwargs)
            _follow_up(state, slot)
            return queue_id

        monkeypatch.setattr(_ChatSlot, "queue_insert", _insert)

    slot, prompts = await _drive(
        tmp_path, [], blocked=blocked, on_ended=_type_after_the_next_insert
    )

    assert prompts == [_PROMPT, _FOLLOW_UP]
    assert any("your message takes over" in m["content"] for m in slot.messages)
    assert slot._empty_response_retries == 0


def _while_the_next_turn_prepares(
    state, act: Callable[[], Awaitable[None]], *, skip: int = 0
) -> None:
    """Run *act* while the next turn (*skip* turns later) waits for its session.

    That is before its prompt is built.
    """
    acquire = state.sessions.get_or_create
    turns = iter(range(skip + 1))

    async def _acquire(*args, **kwargs):
        if next(turns, None) == skip:
            # Not awaited by the runner itself: a Stop cancels the runner's task.
            await asyncio.shield(asyncio.ensure_future(act()))
        return await acquire(*args, **kwargs)

    state.sessions.get_or_create = _acquire


@pytest.mark.asyncio
@_blocked_or_not
async def test_a_message_sent_while_the_continuation_is_prepared_takes_over(
    tmp_path, blocked
) -> None:
    def _type_during_the_preparation(state, slot) -> None:
        async def _type() -> None:
            _follow_up(state, slot)

        _while_the_next_turn_prepares(state, _type)

    slot, prompts = await _drive(
        tmp_path, [], blocked=blocked, on_ended=_type_during_the_preparation
    )

    assert prompts == [_PROMPT, _FOLLOW_UP]
    assert any("your message takes over" in m["content"] for m in slot.messages)
    assert slot._empty_response_retries == 0


@pytest.mark.asyncio
@_blocked_or_not
async def test_a_stop_while_the_continuation_is_prepared_hands_its_budget_back(
    tmp_path, blocked
) -> None:
    def _stop_during_the_preparation(state, slot) -> None:
        async def _stop() -> None:
            await stop_slot_turn(state, slot)

        _while_the_next_turn_prepares(state, _stop)

    _slot, prompts = await _drive(
        tmp_path,
        [],
        blocked=blocked,
        silent_recoveries=1,
        on_ended=_stop_during_the_preparation,
        then="what changed today?",
    )

    # The next request's own silent end is retried, not given up on.
    assert prompts == [_PROMPT, "what changed today?", "what changed today?"]


@pytest.mark.asyncio
@_blocked_or_not
async def test_a_stop_that_already_resolved_ends_the_turn(tmp_path, blocked) -> None:
    def _stop(_state, slot) -> None:
        slot._stop_generation += 1

    slot, prompts = await _drive(tmp_path, [], blocked=blocked, on_ended=_stop)

    assert prompts == [_PROMPT]


#: The banner is read as one only after the turn has shown text.
_BUDGET_BANNER = (
    "Committing now.",
    [LLMEvent(kind=EVENT_TEXT_CHUNK, text="You have 8154 weighted tokens left")],
)

_every_silent_end = pytest.mark.parametrize(
    ("preamble", "tail"),
    [
        pytest.param("", [], id="silent"),
        pytest.param("", _COMPACTED, id="compacted"),
        pytest.param(*_BUDGET_BANNER, id="provider-budget-banner"),
    ],
)


@pytest.mark.asyncio
@_blocked_or_not
@_every_silent_end
async def test_a_capacity_refusal_gets_the_capacity_retry_alone(
    tmp_path, monkeypatch, blocked, preamble, tail
) -> None:
    monkeypatch.setattr(chat_runner, "_recovery_delay", AsyncMock())

    slot, prompts = await _drive(
        tmp_path, tail, blocked=blocked, no_capacity=True, preamble=preamble
    )

    assert len(prompts) == 2, prompts
    assert prompts[1].startswith(REFUSAL_RECOVERY_PREFIX)
    assert _empty_turn_cards(slot) == []


@pytest.mark.asyncio
@_blocked_or_not
async def test_text_shown_before_the_call_keeps_its_own_footer(tmp_path, blocked) -> None:
    slot, prompts = await _drive(tmp_path, [], blocked=blocked, preamble="Committing now.")

    assert len(prompts) == 2
    replies = [m for m in slot.messages if m.get("role") == "assistant"]
    assert [m["content"] for m in replies] == ["Committing now.", "Pushed the branch on its own."]
    assert all("turn_stats" in (m.get("meta") or {}) for m in replies)


@pytest.mark.asyncio
@_blocked_or_not
@pytest.mark.parametrize("no_capacity", [False, True])
async def test_a_continued_turns_footer_stays_off_a_workflows_row(
    tmp_path, monkeypatch, blocked, no_capacity
) -> None:
    monkeypatch.setattr(chat_runner, "_recovery_delay", AsyncMock())

    def _workflow_reports(_state, slot) -> None:
        slot.append("assistant", "The nightly run passed.", "msg msg-a")

    slot, prompts = await _drive(
        tmp_path, [], blocked=blocked, no_capacity=no_capacity, on_ended=_workflow_reports
    )

    assert len(prompts) == 2
    (row,) = [m for m in slot.messages if m.get("content") == "The nightly run passed."]
    assert "turn_stats" not in (row.get("meta") or {})


def _bind_to_a_cron_run(_state, slot) -> None:
    slot.linked_session_key = "cron:nightly"


def _ask_for_a_fresh_conversation(_state, slot) -> None:
    slot._pending_discard_conversation_key = effective_session_key(slot)


@pytest.mark.asyncio
@_blocked_or_not
@_every_silent_end
@pytest.mark.parametrize("leave", [_bind_to_a_cron_run, _ask_for_a_fresh_conversation])
async def test_a_turn_is_not_continued_in_another_conversation(
    tmp_path, blocked, preamble, tail, leave
) -> None:
    _slot, prompts = await _drive(
        tmp_path, tail, blocked=blocked, preamble=preamble, on_ended=leave
    )

    assert prompts == [_PROMPT]


@pytest.mark.asyncio
@_blocked_or_not
async def test_a_chat_moved_after_the_dequeue_is_not_continued_there(
    tmp_path, monkeypatch, blocked
) -> None:
    dequeue = chat_runner._dequeue_next_message

    def _bound_by_the_next_dequeue(state, slot) -> None:
        def _dequeue(*args, **kwargs):
            popped = dequeue(*args, **kwargs)
            _bind_to_a_cron_run(state, slot)
            return popped

        monkeypatch.setattr(chat_runner, "_dequeue_next_message", _dequeue)

    slot, prompts = await _drive(tmp_path, [], blocked=blocked, on_ended=_bound_by_the_next_dequeue)

    assert prompts == [_PROMPT]
    assert any("this chat moved to another session" in m["content"] for m in slot.messages)
    assert slot._empty_response_retries == 0


@pytest.mark.asyncio
@_blocked_or_not
@pytest.mark.parametrize("times_asked", [1, 2])
async def test_a_stop_hooks_instruction_follows_the_continuation_once(
    tmp_path, blocked, times_asked
) -> None:
    """The hook asks at the end of each turn until the model has run the gate."""

    def _hook_asks(state, _slot) -> None:
        asks = [SimpleNamespace(exit_code=0, stdout=_HOOK_BLOCK, stderr="", hook_name="gate")]
        answers = [asks] * times_asked

        async def _fire(event, *_args, **_kwargs):
            return answers.pop() if event == HOOK_EVENT_STOP and answers else []

        state._hook_store.fire = _fire

    _slot, prompts = await _drive(tmp_path, [], blocked=blocked, on_ended=_hook_asks)

    # Behind the hook's turn, the continuation would say an answered request has no reply.
    assert len(prompts) == 3, prompts
    assert prompts[1].startswith(EMPTY_RESPONSE_RECOVERY_PREFIX)
    assert prompts[2] == f"{HOOK_CONTINUATION_RECOVERY_PREFIX}\nrun the gate"


@pytest.mark.asyncio
@_blocked_or_not
async def test_a_chat_moved_while_the_continuation_is_prepared_is_not_continued_there(
    tmp_path, blocked
) -> None:
    def _bind_during_the_preparation(state, slot) -> None:
        async def _bind() -> None:
            _bind_to_a_cron_run(state, slot)

        _while_the_next_turn_prepares(state, _bind)

    slot, prompts = await _drive(
        tmp_path, [], blocked=blocked, on_ended=_bind_during_the_preparation
    )

    assert prompts == [_PROMPT]
    assert any("this chat moved to another session" in m["content"] for m in slot.messages)
    assert slot._empty_response_retries == 0


@pytest.mark.asyncio
@_blocked_or_not
async def test_a_stop_hooks_repeated_instruction_stays_ahead_of_a_new_one(
    tmp_path, blocked
) -> None:
    def _asks(*reasons: str) -> list[SimpleNamespace]:
        return [
            SimpleNamespace(
                exit_code=0,
                stdout=json.dumps({"decision": "block", "reason": reason}),
                stderr="",
                hook_name="gate",
            )
            for reason in reasons
        ]

    def _hook_asks(state, _slot) -> None:
        answers = [_asks("run the gate"), _asks("run the gate", "publish the report")]

        async def _fire(event, *_args, **_kwargs):
            return answers.pop(0) if event == HOOK_EVENT_STOP and answers else []

        state._hook_store.fire = _fire

    _slot, prompts = await _drive(tmp_path, [], blocked=blocked, on_ended=_hook_asks)

    assert prompts[2:] == [
        f"{HOOK_CONTINUATION_RECOVERY_PREFIX}\nrun the gate",
        f"{HOOK_CONTINUATION_RECOVERY_PREFIX}\npublish the report",
    ]


@pytest.mark.asyncio
@_blocked_or_not
async def test_a_hard_stop_hands_the_next_request_its_own_recovery(tmp_path, blocked) -> None:
    def _hard_stop_during_the_stop_hook(state, slot) -> None:
        state.sessions.stop_turn = AsyncMock()

        async def _fire(event, *_args, **_kwargs):
            if event == HOOK_EVENT_STOP and not state.sessions.stop_turn.await_count:
                assert slot._queue
                slot._stop_state = "soft_pending"
                await stop_slot_turn(state, slot, force=True)
            return []

        state._hook_store.fire = _fire

    slot, prompts = await _drive(
        tmp_path,
        [],
        blocked=blocked,
        silent_recoveries=1,
        on_ended=_hard_stop_during_the_stop_hook,
        then="what changed today?",
    )

    # The next request's own silent end is retried, not given up on.
    assert prompts == [_PROMPT, "what changed today?", "what changed today?"]


@pytest.mark.asyncio
@_every_silent_end
@pytest.mark.parametrize("cap", [1, 2])
async def test_continuations_do_not_lift_the_stop_hook_cap(
    tmp_path, monkeypatch, preamble, tail, cap
) -> None:
    """A hook that always asks, and a model that goes silent after every nudge."""
    config = KiroCrewConfig()
    config.agent.max_stop_hook_nudges = cap
    monkeypatch.setattr(KiroCrewConfig, "load", lambda *_a, **_k: config)
    asks = [SimpleNamespace(exit_code=0, stdout=_HOOK_BLOCK, stderr="", hook_name="gate")]

    async def _fire(event, *_args, **_kwargs):
        return asks if event == HOOK_EVENT_STOP else []

    def _hook_always_asks(state, _slot) -> None:
        state._hook_store.fire = _fire

    _slot, prompts = await _drive(
        tmp_path,
        tail,
        preamble=preamble,
        silent_unless_continued=True,
        on_ended=_hook_always_asks,
    )

    nudges = [p for p in prompts if p.startswith(HOOK_CONTINUATION_RECOVERY_PREFIX)]
    assert len(nudges) == cap, prompts


@pytest.mark.asyncio
@_blocked_or_not
async def test_a_continuation_kept_for_after_sign_in_still_gives_way(tmp_path, blocked) -> None:
    slot, prompts = await _drive(tmp_path, [], blocked=blocked, signed_out_at=2)

    (waiting,) = slot._queue
    assert waiting["content"] == prompts[1]
    assert slot.replays.entry_id(ReplayFamily.NO_REPLY) == waiting["id"]


@pytest.mark.asyncio
@_blocked_or_not
async def test_another_turn_leaves_a_waiting_continuation_its_checks(tmp_path, blocked) -> None:
    """One that waits for a sign-in, while the person asks for something else and then more."""

    def _type_during_the_next_request(state, slot) -> None:
        async def _type() -> None:
            _follow_up(state, slot)

        _while_the_next_turn_prepares(state, _type, skip=1)

    _slot, prompts = await _drive(
        tmp_path,
        [],
        blocked=blocked,
        signed_out_at=2,
        on_ended=_type_during_the_next_request,
        then="what changed today?",
    )

    assert prompts[2:] == ["what changed today?", _FOLLOW_UP]
