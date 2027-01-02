"""The hub's store half of a remote worker (rfc-conductor-remote-dispatch §2, §3).

A conductor on this gateway (the hub) can bind one of its items to a worker
session on another crew. Three store pieces serve that item, and nothing here
talks to a peer: the gateway half (:mod:`kiro_crew.dashboard.handlers.remote_ingest`)
fetches and calls these.

* :func:`apply_remote_bind` records the pair ``worker_session_key`` (the PEER's
  slot key) + ``worker_instance_id`` (the crew). No binding file is written: no
  local worker exists to resolve one, and the peer's own mailbox is its binding.
* :func:`apply_remote_report` writes a report the peer's worker made, ingested on
  the conductor's read. It is a worker-owned write like
  :func:`~kiro_crew.work_ledger_writes.apply_worker_report`, with one difference:
  ``last_report_at`` is the PEER's stamp, which is what keys the ingest so a
  repeat read adds nothing, and ``received_at`` is the hub's clock at filing,
  which the quiet-window rules measure from.
* The remote state record (``work-ledger/remote/<board>/<item>.json``) holds what
  the hub last learnt about the peer slot: ``running``, ``closed``,
  ``pending_approval``, the crew's connection state and since when it is down. It
  is a gateway observation like the undelivered record, kept outside the
  conductor's directory so a rebuild never prunes it. With none yet, both
  liveness answers read ``False``.
"""

from __future__ import annotations

import fnmatch
import os
import re
import threading
from collections import OrderedDict
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from time import time_ns
from typing import Any, Callable

from kiro_crew.conductor_patrol import PATROL_INTERVAL_SECS
from kiro_crew.session_ledger import _store_name, resolved_within
from kiro_crew.work_ledger_records import (
    BLOCKED_REASONS,
    CODE_ALREADY_BOUND,
    CODE_INVALID_STATUS,
    CODE_INVALID_VALUE,
    CODE_ITEM_CLOSED,
    CODE_UNKNOWN_ITEM,
    MAX_SUMMARY_CHARS,
    WORKER_STATUSES,
    WorkItem,
    WorkLedgerError,
    _now_iso,
    logger,
    parse_stamp,
)
from kiro_crew.work_ledger_rules import (
    _require_artifacts,
    _require_choice,
    _require_deliverables,
    _require_pr,
    _require_text,
)
from kiro_crew.work_ledger_store import (
    _CONDUCTOR_FILE,
    _ITEMS_DIR,
    _REMOTE_DIR,
    RESERVED_ROOT_DIRS,
    _commit_item_locked,
    _read_json_record,
    _require_item_id,
    _work_ledger_root,
    _write_record,
    conductor_dir,
    item_lock,
    read_work_item,
)
from kiro_crew.work_vocab import (
    MAX_RETIRED_BINDINGS,
    WORK_CONDUCTOR_RETIRE_REASONS,
    WORK_MAX_INSTANCE_ID_CHARS,
    WORK_MAX_PEER_SLOT_CHARS,
    WORK_REASON_STATUSES,
    coerce_deliverables,
    coerce_retired_bindings,
    merge_peer_deliverables,
    verdict_after_report,
)

#: The root directory of the remote state records; one of the store's reserved dirs.
REMOTE_DIR = _REMOTE_DIR

#: Longest crew id kept, the cap the instance registry puts on an id.
MAX_INSTANCE_ID_CHARS = WORK_MAX_INSTANCE_ID_CHARS

#: Longest peer slot key kept, the cap ``bind`` puts on a worker key.
MAX_PEER_SLOT_CHARS = WORK_MAX_PEER_SLOT_CHARS

#: The crew connection states a record may hold (``TunnelState`` values) plus
#: ``unknown`` for a crew the registry does not name.
CREW_STATES: frozenset[str] = frozenset(
    {"connected", "connecting", "disconnected", "error", "stopped", "unknown"}
)


def remote_dir() -> Path:
    return _work_ledger_root() / REMOTE_DIR


def remote_state_path(board: str, item_id: str) -> Path:
    """Where *board*'s remote record for *item_id* lives. Raises on a bad key or id."""
    if not board or "\0" in board:
        raise WorkLedgerError(f"invalid slot key: {board!r}", code=CODE_INVALID_VALUE)
    checked = _require_item_id(item_id)
    resolved = resolved_within(remote_dir(), f"{_store_name(board)}/{checked}.json")
    if resolved is None:
        raise WorkLedgerError(f"path traversal blocked for {board!r}", code=CODE_INVALID_VALUE)
    return resolved


@dataclass
class RemoteState:
    """What the hub last learnt about one remote worker's slot."""

    running: bool = False
    closed: bool = False
    pending_approval: bool = False
    crew_state: str = "unknown"
    crew_down_since: str | None = None
    ingested_at: str | None = None
    #: When a pull of this item was last tried, whatever came of it. Reads pull
    #: the items tried longest ago first, so a slow crew cannot starve the rest.
    attempted_at: str | None = None
    #: Why the last pull did not ingest, a stable code, or ``None``.
    error: str | None = None
    #: A digest of the peer snapshot whose filing last failed to reach the crew log,
    #: and when. A pull retries that same snapshot only after
    #: ``UNRECORDED_RETRY_SECS``, so a log that keeps refusing costs one audited
    #: attempt per window, not one per pull; a changed snapshot is filed at once.
    unrecorded_key: str | None = None
    unrecorded_at: str | None = None
    #: Whether the last pull read the crew's slot list. ``False`` means ``running``
    #: and ``closed`` are carried over from an older read.
    roster_read: bool = False
    roster_read_at: str | None = None
    #: The CURRENT binding's newest filed peer stamp (wave 8): a peer snapshot no
    #: newer is not news. Each crew stamps with its own clock, so a retired
    #: worker's stamp must not gate its replacement. ``report_floor_known`` False
    #: (a record from before wave 8) falls back to the item's ``last_report_at``.
    report_floor: str | None = None
    report_floor_known: bool = False
    #: Which binding this record describes, ``"<crew>/<slot>"`` (wave 8), or
    #: ``None`` for a fresh record or one from before wave 8. A record naming
    #: another pair than the item's is stale: nothing is ingested on it and no
    #: replacement may bind until a fresh one is stored.
    binding: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "running": self.running,
            "closed": self.closed,
            "pending_approval": self.pending_approval,
            "crew_state": self.crew_state,
            "crew_down_since": self.crew_down_since,
            "ingested_at": self.ingested_at,
            "attempted_at": self.attempted_at,
            "error": self.error,
            "unrecorded_key": self.unrecorded_key,
            "unrecorded_at": self.unrecorded_at,
            "roster_read": self.roster_read,
            "roster_read_at": self.roster_read_at,
            "report_floor": self.report_floor,
            "report_floor_known": self.report_floor_known,
            "binding": self.binding,
        }

    @classmethod
    def from_dict(cls, raw: Any) -> RemoteState:
        """Coerce a stored record. Never raises; a bad field reads as its default."""
        if not isinstance(raw, dict):
            return cls()

        def _flag(name: str) -> bool:
            return raw.get(name) is True

        def _text(name: str) -> str | None:
            value = raw.get(name)
            return value[:64] if isinstance(value, str) and value else None

        crew_state = raw.get("crew_state")
        return cls(
            running=_flag("running"),
            closed=_flag("closed"),
            pending_approval=_flag("pending_approval"),
            crew_state=crew_state if crew_state in CREW_STATES else "unknown",
            crew_down_since=_text("crew_down_since"),
            ingested_at=_text("ingested_at"),
            attempted_at=_text("attempted_at"),
            error=_text("error"),
            unrecorded_key=_text("unrecorded_key"),
            unrecorded_at=_text("unrecorded_at"),
            roster_read=_flag("roster_read"),
            roster_read_at=_text("roster_read_at")
            or (_text("ingested_at") if _flag("roster_read") else None),
            report_floor=_text("report_floor"),
            report_floor_known=_flag("report_floor_known"),
            binding=_binding(raw.get("binding")),
        )


def _binding(value: Any) -> str | None:
    """A stored binding identity, at the pair's own caps, or ``None``."""
    cap = MAX_INSTANCE_ID_CHARS + 1 + MAX_PEER_SLOT_CHARS
    return value if isinstance(value, str) and 0 < len(value) <= cap else None


def binding_id(item: WorkItem) -> str | None:
    """*item*'s current remote pair as a :attr:`RemoteState.binding`, or ``None``."""
    if not item.worker_instance_id or not item.worker_session_key:
        return None
    return f"{item.worker_instance_id}/{item.worker_session_key}"


def read_remote_state(board: str, item_id: str) -> RemoteState | None:
    """The stored record, or ``None`` when there is none or it is unreadable."""
    try:
        raw = _read_json_record(remote_state_path(board, item_id))
    except (WorkLedgerError, OSError):
        return None
    return None if raw is None else RemoteState.from_dict(raw)


def write_remote_state(board: str, item_id: str, state: RemoteState) -> None:
    path = remote_state_path(board, item_id)
    from kiro_crew.owner_only_files import mkdirs_owner_only

    mkdirs_owner_only(path.parent)
    _write_record(path, state.to_dict())
    try:
        from kiro_crew.dashboard import crew_work

        crew_work.remote_moved(board, item_id, state)
    except Exception:  # noqa: BLE001
        logger.debug("crew work refresh failed for %s", item_id, exc_info=True)


def remote_liveness(board: str, item: WorkItem) -> tuple[bool, bool] | None:
    """``(running, closed)`` for a remote item from its stored record, else ``None``.

    ``None`` means *item* is not remote and the caller asks its own slot table.
    A remote item never reaches the peer from here: the answer is what the last
    ingest stored, so a read row and the wake gate agree. With no record yet both
    read ``False``. Never raises.

    A stored ``running`` counts only while the crew is up and the last pull that
    read its slot list is within :data:`REMOTE_PULL_FRESH_SECS`. A down crew keeps its last
    answers (``_mark_down``), so without this a worker last seen running on a crew
    that went away would never read quiet-and-not-running and never go stale.
    """
    if not item.worker_instance_id:
        return None
    try:
        stored = read_remote_state(board, item.item_id)
    except Exception:  # noqa: BLE001 - a liveness read must not fail a read or a tick
        logger.debug("remote state read failed for %s", item.item_id, exc_info=True)
        stored = None
    if stored is None:
        return False, False
    running = stored.running and _crew_seen_recently(stored) and _fresh(stored.roster_read_at)
    return running, stored.closed


def _crew_seen_recently(stored: RemoteState, now: datetime | None = None) -> bool:
    """Whether *stored*'s crew is up and a pull reached it within the fresh bound."""
    if stored.crew_state not in ("connected", "connecting"):
        return False
    return _fresh(stored.ingested_at, now)


def _fresh(stamp: str | None, now: datetime | None = None) -> bool:
    moment = parse_stamp(stamp) if stamp else None
    if moment is None:
        return False
    age = ((now or datetime.now(timezone.utc)) - moment).total_seconds()
    return -REMOTE_PULL_FRESH_SECS < age <= REMOTE_PULL_FRESH_SECS


def item_liveness(
    board: str,
    item: WorkItem,
    *,
    running: Any,
    closed: Any,
    looping: Any = None,
    held: Any = None,
    remote: tuple[bool, bool] | None = None,
) -> tuple[bool, bool, bool, bool]:
    """``(running, closed, looping, held)`` for *item*'s worker, the one answer every reader uses.

    A remote item answers from its stored record (:func:`remote_liveness`) and never
    from this gateway's slot table, where the peer's key names nothing; it holds no
    local loop. A local item asks the resolvers with its worker key. The read
    rows, the board and the wake probe all call this, so they cannot disagree.

    *remote* is that stored answer already read (off the event loop, by a route);
    omitted, a remote item's record is read here, which blocks.
    """
    if item.worker_instance_id and remote is None:
        remote = remote_liveness(board, item)
    if item.worker_instance_id and remote is not None:
        return remote[0], remote[1], False, False
    key = item.worker_session_key or ""
    return (
        bool(running(key)),
        bool(closed(key)),
        bool(looping(key)) if looping else False,
        bool(held(key)) if held else False,
    )


def remote_liveness_map(board: str, items: Any) -> dict[str, tuple[bool, bool]]:
    """``{item_id: (running, closed)}`` for every remote item in *items*. BLOCKING."""
    out: dict[str, tuple[bool, bool]] = {}
    for item in items:
        answer = remote_liveness(board, item)
        if answer is not None:
            out[item.item_id] = answer
    return out


def _open_remote_items(board_dir: Path) -> list[WorkItem]:
    """The open items in *board_dir* bound to a worker on a crew. Never raises."""
    try:
        entries = sorted((board_dir / _ITEMS_DIR).glob("it_*.json"))
    except OSError:
        return []
    out: list[WorkItem] = []
    for entry in entries:
        try:
            raw = _read_json_record(entry)
        except Exception:  # noqa: BLE001 - one torn file must not hide the rest
            raw = None
        if not isinstance(raw, dict):
            continue
        item = WorkItem.from_dict(raw)
        if item.worker_instance_id and item.worker_session_key and not item.is_terminal:
            out.append(item)
    return out


#: :func:`_has_pending_close` per items directory, ``path -> (stamp, crews)``. Every
#: writer replaces an item file whole through ``atomic_write`` (a temp file in the
#: directory, then a rename), and a removal unlinks one, so an unchanged
#: ``(st_ino, st_mtime_ns)`` means an unchanged set of item files. The close sweep
#: (``remote_puller.sweep_closes``) walks every board on every patrol tick, and
#: reading each item file each time took it past its bound on a busy home.
#:
#: shortcut: a hand edit made in place leaves the directory's stamp alone and is
#: seen only once the directory next changes; no writer here edits in place.
#:
#: At most :data:`_PENDING_CLOSE_MEMO_MAX` entries of at most
#: :data:`_PENDING_CLOSE_CREWS_MAX` crews, each id capped on write
#: (:data:`MAX_INSTANCE_ID_CHARS`). An answer naming more crews is used for its call
#: and not kept.
_PENDING_CLOSE_MEMO: OrderedDict[str, tuple[tuple[int, int], frozenset[str]]] = OrderedDict()
_PENDING_CLOSE_MEMO_MAX = 4096
_PENDING_CLOSE_CREWS_MAX = 64
_PENDING_CLOSE_MEMO_LOCK = threading.Lock()
#: How long after a directory's last change its answer may be kept. A write in the
#: same timestamp tick as the stamp a walk started under leaves that stamp as it
#: was, so a directory changed this recently is walked again on the next call. Two
#: seconds covers the coarsest timestamp in common use (FAT's).
_PENDING_CLOSE_SETTLED_NS = 2_000_000_000


def _items_stamp(items: Path) -> tuple[int, int] | None:
    """*items*' ``(st_ino, st_mtime_ns)``, or ``None`` when it has no usable one."""
    try:
        st = items.stat()
    except OSError:
        return None
    return (st.st_ino, st.st_mtime_ns) if st.st_ino else None


def _has_pending_close(board_dir: Path) -> frozenset[str]:
    """The crews holding a peer slot still to close on *board_dir*, empty for none. Never raises.

    Reads the item files only when the items directory changed since the answer
    kept in :data:`_PENDING_CLOSE_MEMO`.
    """
    items = board_dir / _ITEMS_DIR
    key = str(items)
    before = _items_stamp(items)
    settled = before is not None and time_ns() - before[1] >= _PENDING_CLOSE_SETTLED_NS
    if before is not None:
        with _PENDING_CLOSE_MEMO_LOCK:
            kept = _PENDING_CLOSE_MEMO.get(key)
            if kept is not None and kept[0] == before:
                _PENDING_CLOSE_MEMO.move_to_end(key)
                return kept[1]
    found, whole = _walk_pending_close(items)
    if before is None or not settled:
        return found
    # A walk that could not read every file is not kept: the file it missed may
    # name another crew, and its next read may succeed.
    if whole and len(found) <= _PENDING_CLOSE_CREWS_MAX and _items_stamp(items) == before:
        with _PENDING_CLOSE_MEMO_LOCK:
            _PENDING_CLOSE_MEMO[key] = (before, found)
            _PENDING_CLOSE_MEMO.move_to_end(key)
            while len(_PENDING_CLOSE_MEMO) > _PENDING_CLOSE_MEMO_MAX:
                _PENDING_CLOSE_MEMO.popitem(last=False)
    return found


def _walk_pending_close(items: Path) -> tuple[frozenset[str], bool]:
    """``(crews, whole)``: the crews of every slot still to close in *items*, and
    whether every file was read. Never raises."""
    try:
        with os.scandir(items) as listing:
            names = sorted(
                entry.name for entry in listing if fnmatch.fnmatch(entry.name, "it_*.json")
            )
    except OSError:
        return frozenset(), False
    whole = True
    crews: set[str] = set()
    for name in names:
        entry = items / name
        try:
            raw = _read_json_record(entry)
        except Exception:  # noqa: BLE001 - one torn file must not hide the rest
            raw = None
        if not isinstance(raw, dict):
            whole = False
            continue
        item = WorkItem.from_dict(raw)
        crews.update(
            b["worker_instance_id"] for b in item.retired_bindings if b["state"] == "retired"
        )
        # A closed item left bound has no retire yet: a sweep records it once its crew is connected.
        if item.is_terminal and item.worker_instance_id and item.worker_session_key:
            crews.add(item.worker_instance_id)
    return frozenset(crews), whole


def _board_dirs() -> list[Path]:
    try:
        return [d for d in _work_ledger_root().iterdir() if d.name not in RESERVED_ROOT_DIRS]
    except OSError:
        return []


def open_remote_bindings() -> dict[str, int]:
    """``{crew instance id: open remote bindings}`` across every ledger here. BLOCKING.

    The hub's reservations (RFC §2b, wave 5): each open item bound to a worker on
    a crew reserves one estimate there, a ``done`` worker the conductor keeps open
    included. Derived from the item files, never stored. An unreadable file or
    directory counts nothing: the peer gate, not this count, admits a create.
    """
    counts: dict[str, int] = {}
    for board in _board_dirs():
        for item in _open_remote_items(board):
            crew = str(item.worker_instance_id)
            counts[crew] = counts.get(crew, 0) + 1
    return counts


def board_has_open_remote(slot_key: str) -> bool:
    """Whether *slot_key*'s ledger needs a pull from its crews. BLOCKING.

    A ledger qualifies with an open crew-bound item, or with a peer slot still to
    close (wave 8), closed by a sweep once its crew is connected. Such a slot
    reserves nothing (:func:`open_remote_bindings`). A ledger with only local
    items answers ``False``, so its patrol tick makes no peer call. Never raises.
    """
    try:
        board = conductor_dir(slot_key)
    except WorkLedgerError:
        return False
    return bool(_open_remote_items(board)) or bool(_has_pending_close(board))


def boards_with_pending_close(crew_ok: Callable[[str], bool] | None = None) -> list[str]:
    """The conductor keys of every ledger here holding a peer slot still to close. BLOCKING.

    With *crew_ok*, only a ledger where one such slot's crew passes it. Local file
    reads only. Walks every board, its closed items included, so a slot
    retired before its item closed is still found once that conductor's patrol has
    stopped; a board whose items directory is unchanged since its last kept walk is
    answered from :data:`_PENDING_CLOSE_MEMO` with one stat. The key comes from the
    board's own header, and a header whose key does
    not name the directory it sits in is skipped, so a close never runs against a
    board it cannot address. Never raises.
    """
    keys: list[str] = []
    for board in _board_dirs():
        crews = _has_pending_close(board)
        if crew_ok is not None:
            crews = frozenset(c for c in crews if crew_ok(c))
        if not crews:
            continue
        try:
            raw = _read_json_record(board / _CONDUCTOR_FILE)
        except Exception:  # noqa: BLE001 - one torn header must not hide the rest
            raw = None
        key = raw.get("slot_key") if isinstance(raw, dict) else None
        if not isinstance(key, str) or not key:
            continue
        # By name, not by path: ``conductor_dir`` resolves symlinks and the listed
        # directory does not, so a data home under a symlinked $HOME would match none.
        if _store_name(key) != board.name:
            continue
        try:
            conductor_dir(key)
        except WorkLedgerError:
            continue
        keys.append(key)
    return sorted(keys)


#: How old a remote item's last good pull may be before the probe stops trusting
#: the hub's copy of its fields. The hub pulls a board once per work-ledger patrol
#: tick (:mod:`kiro_crew.dashboard.handlers.remote_puller`), so two intervals: one
#: slow or skipped pull never drops the person-wait hold, and a patrol that stopped
#: pulling does within two ticks.
REMOTE_PULL_FRESH_SECS = 2 * PATROL_INTERVAL_SECS


def remote_pull_fresh(board: str, item: WorkItem, now: datetime | None = None) -> bool:
    """Whether the hub's copy of remote *item* is recent enough to stand for the peer's.

    True only when the last pull reached the crew connected, read its slot list,
    filed without error, and did so within :data:`REMOTE_PULL_FRESH_SECS`. Anything else, a missing or
    unreadable record included, answers ``False``. Never raises.
    """
    try:
        stored = read_remote_state(board, item.item_id)
    except Exception:  # noqa: BLE001 - a doubt answers not fresh
        return False
    if stored is None or stored.crew_state != "connected" or stored.error is not None:
        return False
    if not stored.roster_read:
        # The slot list was not read, so whether the worker is gone is unknown.
        return False
    return _crew_seen_recently(stored, now)


def _require_peer_text(value: Any, cap: int, name: str) -> str:
    text = _require_text(value, cap, name)
    if "\0" in text or "/" in text or "\\" in text:
        raise WorkLedgerError(f"{name} has a bad shape", code=CODE_INVALID_VALUE, field=name)
    return text


def apply_remote_bind(
    slot_key: str, item_id: str, *, worker_session_key: Any, worker_instance_id: Any
) -> dict[str, Any]:
    """Bind *item_id* to a peer slot on a crew. Conductor-owned fields only.

    Refuses as the local bind does: an unknown, closed or already bound item. Writes
    no binding file, so no local session can resolve this item as its own.
    """
    checked_id = _require_item_id(item_id)
    slot = _require_peer_text(worker_session_key, MAX_PEER_SLOT_CHARS, "worker_session_key")
    crew = _require_peer_text(worker_instance_id, MAX_INSTANCE_ID_CHARS, "worker_instance_id")
    with item_lock(slot_key, checked_id, create=False):
        item = read_work_item(slot_key, checked_id)
        if item is None:
            raise WorkLedgerError(
                f"unknown item {checked_id!r}", code=CODE_UNKNOWN_ITEM, field="item_id"
            )
        if item.is_terminal:
            raise WorkLedgerError(f"item {checked_id!r} is {item.state}", code=CODE_ITEM_CLOSED)
        if item.worker_session_key:
            raise WorkLedgerError(
                f"item {checked_id!r} is already bound",
                code=CODE_ALREADY_BOUND,
                field="worker_session_key",
            )
        item.worker_session_key = slot
        item.worker_instance_id = crew
        # The crew has not reported, and a wake_at on a released item was left by an
        # earlier local worker (apply_local_release keeps it), never this one.
        item.wake_at = None
        item.status = None
        item.reason = None
        event = _commit_item_locked(slot_key, item, "bind", f"{slot} on crew {crew}")
    return {"conductor": None, "item": item, "event": event}


#: The refusal for a retire while every kept binding still waits to be closed.
CODE_RETIRED_HISTORY_FULL = "retired_history_full"

#: Why a binding was retired (rfc §5b): the hub's own ``crew_unreachable``, or a
#: reason the owning conductor gives on ``work_ledger_record action=retire``.
RETIRE_REASONS: frozenset[str] = frozenset({"crew_unreachable", *WORK_CONDUCTOR_RETIRE_REASONS})

#: The hub's own retire of a CLOSED item's binding, which leaves its peer slot to
#: close (rfc §5c): ``owner_closed`` when the close came in a turn the owner sent,
#: so the slot is closed as soon as its crew is connected; ``item_closed`` from any
#: other turn, so the slot is closed only once it is idle and its worker reported
#: ``done``. These, and only these, are admitted on a closed item.
CLOSE_RETIRE_REASONS: frozenset[str] = frozenset({"owner_closed", "item_closed"})


def apply_remote_retire(
    slot_key: str,
    item_id: str,
    *,
    worker_session_key: Any,
    worker_instance_id: Any,
    reason: Any,
) -> dict[str, Any]:
    """Retire an item's current remote binding. Conductor-owned, event kind ``retire``.

    Reached only through ``remote_ingest._record_retire``: the hub's own ingest
    (``crew_unreachable``) and the owning conductor's ``work_ledger_record
    action=retire`` (``login_blocked``, ``wrong_crew``), and the hub's close of a
    remote item (:data:`CLOSE_RETIRE_REASONS`, the only reasons a CLOSED item
    takes). Needs the item still bound to exactly this pair; moves the pair into ``retired_bindings`` and leaves the item
    unbound, so the next ingest reads nothing from that slot and a placement may
    bind it again. Marking an entry ``destroyed`` once its slot is closed belongs to
    the peer half (wave 8b).
    """
    checked_id = _require_item_id(item_id)
    slot = _require_peer_text(worker_session_key, MAX_PEER_SLOT_CHARS, "worker_session_key")
    crew = _require_peer_text(worker_instance_id, MAX_INSTANCE_ID_CHARS, "worker_instance_id")
    checked_reason = _require_choice(
        reason, RETIRE_REASONS | CLOSE_RETIRE_REASONS, "reason", CODE_INVALID_VALUE
    )
    with item_lock(slot_key, checked_id, create=False):
        item = read_work_item(slot_key, checked_id)
        if item is None:
            raise WorkLedgerError(
                f"unknown item {checked_id!r}", code=CODE_UNKNOWN_ITEM, field="item_id"
            )
        # A close reason retires a closed item's binding and nothing else; every
        # other reason needs the item open.
        if item.is_terminal != (checked_reason in CLOSE_RETIRE_REASONS):
            raise WorkLedgerError(f"item {checked_id!r} is {item.state}", code=CODE_ITEM_CLOSED)
        if item.worker_session_key != slot or item.worker_instance_id != crew:
            raise WorkLedgerError(
                f"item {checked_id!r} is not bound to that crew session",
                code=CODE_INVALID_VALUE,
            )
        history = [dict(b) for b in item.retired_bindings]
        history.append(
            {
                "worker_session_key": slot,
                "worker_instance_id": crew,
                "branch": item.artifacts.get("branch") or None,
                "state": "retired",
                "reason": checked_reason,
                "retired_at": _now_iso(),
                "destroyed_at": None,
            }
        )
        item.retired_bindings = _trim_history(history)
        item.worker_session_key = None
        item.worker_instance_id = None
        event = _commit_item_locked(
            slot_key, item, "retire", f"retired the binding on crew {crew}: {checked_reason}"
        )
    return {"conductor": None, "item": item, "event": event}


def apply_remote_destroy(
    slot_key: str, item_id: str, *, worker_session_key: Any, worker_instance_id: Any
) -> dict[str, Any]:
    """Mark a ``retired`` binding ``destroyed``: its peer slot is closed. Event ``destroy``.

    Conductor-owned, reached only from the hub after the peer confirmed the slot
    closed or gone. Moves no other field, so it is admitted on a closed item too.
    Refuses a pair the history does not hold as ``retired``.
    """
    checked_id = _require_item_id(item_id)
    slot = _require_peer_text(worker_session_key, MAX_PEER_SLOT_CHARS, "worker_session_key")
    crew = _require_peer_text(worker_instance_id, MAX_INSTANCE_ID_CHARS, "worker_instance_id")
    with item_lock(slot_key, checked_id, create=False):
        item = read_work_item(slot_key, checked_id)
        if item is None:
            raise WorkLedgerError(
                f"unknown item {checked_id!r}", code=CODE_UNKNOWN_ITEM, field="item_id"
            )
        history = [dict(b) for b in item.retired_bindings]
        entry = next(
            (
                b
                for b in history
                if b["state"] == "retired"
                and b["worker_session_key"] == slot
                and b["worker_instance_id"] == crew
            ),
            None,
        )
        if entry is None:
            raise WorkLedgerError(
                f"item {checked_id!r} holds no retired session {slot} on crew {crew}",
                code=CODE_INVALID_VALUE,
            )
        entry["state"], entry["destroyed_at"] = "destroyed", _now_iso()
        item.retired_bindings = coerce_retired_bindings(history)
        event = _commit_item_locked(
            slot_key, item, "destroy", f"closed the retired session on crew {crew}"
        )
    return {"conductor": None, "item": item, "event": event}


def _trim_history(history: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """*history* within :data:`MAX_RETIRED_BINDINGS`, oldest destroyed entry first out.

    A ``retired`` entry is never dropped: it is the only record that admits a
    ``close`` of its slot. A history of live entries only is refused
    ``retired_history_full``, so the binding stays current; an entry becomes
    ``destroyed`` (droppable) only once wave 8b closes its slot.
    """
    while len(history) > MAX_RETIRED_BINDINGS:
        gone = next((b for b in history if b["state"] == "destroyed"), None)
        if gone is None:
            raise WorkLedgerError(
                f"{MAX_RETIRED_BINDINGS} retired sessions still wait to be closed",
                code=CODE_RETIRED_HISTORY_FULL,
            )
        history.remove(gone)
    return coerce_retired_bindings(history)


def apply_remote_report(
    slot_key: str,
    item_id: str,
    *,
    status: Any,
    summary: Any,
    artifacts: Any = None,
    pr: Any = None,
    reason: Any = None,
    reported_at: Any,
    peer_event_id: Any = None,
    deliverables: Any = None,
    keep_deliverables: int | None = None,
) -> dict[str, Any]:
    """Write one ingested peer report: the worker's fields, stamped *reported_at*.

    The same checks as a local report, and the item must be remote. *reported_at*
    is the peer's stamp, kept as ``last_report_at`` so the next ingest compares
    against it; ``received_at`` is the hub's own clock at filing, which the
    quiet-window rules measure from. *peer_event_id*, the peer's own id for the
    report, is the hub event's id verbatim, so filing the same peer event again
    adds no line. *deliverables* is the peer copy's rows the item has not taken, each
    added under the hub's next ``seq`` and naming the item's ``worker_instance_id``
    (:func:`~kiro_crew.work_vocab.merge_peer_deliverables`), and the item keeps the
    first *keep_deliverables* rows of that list, newest first (all by default; none
    leaves the item's list as it was).
    """
    checked_status = _require_choice(status, WORKER_STATUSES, "status", CODE_INVALID_STATUS)
    checked_summary = _require_text(summary, MAX_SUMMARY_CHARS, "summary", required=False)
    checked_artifacts = _require_artifacts(artifacts)
    checked_pr = _require_pr(pr)
    checked_deliverables = coerce_deliverables(deliverables)
    _require_deliverables([row["ref"] for row in checked_deliverables])
    checked_reason: str | None = None
    if reason is not None:
        checked_reason = _require_choice(reason, BLOCKED_REASONS, "reason", CODE_INVALID_VALUE)
        if checked_status not in WORK_REASON_STATUSES:
            checked_reason = None
    stamp = _require_text(reported_at, 64, "last_report_at")
    # The stamp is read back as a time (staleness, the next ingest's compare),
    # so a peer value that is not an ISO-8601 stamp is refused here.
    if parse_stamp(stamp) is None:
        raise WorkLedgerError(
            "last_report_at is not an ISO-8601 timestamp",
            code=CODE_INVALID_VALUE,
            field="last_report_at",
        )
    if peer_event_id is not None and not is_peer_event_id(peer_event_id):
        raise WorkLedgerError(
            "peer_event_id is not a work event id", code=CODE_INVALID_VALUE, field="peer_event_id"
        )
    checked_id = _require_item_id(item_id)
    with item_lock(slot_key, checked_id, create=False):
        # Strict: a read that fails raises, so ingest retries the report later
        # instead of reading "no such item" and passing it over.
        item = read_work_item(slot_key, checked_id, strict=True)
        if item is None:
            raise WorkLedgerError(
                f"unknown item {checked_id!r}", code=CODE_UNKNOWN_ITEM, field="item_id"
            )
        if item.is_terminal:
            raise WorkLedgerError(f"item {checked_id!r} is {item.state}", code=CODE_ITEM_CLOSED)
        if not item.worker_instance_id:
            raise WorkLedgerError(
                f"item {checked_id!r} has no remote worker", code=CODE_INVALID_VALUE
            )
        item.status = checked_status
        item.reason = checked_reason
        item.verdict = verdict_after_report(checked_status, item.verdict)
        # A peer report carries no discussion and no wake_at, and a report replaces
        # both, as the fold does on every report entry. Any wake_at here was left by
        # an earlier local worker (apply_local_release keeps it), never this one.
        item.discussion = None
        item.wake_at = None
        item.summary = checked_summary
        item.artifacts = checked_artifacts
        if checked_pr is not None:
            item.pr = checked_pr
        merged = merge_peer_deliverables(
            item.deliverables, checked_deliverables, item.worker_instance_id
        )
        rows = merged[:keep_deliverables]
        # A report never clears the list, so none kept leaves it as it was.
        if rows:
            item.deliverables = rows
        item.last_report_at = stamp
        item.last_report_status = checked_status
        # The hub's own clock, for the quiet-window rules: the peer's stamp above
        # is on another machine's clock and stays only as the ingest key.
        item.received_at = _now_iso()
        # The peer report's own identity rides into the hub event id, so two peer
        # reports filed in one second with the same text stay two events.
        event = _commit_item_locked(
            slot_key,
            item,
            "report",
            checked_summary,
            status=checked_status,
            id_salt="\0" + stamp,
            fixed_id=peer_event_id,
        )
    return {"item": item, "event": event}


#: A work event id as ``work_vocab.work_event_id`` spells one: 16 lowercase hex.
_EVENT_ID_SHAPE = re.compile(r"[0-9a-f]{16}")


def is_peer_event_id(value: Any) -> bool:
    """Whether *value* is shaped as a work event id, the only peer event id the hub
    stores."""
    return isinstance(value, str) and _EVENT_ID_SHAPE.fullmatch(value) is not None
