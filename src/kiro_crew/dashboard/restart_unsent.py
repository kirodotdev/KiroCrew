"""The message a restart cut before the agent got it, sent again by the resume.

A dashboard turn writes the person's row and marks itself in flight before it builds its
prompt, and the build can wait (to enter the memory pool, say). A planned restart, or the
stop an update resumes, that cuts the turn then leaves a chat whose agent never held that
message, and the resume at the next start (``restart_resume.resume_after_restart``) would
ask the agent to finish "the most recent request", which in its session is the one before.

So the restart or stop (``restart_resume.record_running_slots``) also keeps, for each chat
it records whose turn had not handed its prompt to the agent yet, the text and queue meta
Resume may send again, by the rule a ``memory_unavailable`` end records by
(``turn_failures._unsent_resend``), with the identity of the turn's opening row and its
in-flight generation (:func:`cut_before_handoff`). They are in a signed record of their own
(:data:`kept_grants.UNSENT_RESENDS_RECORD`): the agent sandbox masks that folder and the
gateway signs what it writes, so no agent can name the words a resume sends. The restart's
and the stop's name lists keep their format, so a record an earlier build wrote reads as
before and its chats resume with the usual body.

The next start takes the record once, deleting it before it acts, and keeps the entries of
the chats it resumes (:func:`take`, :func:`hold`). The Continue that resumes a chat binds
its entry to the interruption row the restore wrote (:func:`bind`), and only while the chat
still shows that turn as its last: the restored marker names the same opening row and
generation, the newest turn row is the restart's interruption row, and the turn row before
it is that opening row. From there the in-memory rule applies (``continue_turn.unsent_resend``):
a later turn or a newer row keeps the usual body. The resend runs with the resume's own
rights, so a restart's resume gives it no person's provenance.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Collection, Iterable
from typing import TYPE_CHECKING, Any, NamedTuple

from kiro_crew import kept_grants

if TYPE_CHECKING:
    from kiro_crew.dashboard.state import DashboardState, _ChatSlot

logger = logging.getLogger(__name__)

RECORD = kept_grants.UNSENT_RESENDS_RECORD
#: The kind the record is signed as (``kept_grants.read_record``).
_KIND = "unsent_resends"
#: The ``DashboardState`` attribute holding the entries this start took and has not bound.
_ATTR = "_restart_unsent"
#: Most characters of one kept message; a longer one resumes with the usual body.
_TEXT_MAX = 64 * 1024
#: Most characters of the record's messages, below ``kept_grants``' bound on a record.
_RECORD_CHARS_MAX = 192 * 1024
_MID_MAX = 256
#: Rows that open, answer or end a turn, as ``continue_turn.unsent_resend`` reads them.
_ANCHOR_ROLES = ("user", "inject", "nudge", "subagent", "assistant", "tool", "error")


class Unsent(NamedTuple):
    """What a resume sends again for one chat, and the turn it belongs to."""

    #: The ``mid`` of the row that opened the cut turn.
    mid: str
    #: The cut turn's in-flight generation, as its marker saved it.
    generation: int
    text: str
    meta: dict[str, Any]
    #: When the turn was cut (epoch seconds); the restart record's age bound applies.
    at: float


def cut_before_handoff(state: DashboardState, names: Iterable[str]) -> dict[str, Unsent]:
    """The chats of *names* whose running turn had not handed its prompt over. On the loop."""
    from kiro_crew.dashboard.chat_runner import _unsent_resend
    from kiro_crew.dashboard.state import row_mid

    found: dict[str, Unsent] = {}
    now = time.time()
    for name in names:
        slot = getattr(state, "_slots", {}).get(name)
        turn = getattr(slot, "_running_turn", None)
        anchor = getattr(slot, "_turn_in_flight_anchor", None)
        generation = getattr(slot, "_turn_in_flight_generation", 0)
        if (
            turn is None
            or getattr(turn, "slot", None) is not slot
            or not isinstance(anchor, dict)
            or isinstance(generation, bool)
            or not isinstance(generation, int)
            or generation <= 0
        ):
            continue
        try:
            opener = turn._current_replay_message
            resend = _unsent_resend(turn)
        except (NameError, AttributeError):
            # Cut before the turn bound what the rule reads: its usual body.
            continue
        mid = anchor.get("mid")
        if resend is None or not isinstance(mid, str) or not mid or row_mid(opener) != mid:
            continue
        found[name] = Unsent(mid, generation, resend[0], resend[1], now)
    return found


def carried(state: DashboardState, names: Collection[str]) -> dict[str, Unsent]:
    """The entries this start took for *names* and has not bound yet. On the loop."""
    held = getattr(state, _ATTR, None) or {}
    return {name: entry for name, entry in held.items() if name in names}


def save(cut: dict[str, Unsent], *, keep: dict[str, Unsent], owed: bool) -> None:
    """Write *cut* with *keep*, and with the record on disk when *owed*. BLOCKING.

    *owed*: this start has not taken its records yet, so the one on disk is still the next
    start's. An entry for the same chat in *cut* wins. Entries past the record's bound are
    left out: those chats resume with the usual body.
    """
    entries = {**(_read() if owed else {}), **keep, **cut}
    body: dict[str, dict[str, Any]] = {}
    size = 0
    for name, entry in entries.items():
        size += len(name) + len(entry.text)
        if len(entry.text) > _TEXT_MAX or size > _RECORD_CHARS_MAX:
            continue
        body[name] = entry._asdict()
    if len(body) < len(entries):
        logger.warning("Unsent messages: %d left out of the record", len(entries) - len(body))
    if body:
        kept_grants.write_record(RECORD, _KIND, {"chats": body})
    else:
        kept_grants.remove_record(RECORD)


def take() -> dict[str, Unsent]:
    """Read and remove the record. BLOCKING. One that cannot be removed sends nothing."""
    entries = _read()
    return entries if kept_grants.void_record(RECORD) else {}


def hold(state: DashboardState, entries: dict[str, Unsent], names: Collection[str]) -> None:
    """Keep the entries of the chats this start resumes (*names*) for :func:`bind`."""
    setattr(state, _ATTR, {name: entry for name, entry in entries.items() if name in names})


def bind(state: DashboardState, slot: _ChatSlot) -> None:
    """Give *slot* its entry as the in-memory resend, when it still shows the turn cut.

    The entry is taken either way: what the chat shows now decides once.
    """
    held = getattr(state, _ATTR, None)
    entry = held.pop(slot.key, None) if isinstance(held, dict) else None
    if entry is None or slot._unsent_resends is not None:
        return
    marker = getattr(slot, "_restored_turn_marker", None)
    if not (
        isinstance(marker, dict)
        and marker.get("mid") == entry.mid
        and marker.get("generation") == entry.generation
    ):
        return
    cut, opener = _last_two_turn_rows(slot.messages)
    if cut is not None and _restart_cut(cut) and _opened(opener, entry.mid):
        slot._unsent_resends = (cut, entry.text, dict(entry.meta))


def _last_two_turn_rows(messages: list[dict]) -> tuple[dict | None, dict | None]:
    from kiro_crew.dashboard.system_notices import is_gateway_subagent_card

    rows = (
        m
        for m in reversed(messages)
        if m.get("role") in _ANCHOR_ROLES and not is_gateway_subagent_card(m)
    )
    return next(rows, None), next(rows, None)


def _restart_cut(row: dict | None) -> bool:
    from kiro_crew.dashboard.slot_persistence.turn_marker import _RESTART_INTERRUPTION_KIND

    meta = (row or {}).get("meta")
    return (
        row is not None
        and row.get("role") == "error"
        and isinstance(meta, dict)
        and meta.get("kind") == _RESTART_INTERRUPTION_KIND
    )


def _opened(row: dict | None, mid: str) -> bool:
    from kiro_crew.dashboard.state import row_mid

    return row is not None and row.get("role") == "user" and row_mid(row) == mid


def _read() -> dict[str, Unsent]:
    """The record's valid, fresh entries. BLOCKING. Never raises."""
    from kiro_crew.dashboard.restart_resume import record_resumes

    body = kept_grants.read_record(RECORD, _KIND)
    chats = body.get("chats") if isinstance(body, dict) else None
    if not isinstance(chats, dict):
        return {}
    now = time.time()
    found: dict[str, Unsent] = {}
    for name, raw in chats.items():
        entry = _entry(raw)
        if isinstance(name, str) and entry is not None and record_resumes(entry.at, now=now):
            found[name] = entry
    return found


def _entry(raw: object) -> Unsent | None:
    """One entry of the record, or ``None`` when any field is not what :func:`save` writes."""
    if not isinstance(raw, dict):
        return None
    mid, generation, text = raw.get("mid"), raw.get("generation"), raw.get("text")
    meta, at = raw.get("meta"), raw.get("at")
    if not (isinstance(mid, str) and 0 < len(mid) <= _MID_MAX):
        return None
    if isinstance(generation, bool) or not isinstance(generation, int) or generation <= 0:
        return None
    if not (isinstance(text, str) and text.strip() and len(text) <= _TEXT_MAX):
        return None
    if not (isinstance(meta, dict) and all(isinstance(key, str) for key in meta)):
        return None
    if isinstance(at, bool) or not isinstance(at, (int, float)):
        return None
    return Unsent(mid, generation, text, dict(meta), float(at))
