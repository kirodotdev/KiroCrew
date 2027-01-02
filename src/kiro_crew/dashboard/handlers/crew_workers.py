"""A Crew Mode root's workers: list them, and type into one as the person.

A crewmate (mate) thread is answered as a root too, by its own ``mate_root`` stamp
(``crew_mode.MATE_ROOT_FIELD``), so its sessions are read without any ``crew_root``
rule firing for them; a mate's list answer names ``root_kind: "mate"``. The gate is
the same for both kinds of root.

``GET /api/chat/slots/{slot}/crew-workers`` lists every session the root dispatched,
directly or through another worker (``crew_mode.stamp_rows`` decides who is whose).
``POST /api/chat/slots/{slot}/crew-workers/{worker}/steer`` delivers the person's text
into one of them: it cuts into the worker's running turn when it can, and otherwise
queues for its next one, through the same delivery helpers the composer's own Steer
uses, so the worker's transcript shows it as the person's own message.

Both are the side panel's, so both take the gate the root session's own dashboard
read takes: app tokens are answered 404 and the caller must be the dashboard owner.
Neither can reach a session outside the named root's own tree: the worker must be
stamped with that root. The list and the timeline also answer a CLOSED known root
(``crew_mode.known_roots``) from saved data, so a reload under a closed conductor
still reads; steer and the approval card need a live Crew Mode root.

A queued steer is recorded when the drain delivers it, on either route
(``crew_steer.mark_crew_steer``); a delivered one at once.

The list read keeps, per root, what only moves with the session tree or a ledger
write: the closed workers, their titles and every ledger store's facts. The live rows
are read fresh each time, so an unchanged world costs the live rows and nothing else.
"""

from __future__ import annotations

import asyncio
import itertools
import json
import logging
import os
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Iterable, Mapping
from typing import Any, NamedTuple

from aiohttp import web

from kiro_crew import crew_mode, history_archive_tail
from kiro_crew.dashboard import session_approvals
from kiro_crew.dashboard.conditional_get import conditional_json_response
from kiro_crew.dashboard.crew_pause_jobs import pause_stops
from kiro_crew.dashboard.deny_override import DENY_OVERRIDE_ACTIONS
from kiro_crew.dashboard.handlers._shared import require_owner_dashboard_request
from kiro_crew.dashboard.handlers.crew_worker_status import (  # noqa: F401
    GROUP_APPROVAL,
    GROUP_DONE,
    GROUP_WAITING,
    GROUP_WITH_CONDUCTOR,
    GROUP_WORKING,
    STATUS_ASKING,
    STATUS_CLOSED,
    STATUS_IDLE,
    STATUS_NEEDS_APPROVAL,
    STATUS_WORKING,
    _group,
    _looping,
    _progress_of,
    _report_answered,
    _status,
)
from kiro_crew.dashboard.handlers.members import _deny_app_caller
from kiro_crew.dashboard.session_activity import session_activity
from kiro_crew.dashboard.slot_projection import summary_rows
from kiro_crew.dashboard.slot_row_memo import is_posted_note_row
from kiro_crew.preview_text import strip_markdown_preview

logger = logging.getLogger(__name__)


def _bad(code: str, message: str, status: int = 400) -> web.Response:
    return web.json_response({"error": message, "code": code}, status=status)


async def _gate(request: web.Request, operation: str) -> web.Response | None:
    denied = await _deny_app_caller(request, operation)
    if denied is not None:
        return denied
    return await require_owner_dashboard_request(request, operation)


async def _stamped_rows(state: Any) -> list[dict[str, Any]]:
    """Every live slot's row, stamped with its Crew Mode root and worker fields.

    Yielding pass: with a few hundred open sessions a synchronous pass holds the
    loop past the stall budget, and the stall alarm restarts the gateway.

    The bare audience: these routes are owner-only and send no source link, so
    the pass decides no chip status for anyone. The dashboard-user audience would
    write a public-status SEL row per link for a non-owner who never asked.
    """
    return list(await state.serialize_slots_yielding())


#: The two kinds of root these routes answer: a Crew Mode conductor, and a crewmate
#: (mate) thread (``crew_mode.MATE_ROOT_FIELD``). A mate root is read through its own
#: stamps, so no ``crew_root`` rule fires for a mate's sessions.
ROOT_KIND_CREW = "crew"
ROOT_KIND_MATE = "mate"


def _root_row(rows: list[dict[str, Any]], root: str) -> dict[str, Any] | None:
    """*root*'s live row when it is a Crew Mode root or a mate thread, else ``None``."""
    return _live_root(rows, root)[1]


def _live_root(rows: list[dict[str, Any]], root: str) -> tuple[str, dict[str, Any] | None]:
    """``(kind, row)`` of live root *root*, ``("", None)`` when it is no live root.

    A mate thread is a root when the slot frame's own walk recorded it as one
    (``crew_mode.known_mate_roots``, set by ``stamp_rows`` in the same read).
    """
    for row in rows:
        if row.get("key") != root:
            continue
        if row.get(crew_mode.ROOT_FIELD):
            return ROOT_KIND_CREW, row
        if row.get("mode") == crew_mode.MATE_SLOT_MODE and root in crew_mode.known_mate_roots():
            return ROOT_KIND_MATE, row
        return "", None
    return "", None


def _closed_root_kind(state: Any, root: str) -> str:
    """The kind of CLOSED known root *root* (its tab gone), ``""`` when it is none."""
    if not root or root in (getattr(state, "_slots", None) or {}):
        return ""
    if root in crew_mode.known_roots():
        return ROOT_KIND_CREW
    if root in crew_mode.known_mate_roots():
        return ROOT_KIND_MATE
    return ""


def _tree_workers(rows: Iterable[Mapping[str, Any]], root: str) -> list[Mapping[str, Any]]:
    """*root*'s live sessions by its own stamp: ``crew_root`` for a Crew Mode root,
    ``mate_root`` for a mate thread. A key is a root of one kind only."""
    rows = list(rows)
    return crew_mode.workers_of(rows, root) or crew_mode.mate_workers_of(rows, root)


async def bot_sessions(state: Any, root: str) -> list[str]:
    """The slot keys of the Bot's chat *root*, also once it is closed, and of its workers."""
    crew_mode.note_mate_root(root)
    return [root, *(str(row.get("key")) for row in _tree_workers(await _stamped_rows(state), root))]


def _dispatcher_of(row: Mapping[str, Any]) -> str:
    """The row's direct dispatcher, from whichever tree stamped it."""
    return str(
        row.get(crew_mode.DISPATCHER_FIELD) or row.get(crew_mode.MATE_DISPATCHER_FIELD) or ""
    )


def _not_root() -> web.Response:
    return _bad(
        "not_crew_mode_root", "this session is not a conductor mode root or a Bot", status=404
    )


class LedgerFacts(NamedTuple):
    """What a worker's ledger item on its root says: id, the card's line, and the
    item's own progress (``done``, ``with_conductor`` or ``""`` when it says neither).

    ``title`` is the item's redacted title: the task itself, never a report on it.
    An item placed on a remote crew also names that crew's instance id (``crew``),
    the ledger it sits on (``board``) and the work item itself (``work_item``), which the
    shared remote readers take. ``terminal`` says the item itself is closed
    (accepted, rejected or abandoned); a ``done`` report alone leaves it open."""

    item: str = ""
    line: str = ""
    progress: str = ""
    crew: str = ""
    board: str = ""
    title: str = ""
    work_item: Any = None
    terminal: bool = False


#: Ledger facts for a worker with no item on its root's ledger.
NO_LEDGER = LedgerFacts()


def _last_activity(row: Mapping[str, Any]) -> str:
    for field in ("last_turn_ts", "last_ts", "last_activity_ts", "created"):
        value = row.get(field)
        if isinstance(value, str) and value:
            return value
    return ""


def _closed_workers(root: str, live: set[str]) -> list[str]:
    """Slot keys the crew log says *root* dispatched whose tabs are gone.

    Read from the session tree's in-memory fold, which never touches disk, and only
    once it is seeded for the store in use: an unseeded tree folds nothing and would
    report no closed worker, which is what the list then shows.
    """
    try:
        from kiro_crew.crew_log.session_tree_projection import projection

        tree = projection()
        if not tree.seeded_for_current_store:
            return []
        nodes = tree.nodes()
    except Exception:
        logger.debug("crew workers: no session tree for closed workers", exc_info=True)
        return []
    closed: list[str] = []
    for slot, node in nodes.items():
        if slot in live or slot == root:
            continue
        seen = {slot}
        current: Any = node
        while current is not None and not current.cycle:
            parent = current.parent_slot
            if not parent or parent in seen:
                break
            if parent == root:
                closed.append(slot)
                break
            seen.add(parent)
            current = nodes.get(parent)
    return sorted(closed)


#: How long a kept answer is trusted without being read again: a closed worker's
#: title, a ledger read under an unmoved change mark. Only this process's writes move
#: a mark, so this bounds what a store written elsewhere (a CLI sweep) can leave stale.
#: Each store's read keeps its own age, so an aged root entry hands its stores on and
#: only a store read longer ago than this is checked again (:func:`_board_reader`).
CACHE_MAX_AGE_SECS = 300.0
#: Roots whose answers are kept at once, least recently read dropped first.
CACHE_ROOTS = 64
#: The most sessions one root's kept answer may cover (closed workers, titles, crew
#: members). A root past it is answered in full but nothing of it is kept, so kept
#: memory stays under ``CACHE_ROOTS * CACHE_ROOT_SESSIONS`` sessions' facts.
CACHE_ROOT_SESSIONS = 10_000
#: The longest closed-worker title or agent name kept; a longer one is read each time.
CACHE_TITLE_CHARS = 512
#: The most closed workers one list answer carries, newest first, unless the request
#: asks for more (``?closed_limit=``). A root's closed workers only ever grow, so the
#: answer names how many it left out (``closed_omitted``) instead of growing with them.
CLOSED_WORKERS_PAGE = 200


class _Board(NamedTuple):
    """One crew store's kept read (:func:`_board_reader`)."""

    #: The store's change mark before the read.
    mark: int
    facts: dict[str, LedgerFacts]
    #: ``time.monotonic()`` before the read, or before the last stat that found the
    #: store still absent.
    read_at: float
    #: The store's directory was absent after the read, so an aged check is one stat.
    absent: bool


class _RootCache:
    """What one root's list read last, kept for the next read of an unchanged world."""

    def __init__(self, now: float) -> None:
        self.born = now
        #: ``(epoch, live_keys, closed, parents)``: the session tree's epoch the closed
        #: list was walked at (:func:`_tree_epoch`), the live keys it skipped, its
        #: answer, and the closed keys' creators. One tuple, so a concurrent read never
        #: pairs one walk's key with another's.
        self.walk: tuple[int, frozenset[str], list[str], dict[str, str]] | None = None
        #: ``(members, mark, items, read_at)``: the crew's merged ledger facts, the
        #: members they were read for, the newest change mark of any store before the
        #: read, and the oldest of its stores' read times, so it ages with them.
        self.ledger: tuple[tuple[str, ...], int, dict[str, LedgerFacts], float] | None = None
        #: Ledger slot key -> its kept read, for the crew's own stores only: rebuilt on
        #: every merge, so a store that left the crew is dropped. Handed on to the
        #: entry that replaces this one (:func:`_root_cache`): each read ages alone.
        self.boards: dict[str, _Board] = {}
        #: Closed key -> (title, agent), and the conversation log they were read from.
        self.log: Any = None
        self.titles: dict[str, tuple[str, str]] = {}


_cache_lock = threading.Lock()
_root_caches: "OrderedDict[str, _RootCache]" = OrderedDict()


def _reset_for_tests() -> None:
    with _cache_lock:
        _root_caches.clear()
        _tree_seen[:] = [None, 0]


def _root_cache(root: str) -> _RootCache:
    """*root*'s kept answer, a fresh one when there is none or it is too old."""
    now = time.monotonic()
    with _cache_lock:
        entry = _root_caches.get(root)
        if entry is None or now - entry.born > CACHE_MAX_AGE_SECS:
            fresh = _RootCache(now)
            if entry is not None:
                # Each store's read keeps its own age (:func:`_board_reader`), so the
                # stores are checked one by one rather than all read again.
                fresh.boards = entry.boards
            entry = _root_caches[root] = fresh
        _root_caches.move_to_end(root)
        while len(_root_caches) > CACHE_ROOTS:
            _root_caches.popitem(last=False)
        return entry


#: ``[the newest nodes() object seen, its epoch]``. The projection hands out the SAME
#: object until the tree changes, so a new object is a new epoch. Only this one slot
#: holds a tree; root entries keep the epoch.
_tree_seen: list[Any] = [None, 0]


def _tree_epoch() -> int | None:
    """The session tree's epoch, ``None`` when it is unseeded or unreadable."""
    try:
        from kiro_crew.crew_log.session_tree_projection import projection

        tree = projection()
        nodes = tree.nodes() if tree.seeded_for_current_store else None
    except Exception:
        return None
    if nodes is None:
        return None
    with _cache_lock:
        if nodes is not _tree_seen[0]:
            _tree_seen[0], _tree_seen[1] = nodes, _tree_seen[1] + 1
        return int(_tree_seen[1])


def _created_at() -> dict[str, int]:
    """Each session's creation time from the session tree's creation records, ``{}``
    when the tree cannot answer. In memory."""
    try:
        from kiro_crew.crew_log.session_tree_projection import projection

        return {slot: at for slot, (_by, at) in projection().created().items()}
    except Exception:
        logger.debug("crew workers: no creation times for closed workers", exc_info=True)
        return {}


def _closed_and_parents(
    entry: _RootCache, root: str, live_keys: frozenset[str]
) -> tuple[list[str], dict[str, str]]:
    """:func:`_closed_workers`, newest created first (a key with no creation record
    last), and the closed keys' ``crew_mode.persisted_parents``, walked again only
    when the session tree or the live keys changed. In memory."""
    epoch = _tree_epoch()
    walk = entry.walk
    if epoch is not None and walk is not None and walk[0] == epoch and walk[1] == live_keys:
        return walk[2], walk[3]
    closed = _closed_workers(root, set(live_keys))
    if closed:
        born = _created_at()
        # Stable: keys created at the same time keep the walk's key order.
        closed.sort(key=lambda key: born.get(key, 0), reverse=True)
    every = crew_mode.persisted_parents() if closed else {}
    parents = {key: every[key] for key in closed if key in every}
    if epoch is not None and len(closed) <= CACHE_ROOT_SESSIONS:
        entry.walk = (epoch, live_keys, closed, parents)
    else:
        entry.walk = None
    return closed, parents


def _closed_page(
    closed: list[str], limit: int, parents: dict[str, str], keep: Iterable[str]
) -> list[str]:
    """The newest *limit* of *closed* (newest first), every closed key in *keep*, and
    the closed leads above each of them up to the root, so a listed worker keeps its
    lead's row however old that lead is. In memory."""
    known, listed = set(closed), set()
    for key in [*closed[:limit], *keep]:
        while key in known and key not in listed:
            listed.add(key)
            key = parents.get(key, "")
    return [key for key in closed if key in listed]


def _board_reader(
    kept: dict[str, _Board], out: dict[str, _Board]
) -> Callable[[str], dict[str, LedgerFacts]]:
    """A one-store reader for :func:`_crew_ledger_items`: *kept*'s facts while the
    store's change mark has not moved and its read is younger than
    :data:`CACHE_MAX_AGE_SECS`, else a fresh read; every answer lands in *out*. An
    aged read of a store whose directory was absent costs one stat while it still is.
    BLOCKING on a miss."""
    from kiro_crew import session_ledger
    from kiro_crew.work_ledger import change_mark

    def read(key: str) -> dict[str, LedgerFacts]:
        ledger = session_ledger.ledger_key(key)
        # Read BEFORE the store: a write landing during the read moves the mark past
        # it, and one from another process lands after the read time.
        mark, now = change_mark(ledger), time.monotonic()
        hit = kept.get(ledger)
        if hit is not None and hit.mark == mark:
            if now - hit.read_at <= CACHE_MAX_AGE_SECS:
                out[ledger] = hit
                return hit.facts
            if hit.absent and not _store_present(ledger):
                out[ledger] = hit._replace(read_at=now)
                return hit.facts
        facts = _ledger_items(key)
        out[ledger] = _Board(mark, facts, now, not facts and not _store_present(ledger))
        return facts

    return read


def _store_present(ledger: str) -> bool:
    """Whether *ledger*'s work-ledger directory may exist: one unresolved stat.

    Only ``False`` is trusted: :func:`_board_reader` keeps an empty read on it. Any
    other answer, a live symlink included, reads the store through the board's seam,
    which keeps its own containment check. BLOCKING.
    """
    from kiro_crew import work_ledger

    try:
        os.stat(work_ledger._work_ledger_root() / work_ledger._store_name(ledger))
    except FileNotFoundError:
        return False
    except (OSError, ValueError):
        pass
    return True


def _cached_crew_ledger_items(
    entry: _RootCache, root: str, members: list[str]
) -> dict[str, LedgerFacts]:
    """:func:`_crew_ledger_items` with each store's read kept. BLOCKING on a miss.

    The merged answer is served again while no store was written here since, the
    members are the same and none of its reads aged; otherwise each store is read
    again only if its own mark moved or its own read aged.
    """
    from kiro_crew.work_ledger import last_change_mark

    if len(members) > CACHE_ROOT_SESSIONS:
        entry.boards, entry.ledger = {}, None
        return _crew_ledger_items(root, members)
    mark = last_change_mark()
    key = tuple(members)
    kept = entry.ledger
    if (
        kept is not None
        and kept[0] == key
        and kept[1] == mark
        and time.monotonic() - kept[3] <= CACHE_MAX_AGE_SECS
    ):
        return kept[2]
    boards: dict[str, _Board] = {}
    items = _crew_ledger_items(root, members, read=_board_reader(entry.boards, boards))
    if sum(len(board.facts) for board in boards.values()) > CACHE_ROOT_SESSIONS:
        # Stores whose items outnumber the budget (a long history of closed items).
        entry.boards, entry.ledger = {}, None
    else:
        oldest = min(board.read_at for board in boards.values())
        entry.boards, entry.ledger = boards, (key, mark, items, oldest)
    return items


def _cached_closed_titles(
    entry: _RootCache, state: Any, keys: list[str], live_keys: frozenset[str]
) -> dict[str, tuple[str, str]]:
    """:func:`_closed_titles` with each closed key's answer kept. BLOCKING on a miss.

    A key seen live is dropped from what is kept, so a worker reopened and closed
    again reads its title afresh.

    shortcut: a worker reopened, renamed and closed again between two reads keeps its
    old title until the entry ages out (:data:`CACHE_MAX_AGE_SECS`); hook the slot
    close if that ever matters.
    """
    if len(keys) > CACHE_ROOT_SESSIONS:
        entry.titles = {}
        return _closed_titles(state, keys)
    log = getattr(state, "conversation_log", None)
    if log is not entry.log:
        entry.log, entry.titles = log, {}
    titles = entry.titles
    for key in live_keys:
        titles.pop(key, None)
    missing = [key for key in keys if key not in titles]
    out = {key: titles[key] for key in keys if key in titles}
    if missing:
        out.update(_closed_titles(state, missing))
    # Only the keys asked for are kept, so a key that left the crew is dropped, and
    # only within the length cap: a longer title or agent is read fresh every time.
    entry.titles = {
        key: pair
        for key, pair in out.items()
        if len(pair[0]) <= CACHE_TITLE_CHARS and len(pair[1]) <= CACHE_TITLE_CHARS
    }
    return out


def _closed_titles(state: Any, keys: list[str]) -> dict[str, tuple[str, str]]:
    """Closed worker key -> (title, agent) from its saved session metadata. BLOCKING.

    A closed tab has no slot row, so its card would otherwise read "Untitled": the
    title and agent come from the conversation log's metadata for
    ``dashboard:<key>``, redacted like a live title. A key with no readable
    metadata falls back to the key's short form (``chat-3``) and no agent.
    """
    from kiro_crew.security import redact_credentials, redact_exfiltration_urls

    log = getattr(state, "conversation_log", None)
    out: dict[str, tuple[str, str]] = {}
    for key in keys:
        meta: Any = None
        if log is not None:
            try:
                meta = log.get_metadata(f"dashboard:{key}")
            except Exception:
                logger.debug("crew workers: no metadata for closed %s", key, exc_info=True)
        meta = meta if isinstance(meta, Mapping) else {}
        title = meta.get("title") if isinstance(meta.get("title"), str) else ""
        agent = meta.get("agent") if isinstance(meta.get("agent"), str) else ""
        if title:
            title, _ = redact_exfiltration_urls(title)
            title, _ = redact_credentials(title)
        out[key] = (title or _short_key(key), agent)
    return out


#: Rows read from a closed worker's saved transcript for its lane: the newest ones,
#: bounded like a live window, so a long-closed worker costs one bounded tail read.
CLOSED_LANE_ROWS = 2000


def _closed_rows(state: Any, key: str) -> list[dict[str, Any]] | None:
    """A closed worker's newest saved transcript rows, or ``None``. BLOCKING.

    ``None`` means no record: no conversation log, a read that failed, or a
    transcript with no row left (deleted or never written).
    """
    log = getattr(state, "conversation_log", None)
    if log is None:
        return None
    try:
        history_key = f"dashboard:{key}"
        rows = history_archive_tail.live_or_archived(
            log,
            history_key,
            lambda: log.read_messages_chained_tail(history_key, CLOSED_LANE_ROWS),
            # Each file's archived rows are newer than any row of the file before it.
            lambda: history_archive_tail.read_newest_first(
                log,
                history_key,
                lambda newest: list(itertools.islice(newest, CLOSED_LANE_ROWS))[::-1],
                chained=True,
            ),
            chained=True,
        )
    except Exception:
        logger.debug("crew timeline: no transcript for closed %s", key, exc_info=True)
        return None
    rows = [row for row in rows if isinstance(row, dict)]
    return rows or None


def _short_key(key: str) -> str:
    """``chat-3-1792540567`` -> ``chat-3``: the slot's number without its timestamp."""
    head, _, tail = key.rpartition("-")
    return head if head and tail.isdigit() and len(tail) >= 9 else key


def _ledger_items(root: str) -> dict[str, LedgerFacts]:
    """Worker slot key -> :class:`LedgerFacts` on *root*'s own ledger. BLOCKING.

    The line is the worker's latest report summary, else the item's title, through
    the board's egress redactor, as the board page shows them.

    Read through the board's seam (``work_ledger_board.task_records``), the one the
    store's identity boundary admits for gateway-owned readers: the root comes from
    server state, never from a request. Only the root's own ledger is read, so a
    worker bound by another worker's ledger shows no item. A root that owns no
    ledger has none to show.
    """
    from kiro_crew import session_ledger
    from kiro_crew.dashboard.handlers import work_ledger_board

    def redacted(text: str) -> str:
        # The markdown is stripped before the redaction, as _redacted_preview does, so
        # marks that split a credential cannot join it back after the redactor ran.
        value = work_ledger_board._redact_deep({"line": _markdown_line(text)}).get("line")
        return value[:WORKER_LINE_MAX] if isinstance(value, str) else ""

    board = session_ledger.ledger_key(root)
    out: dict[str, LedgerFacts] = {}
    remote: list[Any] = []
    for worker, item in _ledger_work_items(root, remote).items():
        out[worker] = LedgerFacts(
            item.item_id,
            redacted(item.summary or item.title),
            _progress_of(item, _report_answered(board, item)),
            title=redacted(item.title),
            terminal=bool(getattr(item, "is_terminal", False)),
        )
    for item in remote:
        # Keyed by the item, never by the peer's slot key: that key names no
        # session here, and a row the page could switch to must be a local one.
        out[REMOTE_KEY_PREFIX + item.item_id] = LedgerFacts(
            item.item_id,
            redacted(item.summary or item.title),
            _progress_of(item, _report_answered(board, item)),
            crew=str(item.worker_instance_id),
            board=board,
            title=redacted(item.title),
            work_item=item,
            terminal=bool(getattr(item, "is_terminal", False)),
        )
    return out


#: The key a remote crew's worker row carries: its ledger item, never a slot key.
REMOTE_KEY_PREFIX = "remote:"


def _ledger_work_items(root: str, remote: list[Any] | None = None) -> dict[str, Any]:
    """Worker slot key -> its work item on *root*'s own ledger, unredacted. BLOCKING.

    The item :func:`_ledger_items` summarizes: a worker with an old closed item and
    a new open one is the open one's. Read through the board's seam, as there.
    Items placed on a remote crew are left out of the answer and appended to
    *remote* when it is given.
    """
    from kiro_crew import session_ledger
    from kiro_crew.dashboard.handlers import work_ledger_board

    try:
        _record, items = work_ledger_board.task_records(session_ledger.ledger_key(root))
    except Exception:
        logger.debug("crew workers: no ledger for this root", exc_info=True)
        return {}
    from kiro_crew.work_ledger import TERMINAL_ITEM_STATES

    out: dict[str, Any] = {}
    open_for: set[str] = set()
    for item in items:
        # An item bound on a PEER crew names that crew's slot key, which can equal
        # a local one: it is never a local session's item.
        if getattr(item, "worker_instance_id", None):
            if remote is not None and item.item_id:
                remote.append(item)
            continue
        worker = session_ledger.ledger_key(item.worker_session_key or "")
        if worker and item.item_id:
            is_open = getattr(item, "state", "") not in TERMINAL_ITEM_STATES
            if worker in open_for and not is_open:
                continue
            if is_open:
                open_for.add(worker)
            out[worker] = item
    return out


def _crew_ledger_items(
    root: str,
    members: Iterable[str],
    read: Callable[[str], dict[str, LedgerFacts]] | None = None,
) -> dict[str, LedgerFacts]:
    """:func:`_ledger_items` for *root*'s whole crew. BLOCKING.

    *root*'s own ledger first, then each crew member's (a sub-conductor binds the
    sessions it dispatched on its own ledger), so a grandchild's report and item
    show where its conductor recorded them. Only ledgers owned by *root* or by a
    session in its crew (*members*, from the server's own stamps and lineage) are
    read, and an entry on *root*'s ledger wins over one further down. *read* reads
    one store (:func:`_ledger_items` unless given).
    """
    read = read or _ledger_items
    out = dict(read(root))
    for key in dict.fromkeys(members):
        if key and key != root:
            for worker, facts in read(key).items():
                out.setdefault(worker, facts)
    return out


#: The longest line a worker card shows; the card truncates it further to fit.
WORKER_LINE_MAX = 160


def _one_line(text: str) -> str:
    """*text*'s first non-empty line, markdown emphasis off, cut to the card's length."""
    for raw in text.splitlines():
        line = raw.strip().strip("*_`#> ").strip()
        if line:
            return line[:WORKER_LINE_MAX]
    return ""


def _markdown_line(text: str) -> str:
    """The first line of *text* that reads as text once its markdown is stripped."""
    for raw in text.splitlines():
        line = strip_markdown_preview(raw)
        # A line made only of mark characters says nothing, so the next one is read.
        if line.strip("*_`#> "):
            return line
    return ""


#: How a message another session delivered opens (``session_messaging``): the
#: relay's provenance line, or the server's defanged copy of a forged one.
_SEED_PREFIXES = ("[sent by session ", "[quoted: sent by session ")


def _is_seed(text: str) -> bool:
    return text.lstrip().startswith(_SEED_PREFIXES)


def _last_reply(slot: Any) -> str:
    """The newest assistant line in *slot*'s transcript, ``""`` when it has none.

    A system notice (``system_notices.is_system_notice``), such as the reload
    notice, is not the worker's reply, so it is skipped.

    The live window holds raw content, so the line goes through the same display
    redaction as the sidebar preview: its first line, markdown stripped, then
    redacted.
    """
    # circular import: chat_utils_display imports dashboard.state.
    from kiro_crew.dashboard.chat_utils_display import _redacted_preview
    from kiro_crew.dashboard.system_notices import is_system_notice

    for message in reversed(summary_rows(slot) if slot is not None else []):
        if (
            isinstance(message, Mapping)
            and message.get("role") == "assistant"
            and not is_system_notice("assistant", message.get("meta"))
        ):
            text = message.get("content")
            if isinstance(text, str) and text.strip():
                # The whole first line: _redacted_preview strips markdown,
                # redacts, and only then cuts, so a cut never splits a secret.
                first = next(line for line in text.splitlines() if line.strip())
                return _redacted_preview(first.strip(), WORKER_LINE_MAX)
    return ""


def _newest_line_is_note(slot: Any) -> bool:
    """Whether the row behind *slot*'s sidebar preview is a posted note.

    The preview counts a note (``slot_row_memo.summarize_rows``), but a note is
    not the worker's own line, so the card falls back to its last reply.
    """
    from kiro_crew.dashboard.system_notices import is_system_notice

    for message in reversed(summary_rows(slot) if slot is not None else []):
        if not isinstance(message, Mapping) or not message.get("content"):
            continue
        if is_posted_note_row(message):
            return True
        role = message.get("role")
        if role in ("user", "assistant") and not is_system_notice(role, message.get("meta")):
            return False
    return False


def _worker_line(row: Mapping[str, Any], ledger_line: str, slot: Any = None) -> str:
    """What a worker card says under its title: its task line, else its last reply.

    A message another session delivered (its seed or a steer) is not the worker's
    own line, so its newest assistant line stands in for it.
    """
    if ledger_line:
        return ledger_line
    last = row.get("last_message")
    if not isinstance(last, str):
        return ""
    if _is_seed(last) or _newest_line_is_note(slot):
        return _last_reply(slot)
    return _one_line(last)


def _remote_facts(state: Any, remote: list[tuple[str, LedgerFacts]]) -> dict[str, tuple[str, str]]:
    """Row key -> (crew display name, status) for remote rows. BLOCKING.

    The name is the instances registry's, else the instance id. The status comes
    from the readers the ledger read uses for the same item: liveness from
    ``work_ledger.remote_liveness`` and the pending approval from
    ``remote_ingest.remote_row_fields``. A closed item is ``closed`` whatever was
    last stored: ingest pulls open items only. No peer is called.
    """
    from kiro_crew import work_ledger
    from kiro_crew.dashboard.handlers.remote_ingest import remote_row_fields
    from kiro_crew.dashboard.handlers_instances_gate import _registry

    try:
        names = {str(i.id): str(i.name or "") for i in _registry(state).list()}
    except Exception:
        logger.debug("crew workers: instances registry unreadable", exc_info=True)
        names = {}
    out: dict[str, tuple[str, str]] = {}
    for key, facts in remote:
        item = facts.work_item
        running, closed = work_ledger.remote_liveness(facts.board, item) or (False, False)
        try:
            pending = bool(remote_row_fields(facts.board, item).get("pending_approval"))
        except Exception:
            logger.debug("crew workers: no remote state for %s", facts.item, exc_info=True)
            pending = False
        if item.is_terminal or closed:
            status = STATUS_CLOSED
        elif pending:
            status = STATUS_NEEDS_APPROVAL
        else:
            status = STATUS_WORKING if running else STATUS_IDLE
        out[key] = (names.get(facts.crew) or facts.crew, status)
    return out


def _wake_rows(state: Any, rows: list[dict[str, Any]], root: str, bot: str) -> list[dict[str, Any]]:
    """The turns apps woke Bot *bot* in (``crew_api_bot_wake_view``), as rows of its
    thread *root*: the running ones read from their live rows, then the ended ones."""
    from kiro_crew.dashboard import crew_api_bot_wake_view as wake_view

    if not bot:
        return []
    get_slot = getattr(state, "get_slot", None)
    keys = wake_view.live_keys(bot)
    live: dict[str, tuple[str, str, str]] = {}
    for row in rows:
        if row.get("key") not in keys:
            continue
        key = str(row.get("key"))
        live_slot = get_slot(key) if callable(get_slot) else None
        activity = session_activity(state, live_slot) if live_slot is not None else ()
        status = _status(row, activity)
        live[key] = (status, _group(status, ""), _last_activity(row))
    return wake_view.rows_for(bot, live, root)


async def api_crew_workers(request: web.Request) -> web.Response:
    """GET /api/chat/slots/{slot}/crew-workers -- one Crew Mode root's workers.

    Every live worker, the newest ``closed_limit`` closed ones
    (:data:`CLOSED_WORKERS_PAGE` by default), the closed ones with an open ledger item
    and the closed leads of those listed (:func:`_closed_page`); ``closed_omitted``
    counts the rest."""
    refused = await _gate(request, "crew_mode.workers")
    if refused is not None:
        return refused
    try:
        closed_limit = int(request.query.get("closed_limit", CLOSED_WORKERS_PAGE))
        if closed_limit < 0:
            raise ValueError(closed_limit)
    except ValueError:
        return _bad("invalid_closed_limit", "closed_limit must be a whole number, 0 or more")
    state = request.app["state"]
    root = request.match_info.get("slot", "")
    rows = await _stamped_rows(state)
    root_closed = False
    kind, root_row = _live_root(rows, root)
    if not kind:
        # A closed root (its tab gone, its saved session a known root) still has
        # workers: the list is read from saved data, and says so, so a worker page
        # reloaded under it keeps the root's name and the real state.
        kind = _closed_root_kind(state, root)
        if not kind:
            return _not_root()
        root_closed = True
    live = _tree_workers(rows, root)
    live_keys = frozenset(str(row.get("key")) for row in rows)
    # Closed workers, their titles and every ledger read are kept per root and read
    # again only when the session tree, the live keys or a store's change mark moved;
    # the live rows (status, title, line) are this read's own.
    cache = _root_cache(root)
    closed, parents = _closed_and_parents(cache, root, live_keys)
    items = await asyncio.to_thread(
        _cached_crew_ledger_items,
        cache,
        root,
        [*(str(row.get("key")) for row in live), *closed],
    )
    workers: list[dict[str, Any]] = []
    born = _created_at()
    get_slot = getattr(state, "get_slot", None)
    for row in live:
        key = str(row.get("key"))
        live_slot = get_slot(key) if callable(get_slot) else None
        activity = session_activity(state, live_slot) if live_slot is not None else ()
        status = _status(row, activity)
        facts = items.get(key, NO_LEDGER)
        item, line = facts.item, facts.line
        looping = status == STATUS_IDLE and _looping(key)
        workers.append(
            {
                "key": key,
                "title": str(row.get("title") or ""),
                "agent": str(row.get("agent") or ""),
                "status": status,
                "group": _group(status, facts.progress, looping, bool(row.get("interrupted"))),
                "last_activity": _last_activity(row),
                "created_at": born.get(key, 0),
                "ledger_item": item,
                "summary": _worker_line(row, line, live_slot),
                # What it was given to do, for its approval card: ``summary`` can be a
                # report about an earlier step.
                "task": facts.title,
                "created_by": str(row.get("created_by") or ""),
                "dispatched_by": _dispatcher_of(row),
                "approval": _approval_of(row),
                # What Pause all's confirm dialog counts: a worker that only waits for
                # its sub-agents reads as working too, and the pause does not stop it.
                "pause_stops": pause_stops(state, row, live_slot),
            }
        )
    # Kept whatever their age: the leads of live workers, and closed workers whose
    # ledger item is still open (stuck work its milestone reopens), a done report
    # awaiting acceptance included.
    keep = [_dispatcher_of(row) for row in live]
    keep += [k for k in closed if items.get(k, NO_LEDGER).item and not items[k].terminal]
    shown = _closed_page(closed, closed_limit, parents, keep)
    closed_meta = await asyncio.to_thread(
        _cached_closed_titles, cache, state, [*shown, root] if root_closed else shown, live_keys
    )
    for key in shown:
        item, line = items.get(key, NO_LEDGER)[:2]
        title, agent = closed_meta.get(key, ("", ""))
        workers.append(
            {
                "key": key,
                "title": title,
                "agent": agent,
                "status": STATUS_CLOSED,
                "group": GROUP_DONE,
                "last_activity": "",
                "created_at": born.get(key, 0),
                "ledger_item": item,
                "summary": line,
                "created_by": "",
                "dispatched_by": parents.get(key, "") or "",
            }
        )
    remote = [(key, facts) for key, facts in items.items() if facts.crew]
    if remote and kind != ROOT_KIND_MATE:
        where = await asyncio.to_thread(_remote_facts, state, remote)
        for key, facts in remote:
            name, status = where[key]
            workers.append(
                {
                    "key": key,
                    "title": facts.title,
                    "agent": "",
                    "status": status,
                    "group": _group(status, facts.progress),
                    "last_activity": "",
                    "created_at": 0,
                    "ledger_item": facts.item,
                    "summary": facts.line,
                    "created_by": root,
                    "dispatched_by": root,
                    # Where it runs. Its key names no local session, so the page
                    # offers no open, steer, stop or approval on this row.
                    "remote_crew": name,
                }
            )
    wakes_omitted = 0
    if kind == ROOT_KIND_MATE:
        bot = str(root_row.get("agent") or "") if root_row else closed_meta.get(root, ("", ""))[1]
        workers.extend(_wake_rows(state, rows, root, bot))
        from kiro_crew.dashboard import crew_api_bot_wake_view

        wakes_omitted = crew_api_bot_wake_view.evicted(bot) if bot else 0
    out: dict[str, Any] = {"root": root, "workers": workers}
    if wakes_omitted:
        # Ended wakes past the ones the list keeps: counted, never loadable.
        out["wakes_omitted"] = wakes_omitted
    if len(closed) > len(shown):
        out["closed_omitted"] = len(closed) - len(shown)
    from kiro_crew.dashboard.handlers.crew_pause import pause_view

    paused = await asyncio.to_thread(pause_view, root)
    if paused is not None:
        out["paused"] = paused
    if kind == ROOT_KIND_MATE:
        # Only a mate's answer names its kind, so a Crew Mode root's stays as it was.
        out["root_kind"] = ROOT_KIND_MATE
    if root_closed:
        out["root_closed"] = True
        out["root_title"] = closed_meta.get(root, ("", ""))[0]
    return await conditional_json_response(request, json.dumps(out).encode())


#: The longest tool input an approval card shows: enough to read a command whole,
#: short enough that one worker's argument blob cannot flood the conductor's pane.
APPROVAL_INPUT_MAX_CHARS = 2000
#: The longest tool name and purpose line an approval card shows.
APPROVAL_LINE_MAX_CHARS = 200


def _approval_of(row: Mapping[str, Any]) -> dict[str, str] | None:
    """The worker's pending tool approval for the conductor's card, or ``None``.

    From the row's ``pending_approval_info`` (``slot_projection``), which names the
    request the worker's own permission card shows. Every text field is redacted
    again and then cut, so a cut can never leave a credential's prefix behind.
    """
    from kiro_crew.security import redact

    info = row.get("pending_approval_info")
    if not row.get("pending_approval") or not isinstance(info, Mapping):
        return None
    request_id = info.get("request_id")
    if not isinstance(request_id, str) or not request_id:
        return None

    def text(field: str, cap: int) -> str:
        value = info.get(field)
        return redact(value)[:cap] if isinstance(value, str) else ""

    out = {
        "origin": "native" if info.get("origin") == "native" else "coordinator",
        "request_id": request_id[:APPROVAL_LINE_MAX_CHARS],
        "request_mid": text("request_mid", APPROVAL_LINE_MAX_CHARS),
        "tool": text("tool", APPROVAL_LINE_MAX_CHARS),
        "tool_input": text("tool_input", APPROVAL_INPUT_MAX_CHARS),
        "tool_purpose": text("tool_purpose", APPROVAL_LINE_MAX_CHARS),
        # A coordinator record's own instance (a uuid hex, not user text), so the
        # card's decision is pinned to that record like a native one's mid.
        "request_instance": _instance_of(info.get("request_instance")),
    }
    if info.get("trust_grantable") == "1":
        out["trust_grantable"] = "1"
    raw_input = info.get("tool_input")
    if isinstance(raw_input, str) and len(redact(raw_input)) > APPROVAL_INPUT_MAX_CHARS:
        out["tool_input_cut"] = "1"
    return out


def _instance_of(value: Any) -> str:
    """*value* when it is a coordinator record instance (hex, <= 64), else ``""``."""
    if isinstance(value, str) and 0 < len(value) <= 64:
        if all(ch in "0123456789abcdef" for ch in value):
            return value
    return ""


#: The decisions the conductor's approval card offers, as the per-slot approve route
#: spells them: three, and a deny-rule override card's own two. Nothing wider (no
#: command or base grants, no YOLO).
_CARD_ACTIONS = {
    "approve": "approved",
    "reject": "rejected_once",
    "trust": "trust",
    **{decision: decision for decision in DENY_OVERRIDE_ACTIONS},
}


def _coordinator_refusal(
    record: Mapping[str, Any], action: str, body: Mapping[str, Any]
) -> web.Response | None:
    """Why the card may not give *action* to the coordinator request *record*, else ``None``.

    Such a request (a spawn's, a sub-agent's) has no transcript row and no mid: the
    decision is pinned to the record instance the card showed, the same target the
    normal approvals route requires, so a stale card cannot decide a same-id record
    that replaced it. Trust is not offered for these. An override card takes only its
    own two allows, and no other card takes them.
    """
    from kiro_crew.dashboard.interaction_coordinator import is_override_record

    if action == "trust":
        return _bad("trust_not_grantable", "this request cannot be trusted from the card")
    instance = _instance_of(body.get("request_instance"))
    if not instance:
        return _bad("approval_target_required", "request_instance is required for this request")
    if record.get("instance") != instance:
        return _bad("approval_not_pending", "that request is no longer pending", status=404)
    overrides = action in DENY_OVERRIDE_ACTIONS
    if action != "rejected_once" and is_override_record(record) != overrides:
        return _bad(
            "deny_override_not_offered" if overrides else "deny_override_card_answer",
            "this request does not take that decision",
        )
    return None


def _decide_coordinator(
    request: web.Request, state: Any, request_id: str, action: str, body: Mapping[str, Any]
) -> web.Response:
    """Settle the coordinator request *request_id* with *action*, once."""
    from kiro_crew.shared_crew import decisions as shared_decisions

    future = state._approval_futures.get(request_id)
    if action == "approved" and future and session_approvals.says_session(request, body):
        session_approvals.note_session_yes(future)
    reply = shared_decisions.resolve_state_approval(
        state, request, request_id, action != "rejected_once", action, ""
    )
    if reply is None:
        return _bad("approval_not_pending", "that request is no longer pending", status=404)
    return shared_decisions.respond(reply)


async def api_crew_worker_approve(request: web.Request) -> web.Response:
    """POST /api/chat/slots/{slot}/crew-workers/{worker}/approve -- the approval card.

    Body: ``{action, request_id, request_mid? | request_instance?}``, *action* one of
    ``approve``, ``reject``, ``trust`` or a deny-rule override card's
    ``deny_override_once`` / ``deny_override_session``. The person decides one of
    *worker*'s pending tool approvals from its conductor's pane. Owner only, app tokens
    answered 404 (the side panel's gate); the worker must be one of this live root's
    workers. The decision itself is the existing per-slot approve route's, resolved on
    the WORKER slot: every one but Trust is pinned to the request the card showed; Trust
    this worker is that route's ``trust`` for the worker's own slot (in memory, gone on
    a restart). An override is the machine owner's alone (``session_approvals
    .owners_press``). An ``approve`` that says ``scope: "session"`` is kept for what the
    card says it covers (``session_approvals.says_session``).
    """
    from kiro_crew.dashboard.deny_override import wake_foreign_writes

    # Read when the press arrives, before any await: a Trust press clears the worker's
    # job-wake mark only if no foreign write came since
    # (``slot_approve.api_chat_slot_approve``).
    early = request.app["state"].get_slot(request.match_info.get("worker", ""))
    early_writes = wake_foreign_writes(early) if early is not None else -1
    refused = await _gate(request, "crew_mode.approve")
    if refused is not None:
        return refused
    state = request.app["state"]
    root = request.match_info.get("slot", "")
    worker = request.match_info.get("worker", "")
    try:
        body = await request.json()
    except Exception:
        return _bad("invalid_json", "the body must be a JSON object")
    if not isinstance(body, dict):
        return _bad("invalid_json", "the body must be a JSON object")
    action = _CARD_ACTIONS.get(str(body.get("action") or ""))
    request_id = body.get("request_id")
    request_mid = body.get("request_mid")
    if action is None:
        return _bad("invalid_action", "that is not a decision the approval card offers")
    # A relayed pane answers one call at a time: a standing grant would outlive
    # its capability (instance_pane_marker.refuses_standing_approval).
    from kiro_crew.dashboard.instance_pane_marker import (
        STANDING_APPROVAL_REFUSED,
        refuses_standing_approval,
    )

    if refuses_standing_approval(request, action):
        return web.json_response(
            {
                "error": "a relayed pane can only approve or reject this one call",
                "code": STANDING_APPROVAL_REFUSED,
            },
            status=403,
        )
    if action in DENY_OVERRIDE_ACTIONS and not session_approvals.owners_press(request):
        # A Shared Crew teammate passes the gate above and is not the machine owner.
        _audit_card(root, worker, action, ok=False)
        return _bad(
            "deny_override_owner_only",
            "only the machine owner can override a security rule here",
            status=403,
        )
    if not isinstance(request_id, str) or not request_id:
        return _bad("missing_request_id", "request_id is required")
    rows = await _stamped_rows(state)
    if _root_row(rows, root) is None:
        return _not_root()
    if not any(row.get("key") == worker for row in _tree_workers(rows, root)):
        return _bad(
            "not_a_worker", "that session is not one of this conductor's crew members", status=404
        )
    slot = state.get_slot(worker)
    if slot is None:
        return _bad("worker_closed", "that crew member's tab is closed", status=409)
    # A worker replaced since the press arrived is not the one it vouched for.
    wake_writes = early_writes if slot is early else -1
    # The slot approve route reads the worker's pending cards from its transcript.
    refused = await _load_worker_window(state, root, worker, slot)
    if refused is not None:
        return refused
    record = state._pending_approvals.get(request_id)
    if isinstance(record, dict) and record.get("slot") == worker:
        resp = _coordinator_refusal(record, action, body)
        if resp is None:
            resp = _decide_coordinator(request, state, request_id, action, body)
        _audit_card(root, worker, action, ok=resp.status < 300)
        return resp
    if action != "trust" and not (isinstance(request_mid, str) and request_mid):
        # Never a bare-id decide from the card: it names the request it means.
        return _bad("approval_target_required", "request_mid is required for this request")
    decided: dict[str, Any] = {"action": action, "request_id": request_id}
    if action != "trust" and isinstance(request_mid, str) and request_mid:
        # Pinned to the exact request the card showed: a stale card cannot pick a
        # same-id request that replaced it.
        decided.update(origin="native", request_mid=request_mid)
    if action == "approved" and body.get("scope") == "session":
        # The button that names what a yes covers for the session (``session_allow``).
        decided["scope"] = "session"
    from kiro_crew.dashboard import chat_handlers

    request["kirocrew_crew_worker_approve"] = (worker, decided)
    # The card's conductor, which a Trust press checks as the worker's creator.
    request["kirocrew_crew_worker_root"] = root
    request["kirocrew_crew_worker_wake_writes"] = wake_writes
    resp = await chat_handlers.api_chat_slot_approve(request)
    _audit_card(root, worker, action, ok=resp.status < 300)
    return resp


def _audit_card(root: str, worker: str, action: str, *, ok: bool) -> None:
    """One SEL line per approval-card decision."""
    try:
        from kiro_crew.sel import sel

        sel().log_api_access(
            caller=f"dashboard:{root}",
            operation="crew_mode.approve",
            outcome="ok" if ok else "denied",
            source="dashboard",
            resources=f"worker={worker} action={action}",
        )
    except Exception:
        logger.debug("crew approve: audit failed", exc_info=True)


async def _load_window(slot: Any) -> None:
    """Load *slot*'s transcript window off the event loop (the state facade's loader)."""
    from kiro_crew.dashboard.state import load_window_off_loop

    await load_window_off_loop(slot)


async def _load_worker_window(
    state: Any, root: str, worker: str, slot: Any, rows_out: list[dict[str, Any]] | None = None
) -> web.Response | None:
    """Load *worker*'s transcript window off the loop before an action reads it.

    The route middleware loads only the conductor the path names; a worker restored
    after a restart still has its window pending, and reading it on the loop would
    stall every chat. The load awaits, so the tab and the crew are checked again
    after it: ``None`` when *slot* is still *root*'s live worker, else the refusal.
    The stamped rows the check read are appended to *rows_out* when it is given, so
    a caller can use them without another (yielding) pass.
    """
    await _load_window(slot)
    rows = await _stamped_rows(state)
    # Checked after the slot pass, which yields: a tab closed during it is refused.
    if state.get_slot(worker) is not slot:
        return _bad("worker_closed", "that crew member's tab is closed", status=409)
    if not any(row.get("key") == worker for row in _tree_workers(rows, root)):
        return _bad(
            "not_a_worker", "that session is not one of this conductor's crew members", status=404
        )
    if rows_out is not None:
        rows_out.extend(rows)
    return None


async def _window_rows(slot: Any) -> list[dict[str, Any]]:
    """*slot*'s loaded transcript window, loaded off the loop first.

    A list snapshot (one C-level copy of the references), not a copy of each row:
    ``derive_lane`` only reads the rows, and copying 10,000 dicts on the event loop
    per poll is the cost this avoids.
    """
    await _load_window(slot)
    return list(slot.messages)


#: Where a lane's model name came from: what the backend says it served, what the
#: session picked, or the gateway's default for a session that picked none.
MODEL_SERVED = "served"
MODEL_CHOSEN = "chosen"
MODEL_DEFAULT = "default"


def _lane_model(row: Mapping[str, Any]) -> dict[str, str]:
    """The lane's model and its source. No I/O: the default is the live config's.

    ``served_model`` is the name the backend reported for the running session;
    ``model`` is the session's own pick. A session with neither runs the
    gateway's ``agent.model`` (``auto`` lets the backend choose, so the name the
    backend picked is then not recorded and the lane says it runs the default).
    """
    served = row.get("served_model")
    if isinstance(served, str) and served.strip():
        return {"model": served.strip(), "model_source": MODEL_SERVED}
    chosen = row.get("model")
    if isinstance(chosen, str) and chosen.strip():
        return {"model": chosen.strip(), "model_source": MODEL_CHOSEN}
    default = ""
    try:
        from kiro_crew.config import live

        cfg = live.snapshot()
        value = getattr(getattr(cfg, "agent", None), "model", "")
        default = value.strip() if isinstance(value, str) else ""
    except Exception:
        logger.debug("crew timeline: no live config for the default model", exc_info=True)
    return {"model": default, "model_source": MODEL_DEFAULT}


def _lane_head(state: Any, row: Mapping[str, Any], role: str) -> dict[str, Any]:
    # The status the Workers list reads (``api_crew_workers``): a session's
    # background work, such as a running workflow, counts as working.
    get_slot = getattr(state, "get_slot", None)
    live_slot = get_slot(str(row.get("key"))) if callable(get_slot) else None
    status = _status(row, session_activity(state, live_slot) if live_slot is not None else ())
    return {
        "key": str(row.get("key")),
        "title": str(row.get("title") or ""),
        "agent": str(row.get("agent") or ""),
        **_lane_model(row),
        "role": role,
        "status": status,
        "running": bool(row.get("running")),
        "waiting": status in (STATUS_NEEDS_APPROVAL, STATUS_ASKING),
    }


async def api_crew_timeline(request: web.Request) -> web.Response:
    """GET /api/chat/slots/{slot}/crew-timeline -- the root's and workers' lanes.

    One lane per session (the root first, then its live workers in list order,
    then closed ones), each drawn from that session's own transcript window by
    :func:`kiro_crew.crew_timeline.derive_lane`. A closed worker carries the saved
    title the worker list shows and is drawn from the newest rows of its saved
    transcript; ``record`` is false when none can be read. A CLOSED known root is
    answered the same way, its own lane drawn from its saved transcript, so the
    Timeline shows what the List shows under a closed conductor. ``gaps`` names
    what the transcript does not record, so the view can say it instead of
    drawing it.
    """
    refused = await _gate(request, "crew_mode.timeline")
    if refused is not None:
        return refused
    from datetime import datetime, timezone

    from kiro_crew import crew_timeline

    state = request.app["state"]
    root = request.match_info.get("slot", "")
    rows = await _stamped_rows(state)
    root_row = _root_row(rows, root)
    root_closed = False
    if root_row is None:
        # A closed root answers like the worker list does (``api_crew_workers``):
        # its own lane is drawn from its saved transcript, so the Timeline under a
        # closed conductor shows the same sessions the List does.
        if not _closed_root_kind(state, root):
            return _not_root()
        root_closed = True
    heads = [] if root_row is None else [_lane_head(state, root_row, "conductor")]
    heads.extend(_lane_head(state, row, "worker") for row in _tree_workers(rows, root))
    windows: list[list[dict[str, Any]]] = []
    for head in heads:
        slot = state.get_slot(head["key"])
        windows.append(await _window_rows(slot) if slot is not None else [])
    now = datetime.now(timezone.utc)

    def derive() -> list[dict[str, Any]]:
        from kiro_crew.dashboard.chat_utils_display import _redact_for_display

        return [
            crew_timeline.redact_labels(
                {
                    **head,
                    **crew_timeline.derive_lane(
                        window, now=now, running=head["running"], waiting_now=head["waiting"]
                    ),
                },
                _redact_for_display,
            )
            for head, window in zip(heads, windows)
        ]

    lanes = await asyncio.to_thread(derive)
    # Each lane's side panel group, by the Workers list's own rule, so the header
    # says "Finished" only when no worker is working or waiting.
    live_keys = {str(row.get("key")) for row in rows}
    closed = _closed_workers(root, live_keys)
    items = await asyncio.to_thread(
        _crew_ledger_items, root, [*(str(lane["key"]) for lane in lanes), *closed]
    )
    interrupted = {str(row.get("key")) for row in rows if row.get("interrupted")}
    for lane in lanes:
        lane["group"] = _group(
            lane["status"],
            items.get(lane["key"], NO_LEDGER).progress,
            lane["role"] == "worker"
            and lane["status"] == STATUS_IDLE
            and _looping(str(lane["key"])),
            lane["role"] == "worker" and lane["key"] in interrupted,
        )

    def closed_lanes(keys: list[str], role: str) -> list[dict[str, Any]]:
        from kiro_crew.dashboard.chat_utils_display import _redact_for_display

        names = _closed_titles(state, keys)
        out: list[dict[str, Any]] = []
        for key in keys:
            title, agent = names.get(key, (_short_key(key), ""))
            saved = _closed_rows(state, key)
            # Drawn from its saved transcript like a live lane; with none left the
            # lane says so instead of drawing an empty track.
            drawn = crew_timeline.derive_lane(
                saved or [], now=now, running=False, waiting_now=False
            )
            out.append(
                crew_timeline.redact_labels(
                    {
                        "key": key,
                        "title": title,
                        "agent": agent,
                        "model": "",
                        "model_source": MODEL_DEFAULT,
                        "role": role,
                        "status": STATUS_CLOSED,
                        "group": GROUP_DONE,
                        "running": False,
                        "waiting": False,
                        "record": saved is not None,
                        **drawn,
                    },
                    _redact_for_display,
                )
            )
        return out

    if root_closed:
        # The closed conductor's lane comes first, as a live one does.
        lanes[:0] = await asyncio.to_thread(closed_lanes, [root], "conductor")
    lanes.extend(await asyncio.to_thread(closed_lanes, closed, "worker"))
    await asyncio.to_thread(crew_timeline.add_billed_credits, lanes, now=now)
    no_record = any(lane.get("record") is False for lane in lanes)
    live = any(lane["running"] or lane["waiting"] for lane in lanes)
    # Off the event loop like the lane derivation: pairing scans every seed
    # against its sender's sends, which grows with a long-running crew.
    handoffs = await asyncio.to_thread(crew_timeline.handoffs, lanes)
    for lane in lanes:
        # Raw tool arguments and envelope fields, read only to pair the hand-offs
        # above: they are model output, so they never leave in the reply.
        lane.pop("sends", None)
        lane.pop("seeds", None)
    return web.json_response(
        {
            "root": root,
            "now": now.isoformat(),
            "live": live,
            **crew_timeline.summarize(lanes, now=now, live=live),
            "lanes": lanes,
            "handoffs": handoffs,
            # The served-model gap is named only when a lane actually runs on it,
            # and the closed-worker gap only when a closed lane has no record left.
            "gaps": [
                gap
                for gap in crew_timeline.GAPS
                if (
                    gap != crew_timeline.GAP_SERVED_MODEL
                    or any(lane.get("model_source") == MODEL_DEFAULT for lane in lanes)
                )
                and (gap != crew_timeline.GAP_CLOSED_NO_RECORD or no_record)
            ],
        }
    )


async def api_crew_worker_steer(request: web.Request) -> web.Response:
    """POST /api/chat/slots/{slot}/crew-workers/{worker}/steer -- type into a worker.

    The text is the PERSON's: it reaches the worker as user text (no peer envelope),
    exactly as if typed into the worker's own composer with Steer on. A running turn
    takes it at once when the backend can steer; otherwise it waits for the worker's
    next turn, and an idle worker starts that turn now. A refusal names why.
    """
    refused = await _gate(request, "crew_mode.steer")
    if refused is not None:
        return refused
    state = request.app["state"]
    root = request.match_info.get("slot", "")
    worker = request.match_info.get("worker", "")
    try:
        body = await request.json()
    except Exception:
        return _bad("invalid_json", "the body must be a JSON object")
    message = body.get("message") if isinstance(body, dict) else None
    if not isinstance(message, str) or not message.strip():
        return _bad("message_empty", "message is empty")
    from kiro_crew.dashboard.handlers.source_providers import is_host_owner_dashboard_request
    from kiro_crew.dashboard.session_control_parts.session_messaging import MAX_SEND_MESSAGE_CHARS
    from kiro_crew.shared_crew.attribution import author_meta
    from kiro_crew.shared_crew.identity import actor_of
    from kiro_crew.shared_crew.turn_sender import sender_of

    if len(message) > MAX_SEND_MESSAGE_CHARS:
        return _bad("message_too_long", f"message exceeds {MAX_SEND_MESSAGE_CHARS} characters")
    rows = await _stamped_rows(state)
    if _root_row(rows, root) is None:
        return _not_root()
    if not any(row.get("key") == worker for row in _tree_workers(rows, root)):
        return _bad(
            "not_a_worker", "that session is not one of this conductor's crew members", status=404
        )
    slot = state.get_slot(worker)
    if slot is None:
        return _bad("worker_closed", "that crew member's tab is closed", status=409)
    if getattr(slot, "_app", ""):
        return _bad("app_session", "an app's session is not steered from here", status=409)
    from kiro_crew.dashboard.relay_archive import (
        RELAY_ARCHIVE_CODE,
        RELAY_ARCHIVE_ERROR,
        is_relay_archive,
    )

    if is_relay_archive(slot):
        return _bad(RELAY_ARCHIVE_CODE, RELAY_ARCHIVE_ERROR, status=409)
    # Delivery can start the worker's next turn, which reads its transcript.
    rows = []
    refused = await _load_worker_window(state, root, worker, slot, rows)
    if refused is not None:
        return refused
    delivered = await _deliver_as_person(
        state,
        slot,
        message,
        root=root,
        worker=worker,
        author=author_meta(actor_of(request)),
        owner=is_host_owner_dashboard_request(request),
        teammate=sender_of(request),
    )
    queue_id = delivered.pop("queue_id", "")
    if delivered.pop("requeued", False):
        # Requeued by the turn's teardown: its hold is on the entry, recorded at delivery.
        delivered.update(ledger_event=None, ledger_error=None, ledger_pending=True)
        return web.json_response(delivered)
    if delivered.get("steered"):
        # In the running turn, not read yet: recorded when the turn reads it.
        delivered.update(ledger_event=None, ledger_error=None, ledger_pending=True)
        return web.json_response(delivered)
    if queue_id and not delivered.get("started"):
        # Queued, not delivered: like the worker's own composer (``chat_send.api_chat``)
        # the steer is recorded when the drain hands the entry to the worker, with
        # its text as edited then, and never when the person cancels it first.
        from kiro_crew.dashboard.chat_handlers import mark_crew_steer

        entry = next(
            (e for e in (getattr(slot, "_queue", None) or []) if e.get("id") == queue_id),
            None,
        )
        if entry is not None:
            mark_crew_steer(entry, root, worker)
            delivered.update(ledger_event=None, ledger_error=None, ledger_pending=True)
            return web.json_response(delivered)
    # The steer is also the person's word on the worker's item: one ``steer`` event
    # on the ledger that holds it, which the conductor reads before it decides and
    # never overrules. The same transaction the worker's own composer runs, in the
    # background like it: the record waits on the board lock and the crew-log
    # writer, and a failed one reaches the composer over the socket.
    from kiro_crew.dashboard.chat_handlers import record_crew_steer_later

    # The rows from the tab check: no await between delivery and the record keeps
    # one worker's steers recorded in the order they were delivered.
    record_crew_steer_later(state, root, worker, message, rows=rows)
    delivered.update(ledger_event=None, ledger_error=None, ledger_pending=True)
    return web.json_response(delivered)


def _steer_text(message: str) -> str:
    """*message* redacted; the store cuts it to its event cap after redaction."""
    from kiro_crew.security import redact

    return redact(message)


#: ``ledger_error`` when the worker holds no open item on any ledger under its root.
STEER_NO_ITEM = "no_item"


def _worker_item(root: str, worker: str, tree: frozenset[str]) -> tuple[str, str]:
    """``(board key, item id)`` of *worker*'s item, or ``("", "")``. BLOCKING.

    The worker's own binding first (the one ``work_report`` reads), so a worker a
    sub-conductor dispatched is steered on that sub-conductor's ledger; the binding
    counts only when its board is the root or a session in the root's tree
    (*tree*), so a forged or stale binding cannot point a steer at another crew.
    Failing that, the item the root's own ledger lists for the worker.
    """
    from kiro_crew import session_ledger, work_ledger

    folded_root = session_ledger.ledger_key(root)
    try:
        binding = work_ledger.read_binding(session_ledger.ledger_key(worker))
    except Exception:
        binding = None
    if binding is not None:
        board, item_id = binding
        board = session_ledger.ledger_key(board)
        if board == folded_root or board in tree or _persisted_under(board, folded_root):
            return board, item_id
    item_id = _ledger_items(root).get(session_ledger.ledger_key(worker), NO_LEDGER).item
    return (folded_root, item_id) if item_id else ("", "")


def _persisted_under(board: str, folded_root: str) -> bool:
    """Whether *board* descends from *folded_root* in the persisted lineage. BLOCKING.

    A sub-conductor whose tab closed is not in the live tree, but its crew members'
    bindings still name its ledger; the session tree still records it under the
    root. The walk stops on a repeat, so a cycle in the records ends it.
    """
    try:
        from kiro_crew import session_ledger

        parents = {
            session_ledger.ledger_key(k): session_ledger.ledger_key(v)
            for k, v in crew_mode.persisted_parents().items()
            if k and v
        }
    except Exception:
        return False
    seen: set[str] = set()
    key = parents.get(board, "")
    while key and key not in seen:
        if key == folded_root:
            return True
        seen.add(key)
        key = parents.get(key, "")
    return False


async def person_steer(
    state: Any,
    root: str,
    worker: str,
    message: str,
    *,
    rows: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """The one person-steer transaction: one ``steer`` event for a delivered message.

    Run after *message* reached *worker* (a session of Crew Mode root *root*) as
    the person's own text, by the side panel's steer route and by the worker's
    own composer (``POST /api/chat`` on a worker). The event lands on the ledger
    that holds the worker's item (:func:`_worker_item`), redacted
    (:func:`_steer_text`), into a crew-log unit that exists even when the root has
    no live session (``record_person_steer_result``). Returns
    ``{"ledger_event": item id or None, "ledger_error": why or None}``, so a
    caller never reports a recorded steer that was only delivered.
    """
    from kiro_crew.dashboard.handlers import work_ledger as wl
    from kiro_crew.metrics import crew_mode as crew_mode_metrics

    if rows is None:
        try:
            rows = await _stamped_rows(state)
        except Exception:
            rows = []
    stamped = rows
    tree = frozenset(str(row.get("key")) for row in _tree_workers(stamped, root) if row.get("key"))
    # A Crew Mode metric: a steer into a mate's session is not counted as one.
    # Every other steer is counted, as before, even if its root changed meanwhile.
    is_mate = _live_root(stamped, root)[0] == ROOT_KIND_MATE or (
        root in crew_mode.known_mate_roots() and root not in crew_mode.known_roots()
    )
    board, item_id = await asyncio.to_thread(_worker_item, root, worker, tree)
    landed, why = "", STEER_NO_ITEM
    if item_id:
        try:
            landed, why = await wl.record_person_steer_result(
                state, board, item_id, _steer_text(message), unit_keys=(worker,)
            )
        except Exception:
            logger.warning("crew steer: the ledger event was not written", exc_info=True)
            landed, why = "", "not_recorded"
    if not is_mate:
        crew_mode_metrics.record_steer(on_item=bool(landed))
    return {"ledger_event": landed or None, "ledger_error": None if landed else why}


async def _deliver_as_person(
    state: Any,
    slot: Any,
    message: str,
    *,
    root: str = "",
    worker: str = "",
    author: dict | None = None,
    owner: bool = False,
    teammate: tuple[str, ...] = (),
) -> dict[str, Any]:
    """Steer *message* into *slot*'s running turn, else queue it; the composer's helpers.

    ``user_origin=True`` and ``directive_user_origin=True`` are what the composer
    passes for its own human: this text is *author*'s (the owner or a teammate the
    route's gate admits), typed into the side panel's view of the worker, and its row,
    ``steer_push`` frame and queue entry name them as a composer send's do. *owner* says
    the machine owner typed it, and *teammate* names the Shared Crew teammate who did, as the composer
    marks its own send. The
    containment stamp is taken before any await, so the drain re-checks its audience.
    """
    from kiro_crew.dashboard.chat_delivery import (
        STEER_REQUEUED,
        STEER_STEERED,
        queue_for_next_turn,
        steer_into_running_turn,
    )
    from kiro_crew.dashboard.chat_runner import _start_next_queued_turn
    from kiro_crew.dashboard.session_control import containment_meta

    if slot.turn_running:
        from kiro_crew.dashboard.chat_handlers import (
            crew_steer_discarded,
            hold_crew_steer,
        )

        # Held from before the write, as the composer holds it: recorded when the
        # turn reads it, never if the person takes it back first.
        owns_hold = bool(root) and hold_crew_steer(slot.key, message, root, worker or slot.key)
        outcome = await steer_into_running_turn(
            state,
            slot,
            message,
            user_origin=True,
            owner_origin=owner,
            teammate_origin=teammate,
            admission=containment_meta(state, slot),
            author=author,
        )
        if owns_hold and outcome not in (STEER_STEERED, STEER_REQUEUED):
            # Refused outright. A requeued steer keeps its hold for the teardown's
            # requeue, the turn's read or a Stop, as the composer's does.
            crew_steer_discarded(slot, message)
        if outcome == STEER_STEERED:
            return {"ok": True, "steered": True, "queued": False, "started": False}
        if outcome == STEER_REQUEUED:
            # The teardown moved the text into the queue, and the hold set before
            # the write moved onto that entry with it (``crew_steer_requeued``), so
            # the drain records it on delivery. Nothing to name here: looking the
            # entry up by text could pick an older one, or one already delivered.
            return {
                "ok": True,
                "steered": False,
                "queued": True,
                "started": False,
                "queue_id": "",
                "requeued": True,
            }
    queue_id = queue_for_next_turn(
        state,
        slot,
        message,
        directive_user_origin=True,
        directive_owner_origin=owner,
        directive_teammate_origin=teammate,
        composer_send=True,
        author=author,
    )
    started = False
    if not slot.running:
        # The composer's own rule: the person's text is never held behind the
        # worker's sub-agents (``COMPOSER_SEND_META``), so the drain starts it
        # now; only a slot that cannot start leaves the reply saying queued.
        await _start_next_queued_turn(state, slot)
        # Started means THIS entry left the queue: an earlier entry the drain took
        # first leaves this one queued, to be recorded when it is delivered.
        started = bool(queue_id) and not any(
            e.get("id") == queue_id for e in (getattr(slot, "_queue", None) or [])
        )
    try:
        state.push_slots_update()
    except Exception:  # pragma: no cover - sidebar refresh is best-effort
        logger.debug("crew steer: push_slots_update failed", exc_info=True)
    return {
        "ok": True,
        "steered": False,
        "queued": not started,
        "started": started,
        # Internal: the route marks this entry so the drain records the steer.
        "queue_id": str(queue_id or ""),
    }
