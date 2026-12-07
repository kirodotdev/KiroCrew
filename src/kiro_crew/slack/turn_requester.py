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
"""

from __future__ import annotations

import asyncio
import json
import logging
import threading
import weakref
from pathlib import Path
from typing import Any

from kiro_crew.atomic_write import atomic_write

logger = logging.getLogger(__name__)

#: ``turn task -> the shared user who opened it``. Weak: a finished turn's task
#: is freed with its entry.
_requesters: "weakref.WeakKeyDictionary[asyncio.Task[Any], str]" = weakref.WeakKeyDictionary()


def note_turn_requester(task: "asyncio.Task[Any]", user_id: str) -> None:
    """Record that *user_id*'s Slack message opened the turn running as *task*."""
    if user_id:
        _requesters[task] = user_id


def forget_turn_requester(slot: Any) -> None:
    """Drop the record for *slot*'s running turn: other text reached it."""
    task = getattr(slot, "task", None)
    if task is not None:
        _requesters.pop(task, None)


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
    meanwhile joins the set at the next good load. Call with :data:`_marks_lock`
    held.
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
    if not _pending_marks <= _shared_sessions:
        _shared_sessions |= _pending_marks
        _marks_write_due = True
    _pending_marks.clear()
    _marks_warned = False
    return _shared_sessions


def _write_marks(path: Path) -> None:
    """Write the marked set, as it is now, to *path*.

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
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            atomic_write(path, json.dumps({"version": 1, "sessions": keys}, indent=1))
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


def _change_marks(session_key: str, *, add: bool) -> None:
    """Mark or clear *session_key*, and write the record when the set changed.

    While the record is unreadable a mark waits in :data:`_pending_marks`; a clear
    drops only such a waiting mark, and every session stays marked meanwhile.
    """
    global _marks_write_due
    key = session_mark_key(session_key)
    if not key:
        return
    with _marks_lock:
        marks = _loaded_marks()
        if marks is None:
            (_pending_marks.add if add else _pending_marks.discard)(key)
            return
        if (key in marks) != add:
            (marks.add if add else marks.discard)(key)
            _marks_write_due = True
    _write_if_due()


def mark_shared_session(session_key: str) -> None:
    """Record that a shared user's text entered a turn on *session_key*."""
    _change_marks(session_key, add=True)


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


def any_session_marked() -> bool:
    """Whether any session is marked (every one is, while the record is unreadable)."""
    with _marks_lock:
        marks = _loaded_marks()
        marked = marks is None or bool(marks)
    _write_if_due()
    return marked


def marked_sessions() -> frozenset[str]:
    """Every marked session key, as one snapshot (empty while the record is unreadable)."""
    with _marks_lock:
        marks = frozenset(_loaded_marks() or ())
    _write_if_due()
    return marks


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
    from kiro_crew.slack import handler

    if handler.is_shared_listed(user_id):
        mark_shared_session(session_key)
    elif (
        typed
        and user_id
        and handler.is_owner(user_id)
        and not _session_held_elsewhere(handler.get_dashboard_state(), session_key)
    ):
        clear_shared_session(session_key)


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
        mark_shared_session(key)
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
