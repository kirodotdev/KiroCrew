"""Who asked for a linked dashboard slot's running turn, when one shared user did.

A Slack thread linked to a dashboard slot runs its turns there, and the slot's
tool prompts are mirrored back to the thread (``post_linked_approval``). A shared
user (``slack.shared_access``) answers only the prompts their own turn raised, so
the mirrored card has to name that person. This module is the record it reads:
the turn's task, mapped to the one shared user whose Slack message opened it.

Fail-closed by shape. The record is keyed by the turn's own task, so every turn
that did not start from :func:`note_turn_requester` reads ``""`` -- a dashboard
or owner turn, a queue drain (its own task, possibly merging several senders), a
cron, workflow or wake turn. Any text steered into the running turn, by anyone,
drops the record (:func:`forget_turn_requester`): the turn then carries more than
one person's words. ``""`` means "the owner alone may answer".

The second record here is per SESSION, and it fails closed the other way: which
sessions a shared user has driven (:func:`shared_session_marked`). While a session
is marked, the gateway refuses its calls of the Crew tools that reach the owner's
other conversations, saved memory and lessons, artifacts, runs and schedules
(``dashboard/shared_turn.py``). A shared user's text marks the session when it
enters a turn there: it opens one, or is queued for one (a queued entry can be
steered into the running turn or merged into the next). A turn with nobody's text
(a monitor, nudge, wait or other wake turn) leaves the mark as it is, because a
shared turn can arm one of those. Only a turn the owner's own words open clears it,
and only while nothing else may still bring a shared user's text into the session
(:func:`_session_held_elsewhere`): no text queued for it in any dashboard tab, no
other tab's turn under way, and, on a linked slot or the dashboard (whose turn has
not claimed the session yet), nothing holding its turn lease. A message waiting in
the Slack path's own queue is not checked: it never merges, it runs as its own turn
and marks the session if it is a shared user's. Nothing evicts a mark: a missing
entry would read as "the owner's". For the same reason the marks outlive the
process: work a shared turn set up (a monitor, a nudge loop, a cut turn's resume, a
saved queue entry) comes back after a restart, so every change is written to
:data:`MARKS_RELPATH` (off the event loop) and read back before the first lookup. A
record that exists but cannot be read marks every session until it can; a mark made
meanwhile is merged into it then.

The mark also keeps WHO drove the session: the person key
(``slack.people.person_key``) of each shared user whose text entered a turn there,
in memory only. The record on disk keeps only ``version`` and ``sessions``. Every
mark loaded from it adds :data:`UNKNOWN_SENDER`, even if this process already knows
senders for that session: the mark may be an older process's. A marked session
whose every sender is a live ``member`` (``slack.people.resolve``) may look up
memory, list lessons and, in a turn a member's own message opened, save a lesson as
a stamped tip (:func:`session_all_members`, :func:`running_turn_member`; the gate is
``dashboard/shared_turn.py``). Every unclear case is a guest: a mark loaded from
disk, a sender that is no key, an unreadable record, a removed person. After a
restart, memory stays closed in a marked session until the owner's own turn clears
it; senders known only to this process never make a mark loaded from disk
members-only.
"""

from __future__ import annotations

import asyncio
import json
import logging
import threading
import weakref
from collections.abc import Mapping
from contextvars import ContextVar
from pathlib import Path
from typing import TYPE_CHECKING, Any

from kiro_crew.atomic_write import atomic_write
from kiro_crew.cron_service import run_mode
from kiro_crew.cron_turn_agents import end_report_note

if TYPE_CHECKING:
    from kiro_crew.slack.people import Person

logger = logging.getLogger(__name__)

#: ``turn task -> the shared user who opened it``. Weak: a finished turn's task
#: is freed with its entry.
_requesters: "weakref.WeakKeyDictionary[asyncio.Task[Any], str]" = weakref.WeakKeyDictionary()

#: The turn tasks of :data:`_requesters` whose requester typed the opening message.
#: A button's or a card's answer carries the agent's text, so it is not in here.
_typed_turns: "weakref.WeakSet[asyncio.Task[Any]]" = weakref.WeakSet()


def note_turn_requester(task: "asyncio.Task[Any]", user_id: str, *, typed: bool = False) -> None:
    """Record that *user_id*'s Slack message opened the turn running as *task*.

    *typed* is True only when the person typed that message; only such a turn
    may save a lesson in their name (:func:`running_turn_member`).
    """
    if user_id:
        _requesters[task] = user_id
        if typed:
            _typed_turns.add(task)


#: The dashboard slot whose turn the running task serves, bound when the turn starts:
#: a refusal notice steered from below the dashboard (the ACP permission floor, the
#: batch write guard) reaches the turn from the same task, so it ends that check-in.
_TURN_SLOT: ContextVar[Any] = ContextVar("kirocrew_turn_slot", default=None)


def bind_turn_slot(slot: Any) -> None:
    """Name *slot* as the slot the running task's turn serves (see :data:`_TURN_SLOT`)."""
    _TURN_SLOT.set(slot)


def end_goal_checkin(slot: Any) -> None:
    """*slot*'s running turn stops being one of a Bot's own check-ins: outside text reached it.

    Outside text is text someone outside Crew can shape: a person's words, a tool
    call's own arguments or title, a page's text. Crew's own fixed-wording notices,
    and content the turn's own prompt already carried (lessons, pinned memory), are
    not: a tool's result already reaches a check-in, so they add nothing it lacks.
    The whole of it for a path that adds text but leaves who asked unchanged (a
    refusal notice naming the call); :func:`forget_turn_requester` runs it too.
    """
    if slot is not None:
        slot._turn_goal_checkin = False


def end_bound_goal_checkin() -> None:
    """:func:`end_goal_checkin` for the slot the running task's turn serves, if any."""
    end_goal_checkin(_TURN_SLOT.get())


def forget_turn_requester(slot: Any, *, queued: bool = False) -> None:
    """Drop the record for *slot*'s running turn: other text reached it.

    What a routine lent the chat ends with it (``run_mode.take_back``). *queued*: the text is
    what the chat's queue held for the turn, a routine's own request or a sub-agent's result
    among it; anyone else's took it back as it was queued (``append_pending_context``).

    The turn also stops reporting as a sub-agent run's agent
    (``cron_turn_agents.end_report_note``), and stops being one of a Bot's own
    check-ins (``slot._turn_goal_checkin``): a self-apply list skips the card only
    in a check-in no other text reached, the owner's included.
    """
    end_goal_checkin(slot)
    task = getattr(slot, "task", None)
    if task is not None:
        _requesters.pop(task, None)
    slot_key = getattr(slot, "key", None)
    if isinstance(slot_key, str):
        end_report_note(slot_key)
        if not queued:
            run_mode.take_back(slot_key)


def live_card_requester(entry: Any) -> str:
    """Who besides the owner may answer the linked card *entry* now, or ``""``.

    The card records the requester when it is posted; text another person steers
    into the turn afterwards revokes it. So the card answers to its requester only
    while its own slot's running turn still names that same person.
    """
    # circular import: slack.handler imports the modules that call this.
    from kiro_crew.slack import handler

    slots = getattr(handler._dashboard_state, "_slots", None)
    asker = str(getattr(entry, "requester", "") or "")
    slot = (slots or {}).get(str(getattr(entry, "slot_key", "") or ""))
    if not asker or slot is None or turn_requester(slot) != asker:
        return ""
    return asker


def turn_requester(slot: Any) -> str:
    """The shared user who opened *slot*'s running turn, or ``""``."""
    task = getattr(slot, "task", None)
    if task is None or task.done():
        return ""
    return _requesters.get(task, "")


#: The ``code`` of the gateway's refusal of an owner-data Crew tool in a marked session.
SHARED_TURN_REFUSED_CODE = "shared_turn_owner_data_refused"

#: The sentence that refusal carries, for the agent to relay as it is.
SHARED_TURN_REFUSAL = (
    "This tool is not available while the agent works on a message from someone "
    "the owner shares Slack access with."
)

#: The record of marked sessions, under the data home. The ``routing`` directory is
#: the gateway's own: every sandbox masks it and the agent's file tools refuse it.
MARKS_RELPATH = "routing/slack-shared-sessions.json"

_marks_lock = threading.Lock()
#: Session keys a shared user's text has entered a turn on since the owner's own
#: last turn there, read from :data:`MARKS_RELPATH` on first use (``None`` until
#: then, and while that file cannot be read). Small (one key per session), and
#: never trimmed: see the module docstring.
_shared_sessions: set[str] | None = None
#: Sessions marked while the record could not be read, merged into it (and written)
#: at the next good load, so a read failure that passes on its own loses no mark.
_pending_marks: set[str] = set()
#: ``session mark key -> person keys``: who drove each marked session, in memory
#: only. Every mark loaded from disk adds an unknown sender to any already held.
_session_senders: dict[str, set[str]] = {}
#: A sender with no Slack member id, or a mark from disk. No key, so nobody's role.
UNKNOWN_SENDER = "unknown"
#: Whether the set changed since it was last handed to a write.
_marks_write_due = False
#: Whether the unreadable record's warning was logged since the last good load.
_marks_warned = False
#: Whether a failed write's warning was logged since the last good write.
_marks_write_warned = False
#: One write at a time; each writes the set as it is when it runs, so whichever
#: write runs last writes the newest set.
_marks_write_lock = threading.Lock()
#: The last write handed to the event loop's executor (tests await it).
_last_marks_write: "asyncio.Future[None] | None" = None


def session_mark_key(session_key: str) -> str:
    """*session_key* as the record keeps it: a bare Slack ``<ts>`` is ``slack:<ts>``."""
    from kiro_crew.messaging.link import canonical_key

    return canonical_key(session_key) if session_key else ""


def _marks_path() -> Path:
    from kiro_crew.config.paths import config_dir

    return config_dir() / MARKS_RELPATH


def _loaded_marks() -> set[str] | None:
    """The marked set, read from the record on first use; ``None`` while unreadable.

    A missing file is an empty record. One that exists but cannot be read or parsed
    is not: every session counts as marked until a load succeeds (asked again on
    each use), and the file is never written over in the meantime; a mark made
    meanwhile joins the set at the next good load. Every mark loaded from disk adds
    :data:`UNKNOWN_SENDER` to its in-memory senders, including any already held;
    stored sender lists are never trusted. Call with :data:`_marks_lock` held.
    """
    global _shared_sessions, _marks_warned, _marks_write_due
    if _shared_sessions is not None:
        return _shared_sessions
    try:
        data = json.loads(_marks_path().read_text(encoding="utf-8"))
        keys = data["sessions"] if isinstance(data, dict) else None
        if not isinstance(keys, list) or not all(isinstance(k, str) for k in keys):
            raise ValueError("unknown shape")
    except FileNotFoundError:
        keys = []
    except (OSError, ValueError, KeyError) as exc:
        if not _marks_warned:
            _marks_warned = True
            logger.warning(
                "%s under the data home cannot be read (%s): every session counts as "
                "driven by a Slack shared user until it can",
                MARKS_RELPATH,
                type(exc).__name__,
            )
        return None
    _shared_sessions = {k for k in keys if k}
    # A stored mark may be an older process's, even when this one knows senders.
    for key in _shared_sessions:
        _session_senders.setdefault(key, set()).add(UNKNOWN_SENDER)
    if not _pending_marks <= _shared_sessions:
        _shared_sessions |= _pending_marks
        _marks_write_due = True
    _pending_marks.clear()
    _marks_warned = False
    return _shared_sessions


def _write_marks(path: Path) -> None:
    """Write the marked set to *path* as version 1 and sessions only, never senders.

    Skipped while the record is unreadable: it is never written over until a load
    succeeds. A failed write is due again, and its warning is logged once until a
    write succeeds.
    """
    global _marks_write_due, _marks_write_warned
    with _marks_write_lock:
        with _marks_lock:
            if _shared_sessions is None:
                return
            keys = sorted(_shared_sessions)
        record: dict[str, Any] = {"version": 1, "sessions": keys}
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            atomic_write(path, json.dumps(record, indent=1))
        except Exception:
            # The next lookup or change retries, so a restart after the disk recovers
            # does not read the older record as the whole set.
            with _marks_lock:
                _marks_write_due = True
                warn, _marks_write_warned = not _marks_write_warned, True
            if warn:
                logger.warning(
                    "could not write %s; the marks hold in memory and the write is " "retried",
                    MARKS_RELPATH,
                )
            return
        with _marks_lock:
            _marks_write_warned = False


def _write_if_due() -> None:
    """Hand a write to the event loop's executor (or run it here) if the set changed."""
    global _marks_write_due, _last_marks_write
    with _marks_lock:
        due, _marks_write_due = _marks_write_due, False
    if not due:
        return
    path = _marks_path()
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        _write_marks(path)
        return
    _last_marks_write = loop.run_in_executor(None, _write_marks, path)


def _change_marks(session_key: str, *, add: bool, sender: str = "") -> None:
    """Mark or clear *session_key*, and write the record when the set changed.

    A mark keeps *sender* (a person key, or :data:`UNKNOWN_SENDER`) in memory only;
    a clear drops the session's senders. A new sender alone needs no write. While
    the record is unreadable a mark waits in :data:`_pending_marks`; a clear drops
    only such a waiting mark, and every session stays marked meanwhile.
    """
    global _marks_write_due
    key = session_mark_key(session_key)
    if not key:
        return
    with _marks_lock:
        marks = _loaded_marks()
        if add:
            _session_senders.setdefault(key, set()).add(sender)
        else:
            _session_senders.pop(key, None)
        if marks is None:
            (_pending_marks.add if add else _pending_marks.discard)(key)
            return
        if (key in marks) != add:
            (marks.add if add else marks.discard)(key)
            _marks_write_due = True
    _write_if_due()


def mark_shared_session(session_key: str, sender_id: str = "") -> None:
    """Record that shared user *sender_id*'s text entered a turn on *session_key*.

    The session keeps the sender's person key in memory only. An id that is no
    Slack member id (or none) is kept as :data:`UNKNOWN_SENDER`, which reads as a guest.
    """
    from kiro_crew.slack.people import CHANNEL_SLACK, person_key

    _change_marks(
        session_key, add=True, sender=person_key(CHANNEL_SLACK, sender_id) or UNKNOWN_SENDER
    )


def clear_shared_session(session_key: str) -> None:
    """Drop *session_key*'s mark: a turn of the owner's own words opened there."""
    _change_marks(session_key, add=False)


def shared_session_marked(session_key: str) -> bool:
    """Whether a shared user drove *session_key* since the owner's own last turn.

    Every named session is, while the record cannot be read.
    """
    key = session_mark_key(session_key)
    if not key:
        return False
    with _marks_lock:
        marks = _loaded_marks()
        marked = marks is None or key in marks
    _write_if_due()
    return marked


def shared_session_marked_in_memory(session_key: str) -> bool:
    """:func:`shared_session_marked` for the event loop: never reads the record or waits.

    True for every named session until the record was read (:func:`shared_session_marked`,
    off the loop, reads it), and while another thread holds it, as that read does.
    """
    key = session_mark_key(session_key)
    if not key:
        return False
    if not _marks_lock.acquire(blocking=False):
        return True
    try:
        return _shared_sessions is None or key in _shared_sessions
    finally:
        _marks_lock.release()


def marked_sessions_in_memory() -> frozenset[str] | None:
    """:func:`marked_sessions` for the event loop: never reads the record or waits.

    ``None`` until the record was read, and while another thread holds it.
    """
    if not _marks_lock.acquire(blocking=False):
        return None
    try:
        return None if _shared_sessions is None else frozenset(_shared_sessions)
    finally:
        _marks_lock.release()


def marked_sessions() -> frozenset[str]:
    """Every marked session key, as one snapshot (empty while the record is unreadable)."""
    with _marks_lock:
        marks = frozenset(_loaded_marks() or ())
    _write_if_due()
    return marks


def session_senders(session_key: str) -> frozenset[str] | None:
    """The person keys whose text marked *session_key*, or ``None``.

    ``None`` for a session with no mark, and for every session while the record
    cannot be read. Every mark loaded from disk holds :data:`UNKNOWN_SENDER`,
    alongside any senders this process kept in memory.
    """
    key = session_mark_key(session_key)
    if not key:
        return None
    with _marks_lock:
        marks = _loaded_marks()
        known = marks is not None and key in marks
        senders = frozenset(_session_senders.get(key, ())) if known else frozenset()
    _write_if_due()
    return senders or None


def _member(key: str) -> "Person | None":
    """The live ``member`` behind person *key*, or ``None`` for anyone else.

    The owner is nobody's member, also with their own id on the list and a role
    stored for it: a marked session is closed to the owner's turn too, as before.
    """
    # circular import: slack.handler imports the modules that call this.
    from kiro_crew.slack import handler, people

    if handler.is_owner((people.split_key(key) or ("", ""))[1]):
        return None
    person = people.resolve(handler.slack_cfg(), key)
    return person if person is not None and person.role == people.ROLE_MEMBER else None


def session_all_members(session_key: str) -> bool:
    """Whether every person who drove marked *session_key* is a live ``member`` now.

    The lowest role in the session wins. False for a mark with no known senders, a
    guest, a person off the live list, an unreadable people record, and any failure.
    """
    try:
        senders = session_senders(session_key)
        return senders is not None and all(_member(key) is not None for key in senders)
    except Exception:
        logger.warning("could not read who drove %s; it counts as a guest's", session_key)
        logger.debug("session role read failed", exc_info=True)
        return False


def _running_turn_openers(session_key: str) -> set[str]:
    """The Slack ids on record as the opener of a turn running on *session_key* now.

    A linked dashboard slot names the shared user whose own typed message opened
    its turn (:func:`turn_requester`); a button's or card's answer names nobody.
    The Slack path names the sender each router task was started for
    (``events_queue.router_task_opener``), under the bare thread key; a button's
    answer starts a router task with no sender.
    Every tab on the session is read, since one conversation can be open in several
    and only one of them runs the turn; an idle tab names nobody. A running turn
    with no opener on record counts as :data:`UNKNOWN_SENDER`, so it never hides
    behind another turn's opener.
    """
    from kiro_crew.dashboard.chat_utils_slots import effective_session_key
    from kiro_crew.messaging.link import legacy_key
    from kiro_crew.slack import handler, interactions
    from kiro_crew.slack.events_queue import router_task_opener

    mark_key = session_mark_key(session_key)
    slots = getattr(handler.get_dashboard_state(), "_slots", None)
    running: list[tuple[Any, str]] = []
    for slot in list(slots.values()) if isinstance(slots, Mapping) else ():
        if (
            getattr(slot, "key", None) == session_key
            or session_mark_key(effective_session_key(slot)) == mark_key
        ):
            task = getattr(slot, "task", None)
            typed = task is not None and task in _typed_turns
            running.append((task, turn_requester(slot) if typed else ""))
    tasks = getattr(getattr(interactions, "_orch", None), "_session_tasks", None) or {}
    for key in {session_key, legacy_key(session_key) or session_key}:
        task = tasks.get(key)
        running.append((task, router_task_opener(task) if task is not None else ""))
    return {
        opener or UNKNOWN_SENDER for task, opener in running if task is not None and not task.done()
    }


def running_turn_opener(session_key: str) -> str:
    """The person key of the one opener on record of *session_key*'s running turn.

    ``""`` with no opener or more than one. It reads memory only (the running tasks),
    so the event loop may call it.
    """
    from kiro_crew.slack.people import CHANNEL_SLACK, person_key

    openers = _running_turn_openers(session_key)
    return person_key(CHANNEL_SLACK, openers.pop()) if len(openers) == 1 else ""


def running_turn_member(session_key: str) -> "tuple[str, Person] | None":
    """The member whose own Slack message opened *session_key*'s running turn.

    ``(person key, person)``, or ``None`` for every other turn: one with no opener
    on record (a wake, a linked slot's queue drain, a button's answer), one a guest
    or the owner opened, one with more than one opener on record, and any failure.
    It reads the people record, so the event loop awaits
    :func:`running_turn_member_off_loop` instead.
    """
    try:
        key = running_turn_opener(session_key)
        person = _member(key) if key else None
    except Exception:
        logger.debug("running turn opener read failed for %s", session_key, exc_info=True)
        return None
    return (key, person) if person is not None else None


async def running_turn_member_off_loop(session_key: str) -> "tuple[str, Person] | None":
    """:func:`running_turn_member` for the event loop: the running turn's opener is read
    on the loop, and the people record in a worker thread."""
    try:
        key = running_turn_opener(session_key)
        person = await asyncio.to_thread(_member, key) if key else None
    except Exception:
        logger.debug("running turn opener read failed for %s", session_key, exc_info=True)
        return None
    return (key, person) if person is not None else None


def member_stamp(person: "Person", key: str) -> dict[str, str]:
    """The ``written_by`` value a lesson saved by member *person* (sender *key*) carries.

    The shape ``shared_crew.memory_changes.writer_stamp`` stores. The id is the
    sender's own key, never the entry a ``same_as`` link names.
    """
    return {"id": key, "kind": "human", "name": person.name}


def stamp_person_key(written_by: object) -> str:
    """The person key a stored ``written_by`` names, or ``""`` when it names none.

    Not empty for a lesson a listed person saved, whatever their role is now.
    """
    from kiro_crew.shared_crew.memory_changes import stamp_of
    from kiro_crew.slack.people import split_key

    stamp = stamp_of(written_by)
    return stamp["id"] if stamp and split_key(stamp["id"]) is not None else ""


def row_sender_id(row: object) -> str:
    """The Slack member id that sent transcript *row*, or ``""``.

    A linked row (a Slack message a dashboard session ran) keeps it as
    ``meta["slack_sender"]["user_id"]``, and in the sender line the linked route
    stamps (``slack.sender_label``), the only place a row written before
    ``slack_sender`` was kept has it. A row of the Slack path keeps it as
    ``source_user``. Places that name different people name nobody.
    """
    from kiro_crew.config.sections_slack import is_slack_user_id
    from kiro_crew.slack.sender_label import label_of

    if not isinstance(row, Mapping):
        return ""
    meta = row.get("meta")
    sender = meta.get("slack_sender") if isinstance(meta, Mapping) else None
    linked = sender.get("user_id") if isinstance(sender, Mapping) else None
    # The line holds ``Slack id`` once, before the id the route authorized.
    labelled = label_of(row).partition("Slack id ")[2].split(",")[0].split(" ")[0]
    ids = {
        value
        for value in (linked, labelled, row.get("source_user"))
        if isinstance(value, str) and is_slack_user_id(value)
    }
    return ids.pop() if len(ids) == 1 else ""


def span_has_listed_sender(rows: object) -> bool:
    """Whether a live listed person wrote in transcript span *rows*.

    False while sharing is off or the list is empty. Else true for a row whose sender
    (:func:`row_sender_id`) is on the live list and is not the owner, and for a row
    the linked route stamped (``slack.sender_label``) whose sender id cannot be read.
    A row with no Slack sender (a nudge, a sub-agent report, a dashboard send) is
    nobody's here. Any failure answers true.
    """
    from kiro_crew.slack import handler, shared_access
    from kiro_crew.slack.sender_label import label_of

    try:
        listed = set(shared_access.listed_ids(handler.slack_cfg()))
        if not listed or not isinstance(rows, list):
            return False
        for row in rows:
            sender = row_sender_id(row)
            # The owner is never a shared person, also with their own id on the list.
            if (sender in listed and not handler.is_owner(sender)) or (
                not sender and label_of(row)
            ):
                return True
        return False
    except Exception:
        logger.debug("could not read who wrote in a span; it counts as shared", exc_info=True)
        return True


def _session_held_elsewhere(state: Any, session_key: str, slot: Any = None) -> bool:
    """Whether anything besides the caller's turn may still bring text into *session_key*.

    True while a dashboard tab on the session other than *slot* has text queued or a
    turn under way, and, when *slot* is given (its turn has not claimed the session
    yet), while anything holds the session's turn lease, whatever the key's shape: a
    Slack turn on a ``dashboard:`` key, a channel or cron turn, another tab's. A native
    Slack turn passes no slot: it holds that lease itself, and with no dashboard
    (``None``) finds no tabs. Any state that cannot be read counts as held.
    """
    from kiro_crew.dashboard.chat_utils_slots import effective_session_key

    key = session_mark_key(session_key)
    try:
        if slot is not None and state.linked_session_busy(session_key) is True:
            return True
        tabs = list(state._slots.values()) if state is not None else []
        return any(
            tab is not slot
            and session_mark_key(effective_session_key(tab)) == key
            and bool(tab._queue or tab.running)
            for tab in tabs
        )
    except Exception:
        logger.debug("could not read the tabs on %s; the mark stays", key, exc_info=True)
        return True


def note_slack_turn(session_key: str, user_id: str, *, typed: bool = True) -> None:
    """A Slack person's message opens a turn on *session_key*: mark or clear it.

    A shared user's marks it, and the owner's clears it only when *typed* (the text
    is the owner's own words, not a label or context an agent-posted button or card
    carries) and no dashboard tab on the session has text queued or a turn under way
    (:func:`_session_held_elsewhere`; this turn already holds the session's lease).
    Anyone else (a trusted bot, an allowed user who is neither) leaves it as it is.
    """
    # circular import: slack.handler imports the modules that call this.
    from kiro_crew.agent_sdk.background_tasks import STORE
    from kiro_crew.slack import handler

    # Whose jobs this turn's are: their end's turn follows the owner's settings or none.
    # The owner's press on an agent-posted button leaves it as it is, as it does the mark.
    _owner = bool(user_id) and handler.is_owner(user_id)
    if typed or not _owner:
        STORE.note_opener(session_key, owner=_owner)
    if handler.is_shared_listed(user_id):
        mark_shared_session(session_key, user_id)
    elif (
        typed
        and user_id
        and handler.is_owner(user_id)
        and not _session_held_elsewhere(handler.get_dashboard_state(), session_key)
    ):
        clear_shared_session(session_key)


#: Marks of a turn whose text no person typed: injected or runner-written text, a retry or
#: continuation, an agent's own turn, a wake, and a button's answer (its label is the
#: model's; a channel's typed text carries ``_commands_off`` too, but not this one).
_NOT_TYPED = (
    "_text_injected",
    "_synthetic_payload",
    "_synthetic_recovery_turn",
    "_agent_started",
    "_kas_observe",
    "_router_marker",
    "_job_wake",
    "_directive_self_wake",
    "_expansions_off",
)


def note_dashboard_opener(turn: Any, slot: Any) -> None:
    """Whose jobs *turn*'s are, noted as its prompt goes out on *slot*'s bound session.

    :func:`note_slack_turn`'s note for a dashboard tab's turn, read from the text the turn
    runs: its queue entries, else its own row. A Slack sender named there who is not the
    owner marks the jobs, by a button's press too. Any other turn no person typed
    (:data:`_NOT_TYPED`) leaves the note as it is. Slack text with no sender to read marks
    the jobs, and only text that is all the owner's, typed in Slack or in the dashboard,
    ends the mark. A card's or an app's turn has its own note
    (``background_tasks.note_jobs_outside``). Never raises.
    """
    from kiro_crew.agent_sdk.background_tasks import STORE
    from kiro_crew.dashboard.background_tasks import wake_withholds_grants
    from kiro_crew.dashboard.chat_utils_slots import effective_session_key
    from kiro_crew.slack import handler
    from kiro_crew.slack.sender_label import label_of

    marks = ("_directive_user_origin", "_directive_channel_origin", "_directive_owner_origin")
    try:
        entries = turn._queued_entries or (
            {**(slot._turn_row or {}), **{mark: getattr(turn, mark) for mark in marks}},
        )
        slack = [e for e in entries if e.get("_directive_channel_origin") is True or label_of(e)]
        senders = [row_sender_id(e) for e in slack]
        others = any(sender and not handler.is_owner(sender) for sender in senders)
        if not others and any(getattr(turn, mark, False) is True for mark in _NOT_TYPED):
            return
        # A sender line read back from disk is nobody's word.
        if others or (slack and (turn._turn_provenance_restored or not all(senders))):
            STORE.note_opener(effective_session_key(slot), owner=False)
        elif (
            turn._message_is_typed
            and not turn._card_origin
            and all(
                e in slack
                or (e.get("_directive_owner_origin") is True and e.get("_directive_user_origin"))
                for e in entries
            )
            and not wake_withholds_grants(slot)
        ):
            STORE.note_opener(effective_session_key(slot), owner=True)
    except Exception:  # noqa: BLE001 -- the turn runs on; the jobs keep the note they had
        logger.warning("could not note who opened a turn's jobs", exc_info=True)


def note_slack_text_for_slot(slot: Any, user_id: str, *, opens_turn: bool) -> None:
    """*user_id*'s Slack text was routed into the linked dashboard *slot*.

    A shared user's text marks the slot's session whether it opens the turn or waits
    in the queue. The owner's clears the mark only when *opens_turn* (the owner's own
    typed words open the turn; the caller passes ``False`` for a button's or card's
    answer) with nothing queued in any tab on the session, since a queued entry may
    be someone else's, no other tab's turn under way, and nothing holding the
    session's turn lease, such as a cron run or a Slack turn
    (:func:`_session_held_elsewhere`).
    """
    from kiro_crew.dashboard.chat_utils_slots import effective_session_key
    from kiro_crew.slack import handler

    key = effective_session_key(slot)
    if handler.is_shared_listed(user_id):
        mark_shared_session(key, user_id)
    elif (
        opens_turn
        and not getattr(slot, "_queue", None)
        and handler.is_owner(user_id)
        and not _session_held_elsewhere(handler.get_dashboard_state(), key, slot)
    ):
        clear_shared_session(key)


def note_dashboard_turn(state: Any, slot: Any, turn_kwargs: dict[str, Any]) -> None:
    """Clear *slot*'s session mark when the owner's own dashboard words open its turn.

    Called from ``_run_chat``'s guard before the turn claims the session; *turn_kwargs*
    are that call's. Only a turn whose words the owner typed in the dashboard
    (``_directive_owner_origin``, which a queue drain sets only when every entry it
    merges is the owner's) clears. A regenerate (it re-sends a stored row, maybe a
    shared user's), a recovery or card turn, text marked injected (a launch the owner
    sent unseen), a channel's text and every wake turn clear nothing. Neither does a
    send while text is queued in any tab on the session, another tab's turn is under
    way, or anything holds the session's turn lease
    (:func:`_session_held_elsewhere`: a Slack turn on the session, a cron run, a wake
    turn a shared turn armed); the owner's next send clears it.
    """
    if (
        turn_kwargs.get("_directive_owner_origin") is True
        and turn_kwargs.get("_directive_user_origin") is True
        and not turn_kwargs.get("_directive_channel_origin")
        and turn_kwargs.get("_message_is_typed", True) is not False
        and turn_kwargs.get("_text_injected") is not True
        and not turn_kwargs.get("_synthetic_recovery_turn")
        and not turn_kwargs.get("_card_origin")
        and not getattr(slot, "_queue", None)
    ):
        from kiro_crew.dashboard.chat_utils_slots import effective_session_key

        key = effective_session_key(slot)
        if not _session_held_elsewhere(state, key, slot):
            clear_shared_session(key)
