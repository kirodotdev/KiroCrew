"""A person's message, or their Stop, while a Workflow's agents work.

Claude Code moves the running tool of its own turn to the background when it takes a
``_session/steering``, and ends that turn early, so a steer waits while such a tool runs.
A Workflow agent's tool call arrives on the root session looking the same, but it runs in
the agent, which a steer does not touch. Three things follow, for ``AcpClient`` and
``AcpSessionHandle`` alike:

* In a turn a prompt started, only a call not proven to be an agent's keeps a steer
  (:func:`client_root_call_open`, :func:`handle_root_call_open`): ``AcpClient`` holds it,
  and a shared session refuses it at once. The proof is the call's ``tool_use`` row in an
  agent's transcript, which :mod:`kiro_crew.acp.workflow_agent_calls` reads in the look
  it makes for results.
* In a turn the agent started no steer is taken, and the caller queues the text. When
  that turn has shown agents' calls only, :func:`may_end` lets ``next_frame`` end it, so
  the queued text runs next. The agents go on: their later frames stay unread for the
  next turn. A turn in which Claude itself has worked is read to its own end.
* A Stop in such a turn ends the Workflow, and nothing on the wire closes the turn: no
  prompt is open to answer ``cancelled``, and Claude's own cycle, whose end sends the
  closing ``usage_update``, never ran. :func:`may_end` ends it once Claude Code reported
  the Workflow's end. With no such report the cancel's grace window runs out as for any
  agent that does not answer.

* A background Agent's calls name their Agent call, so they need no proof, and a turn of
  them alone gives way to a waiting message the same way. Claude Code goes on with such an
  agent after a Stop, so :func:`stop_children` stops each one that ran, and
  :func:`may_end` ends the turn once every one reported its end.

A call with no proof counts as Claude's own.
"""

from __future__ import annotations

import logging
import time
from collections import OrderedDict
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from kiro_crew.acp._dispatch_parts.tool_call_provenance import liveness_key
from kiro_crew.acp.client_native_children import running_native_children
from kiro_crew.acp.native_child_stamp import parent_tool_use
from kiro_crew.acp.raw_sdk_workflow_cards import END_STOPPED
from kiro_crew.acp.types import (
    METHOD_REQUEST_PERMISSION,
    METHOD_SESSION_UPDATE,
    STOP_REASON_CANCELLED,
    STOP_REASON_END_TURN,
    UPDATE_AGENT_MESSAGE_CHUNK,
    UPDATE_AGENT_THOUGHT_CHUNK,
    UPDATE_NOTICE,
    UPDATE_PLAN,
    UPDATE_TOOL_CALL,
    UPDATE_TOOL_CALL_UPDATE,
    JsonRpcMessage,
)
from kiro_crew.agent_sdk.backends import ACP_BACKENDS_RAW_SDK_TASKS
from kiro_crew.agent_sdk.steer_origin import STEER_ORIGIN_USER

if TYPE_CHECKING:
    from kiro_crew.acp.client import AcpClient
    from kiro_crew.acp.session_handle import AcpSessionHandle

logger = logging.getLogger("kiro_crew.acp.client")

#: Calls proven to be an agent's, kept per session. Past it the oldest that is not
#: open is dropped first; an open one that is dropped counts as Claude's own again.
MAX_AGENT_CALLS = 4096
#: Calls of one agent-started turn still waiting for proof. Past it they are let go and
#: the turn is read to its own end.
MAX_UNPROVEN = 1024
#: The longest tool call id watched or matched, in UTF-8. A call with a longer one counts
#: as Claude's own, its result is not looked for, and its row says so.
MAX_CALL_ID_BYTES = 256
#: A turn that may end does so once nothing arrived for this long, so a frame already
#: read from the process is handled first.
QUIET_SECS = 0.05
#: How long a refused message counts for agent-started turns that begin after it, after
#: the turn it was refused in, or after the first turn that ended for it. The
#: caller queues its text after some awaits of its own, and an agent's next frame can
#: start such a turn before that.
ASK_CARRY_SECS = 10.0
#: Refused messages told apart. One past it waits as one of unknown text, and the log says so.
MAX_REFUSED = 32
#: How often a stopped agent-started turn is checked for its end.
STOP_POLL_SECS = 0.2
#: How long after the Workflow's end a stopped turn waits for the results of the agents'
#: open calls, or for Claude to start on a Workflow that finished just before the Stop.
STOP_SETTLE_SECS = 2.0

#: The roster message of a child that ended because it was stopped
#: (``client_native_children._standard_state_status``).
CHILD_STOPPED = "cancelled"

#: What only Claude itself sends on the root session, beside its tool calls.
ROOT_ACTIVITY_KINDS = frozenset(
    {UPDATE_AGENT_MESSAGE_CHUNK, UPDATE_AGENT_THOUGHT_CHUNK, UPDATE_PLAN, UPDATE_NOTICE}
)


@dataclass
class WorkflowSteer:
    """What a session knows for a message sent while a Workflow's agents work."""

    #: ``liveness_key`` of each call proven to be an agent's, oldest first.
    agents: OrderedDict[str, None] = field(default_factory=OrderedDict)
    #: Agents' calls that counted as Claude's own because a bound left their proof out.
    disowned: int = 0
    #: Claude itself has worked in the agent-started turn being read.
    root_worked: bool = False
    #: That turn's calls with no proof yet, each id at most :data:`MAX_CALL_ID_BYTES`.
    unproven: set[str] = field(default_factory=set)
    #: Since when a person's refused message counts (monotonic, :data:`ASK_CARRY_SECS`);
    #: None once it was served or taken back.
    asked_at: float | None = None
    #: The ``hash`` of each text it counts for, at most :data:`MAX_REFUSED`, so no text is
    #: kept; that of "" stands for a message no steer names.
    refused: set[int] = field(default_factory=set)
    #: A turn has ended for that message.
    gave_way: bool = False
    #: That message was refused in the turn being read, so it counts from that turn's end.
    asked_here: bool = False
    #: The turn being read is one the agent started.
    agent_turn: bool = False
    #: A person stopped this turn, which the agent started.
    stopped: bool = False
    #: The Workflow tasks that ran when this turn was stopped.
    stopping: frozenset[str] = frozenset()
    #: The background Agents, by child session id, that this turn saw or that still ran
    #: when it was stopped, and those first reported running after that: the turn waits
    #: for the end of each.
    stopping_children: frozenset[str] = frozenset()
    #: Those of them whose current run the Stop asks to end. An end takes the Agent out,
    #: because Claude can give it new work under the same id.
    asked_children: frozenset[str] = frozenset()
    #: When all of those had ended (monotonic).
    stopped_at: float | None = None


def _state(reader: Any) -> WorkflowSteer | None:
    """*reader*'s state; None on a backend that shows no Workflow agent's calls."""
    if getattr(reader, "backend", None) not in ACP_BACKENDS_RAW_SDK_TASKS:
        return None
    raw_sdk = getattr(reader, "_raw_sdk", None)
    return None if raw_sdk is None else raw_sdk.agent_calls.steer


def _too_long(call_id: str) -> bool:
    return len(call_id.encode("utf-8", "surrogatepass")) > MAX_CALL_ID_BYTES


def prove(state: WorkflowSteer, call_ids: Iterable[str], open_calls: Iterable[str] = ()) -> None:
    """Record that *call_ids*, all that one look found, are Workflow agents' calls.

    Past :data:`MAX_AGENT_CALLS` the proof of a call not among *open_calls* goes first: no
    steer waits on it. An open call that loses its proof, or whose id is too long to keep,
    counts as Claude's own; those are counted, and the log says so once per look.
    """
    too_long = dropped = 0
    for call_id in call_ids:
        if _too_long(call_id):
            too_long += 1
            continue
        key = liveness_key(call_id)
        state.agents.pop(key, None)
        state.agents[key] = None
        state.unproven.discard(call_id)
    excess = len(state.agents) - MAX_AGENT_CALLS
    if excess > 0:
        still_open = {liveness_key(call_id) for call_id in open_calls}
        for key in [key for key in state.agents if key not in still_open][:excess]:
            del state.agents[key]
        while len(state.agents) > MAX_AGENT_CALLS:
            state.agents.popitem(last=False)
            dropped += 1
    if too_long or dropped:
        state.disowned += too_long + dropped
        logger.warning(
            "%d Workflow agents' call(s) count as Claude's own: %d open over the %d kept, "
            "%d with an id over %d bytes (%d in this session)",
            too_long + dropped,
            dropped,
            MAX_AGENT_CALLS,
            too_long,
            MAX_CALL_ID_BYTES,
            state.disowned,
        )


# ── a turn a prompt started ──


def _root_call_among(reader: Any, keys: Iterable[str]) -> bool:
    state = _state(reader)
    return any(state is None or key not in state.agents for key in keys)


def client_root_call_open(client: AcpClient) -> bool:
    """Whether a call that may be Claude's own is open in *client*'s turn."""
    calls = client._active_tool_calls
    return calls.possibly_open and (calls.evicted_count > 0 or _root_call_among(client, calls))


def handle_root_call_open(handle: AcpSessionHandle) -> bool:
    """Whether a call that may be Claude's own is open in *handle*'s turn."""
    tracker = handle._tool_tracker
    if tracker.current is None and not handle._tool_dispatched:
        return False
    keys = [liveness_key(call_id) for call_id, _call in tracker.states()]
    return not keys or tracker.evicted or _root_call_among(handle, keys)


def release(reader: Any) -> None:
    """Send the steers ``AcpClient`` holds if none of Claude's calls is open.

    Called before each read of a turn, so it follows a call's end, an answered approval
    and a call proven to be an agent's. A shared session holds none.
    """
    release_client = getattr(reader, "_release_held_steers", None)
    if release_client is not None:
        release_client()


# ── a turn the agent started ──


def start_turn(reader: Any, *, prompted: bool) -> None:
    """Start *reader*'s turn (:func:`start_dispatch`).

    Called ahead of the turn's first event: a Stop pressed while an agent-started turn
    was being prepared is sent as soon as its consumer gets one.
    """
    state = _state(reader)
    if state is not None:
        start_dispatch(state, prompted=prompted)


def start_dispatch(state: WorkflowSteer, *, prompted: bool) -> None:
    """Start reading a turn: nothing was seen in it yet. A message refused before a
    *prompted* one is its prompt, or behind it."""
    state.root_worked = False
    state.unproven.clear()
    state.asked_here = False
    state.agent_turn = not prompted
    state.stopping = frozenset()
    state.stopping_children = frozenset()
    state.asked_children = frozenset()
    state.stopped = False
    state.stopped_at = None
    if prompted or (
        state.asked_at is not None and time.monotonic() - state.asked_at > ASK_CARRY_SECS
    ):
        _forget(state)


def end_turn(reader: Any) -> None:
    """*reader* stopped reading its turn, however it ended.

    A message refused in it can run from now, so its :data:`ASK_CARRY_SECS` count from
    now. A steer it held or accepted and did not settle is queued by the caller too.
    """
    state = _state(reader)
    if state is None:
        return
    state.agent_turn = False
    for _, text, origin in getattr(reader, "_steers_held", None) or ():
        note_refused(reader, origin, text)
    if getattr(reader, "_steers_accepted", None):
        note_unrun(reader)
    if state.asked_here and state.asked_at is not None:
        state.asked_at = time.monotonic()


def note_refused(reader: Any, origin: str, text: str = "") -> None:
    """The steer *text* did not get into the turn: a person's now waits for that turn to
    end, until a later try takes it (:func:`note_taken`).

    A notice of Crew's own waits as it did.
    """
    state = _state(reader)
    if state is not None and origin == STEER_ORIGIN_USER:
        state.asked_at = time.monotonic()
        state.asked_here = True
        state.gave_way = False
        key = hash(text)
        if key not in state.refused and len(state.refused) >= MAX_REFUSED:
            logger.warning(
                "over %d refused messages wait: a later one waits for the turn's end even if "
                "a new try takes it",
                MAX_REFUSED,
            )
            key = hash("")
        state.refused.add(key)


def note_taken(reader: Any, text: str) -> None:
    """The steer *text* got into the turn. If it was refused before, it waits no more, and
    with no other refused message left, no turn has to end for one.

    shortcut: two messages of the same text count as one, so a second one still queued
    waits for the turn's own end; key them by id once ``steer`` is given one.
    """
    state = _state(reader)
    if state is not None and hash(text) in state.refused:
        state.refused.discard(hash(text))
        if not state.refused:
            _forget(state)


def note_unrun(reader: Any) -> None:
    """The turn ended without running a steer it had accepted: the caller queues it. Who
    wrote it is not kept, so it counts as a person's."""
    note_refused(reader, STEER_ORIGIN_USER)


def forget_refused(reader: Any, texts: Iterable[str] = ()) -> None:
    """A waiting message was cancelled. *texts* are the forms its steer may have had: with
    no other refused message left, no turn has to end for one. None given: nothing waits.
    """
    state = _state(reader)
    if state is None:
        return
    keys = {hash(text.strip()) for text in texts}
    state.refused -= keys
    if not keys or not state.refused:
        _forget(state)


def _forget(state: WorkflowSteer) -> None:
    state.asked_at = None
    state.refused.clear()


def _note_childs_call(state: WorkflowSteer, call: Any, open_calls: Iterable[str]) -> None:
    """A frame names *call* a background Agent's. Its first frame may have named no one: the
    adapter sends a call that way when its permission is asked before its Agent is known."""
    call_id = call.get("toolCallId") if isinstance(call, dict) else None
    if not isinstance(call_id, str) or not call_id or _too_long(call_id):
        return
    if call_id in state.unproven or liveness_key(call_id) not in state.agents:
        prove(state, [call_id], open_calls)


def note_agent_turn_frame(
    state: WorkflowSteer, session_id: str, msg: JsonRpcMessage, open_calls: Iterable[str] = ()
) -> None:
    """Record what *msg*, read in an agent-started turn, says about who is working.

    A frame of another session is a background Agent's, and so is one stamped with an
    Agent call.
    """
    params = msg.params if isinstance(msg.params, dict) else {}
    if msg.method is None:
        return
    if params.get("sessionId") not in (None, session_id):
        _note_childs_call(state, params.get("toolCall") or params.get("update"), open_calls)
        return
    if msg.id is not None:
        call = params.get("toolCall") if msg.method == METHOD_REQUEST_PERMISSION else None
    elif msg.method == METHOD_SESSION_UPDATE and isinstance(params.get("update"), dict):
        call = params["update"]
        kind = call.get("sessionUpdate")
        if kind not in (UPDATE_TOOL_CALL, UPDATE_TOOL_CALL_UPDATE):
            stamped = bool(parent_tool_use(call))
            state.root_worked |= kind in ROOT_ACTIVITY_KINDS and not stamped
            return
    else:
        return
    call = call if isinstance(call, dict) else {}
    call_id = call.get("toolCallId")
    if not isinstance(call_id, str) or not call_id:
        state.root_worked = True
    elif parent_tool_use(call):
        _note_childs_call(state, call, open_calls)
    elif liveness_key(call_id) not in state.agents:
        if _too_long(call_id):
            # No transcript row is matched to so long an id, so nothing can prove it.
            state.root_worked = True
        elif state.root_worked or call_id in state.unproven:
            return
        elif len(state.unproven) < MAX_UNPROVEN:
            state.unproven.add(call_id)
        else:
            # Read to its own end, so whose these calls are decides nothing any more.
            logger.warning(
                "session %s: %d calls of one agent-started turn have no proven owner "
                "(%d kept); the turn is read to its own end",
                session_id,
                len(state.unproven) + 1,
                MAX_UNPROVEN,
            )
            state.root_worked = True
            state.unproven.clear()


def running_children(reader: Any) -> frozenset[str]:
    """The background Agents of *reader* that still run (``running_native_children``)."""
    return running_native_children(reader)


async def stop_children(reader: Any) -> None:
    """Ask Claude Code to stop each background Agent the Stop found running.

    The interrupt of a ``session/cancel`` naming the session spares them. Only in a turn
    the agent started: a prompt's turn is answered ``cancelled``, and its Agents go on.
    """
    state = _state(reader)
    running = running_children(reader) & state.asked_children if state is not None else ()
    for child in sorted(running):
        await reader.cancel_native_child(child)


async def stop_late_children(reader: Any) -> None:
    """Stop each background Agent that began to run after the turn's Stop, once per run: a
    new one, or one that had ended and got new work. The turn waits for its end too.

    Called before each frame of the turn is read, so an end and the next start of one Agent
    are never both read between two calls.
    """
    state = _state(reader)
    if state is None or not state.stopped:
        return
    running = running_children(reader)
    late = running - state.asked_children
    state.asked_children = running
    state.stopping_children |= late
    for child in sorted(late):
        await reader.cancel_native_child(child)


def note_stop(reader: Any) -> None:
    """A person's Stop is about to be sent: remember which Workflows and, in a turn the
    agent started, which background Agents it has to end.

    A second Stop of the same turn keeps what the first one found.
    """
    state = _state(reader)
    if state is not None and state.agent_turn:
        state.stopped = True
        state.asked_children = running_children(reader)
        # One that ended in this turn counts too: with none running, its end is all there
        # is to close the turn by.
        state.stopping_children |= state.asked_children | frozenset(reader._native_child_turn)
    if state is not None and not state.stopping:
        state.stopping = frozenset(
            task_id
            for task_id, record in reader._raw_sdk.tasks.items()
            if record.workflow is not None and not record.ended
        )


def _stop_landed(reader: Any, state: WorkflowSteer) -> bool:
    """Whether Claude Code ended every Workflow and Agent the Stop found running."""
    if not (state.stopping or state.stopping_children) or not reader._cancelled:
        return False
    records = [reader._raw_sdk.tasks.get(task_id) for task_id in state.stopping]
    if state.stopping_children & running_children(reader) or not all(
        record is not None and record.ended for record in records
    ):
        state.stopped_at = None
        return False
    if state.stopped_at is None:
        state.stopped_at = time.monotonic()
    return True


def unanswered(reader: Any, state: WorkflowSteer, open_calls: Iterable[str]) -> list[str]:
    """The agents' calls among *open_calls* that a stopped turn waited for long enough:
    no result comes any more."""
    if not _stop_landed(reader, state) or not _settled(state):
        return []
    return [call_id for call_id in open_calls if liveness_key(call_id) in state.agents]


def _settled(state: WorkflowSteer) -> bool:
    return state.stopped_at is not None and (
        time.monotonic() - state.stopped_at >= STOP_SETTLE_SECS
    )


def _stop_done(reader: Any, state: WorkflowSteer) -> bool:
    """Whether the Stop of *reader*'s turn has done its work.

    A Workflow that finished by itself just then can still wake Claude, whose own cycle
    then closes the turn, so the turn waits :data:`STOP_SETTLE_SECS` as well unless the
    Stop ended every one of them.
    """
    if not _stop_landed(reader, state):
        return False
    if any(liveness_key(call_id) in state.agents for call_id in reader._raw_sdk.agent_calls.open):
        return False
    tasks = reader._raw_sdk.tasks
    return _settled(state) or (
        all(tasks[task].ended == END_STOPPED for task in state.stopping)
        and all(
            reader._native_child_rows[child]["status"].get("message") == CHILD_STOPPED
            for child in state.stopping_children
            if child in reader._native_child_rows
        )
    )


def may_end(reader: Any, state: WorkflowSteer) -> bool:
    """Whether the agent-started turn *reader* reads can end: for a waiting message, or
    because it was stopped and its agents have ended.

    Not while an approval or a question of the turn is unanswered: the next turn would
    answer it as left over. Not once the process closed its output: the turn's loop
    reports that death.
    """
    stdout = getattr(getattr(reader, "_process", None), "stdout", None)
    return (
        not state.root_worked
        and not state.unproven
        and not reader._permission_options
        and not reader._pending_elicitations
        and not getattr(reader, "_awaiting_permission", False)
        and not (stdout is not None and stdout.at_eof())
        and (_stop_done(reader, state) if reader._cancelled else state.asked_at is not None)
    )


def end_frame(reader: Any, state: WorkflowSteer, turn_id: int) -> JsonRpcMessage:
    """The end of the agent-started turn read under *turn_id*: ``cancelled`` for a Stop,
    else a normal one.

    An agent-started turn that begins before the message's turn does ends the same way,
    for :data:`ASK_CARRY_SECS` from the first end. A later end does not start that time
    again: with no message left to run, turn after turn would end early.
    """
    if reader._cancelled:
        logger.info(
            "agent-started turn on %s was stopped, and its agents with it", reader._session_id
        )
        return JsonRpcMessage(id=turn_id, result={"stopReason": STOP_REASON_CANCELLED})
    if not state.gave_way:
        state.asked_at = time.monotonic()
        state.gave_way = True
    logger.info(
        "agent-started turn on %s ends for a waiting message; its agents go on",
        reader._session_id,
    )
    return JsonRpcMessage(id=turn_id, result={"stopReason": STOP_REASON_END_TURN})
