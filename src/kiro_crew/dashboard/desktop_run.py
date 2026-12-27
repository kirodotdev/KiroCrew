"""A fast desktop run in the desktop chat: who may start one, its rows, and what follows.

``_run_chat`` calls :func:`take` once per turn, before it claims an agent session. For
every turn but the one the person's own ask from the desktop panel starts, and whenever
fast runs are off, it answers ``False`` after a few reads of memory. Otherwise
``computer_use.desktop_agent.loop`` runs the request, and:

* its steps are the chat's ordinary tool rows, so the panel, the chat page and History show
  them as they show the agent's;
* a run that is done, that needs the person or that was stopped ends the turn, and
  :func:`take` answers ``True``. Any other run gives the turn back to the agent;
* what a run did is kept on the slot by itself (``_ChatSlot._desktop_run``), and is
  in each prompt until the agent has kept one that carried it (:func:`tell`,
  :func:`delivered`): an agent that is not told would do it again.

The person's Stop cancels this runner like any turn that has not reached its agent yet
(``turn_stop._cancel_preparing_runner``), so it ends at once, and a call already under way
is the last one.
"""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from typing import Any, Mapping

logger = logging.getLogger(__name__)

#: Opens the context entry that tells the agent what a fast run did.
DESKTOP_RUN_PREFIX = "[Desktop run]"
#: Who the prompt names as its source.
CONTEXT_SOURCE = "desktop run"
#: How many runs the agent is told of at once, the newest ones.
MAX_KEPT = 5
SERVER = "kirocrew-computer"


def _person_asked(turn: Any) -> bool:
    """Whether *turn* is one message the machine's owner just typed or said, and only that."""
    return bool(
        turn._directive_owner_origin is True
        and turn._directive_user_origin is True
        and turn._from_composer is True
        and turn._message_is_typed is True
        and turn._prompt_depth == 0
        and not turn.is_slash
        and not turn._attachments
        and not turn._turn_actor
        and not turn._synthetic_payload
        and not turn._synthetic_recovery_turn
        and not turn._text_injected
        and not turn._turn_provenance_restored
        and not turn._card_origin
        and not turn._outside_text
        and not turn._queued_entries
        and not turn.regenerate_hint
    )


def _send_id(turn: Any) -> str:
    """The id the sender gave the message *turn* answers, or ``""``."""
    row = turn._current_replay_message
    meta = row.get("meta") if isinstance(row, dict) else None
    return str(meta.get("sendId") or "") if isinstance(meta, dict) else ""


async def take(turn: Any) -> bool:
    """Run *turn*'s request as a fast desktop run. ``True`` when that ended the turn.

    Raises only on cancellation.
    """
    try:
        outcome = await _run(turn)
        return False if outcome is None else await _settle(turn, outcome)
    except asyncio.CancelledError:
        _request_is_over(turn.slot)
        raise
    except Exception as exc:
        # The class only: a message can quote the window.
        logger.warning("desktop fast run was not taken (%s)", type(exc).__name__)
        return False


async def _run(turn: Any) -> Any:
    from kiro_crew.dashboard.state import SlotOrigin

    if getattr(turn.slot, "_origin", "") != SlotOrigin.DESKTOP_AGENT:
        return None
    from kiro_crew.computer_use.desktop_agent import addressed, ask, decide, loop, moves
    from kiro_crew.computer_use.live_source import driving

    # Before anything reads the words: a run is for a short request.
    if len(turn.message) > moves.MAX_REQUEST_CHARS:
        return None
    asked = ask.take(_send_id(turn))
    if asked is None or asked.held.session_key != turn.session_key or not _person_asked(turn):
        return None
    from kiro_crew.decisions import gate

    caps = gate.capabilities()
    if caps is None or not addressed.qualifies(caps):
        return None
    env = _Env(turn, caps.latency_ms)
    try:
        async with asyncio.timeout_at(asked.at + env.start_s):
            if not await asyncio.to_thread(_may_run, turn.session_key, decide.POINT):
                return None
    except asyncio.TimeoutError:
        return None
    # The run's calls are a turn of their own: a late one of an earlier run belongs to that.
    env.turn = driving().turn_began(turn.session_key)
    try:
        outcome = await loop.run(turn.message, asked.front, env, began=asked.held, at=asked.at)
    finally:
        driving().turn_ended(turn.session_key, turn=env.turn, final=True)
    # One line per run: no word of the request or of the window.
    logger.info(
        "desktop fast run: %s %s, %d moves, %d decisions, %.2f s",
        outcome.kind,
        outcome.why or "-",
        len(outcome.done),
        outcome.decisions,
        outcome.seconds,
    )
    return outcome


def _may_run(session_key: str, point: str) -> bool:
    """BLOCKING. The consent for the window's text, and that the person's input can be seen."""
    from kiro_crew.computer_use.desktop_agent import hold
    from kiro_crew.decisions import gate

    return gate.is_enabled(point, session_key=session_key) and hold.get_hold().input_readable()


async def warm(session_key: str) -> None:
    """Open the decision model's connection as the panel is summoned, so the first question
    of a run does not wait for a handshake. Sends no text, and only where a run would send
    (``gate.warm``). Never raises but on cancellation."""
    from kiro_crew.computer_use.desktop_agent import addressed, decide
    from kiro_crew.decisions import gate

    if addressed.qualifies(gate.capabilities()):
        await gate.warm(decide.POINT, session_key=session_key)


async def _settle(turn: Any, outcome: Any) -> bool:
    from kiro_crew.computer_use.desktop_agent import loop
    from kiro_crew.dashboard import chat_runner, desktop_replies

    goes_on = outcome.kind == loop.HANDOVER
    if outcome.kind == loop.UNFIT or goes_on and not (outcome.done or outcome.maybe):
        return False
    told = _keep(turn.slot, turn.message, outcome)
    # Only a prompt the context builder makes carries context. An agent that cannot be told
    # does not go on: it would start over.
    if goes_on and told and turn.state.context_builder is not None:
        return False
    _request_is_over(turn.slot)
    words = await desktop_replies.words(turn, outcome)
    if words:
        # How the panel shows the end, where it is not "done".
        ending = {loop.NEEDS_YOU: "needs-you", loop.HANDOVER: "not-done"}.get(outcome.kind)
        marks = {"ending": ending} if ending else {}
        # Read by name: the runner composes it from its owner at import.
        getattr(chat_runner, "_append_local_reply")(turn.slot, words, marks)
    return True


def _request_is_over(slot: Any) -> None:
    """Drop the entry the panel's ask queued: no later message is that request."""
    from kiro_crew.dashboard.handlers.computer_use_desktop_agent import CONTEXT_SOURCE as SOURCE

    queue = slot._pending_context
    queue[:] = [entry for entry in queue if entry.get("source") != SOURCE]


def summary(request: str, outcome: Any) -> str:
    """The context entry: what the person asked, what was done, and how it ended."""
    from kiro_crew.computer_use.desktop_agent import loop

    ending = {
        loop.DONE: "It is done.",
        loop.NEEDS_YOU: "It stopped before a step the person has to do. Do not do that step.",
        loop.STOPPED: "The person stopped it. Do not go on with it unless they ask again.",
        loop.HANDOVER: (
            "It is not finished. Go on from here: read the window first, and do not repeat "
            "what was done."
        ),
    }[outcome.kind]
    lines = [
        DESKTOP_RUN_PREFIX,
        f"Kiro Crew worked on this request in {outcome.app} before you, without you: {request}",
        "Done, oldest first:" if outcome.done else "Nothing was surely done.",
        *(f"- {line}" for line in outcome.done),
    ]
    if outcome.maybe:
        lines.append(f"This may have happened, so look first: {outcome.maybe}")
    if outcome.left:
        lines.append(f"Not done: {outcome.left}")
    if outcome.result:
        lines.append(f"The window shows: {outcome.result}")
    return "\n".join([*lines, ending])


def _keep(slot: Any, request: str, outcome: Any) -> bool:
    """Keep what *outcome* did for the agent's next prompt, after what it was not told yet.
    ``False`` when the credential screen refuses the words."""
    from kiro_crew.dashboard.chat_handlers import _build_pending_context_entry

    for shown in (request, "(not shown)"):
        # A request the screen refuses is left out rather than the whole entry.
        entry, _refused = _build_pending_context_entry(
            slot, summary(shown, outcome), CONTEXT_SOURCE, True, None
        )
        if entry is not None:
            slot._desktop_run = (*slot._desktop_run, entry)[-MAX_KEPT:]
            return True
    return False


def tell(turn: Any) -> "tuple[dict[str, Any], ...]":
    """What the runs did that no prompt has told of, for the one *turn* builds now."""
    turn._desktop_run_told = turn.slot._desktop_run
    return turn._desktop_run_told


def delivered(turn: Any) -> None:
    """The agent kept the prompt that told of the runs. A newer one's summary stays."""
    told = [id(entry) for entry in turn._desktop_run_told]
    turn.slot._desktop_run = tuple(e for e in turn.slot._desktop_run if id(e) not in told)


class _Call:
    """One step as the chat's tool-row helpers read a provider's tool call."""

    tool_kind = "other"
    is_shell = False
    mcp_server_name = SERVER

    def __init__(self, tool: str, args: Mapping[str, Any]) -> None:
        self.tool_name = tool
        self.title = f"Running: @{SERVER}/{tool}"
        self.tool_call_id = f"desktop-run-{uuid.uuid4().hex}"
        self.tool_purpose = ""
        self.tool_input = json.dumps(dict(args), ensure_ascii=False)
        self.read_path_arg = ""


class _Env:
    """What the loop needs of the gateway (``loop.Env``), for one turn."""

    def __init__(self, turn: Any, latency_ms: int) -> None:
        from kiro_crew import decision_thresholds as limits

        self.start_s = limits.START_S
        self.session_key: str = turn.session_key
        #: The Computer Use turn of the run's calls.
        self.turn = 0
        self.wait_s = max(limits.TEXT_WAIT_S, latency_ms * 3 / 1000)
        self._state = turn.state
        self._slot = turn.slot
        self._message: str = turn.message
        self._open: "dict[str, dict[str, Any]]" = {}

    async def call(self, tool: str, args: Mapping[str, Any], only: Any, leave: Any) -> Any:
        from kiro_crew.computer_use import structured

        return await structured.call(
            tool,
            args,
            session_key=self.session_key,
            agent=self._slot.agent or "",
            only=only,
            leave=leave,
            turn=self.turn,
        )

    async def apps(self) -> Any:
        from kiro_crew.computer_use import dispatch_pool
        from kiro_crew.computer_use.desktop_agent import apps

        return await dispatch_pool.run_dispatch(apps.known, lambda: ())

    def held(self) -> Any:
        from kiro_crew.computer_use.desktop_agent import hold

        return hold.get_hold().snapshot()

    def turn_open(self) -> bool:
        from kiro_crew.computer_use.live_source import driving

        return driving().turn_of(self.session_key) == self.turn

    def settle(self) -> None:
        from kiro_crew.computer_use.desktop_agent import hold

        hold.get_hold().run_refusal(self.session_key)

    def note_target(self, name: str, pid: int) -> None:
        from kiro_crew.computer_use import desktop_agent

        desktop_agent.note_target(name, pid, since_ask=True)

    def step_started(self, tool: str, args: Mapping[str, Any]) -> str:
        from kiro_crew.dashboard.chat_runner import _tool_call_ws_payload, _tool_meta
        from kiro_crew.tool_row_prefix import tool_row

        call: Any = _Call(tool, args)
        payload = {**_tool_call_ws_payload(call), "slot": self._slot.key}
        self._state.broadcast_ws("tool_call", payload)
        row = self._slot.append(
            "tool", tool_row("call", str(payload["tool"])), "msg msg-tool", meta=_tool_meta(call)
        )
        self._open[call.tool_call_id] = row
        return str(call.tool_call_id)

    def step_ended(self, step: str, *, error: str) -> None:
        from kiro_crew.dashboard.channel_slots import channel_tool_result_frame

        row = self._open.pop(step)
        # The loop's own words (``loop.ROW_*``), never the window's text.
        frame = channel_tool_result_frame(self._slot.key, step, error or "Done.", final=True)
        row.setdefault("meta", {}).update({"done": True, "output": frame["output"]})
        self._state.broadcast_ws("tool_result", frame)

    def stopped(self, outcome: Any) -> None:
        """The turn is being cancelled: the next one still learns what was done."""
        if outcome.done or outcome.maybe:
            _keep(self._slot, self._message, outcome)


__all__ = ["DESKTOP_RUN_PREFIX", "delivered", "summary", "take", "tell", "warm"]
