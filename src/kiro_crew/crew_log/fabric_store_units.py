"""The crew log's shared slot listing: Runtime Fabric only.

``store_units.session_units_by_slot`` calls :func:`shared_listing` on a cache miss
after reading the switch. With the fabric off it takes main's ``_SLOT_INDEX_BUILD``
lock and lists the root in full, one caller at a time, and no slot-index file is read
or written. With it on, callers that miss together share one listing, a listing that
only gained names reads just those, and a new process starts from the rows an earlier
one proved (:mod:`kiro_crew.crew_log.slot_index_file`).

The listing's shared state (``_SLOT_SCAN_STATE``, ``_SLOT_SCAN_DONE``) and the cached
map stay on ``store_units``, read through the module at call time.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from kiro_crew.crew_log import slot_index_file
from kiro_crew.crew_log import store_units as su
from kiro_crew.crew_log.schema import KIND_SESSION
from kiro_crew.crew_log.store_paths import crew_log_root


def listed_unit(unit_id: str) -> "tuple[str, tuple[str, ...]] | None":
    """What the newest listing proved of session *unit_id*: its slot, and that slot's units,
    oldest first. It reads no file.

    ``("", ())`` for a unit whose header names no slot, None for one no listing has proved.
    A header is written once, so the slot stands for as long as the unit does, and the next
    listing drops the row of a unit that is gone. A unit created since is not among the
    slot's units.
    """
    held = su._PROVED_ROWS[0]
    index: Any = su._slot_index
    # Rows count only beside the map they were listed with, as for the next listing.
    if held is None or held[2] is not index or held[0][0] != str(crew_log_root(KIND_SESSION)):
        return None
    name = su._store_name(unit_id)
    if name not in held[1]:
        return None
    row = held[1][name]
    return ("", ()) if row is None else (row[0], index[1].get(row[0], ()))


class _RootUnlistable(Exception):
    """The session root could not be listed; ``args[0]`` is the ``OSError``.

    Its own type, so the gate shares exactly this ending and no other ``OSError``.
    """


class _ProvedRows(dict[str, "tuple[str, str, int] | None"]):
    """A listing's proved rows, and what the slot-index file says about them.

    The three fields travel with the rows from one listing to the next, so they are
    dropped whenever the rows are.
    """

    #: The file holds every row here but the ``unsaved`` ones, so they can be appended.
    filed = False

    #: Rows the file holds for names the root does not list. They are never used; past
    #: ``WRITE_AFTER_READS`` the next write replaces the file.
    gone = 0

    def __init__(self, rows: "dict[str, tuple[str, str, int] | None] | None" = None) -> None:
        super().__init__(rows or {})
        #: The rows the file lacks.
        self.unsaved: "dict[str, tuple[str, str, int] | None]" = {}

    def keep(self, root: Path, root_id: "tuple[Any, ...]") -> None:
        """Write what the file lacks, once that is ``WRITE_AFTER_READS`` rows: appended,
        or the whole file when there is none to append to or it holds too many gone rows."""
        after = slot_index_file.WRITE_AFTER_READS
        if len(self.unsaved) < after:
            return
        if self.filed and self.gone < after:
            self.filed = slot_index_file.append(root, self.unsaved)
        elif slot_index_file.save(root, root_id, self):
            self.filed, self.gone = True, 0
        else:
            return
        if self.filed:
            self.unsaved = {}


def shared_listing(
    root: Path,
    *,
    strict: bool,
    omit_disproved: bool = False,
    lagging: "dict[str, tuple[str, ...]] | None" = None,
) -> "dict[str, tuple[str, ...]]":
    """The slot map from a listing that STARTED after this call did.

    At most one listing runs. A caller that arrives while one runs waits for the next
    one, which the first caller to find none running starts, and every caller waiting
    for it takes its outcome: a listing that began before a caller arrived could miss
    the unit that caller just created, and one that began after cannot. So N misses at
    once cost at most two listings, not N. Taking main's listing one caller at a time
    reused a finished map only when the root's fingerprint had not moved, and while
    sessions start it always moves, so every waiter listed again behind the others.

    The shared listing makes no unprovable-unit check: that check is the strict
    caller's own, so each strict caller makes it after the gate, against the map and
    the unproven names of the listing it took. So a listing ends one of three ways, as
    a caller's own listing on main does: a map (shared), an ``OSError`` from listing the
    root (shared: a strict caller raises it, the others read the empty map), or no
    answer (any other exception: it reaches only the caller that ran the listing, and
    the waiters go round again, the first of them listing for itself, as a waiter on
    main's lock would).

    *lagging* is the unverified map main lets this caller take instead of waiting
    (``session_units_by_slot``'s ``servable``; None for a strict caller and for one
    choosing a write destination). It is returned when a listing is already running.
    """
    with su._SLOT_SCAN_DONE:
        if lagging is not None and su._SLOT_SCAN_STATE["running"]:
            return lagging
        want = su._SLOT_SCAN_STATE["started"] + 1
        while True:
            if su._SLOT_SCAN_STATE["done"] >= want:
                outcome = su._SLOT_SCAN_STATE["outcome"]
                break
            if not su._SLOT_SCAN_STATE["running"]:
                su._SLOT_SCAN_STATE["running"] = True
                su._SLOT_SCAN_STATE["started"] += 1
                mine = su._SLOT_SCAN_STATE["started"]
                outcome = None
                break
            su._SLOT_SCAN_DONE.wait()
    if outcome is None:
        try:
            # The clock, then the stat, then the listing, as main takes them
            # (``_next_trust``), so the trust record names a stat no older than the list.
            now_ns, stat_key = su._monotonic_ns(), su._root_stat_key(root)
            by_slot, unproven_names = _list_slot_index(root, stat_key, now_ns)
            outcome = ("ok", by_slot, unproven_names)
        except _RootUnlistable as unlistable:
            outcome = ("error", unlistable.args[0], ())
        finally:
            with su._SLOT_SCAN_DONE:
                su._SLOT_SCAN_STATE["running"] = False
                if outcome is not None:
                    su._SLOT_SCAN_STATE["done"] = mine
                    su._SLOT_SCAN_STATE["outcome"] = outcome
                su._SLOT_SCAN_DONE.notify_all()
    kind, value, unproven = outcome
    if kind == "error":
        if strict:
            raise value
        return {}
    if strict:
        try:
            su._refuse_unprovable_unit(root, unproven, omit_disproved=omit_disproved)
        except su.ListedUnitUnreadable:
            # A header that is there by now was published while the listing read the unit:
            # a session that just opened. The next listing names it, and a header is written
            # once, so each round is for another unit. One being removed stays refused.
            if not su._any_now_provable(root, unproven):
                raise
            return shared_listing(root, strict=True, omit_disproved=omit_disproved)
    return value  # type: ignore[no-any-return]


def _list_slot_index(
    root: Path, stat_key: "tuple[Any, ...] | None", now_ns: int
) -> "tuple[dict[str, tuple[str, ...]], tuple[str, ...]]":
    """The listing half of :func:`session_units_by_slot`, run by :func:`shared_listing`.

    Returns the map and the children it could not prove. An ``OSError`` from listing
    the root propagates; what a caller does with it, and the unprovable-unit check a
    strict caller makes, are the caller's (:func:`shared_listing`).
    """
    local_changes = su._LOCAL_UNIT_CHANGES[0]
    try:
        names = sorted(os.listdir(root))
        listed_ns = su._monotonic_ns()
    except OSError as exc:
        # No store, or one that could not be scanned. A read takes the empty listing;
        # a caller that would VALIDATE against the listing gets the failure instead,
        # because an empty listing taken for a scan that failed would let it validate
        # against a record that is not there (:func:`shared_listing`).
        raise _RootUnlistable(exc) from exc
    fingerprint = su._slot_root_fingerprint(root, names)
    cached = su._slot_index
    if (
        cached is not None
        and cached[0] == fingerprint
        and not su._any_now_provable(root, cached[2])
    ):
        su._SLOT_INDEX_TRUST[0] = su._next_trust(stat_key, cached, now_ns, listed_ns)
        su._SLOT_INDEX_LISTED[0] = (cached, local_changes)
        return cached[1], cached[2]
    rows: "dict[str, list[tuple[int, str]]]" = {}
    unproven: list[str] = []
    # Headers proved by the previous listing of this same root are reused, so a rebuild
    # reads only the units that are new since then. A header is written once
    # and never rewritten, and a unit's directory name folds from its id, so a name seen
    # in both listings is the same unit with the same header. Names that left the listing
    # are dropped from the memo, so a purged unit recreated later is read again.
    # shortcut: a purge AND re-create of the same unit id between two listings, never seen
    # absent, keeps the old header; unit ids are fresh per ACP session, so this does not
    # happen in a gateway. Key the memo on each directory's inode if that ever changes.
    # Reused only while the map it was built with is still the cached one, so a caller
    # that drops ``_slot_index`` to force a fresh scan gets every header read again.
    root_id = fingerprint[:3]
    held_memo = su._PROVED_ROWS[0]
    prior = _ProvedRows()
    if held_memo is None:
        # A new process: the rows an earlier one proved (``slot_index_file``). With none
        # it reads every header, as main's first listing does: the map must name every
        # unit, and a write destination is chosen from it.
        prior = _ProvedRows(slot_index_file.load(root, root_id))
        prior.filed = bool(prior)
    elif held_memo[0] == root_id and held_memo[2] is su._slot_index:
        held = held_memo[1]
        prior = held if isinstance(held, _ProvedRows) else _ProvedRows(held)
    # When the listing only GAINED names since the map this memo built, read just those
    # and change only the slots they joined; any name of the memo gone from the listing
    # (names are unique, so the count says it) rebuilds in full. ``prior`` is non-empty
    # here only when it is this map's own memo or rows a new process loaded from the
    # file, and the file's rows never extend a map.
    visit: "list[str] | None" = None
    if cached is not None and held_memo is not None and prior:
        visit = [name for name in names if name not in prior]
        if len(names) - len(visit) != len(prior):
            visit = None
    memo = _ProvedRows()
    fresh: "dict[str, tuple[str, str, int] | None]" = {}
    for name in names if visit is None else visit:
        if name in prior:
            row = prior[name]
            memo[name] = row
            if row is not None:
                rows.setdefault(row[0], []).append((row[2], row[1]))
            continue
        parsed = su._proved_header(root / name)
        if parsed is None:
            # Kept, not forgotten. ``create`` makes the directory and PUBLISHES the
            # header as a second step, so a scan landing inside that window sees a
            # store with nothing to prove -- and the header then arrives INSIDE the
            # directory, which does not touch the root's mtime or child count. The
            # fingerprint alone would therefore stay valid over a map that is
            # missing a real unit, and the miss would outlive the window until some
            # unrelated child churn happened to invalidate it. Naming the
            # unprovable children is what bounds that: a cache hit re-checks just
            # those, which is nothing at all in the ordinary case.
            unproven.append(name)
            continue
        unit_slot = parsed.get("slot")
        unit_id = parsed.get("id")
        if not isinstance(unit_slot, str) or not unit_slot or not isinstance(unit_id, str):
            # Provable as a store but not attributable to a slot -- a session that
            # never ran on one. It is not a pending unit and cannot become one: the
            # header is written once. So it is not re-checked.
            fresh[name] = None
            continue
        created = parsed.get("createdAt")
        # A header with no usable ``createdAt`` still belongs to the slot, and
        # dropping it would silently lose that unit's updates. It sorts FIRST, the
        # position that lets any dated unit's later state win over it.
        order = created if isinstance(created, int) and not isinstance(created, bool) else 0
        fresh[name] = (unit_slot, unit_id, order)
        rows.setdefault(unit_slot, []).append((order, unit_id))
    if visit is not None and cached is not None:
        # Only the slots a new unit joined change, and only their own units are looked
        # at: the map names them, and each one's row is under its directory name.
        for key, found in rows.items():
            for unit in cached[1].get(key, ()):
                row = prior[su._store_name(unit)]
                if row is not None:
                    found.append((row[2], unit))
    by_slot = {key: tuple(unit for _order, unit in sorted(found)) for key, found in rows.items()}
    if visit is not None and cached is not None:
        by_slot = {**cached[1], **by_slot}
        # The held rows themselves, changed only here, where nothing below can fail.
        memo = prior
    else:
        memo.filed = prior.filed
        memo.gone = prior.gone + len(prior) - len(memo)
        memo.unsaved = {name: row for name, row in prior.unsaved.items() if name in memo}
    memo.update(fresh)
    # Counted across listings: chats started minutes apart add one unit to each.
    memo.unsaved.update(fresh)
    built = (fingerprint, by_slot, tuple(unproven))
    su._PROVED_ROWS[0] = (root_id, memo, built)
    su._slot_index = built
    su._SLOT_INDEX_TRUST[0] = su._next_trust(stat_key, built, now_ns, listed_ns)
    su._SLOT_INDEX_LISTED[0] = (built, local_changes)
    memo.keep(root, root_id)
    return by_slot, built[2]
