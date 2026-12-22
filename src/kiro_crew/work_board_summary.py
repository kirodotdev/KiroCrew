"""The conductor's board summary: counts for the whole board, rows only for what needs it.

``work_ledger_read summary=true`` answers with this document. A compact read carries
every item's row, so its size grows with the board and the read is cut past about 30
to 40 items when decisions are long (about 100 when items are short;
``mcp_work.fit_ledger`` drops open rows oldest first). The summary's
size does not grow with the board: it counts every item by state, status and flag,
and lists only the open items whose next move is the conductor's, a page at a time.

It also RECONCILES the board: every item is closed, or open with a reason (a worker
running or holding a report that leaves the move with it, or a row listed here), and
``reconcile`` counts each kind, so "nothing was lost silently" is one call to check.

Pure: it takes the rows the read route already built (with their derived flags), each
open item's steer and decision events and whether its worker has a turn running or queued, and reads
nothing itself.
"""

from __future__ import annotations

from collections import Counter
from typing import Any, Iterable

#: Why an open item is the conductor's to act on, in the order a page lists them.
#: ``reply`` is a remote worker's answer to the conductor's follow-up.
#: An item with several reasons is listed once, under its first.
#:
#: ``unbound``: no worker session is bound (a dispatch that stopped before its bind).
#: ``silent``: a worker is bound, but it has never reported and no turn of its is
#: running or queued -- a start that never happened. Both are what the stale flag
#: reaches only after its window, or never for an unbound item.
NEEDS: tuple[str, ...] = (
    "question",
    "reply",
    "blocked",
    "steer",
    "report_undelivered",
    "orphaned",
    "unbound",
    "silent",
    "stale",
    "done",
    "pending_overdue",
    "not_concrete",
)

#: Rows one page lists by default, and at most.
DEFAULT_PAGE = 50
MAX_PAGE = 200

#: The fields a listed row carries: enough to act on the item without another read.
#: ``awaits_person`` is the compact read's flag: a report whose ask still waits on a
#: person is answered for now, so the patrol rule leaves that row alone.
ROW_FIELDS: tuple[str, ...] = (
    "item_id",
    "title",
    "status",
    "awaits_person",
    "reason",
    "summary",
    "decision",
    "verdict",
    "fails",
    "pr",
    "worker_session_key",
    "last_report_at",
)

#: A listed row's ``decision`` is cut to this many characters: the conductor wrote it,
#: and the full text is one ``item_id`` read away.
DECISION_CHARS = 300

#: The flags counted for the whole board.
_FLAGS: tuple[str, ...] = (
    "stale",
    "orphaned",
    "report_undelivered",
    "pending_overdue",
    "unpatrolled",
)

#: Ids of unbound and silent items the reconcile block names, at most.
RECONCILE_IDS = 20


def steer_pending(events: Iterable[Any]) -> bool:
    """Whether a person's ``steer`` event is newer than the conductor's last decision.

    *events* is the item's tail, oldest first (``WorkEvent`` or its dict form). A steer
    the conductor has not answered with a ``decide`` since is one the conductor must
    read before its next decision on that item (the prompt's steer rule).
    """
    pending = False
    for event in events:
        kind = event.get("kind") if isinstance(event, dict) else getattr(event, "kind", "")
        if kind == "steer":
            pending = True
        elif kind == "decision":
            pending = False
    return pending


def needs_of(row: dict[str, Any], *, steer: bool, active: bool = True) -> list[str]:
    """Every reason an OPEN row is the conductor's to act on, in :data:`NEEDS` order.

    *active* is whether the row's worker has a turn running or queued. A report the
    conductor has answered (``handed_back``: a decision after it, or a ``done`` it ruled
    ``fail``) is the worker's to act on again; ``stale`` brings it back.
    """
    if row.get("state") != "open":
        return []
    status = row.get("status")
    waits = None if row.get("handed_back") else status
    bound = bool(row.get("worker_session_key"))
    found = {
        "question": waits == "question",
        "reply": waits == "reply",
        "blocked": waits == "blocked",
        "steer": steer,
        "report_undelivered": bool(row.get("report_undelivered")),
        "orphaned": bool(row.get("orphaned")),
        "unbound": not bound,
        "silent": bound and not status and not active and not row.get("report_undelivered"),
        "stale": bool(row.get("stale")),
        "done": waits == "done",
        "pending_overdue": bool(row.get("pending_overdue")),
        "not_concrete": row.get("acceptance_concrete") is False,
    }
    return [name for name in NEEDS if found[name]]


def _cursor(rank: int, item_id: str) -> str:
    return f"{rank}:{item_id}"


def parse_cursor(after: str | None) -> tuple[int, str] | None:
    """``(rank, item_id)`` from a ``next_after`` value, or ``None`` for none or junk."""
    if not after or ":" not in after:
        return None
    rank, _, item_id = after.partition(":")
    if not rank.isdigit():
        return None
    return int(rank), item_id


def cursor_of(row: dict[str, Any]) -> str:
    """The ``next_after`` that resumes a page right after listed *row*."""
    return _cursor(NEEDS.index(row["needs"][0]), str(row["item_id"]))


def build(
    rows: list[dict[str, Any]],
    tails: dict[str, list[Any]],
    *,
    active: dict[str, bool] | None = None,
    starting: frozenset[str] = frozenset(),
    limit: int = DEFAULT_PAGE,
    after: str | None = None,
    created_total: int | None = None,
    board_total: int | None = None,
) -> dict[str, Any]:
    """The summary document for *rows* (the items the read shows, with their flags).

    ``counts`` and the open split cover *rows*. ``on_board`` and ``not_on_board`` cover
    the whole board, *board_total* items when the read was filtered. ``needs_you`` is one page of the open rows that
    need the conductor, ordered by their first reason and then by item id;
    ``next_after`` is the cursor for the next page, ``None`` on the last one. A cursor
    names a place in that order, so an item that changed reason between two pages may
    be listed twice or not at all on that pass; the next pass from the first page lists
    it, and ``needs_you_total`` always counts the whole set.

    *active* maps an open item id to whether its worker has a turn running or queued;
    an id it does not name counts as active (a remote item, judged by its own flags).
    *starting* names items whose session start is queued in the gateway (a batch
    dispatch): they have no worker yet and are counted ``open_starting``, not listed.
    """
    limit = max(1, min(int(limit), MAX_PAGE))
    active = active or {}
    states: Counter[str] = Counter()
    statuses: Counter[str] = Counter()
    flags: Counter[str] = Counter()
    needing: list[tuple[int, str, dict[str, Any]]] = []
    working = 0
    queued = 0
    named: dict[str, list[str]] = {"unbound": [], "silent": []}
    for row in rows:
        state = str(row.get("state") or "")
        states[state] += 1
        if state != "open":
            continue
        item_id = str(row.get("item_id"))
        statuses[str(row.get("status") or "none")] += 1
        for flag in _FLAGS:
            if row.get(flag):
                flags[flag] += 1
        steer = steer_pending(tails.get(item_id, ()))
        if steer:
            flags["steer_pending"] += 1
        if row.get("acceptance_concrete") is False:
            flags["not_concrete"] += 1
        reasons = needs_of(row, steer=steer, active=active.get(item_id, True))
        if item_id in starting and not row.get("worker_session_key"):
            reasons = [name for name in reasons if name not in ("unbound", "not_concrete")]
            if not reasons:
                queued += 1
                continue
        for name in named:
            if name in reasons:
                named[name].append(item_id)
        if not reasons:
            working += 1
            continue
        listed = {name: row.get(name) for name in ROW_FIELDS}
        decision = listed.get("decision")
        if isinstance(decision, str) and len(decision) > DECISION_CHARS:
            listed["decision"] = decision[: DECISION_CHARS - 1] + "…"
        listed["needs"] = reasons
        needing.append((NEEDS.index(reasons[0]), item_id, listed))
    needing.sort(key=lambda entry: (entry[0], entry[1]))
    start = parse_cursor(after)
    rest = [e for e in needing if (e[0], e[1]) > start] if start is not None else needing
    page = rest[:limit]
    more = len(rest) > len(page)
    by_need: Counter[str] = Counter(entry[2]["needs"][0] for entry in needing)
    closed = sum(count for name, count in states.items() if name != "open")
    # Every open item is working (a worker holds the next move) or listed: the split is
    # exhaustive by construction, so the board balances when no created item is missing.
    reconcile: dict[str, Any] = {
        "on_board": len(rows) if board_total is None else board_total,
        "closed": closed,
        "open": states.get("open", 0),
        "open_working": working,
        "open_starting": queued,
        "open_needs_you": len(needing),
        "open_unbound": len(named["unbound"]),
        "open_silent": len(named["silent"]),
        "unbound_ids": named["unbound"][:RECONCILE_IDS],
        "silent_ids": named["silent"][:RECONCILE_IDS],
    }
    if created_total is not None:
        # Items the ledger counted at create but does not hold (a purge, a torn file).
        reconcile["created_total"] = created_total
        reconcile["not_on_board"] = max(0, created_total - reconcile["on_board"])
    reconcile["balanced"] = reconcile.get("not_on_board", 0) == 0
    return {
        "summary": True,
        "counts": {
            "items": len(rows),
            "state": dict(sorted(states.items())),
            "open_status": dict(sorted(statuses.items())),
            "flags": dict(sorted(flags.items())),
            "needs_you": dict(sorted(by_need.items(), key=lambda kv: NEEDS.index(kv[0]))),
        },
        "reconcile": reconcile,
        "needs_you_total": len(needing),
        "needs_you": [entry[2] for entry in page],
        "next_after": cursor_of(page[-1][2]) if more and page else None,
    }


def _units(text: str) -> int:
    """*text*'s length as KAS counts it: UTF-16 units, two for an emoji."""
    return len(text.encode("utf-16-le", "surrogatepass")) // 2


def fit_summary(doc: dict[str, Any], budget: int | None = None) -> str:
    """Render a ``summary=true`` read under *budget* chars (``mcp_work``'s read budget).

    The counts are a fixed size; only the page can be too long (200 rows of 500-char
    summaries). Rows go from the end of the page, and ``next_after`` moves back to the
    last row kept, so the next page starts with the first row dropped: nothing listed
    is skipped, it is only deferred to a later page.
    """
    from kiro_crew import mcp_work

    named = doc.pop("read_budget", mcp_work._READ_BUDGET_CHARS)  # the route's, for a KAS caller
    limit = named if budget is None else budget
    text = mcp_work._render(doc)
    rows = doc.get("needs_you")
    if _units(text) <= limit or not isinstance(rows, list) or not rows:
        return text
    original = list(rows)

    def _keep(count: int) -> str:
        doc["needs_you"] = original[:count]
        last = original[count - 1] if count else None
        if last is not None:
            doc["next_after"] = cursor_of(last)
        doc["page_cut"] = len(original) - count
        return mcp_work._render(doc)

    kept, upper = 1, len(original)
    while kept < upper:
        middle = (kept + upper + 1) // 2
        if _units(_keep(middle)) <= limit:
            kept = middle
        else:
            upper = middle - 1
    return _keep(kept)
