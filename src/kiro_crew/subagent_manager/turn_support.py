"""Pieces of a sub-agent run's turn (``run_turn._run_inner_impl``) that read no turn state.

Kept beside the turn so its module stays under the line cap: the memory context a run
publishes for its session before it starts, the servers its harness was handed, the
counter its prompt streams pass through, and which events end the text a run holds.
Each takes what it reads as arguments.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any


def publish_execution(session_key: str, info: Any) -> None:
    """Bind *session_key* to the run's memory context. Blocking: run off the loop.

    The context *info* captured; a continuation (``info.conversation_key``) keeps its
    conversation's memory owner, in the run's memory mode, and refuses one whose owner
    changed.
    """
    from kiro_crew.execution_context import bind_session_execution

    captured_execution = info.execution_context
    execution = captured_execution
    if info.conversation_key:
        from kiro_crew.execution_context import read_session_execution

        original_execution = read_session_execution(session_key, required=True)
        if original_execution.store != captured_execution.store:
            raise ValueError("memory_unavailable: continuation changed memory owner")
        execution = original_execution.with_mode(captured_execution.memory_mode)
    bind_session_execution(session_key, execution)
    # A crewmate's own worker (``spawn_run(crew=...)`` of a crewmate that owns
    # its file) takes its crewmate's backend route and kit, as a hand-off's
    # worker does; any other run drops the key from that route.
    from kiro_crew.mate_worker import note_worker_session

    note_worker_session(session_key, execution)


def servers_reader(client: Any, fused_names: bool) -> Callable[[], tuple[str, ...]]:
    """A call that reads the MCP servers *client*'s session handed its harness.

    A harness with ``names_crew_tools_by_fused_name`` (pi, claude) names a Crew tool
    only by a fused name, read as Crew's only for a server the session handed the
    harness; read at each dispatch, since a respawn hands the servers again. Any
    other harness reads none.
    """

    def read() -> tuple[str, ...]:
        names = getattr(getattr(client, "client", None), "_harness_mcp_server_names", None)
        if not fused_names or not callable(names):
            return ()
        found = names()
        return tuple(found) if isinstance(found, (tuple, list)) else ()

    return read


async def counted(events: Any, seen: list[int], info: Any) -> AsyncIterator[Any]:
    """Yield *events*, counting in ``seen[0]`` each one addressed to this session.

    Counted ahead of ``drop_echo``, which holds a chunk that may be the placeholder
    and drops it when the stream raises. The run's open cards are told while the prompt
    runs, from its first event to its completion or the stream's end.
    """
    from kiro_crew.agent_sdk.drivers.acp_vocab import EVENT_COMPLETE

    def runs(running: bool) -> None:
        if info._late_approvals is not None:
            info._late_approvals.prompt_runs = running

    runs(True)
    try:
        async for event in events:
            if not event.runtime_global:
                seen[0] += 1
                if event.kind == EVENT_COMPLETE:
                    runs(False)
            yield event
    finally:
        runs(False)


class Parts:
    """Where the parts of a run's reply end, so that its report sets them apart.

    The run's own tool call, or a turn that a job's end starts, ends a part. A child's
    call does not: it can land in the middle of a sentence.
    """

    def __init__(self) -> None:
        self.ends: list[int] = []  # the length of the reply at each
        self._child_call = ""  # a child's call, whose own frame names no child

    def note(self, event: Any, length: int) -> None:
        """End the part at *length* when *event* is the run's own call or request for one."""
        from kiro_crew.llm_helpers import EVENT_PERMISSION_REQUEST, EVENT_TOOL_CALL

        call = getattr(event, "tool_call_id", "") or ""
        if getattr(event, "sub_session_id", ""):
            self._child_call = call
        elif getattr(event, "native_child_call", False) or (call and call == self._child_call):
            return
        elif event.kind in (EVENT_TOOL_CALL, EVENT_PERMISSION_REQUEST):
            self.ends.append(length)

    async def over_budget(
        self, manager: Any, info: Any, usage: Any, text: str, bailed: list[bool]
    ) -> bool:
        """``limit_bail.over_budget``, whose report sets the parts of *text* apart."""
        from kiro_crew.subagent_manager import limit_bail

        return await limit_bail.over_budget(manager, info, usage, text, bailed, self.apart)

    def cut(self, text: str, count: int) -> str:
        """*text* without its last *count* characters, and without the ends in them."""
        kept = text[:-count]
        self.ends = [end for end in self.ends if end <= len(kept)]
        return kept

    def apart(self, text: str) -> str:
        """The whole reply *text* with a blank line where two parts meet without a space.

        *text* as it is when that would change what redaction hides in it: a value the
        model wrote around a call must still be read whole.
        """
        from kiro_crew.security import redact

        cuts = [0]
        for end in sorted(set(self.ends)):
            if 0 < end < len(text) and not (text[end - 1].isspace() or text[end].isspace()):
                cuts.append(end)
        if len(cuts) == 1:
            return text
        parted = "\n\n".join(text[a:b] for a, b in zip(cuts, [*cuts[1:], len(text)]))
        same = redact(parted).replace("\n\n", "") == redact(text).replace("\n\n", "")
        return parted if same else text


def shows_something(event: Any) -> bool:
    """Whether *event* is this session's own and shows on the card.

    One that does not, a broadcast to every session or a tool call's own fields, ends
    neither the thought nor the text the run's redactors hold.
    """
    from kiro_crew.agent_sdk.drivers.acp_vocab import EVENT_TOOL_CALL_FACTS

    return not event.runtime_global and event.kind != EVENT_TOOL_CALL_FACTS


#: Longest part of a run's deadline kept for stopping its jobs and for its own report.
_JOBS_STOP_MARGIN_SECS = 60.0

#: Why a run over its credit budget stops its jobs, as its result words it.
_SPENT_WHY = "the run reached its credit budget"


async def jobs_wait(
    info: Any,
    session_key: str,
    client: Any,
    turns: int,
    turn_limit: int,
    ended: Any,
    spent: bool = False,
    usage: Any = None,
    record: Callable[[Any], None] = lambda _: None,
) -> tuple[bool, str]:
    """``background_settle.run_next_wake`` for the run *info*, within what is left of its
    execution deadline, with ``info._jobs_wait`` set while it waits: the idle-stall
    flag does not mark a run whose own job still works.

    A run with no deadline (``timeout_secs`` 0) waits for its jobs with none, and a run
    with no turn limit (*turn_limit* 0) has a turn for every wake: 0 is "no limit" on a
    sub-agent, and ``run_next_wake`` reads its numbers as limits. *spent*: the run has
    crossed its credit budget, the one limit such a run still has, so it waits for
    nothing: its jobs are stopped and the line says why. Any other wait ends when an open
    approval card of the run is answered: a job may wait for what that call does. The
    jobs run on, and the wait is taken up again after the prompt that tells the answer.
    *usage* and *record* settle the ended prompt before such a wait, as :func:`late_answer`
    does."""
    import asyncio
    import math
    import sys

    from kiro_crew.agent_sdk import background_settle

    scope, budget = info._exec_timeout, float(info.timeout_secs or 0)
    if budget <= 0:
        left, margin = math.inf, _JOBS_STOP_MARGIN_SECS
    else:
        # An execution scope with no deadline set (``when()`` None) leaves the budget.
        when = scope.when() if scope is not None else None
        left = budget if when is None else when - asyncio.get_running_loop().time()
        margin = min(_JOBS_STOP_MARGIN_SECS, budget / 10)
    info._jobs_wait = True
    try:
        jobs = background_settle.run_next_wake(
            session_key,
            client,
            left,
            margin,
            turns,
            turn_limit if turn_limit > 0 else sys.maxsize,
            ended,
            stop_why=_SPENT_WHY if spent else "",
        )
        late = info._late_approvals
        if spent or late is None or not late.waits():
            return await jobs
        usage.settle(ended)
        record(ended)
        return await late.unless_answered(jobs) or (False, "")
    finally:
        info._jobs_wait = False


async def failed_wake(
    ended: Any, may_continue: Callable[[], bool], separate: Callable[[], Awaitable[None]]
) -> str | None:
    """After a turn a job's end started, which *ended*: the prompt that goes on from it when
    it failed, else None.

    KAS starts no turn again for that end, and the run has no prompt of its own to send
    again. A failure of the prompt this returns is retried as any other prompt's. *separate*
    starts its answer apart from the text the failed turn streamed.
    """
    import asyncio

    from kiro_crew.agent_sdk import background_settle
    from kiro_crew.agent_sdk.held_job_notices import STOP_FAILED

    if getattr(ended, "stop_reason", "") != STOP_FAILED:
        return None
    await asyncio.sleep(background_settle.FAILED_WAKE_SETTLE_SECS)
    if not may_continue():
        return None
    await separate()
    return background_settle.FAILED_WAKE_PROMPT


async def late_answer(
    manager: Any,
    info: Any,
    usage: Any,
    ended: Any,
    record: Callable[[Any], None],
    separate: Callable[[str], Awaitable[None]],
) -> str | None:
    """After a prompt that *ended* well, the next one when an approval card of the run was
    answered since, waiting for the cards still open (``LateApprovals.next_prompt``).

    A run over its credit budget waits for none. *record* writes the ended prompt's usage
    row, before the wait, which a stop can cut and which is no part of the prompt's time.
    *separate* starts the answer of the next prompt on its own, under a heading: the parent
    reads both answers as one result.
    """
    from kiro_crew.agent_sdk.drivers.acp_vocab import classify_stop_reason
    from kiro_crew.subagent_manager import limit_bail

    late = info._late_approvals
    if late is None or limit_bail.limit_reached(manager, 0, 0, usage, info)[0] is not None:
        return None
    if not classify_stop_reason(str(getattr(ended, "stop_reason", ""))).is_success:
        return None
    usage.settle(ended)
    record(ended)
    told = await late.next_prompt()
    if told is not None:
        await separate(late.heading)
    return told


__all__ = [
    "counted",
    "failed_wake",
    "jobs_wait",
    "late_answer",
    "publish_execution",
    "servers_reader",
]
