"""Readers for the steer requests: ``_session/steering`` (whether it is advertised, and
its answer), claude-agent-acp's prompt queue and the claude model-cycle frames a
steer is read against, and the goose frames its own steer request depends on.

``acp/types.py`` re-exports them, which is the import path callers use.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

from kiro_crew.acp.native_child_stamp import parent_tool_use

if TYPE_CHECKING:
    from kiro_crew.acp.raw_sdk_tasks import TurnWorkflows

#: The method of the marker a shared claude session queues where its steering answer
#: was read (``ClaudeSteerRuns.answer_read``). Crew's own; never on the wire.
STEERING_ANSWER_READ = "_kirocrew/steering/answer_read"

#: The frames of a claude model cycle that only a cycle running on the model can send.
_CLAUDE_CYCLE_OUTPUT = frozenset({"agent_message_chunk", "agent_thought_chunk", "tool_call"})

#: Event-loop passes the output that proves a steer ran waits for the task accepting
#: that steer (``ClaudeSteerRuns.read``). The task wakes in two or three.
_ACCEPT_PASSES = 8


def steering_outcome(result: object) -> str:
    """The ``outcome`` of a ``_session/steering`` answer; "" for any other shape.

    The answer is adapter-authored JSON: a result that is not an object is read as
    no outcome (undelivered) rather than trusted to have ``.get``.
    """
    if not isinstance(result, dict):
        return ""
    outcome = result.get("outcome")
    return outcome if isinstance(outcome, str) else ""


def steering_advertised(init_resp: object) -> bool:
    """Whether an ``initialize`` result advertises the ``_session/steering`` request.

    The extension is advertised at the TOP level of the result, as
    ``_meta.steering.supported``, a sibling of ``agentCapabilities``. Only a
    literal ``true`` counts.
    """
    meta = init_resp.get("_meta") if isinstance(init_resp, dict) else None
    steering = meta.get("steering") if isinstance(meta, dict) else None
    return isinstance(steering, dict) and steering.get("supported") is True


def prompt_queueing_advertised(init_resp: object) -> bool:
    """Whether an ``initialize`` result advertises claude-agent-acp's prompt queue.

    claude-agent-acp advertises ``agentCapabilities._meta.claudeCode.promptQueueing``:
    a ``session/prompt`` sent while a turn runs is queued for Claude Code instead
    of refused. Only a literal ``true`` counts.
    """
    caps = init_resp.get("agentCapabilities") if isinstance(init_resp, dict) else None
    meta = caps.get("_meta") if isinstance(caps, dict) else None
    claude = meta.get("claudeCode") if isinstance(meta, dict) else None
    return isinstance(claude, dict) and claude.get("promptQueueing") is True


def claude_cycle_update(params: object, session_id: str) -> dict[str, Any] | None:
    """The update of a ``session/update`` *params* from *session_id*'s own model cycle.

    None for a frame naming another session, or stamped with an Agent call (a
    native sub-agent's, ``parent_tool_use``): a child's frame says nothing about
    the parent's cycle.
    """
    if not isinstance(params, dict):
        return None
    update = params.get("update")
    if not isinstance(update, dict):
        return None
    frame_sid = params.get("sessionId")
    if (frame_sid and frame_sid != session_id) or parent_tool_use(update):
        return None
    return update


def goose_announced_run(params: object) -> tuple[bool, str | None]:
    """``(announced, run_id)`` for a goose ``session/update`` *params*.

    goose sends ``session_info_update`` with ``_meta.goose.activeRunId`` set when a
    prompt starts and null when it ends; its ``_goose/unstable/session/steer`` must
    name that id. ``announced`` is False for every other frame, so the caller keeps
    what it holds; True with ``None`` means the run ended. The one reader of this
    frame shape, for ``AcpClient`` and the shared session handle alike.
    """
    update = params.get("update") if isinstance(params, dict) else None
    if not isinstance(update, dict) or update.get("sessionUpdate") != "session_info_update":
        return False, None
    meta = update.get("_meta")
    goose = meta.get("goose") if isinstance(meta, dict) else None
    if not isinstance(goose, dict) or "activeRunId" not in goose:
        return False, None
    run_id = goose.get("activeRunId")
    return True, run_id if isinstance(run_id, str) and run_id else None


def goose_steer_echo_id(params: object) -> str:
    """The ``messageId`` goose's echo of a drained steer carries, or ``""``.

    goose echoes each steer it drains into the running turn as a
    ``user_message_chunk`` marked ``_meta.goose.steer`` with the ``messageId`` its
    steer answer returned. Any other frame answers ``""``. The one reader of this
    frame shape, for ``AcpClient`` and the shared session handle alike.
    """
    update = params.get("update") if isinstance(params, dict) else None
    if not isinstance(update, dict) or update.get("sessionUpdate") != "user_message_chunk":
        return ""
    meta = update.get("_meta")
    goose = meta.get("goose") if isinstance(meta, dict) else None
    if not isinstance(goose, dict) or goose.get("steer") is not True:
        return ""
    return str(goose.get("messageId") or "")


#: :attr:`ClaudeSteerRuns.proof_text_id` for a text whose ``messageId`` is too long or no
#: string (``parse_message_id``), kept in its place.
INVALID_TEXT_ID = "invalid message id"


def _is_compaction_notice(content: object) -> bool:
    """Whether *content* is the text claude-agent-acp writes itself as it compacts."""
    # Here, not at the top: the parser imports ``acp.types``, which imports this module.
    from kiro_crew.acp._dispatch_parts.adapter_signals import parse_claude_compaction_notice

    text = content.get("text") if isinstance(content, dict) else None
    return isinstance(text, str) and parse_claude_compaction_notice(text) is not None


class ClaudeSteerRuns:
    """Which of a turn's accepted claude steers a model cycle has started on.

    claude-agent-acp writes an ``injected`` steer to Claude Code at priority
    ``now``. Claude Code ends the running model cycle, whose result reaches the
    client as a ``usage_update`` carrying ``cost``, and starts the next cycle with
    the steer in its conversation. So a steer read in this order has run: its
    ``injected`` answer, then a cycle result, then output only a running cycle
    sends (text, a thought or a tool call). The turn reports it consumed there
    (:meth:`read`), while it still runs. ``session/cancel`` keeps such a steer
    in the conversation: the adapter drops only the steers Claude Code still holds
    queued (``cancelTurns``). A steer without that order may still be queued
    there, so a stopped turn does not report it and the caller queues it.

    Frames are read in stdout order by the one reader of the turn, so the answer
    is noted where it is read and every frame after it is the adapter's later
    output. The one reader of this sequence, for ``AcpClient`` and the shared
    session handle alike.
    """

    def __init__(self) -> None:
        self._landed: list[str] = []
        self._closed: list[str] = []
        self._ran: list[str] = []
        self._expected: dict[int, tuple[Any, str]] = {}
        self._next_token = 0
        self._passes = 0
        self._workflows: TurnWorkflows | None = None
        #: What a receipt of the last steers proved run carries as its ``message_id``: the
        #: text's own id, :data:`INVALID_TEXT_ID` for one its event drops, "" for a text
        #: with none, a thought or a tool call. A text with an id can still turn out to
        #: be a failed request's (``failure_text_hold.hold_read_receipts``).
        self.proof_text_id = ""
        #: How many frames of output Claude's own cycle has sent, as :meth:`observe`
        #: judges them: a sub-agent's or a Workflow agent's tool call does not count.
        self.own_output = 0

    def start_turn(self, workflows: TurnWorkflows) -> None:
        """Start a turn with nothing noted; *workflows* is what its tool calls are
        judged by (:meth:`observe`)."""
        self.reset()
        self._workflows = workflows

    def landed(self, wrapped: str) -> None:
        """Note an ``injected`` answer for *wrapped*, read at this point of the turn."""
        self._landed.append(wrapped)

    def expect(self, answer: Any, wrapped: str) -> int:
        """Register the answer future of a steer whose read is marked on the turn's
        own frame queue; the token the marker names (:meth:`answer_read`)."""
        self._next_token += 1
        self._expected[self._next_token] = (answer, wrapped)
        return self._next_token

    def forget(self, token: int) -> None:
        """Drop an expected answer whose caller was told it was not accepted: an
        ``injected`` read later must not prove a resend of the same words."""
        self._expected.pop(token, None)

    def answer_read(self, token: object) -> None:
        """The marker of an expected answer was read at this point of the turn: an
        ``injected`` answer is :meth:`landed` here. A token of an earlier turn, or of
        an error or other answer, notes nothing."""
        entry = self._expected.pop(token, None) if isinstance(token, int) else None
        if entry is None:
            return
        answer, wrapped = entry
        if (
            answer.done()
            and not answer.cancelled()
            and answer.exception() is None
            and steering_outcome(answer.result()) == "injected"
        ):
            self.landed(wrapped)

    def _own_output(self, update: dict[str, Any]) -> bool:
        """Whether *update*, already known to name no child, is output of Claude's own
        cycle, by the rules :meth:`observe` states."""
        kind = update.get("sessionUpdate")
        if kind == "tool_call":
            return self._workflows is None or not self._workflows.ran
        if kind == "agent_message_chunk":
            return not _is_compaction_notice(update.get("content"))
        return kind in _CLAUDE_CYCLE_OUTPUT

    def proves_cycle(self, params: object, session_id: str) -> bool:
        """Whether a ``session/update`` *params* shows a model cycle of *session_id*
        running, as :meth:`observe` judges it. Reads only, and advances no steer."""
        update = claude_cycle_update(params, session_id)
        return update is not None and self._own_output(update)

    def observe(self, params: object, session_id: str) -> None:
        """Advance the noted steers past a ``session/update`` *params* of *session_id*.

        Only the session's own model cycle counts. A frame naming another session,
        or stamped with an Agent call (a native sub-agent's, ``parent_tool_use``), is
        a child's: a background child's tool call or cycle result says nothing about
        whether the parent's cycle has started on the steer, so it is skipped. A
        Workflow agent's tool call comes on this session with no stamp at all, so in a
        turn in which a Workflow ran at any time a tool call proves nothing, and text or
        a thought still does. A sub-agent's call can come with no stamp too, but only
        ahead of the Agent call that started it, so the cycle that made that one runs.
        An adapter's compaction notice comes as text no model wrote, so it proves nothing.
        """
        update = claude_cycle_update(params, session_id)
        if update is None:
            return
        kind = update.get("sessionUpdate")
        if kind == "usage_update" and "cost" in update:
            self._closed.extend(self._landed)
            self._landed.clear()
            return
        if not self._own_output(update):
            return
        is_text = kind == "agent_message_chunk"
        self.own_output += 1
        if self._closed:
            self._ran.extend(self._closed)
            self._closed.clear()
            self._passes = _ACCEPT_PASSES
            # Here, not at the top: the parser imports ``acp.types``, which imports this module.
            from kiro_crew.acp._dispatch_parts.session_update_parser import parse_message_id

            invalid = INVALID_TEXT_ID if update.get("messageId") else ""
            self.proof_text_id = (parse_message_id(update) or invalid) if is_text else ""

    def take(self, accepted: list[str]) -> list[str]:
        """Move out of *accepted* the entries a cycle ran, each matched once.

        An entry leaves both lists, so no later call reports it again. One that ran
        and is not accepted yet, or is accepted and has not run, stays.
        """
        taken: list[str] = []
        for wrapped in list(accepted):
            if wrapped in self._ran:
                self._ran.remove(wrapped)
                accepted.remove(wrapped)
                taken.append(wrapped)
        return taken

    async def read(self, accepted: list[str]) -> list[str]:
        """The steers to report consumed now, ahead of the frame just observed.

        A steer is reported once it ran and its ``steer()`` call accepted it. The task
        that accepts it only needs the event loop once the answer is read, and in a
        burst it has not had it when the output is handled: it is given a few passes,
        so the report still comes before that output. A steer not accepted by then is
        kept for a later frame or the turn's end.
        """
        ran = self.take(accepted)
        while self._ran and self._passes:
            self._passes -= 1
            await asyncio.sleep(0)
            ran += self.take(accepted)
        return ran

    def reset(self) -> None:
        """Forget every noted steer, as a turn starts or ends."""
        self._landed.clear()
        self._closed.clear()
        self._ran.clear()
        self._expected.clear()
        self._passes = 0
        self.proof_text_id = ""


def claude_steer_runs(owner: object) -> ClaudeSteerRuns:
    """The :class:`ClaudeSteerRuns` of *owner*'s current turn (a per-chat client or
    a shared session handle), kept on it as ``_claude_steer_run_watch``. Created on
    first use, so an owner built without ``__init__`` (test doubles) has one."""
    runs = getattr(owner, "_claude_steer_run_watch", None)
    if not isinstance(runs, ClaudeSteerRuns):
        runs = ClaudeSteerRuns()
        setattr(owner, "_claude_steer_run_watch", runs)
    return runs
