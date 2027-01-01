"""The yeses a session holds only in memory, kept across a planned restart.

The two planned restarts, a restart card's press and the overnight update, keep two
kinds of yes that otherwise live in memory alone. On a gateway the desktop app hosts, the
overnight update is the app's: its stop before the relaunch says so
(``POST /api/shutdown`` with ``{"restart": true, "overnight": true}``), and the gateway's
exit path copies and writes the yeses as the in-place restart does.

* Trust's once-a-session answers, the kinds on ``slot._session_approvals``
  (:mod:`kiro_crew.dashboard.session_approvals`);
* the AWS confirm an approval mode gave for one session
  (``aws_vend.state.mode_confirms``).

A person's AWS account-and-role yes is not kept: its card says it lasts until Kiro Crew
restarts. The same record carries the restart card a press restarts for, with the note
each asking chat's agent left for after the restart (``pending_restart.pressed``); that
part grants nothing.

Every other restart (Settings' Restart, ``POST /api/restart``, a bind refresh, Slack's
``/kirocrew restart``) keeps none, so Trust's card shows once more after it; it still
carries the restart card a press restarts for.

:func:`capture` copies the yeses out of memory before the sessions close, and
:func:`save_before_restart` writes them, with the restart card read then, as the signed
kept-grants record :data:`kept_grants.SESSION_YESES_RECORD` among the last steps before
the process ends, so a crash anywhere earlier writes nothing and drops them. An exec the
kernel refuses ends it again (:func:`withdraw`). :func:`take` reads the record once at
the next boot and ends it: gone after a stop the user chose, tampered, or older than
:data:`FRESH_SECS`, it grants and continues nothing. :func:`give_back` then puts each
chat's kinds back on the restored chat whose session is the one captured.
"""

from __future__ import annotations

import dataclasses
import logging
import time
from collections.abc import Callable
from typing import Any

from kiro_crew import kept_grants
from kiro_crew.dashboard import pending_restart  # at load: an apply may remove this tree

logger = logging.getLogger(__name__)

_RECORD_KIND = "session_yeses"
#: A record older than this at the next boot grants nothing.
FRESH_SECS = 30 * 60
#: Bounds on what one record carries, so a record this module did not shape stays small.
_MAX_CHATS = 500
_MAX_KINDS = 64
_MAX_AWS = 64

#: What :func:`take` hands :func:`give_back`: slot key -> (session, kinds).
Kept = dict[str, tuple[str, frozenset[str]]]
#: The restart card :func:`take` read back: (card id, slot key -> note).
RestartCard = tuple[str, dict[str, str]]


def _session_of(slot: Any) -> str:
    from kiro_crew.dashboard.chat_trust_restart import _session_of as session_of

    return session_of(slot)


def keeps_yeses(state: Any, *, overnight: bool = False) -> bool:
    """Whether the restart about to run keeps the yeses: the *overnight* update's, or
    the one a restart card's press runs (``pending_restart.pressed``)."""
    return overnight or pending_restart.pressed(state) is not None


def capture(state: Any, *, overnight: bool = False) -> dict[str, Any]:
    """Copy the session yeses out of memory, before the sessions close; nothing for a
    restart that does not keep them (:func:`keeps_yeses`). Never raises."""
    from kiro_crew.aws_vend import state as aws_state
    from kiro_crew.dashboard.session_approvals import kinds_of

    if not keeps_yeses(state, overnight=overnight):
        return {}

    chats: dict[str, dict[str, Any]] = {}
    try:
        slots = getattr(state, "_slots", None)
        for key, slot in slots.items() if isinstance(slots, dict) else ():
            kinds = sorted(kinds_of(slot))
            # An incognito or temporary chat does not come back.
            if kinds and getattr(slot, "memory_mode", "persistent") == "persistent":
                chats[str(key)] = {"session": _session_of(slot), "kinds": kinds[:_MAX_KINDS]}
        aws = [
            [dataclasses.asdict(key), session, mode]
            for key, session, mode in aws_state.mode_confirms()
        ]
    except Exception:
        logger.debug("Could not copy the session yeses before the restart", exc_info=True)
        return {}
    return {"at": time.time(), "chats": chats, "aws_mode": aws[:_MAX_AWS]}


def _write(captured: dict[str, Any]) -> None:
    kept_grants.write_record(kept_grants.SESSION_YESES_RECORD, _RECORD_KIND, captured)


def _restart_card(state: Any) -> dict[str, Any] | None:
    held = pending_restart.pressed(state)
    return None if held is None else {"card_id": held[0], "notes": held[1]}


async def save_before_restart(state: Any, captured: dict[str, Any]) -> None:
    """Write what :func:`capture` copied, among the last steps before the process ends.

    The restart card a press restarts for is read now, so a press after the copy is
    kept too. Nothing to keep writes nothing. Off the loop and bounded, like the crash
    dump's clean mark. Never raises.
    """
    from kiro_crew.dashboard.crash_dump_store import _off_loop_bounded

    try:
        body = {"at": time.time(), **captured}
        card = _restart_card(state)
        if card is not None:
            body["restart_card"] = card
        if not body.get("chats") and not body.get("aws_mode") and card is None:
            return
        await _off_loop_bounded(_write, body)
    except Exception:
        logger.debug("Could not keep the session yeses across the restart", exc_info=True)


async def save_with_wake_marks(state: Any, captured: dict[str, Any] | None) -> None:
    """The last two writes before the process ends: what :func:`capture` copied, then
    the kept wake marks. ``None`` keeps no yeses (an ordinary stop) and writes the marks
    alone. Last, so a death anywhere earlier writes neither and drops the yeses."""
    from kiro_crew.dashboard import kept_wake_marks  # loaded with the dashboard

    if captured is not None:
        await save_before_restart(state, captured)
    await kept_wake_marks.save_at_exit(state)


def _void() -> None:
    kept_grants.void_record(kept_grants.SESSION_YESES_RECORD)


async def withdraw() -> None:
    """End the record :func:`save_before_restart` wrote, off the loop and bounded: the
    process goes on after all. Never raises."""
    from kiro_crew.dashboard.crash_dump_store import _off_loop_bounded

    try:
        await _off_loop_bounded(_void)
    except Exception:
        logger.debug("Could not end the session yeses kept for the restart", exc_info=True)


def _chats_of(body: dict[str, Any]) -> Kept:
    chats = body.get("chats")
    kept: Kept = {}
    for key, entry in list(chats.items())[:_MAX_CHATS] if isinstance(chats, dict) else ():
        if not isinstance(entry, dict):
            continue
        session, kinds = entry.get("session"), entry.get("kinds")
        if not (isinstance(key, str) and key and isinstance(session, str) and session):
            continue
        named = (
            sorted({k for k in kinds if isinstance(k, str) and k})
            if isinstance(kinds, list)
            else []
        )
        if named:
            kept[key] = (session, frozenset(named[:_MAX_KINDS]))
    return kept


def _aws_of(body: dict[str, Any]) -> list[tuple[Any, str, str]]:
    from kiro_crew.aws_vend.identity import IdentityKey

    fields = {f.name for f in dataclasses.fields(IdentityKey)}
    out: list[tuple[Any, str, str]] = []
    rows = body.get("aws_mode")
    for row in rows[:_MAX_AWS] if isinstance(rows, list) else ():
        if not (isinstance(row, list) and len(row) == 3):
            continue
        key, session, mode = row
        if (
            isinstance(key, dict)
            and set(key) == fields
            and all(isinstance(v, str) for v in key.values())
            and isinstance(session, str)
            and session
            and isinstance(mode, str)
            and mode
        ):
            out.append((IdentityKey(**key), session, mode))
    return out


def _restart_card_of(body: dict[str, Any]) -> RestartCard | None:
    from kiro_crew.change_card_restart import MAX_ASKING, NOTE_MAX

    card = body.get("restart_card")
    card_id = card.get("card_id") if isinstance(card, dict) else None
    notes = card.get("notes") if isinstance(card, dict) else None
    if not (isinstance(card_id, str) and card_id and isinstance(notes, dict)):
        return None
    return card_id, {
        key: note[:NOTE_MAX]
        for key, note in list(notes.items())[:MAX_ASKING]
        if isinstance(key, str) and key and isinstance(note, str)
    }


def take(*, now: Callable[[], float] = time.time) -> tuple[Kept, RestartCard | None]:
    """The previous process's kept yeses and restart card, once their record is ended.
    Call off the loop.

    The AWS confirms go back at once (they are keyed by session); the chats' kinds go
    back through :func:`give_back`, as each chat is restored, and the restart card to
    ``pending_restart.continue_after_restart``. Nothing after a stop the user chose,
    from a record this gateway did not sign, or from one older than
    :data:`FRESH_SECS`. Never raises.
    """
    try:
        body = kept_grants.read_record(kept_grants.SESSION_YESES_RECORD, _RECORD_KIND) or {}
        ended = kept_grants.void_record(kept_grants.SESSION_YESES_RECORD)
        at = body.get("at")
        fresh = isinstance(at, (int, float)) and 0 <= now() - at <= FRESH_SECS
        if not (
            body and ended and fresh and kept_grants.boot_verdict() == kept_grants.VERDICT_KEPT
        ):
            return {}, None
        from kiro_crew.aws_vend import state as aws_state

        aws_state.restore_mode_confirms(_aws_of(body))
        return _chats_of(body), _restart_card_of(body)
    except Exception:
        logger.debug("Could not read the session yeses kept across the restart", exc_info=True)
        return {}, None


def give_back(state: Any, kept: Kept, *, only: str = "") -> None:
    """Put each kept chat's kinds back on its restored chat, on the loop.

    With *only*, on that chat alone, as the restore builds it. Not on a chat that now
    runs another session than the one captured. Each chat takes its kinds once.
    """
    from kiro_crew.dashboard.session_approvals import remember

    for key in [only] if only else list(kept):
        held = kept.get(key)
        slot = state.get_slot(key) if held else None
        if held is None or slot is None:
            continue
        session, kinds = held
        if _session_of(slot) == session:
            del kept[key]
            remember(slot, kinds)
