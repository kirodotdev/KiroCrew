"""The person's sessions, read for the desktop agent's chat.

Three answers the desktop agent's session tools give
(``mcp_tools.catalog.desktop_sessions``), built from the owner's own sidebar:

* :func:`desktop_chat_of`: the one caller they answer, a desktop agent chat;
* :func:`read_roster`: the sessions the owner's sidebar lists, less the ones the panel
  never reads (below), each with the state, the cached summary, folder and tags;
* :func:`overview` and :func:`open_target`: the overview's payload and what an open
  names. The find is :mod:`kiro_crew.dashboard.desktop_agent_sessions_find`.

The roster is the sidebar's: ``serialize_slots_yielding(dashboard_user=True)``, through
the sidebar's own door (``chatPageSlots`` and ``crewModeView`` in the dashboard): a
chat-page surface only, a Slack row the list setting hides unless it waits on the
person, a mate thread's session while that thread hides them, and, in an edition with
Crew Mode, a worker whose root is listed (:func:`_sidebar_rows`). The panel also leaves out an app-scoped session, an ephemeral
(incognito or temporary) one, one bound to a crew member's private store and the
desktop agent's own chats. Nothing here writes, sends or generates: the summary is
the cache the side panel reads (``chat_summary.read_intent_summary_or_busy``).

Every read fails closed: a config that cannot be read, so a member's store cannot be
told apart, refuses the whole roster (:class:`RosterUnavailable`).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import time
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any, Final
from urllib.parse import urlencode

from kiro_crew.dashboard.desktop_agent_sessions_state import (
    STATE_IDLE,
    STATE_INTERRUPTED,
    STATE_RUNNING,
    STATE_WAITING,
    session_states,
)
from kiro_crew.mcp_tools.catalog.desktop_sessions import NO_TITLE_WORDS
from kiro_crew.search_fold import letter_start

if TYPE_CHECKING:
    from kiro_crew.dashboard.state import DashboardState
    from kiro_crew.history import ConversationLog

logger = logging.getLogger(__name__)

DASHBOARD_PREFIX: Final = "dashboard:"
DESKTOP_AGENT_ORIGIN: Final = "desktop_agent"

#: The most rows the overview answers; ``more`` counts the rest, and ``say`` says so.
OVERVIEW_MAX_ROWS: Final = 50
#: The longest the roster holds the event loop at a time, as the slot rows' own pass.
ROSTER_SLICE_S: Final = 0.02
TITLE_MAX_CHARS: Final = 120
SUMMARY_MAX_CHARS: Final = 160
FOLDER_MAX_CHARS: Final = 120
TAGS_MAX: Final = 8
TAG_MAX_CHARS: Final = 40
#: The most summary sidecars one call reads: a gateway's whole set of live sessions
#: (``slot_directory.MAX_LIVE_SLOTS``).
SUMMARY_READS: Final = 500
#: How many summary sidecars are read at once.
_SUMMARY_READS_AT_ONCE: Final = 8

#: The states, in the order the overview's line names them.
STATES: Final = (STATE_RUNNING, STATE_WAITING, STATE_INTERRUPTED, STATE_IDLE)
_STATE_WORDS: Final = {
    STATE_RUNNING: "running",
    STATE_WAITING: "waiting for you",
    STATE_INTERRUPTED: "interrupted",
    STATE_IDLE: "idle",
}

#: The surfaces the chat page lists (``isChatPageSurface``): a plain chat, and the
#: retired Autopilot mode folded into it.
_CHAT_PAGE_SURFACES: Final = frozenset({"", "orchestrator"})
#: A crew member's DM thread (``members.DM_SLOT_MODE``).
_MEMBER_MODE: Final = "member"

SESSION_PREFIX: Final = "session:"
LOCATION_PREFIX: Final = "location:"
#: Said of a target whose key shows nothing, or another conversation, now.
SESSION_CLOSED: Final = "that session was closed"


class RosterUnavailable(Exception):
    """The roster could not be read whole, so none of it is answered."""


@dataclass(frozen=True)
class Entry:
    """One session the panel may name."""

    # The texts are whole here, for the find; :meth:`as_row` cuts what is answered.
    slot: str
    title: str
    state: str
    last_activity: str
    folder: str
    tags: tuple[str, ...]
    summary: str = ""
    #: Every goal the cached summary lists; ``summary`` is the one shown.
    goals: str = ""
    #: The cached summary was not read: past :data:`SUMMARY_READS`, or the read failed.
    summary_unread: bool = False
    #: The session moved on after the shown summary was made.
    summary_stale: bool = False
    #: The one transcript file the session reads (:func:`open_files`), for the find.
    file: str = ""
    #: The sidebar shows it as untitled: ``title`` is then empty (:func:`sidebar_title`).
    untitled: bool = False
    #: Which conversation that key shows (:func:`slot_identity`).
    identity: str = ""

    def as_row(self) -> dict[str, Any]:
        """What a tool answers of it. Never ``slot``: a key is the name the session was made
        with, which can hold a credential in a spelling no redaction knows."""
        row: dict[str, Any] = {
            # What an open names: this very session, not a later one with its key.
            "target": f"{SESSION_PREFIX}{self.identity}",
            "title": self.short_title,
            "untitled": self.untitled,
            "state": _STATE_WORDS.get(self.state, self.state),
            "last_activity": self.last_activity,
            "summary": cut(self.summary, SUMMARY_MAX_CHARS),
            "folder": cut(self.folder, FOLDER_MAX_CHARS),
            "tags": [cut(tag, TAG_MAX_CHARS) for tag in self.tags[:TAGS_MAX]],
        }
        if len(self.tags) > TAGS_MAX:
            row["more_tags"] = len(self.tags) - TAGS_MAX
        if self.summary_unread:
            row["summary_unread"] = True
        if self.summary and self.summary_stale:
            row["summary_stale"] = True
        return row

    @property
    def short_title(self) -> str:
        return cut(self.title, TITLE_MAX_CHARS)


@dataclass(frozen=True)
class Roster:
    """The sessions the panel may name, newest activity first, and how many it left out."""

    entries: list[Entry]
    #: Sidebar sessions left out as private: ephemeral, or a crew member's own store.
    private: int = 0
    #: Sidebar sessions left out as an app's.
    app: int = 0
    #: Sidebar sessions left out because their transcript's first line cannot be read.
    unreadable: int = 0
    #: The gateway was still opening its saved tabs and channels as the rows were taken.
    opening: bool = False


@dataclass(frozen=True)
class OpenTarget:
    """What an ``open_in_app`` names: a route of the dashboard, a session's own included."""

    route: str
    title: str
    #: The session it opens, or ``None`` for a place.
    entry: "Entry | None" = None


# ── the caller ──


def is_desktop_chat(slot: Any) -> bool:
    """Whether *slot* is a desktop agent chat: origin ``desktop_agent``, no app."""
    return getattr(slot, "_origin", "") == DESKTOP_AGENT_ORIGIN and not getattr(slot, "_app", "")


def desktop_chat_of(state: Any, session_key: str) -> Any:
    """The desktop agent chat *session_key* is the session of, or ``None``.

    Positive identity only: the key must be ``dashboard:<slot>``, the slot a desktop
    agent chat, and the key that slot's own session key. A sub-agent, a channel
    session, an app's slot and an unresolved key are none.
    """
    if not isinstance(session_key, str) or not session_key.startswith(DASHBOARD_PREFIX):
        return None
    try:
        slot = state.get_slot(session_key[len(DASHBOARD_PREFIX) :])
        if slot is None or not is_desktop_chat(slot):
            return None
        from kiro_crew.dashboard.chat_utils_slots import effective_session_key

        return slot if effective_session_key(slot) == session_key else None
    except Exception:
        logger.debug("desktop chat lookup failed", exc_info=True)
        return None


def with_desktop_tools(policy: dict[str, Any] | None, slot: Any) -> dict[str, Any] | None:
    """*policy* for a desktop agent chat: the desktop session tools given beside its own.

    ``desktop_tools: true`` gives the tools; the MCP side lists them from its own
    catalog (``ToolPolicy.desktop_tools``). Any other caller's policy has no such entry.
    """
    if slot is None or not is_desktop_chat(slot):
        # Only this gateway gives them: an agent's own file cannot.
        return {k: v for k, v in policy.items() if k != "desktop_tools"} if policy else policy
    return {**(policy or {}), "desktop_tools": True}


# ── the roster ──


def shared_stores() -> frozenset[str]:
    """BLOCKING. The memory stores known to be no crew member's; raises when that cannot be told.

    A member's is one whose record names an owner member (live, by id, or a deleted one's
    kept store), and every store the session-control gate reads as a member's
    (``caller_access._store_is_member_owned``). A store the config has no record of, which
    is all that is left of a record it could not read, is not known either. A config that
    cannot be read, or whose ``memory_stores`` section is degraded, raises: the panel then
    answers no roster rather than one that may hold a member's chat.
    """
    from kiro_crew.config.loader import DEGRADED_WHOLE_CONFIG, KiroCrewConfig
    from kiro_crew.dashboard.session_control_parts.caller_access import _store_is_member_owned
    from kiro_crew.memory_stores import DEFAULT_MEMORY_STORE

    cfg = KiroCrewConfig.load()
    if cfg.degraded_sections & {DEGRADED_WHOLE_CONFIG, "memory_stores"}:
        raise RosterUnavailable("the memory store settings could not be read")
    owned = {
        name
        for name, record in cfg.memory_stores.items()
        if any(getattr(record, f, "") for f in ("owner_member", "owner_member_id", "former_owner"))
        or _store_is_member_owned(name)
    }
    return frozenset({"", DEFAULT_MEMORY_STORE, *cfg.memory_stores} - owned)


def _sidebar_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """*rows* through the person's sidebar door (``chatPageSlots``, ``crewModeView``).

    The same filters in the same order; ``test/fixtures/sidebar_rows.json`` holds both
    sides to one answer. An LTS build has no Crew Mode (``crewModeEnabled``), so there a
    worker is a row of its own. The one row the sidebar adds is the open session when
    the Slack setting hides it, which only the browser knows.
    """
    from kiro_crew.edition import is_lts

    mates = {
        str(r.get("key") or "")
        for r in rows
        if r.get("mode") == _MEMBER_MODE and r.get("bot_sessions_listed") is not True
    }
    listed: list[dict[str, Any]] = []
    for row in rows:
        surface = row.get("surface", row.get("mode", ""))
        if surface not in _CHAT_PAGE_SURFACES:
            continue
        waits = bool(row.get("pending_approval")) or bool(row.get("needs_input"))
        if row.get("slack_list_hidden") and not waits:
            continue
        if row.get("mate_root") and row.get("mate_root") in mates:
            continue
        listed.append(row)
    if is_lts():
        return listed
    keys = {str(r.get("key") or "") for r in listed}
    return [r for r in listed if not (r.get("crew_root") and r.get("crew_root") in keys)]


def clean_text(value: object) -> str:
    """One line of *value*, as the session search shows a text (``installed_text``: the core
    and the edition's rules, withheld when one fails): the whole text as it came, and again
    as one line, since that can join a value to its label."""
    from kiro_crew.search_shown_text import installed_text as redact_installed

    return redact_installed(" ".join(redact_installed(str(value or "")).split()))


def cut(text: str, cap: int) -> str:
    """*text*, or its start and an ellipsis when it is longer than *cap*. Never cut between
    a letter and its marks, nor inside a syllable written in parts (NFC joins those)."""
    text = unicodedata.normalize("NFC", text)
    if len(text) <= cap:
        return text
    return text[: letter_start(text, cap - 1)].rstrip() + "…"


def newest_first(stamp: str) -> tuple[int, float]:
    """Sort key of a last-activity *stamp*, newest first; one that names no instant last.

    By instant, not as text: a dashboard row's stamp is UTC, a channel row's carries the
    host's offset, and an old row's is naive (``history_schema.transcript_sort_key``).
    """
    from kiro_crew.history_schema import transcript_sort_key

    bucket, epoch = transcript_sort_key(stamp)
    return bucket, -epoch


def sidebar_title(row: dict[str, Any], key: str) -> str:
    """The row's title as the sidebar shows it, or ``""`` for one it shows as untitled.

    The sidebar's rule (``isUntitledSession``, ``website/src/utils/sessionDisplayTitle.ts``):
    no title, the slot key as the title, or the gateway's placeholder for a chat with no
    title yet (``NEW_SESSION_TITLE``, which the sidebar takes in either ellipsis
    spelling). Such a row gets the sidebar's own untitled label there, so neither the
    placeholder nor the key is a title here.
    """
    from kiro_crew.dashboard.state import NEW_SESSION_TITLE

    raw = row.get("title")
    text = raw.strip() if isinstance(raw, str) else ""
    if not text or text == key or text.replace("...", "…") == NEW_SESSION_TITLE:
        return ""
    return clean_text(raw)


def _folder_of(state: Any, folder_id: object) -> str:
    if not isinstance(folder_id, str) or not folder_id:
        return ""
    try:
        return clean_text(state.folder_breadcrumb(folder_id, " / "))
    except Exception:
        logger.debug("desktop agent roster: folder %s unnamed", folder_id, exc_info=True)
        return ""


def _tag_names(state: Any) -> dict[str, str]:
    """Each tag's name by its id, from the vocabulary the sidebar reads (``state._tags``)."""
    return {
        tag["id"]: tag["name"]
        for tag in getattr(state, "_tags", None) or ()
        if isinstance(tag, dict)
        and isinstance(tag.get("id"), str)
        and isinstance(tag.get("name"), str)
    }


def _tags_of(row: dict[str, Any], names: dict[str, str]) -> tuple[str, ...]:
    """The names of the row's tags, which carries ids. An id the vocabulary does not
    list has no name to show, so the sidebar draws no chip for it and it is left out."""
    ids = row.get("tags") or []
    if not isinstance(ids, list):
        return ()
    shown = (clean_text(names.get(i)) for i in ids if isinstance(i, str))
    return tuple(t for t in shown if t)


def _last_activity(row: dict[str, Any]) -> str:
    """The time the sidebar shows and sorts the row by (``slotActivityTs``): the last
    prompt or finished turn, else the newest row, else the chat's start."""
    return str(row.get("last_turn_ts") or row.get("last_ts") or row.get("created") or "")


def _is_ephemeral(slot: Any, row_mode: object = "") -> bool:
    """Whether *slot* is an incognito or temporary session. A mode a save thread folded
    stricter and the loop has not applied yet counts too, as ``crew_api_chat_rows.listed``
    reads it."""
    from kiro_crew.history_derivation import is_incognito_transcript

    modes = (
        row_mode,
        getattr(slot, "memory_mode", ""),
        getattr(slot, "_pending_memory_mode", None),
    )
    return any(is_incognito_transcript(mode) for mode in modes)


def slot_identity(slot: Any) -> str:
    """Which conversation *slot* shows now, as one opaque value.

    A slot key can be used again by another session, and a slot can be bound to another
    transcript (a scheduled job takes over a tab) or memory store: each gives another value.
    """
    from kiro_crew.dashboard.chat_utils import slot_history_key

    parts = (slot._dashboard_card_identity, slot_history_key(slot), slot.memory_store or "")
    return hashlib.sha256("\0".join(parts).encode()).hexdigest()[:32]


def open_files(
    log: "ConversationLog | None", keys: Iterable[str], shared: frozenset[str]
) -> tuple[dict[str, str], dict[str, str]]:
    """BLOCKING. The transcript file (its stem, as the search names it) that each of *keys*
    reads, for those whose own first line lets them be read: not a private mode, and a store
    of *shared*. One that names no such store is private. Another gateway
    on the same data home can have written that line since, which this one's slot does not
    show. The roster and the find's search both ask this, so they mean the same file. Beside
    them, the keys left out for another reason: ``app`` when the file is an app's, which a
    resume from the history opens under a tab that names no app, and ``unreadable``."""
    from kiro_crew.history_derivation import is_incognito_transcript
    from kiro_crew.history_files import transcript_stem

    if log is None:
        return {key: transcript_stem(key) for key in keys}, {}
    files: dict[str, str] = {}
    left: dict[str, str] = {}
    for key in keys:
        # An older Slack thread keeps the file it had: ``_path`` tells which one is read.
        file = log._path(key).stem
        line, readable = log.get_metadata_status(file)
        # No store named is the default one; any other value that is no name is not known.
        store = line.get("memory_store")
        store = "" if store is None else store
        if not readable:
            left[key] = "unreadable"
        elif (
            not is_incognito_transcript(line.get("memory_mode"))
            and isinstance(store, str)
            and store in shared
        ):
            if line.get("app") in (None, ""):
                files[key] = file
            else:
                left[key] = "app"
    return files, left


async def _listed(
    state: "DashboardState", rows: list[dict[str, Any]]
) -> tuple[list[tuple[dict[str, Any], Any, str, str]], Roster]:
    """The rows of *rows* that the panel may name, each with its slot and with the transcript
    file and the identity that slot has as the row is checked, and a roster with no entry
    that counts what it leaves out. The one eligibility rule: the roster and every later
    check of it ask this. Raises :class:`RosterUnavailable` as :func:`read_roster` does."""
    from kiro_crew.dashboard.chat_utils import slot_history_key

    try:
        shared = await asyncio.to_thread(shared_stores)
        opening = getattr(state, "slot_list_rebuilding", False) is True
        rows += await state.serialize_slots_yielding(dashboard_user=True)
        shown = _sidebar_rows(rows)
        slots = [state.get_slot(str(row.get("key") or "")) for row in shown]
        # The last wait: below, each slot is judged and named in one go.
        files, left = await asyncio.to_thread(
            open_files, state.conversation_log, {slot_history_key(s) for s in slots if s}, shared
        )
    except RosterUnavailable:
        raise
    except Exception as exc:
        logger.warning("desktop agent roster unreadable: %s", type(exc).__name__)
        raise RosterUnavailable("the session list could not be read") from exc
    listed: list[tuple[dict[str, Any], Any, str, str]] = []
    private_count = app_count = unreadable = 0
    for row in shown:
        key = str(row.get("key") or "")
        slot = state.get_slot(key) if key else None
        if slot is None or is_desktop_chat(slot) or row.get("origin") == DESKTOP_AGENT_ORIGIN:
            continue
        # The row is another session's: its own closed or was bound elsewhere meanwhile.
        if (row.get("incarnation"), row.get("linked_session_key") or "") != (
            slot._dashboard_card_identity,
            slot.linked_session_key or "",
        ):
            continue
        history_key = slot_history_key(slot)
        if (
            _is_ephemeral(slot, row.get("memory_mode"))
            or (getattr(slot, "memory_store", "") or "") not in shared
            or not (history_key in files or history_key in left)
        ):
            private_count += 1
        elif row.get("app") or getattr(slot, "_app", "") or left.get(history_key) == "app":
            app_count += 1
        elif history_key in left:
            unreadable += 1
        else:
            listed.append((row, slot, files[history_key], slot_identity(slot)))
    return listed, Roster([], private_count, app_count, unreadable, opening)


async def still_roster(state: "DashboardState", entries: list[Entry]) -> Roster:
    """The ones of *entries* that the panel may name now and that show the same conversation
    as when the roster was read, with the counts of what this same read left out. Raises as
    :func:`read_roster` does."""
    listed, left = await _listed(state, [])
    now = {(row["key"], identity) for row, _slot, _file, identity in listed}
    return replace(left, entries=[e for e in entries if (e.slot, e.identity) in now])


async def still_listed(state: "DashboardState", entries: list[Entry]) -> list[Entry]:
    """The entries of :func:`still_roster`."""
    return (await still_roster(state, entries)).entries


async def read_roster(state: "DashboardState") -> Roster:
    """The sessions the panel may name, newest activity first, and a count of the
    sidebar's others (never their titles). The desktop agent's own chats, the asker's,
    are not counted. Raises :class:`RosterUnavailable` when the roster cannot be read
    whole."""
    rows: list[dict[str, Any]] = []
    listed, left = await _listed(state, rows)
    entries: list[Entry] = []
    names = _tag_names(state)
    state_of = session_states(state, rows)
    slice_started = time.monotonic()
    for row, slot, file, identity in listed:
        # Hundreds of rows, each with redacted texts: the loop runs between slices, as in
        # ``serialize_slots_yielding``.
        if time.monotonic() - slice_started >= ROSTER_SLICE_S:
            await asyncio.sleep(0)
            slice_started = time.monotonic()
        key = row["key"]
        title = sidebar_title(row, key)
        entries.append(
            Entry(
                slot=key,
                title=title,
                untitled=not title,
                state=state_of(slot, row),
                last_activity=_last_activity(row),
                folder=_folder_of(state, row.get("folder_id")),
                tags=_tags_of(row, names),
                file=file,
                identity=identity,
            )
        )
    entries.sort(key=lambda e: (*newest_first(e.last_activity), e.title))
    return replace(left, entries=entries)


def _summary_of(payload: dict[str, Any] | None) -> tuple[str, str]:
    """``(shown, all)``: the goal the person would name the session by, the first one
    still open, and every goal the summary lists."""
    from kiro_crew.session_summary import STATE_DONE, STATE_DROPPED, derive_state

    intents = [i for i in ((payload or {}).get("intents") or []) if isinstance(i, dict)]
    if not intents:
        return "", ""
    goals = " / ".join(filter(None, (clean_text(i.get("title")) for i in intents)))
    for intent in intents:
        status = intent.get("state") or derive_state(
            str(intent.get("status") or ""), intent.get("verified")
        )
        if status not in (STATE_DONE, STATE_DROPPED):
            return clean_text(intent.get("title")), goals
    return clean_text(intents[0].get("title")), goals


async def with_summaries(
    state: "DashboardState", entries: list[Entry], within: float
) -> list[Entry]:
    """*entries* with each one's cached summary, when the feature is on.

    The side panel's own read (``read_intent_summary_or_busy``): a cache read only,
    never a model call. One file read for each entry, so only the first
    :data:`SUMMARY_READS` are read; a later one, one that fails, and one not read
    *within* that many seconds is marked ``summary_unread``.
    """
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.dashboard.chat_summary import read_intent_summary_or_busy

    conversation_log = getattr(state, "conversation_log", None)
    if conversation_log is None or not entries:
        return entries
    log: ConversationLog = conversation_log
    try:
        cfg = await asyncio.to_thread(KiroCrewConfig.load)
        if not cfg.session_summary.enabled:
            return entries
    except Exception:
        logger.debug("desktop agent roster: summary switch unreadable", exc_info=True)
        return [replace(e, summary_unread=True) for e in entries]
    gate = asyncio.Semaphore(_SUMMARY_READS_AT_ONCE)

    async def _one(entry: Entry) -> Entry:
        slot = state.get_slot(entry.slot)
        if slot is None or slot_identity(slot) != entry.identity:
            return entry
        async with gate:
            try:
                payload, stale = await read_intent_summary_or_busy(log, slot)
            except Exception:
                logger.debug("desktop agent roster: summary of %s unread", entry.slot)
                return replace(entry, summary_unread=True)
        shown, goals = _summary_of(payload)
        return replace(entry, summary=shown, goals=goals, summary_stale=stale)

    reads = [asyncio.ensure_future(_one(e)) for e in entries[:SUMMARY_READS]]
    try:
        await asyncio.wait(reads, timeout=within)
        done = [r.result() if r.done() else None for r in reads]
    finally:
        for read in reads:
            read.cancel()
    done += [None] * (len(entries) - len(done))
    return [r or replace(e, summary_unread=True) for r, e in zip(done, entries)]


# ── the overview ──


def _count_phrase(n: int, noun: str) -> str:
    return f"{n} {noun}" if n == 1 else f"{n} {noun}s"


def _left_out(n: int, kind: str = "", *, noun: str = "session", nouns: str = "sessions") -> str:
    """``1 private session was not read.``, or ``""`` for none."""
    if not n:
        return ""
    what = " ".join(filter(None, (str(n), kind, noun if n == 1 else nouns)))
    return f"{what} {'was' if n == 1 else 'were'} not read."


#: Said while the gateway still opens its saved tabs and channels after a start.
STILL_OPENING: Final = "Kiro Crew is still opening its sessions, so some may be missing."

#: How many of the sessions that wait for the person the spoken line names.
_SAID_WAITING: Final = 3
_SAID_TITLE_CHARS: Final = 60


def _waiting_words(waiting: list[str]) -> str:
    """``Waiting for you: "A", "B".``, or ``""`` for none. *waiting* holds the titles, an
    empty one for an untitled session."""
    named = [
        f'"{cut(title, _SAID_TITLE_CHARS)}"' if title else NO_TITLE_WORDS
        for title in waiting[:_SAID_WAITING]
    ]
    more = f" and {len(waiting) - len(named)} more" if len(waiting) > len(named) else ""
    return f"Waiting for you: {', '.join(named)}{more}." if named else ""


def say_overview(
    counts: dict[str, int],
    total: int,
    *,
    waiting: list[str] | None = None,
    private: int = 0,
    app: int = 0,
    unreadable: int = 0,
    opening: bool = False,
    listed: int = 0,
    unread: int = 0,
) -> str:
    """The line the agent speaks: ``5 sessions, 4 idle. Waiting for you:
    "Fix login page". 1 private session was not read.``

    What the person must act on is said first: the panel's small bubble cuts the end.
    The sidebar also lists the sessions left out, so the line says how many there are.
    *listed*, when not 0, is how many of *total* the answer holds; *unread* is how many of
    those have a summary that could not be read."""
    broken = f"{_count_phrase(unreadable, 'session')} could not be read." if unreadable else ""
    left_out = (
        _left_out(private, "private"),
        _left_out(app, "app"),
        broken if total else "",
        _left_out(unread, noun="summary", nouns="summaries"),
    )
    if total == 0:
        # One that could not be read is open, so then nobody hears that none is.
        said = broken or ("No open sessions yet." if opening else "No open sessions.")
    else:
        named = _waiting_words(waiting or [])
        # Named one and all, the waiting sessions need no count: the line stays short.
        counted = not named or len(waiting or []) > _SAID_WAITING
        parts = [
            f"{counts[s]} {_STATE_WORDS[s]}"
            for s in STATES
            if counts.get(s) and (counted or s != STATE_WAITING)
        ]
        said = _count_phrase(total, "session")
        if parts:
            said += f"{': ' if counted else ', '}{', '.join(parts)}"
        said = " ".join(filter(None, (f"{said}.", named)))
        if listed:
            which = "the ones waiting for you first" if counts.get(STATE_WAITING) else "the newest"
            said += f" This report names {listed} of them, {which}."
    return " ".join(filter(None, (said, STILL_OPENING if opening else "", *left_out)))


def overview_rows(entries: list[Entry]) -> list[Entry]:
    """The entries the overview names: all, or when they are too many, the ones that wait
    for the person and then the newest, up to :data:`OVERVIEW_MAX_ROWS`."""
    if len(entries) <= OVERVIEW_MAX_ROWS:
        return entries
    return sorted(entries, key=lambda e: e.state != STATE_WAITING)[:OVERVIEW_MAX_ROWS]


def overview(roster: Roster, budget: int | None = None) -> dict[str, Any]:
    """The ``sessions_overview`` answer for the whole *roster*, in at most *budget*
    UTF-16 units when the caller's engine has a limit: whole rows, the ones that wait for the
    person first, and ``say`` and ``more`` count what it holds."""
    shown = overview_rows(roster.entries)
    answer = _overview_of(roster, shown)
    if budget is not None and _units(answer) > budget:
        shown = sorted(shown, key=lambda e: e.state != STATE_WAITING)
        while shown and _units(answer) > budget:
            shown.pop()
            answer = _overview_of(roster, shown)
    return answer


def _units(answer: dict[str, Any]) -> int:
    text = json.dumps(answer, ensure_ascii=False)
    return len(text.encode("utf-16-le", "surrogatepass")) // 2


def _overview_of(roster: Roster, shown: list[Entry]) -> dict[str, Any]:
    entries = roster.entries
    counts = {s: 0 for s in STATES}
    for entry in entries:
        counts[entry.state] = counts.get(entry.state, 0) + 1
    return {
        "say": say_overview(
            counts,
            len(entries),
            waiting=[e.title for e in entries if e.state == STATE_WAITING],
            private=roster.private,
            app=roster.app,
            unreadable=roster.unreadable,
            opening=roster.opening,
            listed=len(shown) if len(shown) < len(entries) else 0,
            unread=sum(entry.summary_unread for entry in shown),
        ),
        "counts": counts,
        "sessions": [e.as_row() for e in shown],
        "more": len(entries) - len(shown),
    }


# ── the open ──


def _location_target(location_id: str) -> "OpenTarget | str":
    """BLOCKING (reads the packaged index). The route of a UI index location, or why not.

    The index is the build's own file, so this only needs a place that has a page. The
    shell judges the route before it opens it (``isDashboardRoute``)."""
    from kiro_crew.ui_index import _loc_label, load_index

    try:
        idx = load_index()
    except Exception:
        return "the list of places in the app could not be read"
    record = idx.by_id.get(location_id)
    if not isinstance(record, dict):
        return "no place in the app has that id"
    routes: list[str] = [
        p["route"]
        for p in record.get("placements") or []
        if isinstance(p, dict) and isinstance(p.get("route"), str)
    ]
    route = next((r for r in routes if r.startswith("/")), "")
    if not route:
        return "that place has no page to open"
    title = _loc_label(idx, location_id, "en").replace("{{productName}}", "Kiro Crew")
    return OpenTarget(route, cut(clean_text(title), TITLE_MAX_CHARS) or location_id)


async def open_target(target: str, entries: list[Entry]) -> "OpenTarget | str":
    """What *target* names, or why it names nothing the panel may open.

    ``session:<identity>``, the ``target`` of a row, must be a session of *entries*, the
    roster the overview answers: a later one with the key of a closed one has another
    identity; ``location:<id>`` a UI index location with a route.
    """
    text = (target or "").strip()
    if text.startswith(LOCATION_PREFIX):
        location_id = text[len(LOCATION_PREFIX) :].strip()
        if not location_id:
            return "name a place as location:<id>"
        return await asyncio.to_thread(_location_target, location_id)
    if not text.startswith(SESSION_PREFIX):
        return "name a session by the target of its row or a place as location:<id>"
    identity = text[len(SESSION_PREFIX) :].strip()
    for entry in entries:
        if identity == entry.slot:
            return "name the session by the target of its row in sessions_find or sessions_overview"
        if identity and identity == entry.identity:
            route = f"/chat?{urlencode({'sid': entry.slot, 'live': entry.identity})}"
            return OpenTarget(route, entry.short_title, entry)
    return SESSION_CLOSED


__all__ = [
    "Entry",
    "OpenTarget",
    "Roster",
    "RosterUnavailable",
    "desktop_chat_of",
    "is_desktop_chat",
    "newest_first",
    "open_target",
    "overview",
    "overview_rows",
    "read_roster",
    "say_overview",
    "sidebar_title",
    "still_listed",
    "still_roster",
    "with_desktop_tools",
    "with_summaries",
]
