"""The session map's critical section and its file: the lock, the load, the flush and the write.

``_MAP_LOCK`` serializes every structural access to the map, ``_guarded`` holds it for one
call, and ``batched_save`` holds it across a block that writes once on the way out. The file
is read by ``_load``, and once more only after a failed load; every mutation reaches it through
``_save``, inline off the event loop or as a debounced deferred flush on it, whose snapshot is
serialized under the lock and written in a worker thread. ``flush``, ``aflush`` and ``aclose``
are the durability points, and ``_write_payload`` is the one tmp+rename write, ordered by a
per-snapshot ticket. The deferred flush task itself, ``SessionMap._flush_async``, is defined in
:mod:`kiro_crew.session_map`, which is where tests patch the debounce it waits out. The class
docstring's threading contract is the rule set this code keeps; new work on the map's lock,
load, flush or file write goes here.

Each function here whose first parameter is ``self`` is a ``SessionMap`` method: the class
binds it by name, so it reads and writes the map's own state on the instance, and a patch of
the method on the class or on an instance reaches every caller.

Instance fields written: ``_batch_depth``, ``_batch_dirty``, ``_data``, ``_dirty``,
``_flush_task``, ``_load_failed``, ``_pending_seeds``, ``_reread_task``, ``_set_aside_owed``,
``_snapshot_seq``, ``_thread_to_session``, ``_written_seq``.

Instance fields read: ``_io_lock``, ``_path``.
"""

from __future__ import annotations

import asyncio
import functools
import json
import logging
import os
import pathlib
import tempfile
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import TYPE_CHECKING, Any, ParamSpec, TypeVar

from kiro_crew.atomic_write import read_bytes_with_retry, replace_with_retry
from kiro_crew.messaging.link import ChannelLink, canonical_key, split_dm_session_key
from kiro_crew.user_json import loads_user_json

if TYPE_CHECKING:
    from kiro_crew.session_map import SessionMap

#: The map's own logger: this code logs under ``kiro_crew.session_map``.
logger = logging.getLogger("kiro_crew.session_map")

# Serializes every structural access to the map. MODULE-level: throwaway readers
# (``handlers/session_storage.py``, ``slack/handler.py``) and ``SessionManager``'s
# long-lived map all resolve the same file, so a per-instance lock would not order
# them. REENTRANT because calls compose (``set_mirror_link`` ->
# ``clear_mirror_link`` -> ``clear_slack_link`` -> ``_save`` -> ``_write``) and
# ``batched_save`` blocks nest.
_MAP_LOCK = threading.RLock()

# Highest explicit DM generation acknowledged before its first provider turn.
# Stored on the stable bucket entry so repeated /new commands cost one integer,
# not one immortal map row per empty generation.
GENERATION_FLOOR_FIELD = "generation_floor"

_P = ParamSpec("_P")
_R = TypeVar("_R")


def _guarded(fn: Callable[_P, _R]) -> Callable[_P, _R]:
    """Hold :data:`_MAP_LOCK` for the whole call.

    Applied to every :class:`SessionMap` method that mutates the map, iterates
    it, or reads several fields as one unit. Single-key probes are deliberately
    left undecorated — see the class docstring's threading contract for why that
    boundary is where it is, and ``test_session_map_locking.py`` for the ratchet
    that keeps a new mutator from being added without it.
    """

    @functools.wraps(fn)
    def wrapper(*args: _P.args, **kwargs: _P.kwargs) -> _R:
        with _MAP_LOCK:
            return fn(*args, **kwargs)

    return wrapper


@contextmanager
def batched_save(self: SessionMap) -> Iterator[None]:
    """One critical section and one write for every mutation in this block.

    Each mutation rewrites the WHOLE map (a loop stall), so a batch writes once.
    Nesting is counted, and the write runs on exit even if the block raises.
    :data:`_MAP_LOCK` is held throughout so the sequence is ATOMIC: another
    thread's write cannot land between mutations and be dropped by the rewrite.

    MUST NOT be held across an ``await``: the lock is reentrant per THREAD, so a
    second coroutine can interleave while worker threads wait on the await.
    ``test_session_map_locking.py`` enforces this across the tree.
    """
    with _MAP_LOCK:
        self._batch_depth += 1
        try:
            yield
        finally:
            self._batch_depth -= 1
            if self._batch_depth == 0 and self._batch_dirty:
                self._batch_dirty = False
                # The batch's inline write below IS the flush for anything
                # deferred before the block started, so consume the dirty
                # mark too — otherwise an already-scheduled flush task would
                # wake and rewrite the identical state.
                self._dirty = False
                self._write()


def _load(self: SessionMap) -> None:
    """Populate this instance from the map file.

    DELIBERATELY NOT ``@_guarded``. It runs from ``__init__`` only, on an
    instance no other thread can reach yet, so the lock would protect
    nothing here — and it would do harm: reading and parsing the file is the
    one unbounded I/O step in this class, and a `SessionMap()` built on a
    worker thread (``handlers/session_storage._build_index`` runs under
    ``asyncio.to_thread``) would hold the lock across it, so a loop-side
    ``set_slack_link`` would block on a worker's disk read and stall every
    gateway task with it. The two shared effects it does have —
    ``_rebuild_thread_index`` and the migration ``_write`` — take the lock
    themselves, and both are bounded (see the class threading contract).
    """
    self._thread_to_session = {}
    if self._path.exists():
        try:
            # ``read_bytes_with_retry`` rides out a transient Windows sharing
            # violation, so only a read failure that outlasts its window trips
            # the refuse-writes state below. A bad UTF-8 sequence raises
            # ``UnicodeDecodeError``, a ``ValueError``, and is kept aside.
            raw = loads_user_json(read_bytes_with_retry(self._path).decode("utf-8"))
        except (ValueError, RecursionError):
            # Not usable JSON, so ``_data`` starts empty; the first write moves
            # the file aside before it lands (``_write_payload``), so a hand
            # edit gone wrong keeps its bindings in a ``.corrupt-`` copy.
            logger.warning(
                "Could not parse %s; starting empty and keeping it aside on the first write",
                self._path,
                exc_info=True,
            )
            self._set_aside_owed = True
            self._data = {}
            return
        except OSError:
            # The file is there but unread, so ``_data`` is NOT the map on disk,
            # and every mutation rewrites the whole file from ``_data``.
            # ``_write_payload`` raises while this is set, so a failed read
            # cannot erase every binding and no durability point reports a
            # write that did not happen; ``_reread_after_failed_load`` or the
            # next start that reads it recovers.
            logger.exception(
                "Could not read %s; session-map writes will fail until an async flush re-reads it "
                "or a restart does",
                self._path,
            )
            self._load_failed = True
            self._data = {}
            return
        if not isinstance(raw, dict):
            logger.warning(
                "%s holds a JSON %s, not an object; "
                "starting empty and keeping it aside on the first write",
                self._path,
                type(raw).__name__,
            )
            self._set_aside_owed = True
            self._data = {}
            return
        self._data, migrated = _canonical_entries(raw)
        self._rebuild_thread_index()
        if migrated:
            # Inline, not deferred: this is a one-time legacy-format repair
            # running from __init__ on an instance no task should capture,
            # and readers of the FILE (a fresh instance, a cotenant scan)
            # rely on the migrated shape being durable once construction
            # returns. It costs nothing on the steady state — an already
            # migrated map never takes this branch.
            self._write()
    else:
        self._data = {}


def _canonical_entries(raw: dict) -> tuple[dict[str, dict], bool]:
    """The bindings of a parsed map file in today's shape, and whether any needed migrating."""
    migrated = False
    new_data: dict[str, dict] = {}
    for key, val in raw.items():
        if isinstance(val, str):
            # Backward compat: plain string → new dict format
            entry: dict = {
                "sid": val,
                "slack_thread_ts": None,
                "slack_channel_id": None,
            }
            migrated = True
        elif isinstance(val, dict) and "sid" in val:
            entry = val
        else:
            continue  # skip corrupt entries
        # v1c: namespace bare Slack thread_ts keys → slack:<thread>,
        # preserving sid. Keep the raw thread_ts inside the entry so the
        # reverse index + challenge-redirect resume path are unaffected,
        # and populate the Layer-3 own-channel link.
        canon = canonical_key(key)
        # Scrub a pre-release corruption signature: a ``dashboard:`` key
        # carrying no ``slack_thread_ts`` but a ``discord:``
        # ``slack_channel_id`` is an impossible pair. It is left by an
        # early Discord session-resume build that ran the legacy
        # Slack-only ``set_channel`` path on a cold resumed dashboard
        # session; ``!unlink`` removes the Discord mirror but cannot
        # clear these separate legacy fields, so a later resume attempt
        # sees a phantom Slack binding. A genuine Slack link always has a
        # thread timestamp, so scrub only this exact signature.
        legacy_channel = entry.get("slack_channel_id")
        if (
            canon.startswith("dashboard:")
            and not entry.get("slack_thread_ts")
            and isinstance(legacy_channel, str)
            and legacy_channel.startswith("discord:")
        ):
            entry.pop("slack_thread_ts", None)
            entry.pop("slack_channel_id", None)
            migrated = True
        if canon != key:
            migrated = True
            if not entry.get("slack_thread_ts"):
                entry["slack_thread_ts"] = key
            if "link" not in entry:
                entry["link"] = ChannelLink(
                    channel_type="slack",
                    channel_id=entry.get("slack_channel_id"),
                    thread_id=key,
                ).to_dict()
        existing = new_data.get(canon)
        if existing is not None:
            # Collision (e.g. partially-migrated file): never clobber a
            # live session. Overwrite ONLY when the existing entry has no
            # sid and the incoming one does; otherwise keep existing.
            # Order-independent — if both have a sid, the first-seen wins
            # deterministically rather than depending on dict iteration.
            if not (entry.get("sid") and not existing.get("sid")):
                continue
        new_data[canon] = entry
    return new_data, migrated


def _read_map_file(path: pathlib.Path) -> dict[str, dict]:
    """The map file's bindings as :func:`_load` would take them; raises if it is not an object."""
    raw = loads_user_json(read_bytes_with_retry(path).decode("utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"{path} holds a JSON {type(raw).__name__}, not an object")
    return _canonical_entries(raw)[0]


async def _reread_after_failed_load(self: SessionMap) -> None:
    """Read the file a failed :meth:`_load` left unread, once, and adopt it when nothing collides.

    The deferred flush and :meth:`aflush` await this before they claim a snapshot, and every
    one waits for the same single attempt: a snapshot claimed while it ran would lack the
    file's bindings and erase them if it landed after the adopt. The read runs in a worker
    thread, never under ``_MAP_LOCK``; inline writes keep refusing until it has run.

    The failed load started the map empty, so every key in memory was written since. The
    file is adopted only when it holds none of them and no entry in memory binds a Slack
    thread or a mirror: each of those has one owner per conversation, and the check that
    keeps it so could not see the unread file. Nor is it adopted when it holds a DM
    generation above 0: a channel's ``/new`` counter was seeded from the empty map, so
    it would land on a generation the file already has. A key removed in memory since then comes back
    from the file, as a restart brings it back. Otherwise, or when the re-read fails or does
    not parse, writes keep failing until a restart reads the file.
    """
    if not self._load_failed:
        return

    async def attempt() -> None:
        try:
            entries = await asyncio.to_thread(_read_map_file, self._path)
        except (OSError, ValueError, RecursionError):
            logger.warning(
                "Could not re-read %s; session-map writes will fail until a restart reads it",
                self._path,
                exc_info=True,
            )
            return
        with _MAP_LOCK:
            if (
                entries.keys() & self._data.keys()
                or any(
                    entry.get("slack_thread_ts") or entry.get("mirror")
                    for entry in self._data.values()
                )
                or any(
                    entry.get(GENERATION_FLOOR_FIELD)
                    or (split_dm_session_key(key) or ("", 0))[1] > 0
                    for key, entry in entries.items()
                )
            ):
                logger.warning(
                    "%s is readable again, but bindings written in memory since the failed "
                    "load may collide with it; session-map writes will fail until a restart",
                    self._path,
                )
                return
            self._data = {**entries, **self._data}
            self._rebuild_thread_index()
            self._load_failed = False
            self._dirty = True  # the adopted map is ahead of the file
            self._touch()
        logger.info("Read %s after a failed load; session-map writes resume", self._path)

    if self._reread_task is None:
        self._reread_task = asyncio.create_task(attempt())
    # Shielded: a cancelled writer must not cancel the attempt the others wait on.
    await asyncio.shield(self._reread_task)


@_guarded
def _save(self: SessionMap) -> None:
    """Record that the file is owed a write, and arrange for one.

    - inside :meth:`batched_save`: mark the batch dirty; the block exit writes.
    - on an event-loop thread: mark dirty and schedule ONE debounced flush task
      that writes in a worker thread and loops until the map is clean, so a
      trailing mutation is never dropped.
    - no running loop (CLI, tests, worker threads): write inline.

    Every mutator calls this AFTER its mutation, so it is also where the map's
    ``mutation_generation`` moves (a reader keyed on it must never see the bump
    before the change it announces).
    """
    self._touch()
    if self._batch_depth:
        self._batch_dirty = True
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        self._write()
        return
    self._dirty = True
    task = self._flush_task
    # ``done()`` covers a task that exited exceptionally without clearing
    # itself; the loop-identity check covers a stale task bound to a loop
    # that has stopped running (tests create a loop per test) — such a task can
    # never wake, so it must not suppress scheduling on the live loop.
    if task is None or task.done() or task.get_loop() is not loop:
        self._flush_task = loop.create_task(self._flush_async())


@_guarded
def _take_pending_snapshot(self: SessionMap) -> tuple[str, int] | None:
    """Atomically claim the pending flush: serialize now, or report clean.

    Returns ``(payload, seq)`` when a write is owed, consuming the dirty
    mark. Returns ``None`` — and retires ``_flush_task`` in the SAME
    critical section — when the map is clean: clearing the task while still
    holding the lock is what makes "task exists" a reliable reason for
    :meth:`_save` to skip scheduling, with no window where a new mutation
    sees a task that has already decided to exit. Retirement is
    identity-checked so a superseded task (one whose loop went stale and
    was replaced by :meth:`_save`) cannot un-register its replacement.
    """
    if not self._dirty:
        if self._flush_task is asyncio.current_task():
            self._flush_task = None
        return None
    self._dirty = False
    return self._serialize()


@_guarded
def _serialize(self: SessionMap) -> tuple[str, int]:
    """Snapshot ``_data`` as an immutable JSON string with a ticket.

    The string is the ONLY thing that crosses the thread boundary —
    ``_data`` itself never does. The ticket orders this snapshot against
    every other snapshot so :meth:`_write_payload` can refuse to land a
    stale one over a newer one. A resume seed still pending
    (:func:`reserve_seed`) is written as its entry would hold it, so the file
    carries it before :func:`settle_seed` lets any reader see it.
    """
    self._snapshot_seq += 1
    return json.dumps(_with_pending_seeds(self._data, self._pending_seeds)), self._snapshot_seq


@_guarded
def _restore_dirty(self: SessionMap) -> None:
    """A claimed snapshot never landed: re-owe it from any thread."""
    self._dirty = True
    try:
        current = asyncio.current_task()
    except RuntimeError:  # ``flush`` is allowed on a worker thread.
        current = None
    if current is not None and self._flush_task is current:
        self._flush_task = None


@_guarded
def _claim_for_flush(self: SessionMap) -> tuple[str, int] | None:
    """Claim pending state for a durability write, or report nothing owed.

    The shared predicate behind :meth:`flush` and :meth:`aflush`. Progress-
    based, not just the dirty mark: a flush task that has already CLAIMED a
    snapshot (consuming the mark) but whose worker-thread write has not
    landed leaves ``_snapshot_seq`` ahead of ``_written_seq``, and treating
    that as clean would hand the caller a stale file. A stale read of
    ``_written_seq`` (it advances under ``_io_lock``, not this lock) only
    errs toward one redundant write, never toward skipping a needed one.
    """
    if self._batch_depth:
        return None
    if not self._dirty and self._snapshot_seq <= self._written_seq:
        return None
    self._dirty = False
    return self._serialize()


#: The sid-scoped fields :meth:`SessionMap.set` drops for a new sid, spelled as
#: ``session_map`` spells them (``UNLANDED_SID_FIELD``, ``HEAD_SID_FIELD``;
#: ``test_app_turn_transcripts`` pins the two). A seed's entry drops them the same way.
_SID_SCOPED_FIELDS: tuple[str, ...] = ("unlanded_sid", "head_sid")
#: ``session_map.NATIVE_FORK_FIELD``: a rewind's pending fork, which stands in for an
#: emptied ``sid`` and which ``SessionMap.set`` would drop.
_NATIVE_FORK_FIELD = "native_fork"


def _seed_applies(entry: dict | None) -> bool:
    """Whether *entry* holds no conversation: no live ``sid`` and no pending native fork."""
    return not entry or not (entry.get("sid") or entry.get(_NATIVE_FORK_FIELD))


def _seeded(entry: dict | None, seed: dict[str, str]) -> dict:
    """*entry* as :meth:`SessionMap.set` leaves it for *seed*, as a new dict."""
    sid = seed["sid"]
    if entry:
        seeded = dict(entry)
    else:
        seeded = {"sid": sid, "slack_thread_ts": None, "slack_channel_id": None}
    for field in _SID_SCOPED_FIELDS:
        if seeded.get(field) not in (None, sid):
            seeded.pop(field, None)
    seeded["sid"] = sid
    for field in ("provider", "cwd"):
        if seed[field]:
            seeded[field] = seed[field]
    return seeded


def _with_pending_seeds(data: dict[str, dict], pending: dict[str, dict[str, str]]) -> dict:
    """*data* as a snapshot writes it: each pending seed applied to an entry it still fits."""
    if not pending:
        return data
    merged = dict(data)
    for stored, seed in pending.items():
        entry = data.get(stored)
        if _seed_applies(entry):
            merged[stored] = _seeded(entry, seed)
    return merged


@_guarded
def reserve_seed(
    self: SessionMap, key: str, sid: str, *, provider: str = "", cwd: str = ""
) -> tuple[str, dict[str, Any] | None]:
    """Reserve *key*'s seed with *sid* while it holds no conversation, unpublished.

    ``(the id *key* holds, the reservation or None when none was made)``. The check
    reads the entry in memory, never :meth:`SessionMap.mapped_sid`, whose
    ``discarded_sid`` fallback is history: a live ``sid`` is a conversation the chat
    keeps, and so is a pending native fork, which stands in for an emptied ``sid``
    (answered by its source id). A seed of the same entry already pending answers
    ``("", None)``: it is not this caller's to report or replace.

    The reservation changes no entry, so no reader of the map, an allocation's
    :meth:`SessionMap.get` included, sees it: it is owed to the FILE only, every
    snapshot from here on carrying it (:func:`_serialize`). The caller awaits
    :func:`aflush` outside the lock and then calls :func:`settle_seed`, which publishes
    it only when that write landed.
    """
    matched, entry = self._resolve_alias(key)
    if entry:
        live = entry.get("sid")
        if isinstance(live, str) and live:
            return live, None
        fork = entry.get(_NATIVE_FORK_FIELD)
        if fork:
            source = fork.get("sid") if isinstance(fork, dict) else None
            return (source if isinstance(source, str) and source else _NATIVE_FORK_FIELD), None
    stored = matched if entry else canonical_key(key)
    if stored in self._pending_seeds:
        return "", None
    seed = {"key": stored, "sid": sid, "provider": provider, "cwd": cwd}
    self._pending_seeds[stored] = seed
    self._dirty = True
    return sid, seed


@_guarded
def settle_seed(self: SessionMap, seed: dict[str, Any], *, publish: bool) -> bool:
    """End the reservation *seed*: publish it into its entry, or drop it. True if published.

    Published only when *publish* (the caller saw a write that carries the seed land)
    and the entry still holds no conversation, so a ``set`` that landed meanwhile (a
    turn that started fresh while the seed was unseen) is kept. The published entry is
    exactly what the landed snapshot wrote (:func:`_seeded`). Either way the file is
    owed the map as it now stands: a dropped seed a snapshot carried is written out.
    """
    stored = seed.get("key")
    if not isinstance(stored, str) or self._pending_seeds.get(stored) is not seed:
        return False
    del self._pending_seeds[stored]
    entry = self._data.get(stored)
    published = publish and _seed_applies(entry)
    if published:
        self._data[stored] = _seeded(entry, seed)
    self._save()
    return published


@_guarded
def flush(self: SessionMap) -> None:
    """Force any pending deferred write to disk, synchronously.

    The deterministic durability point for SYNC contexts (no running loop,
    worker threads, tests): after this returns, the file reflects every
    mutation made so far (a no-op inside a :meth:`batched_save` block,
    whose exit already writes). The write queues behind any in-flight
    worker write on ``_io_lock`` and lands with a newer ticket, so an
    in-flight payload can never regress it. On the event loop prefer
    :meth:`aflush`: this method blocks its calling thread on disk I/O.
    """
    snapshot = self._claim_for_flush()
    if snapshot is None:
        return
    payload, seq = snapshot
    try:
        self._write_payload(payload, seq)
    except Exception:
        self._restore_dirty()
        raise


async def aflush(self: SessionMap) -> None:
    """Awaitable durability point: land pending state without blocking the loop.

    Same progress-based contract as :meth:`flush`, but the disk write runs
    in a worker thread, so a shutdown path awaiting this stays cancellable
    and a wedged filesystem cannot hold the loop. Cancellation mid-write
    re-owes the state (erring toward one redundant write — the orphaned
    thread write may still land, ordered by its ticket) and re-raises so
    the caller's deadline stays honest.
    """
    await self._reread_after_failed_load()
    snapshot = self._claim_for_flush()
    if snapshot is None:
        return
    payload, seq = snapshot
    try:
        await asyncio.to_thread(self._write_payload, payload, seq)
    except asyncio.CancelledError:
        self._restore_dirty()
        raise
    except Exception:
        self._restore_dirty()
        raise


async def aclose(self: SessionMap) -> None:
    """Retire deferred flush tasks and durably land every owed snapshot.

    Cancelling and awaiting the registered task handles both ends of the
    debounce lifecycle: a task cancelled before its first step leaves the
    dirty mark untouched, while a task cancelled after claiming a snapshot
    restores that mark in ``_flush_async``. ``aflush`` then queues a newer
    snapshot behind any worker-thread write that cancellation could not
    stop. Repeat if a mutation registered a replacement task while the
    durability write was in flight, and return only with no task retained.
    """
    while True:
        with _MAP_LOCK:
            task = self._flush_task
        if task is not None:
            task.cancel()
            try:
                await asyncio.gather(task, return_exceptions=True)
            finally:
                # A coroutine cancelled before its first step cannot run
                # _restore_dirty(), so retire its registration here. The
                # identity guard preserves a replacement scheduled by a
                # concurrent mutation.
                with _MAP_LOCK:
                    if self._flush_task is task:
                        self._flush_task = None

        await self.aflush()
        with _MAP_LOCK:
            if self._flush_task is None:
                return


def writes_refused(self: SessionMap) -> bool:
    """Whether :func:`_load` could not read the file and no re-read has adopted it since."""
    return self._load_failed


@_guarded
def _write(self: SessionMap) -> None:
    payload, seq = self._serialize()
    self._write_payload(payload, seq)


def _write_payload(self: SessionMap, payload: str, seq: int) -> None:
    """Land one serialized snapshot atomically; refuse to regress.

    Runs under ``_MAP_LOCK`` on the loop-side inline path, or on a worker thread
    WITHOUT it (holding it across disk I/O would stall loop-side mutations).
    The per-instance ``_io_lock`` and seq ticket stop a slow flush overwriting a
    newer write; instances sharing the file rely on the class contract's rule 3
    (only the live map writes). tmp+rename means a crash leaves at worst an OLDER
    well-formed map. After a failed :meth:`_load` it raises ``OSError`` without
    touching the file, so ``flush``/``aflush`` re-owe the state instead of
    reporting a save. After an unparsable load, the first write moves the file to
    ``<name>.corrupt-<utc>`` (:func:`_move_unparsed_aside`).
    """
    if self._load_failed:
        raise OSError(f"{self._path} was not readable at load; refusing to replace it")
    with self._io_lock:
        if seq <= self._written_seq:
            return
        if self._set_aside_owed:
            _move_unparsed_aside(self._path)
            self._set_aside_owed = False
        self._path.parent.mkdir(parents=True, exist_ok=True)
        tmp_fd, tmp_path = tempfile.mkstemp(dir=str(self._path.parent), suffix=".tmp")
        try:
            with os.fdopen(tmp_fd, "w", encoding="utf-8") as f:
                f.write(payload)
            replace_with_retry(tmp_path, str(self._path))
        except Exception:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
            raise
        self._written_seq = seq


def _move_unparsed_aside(path: pathlib.Path) -> None:
    """Rename the map file to ``<name>.corrupt-<UTC stamp>`` so the write after it keeps its bytes.

    Called under ``_io_lock`` by the first write after a load that could not parse
    the file. A rename that fails raises ``OSError`` and nothing is written, so the
    durability points re-owe the state and the file stays as it is.
    """
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    target = path.with_name(f"{path.name}.corrupt-{stamp}")
    suffix = 1
    while os.path.lexists(target):
        target = path.with_name(f"{path.name}.corrupt-{stamp}-{suffix}")
        suffix += 1
    try:
        replace_with_retry(path, target)
    except FileNotFoundError:
        return  # Gone since the load: there is nothing left to keep.
    logger.warning(
        "%s could not be parsed at load; kept its contents at %s and wrote the map in its place",
        path,
        target.name,
    )
