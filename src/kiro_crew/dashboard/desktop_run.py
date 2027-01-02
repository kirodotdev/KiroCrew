"""What starts with the words of the desktop panel's ask: their run, and maybe a fast one.

``_run_chat`` calls :func:`begin` once per turn, before it reads the message as a command,
and :func:`take` before it claims an agent session. For every turn but the one the words of
the panel's ask start, both answer ``False`` after a few reads of memory. Those words start
the desktop agent's run, with their own turn, so nothing has to be held or taken back between
the ask and them. Where no run starts any more, because the person pressed Stop meanwhile,
the turn ends with a line that says so: no command and no agent gets them.

A fast run may then do the request: where the person agreed that the decision model reads the
window, or where their words alone name one control and what to do with it, with that consent or in
a chat that does not ask at each step (:func:`_may`). ``computer_use.desktop_agent.loop`` runs it, and:

* its steps are the chat's ordinary tool rows, so the panel, the chat page and History show
  them as they show the agent's;
* a run that is done, that met a password field or that was stopped ends the turn, and
  :func:`take` answers ``True``. Any other run gives the turn back to the agent;
* what a run did is kept on the slot by itself (``_ChatSlot._desktop_run``), also over a
  restart (``slot_buffers.restored_runs``), and is in each prompt until the agent has kept one
  that carried it (:func:`tell`, :func:`delivered`): an agent that is not told would do it again;
* a restart in the middle of a run leaves the line that a turn of the agent's leaves
  (:func:`_mark`), and tells the agent of the request that was cut (:func:`was_cut`).

The person's Stop cancels this runner like any turn that has not reached its agent yet
(``turn_stop._cancel_preparing_runner``), so it ends at once, and a call already under way
is the last one.
"""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from dataclasses import dataclass, replace
from typing import Any, Mapping, Sequence

from aiohttp import web

from kiro_crew.computer_use.desktop_agent.identity import DESKTOP_AGENT_ORIGIN

logger = logging.getLogger(__name__)

#: Opens the context entry that tells the agent what a fast run did.
DESKTOP_RUN_PREFIX = "[Desktop run]"
#: Who the prompt names as its source.
CONTEXT_SOURCE = "desktop run"
#: How many runs the agent is told of at once, the newest ones.
MAX_KEPT = 5
SERVER = "kirocrew-computer"
#: How the ids of a fast run's own tool rows start.
STEP_ID_PREFIX = "desktop-run-"
#: How the panel's send ids start. A restart and the row keep a message's id, so its words are
#: known as the panel's also where their ask is gone.
REQUEST_ID_PREFIX = "desktop-"
#: In the meta of a request's row: a fast run began it. A restart reads it (:func:`was_cut`).
DESKTOP_RUN_BEGAN_META_KEY = "desktopRun"
#: The refusal of the panel's words that would have to wait (:func:`refused`).
ERR_NOT_TAKEN = "desktop_agent_not_taken"
NOT_TAKEN = "This chat cannot take a request right now."
#: How the entry of a run ends that a restart cut. A planned restart and an update go on with the
#: chat by themselves (``restart_resume``), in words of their own below the entry.
_CUT = (
    "The app restarted and cut it. Do not go on with it unless they ask for it or the message "
    "below goes on with it: read the window first, and do not repeat what was done."
)
#: The tasks of the turns in which a run is at work.
_AT_WORK: "set[Any]" = set()


@dataclass(frozen=True)
class Ask:
    """The panel's newest ask of one chat, kept on the chat (``_ChatSlot._desktop_ask``) until
    the turn of its own words started its run or did not. A newer ask replaces it. In memory only.
    """

    #: The ``DesktopAgent`` that starts the run.
    agent: Any
    #: The id the panel sends the words under (``meta.sendId``).
    send_id: str
    #: The hold's counts of stops and pauses as the ask arrived: one since then wins.
    seen: "tuple[int, int]"
    #: When, on the gateway loop's clock. The time a fast run may take counts from here.
    at: float
    #: When it arrived, by this computer's clock, as a Stop of the app says when it was pressed.
    made: float = 0.0
    #: The app the person had in front (a ``FrontApp``, and once their turn starts what may be
    #: said of it, a ``PromptFront``). It says what the words are about, and
    #: decides nothing: each call checks its target as it is then.
    front: Any = None
    #: A fast run may do it: the person said or typed the words, and did not click an answer.
    fast: bool = True


def _asked(turn: Any) -> "Ask | None":
    """The ask that *turn*'s words are of: not another message, or one that is not the owner's
    own."""
    ask = turn.slot._desktop_ask
    owners = turn._directive_owner_origin is True and turn._directive_user_origin is True
    send_id = _send_id(turn._current_replay_message)
    if not owners or not send_id:
        return None
    if ask is None or ask.send_id != send_id:
        return None
    return ask


def _line(state: Any) -> Any:
    """The requests that wait at *state*'s desktop agent, or ``None`` before it is bound."""
    return getattr(getattr(state, "_desktop_agent", None), "line", None)


def waits(state: Any, slot: Any, meta: Any) -> bool:
    """Whether words sent to *slot* with *meta* are a request that waits its turn."""
    line, send_id = _line(state), _send_id({"meta": meta})
    return line is not None and bool(send_id) and line.expects(slot, send_id)


def sent_again(state: Any, slot: Any, meta: Any) -> "web.Response | None":
    """The answer to such words that came a second time: the entry they are already, or that they
    are not taken where the person took that card back. ``None``: they came for the first time.
    """
    line = _line(state)
    held = line.held_as(slot, _send_id({"meta": meta})) if line is not None else None
    if held is None:
        return None
    if not held:
        return refused(slot)
    return web.json_response({"ok": True, "queued": True, "queue_id": held})


def is_next(slot: Any, meta: Any) -> bool:
    """Whether words sent to *slot* with *meta* are of the ask that starts now, ahead of what
    waits."""
    ask = slot._desktop_ask
    return ask is not None and ask.send_id == _send_id({"meta": meta})


def hold_words(state: Any, slot: Any, meta: Any, queue_id: str) -> None:
    """Those words are the entry *queue_id* of *slot*'s queue now, and start with their turn."""
    if (line := _line(state)) is not None:
        line.hold(slot, _send_id({"meta": meta}), queue_id)


def _person_asked(turn: Any) -> bool:
    """Whether *turn* is one message the machine's owner just typed or said, and only that."""
    return bool(
        turn._directive_owner_origin is True
        and turn._directive_user_origin is True
        and turn._from_composer is True
        and turn._message_is_typed is True
        and turn._prompt_depth == 0
        and not turn._attachments
        and not turn._turn_actor
        and not turn._synthetic_payload
        and not turn._synthetic_recovery_turn
        and not turn._text_injected
        and not turn._turn_provenance_restored
        and not turn._card_origin
        and not turn._outside_text
        and _alone(turn._queued_entries)
        and not turn.regenerate_hint
    )


def _alone(entries: "tuple[dict[str, Any], ...]") -> bool:
    """Whether a turn's words did not wait, or waited as the one card they are, unedited."""
    return not entries or (len(entries) == 1 and not entries[0].get("edit_rev"))


def _send_id(row: Any) -> str:
    """The id the sender gave the message *row*, or ``""``."""
    meta = row.get("meta") if isinstance(row, dict) else None
    return str(meta.get("sendId") or "") if isinstance(meta, dict) else ""


def is_request(slot: Any, row: Any) -> bool:
    """Whether *row* is a request of the desktop panel in its chat *slot*: it starts a run now,
    or waits its turn where its ask said so (:func:`waits`), or goes back to the panel. Guidance
    for a turn that runs is none: it is a steer as from any composer."""
    return getattr(slot, "_origin", "") == DESKTOP_AGENT_ORIGIN and is_panel_request(row)


def is_panel_request(row: Any) -> bool:
    """Whether *row*'s sender named it as a request of the desktop panel."""
    return _send_id(row).startswith(REQUEST_ID_PREFIX)


def _is_new_request(turn: Any) -> bool:
    """Whether *turn* is the first of the panel's words: no Regenerate and no retry of them, also
    after a sign-in, and not the turn that a saved prompt they name runs inside theirs."""
    from kiro_crew.dashboard.slot_queue_repository import PUT_BACK_KEY

    again = turn.regenerate_hint or turn._synthetic_recovery_turn or turn._synthetic_payload
    again = again or any(entry.get(PUT_BACK_KEY) for entry in turn._queued_entries)
    first = not again and turn._prompt_depth == 0
    return first and is_request(turn.slot, turn._current_replay_message)


async def settle(request: web.Request, answer: web.StreamResponse) -> None:
    """The chat's *answer* to words that were sent with *request*. A request of the panel whose
    words were refused holds up no other."""
    if answer.status < 400 or (line := _line(request.app["state"])) is None:
        return
    from kiro_crew.dashboard.handlers._shared import read_bounded_json

    body, _unreadable = await read_bounded_json(request, max_bytes=None)  # read once already
    if (send_id := _send_id(body)).startswith(REQUEST_ID_PREFIX):
        line.not_taken(send_id)


def refused(slot: Any) -> web.Response:
    """The answer to the panel's words where the chat would keep them for later: nothing of
    them is kept. ``why`` names what the person can end, ``""`` for anything else."""
    from kiro_crew import crew_pause
    from kiro_crew.dashboard.chat_utils_injected_rows import signout_held
    from kiro_crew.dashboard.queue_edit_hold import being_edited

    why = ""
    if slot._desktop_stopping:
        why = "stopping"
    elif any(map(being_edited, slot._queue)):
        why = "editor"
    elif crew_pause.holds_slot(slot):
        why = "paused"
    elif signout_held(slot):
        why = "sign_in"
    return web.json_response({"error": NOT_TAKEN, "code": ERR_NOT_TAKEN, "why": why}, status=409)


async def begin(turn: Any) -> bool:
    """Start the run of *turn*'s request. ``True`` when it is one whose run did not start:
    the turn is over with a line that says so. So does a request whose ask is gone, replaced
    by a newer one or lost with a restart. Raises only on cancellation."""
    ask = _asked(turn)
    if ask is None and not _is_new_request(turn):
        if getattr(turn.slot, "_origin", "") == DESKTOP_AGENT_ORIGIN:
            from kiro_crew.dashboard.handlers.computer_use_desktop_agent import bound_agent

            if (agent := bound_agent(turn.state)) is not None:
                await agent.goes_on(turn.slot)
        return False
    try:
        if ask is not None:
            # From here on the ask names its app as judged now, for the prompt and a fast run.
            ask = await ask.agent.judged(ask)
        run = ask and await ask.agent.begin(turn.slot, ask)
    finally:
        if _asked(turn) is not None:
            turn.slot._desktop_ask = None
    if run is not None:
        turn._desktop_began = (ask, run)
        return False
    from kiro_crew.dashboard import desktop_replies

    _reply(turn, await desktop_replies.not_begun(turn), "not-done")
    if (line := _line(turn.state)) is not None:
        line.not_begun(_send_id(turn._current_replay_message))
    return True


async def take(turn: Any) -> bool:
    """Do *turn*'s request as a fast run, where one may. ``True`` when that ended the turn.

    Raises only on cancellation.
    """
    if turn._desktop_began is None:
        return False
    from kiro_crew.dashboard import chat_runner

    try:
        outcome = await _run(turn, *turn._desktop_began)
        if outcome is None or not await _settle(turn, outcome):
            return False
    except asyncio.CancelledError:
        _request_is_over(turn.slot)
        if chat_runner._gateway_shutdown_requested(turn.state):
            # The mark stays, and what was done is saved with it: both are for the next start.
            await _save(turn)
        else:
            await _unmark(turn)
        raise
    except Exception as exc:
        # The class only: a message can quote the window.
        logger.warning("desktop fast run was not taken (%s)", type(exc).__name__)
        return False
    await _unmark(turn)
    return True


async def _mark(turn: Any) -> bool:
    """Save the request, that a fast run began it and that its turn is running, so that the chat
    says after a restart that it was cut. ``False`` when that could not be saved. Where the agent
    goes on, the mark of its own start takes the place of this one.
    """
    from kiro_crew.dashboard import chat_runner
    from kiro_crew.dashboard.chat_utils_slots import slot_history_key
    from kiro_crew.history_schema import TURN_GENERATION_KEY

    slot, row = turn.slot, turn._current_message
    turn._local_turn_marker_generation = chat_runner._local_turn_generation_for(slot)
    row["meta"][DESKTOP_RUN_BEGAN_META_KEY] = True
    try:
        await chat_runner._save_local_turn_marker(
            turn.state, slot, turn._local_turn_marker_generation, row, required=True
        )
        if (log := turn.state.conversation_log) is not None:
            # A full disk can take the row and not the small file of the mark: that is only logged.
            line = await asyncio.to_thread(log.get_metadata, slot_history_key(slot))
            if line.get(TURN_GENERATION_KEY) != turn._local_turn_marker_generation:
                raise OSError("the mark is not in the file")
    except Exception as exc:
        logger.warning("a desktop fast run was not marked (%s)", type(exc).__name__)
        return False
    return True


async def _save(turn: Any) -> None:
    from kiro_crew.dashboard.chat_persistence import save_slot_off_loop
    from kiro_crew.dashboard.chat_utils_slots import slot_history_key

    slot = turn.slot
    await save_slot_off_loop(
        turn.state,
        slot,
        force=True,
        expected_history_key=slot_history_key(slot),
        expected_slot_name=slot.key,
    )


def cut(turns: "set[asyncio.Future[Any]]") -> None:
    """End those of *turns* in which a run is at work: the gateway closes, and a run has no agent
    session that ends with it. What it did is kept for the next start (:meth:`_Env.stopped`)."""
    for turn in turns & _AT_WORK:
        turn.cancel()


async def _unmark(turn: Any) -> None:
    """Save how the turn ended, and that it is not running any more."""
    from kiro_crew.dashboard import chat_runner

    try:
        await chat_runner._clear_local_turn_marker(
            turn.state, turn.slot, turn._local_turn_marker_generation, turn
        )
    except Exception as exc:
        logger.warning("the end of a desktop fast run was not saved (%s)", type(exc).__name__)


def _reply(turn: Any, words: str, ending: str = "") -> None:
    from kiro_crew.dashboard import chat_runner

    # Read by name: the runner composes it from its owner at import.
    marks = {"ending": ending} if ending else {}
    getattr(chat_runner, "_append_local_reply")(turn.slot, words, marks)


async def _run(turn: Any, ask: Ask, began: Any) -> Any:
    from kiro_crew.computer_use.desktop_agent import decide, loop, moves, words
    from kiro_crew.computer_use.live_source import driving
    from kiro_crew.validation import sanitize_string

    # Before anything reads the words: a run is for a short request.
    if len(turn.message) > moves.MAX_REQUEST_CHARS:
        return None
    if turn.is_slash or not ask.fast or not _person_asked(turn):
        return None
    front = ask.front.target
    from kiro_crew.decisions import gate

    caps = gate.capabilities()
    asks, named = decide.qualifies(caps), words.names_one(sanitize_string(turn.message))
    if not asks and not named:
        return None
    env = _Env(turn, ask.agent.apps, caps.latency_ms if caps is not None else 0)
    approved = _approves(turn)
    try:
        async with asyncio.timeout_at(ask.at + env.start_s):
            env.asks, env.orders = await asyncio.to_thread(
                _may, turn.session_key, asks, named, approved
            )
    except asyncio.TimeoutError:
        return None
    if not env.asks and not env.orders:
        return None
    from kiro_crew.dashboard import chat_runner

    if chat_runner._gateway_shutdown_requested(turn.state):
        return None  # :func:`cut` may have been there: nothing would end this one and keep it
    # Beside the first look and the question about the words, which take longer.
    env.marked = asyncio.create_task(_mark(turn))
    # The run's calls are a turn of their own: a late one of an earlier run belongs to that.
    env.turn = driving().turn_began(turn.session_key)
    _AT_WORK.add(task := turn.slot.task)
    try:
        outcome = await loop.run(turn.message, front, env, began=began, at=ask.at)
    finally:
        _AT_WORK.discard(task)
        driving().turn_ended(turn.session_key, turn=env.turn, final=True)
        if not env.marked.done():  # so nothing was done, and a stop that comes here loses nothing
            await asyncio.wait({env.marked})
    refused = outcome.kind == loop.HANDOVER or outcome.why == loop.WHY_REFUSED
    if refused and chat_runner._gateway_shutdown_requested(turn.state):
        # No agent can go on with it any more. It ends as one that :func:`cut` ended.
        env.stopped(outcome)
        raise asyncio.CancelledError
    if outcome.kind == loop.DONE:
        ask.agent.apps.begin()  # the next request can come at once, and name what this one opened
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


def _may(session_key: str, asks: bool, named: bool, approved: bool) -> "tuple[bool, bool]":
    """BLOCKING. Whether a run may ask the decision model, where there is one that it *asks*: the
    person agreed that it reads the window. And whether it may do an exact order (*named*: the
    words can be one) by the words alone: with that consent, which holds without a quick model too,
    or in a chat whose mode *approved* ordinary calls, and where no rule of the operator or of an
    organisation is about its two calls, which the gate of the agent's calls would know. Neither
    where the person's own input cannot be seen."""
    from kiro_crew.computer_use.desktop_agent import decide, hold
    from kiro_crew.computer_use.types import TOOL_CLICK, TOOL_GET_STATE
    from kiro_crew.decisions import gate
    from kiro_crew.platform import governance

    # An order by the words sends nothing, so a model on this computer need not be up for it.
    agreed = gate.is_enabled(decide.POINT, session_key=session_key, sends=asks)
    ruled = (governance.rule_names_tool(SERVER, tool) for tool in (TOOL_GET_STATE, TOOL_CLICK))
    orders = named and (agreed or approved) and not any(ruled)
    return (asks and agreed, orders) if hold.get_hold().input_readable() else (False, False)


def _approves(turn: Any) -> bool:
    """Whether the mode of *turn*'s chat approves ordinary calls."""
    from kiro_crew.dashboard import grant_answers

    return grant_answers.deny_rule_mode(turn.state, turn.slot, turn) in (
        grant_answers.ANSWERED_BY_APPROVE_FOR_ME,
        grant_answers.ANSWERED_BY_TRUST,
        grant_answers.ANSWERED_BY_YOLO,
    )


async def warm(session_key: str) -> None:
    """Open the decision model's connection as the panel is summoned, so the first question
    of a run does not wait for a handshake. Sends no text, and only where a run would send
    (``gate.warm``). What a desktop read needs is loaded as well (``urgency.warm``). Never
    raises but on cancellation."""
    from kiro_crew.computer_use import urgency
    from kiro_crew.computer_use.desktop_agent import decide
    from kiro_crew.decisions import gate

    urgency.warm()
    if decide.qualifies(gate.capabilities()):
        await gate.warm(decide.POINT, session_key=session_key)


async def list_apps(agent: Any, listed: "Sequence[Any]" = ()) -> None:
    """List the apps that a request may name as the panel is summoned. *listed*: the open ones,
    which the summon just went over. Never raises but on cancellation."""
    try:
        agent.apps.begin(listed)
        await agent.apps.get()
    except Exception as exc:
        logger.debug("the apps were not listed ahead (%s)", type(exc).__name__)


async def _settle(turn: Any, outcome: Any) -> bool:
    from kiro_crew.computer_use.desktop_agent import loop
    from kiro_crew.dashboard import desktop_replies

    goes_on = outcome.kind == loop.HANDOVER
    began = bool(outcome.done or outcome.maybe)
    if outcome.kind == loop.UNFIT or goes_on and not (began or outcome.left):
        return False
    told = _keep(turn.slot, turn.message, outcome, turn._current_message)
    # Only a prompt the context builder makes carries context. An agent that cannot be told
    # does not go on: it would start over.
    if goes_on and (not began or told and turn.state.context_builder is not None):
        return False
    _request_is_over(turn.slot)
    words = await desktop_replies.words(turn, outcome)
    if words:
        # How the panel shows the end, where it is not "done".
        ending = {loop.NEEDS_YOU: "needs-you", loop.HANDOVER: "not-done"}.get(outcome.kind)
        _reply(turn, words, ending or "")
    return True


def _request_is_over(slot: Any) -> None:
    """Drop the entry the panel's ask queued: no later message is that request."""
    from kiro_crew.dashboard.handlers.computer_use_desktop_agent import drop_request

    drop_request(slot)


def summary(request: str, outcome: Any) -> str:
    """The context entry: what the person asked, what was done, and how it ended. It leaves out
    the oldest steps where it would be longer than a restart takes back (``restored_runs``)."""
    from kiro_crew.computer_use.desktop_agent import loop
    from kiro_crew.dashboard.slot_buffers import MAX_DEFERRED_NOTE_CHARS

    ending = {
        loop.DONE: "It is done.",
        loop.NEEDS_YOU: "The window has a password field. The person has to fill it in.",
        loop.STOPPED: "The person stopped it. Do not go on with it unless they ask again.",
        loop.CUT: _CUT,
        loop.HANDOVER: (
            "It is not finished. Go on from here: read the window first, and do not repeat "
            "what was done."
        ),
    }[outcome.kind]
    began = f"Kiro Crew worked on this request in {outcome.app} before you, without you"
    nothing = "Nothing was surely done."
    if not outcome.app:  # :func:`was_cut`
        began = "Kiro Crew was closed while it worked on this request"
        nothing = "How far it came was not kept: some of it or all may be done."
    made = "Done, oldest first:"
    if outcome.why == loop.WHY_STUCK:
        made = "Tried, oldest first. The window does not show that all of it worked:"
    head = [DESKTOP_RUN_PREFIX, f"{began}: {request}", made if outcome.done else nothing]
    steps = [f"- {line}" for line in outcome.done]
    tail = []
    if outcome.maybe:
        tail.append(f"This may have happened, so look first: {outcome.maybe}")
    if outcome.left:
        tail.append(
            "Not done, since it may be hard to undo or agree to something, or that could not be "
            f"told: {outcome.left}. "
            "Do it only if the request asks for it."
        )
    if outcome.result:
        tail.append(f"The window shows: {outcome.result}")
    for out in range(len(steps) + 1):
        older = [f"- {out} more before these"] if out else []
        said = "\n".join([*head, *older, *steps[out:], *tail, ending])
        if len(said) <= MAX_DEFERRED_NOTE_CHARS:
            break
    return said


def _keep(slot: Any, request: str, outcome: Any, row: Any) -> bool:
    """Keep what *outcome* did for the agent's next prompt, after what it was not told yet, with
    the id of the *row* that asked for it. ``False`` when the credential screen refuses the
    words."""
    from kiro_crew.dashboard.chat_handlers import _build_pending_context_entry
    from kiro_crew.dashboard.state import row_mid

    for shown in (request, "(not shown)"):
        # A request the screen refuses is left out rather than the whole entry.
        entry, _refused = _build_pending_context_entry(
            slot, summary(shown, outcome), CONTEXT_SOURCE, True, None
        )
        if entry is not None:
            entry["mid"] = row_mid(row)
            slot._desktop_run = (*slot._desktop_run, entry)[-MAX_KEPT:]
            slot._dirty = True
            return True
    return False


def is_step(row: Mapping[str, Any]) -> bool:
    """Whether a fast run wrote this chat row, for one of its steps."""
    return str((row.get("meta") or {}).get("tool_call_id") or "").startswith(STEP_ID_PREFIX)


def was_cut(slot: Any, mid: str) -> None:
    """A restart found the turn cut that *slot*'s row *mid* started. Where a fast run had it and
    nothing of that was kept, since the app was killed or had done nothing yet, keep that it was
    cut. The agent was never given the request: told to go on, it would do it again, or take an
    older one for it. One that the agent has written to since is its own: its session has it."""
    from kiro_crew.computer_use.desktop_agent import loop
    from kiro_crew.dashboard.state import row_mid
    from kiro_crew.system_notice_kinds import is_system_notice

    for row in reversed(slot.messages):
        role, meta = row.get("role"), row.get("meta") or {}
        if mid and row_mid(row) == mid:
            # The same words can have been asked before, in a run that was cut as well.
            kept = any(entry["mid"] == mid for entry in slot._desktop_run)
            if meta.get(DESKTOP_RUN_BEGAN_META_KEY) is True and not kept:
                _keep(slot, str(row.get("content") or ""), loop.Outcome(loop.CUT), row)
            return
        if is_step(row) or is_system_notice(role, meta):
            continue  # the run's own, or the app's
        if role == "tool" or role == "assistant" and row.get("content"):
            return


def tell(turn: Any) -> "tuple[dict[str, Any], ...]":
    """What the runs did that no prompt has told of, for the one *turn* builds now."""
    turn._desktop_run_told = turn.slot._desktop_run
    return turn._desktop_run_told


def delivered(turn: Any) -> None:
    """The agent kept the prompt that told of the runs. A newer one's summary stays."""
    told = [id(entry) for entry in turn._desktop_run_told]
    turn.slot._desktop_run = tuple(e for e in turn.slot._desktop_run if id(e) not in told)
    turn.slot._dirty = True


class _Call:
    """One step as the chat's tool-row helpers read a provider's tool call."""

    tool_kind = "other"
    is_shell = False
    mcp_server_name = SERVER

    def __init__(self, tool: str, args: Mapping[str, Any]) -> None:
        self.tool_name = tool
        self.title = f"Running: @{SERVER}/{tool}"
        self.tool_call_id = f"{STEP_ID_PREFIX}{uuid.uuid4().hex}"
        self.tool_purpose = ""
        self.tool_input = json.dumps(dict(args), ensure_ascii=False)
        self.read_path_arg = ""


class _Env:
    """What the loop needs of the gateway (``loop.Env``), for one turn."""

    def __init__(self, turn: Any, apps: Any, latency_ms: int) -> None:
        from kiro_crew import decision_thresholds as limits

        self.start_s = limits.START_S
        self.session_key: str = turn.session_key
        self.asks = self.orders = False
        #: The apps that were listed as the panel was summoned (``apps.Listing``).
        self._apps = apps
        #: The Computer Use turn of the run's calls.
        self.turn = 0
        #: The save of :func:`_mark`.
        self.marked: "asyncio.Task[bool] | None" = None
        self.wait_s = max(limits.TEXT_WAIT_S, latency_ms * 3 / 1000)
        self._state = turn.state
        self._slot = turn.slot
        self._message: str = turn.message
        self._row = turn._current_message
        self._open: "dict[str, dict[str, Any]]" = {}

    async def call(self, tool: str, args: Mapping[str, Any], only: Any, leave: Any) -> Any:
        from kiro_crew.computer_use import structured
        from kiro_crew.computer_use.types import TOOL_END_TURN, TOOL_GET_STATE

        if self.marked is not None and tool not in (TOOL_GET_STATE, TOOL_END_TURN):
            # Nothing is done before a restart could tell of it.
            await asyncio.wait({self.marked})
            if self.marked.cancelled() or not self.marked.result():
                return structured.Result(ok=False, text="")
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
        return await self._apps.take()

    def held(self) -> Any:
        from kiro_crew.computer_use.desktop_agent import hold

        return hold.get_hold().snapshot()

    def turn_open(self) -> bool:
        from kiro_crew.computer_use.live_source import driving

        return driving().turn_of(self.session_key) == self.turn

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
        from kiro_crew.computer_use.desktop_agent import loop
        from kiro_crew.dashboard import chat_runner

        if chat_runner._gateway_shutdown_requested(self._state):
            outcome = replace(outcome, kind=loop.CUT)
        if outcome.done or outcome.maybe:
            _keep(self._slot, self._message, outcome, self._row)


__all__ = [
    "Ask",
    "DESKTOP_RUN_PREFIX",
    "begin",
    "cut",
    "delivered",
    "is_next",
    "is_request",
    "refused",
    "sent_again",
    "settle",
    "summary",
    "hold_words",
    "take",
    "tell",
    "waits",
    "warm",
    "was_cut",
]
