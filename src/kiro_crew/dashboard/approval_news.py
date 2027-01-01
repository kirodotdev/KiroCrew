"""What the agent is told about an approval card that closed after its turn had ended.

A card outlives its turn's wait (``deferred_approvals``), and the agent was told that it is
open. So it is told when the card closes, also when nothing is approved:

* the person rejected the call and typed no words;
* the chat was stopped, which closes its open cards (:func:`tell_stopped`);
* the gateway stopped. The card is never drawn again: the call did not run, and it asks
  anew when the agent makes it again.

An ordinary chat gets that as a note in its next prompt (``_pending_subagent_failures``, the
queue a turn in the tab and one in a linked channel both read), and no turn starts for it. It
names the call only when one of the chat's own turns asked and one of them reads it
(:func:`for_turn`). A worker of a conductor gets a turn (:func:`start_turn`), since nobody writes to it and its
conductor waits for its report. That turn opens with the marks of the turn that asked
(``approval_opener.OpenerMarks``). A stopped worker is left stopped: it gets the note.

A conductor reads its worker's card as open too, so its next prompt says when such a card
closed with nothing approved (:func:`tell_conductor`): it would go on to ask for an answer.

:func:`record_stop` closes the open cards at a stop, those that wait to start a sub-agent
included (:func:`_close_start_cards`), writes a row in each chat and keeps what
their agents are still to hear, marks included, in a signed record the sandbox masks
(:mod:`kiro_crew.kept_grants`). :func:`take_after_start` takes that record once.

A crash runs no stop. So the same is kept for the cards open now, each time one opens or
closes (:func:`note_open_cards`), and a start that finds it writes the rows and the notes. It
starts no turn: after a crash no chat goes on by itself. The background jobs that run now are
kept in the same record (:mod:`kiro_crew.dashboard.crash_jobs`).

Spec: ``docs/system-specs/modules/learn-cron-dashboard.md`` (Approval prompts).
"""

from __future__ import annotations

import asyncio
import dataclasses
import functools
import json
import logging
import threading
import time
from collections.abc import Collection
from typing import Any

from kiro_crew import kept_grants
from kiro_crew.dashboard import crash_jobs, deferred_approvals
from kiro_crew.dashboard.approval_opener import NO_OPENER, OpenerMarks, marks_to_reopen
from kiro_crew.dashboard.state import APPROVAL_ANSWERED_RECOVERY_PREFIX
from kiro_crew.external_message_contract import with_out_of_memory

logger = logging.getLogger(__name__)

#: The kind the record is signed as (``kept_grants.read_record``).
_RECORD_KIND = "closed_cards"
#: The kind the open cards are signed as.
_OPEN_KIND = "open_cards"
#: Whether this process may keep its open cards: the last one's were read. On the state.
_OPEN_READY_ATTR = "_open_cards_ready"
#: Whether the open cards changed since they were last kept. On the state.
_OPEN_CHANGED_ATTR = "_open_cards_changed"
#: How many stops closed the open cards: what was read before one is not kept. On the state.
_OPEN_STOPS_ATTR = "_open_cards_stops"
#: The task that keeps them, on the state.
_OPEN_TASK_ATTR = "_open_cards_task"
#: Most characters of the record's items, below ``kept_grants``' bound on a record.
_RECORD_CHARS_MAX = 192 * 1024
#: The turns this start still owes, on the dashboard state: a stop before they start keeps
#: them for the next one.
_OWED_ATTR = "_closed_card_turns"
#: The most of a call's title the chat's row shows.
_ROW_TITLE_MAX = 200
#: One read and write of the record at a time: a stop can come while the start takes it.
_disk = threading.Lock()

#: What every text here opens with.
_HEAD = f"{APPROVAL_ANSWERED_RECOVERY_PREFIX}\n"
_REJECTED = f"{_HEAD}The person rejected the call that was waiting for approval"
#: How ``deferred_approvals.answer_text`` opens a refusal that was the host's own.
_REFUSED = f"{_HEAD}The call that was waiting for approval was refused"
_STOPPED = f"{_HEAD}The approval card for this call closed because the chat was stopped"
_CLOSED = f"{_HEAD}The approval card for this call closed when Kiro Crew restarted"
#: The same news for a turn the call's text is not for.
_REJECTED_UNNAMED = (
    f"{_HEAD}A call of an earlier turn that was waiting for approval was rejected. It did not run and "
    "its card is closed. Do not make it again unless the person who wanted it asks for it."
)
_REFUSED_UNNAMED = (
    f"{_HEAD}A call of an earlier turn that was waiting for approval was refused by Kiro Crew itself, "
    "not by a person. It did not run and its card is closed. Do not make it again unless the "
    "person who wanted it asks for it."
)
_STOPPED_UNNAMED = (
    f"{_HEAD}The approval card for a call of an earlier turn closed because the chat was stopped. "
    "Nobody answered it and the call did not run. There is no card to answer now. Do not make "
    "it again unless the person who wanted it asks for it."
)
_CLOSED_UNNAMED = (
    f"{_HEAD}The approval card for a call of an earlier turn closed when Kiro Crew restarted. Nobody "
    "answered it and the call did not run. There is no card to answer now. If the person who "
    "wanted the call asks for it again, make it again: that asks for approval anew."
)
#: What a chat that was closed with a card open is told once it is opened again.
_CHAT_CLOSED = (
    f"{_HEAD}An approval card of an earlier turn closed when this chat was closed. Nobody answered "
    "it and the call did not run. There is no card to answer now, whatever the messages above say. "
    "If the person still wants the call, make it again: that asks for approval anew."
)
#: What a fork is told of the cards open in the chat it was copied from. It is read later,
#: when such a card can be answered already, so it does not say that one is open.
_OPEN_ELSEWHERE = (
    f"{_HEAD}This chat is a copy of another one. The approval card the copied messages speak of "
    "was not copied: it belongs to the first chat, and an answer to it counts only there. "
    "Nothing waits for approval in this chat."
)


def tell_closed_chat(state: Any, slot: Any) -> None:
    """Keep for the agent of *slot*, a chat that is being closed, that its open card closed
    too: the chat can be opened again, and its messages say that a call waits."""
    from kiro_crew.dashboard.chat_utils_slots import effective_session_key
    from kiro_crew.owner_actions import notes

    if slot.memory_mode == "persistent":
        notes.hold(state, effective_session_key(slot), _CHAT_CLOSED)


def tell_fork(slot: Any, fork: Any) -> None:
    """Tell *fork*'s agent, in its first prompt, that the cards *slot* has open are not here:
    the copied transcript says that a call waits."""
    if deferred_approvals.open_card_rows(slot):
        fork._pending_subagent_failures.append(_OPEN_ELSEWHERE)


#: What ended a worker's card, as its conductor is told (:func:`tell_conductor`).
BY_REJECTION = "the call was rejected"
BY_STOP = "that chat was stopped and nobody answered the card"
BY_RESTART = "Kiro Crew restarted and nobody answered the card"
#: Asked of a worker with a rejection: its conductor waits on what it last reported.
_REPORT_AGAIN = (
    "\n\nIf your last work_report says that you wait for this approval, that is over: report "
    "again with work_report what happened and what you do now."
)


@dataclasses.dataclass(frozen=True)
class _Lineage:
    """Every open chat's row and parent. One read walks all of them."""

    rows: dict[str, dict[str, Any]]
    parents: dict[str, Any]


def _lineage(state: Any) -> _Lineage:
    from kiro_crew import crew_mode
    from kiro_crew.dashboard.session_control_parts.crew_filing import _frame_parents

    parents = _frame_parents(state)
    try:
        rows = crew_mode.live_stamp_rows(
            state._slots, parents, settled=crew_mode.lineage_is_settled()
        )
    except Exception:
        logger.warning("Could not tell which chats are workers", exc_info=True)
        rows = {}
    return _Lineage(rows, parents or {})


def is_worker(state: Any, slot: Any, lineage: _Lineage | None = None) -> bool:
    """Whether a conductor or a Bot dispatched *slot*, as the session list stamps it.

    A caller that asks for several chats reads *lineage* once and passes it.
    """
    from kiro_crew import crew_mode

    row = (lineage or _lineage(state)).rows.get(slot.key, {})
    return bool(row.get(crew_mode.WORKER_FIELD) or row.get(crew_mode.MATE_ROOT_FIELD))


def rejected_note(named: str) -> str:
    """What the next prompt says of the call *named*, which the person rejected."""
    return (
        f"{_REJECTED}:\n{named}\n\n"
        "It did not run and its card is closed. Do not make it again unless the person asks "
        "for it."
    )


def stopped_note(named: str) -> str:
    """What the next prompt says of the call *named*, whose card a Stop of the chat closed."""
    return (
        f"{_STOPPED}:\n{named}\n\n"
        "Nobody answered it and the call did not run. There is no card to answer now. Do not "
        "make it again unless the person asks for it."
    )


def _conductor_text(worker: str, how: str) -> str:
    """What the conductor of the session *worker* is told. The call is not named: only that
    chat's own turns read it."""
    return (
        f"{_HEAD}An approval card that waited in the chat of your worker session {worker} is "
        f"closed: {how}. The call did not run. Do not ask the person to approve it. Read that "
        "worker's last messages before you say what it waits for."
    )


def closed_text(named: str) -> str:
    """What the agent is told of the call *named*, whose card a stop closed."""
    return (
        f"{_CLOSED}:\n{named}\n\n"
        "Nobody answered it and the call did not run. There is no card to answer now, so do "
        "not ask the person to approve it. If the call is still needed, make it again: that "
        "asks the person anew."
    )


def for_turn(lines: list[str], *, chats_own: bool) -> list[str]:
    """The queued *lines* as a turn may read them.

    A note here names a call, with its input. Only one of the chat's own turns
    (``approval_opener.is_chats_own``) reads that: a person in a linked channel, or an app,
    is told no more than that a card closed.
    """
    return lines if chats_own else [_unnamed(line) for line in lines]


def _unnamed(line: str) -> str:
    if line.startswith(_REJECTED):
        return _REJECTED_UNNAMED
    if line.startswith(_REFUSED):
        return _REFUSED_UNNAMED
    if line.startswith(_STOPPED):
        return _STOPPED_UNNAMED
    return _CLOSED_UNNAMED if line.startswith(_CLOSED) else line


def _note(entry: Any, line: str) -> str:
    """*line* about the card *entry*, as a later turn of its chat may read it: a call of
    another opener, or one of a turn that saves nothing to memory, is not named."""
    return line if not (entry.asked_by.opener or entry.saves_nothing) else _unnamed(line)


def ask_for_report(state: Any, slot: Any, text: str) -> str:
    """*text* about a rejection, with the ask to report again when *slot* is a worker."""
    return text + _REPORT_AGAIN if is_worker(state, slot) else text


def _in_panel(slot: Any, card: Any) -> bool:
    """Whether the desktop agent's panel shows the request of the row *card* of *slot*: no other
    one, and no other run of the routine, began since. The page reads the rows so, too
    (``desktopAgentFeed``)."""
    from kiro_crew.dashboard.desktop_agent_sessions import is_desktop_chat

    for row in reversed(slot.messages if is_desktop_chat(slot) else []):
        meta = row.get("meta") or {}
        if row is card or meta.get("routine") or (row["role"] == "user" and not meta.get("steer")):
            return row is card
    return False


async def tell_rejected(state: Any, slot: Any, entry: Any, text: str) -> None:
    """Tell *slot*'s agent of a plain rejection of the card *entry*, which no turn was told."""
    from kiro_crew.dashboard import desktop_replies
    from kiro_crew.dashboard.state import append_and_surface

    if is_worker(state, slot):
        start_turn(state, slot, text, entry.asked_by, saves_nothing=entry.saves_nothing)
        return
    failed = text.startswith(_REFUSED)
    told = text if failed else rejected_note(entry.named)
    slot._pending_subagent_failures.append(_note(entry, told))
    if not _in_panel(slot, entry.row):
        return
    # It shows the agent's last words, which say that the card waits.
    line = await desktop_replies.not_allowed(slot, failed=failed)
    # Still, once the settings are read. One line does for all of its cards.
    shown = _in_panel(slot, entry.row) and slot.messages[-1]["content"] != line
    if shown and not slot.is_closing:
        meta = {"localCommand": True, "ending": "not-done"}
        append_and_surface(state, slot, "assistant", line, "msg msg-a", meta=meta)


def tell_stopped(state: Any, slot: Any, entry: Any) -> None:
    """Tell *slot*'s agent, in its next prompt, that a Stop closed the card *entry*."""
    if slot.is_closing or state._slots.get(slot.key) is not slot:
        return
    slot._pending_subagent_failures.append(_note(entry, stopped_note(entry.named)))


def conductor_of(state: Any, slot: Any, lineage: _Lineage | None = None) -> Any:
    """The open chat that dispatched the worker *slot*; ``None`` when *slot* is no worker."""
    lineage = lineage or _lineage(state)
    if not is_worker(state, slot, lineage):
        return None
    parent = lineage.parents.get(slot.key)
    # With the crew log off no parent is on record, only who made the chat.
    key = (parent or {}).get("key") or slot._created_by
    return state._slots.get(key) if key else None


def tell_conductor(state: Any, slot: Any, how: str, lineage: _Lineage | None = None) -> None:
    """Tell the conductor of the worker *slot*, in its next prompt, *how* a card ended."""
    conductor = conductor_of(state, slot, lineage)
    if conductor is None or conductor.is_closing:
        return
    line = _conductor_text(slot.key, how)
    if line not in conductor._pending_subagent_failures:
        conductor._pending_subagent_failures.append(line)


def start_turn(
    state: Any, slot: Any, text: str, asked_by: OpenerMarks, *, saves_nothing: bool
) -> None:
    """Start, or queue, the turn that tells *slot*'s agent *text* about a card.

    It opens with the marks *asked_by* of the turn that asked. *saves_nothing*: that turn
    saved nothing to memory, so this one does not either.
    """
    from kiro_crew.dashboard.chat_delivery import EXPANSIONS_OFF_META_KEY
    from kiro_crew.dashboard.chat_runner import _run_chat
    from kiro_crew.dashboard.chat_utils_injected_rows import APPROVAL_ANSWERED_PROMPT_KIND
    from kiro_crew.dashboard.slot_buffers import flush_restored_hold
    from kiro_crew.shared_crew import turn_gate
    from kiro_crew.shared_crew.contracts import MESSAGE_AUTHOR_META_KEY

    # A person's note that is still held goes above this turn's row.
    flush_restored_hold(slot, logger=logger)
    marks = marks_to_reopen(slot, asked_by)
    waiting = {item["id"] for item in slot._queue}
    # Started now it is charged to the same person as from the queue (``queue_drain``), and
    # is no part of the turn this task was made in.
    asker = turn_gate.queued_initiator([{"meta": {MESSAGE_AUTHOR_META_KEY: marks.author}}])
    with turn_gate.independent_turn(), turn_gate.initiated_by(asker):
        slot.enqueue_or_run_prompt(
            text,
            functools.partial(
                _run_chat,
                _synthetic_payload=True,
                _text_injected=True,
                # It can hold a person's words, and a skill they name there is only named.
                _expansions_off=True,
                **marks.run_kwargs(),
            ),
            state,
            extra_meta={
                EXPANSIONS_OFF_META_KEY: True,
                **marks.entry_meta(),
                # The call is the asking turn's, whatever the person wrote since.
                **(with_out_of_memory(None) if saves_nothing else {}),
            },
            author=marks.author,
            gateway_prompt_kind=APPROVAL_ANSWERED_PROMPT_KIND,
        )
    for item in slot._queue:
        if item["id"] not in waiting:
            marks.stamp(item)
    state.push_slots_update()


# ── across a stop ──


async def record_stop(state: Any, *, restart: bool, woken: Collection[str] = ()) -> None:
    """Close the open cards and keep what their agents are still to hear.

    Called by every way the gateway stops, before it saves the chats
    (``interrupted_job_turns.record_stop``). *restart*: a planned restart; after any other
    stop only a start of another build starts a worker's turn. A chat in *woken* gets a turn
    from that start anyway, and one whose turn runs now is resumed: each hears it there.
    Bounded; never raises.
    """
    try:
        setattr(state, _OPEN_STOPS_ATTR, _stops(state) + 1)
        ready = getattr(state, _OPEN_READY_ATTR, False) is True
        rows: _ConductorRows = {}
        items = _close_cards(state, frozenset(woken), rows)
        try:
            items += await _close_start_cards(state, frozenset(woken), rows)
        except Exception:  # noqa: BLE001 -- the other cards' news is still kept
            logger.warning("closed approval cards: a sub-agent's start was not told", exc_info=True)
        items += _untold(state)
        try:
            await asyncio.wait_for(asyncio.to_thread(_save, items, restart, ready), timeout=2.0)
        finally:
            if rows:  # Also when the record failed: the rows are then all that tells.
                await asyncio.wait_for(_write_conductor_rows(state, rows), timeout=2.0)
    except Exception:  # noqa: BLE001 -- on a stop path: the rows still tell the person
        logger.warning("closed approval cards: the stop was not fully recorded", exc_info=True)


@dataclasses.dataclass(frozen=True)
class _Closed:
    """One card a stop closed, as its chat is told of it."""

    #: How the agent is told which call it was, and the row's words for it.
    named: str
    title: str
    asked_by: OpenerMarks
    saves_nothing: bool
    #: Whether the chat's own agent made the call: only then is it told.
    agents_own: bool = True


#: The rows due in the conductors' chats, each with its chat, by conductor and worker: one for
#: a worker whose tool's card and start card both closed.
_ConductorRows = dict[tuple[str, str], tuple[Any, str]]


def _close_cards(
    state: Any, woken: frozenset[str], conductor_rows: _ConductorRows
) -> list[dict[str, Any]]:
    """Close each open card with a row in its chat; what the agents are to hear.

    The rows due in a worker's conductor go to *conductor_rows*, each with its chat.
    """
    items: list[dict[str, Any]] = []
    lineage: _Lineage | None = None
    for slot in list(state._slots.values()):
        closed = []
        for entry in list(slot._deferred_approvals.values()):
            if entry.future.done():
                continue
            # Its Slack post closes too: a click there after the start would find no card.
            deferred_approvals.retire(slot, entry.request_id)
            title = _title(entry)
            closed.append(_Closed(entry.named, title, entry.asked_by, entry.saves_nothing))
        if closed:
            lineage = lineage or _lineage(state)
            items += _tell_closed(state, slot, closed, woken, conductor_rows, lineage)
    return items


async def _close_start_cards(
    state: Any, woken: frozenset[str], conductor_rows: _ConductorRows
) -> list[dict[str, Any]]:
    """:func:`_close_cards` for the cards that wait to start a sub-agent.

    No turn waits on one, and the run it would start has no record on disk: the next start
    knows of neither.
    """
    from kiro_crew.dashboard.answering_mode import run_follows
    from kiro_crew.dashboard.chat_utils_slots import effective_session_key
    from kiro_crew.dashboard.deny_override import _crew_is_owners_alone
    from kiro_crew.dashboard.state import _displaying_slot
    from kiro_crew.subagent_manager.admission.spawn_preview import spawn_approval_reason
    from kiro_crew.subagent_manager.start_cards import cancel_rows, close_waiting

    items: list[dict[str, Any]] = []
    in_chat: dict[str, tuple[Any, list[_Closed]]] = {}
    manager = getattr(state, "subagents", None)
    runs = close_waiting(manager)
    # Read now: the ended wait takes its card off this list.
    shown = {run.id: (state._pending_approvals.get(f"spawn:{run.id}") or {}) for run in runs}
    # The queue says that a run never started before its chat does.
    for run in await cancel_rows(manager, runs):
        asked = spawn_approval_reason(run.task)
        named = f"{asked}\nThe sub-agent {run.id} never started, so it sends no answer."
        # Whose turn asked is known only for a turn of the chat's own.
        own = _crew_is_owners_alone() and run_follows(run)
        slot = state._slots.get(shown[run.id].get("slot")) or _displaying_slot(
            state, run.root_session_key or run.parent_session_key
        )
        card = _Closed(
            named=named,
            title=f"Start sub-agent: {asked.removeprefix('spawn_run(').removesuffix(')')}",
            asked_by=OpenerMarks() if own else OpenerMarks(NO_OPENER),
            saves_nothing=run.memory_mode != "persistent",
            agents_own=slot is None or effective_session_key(slot) == run.parent_session_key,
        )
        if slot is not None:
            in_chat.setdefault(slot.key, (slot, []))[1].append(card)
        elif run.depth == 1 and not card.saves_nothing:
            # A channel's conversation no tab shows: its next turn reads the note.
            text = _note(card, closed_text(named))
            items.append({"slot": "", "session": run.parent_session_key, "text": text})
    lineage = _lineage(state) if in_chat else None
    for slot, closed in in_chat.values():
        items += _tell_closed(state, slot, closed, woken, conductor_rows, lineage)
    return items


def _tell_closed(
    state: Any,
    slot: Any,
    closed: list[_Closed],
    woken: frozenset[str],
    conductor_rows: _ConductorRows,
    lineage: _Lineage | None,
) -> list[dict[str, Any]]:
    """Write a row in *slot* for each card in *closed*; what its agent is to hear."""
    from kiro_crew.dashboard.chat_utils_slots import effective_session_key
    from kiro_crew.dashboard.slot_projection import turn_in_flight
    from kiro_crew.dashboard.state import _cut_streamed_segment, append_and_surface

    items: list[dict[str, Any]] = []
    # A turn may be streaming: its text so far stays whole above the rows.
    _cut_streamed_segment(slot)
    worker = is_worker(state, slot, lineage)
    turn = worker and slot.key not in woken and not turn_in_flight(slot)
    if worker and (conductor := conductor_of(state, slot, lineage)) is not None:
        tell_conductor(state, slot, BY_RESTART, lineage)
        conductor_rows[conductor.key, slot.key] = (conductor, _conductor_row(slot))
    for card in closed:
        # The row names the call, so it stays where the asking turn's rows do.
        meta = with_out_of_memory(None) if card.saves_nothing else None
        row = _card_row(card.title, worker=worker)
        append_and_surface(state, slot, "notice", row, "msg msg-warn", meta=meta)
        # An incognito chat: no later start brings it back, and it leaves no file.
        if slot.memory_mode != "persistent" or not card.agents_own:
            continue
        item = {
            "slot": slot.key,
            "session": effective_session_key(slot),
            "text": _note(card, closed_text(card.named)),
        }
        if turn and card.asked_by.opener != NO_OPENER:
            item["turn_text"] = closed_text(card.named)
            item["marks"] = dataclasses.asdict(card.asked_by)
            item["saves_nothing"] = card.saves_nothing
        items.append(item)
    return items


def _title(entry: Any) -> str:
    """A row's words for the call of the card *entry*."""
    return entry.named.split("\n", 1)[0]


def _card_row(title: str, *, worker: bool) -> str:
    """The row a chat shows of the card for *title* that this process's end closed."""
    title = title[:_ROW_TITLE_MAX]
    row = f'⚠ The approval card for "{title}" closed when Kiro Crew restarted. It did not run.'
    # A worker is told by itself, and asks anew when it still needs the call.
    return row if worker else f"{row} Ask again to run it."


def _conductor_row(slot: Any) -> str:
    """The row the conductor of the worker *slot* shows of such a card."""
    return (
        f'⚠ The approval card in the chat "{slot.title or slot.key}" closed when Kiro Crew '
        "restarted. The call did not run."
    )


async def _write_conductor_rows(state: Any, rows: _ConductorRows) -> None:
    """Write each row in its conductor's chat, below its own words about a card that waits,
    which the person reads first. A chat nobody opened is read from the disk off the loop."""
    from kiro_crew.dashboard.state import (
        _cut_streamed_segment,
        append_and_surface,
        load_window_off_loop,
    )

    for conductor, row in rows.values():
        await load_window_off_loop(conductor)
        _cut_streamed_segment(conductor)
        append_and_surface(state, conductor, "notice", row, "msg msg-warn")


def _untold(state: Any) -> list[dict[str, Any]]:
    """What this process was still to tell: notes no prompt took, and turns not started."""
    from kiro_crew.dashboard.chat_utils_slots import effective_session_key

    owed = getattr(state, _OWED_ATTR, None)
    items = list(owed) if isinstance(owed, list) else []
    queues = [
        (slot.key, effective_session_key(slot), slot._pending_subagent_failures)
        for slot in list(state._slots.values())
        if slot.memory_mode == "persistent"
    ]
    held = getattr(state, "owner_action_held_notes", None)
    if isinstance(held, dict):
        queues += [("", session, lines) for session, lines in held.items()]
    for slot_key, session, lines in queues:
        items += [
            # A build before these two notes knows no form of them to show a linked channel.
            {
                "slot": slot_key,
                "session": session,
                "text": _unnamed(line) if line.startswith((_STOPPED, _REFUSED)) else line,
            }
            for line in lines
            if line.startswith((APPROVAL_ANSWERED_RECOVERY_PREFIX, crash_jobs.NOTE_PREFIX))
        ]
    return items


def _save(items: list[dict[str, Any]], restart: bool, open_is_ours: bool) -> None:
    """Write the record, beside what an earlier stop left that no start took. BLOCKING.

    *open_is_ours*: the record of the open cards is this process's. Else it is what a crash
    left and this start has not read yet: the next one does.
    """
    with _disk:
        _write(items, restart)
        if open_is_ours:  # The stop closed the cards: they are in the record just written.
            _drop_open()


def _write(items: list[dict[str, Any]], restart: bool) -> None:
    from kiro_crew.dashboard.restart_resume import running_build

    left = kept_grants.read_record(kept_grants.CLOSED_CARDS_RECORD, _RECORD_KIND) or {}
    items = [*_items_of(left), *items]
    if not items:
        return
    kept = _within_bound(items)
    body = {"at": time.time(), "restart": restart, "build": running_build(), "items": kept}
    if not kept_grants.write_record(kept_grants.CLOSED_CARDS_RECORD, _RECORD_KIND, body):
        raise OSError("the record was not written")


def _within_bound(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """*items* as far as a record holds them, the newest first to stay."""
    kept: list[dict[str, Any]] = []
    size = 0
    for item in reversed(items):
        size += len(json.dumps(item))
        if size > _RECORD_CHARS_MAX:
            logger.warning(
                "closed approval cards: %d not kept for the next start", len(items) - len(kept)
            )
            break
        kept.insert(0, item)
    return kept


def _items_of(body: dict[str, Any]) -> list[dict[str, Any]]:
    items = body.get("items")
    return [item for item in items if isinstance(item, dict)] if isinstance(items, list) else []


def owed_worker_names() -> frozenset[str]:
    """The chats this start owes a turn, read without taking the record. BLOCKING.

    The open-tab restore builds these past its budget, as it does those a cut job wakes
    (``interrupted_job_turns.pending_wake_names``). Never raises.
    """
    try:
        items, turns = _read()
        return frozenset(str(item.get("slot")) for item in items if turns and "marks" in item)
    except Exception:  # noqa: BLE001 -- the restore goes on by its budget alone
        logger.warning("closed approval cards: the record was not read", exc_info=True)
        return frozenset()


def _take() -> tuple[list[dict[str, Any]], bool]:
    """:func:`_read`, taken off the disk. BLOCKING."""
    with _disk:
        items, turns = _read()
        if items and not kept_grants.void_record(kept_grants.CLOSED_CARDS_RECORD):
            return [], False  # Left on the disk it would be told at every start.
    return items, turns


def _read() -> tuple[list[dict[str, Any]], bool]:
    """The record's items, and whether this start may start their turns
    (``restart_resume.record_resumes``). BLOCKING."""
    from kiro_crew.dashboard.restart_resume import record_resumes, running_build

    body = kept_grants.read_record(kept_grants.CLOSED_CARDS_RECORD, _RECORD_KIND)
    if body is None:
        return [], False
    at = body.get("at")
    stop_build = None if body.get("restart") is True else str(body.get("build"))
    turns = isinstance(at, float) and record_resumes(
        at, stop_build=stop_build, build=running_build()
    )
    return _items_of(body), turns


# ── across a crash ──


def note_open_cards(state: Any) -> None:
    """Keep what the chats are to hear if this process dies now: a card opened or closed, or
    a background job started or ended.

    Written off the loop, one write at a time. Before the last process's were read
    (:func:`take_after_start`) nothing is written over them.
    """
    setattr(state, _OPEN_CHANGED_ATTR, True)
    task = getattr(state, _OPEN_TASK_ATTR, None)
    if getattr(state, _OPEN_READY_ATTR, False) is not True or (task and not task.done()):
        return
    task = asyncio.create_task(_keep_open_cards(state), name="open-cards-record")
    setattr(state, _OPEN_TASK_ATTR, task)
    state._background_tasks.add(task)
    task.add_done_callback(state._background_tasks.discard)


async def _keep_open_cards(state: Any) -> None:
    try:
        while getattr(state, _OPEN_CHANGED_ATTR, False):
            setattr(state, _OPEN_CHANGED_ATTR, False)
            await asyncio.to_thread(_save_open, state, _stops(state), _open_items(state))
    except Exception:  # noqa: BLE001 -- only a crash reads it
        logger.warning("open approval cards: not kept for a crash", exc_info=True)


def _open_items(state: Any) -> list[dict[str, Any]]:
    """What each chat with an open card or a running job, and its conductor, is told after a
    crash."""
    from kiro_crew.dashboard.chat_utils_slots import effective_session_key

    items: list[dict[str, Any]] = []
    lineage: _Lineage | None = None
    for slot in list(state._slots.values()):
        cards = [entry for entry in slot._deferred_approvals.values() if not entry.future.done()]
        if not cards or slot.memory_mode != "persistent":
            continue
        lineage = lineage or _lineage(state)
        worker = is_worker(state, slot, lineage)
        for entry in cards:
            items.append(
                {
                    "slot": slot.key,
                    "session": effective_session_key(slot),
                    "text": _note(entry, closed_text(entry.named)),
                    "row": _card_row(_title(entry), worker=worker),
                    "saves_nothing": entry.saves_nothing,
                }
            )
        conductor = conductor_of(state, slot, lineage)
        if conductor is not None and conductor.memory_mode == "persistent":
            items.append(
                {
                    "slot": conductor.key,
                    "session": effective_session_key(conductor),
                    "text": _conductor_text(slot.key, BY_RESTART),
                    "row": _conductor_row(slot),
                }
            )
    return items + crash_jobs.open_items(state, lineage)


def _stops(state: Any) -> int:
    count = getattr(state, _OPEN_STOPS_ATTR, 0)
    return count if isinstance(count, int) else 0


def _save_open(state: Any, stops: int, items: list[dict[str, Any]]) -> None:
    """Keep *items*, or nothing when no card is open. BLOCKING.

    Not once a stop came after they were read (*stops*): its own record has them.
    """
    with _disk:
        if _stops(state) != stops:
            return
        items = _within_bound(items)
        if not items:
            _drop_open()
        elif not kept_grants.write_record(
            kept_grants.OPEN_CARDS_RECORD, _OPEN_KIND, {"items": items}
        ):
            raise OSError("the record was not written")


def _drop_open() -> None:
    """Delete the record of the open cards. With none there the disk is not synced: a stop
    waits for this."""
    if (kept_grants.kept_dir() / kept_grants.OPEN_CARDS_RECORD).exists():
        kept_grants.void_record(kept_grants.OPEN_CARDS_RECORD)


def _take_open() -> list[dict[str, Any]]:
    """The cards that were open when the last process died, taken off the disk. BLOCKING."""
    with _disk:
        body = kept_grants.read_record(kept_grants.OPEN_CARDS_RECORD, _OPEN_KIND)
        items = [] if body is None else _items_of(body)
        if items and not kept_grants.void_record(kept_grants.OPEN_CARDS_RECORD):
            return []  # Left on the disk it would be told at every start.
    return items


async def _show_rows(state: Any, items: list[dict[str, Any]]) -> None:
    """Write the row of each of *items* in its chat, once the start has built the chat."""
    from kiro_crew.dashboard import owed_tabs
    from kiro_crew.dashboard.state import (
        _cut_streamed_segment,
        append_and_surface,
        load_window_off_loop,
    )

    for item in items:
        try:
            await owed_tabs.until_settled(state, str(item.get("slot")))
            slot = state._slots.get(item.get("slot"))
            if slot is None or slot.is_closing:
                continue
            await load_window_off_loop(slot)
            meta = with_out_of_memory(None) if item.get("saves_nothing") is True else None
            if isinstance(kind := item.get("kind"), str):
                meta = {**(meta or {}), "kind": kind}
            row = str(item.get("row"))
            # A person can have started a turn here while other chats were restored.
            _cut_streamed_segment(slot)
            append_and_surface(state, slot, "notice", row, "msg msg-warn", meta=meta)
        except Exception:  # noqa: BLE001 -- the note still tells the agent
            logger.warning("closed approval cards: no row in %s", item.get("slot"), exc_info=True)


async def _take_after_crash(state: Any) -> None:
    """Tell of the cards a crash closed, and keep this process's own from now on."""
    try:
        items = await asyncio.to_thread(_take_open)
        for item in items:
            if item.get("text"):  # A chat's own lost job is a row alone.
                _queue_note(state, item)
        if items:
            task = asyncio.create_task(_show_rows(state, items), name="crash-card-rows")
            state._background_tasks.add(task)
            task.add_done_callback(state._background_tasks.discard)
    except Exception:  # noqa: BLE001 -- the start goes on
        logger.warning("approval cards a crash closed: not told", exc_info=True)
    setattr(state, _OPEN_READY_ATTR, True)
    if getattr(state, _OPEN_CHANGED_ATTR, False) is True:
        note_open_cards(state)


async def take_after_start(state: Any) -> None:
    """Queue the notes the last stop left, and start its workers' turns once a turn can run.

    Awaited before the chats a restart cut are resumed, so their turns read the notes.
    Never raises.
    """
    await _take_after_crash(state)
    try:
        items, turns = await asyncio.to_thread(_take)
        owed = [item for item in items if turns and "marks" in item]
        for item in items:
            if item not in owed:
                _queue_note(state, item)
        if not owed:
            return
        setattr(state, _OWED_ATTR, owed)
        task = asyncio.create_task(_start_owed(state, owed), name="closed-card-turns")
        state._background_tasks.add(task)
        task.add_done_callback(state._background_tasks.discard)
    except Exception:  # noqa: BLE001 -- the rows still tell the person
        logger.warning("closed approval cards: not told after the start", exc_info=True)


def _queue_note(state: Any, item: dict[str, Any]) -> None:
    from kiro_crew.owner_actions import notes

    rec = {"slot_key": item.get("slot"), "session_key": item.get("session")}
    notes.queue_kept(state, {**rec, "text": item.get("text")})


async def _start_owed(state: Any, owed: list[dict[str, Any]]) -> None:
    """Start each turn of *owed*, after the waits of the resume after a restart."""
    from kiro_crew import crew_pause
    from kiro_crew.dashboard import owed_tabs
    from kiro_crew.dashboard.chat_resume_all import _memory_preparation_settled
    from kiro_crew.dashboard.mate_welcome import app_is_stopping
    from kiro_crew.dashboard.state import load_window_off_loop
    from kiro_crew.mcp_gateway.live_manager import wait_for_boot_apply

    try:
        # A paused Bot's worker keeps its turn in the queue.
        await crew_pause.ensure_loaded()
        await wait_for_boot_apply("the turns about closed approval cards")
        await _memory_preparation_settled(state)
    except Exception:  # noqa: BLE001 -- each chat's next prompt tells it then
        logger.warning("closed approval cards: no turn can start", exc_info=True)
        while owed:
            _queue_note(state, owed.pop(0))
        return
    while owed:
        item = owed[0]
        try:
            await owed_tabs.until_settled(state, str(item.get("slot")))
            slot = state._slots.get(item.get("slot"))
            if slot is not None:
                await load_window_off_loop(slot)
            if app_is_stopping(state):
                return  # Still owed: the stop keeps them.
            if slot is None or slot.is_closing or state._slots.get(slot.key) is not slot:
                _queue_note(state, item)
            else:
                marks = _marks_from(item["marks"])
                saves_nothing = item.get("saves_nothing") is True
                start_turn(state, slot, item["turn_text"], marks, saves_nothing=saves_nothing)
        except Exception:  # noqa: BLE001 -- one chat's failure is not the others'
            logger.warning("closed approval cards: no turn in %s", item.get("slot"), exc_info=True)
            _queue_note(state, item)
        owed.remove(item)


def _marks_from(saved: dict[str, Any]) -> OpenerMarks:
    """The marks a record holds: JSON has no tuples."""
    marks = dict(saved)
    marks.update({name: tuple(v) for name, v in saved.items() if isinstance(v, list)})
    return OpenerMarks(**marks)


__all__ = [
    "BY_REJECTION",
    "BY_STOP",
    "ask_for_report",
    "for_turn",
    "note_open_cards",
    "owed_worker_names",
    "record_stop",
    "start_turn",
    "take_after_start",
    "tell_closed_chat",
    "tell_conductor",
    "tell_fork",
    "tell_rejected",
    "tell_stopped",
]
