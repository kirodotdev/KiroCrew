"""Readers for the steer requests: ``_session/steering`` (whether it is advertised, and
its answer) and the goose frames its own steer request depends on.

``acp/types.py`` re-exports them, which is the import path callers use.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from kiro_crew.acp.native_child_stamp import parent_tool_use

#: The method of the marker a shared claude session queues where its steering answer
#: was read (``ClaudeSteerRuns.answer_read``). Crew's own; never on the wire.
STEERING_ANSWER_READ = "_kirocrew/steering/answer_read"

#: The frames of a claude model cycle that only a cycle running on the model can send.
_CLAUDE_CYCLE_OUTPUT = frozenset({"agent_message_chunk", "agent_thought_chunk", "tool_call"})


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


def steer_withdraw_advertised(init_resp: object) -> bool:
    """Whether an ``initialize`` result advertises ``_session/steer/withdraw``.

    KAS states it as ``agentCapabilities._meta.kiro.steerWithdraw``. Only a literal
    ``true`` counts; an engine older than the request states nothing.
    """
    caps = init_resp.get("agentCapabilities") if isinstance(init_resp, dict) else None
    meta = caps.get("_meta") if isinstance(caps, dict) else None
    kiro = meta.get("kiro") if isinstance(meta, dict) else None
    return isinstance(kiro, dict) and kiro.get("steerWithdraw") is True


def steer_withdrawn(result: object) -> bool:
    """Whether a ``_session/steer/withdraw`` answer says the steer left the queue unread.

    Only a literal ``withdrawn: true`` counts. Any other shape reads as not
    withdrawn, which leaves the steer to the turn.
    """
    return isinstance(result, dict) and result.get("withdrawn") is True


def forget_steer_ids(ids: dict[str, list[str]] | None, message_ids: object) -> list[str]:
    """Drop from *ids* (steer text to its steers' ids) every id *message_ids* names.

    Returns the text of each steer dropped, once per id. *message_ids* is what the
    engine sent, so anything but a list of strings names nothing.
    """
    if not ids or not isinstance(message_ids, (list, tuple)):
        return []
    named = {message_id for message_id in message_ids if isinstance(message_id, str)}
    forgotten: list[str] = []
    for text in list(ids):
        kept = [message_id for message_id in ids[text] if message_id not in named]
        forgotten.extend([text] * (len(ids[text]) - len(kept)))
        if kept:
            ids[text] = kept
        else:
            del ids[text]
    return forgotten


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


class ClaudeSteerRuns:
    """Which of a turn's accepted claude steers a model cycle has started on.

    claude-agent-acp writes an ``injected`` steer to Claude Code at priority
    ``now``. Claude Code ends the running model cycle, whose result reaches the
    client as a ``usage_update`` carrying ``cost``, and starts the next cycle with
    the steer in its conversation. So a steer read in this order has run: its
    ``injected`` answer, then a cycle result, then output only a running cycle
    sends (text, a thought or a tool call). ``session/cancel`` keeps such a steer
    in the conversation: the adapter drops only the steers Claude Code still holds
    queued (``cancelTurns``). A steer without that order may still be queued
    there, so a stopped turn reports it unread and the caller queues it.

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

    def landed(self, wrapped: str) -> None:
        """Note an ``injected`` answer for *wrapped*, read at this point of the turn."""
        self._landed.append(wrapped)

    def expect(self, answer: Any, wrapped: str) -> int:
        """Register the answer future of a steer whose read is marked on the turn's
        own frame queue; the token the marker names (:meth:`answer_read`)."""
        self._next_token += 1
        self._expected[self._next_token] = (answer, wrapped)
        return self._next_token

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

    def observe(self, params: object, session_id: str) -> None:
        """Advance the noted steers past a ``session/update`` *params* of *session_id*.

        Only the session's own model cycle counts. A frame naming another session,
        or stamped with an Agent call (a native sub-agent's, ``parent_tool_use``), is
        a child's: a background child's tool call or cycle result says nothing about
        whether the parent's cycle has started on the steer, so it is skipped.
        """
        if not isinstance(params, dict):
            return
        update = params.get("update")
        if not isinstance(update, dict):
            return
        frame_sid = params.get("sessionId")
        if (frame_sid and frame_sid != session_id) or parent_tool_use(update):
            return
        kind = update.get("sessionUpdate")
        if kind == "usage_update" and "cost" in update:
            self._closed.extend(self._landed)
            self._landed.clear()
        elif kind in _CLAUDE_CYCLE_OUTPUT:
            self._ran.extend(self._closed)
            self._closed.clear()

    def take(self, accepted: Iterable[str]) -> list[str]:
        """The entries of *accepted* a cycle ran, each matched once; then forget all."""
        ran = list(self._ran)
        taken: list[str] = []
        for wrapped in accepted:
            if wrapped in ran:
                ran.remove(wrapped)
                taken.append(wrapped)
        self.reset()
        return taken

    def reset(self) -> None:
        """Forget every noted steer, as a new turn starts."""
        self._landed.clear()
        self._closed.clear()
        self._ran.clear()
        self._expected.clear()


def claude_steer_runs(owner: object) -> ClaudeSteerRuns:
    """The :class:`ClaudeSteerRuns` of *owner*'s current turn (a per-chat client or
    a shared session handle), kept on it as ``_claude_steer_run_watch``. Created on
    first use, so an owner built without ``__init__`` (test doubles) has one."""
    runs = getattr(owner, "_claude_steer_run_watch", None)
    if not isinstance(runs, ClaudeSteerRuns):
        runs = ClaudeSteerRuns()
        setattr(owner, "_claude_steer_run_watch", runs)
    return runs
