"""Conductor mode "Pause all": what a paused crew holds and what it stopped.

Kept next to the work ledger (``<data home>/work-ledger/crew-pause.json``) so a page
reload or a gateway restart still reads it. One record per paused root (``paused``):

* ``tree``: the root's crew when it was paused, every depth. While the record
  stands none of them, nor the root, may open a new session
  (:func:`blocks_create`).
* ``held``: the crew members that start no turn (:func:`holds_turn`): the whole
  tree at first, less each member whose own Continue the person pressed
  (:func:`release`). The root is held for the whole pause. A held session's
  patrol wakes are refused, and its queued and newly sent messages wait.
* ``stopped``: the members whose running turn the pause stopped: what Resume
  all continues.
* ``root_released``: the root itself starts turns again while the members the
  record still names stay held (a Resume that left a turn tearing down).
* ``ended``, when present: the ``stopped`` members a person stopped since
  (:func:`save_stops`), and the members whose turn a person's Stop was ending when the
  pause came. Resume all does not continue them; their own Continue does.
* ``owed``: the members whose turn the dispatch gate ended because of the pause
  (:func:`owe_turn`). They stay in ``stopped`` whatever their Stop answered.
* ``owner_only``: a remote credential's end paused it. Only turns the owner typed continue.

Beside ``paused`` the file keeps ``resuming``: per root, the stopped members of a
record Resume all dropped whose hand-backs have not finished
(:func:`forget_resuming`). A restart in between ends that Resume, so the load
holds them again (as :func:`keep_pending` does) and the next Resume all
continues them. ``cards_wait``: those from an ``owner_only`` record (:func:`cards_wait`).

An owed turn the file refused (:func:`owe_turn`) is kept in memory only, beside
the stored records and out of them: readers see both, every write first tries to
store both, and a write the size cap refuses with them stores the records alone,
so a write that shrinks the file always fits. While another Continue or a Resume
all can still be undone (:func:`continuing`), no write stores them: that undo
needs the room it freed back.

The routes in ``dashboard/handlers/crew_pause.py`` write it; the queue drain,
the sends, the autonudge fire and ``session_create`` read it. Reads are in
memory and take no lock: each write publishes a new map, never
editing the published ones, so a reader on the event loop never waits on a
writer's file write. The file is read once per data home (it is small and
capped; the dashboard reads it off-loop at startup with :func:`load`), and every
write goes through :func:`atomic_write`. A file that is there but cannot be read
is not read as empty: until a later call reads it, no crew counts as paused and
every write raises ``OSError``, since each write stores the whole map.
"""

from __future__ import annotations

import contextlib
import json
import logging
import threading
import weakref
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, AsyncIterator, Awaitable, Callable, Iterable, Iterator

from kiro_crew.atomic_write import atomic_write, read_bytes_with_retry
from kiro_crew.config.paths import data_home

logger = logging.getLogger(__name__)

#: The largest pause file read back; a bigger one is ignored as damaged.
MAX_FILE_BYTES = 256 * 1024

_lock = threading.Lock()
#: What readers see: the stored records with the memory-only owed turns added.
_records: dict[str, dict[str, Any]] = {}
#: What the file holds (or what the last write that the disk refused would have).
_stored: dict[str, dict[str, Any]] = {}
#: Per root, per field (``stopped``, ``owed``), the owed turns the pause file
#: refused (:func:`owe_turn`): in memory only, never in :data:`_stored`.
#: :func:`_ensure_loaded` empties it whenever the data home changes.
_memory_only: dict[str, dict[str, list[str]]] = {}  # process-cache-ok: reset per data home
#: The members whose Continue is between :func:`continuing` and its outcome.
#: Changed on the event loop only; :func:`_commit` reads it under ``_lock``.
_continuing: set[str] = set()
#: Of those, the ones whose Continue goes on with a turn the pause stopped, each with its
#: slot's ``_turns_started`` then: once a turn starts, that one goes on.
_continuing_owed: dict[str, int] = {}  # process-cache-ok: each entry goes as its Continue ends
#: The roots whose Resume all runs now (:func:`resuming_root`).
_resuming_roots: set[str] = set()
#: Per root, the stopped members of a record a Resume all dropped, until their
#: hand-backs finish: a turn its dispatch gate ends meanwhile is still continued
#: by that Resume. Stored with the records, so a restart does not lose them.
_resuming: dict[str, list[str]] = {}
#: The stopped members :func:`cards_wait` is true for, replaced and never edited. Stored.
_cards_wait: frozenset[str] = frozenset()
#: Per session a person stopped, once accepted: whether that Stop still names its last turn.
#: The slot owns the check, so it goes with the slot.
_stops: Any = weakref.WeakValueDictionary()  # process-cache-ok: weak, the slot's mark decides
_STOP_UNSAVED_TEXT = (
    "⚠️ The turn is stopped, but the Stop could not be saved. If Kiro Crew restarts before you "
    "resume the crew, this turn continues then. Press Stop again to save it."
)
_loaded_from: Path | None = None
#: The live state holds a Resume all hand-back the disk refused
#: (:func:`forget_resuming`). Every write stores the whole map, so the next one
#: that succeeds stores it.
_unsaved = False
#: ``None``, but for a file that was there and could not be understood: a pause it held is lost.
#: Then the roots that had a record since, which were lifted and not lost. Every write keeps it
#: (``damaged``) until :func:`nothing_lost`: a restart still knows which pauses to put back.
_seen: set[str] | None = None


def lost(root: str) -> bool:
    """Whether *root* can have been paused though no record says so: the file is not read yet, or
    was damaged when it was read."""
    return _loaded_from != _path() or (_seen is not None and root not in _seen)


def nothing_lost() -> None:
    """No pause is missing any more, so the next write leaves the damage out. BLOCKING."""
    global _seen
    with _lock:
        _seen = None


def _path() -> Path:
    return data_home() / "work-ledger" / "crew-pause.json"


def _keys(value: Any) -> list[str]:
    """The session keys a stored field names; anything but a list of keys is none."""
    if not isinstance(value, list):
        return []
    return sorted({k for k in value if isinstance(k, str) and k})


def _clean_paused(raw: Any) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    if not isinstance(raw, dict):
        return out
    for root, rec in raw.items():
        if not isinstance(root, str) or not root or not isinstance(rec, dict):
            continue
        keys = {field: _keys(rec.get(field)) for field in ("tree", "held", "stopped", "owed")}
        at = rec.get("paused_at")
        out[root] = {
            **keys,
            "paused_at": at if isinstance(at, str) else "",
            "root_released": rec.get("root_released") is True,
        }
        if ended := _keys(rec.get("ended")):
            out[root]["ended"] = ended
        if rec.get("owner_only"):
            out[root]["owner_only"] = True
    return out


def _clean_resuming(raw: Any) -> dict[str, list[str]]:
    if not isinstance(raw, dict):
        return {}
    out = {root: _keys(keys) for root, keys in raw.items() if isinstance(root, str) and root}
    return {root: keys for root, keys in out.items() if keys}


def _fold_resuming(
    records: dict[str, dict[str, Any]], resuming: dict[str, list[str]]
) -> dict[str, dict[str, Any]]:
    """Hold again what an unfinished Resume all still had to continue.

    The restart ended that Resume, so no hand-back is coming: the members stay
    paused until the next Resume all continues them.
    """
    for root, keys in resuming.items():
        _hold_pending(records, root, [k for k in keys if k != root], root_pending=root in keys)
    return records


def _ensure_loaded() -> None:
    """Load the file once per data home. Caller holds ``_lock``.

    Raises ``OSError`` when the file is there but cannot be read, and leaves it
    unread: a writer must not store a map built from nothing over it.
    """
    global _loaded_from, _cards_wait, _seen
    path = _path()
    if _loaded_from == path:
        return
    records: dict[str, dict[str, Any]] = {}
    wait: Any = []
    lost, seen = False, list[str]()
    try:
        if path.is_file() and not (lost := path.stat().st_size > MAX_FILE_BYTES):
            raw = json.loads(read_bytes_with_retry(path).decode("utf-8"))
            lost = not isinstance(raw, dict) or not isinstance(raw.get("paused"), dict)
            if isinstance(raw, dict):
                seen = _keys(raw.get("damaged"))
                resuming = _clean_resuming(raw.get("resuming"))
                clean = _clean_paused(raw.get("paused"))
                lost = lost or "damaged" in raw or len(clean) != len(raw["paused"])
                records = _fold_resuming(clean, resuming)
                wait = raw.get("cards_wait", None if resuming else [])
                if not isinstance(wait, list) or not all(isinstance(key, str) for key in wait):
                    # Nobody can say whose cards wait: then all do.
                    wait = [key for rec in records.values() for key in rec["stopped"]]
    except OSError as exc:
        logger.warning(
            "crew pause: could not read %s (%s); reading it again on next use", path, exc
        )
        raise
    except Exception:  # a damaged file pauses nothing, and is not re-read every turn
        records, lost = {}, True
        logger.warning("crew pause: could not read %s; no crew is paused", path, exc_info=True)
    # The file's ``resuming`` stays until the next write, which stores the
    # records it was folded into instead.
    _seen = {*seen} if lost else None
    _cards_wait = frozenset(wait)
    _publish(records, {}, {})
    _loaded_from = path


def load() -> None:
    """Read the pause file now. BLOCKING: the gateway calls it off-loop at startup.

    A file that cannot be read is logged and stays unread, so the next call reads it.
    """
    with _lock, contextlib.suppress(OSError):
        _ensure_loaded()


#: Preload tasks in flight, held so the loop does not drop them before they run.
_PRELOAD_TASKS: set[Any] = set()


async def startup_preload(_app: Any = None) -> None:
    """The gateway's startup hook: start :func:`load` in a worker thread and return.

    Nothing is awaited in front of the listener (``no-new-work-on-gateway-boot-path``).
    The read is a small capped file, so it has finished long before a crew is
    asked about. A reader that comes first never reads the file itself: it sees
    no pause yet (:func:`_live`). A route that must know waits with
    :func:`ensure_loaded`.
    """
    import asyncio

    task = asyncio.ensure_future(asyncio.to_thread(load))
    _PRELOAD_TASKS.add(task)
    task.add_done_callback(_preload_done)


def _preload_done(task: Any) -> None:
    """Drop the finished preload and log a failure instead of raising it."""
    _PRELOAD_TASKS.discard(task)
    if task.cancelled():
        return
    if task.exception() is not None:
        logger.warning("crew pause: startup preload failed", exc_info=task.exception())


async def ensure_loaded() -> bool:
    """Read the pause file off the loop when it is not read yet; free once it is.

    For a coroutine that must see the stored pause before it acts (Resume all,
    the worker list). The readers below never read the file themselves.
    ``False``: it cannot be read now, so no record is no news.
    """
    if _loaded_from != _path():
        import asyncio

        await asyncio.to_thread(load)
    return _loaded_from == _path()


def _live() -> dict[str, dict[str, Any]]:
    """The published records, in memory only, without the writer's lock. Never edit them.

    Called on the event loop, so it never touches the file: until the startup
    preload (or a write, or :func:`ensure_loaded`) has read it, no crew counts
    as paused yet.
    """
    if _loaded_from != _path():
        return {}
    return _records


def _still_wait(records: dict[str, Any], resuming: dict[str, list[str]]) -> frozenset[str]:
    """Of :data:`_cards_wait`, the members whose turn *records* or *resuming* still owe."""
    lists = [*(rec["stopped"] for rec in records.values()), *resuming.values()]
    return _cards_wait & {key for keys in lists for key in keys}


def _body(records: dict[str, dict[str, Any]], resuming: dict[str, list[str]]) -> str | None:
    """The file *records* and *resuming* make, ``None`` when it would pass the cap."""
    doc: dict[str, Any] = {"paused": records}
    if resuming:
        doc["resuming"] = resuming
    if (wait := _still_wait(records, resuming)) or resuming:
        doc["cards_wait"] = sorted(wait)
    if _seen is not None:
        doc["damaged"] = sorted({*_seen, *records})
    body = json.dumps(doc, sort_keys=True, indent=1) + "\n"
    return body if len(body.encode("utf-8")) <= MAX_FILE_BYTES else None


def _commit(
    records: dict[str, dict[str, Any]],
    resuming: dict[str, list[str]] | None = None,
    memory_only: dict[str, dict[str, list[str]]] | None = None,
    *,
    undo: dict[str, dict[str, Any]] | None = None,
    own: str = "",
) -> None:
    """Write *records* and *resuming* (the live one when omitted), then publish them.

    Caller holds ``_lock``. *records* never holds a memory-only owed turn; the
    write stores *memory_only* (the live one when omitted) with them when the
    file fits it, and *records* alone when it does not. It stores none while a
    Continue or a Resume all other than *own* (the member of this write's
    Continue, or the root of its Resume all) can still be undone: that undo
    writes back into the room it freed. A write that may be undone
    (:func:`release`, :func:`resume`) passes as *undo* the stored records the
    undo writes back: it stores *memory_only* only when those records fit with it
    too, so it does not spend the room it frees itself, and a turn only the disk
    refused is still stored by the next write. Written first and published after:
    a write that fails raises with the live state unchanged, so memory and the
    file never disagree.
    """
    global _unsaved
    if resuming is None:
        resuming = _resuming
    memory_only = _prune(_memory_only if memory_only is None else memory_only, records)
    unmarked = records, resuming
    records, resuming = _with_stops(records, resuming, memory_only)
    undoing = (_continuing | set(resuming)) - {own}
    body = None
    if (
        memory_only
        and not undoing
        and (undo is None or _body(_merge(undo, memory_only), resuming) is not None)
    ):
        merged = _merge(records, memory_only)
        body = _body(merged, resuming)
        if body is not None:
            records, memory_only = merged, {}
    if body is None:
        body = _body(records, resuming)
    if body is None:
        # A Stop nothing stored yet must not refuse a write that fits without it.
        records, resuming = unmarked
        body = _body(records, resuming)
    if body is None:
        # The loader ignores a bigger file as damaged, so writing one would drop
        # every stored pause at the next restart: refuse it, live state unchanged.
        raise OSError(f"crew pause: the pause file would exceed {MAX_FILE_BYTES} bytes")
    path = _path()
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write(path, body, mode=0o600, restrict_to_owner=True, newline="\n")
    _unsaved = False
    _publish(records, resuming, memory_only)


def _with_stops(
    records: dict[str, dict[str, Any]],
    resuming: dict[str, list[str]],
    memory_only: dict[str, dict[str, list[str]]],
) -> tuple[dict[str, dict[str, Any]], dict[str, list[str]]]:
    """*records* and *resuming* with every person's Stop that stands. Caller holds ``_lock``."""

    def pressed(key: str) -> bool:
        check = _stops.get(key)
        return check is not None and check()

    out = {}
    for root, rec in records.items():
        named = {*rec["stopped"], *memory_only.get(root, {}).get("stopped", [])}
        ended = sorted({*rec.get("ended", []), *(k for k in named if pressed(k))})
        out[root] = {k: v for k, v in rec.items() if k != "ended"}
        if ended:
            out[root]["ended"] = ended
    kept = {root: [k for k in keys if not pressed(k)] for root, keys in resuming.items()}
    return out, {root: keys for root, keys in kept.items() if keys}


def _publish(
    records: dict[str, dict[str, Any]],
    resuming: dict[str, list[str]] | None = None,
    memory_only: dict[str, dict[str, list[str]]] | None = None,
) -> None:
    """Make *records* (and *resuming*, *memory_only*, when given) the live state.

    Caller holds ``_lock``. A new object replaces the old one, which readers may
    still be reading. A memory-only turn whose record is gone goes with it.
    """
    global _records, _stored, _resuming, _memory_only, _cards_wait
    if resuming is not None:
        # Both at once until the records are swapped: a reader on the loop never sees
        # a stopped turn that neither a record nor a Resume all owes.
        _resuming = {
            root: [*_resuming.get(root, []), *resuming.get(root, [])]
            for root in {*_resuming, *resuming}
        }
    _stored = records
    if _seen is not None:
        _seen.update(records)
    _memory_only = _prune(_memory_only if memory_only is None else memory_only, records)
    _records = _merge(records, _memory_only) if _memory_only else records
    if resuming is not None:
        _resuming = resuming
    _cards_wait = _still_wait(_records, _resuming)


def cards_wait(slot_key: str) -> bool:
    """Whether a card from before a restart waits for the owner's press when *slot_key* goes on: a
    remote credential's end stopped it, or the file does not say, and no Resume handed it back."""
    return slot_key in _cards_wait and _loaded_from == _path()


def _prune(
    memory_only: dict[str, dict[str, list[str]]], records: dict[str, dict[str, Any]]
) -> dict[str, dict[str, list[str]]]:
    """*memory_only* without what *records* stores already, empty fields, or roots it lacks.

    A key the stored record holds in the same field is stored, so it is never
    memory only: a release and rehold of it puts it back in the file.
    """
    out: dict[str, dict[str, list[str]]] = {}
    for root, fields in memory_only.items():
        if root not in records:
            continue
        stored = records[root]
        kept = {
            field: left
            for field, keys in fields.items()
            if (left := sorted(set(keys) - set(stored.get(field) or [])))
        }
        if kept:
            out[root] = kept
    return out


def _merge(
    records: dict[str, dict[str, Any]], memory_only: dict[str, dict[str, list[str]]]
) -> dict[str, dict[str, Any]]:
    """A new map: *records* with each root's memory-only turns added."""
    out = dict(records)
    for root, fields in memory_only.items():
        if root not in out:
            continue
        rec = dict(out[root])
        for field, keys in fields.items():
            rec[field] = sorted(set(rec.get(field) or []) | set(keys))
        out[root] = rec
    return out


def _copy_records() -> dict[str, dict[str, Any]]:
    """A copy of the stored records, without the memory-only turns, to edit and commit."""
    return {
        root: {k: list(v) if isinstance(v, list) else v for k, v in rec.items()}
        for root, rec in _stored.items()
    }


def _copy_memory_only() -> dict[str, dict[str, list[str]]]:
    return {
        root: {f: list(keys) for f, keys in fields.items()} for root, fields in _memory_only.items()
    }


def record(root: str) -> dict[str, Any] | None:
    """A copy of *root*'s pause record, ``None`` when it is not paused."""
    rec = _live().get(root)
    return {k: list(v) if isinstance(v, list) else v for k, v in rec.items()} if rec else None


def pause(
    root: str,
    tree: list[str],
    stopped: list[str],
    ended: Iterable[str] = (),
    *,
    owner_only: bool = False,
) -> dict[str, Any]:
    """Record *root* as paused, holding its whole crew. BLOCKING (one small file write).

    A second pause keeps what the first one stopped: Resume all continues both.
    *ended* names the sessions whose turn a person's own Stop is ending: the turn the
    agent starts for a job's end is then owed nothing (:func:`owe_turn`).
    *owner_only*: a remote credential ended. What an earlier pause stopped is not continued then.
    """
    with _lock:
        _ensure_loaded()
        records = _copy_records()
        old = records.get(root) or {}
        if owner_only and not old.get("owner_only"):
            ended = {*ended, *(set((_records.get(root) or {}).get("stopped") or []) - set(stopped))}
        records[root] = {
            "tree": sorted(set(tree) | set(old.get("tree") or [])),
            "held": sorted(set(tree) | set(old.get("held") or [])),
            "stopped": sorted(set(stopped) | set(old.get("stopped") or [])),
            "owed": sorted(old.get("owed") or []),
            "paused_at": old.get("paused_at") or datetime.now(timezone.utc).isoformat(),
            "root_released": False,
            # A turn this pause stops is a later one than the Stop named.
            "ended": sorted((set(old.get("ended") or []) - set(stopped)) | set(ended)),
        }
        if owner_only or old.get("owner_only"):
            records[root]["owner_only"] = True
        _commit(records)
        return dict(_records[root])


def settle_stopped(
    root: str, targets: list[str], stopped: list[str], earlier: Iterable[str] = ()
) -> None:
    """Drop from *root*'s stopped set the *targets* of this pause that did not stop. BLOCKING.

    *earlier* is the stopped set from before this pause: a member an earlier Pause
    all stopped is kept even when this pause's stop found its turn already gone,
    so Resume all still continues it. Only obligations this pause added are dropped.
    """
    missed = set(targets) - set(stopped) - set(earlier)
    with _lock:
        _ensure_loaded()
        # A turn the dispatch gate ended meanwhile is owed, whatever its Stop said.
        missed -= set((_records.get(root) or {}).get("owed") or [])
        if root not in _records or not missed & set(_records[root]["stopped"]):
            return
        records = _copy_records()
        records[root]["stopped"] = sorted(set(records[root]["stopped"]) - missed)
        _commit(records)


def void_roots(slot_key: str) -> list[str]:
    """The roots whose pause holds *slot_key* and owes only the owner's own turns (``owner_only``)."""
    return [
        root
        for root, rec in _live().items()
        if rec.get("owner_only") and (slot_key in rec["held"] or _is_root_of(slot_key, root, rec))
    ]


def owe_turn(slot_key: str, *, asked: bool = True, owner: bool = False) -> bool:
    """Record that a turn the pause's dispatch gate ended is owed to Resume all. BLOCKING.

    The turn's prompt was already in the transcript (a send waiting on a
    compaction, or a path that raced the hold), so Resume all continues it like a
    turn the pause stopped. Answers whether something will continue it: a record
    that owes it, or a Resume all that already dropped the record and has not
    finished handing its stopped members back. ``False`` means the hold was lifted
    with nothing owed, so the gate lets the turn run.

    *asked* False: the agent started the turn itself, for the end of a background job
    say. Where a person's Stop ended the session's last turn, such a turn is owed
    nothing: nobody asked the session to go on since.

    *owner*: the owner typed it. Any other turn ends unowed under an ``owner_only`` record.
    """
    global _unsaved
    with _lock:
        _ensure_loaded()
        if not owner and void_roots(slot_key):
            return True
        records = _copy_records()
        added: dict[str, list[str]] = {}
        for root, rec in _records.items():
            owes = slot_key in rec["held"] or _is_root_of(slot_key, root, rec)
            if not owes or (not asked and slot_key in rec.get("ended", [])):
                continue
            if slot_key in rec.get("ended", []):
                # A later turn than the one the person stopped.
                records[root]["ended"].remove(slot_key)
                added.setdefault(root, [])
            for field in ("stopped", "owed"):
                if slot_key not in rec.get(field, []):
                    stored = records[root].setdefault(field, [])
                    records[root][field] = sorted([*stored, slot_key])
                    added.setdefault(root, []).append(field)
        if added or _unsaved or _memory_only:
            try:
                _commit(records)
            except OSError:
                # The gate ends the turn either way, so a write the disk or the
                # size cap refuses keeps the obligation in memory only, beside the
                # stored records: Resume all still continues it, the next write
                # (any pause write, or this gate's next refusal) retries storing
                # it, and a write the cap refuses with it stores the rest alone.
                # shortcut: a restart before a write succeeds forgets it, as main
                # always did; store it elsewhere if that ever shows up.
                logger.warning("crew pause: owed turn of %s kept in memory only", slot_key)
                memory_only = _copy_memory_only()
                stored = _copy_records()
                for root, fields in added.items():
                    for field in fields:
                        keys = memory_only.setdefault(root, {}).setdefault(field, [])
                        keys.append(slot_key)
                    if slot_key in (ended := stored[root].pop("ended", [])):
                        ended.remove(slot_key)
                        _unsaved = True  # the file still says that a person ended it
                    if ended:
                        stored[root]["ended"] = ended
                _publish(stored, None, memory_only)
        if any(slot_key in rec.get("owed", []) for rec in _records.values()):
            return True
        # The record is gone, but the Resume all that dropped it continues this
        # member once its turn has ended: end it rather than run it twice.
        return any(slot_key in keys for keys in _resuming.values())


def forget_resuming(
    keys: list[str],
    *,
    root: str = "",
    pending: list[str] | None = None,
    root_pending: bool = False,
    memory_only: Iterable[str] = (),
) -> bool:
    """Resume all is done with *keys*: a later gate runs their turns instead of ending them.

    *pending* (and *root* itself when *root_pending*) were not handed back: they
    are held again under *root*, as :func:`keep_pending` does, in the SAME write,
    so at no moment, on disk or in memory, are they owed by nobody, except at the
    cap: a stop in *memory_only* (what :func:`resume` names, one the file had
    refused before this Resume all) that the file cannot fit comes back in memory
    only, as it was. BLOCKING (one small file write). Answers whether the file
    holds the result. A write the disk refuses still applies in memory (the gate
    must stop ending these turns), marked unsaved so the next write stores it, and
    answers False so the caller reports it; until then the file still names them
    as resuming, so a restart holds them again rather than losing them.
    """
    global _unsaved
    with _lock:
        _ensure_loaded()
        records = _copy_records()
        unsaved = _copy_memory_only()
        drop = set(keys)
        resuming = {r: kept for r, old in _resuming.items() if (kept := sorted(set(old) - drop))}
        if pending or root_pending:
            before = set((records.get(root) or {}).get("stopped") or [])
            _hold_pending(records, root, pending or [], root_pending=root_pending)
            rec = records[root]
            back = (set(rec["stopped"]) - before) & set(memory_only)
            if back and _body(records, resuming) is None:
                logger.warning("crew pause: stop of %s kept in memory only", sorted(back))
                rec["stopped"] = sorted(set(rec["stopped"]) - back)
                fields = unsaved.setdefault(root, {})
                fields["stopped"] = sorted(set(fields.get("stopped") or []) | back)
        if (
            resuming == _resuming
            and records == _stored
            and unsaved == _memory_only
            and not _unsaved
        ):
            return True
        try:
            _commit(records, resuming, unsaved)
        except OSError:
            logger.warning("crew pause: resume hand-back of %s kept in memory only", keys)
            _unsaved = True
            _publish(records, resuming, unsaved)
            return False
        return True


def resume(root: str) -> dict[str, Any] | None:
    """Drop *root*'s record and return it, ``None`` when it was not paused. BLOCKING.

    Its stopped members are stored as resuming in the same write, until
    :func:`forget_resuming` says they were handed back, less the ``ended`` ones.
    ``memory_only``, when present, names the stopped members whose stop the file had refused.
    """
    global _cards_wait
    with _lock:
        _ensure_loaded()
        records = _copy_records()
        rec = records.pop(root, None)
        if rec is not None:
            # Its memory-only owed turns are continued too, stored now as resuming.
            unsaved = (_memory_only.get(root) or {}).get("stopped")
            rec = _merge({root: rec}, _memory_only)[root]
            resuming = dict(_resuming)
            rec = _with_stops({root: rec}, {}, {})[0][root]
            stopped = set(rec["stopped"]) - set(rec.get("ended") or [])
            if stopped:
                resuming[root] = sorted(set(resuming.get(root) or []) | stopped)
            if rec.get("owner_only"):
                _cards_wait |= stopped
            # Only stopped members can be held again (forget_resuming's pending).
            _commit(records, resuming, undo=_stored if stopped else None, own=root)
            if unsaved:
                rec["memory_only"] = sorted(unsaved)
        return rec


def roots_naming(slot_key: str) -> list[str]:
    """The roots whose record :func:`release` would edit for *slot_key*, sorted."""
    return sorted(
        root
        for root, rec in _live().items()
        if any(slot_key in rec.get(field, []) for field in ("held", "stopped", "owed"))
    )


def release(slot_key: str) -> dict[str, dict[str, Any]]:
    """Stop holding *slot_key* (its own Continue was pressed). BLOCKING when it was held.

    It stays in the crew, so it still opens no new session while the pause stands.
    Returns what it took away, ``{root: {"fields": [...], "dropped": record}}``
    (empty when it held nothing; ``dropped`` is the whole record when this was its
    last obligation and it ended, and ``memory_only``, when present, names the
    owed turns it took that the file had refused), so a Continue that is then
    refused can :func:`rehold` it.
    """
    with _lock:
        _ensure_loaded()
        records = _copy_records()
        memory_only = _copy_memory_only()
        removed: dict[str, dict[str, Any]] = {}
        before = _copy_records()
        before_memory_only = _copy_memory_only()
        for root, rec in list(records.items()):
            unsaved = memory_only.get(root, {})
            for field in ("held", "stopped", "owed", "ended"):
                in_memory = slot_key in unsaved.get(field, [])
                if slot_key not in rec.get(field, []) and not in_memory:
                    continue
                rec[field] = [k for k in rec.get(field, []) if k != slot_key]
                taken = removed.setdefault(root, {"fields": [], "dropped": None})
                taken["fields"].append(field)
                if slot_key in _cards_wait:
                    taken["cards_wait"] = True
                if in_memory:
                    unsaved[field] = [k for k in unsaved[field] if k != slot_key]
                    taken.setdefault("memory_only", {})[field] = [slot_key]
            stopped = rec["stopped"] or unsaved.get("stopped")
            if rec.get("root_released") and not rec["held"] and not stopped:
                # The root runs again and its last held member was continued: done.
                del records[root]
                if root in removed:
                    removed[root]["dropped"] = before[root]
                    if before_memory_only.get(root):
                        removed[root]["memory_only"] = before_memory_only[root]
        if removed:
            _commit(records, None, memory_only, undo=before, own=slot_key)
        return removed


@contextmanager
def continuing(slot_key: str, owed_at: int | None = None) -> Iterator[None]:
    """Keep the room *slot_key*'s Continue frees until that Continue is decided.

    Opened before :func:`release` and closed once the Continue is accepted,
    refused and put back (:func:`rehold`), or failed: until then a write for
    anyone else stores no memory-only owed turn in the room the release freed.
    A Resume all needs none: :data:`_resuming` marks it. *owed_at*, the slot's
    ``_turns_started``: it goes on with a turn the pause stopped (:func:`takes_back`).
    """
    _continuing.add(slot_key)
    if owed_at is not None:
        _continuing_owed[slot_key] = owed_at
    try:
        yield
    finally:
        _continuing.discard(slot_key)
        _continuing_owed.pop(slot_key, None)


def rehold(slot_key: str, removed: dict[str, dict[str, Any]]) -> None:
    """Put back what :func:`release` took from *slot_key*. BLOCKING.

    For a Continue that was refused: the pause still owes that member its
    hand-back. A record the release itself ended comes back whole (a newer
    Pause all for that root keeps its own record, with this member added); a
    record a Resume all dropped meanwhile is not recreated. An owed turn the
    pause file had refused comes back in memory only, as it was.
    """
    global _cards_wait
    with _lock:
        _ensure_loaded()
        records = _copy_records()
        memory_only = _copy_memory_only()
        if any(taken.get("cards_wait") for taken in removed.values()):
            _cards_wait |= {slot_key}
        changed = False
        for root, taken in removed.items():
            rec = records.get(root)
            dropped = taken.get("dropped")
            unsaved_taken = taken.get("memory_only") or {}
            if rec is None and dropped is not None:
                records[root] = {
                    k: list(v) if isinstance(v, list) else v for k, v in dropped.items()
                }
                if unsaved_taken:
                    memory_only[root] = {f: list(keys) for f, keys in unsaved_taken.items()}
                changed = True
                continue
            if rec is None:
                continue
            unsaved = memory_only.setdefault(root, {})
            for field in taken.get("fields") or []:
                if slot_key in rec.setdefault(field, []) or slot_key in unsaved.get(field, []):
                    continue
                if slot_key in unsaved_taken.get(field, []):
                    unsaved[field] = sorted([*unsaved.get(field, []), slot_key])
                else:
                    rec[field] = sorted([*rec[field], slot_key])
                changed = True
        if changed:
            _commit(records, None, memory_only, own=slot_key)


def _is_root_of(key: str, root: str, rec: dict[str, Any]) -> bool:
    return key == root and not rec.get("root_released")


def root_paused(root: str) -> bool:
    """Whether *root* itself is a paused conductor mode root (not one released)."""
    rec = _live().get(root)
    return rec is not None and not rec.get("root_released")


def holds_turn(slot_key: str, still_root: Callable[[], bool] | None = None) -> bool:
    """Whether no new turn may start on *slot_key*: a paused root, or a crew member it holds.

    *still_root*, when given, is asked only for a key that is a paused root: a chat
    that is not a conductor mode root (a record left behind for it) is not held as one.
    """
    records = _live()
    if any(slot_key in rec["held"] for rec in records.values()):
        return True
    is_root = any(_is_root_of(slot_key, root, rec) for root, rec in records.items())
    return is_root and (still_root is None or still_root())


def slot_is_pause_root(slot: Any) -> bool:
    """Whether live slot *slot* may be a paused root: a conductor mode root or a Bot's thread.

    A Bot's thread is told by its own slot mode (``crew_mode.slot_is_mate_thread``),
    never by the slot frame's memory-only walk, so a restart does not free it.
    """
    from kiro_crew import crew_mode

    return crew_mode.slot_is_crew_mode_root(slot) or crew_mode.slot_is_mate_thread(slot)


def resume_in_flight(slot_key: str) -> bool:
    """Whether a Resume all of *slot_key*, or one still handing it back, runs now."""
    if slot_key in _resuming_roots:
        return True
    return _loaded_from == _path() and any(slot_key in keys for keys in _resuming.values())


def resume_running(root: str) -> bool:
    """Whether a Resume all of *root* itself runs now. Its mark always leaves with the
    route, where the hand-back :func:`resume_in_flight` also counts can outlast a failed one.
    """
    return root in _resuming_roots


def note_stop(slot: Any) -> None:
    """A person pressed Stop on *slot*: Resume all does not continue the turn it had last.

    True until the slot takes another turn, or a Continue is asked for
    (:func:`forget_stop`). The mark is in memory; :func:`save_stops` stores the Stop.
    """
    if resume_owes(slot) and not slot.running and slot._queue:
        # circular import: the queue kinds' module reads the state facade.
        from kiro_crew.dashboard.chat_utils_injected_rows import is_synthetic_recovery_item

        if is_synthetic_recovery_item(slot._queue[0]):
            slot.queue_pop(0)  # Resume all's own Continue, queued and not started yet
    _stops.pop(slot.key, None)  # not accepted yet: no write stores this press
    slot._stopped_generation = getattr(slot, "_turn_generation", -1)
    slot._stopped_turn_ended = not _runs_uncounted(slot)
    slot._stopped_on = None
    if not slot._stopped_turn_ended and not slot.running:
        engine = _linked_engine(slot)
        # None while the turn is replayed: any engine read after that is a later turn's.
        slot._stopped_on = weakref.ref(engine) if engine is not None else lambda: None


def note_idle_stop(slot: Any) -> None:
    """A person pressed Stop where a stop of an idle *slot* does nothing: the turn Resume
    all may still owe it ended before the press, and is not continued.

    The caller awaits :func:`save_stops`, or does it all inside :func:`saving_stops`."""
    if not slot.running and not _runs_uncounted(slot):
        note_stop(slot)
        _accept_stop(slot)


def _accept_stop(slot: Any) -> None:
    """Let every write from here on store the Stop noted on *slot*.

    Not once it is closing: a session reopened under its key has other turns."""
    slot._stop_check = lambda: stop_pressed(slot) and not getattr(slot, "is_closing", False)
    _stops[slot.key] = slot._stop_check
    # circular import: the dashboard module reads this one.
    from kiro_crew.dashboard import pause_cut_note

    pause_cut_note.take_back(slot)


async def save_stops(*slots: Any) -> None:
    """Store a person's accepted Stop of *slots* with the pause that owes their turn. One
    whose last turn no Stop ended is left out.

    Every write of the pause file asks the marks noted here (:func:`_with_stops`), so a
    write under way that names the turn cannot undo the Stop. One the disk refuses leaves
    the mark in memory, says so in the chat, and is tried again by the next press or write.
    """
    slots = tuple(slot for slot in slots if stop_pressed(slot))
    for slot in slots:
        _accept_stop(slot)
    # Asked after the marks are set: a writer that takes the lock later reads them. With a
    # write owed (``_unsaved``) the file can name a turn that memory does not.
    if _loaded_from == _path() and not _lock.locked() and not _unsaved:
        slots = tuple(slot for slot in slots if owes(slot.key))
    if slots:
        import asyncio

        # Shielded: a cancelled request still stores it.
        saved = await asyncio.shield(asyncio.to_thread(_store_stops, [s.key for s in slots]))
        for slot in slots if not saved else ():
            slot.append("notice", _STOP_UNSAVED_TEXT, "msg msg-info")


@contextlib.asynccontextmanager
async def saving_stops(slots: Iterable[Any]) -> AsyncIterator[None]:
    """:func:`save_stops` for *slots*, read at the end of the block: once after its last
    stop, so a slow disk holds none back, and however the block ends. A failed save never
    hides the cancellation or the error that ended it."""
    try:
        yield
    except BaseException:
        try:
            await save_stops(*slots)
        except Exception:
            logger.warning("crew pause: could not save a Stop that was cut short", exc_info=True)
        raise
    await save_stops(*slots)


def owes(slot_key: str) -> bool:
    """Whether a record, or a Resume all under way, still has *slot_key*'s turn to continue."""
    return any(
        slot_key in rec["stopped"] and slot_key not in rec.get("ended", [])
        for rec in _records.values()
    ) or any(slot_key in keys for keys in _resuming.values())


def _store_stops(keys: list[str]) -> bool:
    """:func:`save_stops`'s write; ``False`` when the disk refused it. BLOCKING."""
    with _lock:
        try:
            _ensure_loaded()
        except OSError:
            return False  # logged there; the file may name the turn
        if not _unsaved and not any(owes(key) for key in keys):
            return True
        try:
            _commit(_copy_records())
        except OSError:
            logger.warning("crew pause: Stop of %s kept in memory only", keys)
            return False
        return not any(owes(key) for key in keys)  # the size cap left it out


def _runs_uncounted(slot: Any) -> bool:
    """Whether *slot* runs a turn its ``_turn_generation`` does not count: one on its
    linked session, or one of its own that holds the slot and has not begun."""
    if slot.running:
        return getattr(slot, "turn_running", True) is False
    return getattr(slot, "linked_turn_running", False) is True


def linked_turn_ended(slot: Any) -> None:
    """A turn on *slot*'s linked session ended: a Stop noted during it names no later one,
    which starts without moving the slot's ``_turn_generation``. A session a forced Stop
    tore down reports no end; :func:`_named_turn_over` tells that from its engine.
    """
    slot._stopped_turn_ended = True


def _linked_engine(slot: Any) -> object | None:
    """The engine of *slot*'s live linked session; None with none, while its turn is
    replayed on another, or with no way to read it."""
    read = getattr(slot, "_linked_session_provider", None)
    return read(slot.linked_session_key) if callable(read) else None


def _named_turn_over(slot: Any) -> bool:
    """Whether the turn the Stop named, one ``_turn_generation`` does not count, is over:
    its end was reported, or its linked session has since been replaced."""
    if slot._stopped_turn_ended:
        return True
    stopped_on, engine = getattr(slot, "_stopped_on", None), _linked_engine(slot)
    return stopped_on is not None and engine is not None and stopped_on() is not engine


def forget_stop(slot: Any) -> None:
    """The Stop was declined, or the person asked for a Continue: the turn may go on."""
    slot._stopped_generation = -1


async def stop_for_person(slot: Any, stopping: Awaitable[Any], *, save: bool = True) -> Any:
    """Await *stopping*, a person's Stop of *slot*'s turn, and return its answer.

    Noted first (:func:`note_stop`), so the stopped turn's own end already finds it, and
    forgotten when nothing was stopped: a Stop declined, refused, or raised before it
    moved the slot's stop state. Without *save* the caller, which has more to stop, runs
    this inside :func:`saving_stops`.
    """
    note_stop(slot)
    before = (getattr(slot, "_stop_generation", 0), getattr(slot, "_stop_state", ""))
    try:
        answer = await stopping
    except BaseException:
        if (getattr(slot, "_stop_generation", 0), getattr(slot, "_stop_state", "")) == before:
            forget_stop(slot)
        else:
            _accept_stop(slot)
            if save:
                await save_stops(slot)
        raise
    if answer and (answer.get("compacting") or answer.get("ok") is False):
        forget_stop(slot)
    else:
        _accept_stop(slot)
        if save:
            await save_stops(slot)
    return answer


def stop_pressed(slot: Any) -> bool:
    """Whether a person's Stop ended *slot*'s last turn (:func:`note_stop`)."""
    return getattr(slot, "_stopped_generation", -1) == getattr(slot, "_turn_generation", None)


def stopping(slot: Any) -> bool:
    """Whether the turn *slot* runs now is the one a person's Stop is ending."""
    return stop_pressed(slot) and not (_runs_uncounted(slot) and _named_turn_over(slot))


def resume_owes(slot: Any) -> bool:
    """Whether a Resume all that runs now still has to continue *slot*'s stopped turn.

    False again once that turn was handed back, was stopped by a person, or the Resume
    ended in any way: its mark (:func:`resuming_root`) always leaves with the route.
    """
    if stop_pressed(slot):
        return False
    return any(slot.key in _resuming.get(root, ()) for root in _resuming_roots)


def takes_back(slot: Any) -> bool:
    """Whether a press goes on with *slot*'s stopped turn now: a Resume all that still owes it
    (:func:`resume_owes`), or its own Continue, until a turn starts (:func:`continuing`)."""
    if resume_owes(slot):
        return True
    owed_at = _continuing_owed.get(slot.key)
    return owed_at is not None and slot._turns_started == owed_at


def holds_automatic(slot: Any) -> bool:
    """Whether a turn no person asked for must wait on *slot*: it is paused, or a press
    still owes it the turn the pause stopped, which goes first (:func:`takes_back`)."""
    return holds_slot(slot) or takes_back(slot)


def holds_send(slot: Any, *, person: bool) -> bool:
    """Whether a send to *slot* waits: a *person*'s own waits only while it is paused."""
    return holds_slot(slot) if person else holds_automatic(slot)


def only_automatic_queued(slot: Any) -> bool:
    """Whether everything queued on *slot* came from something other than a person.

    A recovery at the head goes on with the stopped turn itself, so it is not that.
    """
    # circular import: the queue kinds' module reads the state facade.
    from kiro_crew.dashboard.chat_utils_injected_rows import (
        is_synthetic_recovery_item,
        persons_send,
    )
    from kiro_crew.dashboard.slot_queue_repository import RESTORED_SEND_CHOSEN_KEY

    queue = slot._queue
    return (
        bool(queue)
        and not is_synthetic_recovery_item(queue[0])
        and not any(persons_send(item) or item.get(RESTORED_SEND_CHOSEN_KEY) for item in queue)
    )


def holds_queue(slot: Any) -> bool:
    """Whether *slot*'s queue starts nothing now: it is paused, or it holds only automatic
    entries and a press still owes the slot its stopped turn (:func:`takes_back`)."""
    return holds_slot(slot) or (only_automatic_queued(slot) and takes_back(slot))


@contextmanager
def resuming_root(root: str) -> Iterator[None]:
    """Mark *root*'s Resume all as running (:func:`resume_in_flight`). Memory only."""
    _resuming_roots.add(root)
    try:
        yield
    finally:
        _resuming_roots.discard(root)


def holds_slot(slot: Any) -> bool:
    """:func:`holds_turn` for a live slot, which knows whether it is still a root. A slot whose
    desktop request is being stopped is held too: a message waits in its queue, and no other
    turn starts until what the request started has ended (``desktop_run_end.RunStop``)."""
    if getattr(slot, "_desktop_stopping", False) is True:
        return True
    return holds_turn(slot.key, lambda: slot_is_pause_root(slot))


def paused_roots() -> list[str]:
    """Every root whose own pause stands (not released), in memory only."""
    return sorted(root for root, rec in _live().items() if not rec.get("root_released"))


def rename_root(old: str, new: str) -> bool:
    """Move *old*'s pause record to root *new* (a Bot rebound to a new thread). BLOCKING.

    *old* leaves every field, so its stopped turn is not continued in *new*'s
    thread; the rest of the record (its workers, what they owe, in the file or
    in memory only) moves as it is.
    False, changing nothing, when *old* is not paused or *new* already is.
    """
    if not old or not new or old == new:
        return False
    with _lock:
        _ensure_loaded()
        records = _copy_records()
        rec = records.pop(old, None)
        if rec is None or new in records:
            return False
        for field in ("tree", "held", "stopped", "owed", "ended"):
            rec[field] = [k for k in rec.get(field) or [] if k != old]
        records[new] = rec
        memory_only = _copy_memory_only()
        moved = memory_only.pop(old, {})
        memory_only[new] = {f: [k for k in keys if k != old] for f, keys in moved.items()}
        _commit(records, memory_only=memory_only)
    return True


def forget_root(root: str) -> bool:
    """Drop *root*'s record and its ``resuming`` entry in one write, continuing nothing. BLOCKING.

    For a deleted Bot's thread; its memory-only owed turns go with the record.
    False, changing nothing, when neither was there.
    """
    with _lock:
        _ensure_loaded()
        records = _copy_records()
        if records.pop(root, None) is None and root not in _resuming:
            return False
        _commit(records, {r: keys for r, keys in _resuming.items() if r != root})
    return True


def blocks_create(caller_key: str, still_root: Callable[[], bool] | None = None) -> bool:
    """Whether *caller_key* (a paused root or a member of its crew) may not open a session.

    *still_root* is asked as in :func:`holds_turn`, only for a key that is a paused root.
    """
    records = _live()
    # A released root's crew blocks only the members still held.
    if any(
        caller_key in rec["held" if rec.get("root_released") else "tree"]
        for rec in records.values()
    ):
        return True
    is_root = any(_is_root_of(caller_key, root, rec) for root, rec in records.items())
    return is_root and (still_root is None or still_root())


def keep_pending(root: str, keys: list[str], *, root_pending: bool) -> None:
    """Keep holding stopped *keys* a Resume could not hand back yet. BLOCKING.

    Their turn was still tearing down: another Resume all continues them. The rest
    of the crew is free.
    """
    with _lock:
        _ensure_loaded()
        records = _copy_records()
        _hold_pending(records, root, keys, root_pending=root_pending)
        _commit(records)


def _hold_pending(
    records: dict[str, dict[str, Any]], root: str, keys: list[str], *, root_pending: bool
) -> None:
    """Hold *keys* (and *root* when *root_pending*) under *root* in *records*, in place."""
    old = records.get(root)
    if old is not None:
        # A newer Pause all landed meanwhile: keep it, and add these to it.
        old["held"] = sorted(set(old["held"]) | set(keys))
        old["tree"] = sorted(set(old["tree"]) | set(keys))
        old["stopped"] = sorted(
            set(old["stopped"]) | set(keys) | ({root} if root_pending else set())
        )
    else:
        records[root] = {
            "tree": sorted(keys),
            "held": sorted(keys),
            "stopped": sorted([*keys, *([root] if root_pending else [])]),
            "owed": [],
            "paused_at": datetime.now(timezone.utc).isoformat(),
            "root_released": not root_pending,
        }
