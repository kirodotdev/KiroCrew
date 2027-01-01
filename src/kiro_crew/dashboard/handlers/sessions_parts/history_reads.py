"""Reading the session history: the Older-sessions list, search, one session, the archive.

``GET /api/sessions`` (paginated, with opt-in filters that drop open-slot and machine-run
rows and a lookup by short slot name), ``GET /api/sessions/search``,
``GET /api/sessions/{key}`` and its ``/meta`` probe, each judged per resource for an app
caller through :mod:`.app_scope`, the owner-only ``/preview`` page the Older Sessions
pane reads, and the consolidated archive (``GET /api/session/archive``
and ``/api/session/archive/{name}``), redacted before it is served. New read-only history
routes go here.
"""

from __future__ import annotations

import asyncio
import io
import logging
import re
from collections.abc import Iterable
from collections.abc import Set as AbstractSet
from pathlib import Path
from typing import TYPE_CHECKING, Callable

from aiohttp import web

if TYPE_CHECKING:
    from kiro_crew.dashboard.state import _ChatSlot
    from kiro_crew.search_folder_scope import FolderScope

# circular import: handlers/__init__.py imports this family through the facade while
# the package is still initialising, so a `from ... import` of individual names would
# fail mid-cycle. `import ... as` binds via sys.modules and defers attribute access to
# call time, which also keeps tests' patches of ``handlers.<name>`` effective.
import kiro_crew.dashboard.handlers as _h
from kiro_crew.context_assembly.replay import REPLAY_ROLES
from kiro_crew.cron_service.identity import is_stateless_cron_run_key
from kiro_crew.dashboard.crew_tool_data import line_without_tool_data, rows_without_tool_data
from kiro_crew.dashboard.handlers._shared import (
    SESSION_SEARCH_TEXT_FIELDS,
    guard_owner_surface_routes,
)
from kiro_crew.dashboard.handlers.sessions_parts.app_scope import (
    _NOT_TRANSCRIPT_OWNER,
    _app_not_found,
    _app_owned_messages,
    _app_owned_sessions,
    _app_owns_transcript,
    _app_transcript_busy,
    _app_transcript_refusal,
    _audit_app_allow,
)
from kiro_crew.dashboard.state import DashboardState
from kiro_crew.history import (
    INCOGNITO_EXCLUDED_HEADER,
    SEARCH_MIN_CHARS,
    ConversationLog,
    HistoryLockTimeout,
    TranscriptBusy,
    TranscriptWithheld,
    _archive_dir,
    is_incognito_transcript,
    transcript_stems,
    transcript_withholds_derivation,
)
from kiro_crew.history_search import (
    SearchRows,
    _has_user_content,
    search_candidate_cap,
    semantic_incomplete,
)
from kiro_crew.messaging.link import _in_namespace
from kiro_crew.security import redact
from kiro_crew.validation import sanitize_string

# The family logs under the facade's name, which log filters and caplog assertions key on.
logger = logging.getLogger("kiro_crew.dashboard.handlers.sessions")


def _open_slot_transcript_keys(
    state: DashboardState, slots: list[_ChatSlot] | None = None
) -> set[str]:
    """Every transcript key and filename stem an open tab could be reading.

    A session in this set is reachable as an open tab. That single fact drives
    two callers: the bulk delete must not touch it, and the Older-sessions list
    must not repeat it (that list is the complement of the open tabs above it).

    Resolved FROM the slot, never derived from its name. A channel-born slot's
    transcript is its ``linked_session_key`` (``slack:<ts>``), so a hand-built
    ``dashboard:<slot>`` name would miss every channel tab. ``list_sessions``
    reports filename STEMS, so each candidate contributes its key and every
    stem it can occupy. The latter includes the pre-migration bare Slack stem;
    protecting only ``slack_<ts>`` would let Clear All unlink ``<ts>`` while
    that same open tab was still reading it.

    Both candidates are included because a slot's write target and its DISPLAY
    source can differ: a channel tab the dashboard could not bind runs under
    ``dashboard:<stem>`` while the conversation on screen lives in the channel
    transcript. Choosing between them would make the answer depend on provenance
    resolving correctly, and provenance is exactly what a legacy transcript
    cannot supply. Both names belong to the SAME slot, so covering both is safe
    in either direction — it can only protect, or hide, a transcript that one
    slot could itself be showing.

    A saved tab the startup restore still builds is open too, though it has no slot yet
    (:func:`owed_tabs.coming_transcripts`): without it a restart lists the person's open
    chats a second time as older ones, and a bulk delete takes them.

    *slots* is a snapshot the caller already took; by default this takes its own.
    """
    from kiro_crew.dashboard import owed_tabs
    from kiro_crew.dashboard.chat_utils import slot_history_key, slot_transcript_key

    candidates = owed_tabs.coming_transcripts(state)
    # Snapshot the values: a concurrent turn can add or remove a slot while this
    # iterates, and a dict mutated mid-iteration raises.
    for slot in list(state._slots.values()) if slots is None else slots:
        candidates += (slot_history_key(slot), slot_transcript_key(slot.key))
    keys = set(candidates)
    for candidate in candidates:
        keys.update(transcript_stems(candidate))
    return keys


def _open_row_test(
    state: DashboardState, slots: list[_ChatSlot] | None = None, *, unread: bool = False
) -> Callable[[str], bool]:
    """Whether a session row's ``key`` names a transcript an open tab owns.

    The one answer for every reader: the Older-sessions list hides these rows and
    the session search marks them ``open``, so a session counts as open in both
    places or in neither. Folded through ``_canonical_key`` as well:
    ``list_sessions`` and ``search_sessions`` deduplicate by canonical name but
    report the RAW stem of whichever file won on mtime, so a resume round-trip's
    ``dashboard_dashboard_<name>`` file arrives under a name no slot produces.

    *unread* counts the open chats this start could not read as open too
    (:func:`owed_tabs.unread_transcripts`), for a reader that deletes the rest. The lists
    leave it off: such a chat is in no tab, so its row here is where a person opens it.
    """
    open_keys = _open_slot_transcript_keys(state, slots)
    if unread:
        from kiro_crew.dashboard import owed_tabs

        for candidate in owed_tabs.unread_transcripts(state):
            open_keys.update((candidate, *transcript_stems(candidate)))
    log = getattr(state, "conversation_log", None)
    canon = getattr(log, "_canonical_key", None) or (lambda key: key)
    return lambda key: key in open_keys or canon(key) in open_keys


def _mark_open_sessions(rows: list[dict], state: DashboardState) -> None:
    """Set ``open: True`` on each local search row :func:`_open_row_test` accepts.

    Only ``True`` is ever written. A state with no slot registry (a test double)
    marks nothing.
    """
    if getattr(state, "_slots", None) is None:
        return
    is_open = _open_row_test(state)
    for row in rows:
        if is_open(row.get("key", "")):
            row["open"] = True


#: Session namespaces whose transcripts are a machine run rather than a conversation
#: anyone addressed. This membership is a PRESENTATION judgement for one pane, not a
#: shared roster: two other modules carry similar-looking tuples that answer different
#: questions, and none of the three agree.
#:
#: * ``handlers/_shared_session_memory.py`` — colon-only, wf-family only, to dispatch a memory-mode
#:   lookup.
#: * ``handlers/cron_caller_session.py`` — colon-only, wf-family plus ``subagent``, to answer
#:   whether a session is live and shared.
#: * this one — matches PERSISTED folded keys via ``_in_namespace``, adds ``secretary``
#:   and ``channel``, and deliberately excludes ``cron``, ``side`` and ``taskrunner``
#:   because each of those holds conversations a reader started.
#:
#: So do not hoist the three into one constant: it would force a shared meaning none of
#: them has, and the next namespace would have to be correct for all three at once.
#:
#: It is spelled literally rather than derived from
#: ``messaging.link._TELEMETRY_LOCAL_PREFIXES`` because that registry exists to bound
#: telemetry label cardinality, and ``wf-unpooled`` and ``wf-worker`` are live session
#: keys absent from it — a derived filter cannot see them.
#:
#: Absent on purpose:
#:
#: * ``dashboard`` and the channel namespaces (``slack``, ``discord``, …) — the
#:   reader's own conversations.
#: * ``cron`` — a job without ``hide_in_chat`` backs a real chat slot, and the key
#:   does not record which kind wrote it.
#: * ``side`` — the slot's own side panel, which the reader typed into; ``sel.py``
#:   attributes ``side:`` to the ``dashboard`` surface for that reason.
#: * ``taskrunner`` — ``POST /api/taskrunner/{id}/to-chat`` opens a real chat slot on
#:   ``taskrunner:<task_id>:chat:<token>`` and titles it ``Plan: <task_id>``, so the
#:   namespace holds conversations as well as runs and the key cannot reliably tell
#:   them apart. Listing a plain ``taskrunner_`` run is the declared residual, and it
#:   is the safe one: showing a machine row costs less than hiding a conversation.
#:
#: Anything not named here stays listed, which is the direction every residual in
#: this filter points.
_MACHINE_NAMESPACES: tuple[str, ...] = (
    # fmt: off
    "subagent", "secretary", "channel",
    "wf", "wf-pool", "wf-unpooled", "wf-worker", "wf-author"
    # fmt: on
)


def _is_machine_only_session(key: str) -> bool:
    """True when *key* sits in a namespace no user ever addressed directly.

    Matched through ``_in_namespace`` because this reads a PERSISTED name:
    ``history._safe_key`` folds ``subagent:<id>`` to the stem ``subagent_<id>``, so
    the colon spelling every other subagent guard in the tree uses can never match
    here. That fold is the whole defect this filter repairs.
    """
    return any(_in_namespace(key, ns) for ns in _MACHINE_NAMESPACES)


def _is_user_listed_row(
    log: object, row: dict, *, indexed: bool = False, hidden: AbstractSet[str] = frozenset()
) -> bool:
    """True when the ``user_only`` listing shows *row*.

    ONE predicate, shared by ``GET /api/sessions?user_only=1`` and the
    ``user_only`` bulk clear, so the Older Sessions "Delete all" removes only
    rows the reader could see in that pane. Both pass ``indexed=True`` for rows
    from ``list_sessions_indexed``, so both read the same answer. *hidden* is
    :func:`user_hidden_modes` of the same rows: a chat whose mode names an app that
    keeps its chats out of the lists is not shown.

    Nor is one fire of a stateless cron job: such a job writes a transcript per fire
    and the residue prune keeps each job's newest 20, so newest first they would bury
    the person's conversations. Session search leaves them out the same way
    (``history_search._searchable``) and keeps a ``new_chat_per_run`` run tagged
    ``cron_run="tab"``; the row carries that tag.
    """
    key = row.get("key", "")
    if row.get("mode") in hidden:
        return False
    if is_stateless_cron_run_key(key) and row.get("cron_run") != "tab":
        return False
    return not _is_machine_only_session(key) and _has_user_content(log, row, indexed=indexed)


def user_hidden_modes(rows: Iterable[dict]) -> frozenset[str]:
    """The modes among *rows* whose app keeps its chats out of the lists. Blocking I/O."""
    from kiro_crew.apps.hidden_sessions import hidden_modes

    return hidden_modes(row.get("mode") for row in rows)


_SHORT_SLOT_NAME_RE = re.compile(r"chat-\d+")
_DASHBOARD_SLOT_STEM_RE = re.compile(r"dashboard_(chat-\d+)-(\d+)")


def _filed_in_folder(sessions: list[dict], folder_id: str) -> list[dict]:
    """The rows filed in exactly *folder_id*, newest close first.

    A sub-folder's rows are not its parent's. The sort key is the row's
    ``closed_at`` while it is closed, else its ``modified``: a close can leave the
    file's mtime where it was, so the mtime alone misorders closes.
    """
    filed = [s for s in sessions if s.get("folder_id") == folder_id]
    filed.sort(key=lambda s: float(s.get("closed_at", s.get("modified")) or 0), reverse=True)
    return filed


def _sessions_named(
    canonical_key: Callable[[str], str], sessions: list[dict], name: str
) -> list[dict]:
    """The rows of *sessions* minted under the short slot name *name*, oldest first.

    A row matches when its canonical transcript stem is ``dashboard_<name>-<ts>``.
    Anything that is not a short name (a full key, a channel key, junk) matches
    nothing, so the filter can never widen the list it narrows.
    """
    if not _SHORT_SLOT_NAME_RE.fullmatch(name):
        return []
    matched: list[tuple[int, dict]] = []
    for row in sessions:
        m = _DASHBOARD_SLOT_STEM_RE.fullmatch(canonical_key(row.get("key", "")))
        if m and m.group(1) == name:
            matched.append((int(m.group(2)), row))
    matched.sort(key=lambda pair: pair[0])
    return [row for _, row in matched]


async def api_sessions(request: web.Request) -> web.Response:
    """GET /api/sessions — list conversation session files.

    Query params:
      - ``limit``: max sessions to return (default 50, max 200)
      - ``offset``: skip first N sessions (default 0)
      - ``preview``: when truthy, attach a redacted last-message ``preview``
        to each returned session (bounded tail read; page-scoped so the
        default list stays a cheap metadata scan)
      - ``exclude_open``: when truthy, drop sessions a live slot already holds
        open. Opt-in, not the default: the full inventory is what the memory
        "Consolidate all" action and the command palette's recents read, and
        both would silently skip the user's active conversations if this
        endpoint decided on their behalf. Only the callers listing what the
        open tabs do not hold ask for it: the sidebar's Older-sessions pane and
        a folder menu's Recently closed submenu.
      - ``user_only``: when truthy, drop sessions whose key is in a machine-only
        namespace (see :data:`_MACHINE_NAMESPACES`). Opt-in for the same reason as
        ``exclude_open``: a subagent or workflow transcript is still a session the
        memory-consolidation and recents callers must see. Only the sidebar's
        Older-sessions pane and a folder menu's Recently closed submenu ask,
        because they present these rows as a LIST OF CONVERSATIONS — and a
        machine transcript carries no title, so it renders its own storage key
        as the row label there.
        The same flag drops a NEVER-USED session: no title and no row besides
        its metadata line. That is a tab opened and closed without a message
        (for example the blank tab the chat page opens when no tab is left).
        It has nothing to resume, and it too would show its storage key.
        It also drops a stateless cron job's finished run
        (:func:`_is_user_listed_row`).
      - ``name``: a dashboard session's SHORT name (``chat-7``). Keeps only the
        dashboard transcripts minted under that name, open or closed, oldest
        first by the mint time in the key. A slot number is reused across
        gateway generations, so one name can match several sessions. Any other
        value matches nothing. This is how a ``/chat?sid=chat-7`` link finds
        the session it names.
      - ``exclude_incognito``: when truthy, drop every incognito/temporary
        session, judged BEFORE paging on each row's mode and AGAIN on the page
        against each row's on-disk line under its transcript lock, in the same
        hold as its preview read, so a line tightened after the scan cannot
        ship a row or a preview. The reply then carries
        ``INCOGNITO_EXCLUDED_HEADER`` as proof the parameter was understood;
        the crew-scoped reads on a hub require it. Opt-in, like the others:
        the dashboard's own History browser must still list a restricted
        session, since keeping it is the point.
      - ``folder_id``: a sidebar folder's id. Keeps only the sessions filed in
        exactly that folder (not its sub-folders), judged first, and orders them
        by one key, newest first: a closed row's ``closed_at`` (epoch seconds, on
        a row only while its transcript says ``closed``), else its ``modified``.
        A folder menu's **Recently closed** submenu reads it with ``limit=5``,
        ``exclude_open`` and ``user_only``. Opt-in: without it the rows and their
        order are what they are for every other caller.

    Returns ``{sessions, total, has_more}`` for pagination.
    """
    state: DashboardState = request.app["state"]
    if not state.conversation_log:
        return web.json_response({"sessions": [], "total": 0, "has_more": False})
    # Both bounds are floored, not just capped: the page below is a Python list
    # slice, where a negative bound counts from the END: ``offset=-3`` would read
    # the far end of the list, and ``limit=-5`` would return every row but five,
    # past the 200-row cap.
    try:
        limit = max(1, min(int(request.query.get("limit", "50")), 200))
    except (TypeError, ValueError):
        limit = 50
    try:
        offset = max(0, int(request.query.get("offset", "0")))
    except (TypeError, ValueError):
        offset = 0
    want_preview = (request.query.get("preview") or "").lower() in ("1", "true", "yes")
    exclude_open = (request.query.get("exclude_open") or "").lower() in ("1", "true", "yes")
    user_only = (request.query.get("user_only") or "").lower() in ("1", "true", "yes")
    exclude_incognito = _wants_incognito_excluded(request)
    request_app = str(request.get("app") or "")
    # list_sessions() globs, stats, and reads the first line of EVERY session file
    # in the history dir — O(all sessions). At 2000 sessions, that's ~200 ms of
    # blocking IO (measured: 208 ms / 2000 files on a dev host). Running that on
    # the event loop freezes chat, heartbeat, and every other coroutine for the
    # full duration. Offload to a worker thread. The dashboard's own listing reads
    # the listing index, which answers from memory once built and re-reads only
    # the transcripts that changed. An app-scoped listing reads each row's owner
    # marker below anyway, so it keeps the direct scan.
    log = state.conversation_log
    lister = log.list_sessions if request_app else log.list_sessions_indexed
    all_sessions = await asyncio.to_thread(lister)
    if "folder_id" in request.query:
        # First, so the per-row work below reads only this folder's rows.
        all_sessions = _filed_in_folder(all_sessions, request.query["folder_id"])
    if exclude_incognito:
        # BEFORE paging, so ``limit`` counts eligible rows and a restricted
        # session at the head of the list cannot hide an eligible one behind it.
        # This is the cheap half (the row's own mode); the page below re-judges
        # each row's ON-DISK line under its lock, beside the preview read.
        all_sessions = [
            s for s in all_sessions if not is_incognito_transcript(s.get("memory_mode"))
        ]
    if "name" in request.query:
        # Before the app filter, which reads each row's transcript under its lock.
        all_sessions = _sessions_named(
            state.conversation_log._canonical_key, all_sessions, request.query["name"]
        )
    if request_app:
        # Before every count, so ``total`` and ``has_more`` describe the app's
        # own list rather than the size of everyone else's.
        all_sessions = await asyncio.to_thread(
            _app_owned_sessions, state.conversation_log, request_app, all_sessions
        )
        _audit_app_allow(request_app, "session_list", f"sessions={len(all_sessions)}")
    if exclude_open:
        from kiro_crew.dashboard.chat_utils import listing_slot_snapshot

        # One snapshot for the filter and the publish tracker: a session this listing
        # shows as a row counts as newly open when its slot is next published.
        is_open = _open_row_test(state, listing_slot_snapshot(state))
        all_sessions = [s for s in all_sessions if not is_open(s.get("key", ""))]
    if user_only:
        log = state.conversation_log

        def _user_rows(sessions: list[dict]) -> list[dict]:
            if request_app:
                owned: list[dict] = []
                for row in sessions:
                    key = row.get("key", "")
                    if _is_machine_only_session(key):
                        continue
                    try:
                        with log._locked(key):
                            if _app_owns_transcript(log, request_app, key) and _has_user_content(
                                log, row
                            ):
                                owned.append(row)
                    except HistoryLockTimeout:
                        continue
                return owned
            hidden = user_hidden_modes(sessions)
            return [s for s in sessions if _is_user_listed_row(log, s, indexed=True, hidden=hidden)]

        all_sessions = await asyncio.to_thread(_user_rows, all_sessions)
    # Count AFTER the exclusion so the page, ``total`` and ``has_more`` describe
    # one list. The client advances its offset by the number of rows it received,
    # so filtering on its side instead would skip or repeat rows across pages.
    total = len(all_sessions)
    page = all_sessions[offset : offset + limit]
    if want_preview:
        log = state.conversation_log

        def _attach_previews(sessions: list[dict]) -> None:
            def _sanitize(text: str) -> str:
                # Injected so redaction runs BEFORE the preview's length cap:
                # a credential split by truncation leaves a partial token the
                # patterns cannot match, letting its raw prefix through.
                text, _ = _h.redact_exfiltration_urls(text)
                text, _ = _h.redact_credentials(text)
                return text

            if request_app:
                owned: list[dict] = []
                for row in sessions:
                    key = row.get("key", "")
                    try:
                        # Keep the verdict, metadata and preview in one incarnation.
                        with log._locked(key):
                            if not _app_owns_transcript(log, request_app, key):
                                continue
                            current = log.list_sessions(keys=(key,))
                            if not current:
                                continue
                            row = current[0]
                            preview = log.last_message_preview(key, sanitize=_sanitize)
                            if preview:
                                row["preview"] = preview
                            owned.append(row)
                    except HistoryLockTimeout:
                        continue
                sessions[:] = owned
                return
            if exclude_incognito:
                # The verdict and the preview come from ONE incarnation of the
                # file: a writer tightening the line after the metadata scan
                # above cannot land between this check and this read, and a
                # line that cannot be read withholds the row (fails closed).
                kept: list[dict] = []
                for row in sessions:
                    key = row.get("key", "")
                    try:
                        with log._locked(key):
                            if transcript_withholds_derivation(log, key):
                                continue
                            preview = log.last_message_preview(key, sanitize=_sanitize)
                    except HistoryLockTimeout:
                        continue
                    if preview:
                        row["preview"] = preview
                    kept.append(row)
                sessions[:] = kept
                return
            for s in sessions:
                preview = log.last_message_preview(s.get("key", ""), sanitize=_sanitize)
                if preview:
                    s["preview"] = preview

        # Tail reads are sync file IO — keep them off the event loop.
        page_size = len(page)
        await asyncio.get_running_loop().run_in_executor(None, _attach_previews, page)
        if request_app or exclude_incognito:
            total -= page_size - len(page)
    elif exclude_incognito:
        # No preview was asked for, so no content leaves with the row; the
        # lock-held re-judge still runs so the LIST itself does not name a
        # session whose line tightened after the scan above.
        log = state.conversation_log

        def _rejudge(sessions: list[dict]) -> None:
            kept: list[dict] = []
            for row in sessions:
                key = row.get("key", "")
                try:
                    with log._locked(key):
                        if transcript_withholds_derivation(log, key):
                            continue
                except HistoryLockTimeout:
                    continue
                kept.append(row)
            sessions[:] = kept

        page_size = len(page)
        await asyncio.to_thread(_rejudge, page)
        total -= page_size - len(page)
    headers = {INCOGNITO_EXCLUDED_HEADER: "1"} if exclude_incognito else None
    return web.json_response(
        {
            "sessions": page,
            "total": total,
            "has_more": offset + (len(page) if (request_app or exclude_incognito) else limit)
            < total,
        },
        headers=headers,
    )


class _AppOwnedKeys:
    """The transcript keys *request_app* owns, judged per lookup.

    Lazy, so a search reads the owner marker of only the keys in its own scan
    window instead of listing and judging every transcript up front.
    """

    def __init__(self, log: ConversationLog, request_app: str) -> None:
        self._log = log
        self._request_app = request_app

    def __contains__(self, key: object) -> bool:
        return isinstance(key, str) and _app_owns_transcript(self._log, self._request_app, key)


def _app_search(
    log: ConversationLog,
    request_app: str,
    q: str,
    limit: int,
    folders: FolderScope | None = None,
    window: int = 0,
) -> list[dict]:
    """*q* ranked over only the transcripts *request_app* owns. Blocking; off the loop.

    The newest scan window only: an older *window* answers no rows and no ``scan``,
    since judging ownership past the newest window reads every transcript's owner
    marker.
    """
    return log.search_sessions(
        q, limit, keys=_AppOwnedKeys(log, request_app), folders=folders, window=window
    )


async def api_sessions_search(request: web.Request) -> web.Response:
    """GET /api/sessions/search — content search over session JSONL files.

    Query params:
      - ``q``: search string (min 2 chars; empty returns no results)
      - ``limit``: max results (default 50, max 200)
      - ``exclude_incognito``: when truthy, drop every incognito/temporary
        match, each surviving row re-judged against its on-disk line and its
        snippet re-read under one transcript lock hold
        (:func:`_search_excluding_incognito`); the reply carries
        ``INCOGNITO_EXCLUDED_HEADER``. Opt-in: the dashboard's own search is
        unchanged.
      - ``folder_id``: a sidebar folder's id. Keeps only the sessions filed in that
        folder or in a folder nested under it, open and closed, judged before the
        scan window is taken (:meth:`~kiro_crew.history.ConversationLog.search_sessions`).
        A session with no folder never matches, and an unknown or empty id
        matches nothing. Opt-in: without it the search is unscoped.
      - ``window``: which scan window to score, 0 (the default) for the newest
        ``session.search_scan_window`` sessions, N for the N-th window past them
        (keyword ranking only). Invalid values read as 0. The reply's ``scan``
        carries ``start``, how many eligible sessions precede the window. An app
        caller has the newest window only: an older one answers no rows, so a
        ``scan`` on an app's ``title:`` search is informational, not an offer.

    Returns ``{sessions}`` — same metadata shape as:func:`api_sessions`.
    Session titles may be LLM-generated and are redacted before return.
    """
    state: DashboardState = request.app["state"]
    if not state.conversation_log:
        return web.json_response({"sessions": []})
    q = sanitize_string(request.query.get("q", "")).strip()[:256]
    if len(q) < SEARCH_MIN_CHARS:
        return web.json_response({"sessions": []})
    try:
        limit = max(1, min(int(request.query.get("limit", "50")), 200))
    except (TypeError, ValueError):
        limit = 50
    # Imported here: a module-level name of this owner is a line in the sessions facade.
    from kiro_crew.config.sections_limits import SEARCH_WINDOW_INDEX_MAX

    # A window past the store's oldest session reads nothing and answers no rows.
    try:
        window = min(max(int(request.query.get("window", "0")), 0), SEARCH_WINDOW_INDEX_MAX)
    except (TypeError, ValueError):
        window = 0
    request_app = str(request.get("app") or "")
    exclude_incognito = not request_app and _wants_incognito_excluded(request)
    folders: FolderScope | None = None
    if "folder_id" in request.query:
        folder_id = sanitize_string(request.query["folder_id"]).strip()[:256]
        # circular import: chat_folders imports the handlers package at load time.
        from kiro_crew.dashboard.chat_folders_records import folder_search_scope

        folders = folder_search_scope(
            state, folder_id, lambda slot: _open_slot_transcript_keys(state, [slot])
        )
        if not folders.folder_ids:
            # An empty scope matches nothing on every arm, so each arm still audits
            # and sets its headers.
            logger.debug("session search scoped to unknown folder %r", folder_id)
    if request_app:
        # The ownership filter runs inside the ranking, before the limit cap, so
        # other sessions' matches cannot crowd the app's off the page.
        log = state.conversation_log
        sessions = await asyncio.to_thread(_app_search, log, request_app, q, limit, folders, window)
        _audit_app_allow(request_app, "session_search", f"sessions={len(sessions)}")
    elif exclude_incognito:
        sessions = await asyncio.to_thread(
            _search_excluding_incognito,
            state.conversation_log,
            q,
            limit,
            folders=folders,
            window=window,
        )
    else:
        sessions = await asyncio.to_thread(
            state.conversation_log.search_sessions, q, limit, folders=folders, window=window
        )
        # The dashboard's own search ranks open tabs first. Only this arm marks
        # them: an app caller and a remote crew read get the rows unchanged.
        _mark_open_sessions(sessions, state)
    from kiro_crew.search_shown_text import installed_text, rules_added

    for s in sessions:
        for field in SESSION_SEARCH_TEXT_FIELDS:
            value = s.get(field)
            if value:
                s[field] = installed_text(value) if rules_added() else redact(value)
    if not request_app:
        # The spans of each excerpt the query matched, found by the gate's own needles, so
        # the page marks what matched and not the typed words. Imported here: a module-level
        # name of this owner is a line in the sessions facade, which is at its line cap.
        from kiro_crew.search_marks import mark_rows

        mark_rows(sessions, q)
    headers = {INCOGNITO_EXCLUDED_HEADER: "1"} if exclude_incognito else None
    body: dict[str, object] = {"sessions": sessions}
    # Imported here for the same line-cap reason as ``mark_rows`` above.
    from kiro_crew.search_coverage import search_scan

    scan = search_scan(sessions)
    if scan is not None:
        # Present when the scan window left older sessions out, so the list can
        # say its results come from the newest ones and offer the next window, and
        # for every older window, so the list can label the range it read.
        body["scan"] = scan
    if semantic_incomplete(sessions):
        # Present only while the meaning index is still being built, so the list
        # can say a missing hit may still arrive (RFC 8.3). No count: see SearchRows.
        body["semantic"] = {"complete": False}
    return web.json_response(body, headers=headers)


def _wants_incognito_excluded(request: web.Request) -> bool:
    """Whether the caller opted into the incognito/temporary exclusion.

    The opt-in a remote reader sends: the crew-scoped session reads set it on
    every peer leg so a marked session is excluded by the peer under its own
    locks, and every 200 the guarded arms answer carries
    ``INCOGNITO_EXCLUDED_HEADER`` as proof the parameter was understood. The
    dashboard's own reads never set it, so their behavior is unchanged.
    """
    return request.query.get("exclude_incognito") in ("1", "true", "yes")


#: The most rows a guarded transcript read answers when the caller names a count:
#: the ceiling ``get_chat_session`` and the hub's ``/api/crew-sessions/read`` share.
_GUARDED_TAIL_MAX_MESSAGES = 200


def _guarded_tail_wanted(request: web.Request) -> int:
    """How many of the newest recall rows a guarded read asked for; 0 for all of them.

    ``max_messages`` is what the hub's crew read sends, since it keeps only that
    many. A value that is absent or not a positive integer reads as "the whole
    transcript", which is what a hub from before the parameter gets.
    """
    try:
        wanted = int(request.query.get("max_messages", "0"))
    except (TypeError, ValueError):
        return 0
    return min(wanted, _GUARDED_TAIL_MAX_MESSAGES) if wanted > 0 else 0


def _search_excluding_incognito(
    log: ConversationLog,
    q: str,
    limit: int,
    folders: FolderScope | None = None,
    may_read: Callable[[str], bool] | None = None,
    window: int = 0,
) -> SearchRows:
    """Ranked search rows with every restricted session excluded, judged under lock.

    The ranking's own snippet is read OUTSIDE the transcript lock, so a line
    tightened between the metadata snapshot and that read could ship a restricted
    session's excerpt. Here each returned row is re-judged against its ON-DISK
    line and its snippet re-read under ONE ``_locked`` hold, so the privacy
    contract and the content are one incarnation; a restricted or unreadable line
    drops the row (fails closed), and a busy lock drops it too ("cannot vouch").
    Restricted rows are excluded BEFORE the limit is applied, so a restricted
    match cannot hide an eligible one behind it: the ranking is asked for its
    WHOLE bounded scan window (:func:`search_candidate_cap`, the same pull the local
    ``search_chat_history`` tool makes before it filters), not a multiple of the
    caller's limit, because any smaller window is a number of restricted matches
    above which an eligible one goes silently missing. The ranking slices to that
    window before any row here is seen, so the exclusion cannot be pushed into it
    without a mode filter inside the ranking. Blocking file IO; call it off the loop.

    A row the meaning leg found (``match == "meaning"``) keeps its chunk snippet:
    the ranking already read it under the transcript lock through the derivation
    guard, and the keyword extractor would centre it on a word the chunk need not
    hold. The row is still re-judged here like any other.

    *may_read* narrows the rows further: asked of a row's key in that same lock hold, so
    what it reads of the file is the incarnation the snippet comes from.
    """
    from kiro_crew.history_search import EXCERPT_LATER, same_chat, split_title_scope
    from kiro_crew.search_shown_text import WITHHELD, rules_added

    added = rules_added()  # an excerpt then costs a read of the chat: only for rows kept
    # Restricted rows are dropped below, so they take no window slot either.
    candidates = log.search_sessions(
        q,
        search_candidate_cap(q),
        snippets=EXCERPT_LATER if added else True,
        folders=folders,
        window=window,
        visible_only=True,
    )
    # The snippet looks for what the ranking searched: a leading ``title:`` term
    # only narrows the window (``search_sessions``), so it is not a content needle.
    scope = split_title_scope(q)
    snippet_q = scope.rest if scope is not None else q
    # The counts describe the scan, not this filter, so they carry over as-is.
    out = SearchRows(
        searched=getattr(candidates, "searched", 0),
        eligible=getattr(candidates, "eligible", 0),
        semantic=getattr(candidates, "semantic", None),
        start=getattr(candidates, "start", 0),
        size=getattr(candidates, "size", 0),
    )
    for row in candidates:
        if len(out) >= limit:
            break
        key = row.get("key", "")
        if is_incognito_transcript(row.get("memory_mode")):
            continue
        try:
            with log._locked(key):
                if transcript_withholds_derivation(log, key):
                    continue
                if may_read is not None and not may_read(key):
                    continue
                if row.get("match") == "meaning":
                    snippet = row.get("snippet") or ""
                else:
                    snippet = log._content_snippet(key, snippet_q) if row.get("snippet") else ""
                if snippet and added and not same_chat(log, row):
                    snippet = WITHHELD
        except HistoryLockTimeout:
            out.held.append(key)
            continue
        if snippet:
            row["snippet"] = snippet
        else:
            row.pop("snippet", None)
        out.append(row)
    return out


async def api_session_detail(request: web.Request) -> web.Response:
    """GET /api/sessions/{key} — return messages for a session.

    ``?exclude_incognito=1`` (opt-in) refuses an incognito/temporary transcript,
    returning ``[]``. The crew-scoped read proxy (``crew=`` on get_chat_session)
    sets it so a remote agent cannot read a marked session that the local
    get_chat_session also refuses (EB-7b). The dashboard's own click-through does
    NOT set it, so its behavior is unchanged.

    With ``max_messages=N`` that arm answers only the newest N rows a recall reads
    (``REPLAY_ROLES`` less a steered wake, role and content), which is all the
    hub's crew read keeps.
    It is then the read the local get_chat_session makes (``derive_recent``), so a
    long transcript costs its last rows and not its whole length.

    That arm reads through the DERIVATION seam (``derive_messages``, or
    ``derive_recent`` for a counted read), like the
    local get_chat_session: the on-disk line is validated with the rows under one
    lock hold, so a writer tightening the line cannot land between the check and
    the read, and a restricted line answers ``[]``. A busy transcript lock, and a
    line that cannot be READ (nothing about its privacy was measured, so the
    seam raises ``TranscriptBusy`` for it), are "cannot vouch right now",
    answered 503 rather than ``[]`` so the caller does not mistake a retryable
    state for an empty conversation; both fail closed, neither ships rows.
    It sits AFTER the app-scope gate so an app caller keeps its own ownership
    answer, and the ``exclude_incognito`` arm applies to the owner's read alone.

    Every 200 the arm answers carries ``INCOGNITO_EXCLUDED_HEADER``. That header is
    the peer's proof that it UNDERSTOOD the parameter: a gateway from before this
    arm existed ignores an unknown query parameter and serves the marked transcript
    through the plain read below, with no header. The crew read on the hub
    (``handlers_instances_crew_reads``) refuses a reply without it, so the exclusion
    is enforced by the reader and not merely honored by the peer. The body
    shape is unchanged (a bare message array), so the dashboard's own click-through
    and every existing reader of this route are unaffected.
    """
    state: DashboardState = request.app["state"]
    key = request.match_info["key"]
    refusal = await _app_transcript_refusal(request, state, key, "session_detail")
    if refusal is not None:
        return refusal
    if not state.conversation_log:
        return web.json_response([])
    log = state.conversation_log
    request_app = str(request.get("app") or "")
    if not request_app and _wants_incognito_excluded(request):
        # Off the loop for the same reason as the read_messages call below: the
        # seam stats the transcript, parses its first line and reads the rows,
        # all blocking file IO, and every other conversation_log read in this
        # module is already wrapped. Doing it inline stalled every other request
        # for the duration — on the one path a remote agent can reach.
        tail = _guarded_tail_wanted(request)
        try:
            if tail:
                # The read the local get_chat_session makes: the newest recall rows
                # from the end of the file, so the cost follows the count asked
                # for and not the transcript's size.
                guarded = await asyncio.to_thread(log.derive_recent, key, tail, REPLAY_ROLES)
            else:
                guarded = rows_without_tool_data(
                    await asyncio.to_thread(log.derive_messages_full, key)
                )
        except TranscriptBusy:
            # Before TranscriptWithheld: Busy is its subclass, and a busy lock is
            # "cannot vouch right now", not a refusal.
            return web.json_response(
                {"error": "transcript is being written; retry", "code": "transcript_busy"},
                status=503,
            )
        except TranscriptWithheld:
            return web.json_response([], headers={INCOGNITO_EXCLUDED_HEADER: "1"})
        except (UnicodeDecodeError, OSError):
            return _detail_corpus_unreadable(key)
        return web.json_response(guarded, headers={INCOGNITO_EXCLUDED_HEADER: "1"})
    if request_app:
        # Re-judged with the read under one lock hold: the check above is a
        # snapshot a same-key delete and recreate can outlive.
        try:
            messages = await asyncio.to_thread(_app_owned_messages, log, request_app, key)
        except HistoryLockTimeout:
            return _app_transcript_busy()
        except (UnicodeDecodeError, OSError):
            return _detail_corpus_unreadable(key)
        if messages is None:
            return _app_not_found(
                request_app, "session_detail", f"session={key}", _NOT_TRANSCRIPT_OWNER
            )
        _audit_app_allow(request_app, "session_detail", f"session={key}")
        return web.json_response(rows_without_tool_data(messages))
    # read_messages() opens and parses the transcript on a cache miss, which for
    # the multi-MB sessions a long-lived store accumulates is 100-300 ms of
    # blocking file IO — on the event loop, stalling every other request. Off the
    # loop, like every other conversation_log read of the session routes
    # (list_sessions, get_metadata, session_mtime, search_sessions, delete_session).
    # The whole conversation: size rotation's archived head, then the live rows,
    # under one lock hold. A lock timeout raises ``HistoryLockTimeout``, an archive
    # that cannot be listed ``OSError``.
    from kiro_crew.history_files import transcript_lock_stems

    def _whole_transcript() -> list[dict]:
        # Unlocked first, so no lock sidecar is created for a session that is not there.
        if not log.has_log(key):
            return []
        with log.locked_stems(transcript_lock_stems(key)):
            # Again in the hold: a retired transcript leaves its archive, which alone is no chat.
            return log._read_messages_with_rotated_head(key) if log.has_log(key) else []

    try:
        messages = await asyncio.to_thread(_whole_transcript)
    except HistoryLockTimeout:
        return web.json_response(
            {"error": "transcript is being written; retry", "code": "transcript_busy"},
            status=503,
        )
    except (UnicodeDecodeError, OSError):
        return _detail_corpus_unreadable(key)
    return web.json_response(rows_without_tool_data(messages))


def _detail_corpus_unreadable(key: str) -> web.Response:
    """The 503 for a transcript (or its archive) that cannot be read, so no shorter list is served."""
    # Imported here so the sessions facade does not mirror one more public name.
    from kiro_crew.dashboard.chat_utils import history_corpus_unreadable

    logger.warning("session detail: transcript %s or its archive cannot be read", key)
    return history_corpus_unreadable()


def _session_meta_row(log: ConversationLog, request_app: str, key: str) -> dict | None:
    """The ``GET /api/sessions`` row for the ONE transcript *key* names, else None.

    *key* may be a transcript stem (``dashboard_chat-7-<ts>``) or the slot key a
    chat link carries (``chat-7-<ts>``), whose transcript lives under its
    ``dashboard:`` key. A cron tab's name maps to the session it shows: the
    job's ``cron-<job>`` to ``cron:<job>`` and a run's own ``cron-<job>-<run>``
    (:func:`~kiro_crew.session_surface.cron_tab_name`) to ``cron:<job>:<run>``,
    both through :func:`slot_transcript_key`, which matches a minted job id, so a
    tab merely named ``cron-foo-bar`` keeps its own transcript. Each spelling is
    checked directly, with no directory
    scan: a stat and the cached first line, plus, for a transcript with no
    title on that line, the bounded title fallback ``list_sessions`` reads (its
    first 20 lines). The rest of the transcript is never read. An app caller sees
    only a transcript it owns, the same rule every other ``/api/sessions*`` read
    applies, and the verdict and the row are read under one hold of that
    transcript's lock, so a same-key delete and recreate cannot land between
    them. Blocking file IO; call it off the event loop. A lock timeout raises
    ``HistoryLockTimeout``.
    """
    from kiro_crew.dashboard.chat_utils import slot_transcript_key

    for candidate in dict.fromkeys((key, slot_transcript_key(key))):
        if not log.has_log(candidate):
            continue
        if not request_app:
            rows = log.list_sessions(keys=(candidate,))
            if rows:
                return rows[0]
            continue
        # Unlocked first, so no lock sidecar is created for a key the app has no
        # claim on; then again with the read, under the lock.
        if not _app_owns_transcript(log, request_app, candidate):
            continue
        with log._locked(candidate):
            if not _app_owns_transcript(log, request_app, candidate):
                continue
            rows = log.list_sessions(keys=(candidate,))
        if rows:
            return rows[0]
    return None


async def api_session_meta(request: web.Request) -> web.Response:
    """GET /api/sessions/{key}/meta: one session's key and title, or 404 when it has none.

    The cheap per-key probe a chat link needs to tell "this session exists on
    disk" from "no such session" without paging the whole list or reading the
    whole transcript (see :func:`_session_meta_row` for what it reads). ``key`` in the body is the transcript stem, which is what a
    resume takes. A missing key, and for an app caller a transcript it does not
    own, both get the uniform 404, so the answer reveals nothing beyond what
    ``GET /api/sessions`` does.
    """
    state: DashboardState = request.app["state"]
    key = request.match_info["key"]
    request_app = str(request.get("app") or "")
    log = state.conversation_log
    row = None
    if log is not None:
        try:
            row = await asyncio.to_thread(_session_meta_row, log, request_app, key)
        except HistoryLockTimeout:
            return _app_transcript_busy()
    if row is None:
        if request_app:
            return _app_not_found(
                request_app, "session_meta", f"session={key}", _NOT_TRANSCRIPT_OWNER
            )
        from kiro_crew.dashboard.chat_handlers import _slot_not_found

        return _slot_not_found()
    if request_app:
        _audit_app_allow(request_app, "session_meta", f"session={key}")
    return web.json_response({"key": row.get("key", key), "title": row.get("title", key)})


#: Rows the Older Sessions preview shows: the newest page of the transcript.
SESSION_PREVIEW_LIMIT = 200


def _preview_read(log: ConversationLog, key: str) -> tuple[dict, list[dict], bool]:
    """*key*'s metadata, its newest ``SESSION_PREVIEW_LIMIT`` rows and whether older rows exist.

    Blocking file IO. The metadata and the rows come from one revision of the
    chain. The read takes the indexed reader's ``limit=0`` probe revision, reads
    the metadata, then reads the page with ``expected_revision`` set to that
    probe, so a write between the two reads raises ``TranscriptRevisionChanged``.

    The page is the newest ``SESSION_PREVIEW_LIMIT`` rows of the LIVE chain, one
    indexed page read. No rotate segment is opened and no whole transcript is
    read, so a long rotated session costs what a short one does. The rows that size
    rotation archived are older than the live rows, so ``has_more`` is true when
    the page has older live rows or ``archived_prefix.count`` is not 0; ``None``
    (a later chain member rotated, or the record cannot vouch) counts as older
    rows. ``count`` raises ``OSError`` for an archive it cannot list, which the
    route answers as a retryable 503.

    The corpus order is each member's archived rows, then its live rows. When a
    chain member after the first rotated, a live page reaching back past that
    member's first live row would skip its archived rows with no sign of the
    gap. ``ConversationLog.chain_rotated_cut`` gives that row's index, counted at
    the probe revision, and the page is cut there with ``has_more`` true.

    The page then honours the transcript's display floor as Resume does. The
    floor comes from the metadata read at the probe, so a floor written after
    the page read cannot clip that page. ``clip_to_floor`` is the rule
    ``chat_history_search`` applies. A cron tab's fresh reopen hides the rows
    stamped at or before it, and ``has_more`` is false once the page meets it.
    A page holding no hidden row meets the floor when the one row before it is
    hidden, which is exact: the floor hides every row up to the last one stamped
    at or before it, and the page holds none. That row is one pinned
    ``limit=1`` page read. It is not read when the page starts at row 0 or at
    the gap cut, whose older rows are archived and unread, so ``has_more`` stays
    true there even if the floor hides all of them. The floor is read with *key*
    as given. The Older Sessions row carries the file stem (``cron_<job>``),
    which names the same file as ``cron:<job>``, so no key prefix is tested.

    The indexed reader refuses a row past the record cap or one holding a
    boundary only ``str.splitlines()`` honours (an ``UnreadableRecord``), and that
    refusal is deterministic for the bytes on disk. The route answers it as an
    unreadable corpus. Resume still opens such a session, because slot detail
    answers the same refusal with its full reader.
    """
    from kiro_crew.dashboard import archived_prefix
    from kiro_crew.dashboard.display_floor import DISPLAY_FLOOR_KEY, clip_to_floor

    probe = log.read_messages_chained_page(key, limit=0).revision
    meta = log.get_metadata(key)
    page = log.read_messages_chained_page(key, limit=SESSION_PREVIEW_LIMIT, expected_revision=probe)
    rows, start = page.messages, page.next_before
    has_more = page.has_more
    archived = archived_prefix.count(log, key)
    if archived != 0:
        has_more = True
    cut = 0
    if archived is None:
        cut = log.chain_rotated_cut(key, expected_revision=probe)
        if start < cut:
            rows, start, has_more = rows[cut - start :], cut, True
    floor = meta.get(DISPLAY_FLOOR_KEY)
    if isinstance(floor, str) and floor:
        rows, start, reached = clip_to_floor(rows, start, floor)
        if not reached and start > 0 and start != cut:
            before = log.read_messages_chained_page(
                key, limit=1, before=start, expected_revision=probe
            ).messages
            reached = bool(before) and clip_to_floor(before, start - 1, floor)[2]
        if reached:
            has_more = False
    return meta, rows, has_more


def _session_preview_payload(log: ConversationLog, key: str) -> dict | None:
    """The preview answer for *key*, or None when no transcript exists.

    Blocking file IO; call it off the event loop. ``_prepare_messages`` is the
    render a resumed tab gets: display redaction, the blocked-link records and the
    wire shape. ``live_child`` is empty because a closed session has no ACP child,
    which also withdraws an OAuth banner recorded for a child that is gone.
    Nothing here writes the transcript or its metadata, and no slot or process is
    made.
    """
    from kiro_crew.dashboard.chat_utils import _prepare_messages, _redact_for_display

    if not log.has_log(key):
        return None
    meta, rows, has_more = _preview_read(log, key)
    # A delete after the check above and before the probe reads as a stable,
    # empty revision, so the answer would be an empty preview of a gone session.
    if not log.has_log(key):
        return None
    workspace = meta.get("workspace")
    title = meta.get("title")
    return {
        "key": key,
        # A stored title can be model-written text, so it gets the display
        # redaction the rows beside it get.
        "title": _redact_for_display(title) if isinstance(title, str) else "",
        "messages": _prepare_messages(
            rows,
            False,
            live_child="",
            workspace=workspace if isinstance(workspace, str) and workspace else None,
        ),
        "has_more": has_more,
    }


async def api_session_preview(request: web.Request) -> web.Response:
    """GET /api/sessions/{key}/preview: the newest page of a stored session, read-only.

    The Older Sessions preview reads this instead of resuming, because a resume
    clears the transcript's ``closed`` flag and publishes a live tab. Answers
    ``{key, title, messages, has_more}``. ``GET /api/sessions/{key}`` keeps its bare
    message array for every caller, so this is a separate route.

    An owner surface: the module guard refuses a private member and a non-owner
    dashboard session, and an app token gets the uniform 404 here, because the
    preview is the owner's own dashboard read and no app owns it. With no
    conversation log the answer is 400 ``no_conversation_log``: an empty array is
    not a page the dialog can draw. A transcript that changes during the read
    answers the retryable 503 ``transcript_changed``, and the dialog's Try again
    is the retry.
    """
    state: DashboardState = request.app["state"]
    key = request.match_info["key"]
    request_app = str(request.get("app") or "")
    if request_app:
        return _app_not_found(request_app, "session_preview", f"session={key}", "owner-only route")
    log = state.conversation_log
    if log is None:
        return web.json_response(
            {"error": "no conversation log", "code": "no_conversation_log"}, status=400
        )
    from kiro_crew.dashboard.chat_utils import history_corpus_unreadable
    from kiro_crew.history_projection import TranscriptRevisionChanged
    from kiro_crew.jsonl_util import UnreadableRecord

    try:
        payload = await asyncio.to_thread(_session_preview_payload, log, key)
    except TranscriptRevisionChanged:
        return web.json_response(
            {"error": "transcript changed while reading", "code": "transcript_changed"},
            status=503,
        )
    except (UnicodeDecodeError, RecursionError, ValueError, OSError, UnreadableRecord):
        # Undecodable bytes, a row nested past the parser's depth, a row
        # ``json.loads`` refuses, a row the indexed reader cannot frame, an
        # archive that cannot be listed, a lock that timed out, or a transcript
        # deleted during the read: a shorter page would hide rows, so answer the
        # corpus 503 the slot detail answers. Resume stays open in the dialog.
        # After a delete, Try again finds no transcript and gets the 404.
        logger.warning("session preview could not read %s", key, exc_info=True)
        return history_corpus_unreadable()
    if payload is None:
        return web.json_response(
            {"error": "session not found", "code": "session_not_found"}, status=404
        )
    return web.json_response(payload)


async def api_session_archive_list(request: web.Request) -> web.Response:
    """GET /api/session/archive?key=... — list archive files for a session key."""
    from typing import Any

    from kiro_crew.history import _archive_dir, _safe_key
    from kiro_crew.history_files import archive_segment_split, archive_segments_of

    key = request.query.get("key", "").strip()
    adir = _archive_dir()
    if not await asyncio.to_thread(adir.exists):
        return web.json_response({"archives": []})

    def _collect() -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        paths = archive_segments_of(adir, _safe_key(key)) if key else adir.glob("*.jsonl")
        for p in paths:
            try:
                st = p.stat()
            except OSError:
                continue
            # {safekey}__{stamp}.jsonl, split at the LAST delimiter: a safekey may
            # hold one, so <key>__more's segments also carry the <key>__ prefix.
            safekey, stamp = archive_segment_split(p.stem) or (p.stem, "")
            items.append(
                {
                    "name": p.name,
                    "key": safekey,
                    "stamp": stamp,
                    "size": st.st_size,
                    "mtime": st.st_mtime,
                }
            )
        items.sort(key=lambda x: x["mtime"], reverse=True)
        return items

    items = await asyncio.to_thread(_collect)
    return web.json_response({"archives": items})


async def api_session_archive_read(request: web.Request) -> web.Response:
    """GET /api/session/archive/{name} — read a single archive file as JSONL text."""
    name = request.match_info.get("name", "")
    if not name.endswith(".jsonl"):
        return web.json_response({"error": "invalid archive name"}, status=400)
    adir = await asyncio.to_thread(_archive_dir().resolve)
    try:
        resolved = await asyncio.to_thread((adir / name).resolve)
    except (OSError, RuntimeError, ValueError):
        return web.json_response({"error": "invalid archive name"}, status=400)
    # Canonical path check: file must be a direct child of the archive dir.
    if resolved.parent != adir:
        return web.json_response({"error": "invalid archive name"}, status=400)

    def _read_capped(p: Path, limit: int = 250_000) -> str:
        # What the owner's Crew API alone reads of a row is taken out before the rows are
        # counted. It is a small part of a row, so twice the limit is enough to read.
        with p.open(encoding="utf-8", errors="surrogateescape") as f:
            data = f.read(2 * limit)
        data = "".join(line_without_tool_data(line) for line in io.StringIO(data))[:limit]
        # Truncate at last newline to keep NDJSON valid.
        if len(data) == limit:
            nl = data.rfind("\n")
            if nl > 0:
                data = data[: nl + 1]
        data.encode("utf-8")  # Raises for damage in what is served, not past it.
        return data

    try:
        raw = await asyncio.to_thread(_read_capped, resolved)
    except FileNotFoundError:
        return web.json_response({"error": "not found"}, status=404)
    except (OSError, UnicodeError) as exc:
        logger.warning("Failed to read archive %s: %s", name, exc)
        return web.json_response({"error": "unreadable archive"}, status=422)
    # Archives contain LLM output; redact credentials and exfiltration URLs before serving.
    redacted = await asyncio.to_thread(lambda: redact(raw))
    return web.Response(text=redacted, content_type="application/x-ndjson")


# Every ``api_session*`` handler is an owner surface, so a private member's
# internal call is refused before it runs (audit label = handler name). The
# history is the owner's own conversation, so a non-owner dashboard session (a
# channel allowlist link, same empty app claim) is refused too.
guard_owner_surface_routes(
    globals(),
    prefix="api_session",
    member_scoped=frozenset(),
    dashboard_owner_only=True,
)
