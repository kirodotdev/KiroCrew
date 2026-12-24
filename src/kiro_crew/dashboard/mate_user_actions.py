"""Tell a crewmate's thread what the user did with something it put in front of them.

``crew-mode.md``, "The user's answer reaches the crewmate". A card press or a Run in
terminal click starts no turn, so without this the crewmate waited for the user's
next message to learn its card was applied, declined or undone, or that the command
it handed over ran. Each such answer becomes ONE line queued on the thread that owns
the card or the command (:func:`mate_thread_wakes.queue_user_action`); the thread's
flush delivers every queued line as one hidden ``[User action]`` turn once the thread
is idle, never as a steer into a running turn.

* **Only that crewmate's own pinned thread** is told: a card's recorded
  ``slot_key``, or the slot the Run in terminal host owns. Any other slot (the main
  assistant, a worker, an app) is told nothing new, quietly.
* **Facts only**: which command, what the user did, the outcome (the error when it
  failed). A card answer the wake turn's ``[CHANGE CARD RESULTS]`` block reports is
  one fixed line pointing there, not a second copy (:func:`card_line`). The guidance
  asks for nothing beyond what the work calls for.
* **One note per answer**: a card kind whose apply already wakes the crewmate
  (goal, milestones, page offer, capabilities) marks the
  request with :data:`REQ_CARD_OWN_WAKE`, and that apply sends no second note.

Expiry, a closed conversation's retirement and hiding a finished card are not the
user's answer, so they send nothing.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any

from kiro_crew import crewmate_prompts

logger = logging.getLogger(__name__)

#: The envelope a user-action wake opens with.
USER_ACTION_PREFIX = "[User action]"

#: Request attribute a card step's route sets when it already scheduled its own wake.
REQ_CARD_OWN_WAKE = "card_own_wake"

#: How much of a handed-over command one note carries.
MAX_COMMAND_CHARS = 1000
#: How much of a card's title, summary or error one note carries.
_TEXT_CHARS = 300
#: How many lines one thread holds before the oldest is dropped.
MAX_PENDING_LINES = 12

_BEGIN = "<<<command"
_END = ">>>end of command"
_OUTPUT_BEGIN = "<<<terminal output"
_OUTPUT_END = ">>>end of terminal output"

CARD_APPLIED = "applied"
CARD_PARTIAL = "partial"
CARD_APPLY_FAILED = "apply_failed"
CARD_DECLINED = "declined"
CARD_UNDONE = "undone"
CARD_UNDO_FAILED = "undo_failed"

CARD_OUTCOMES = frozenset(
    {CARD_APPLIED, CARD_PARTIAL, CARD_APPLY_FAILED, CARD_DECLINED, CARD_UNDONE, CARD_UNDO_FAILED}
)
#: The line for an answer the wake turn's ``[CHANGE CARD RESULTS]`` block reports.
_CARD_ANSWERED = "user_action.card_answered"
#: Lines for answers that block does not report: a refused or failed Undo leaves the
#: status as it was, and a retried Apply that failed again repeats a reported status.
_CARD_UNREPORTED_PIECES = {
    CARD_APPLY_FAILED: "user_action.card_apply_failed",
    CARD_UNDO_FAILED: "user_action.card_undo_failed",
}
#: Outcomes an apply that wakes the crewmate on its own already covers.
_OWN_WAKE_OUTCOMES = frozenset({CARD_APPLIED, CARD_PARTIAL})
#: A goal card's outcomes that ``rfc-crewmate-goals`` §3.8 keeps silent.
_KIND_GOAL = "crewmate.goal"
_GOAL_SILENT_OUTCOMES = frozenset({CARD_APPLIED, CARD_PARTIAL, CARD_UNDONE})
#: A milestones card's Decline: ``rfc-crewmate-heartbeat`` §3.2 has the crewmate
#: hear it once at its next turn, through ``[CHANGE CARD RESULTS]`` alone.
_KIND_MILESTONES = "crewmate.key_results"
_MILESTONES_SILENT_OUTCOMES = frozenset({CARD_DECLINED})

TERMINAL_RAN = "ran"
TERMINAL_COPIED = "copied"
TERMINAL_FAILED = "failed"
_TERMINAL_PIECES = {
    TERMINAL_RAN: "user_action.terminal_ran",
    TERMINAL_COPIED: "user_action.terminal_copied",
    TERMINAL_FAILED: "user_action.terminal_failed",
}
TERMINAL_OUTCOMES = frozenset(_TERMINAL_PIECES)
#: Why a Run in terminal did not run, as the host reports it.
_TERMINAL_REASONS = {
    "not_ready": "user_action.terminal_reason_not_ready",
    "remote_chat": "user_action.terminal_reason_remote_chat",
    "no_tab": "user_action.terminal_reason_no_tab",
    "not_sent": "user_action.terminal_reason_not_sent",
    "copy_failed": "user_action.terminal_reason_copy_failed",
}
TERMINAL_REASONS = frozenset(_TERMINAL_REASONS)
#: Where the command was: a run-it-yourself card or a shell code block.
_TERMINAL_SOURCES = {
    "run_yourself": "user_action.terminal_source_run_yourself",
    "code_block": "user_action.terminal_source_code_block",
}
#: A ``!`` command the user typed in the message box: reported only with its output.
TERMINAL_SOURCE_COMPOSER = "composer"
TERMINAL_SOURCES = frozenset(_TERMINAL_SOURCES) | {TERMINAL_SOURCE_COMPOSER}
_DEFAULT_SOURCE = "code_block"
_DEFAULT_REASON = "not_sent"


def _flat(value: Any, cap: int = _TEXT_CHARS) -> str:
    """*value* as one scrubbed line, cut to *cap*; brackets defused so it cannot open a block."""
    from kiro_crew.member_goals import scrub_text

    text = " ".join(scrub_text(str(value or "")).split())
    text = text.replace("[", "(").replace("]", ")")
    return text[:cap].rstrip()


def card_line(outcome: str, rec: Mapping[str, Any]) -> str:
    """The one line saying the user answered card *rec* with *outcome*.

    ``[CHANGE CARD RESULTS]`` (``chat_turn/turn_dispatch_gates``) reports a status
    the thread has not heard yet in the same wake turn, with the card's title, kind,
    summary and error, so that answer gets a fixed line pointing there and is not
    restated. Only an answer the block cannot carry names the card itself.
    """
    piece = _CARD_UNREPORTED_PIECES.get(outcome)
    heard = rec.get("reported_status") == rec.get("status")
    if piece is None or (outcome == CARD_APPLY_FAILED and not heard):
        return crewmate_prompts.text(_CARD_ANSWERED)
    detail = ""
    error_text = _flat((rec.get("error") or {}).get("message", ""))
    if error_text:
        detail = crewmate_prompts.fill("user_action.detail_error", text=error_text)
    return crewmate_prompts.fill(
        piece,
        title=_flat(rec.get("title")),
        kind=_flat(rec.get("kind"), 64),
        detail=detail,
    )


def terminal_line(
    outcome: str,
    *,
    source: str,
    reason: str,
    command: str,
    output: Mapping[str, Any] | None = None,
) -> str:
    """The lines saying what became of a command the user chose to run in a terminal.

    *output* is what the run printed (``terminal_run_output.RunOutput.as_note``):
    ``text`` (already scrubbed and cut), ``exit_code`` (None when the shell did not
    report one), ``done`` (False: still running at the wait's end), ``seconds``
    (that wait), ``cut`` (earlier output left out) and ``interrupted`` (another
    line was submitted to the tab first, so the read stopped there) and
    ``confirmed`` (False: the shell never marked that it took the command) and
    ``closed`` (the tab closed or its shell ended before the command did) and
    ``background`` (it left a job running) and ``maybe_background`` (it may have). With it the head says how
    the run ended and the text follows the command, fenced as data.
    """
    if output is not None and outcome == TERMINAL_RAN:
        return _terminal_output_lines(source=source, command=command, output=output)
    source_key = _TERMINAL_SOURCES.get(source) or _TERMINAL_SOURCES[_DEFAULT_SOURCE]
    where = crewmate_prompts.text(source_key)
    if outcome == TERMINAL_FAILED:
        reason_key = _TERMINAL_REASONS.get(reason) or _TERMINAL_REASONS[_DEFAULT_REASON]
        why = crewmate_prompts.text(reason_key)
        head = crewmate_prompts.fill(_TERMINAL_PIECES[outcome], source=where, reason=why)
    else:
        head = crewmate_prompts.fill(_TERMINAL_PIECES[outcome], source=where)
    return "\n".join([head, *_command_fence(command)])


def _command_fence(command: str) -> list[str]:
    from kiro_crew.context_assembly import markers
    from kiro_crew.member_goals import scrub_text

    body = markers.neutralize_user_action_command_close(scrub_text(command)).strip()
    if len(body) > MAX_COMMAND_CHARS:
        body = body[:MAX_COMMAND_CHARS].rstrip() + " …"
    return [_BEGIN, body, _END]


def _terminal_output_lines(*, source: str, command: str, output: Mapping[str, Any]) -> str:
    code = output.get("exit_code")
    if output.get("closed"):
        status = crewmate_prompts.text("user_action.terminal_status_closed")
    elif output.get("background"):
        status = crewmate_prompts.text("user_action.terminal_status_background")
    elif output.get("interrupted") and output.get("done") and isinstance(code, int):
        status = crewmate_prompts.fill("user_action.terminal_status_answered_exit", code=str(code))
    elif output.get("interrupted") and output.get("done"):
        status = crewmate_prompts.text("user_action.terminal_status_answered")
    elif output.get("interrupted"):
        status = crewmate_prompts.text("user_action.terminal_status_interrupted")
    elif output.get("confirmed") is False:
        status = crewmate_prompts.fill(
            "user_action.terminal_status_unconfirmed", seconds=str(int(output.get("seconds") or 0))
        )
    elif not output.get("done"):
        status = crewmate_prompts.fill(
            "user_action.terminal_status_running", seconds=str(int(output.get("seconds") or 0))
        )
    elif isinstance(code, int):
        status = crewmate_prompts.fill("user_action.terminal_status_exit", code=str(code))
    else:
        status = crewmate_prompts.text("user_action.terminal_status_done")
    if output.get("maybe_background") and not output.get("background"):
        status += " " + crewmate_prompts.text("user_action.terminal_maybe_background")
    if source == TERMINAL_SOURCE_COMPOSER:
        head = crewmate_prompts.fill("user_action.terminal_typed_output", status=status)
    else:
        source_key = _TERMINAL_SOURCES.get(source) or _TERMINAL_SOURCES[_DEFAULT_SOURCE]
        where = crewmate_prompts.text(source_key)
        head = crewmate_prompts.fill("user_action.terminal_ran_output", source=where, status=status)
    from kiro_crew.context_assembly import markers
    from kiro_crew.member_goals import scrub_text

    raw = scrub_text(str(output.get("text") or ""))
    text = markers.neutralize_user_action_output(raw).strip("\n")
    body = [crewmate_prompts.text("user_action.terminal_output_cut")] if output.get("cut") else []
    body.append(text or crewmate_prompts.text("user_action.terminal_output_empty"))
    return "\n".join([head, *_command_fence(command), _OUTPUT_BEGIN, *body, _OUTPUT_END])


def prompt(lines: list[str], dropped: int = 0) -> str:
    """The hidden turn that hands the crewmate every queued answer, oldest first.

    *dropped* is how many older lines the thread's queue let go past its cap; it is
    said once, so the crewmate knows the list is not the whole of it.
    """
    preamble = crewmate_prompts.text("wake.preamble").rstrip()
    out = [USER_ACTION_PREFIX + " " + preamble, "", crewmate_prompts.text("user_action.head")]
    if dropped > 0:
        out.append(crewmate_prompts.fill("user_action.dropped", count=str(dropped)))
    out.extend(lines)
    out.extend(["", crewmate_prompts.text("user_action.guidance")])
    return "\n".join(out)


def step_outcome(
    before: Mapping[str, Any] | None, after: Mapping[str, Any], op: str, *, refused: bool
) -> str | None:
    """What one card step the user pressed settled, from the record before and after it.

    An Apply that reached ``applied``, ``partial`` or ``failed`` (each stamps a new
    ``finished_at``); an Undo that reached ``undone``, or one that was refused and
    left the change in place. A step in the middle of a plan, a poll still
    waiting, a replay of a finished card and a refusal that put the card back as
    it was settle nothing.
    """
    from kiro_crew.change_card_catalog import OP_APPLY, OP_UNDO

    status = after.get("status")
    prior = before or {}
    if op == OP_APPLY:
        if prior.get("status") == status and prior.get("finished_at") == after.get("finished_at"):
            return None
        return {"applied": CARD_APPLIED, "partial": CARD_PARTIAL, "failed": CARD_APPLY_FAILED}.get(
            str(status)
        )
    if op == OP_UNDO:
        if status == "undone":
            return None if prior.get("status") == "undone" else CARD_UNDONE
        changed = (after.get("error") or None) != (prior.get("error") or None)
        if status in ("applied", "partial") and after.get("error") and (refused or changed):
            return CARD_UNDO_FAILED
    return None


def _crewmate_thread(state: Any, slot_key: Any) -> Any:
    from kiro_crew.dashboard.mate_thread_wakes import is_crewmate_thread

    if state is None or not isinstance(slot_key, str) or not slot_key:
        return None
    slot = state.get_slot(slot_key)
    return slot if is_crewmate_thread(slot) else None


def note_card(state: Any, rec: Mapping[str, Any], outcome: str | None, *, own_wake: bool) -> bool:
    """Queue *outcome* of card *rec* on the crewmate thread that raised it. Never raises.

    Nothing for a card raised anywhere but a crewmate's own pinned thread, and
    nothing for an apply whose route already woke the crewmate (*own_wake*). A
    goal card's apply and Undo say nothing either, whatever its plan's steps:
    ``rfc-crewmate-goals`` §3.8 has a new goal wake through its own nudge, and an
    Undo or a small edit send nothing. A milestones card's Decline says nothing:
    ``rfc-crewmate-heartbeat`` §3.2 reports it once at the thread's next turn.
    """
    try:
        if outcome not in CARD_OUTCOMES or (own_wake and outcome in _OWN_WAKE_OUTCOMES):
            return False
        if rec.get("kind") == _KIND_GOAL and outcome in _GOAL_SILENT_OUTCOMES:
            return False
        if rec.get("kind") == _KIND_MILESTONES and outcome in _MILESTONES_SILENT_OUTCOMES:
            return False
        slot = _crewmate_thread(state, rec.get("slot_key"))
        if slot is None:
            logger.debug("card %s answer told nobody: not a crewmate thread", rec.get("id"))
            return False
        line = card_line(outcome, rec)
        from kiro_crew.dashboard.mate_thread_wakes import queue_user_action

        # One pointer to the block covers every card it lists.
        return queue_user_action(state, slot.key, line, once=True)
    except Exception:
        logger.debug("card %s answer note failed", rec.get("id"), exc_info=True)
        return False


def note_terminal_run(
    state: Any,
    slot_key: str,
    *,
    outcome: str,
    source: str,
    reason: str,
    command: str,
    output: Mapping[str, Any] | None = None,
) -> bool:
    """Queue what became of a Run in terminal on crewmate thread *slot_key*. Never raises."""
    try:
        slot = _crewmate_thread(state, slot_key)
        if slot is None or outcome not in TERMINAL_OUTCOMES:
            logger.debug("terminal run on %s told nobody", slot_key)
            return False
        if source == TERMINAL_SOURCE_COMPOSER and output is None:
            # A typed ! command is the user's own: only what it printed is news.
            return False
        line = terminal_line(outcome, source=source, reason=reason, command=command, output=output)
        from kiro_crew.dashboard.mate_thread_wakes import queue_user_action

        return queue_user_action(state, slot.key, line)
    except Exception:
        logger.debug("terminal run note on %s failed", slot_key, exc_info=True)
        return False
