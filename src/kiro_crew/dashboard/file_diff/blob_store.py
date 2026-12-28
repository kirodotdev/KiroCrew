"""Whole before/after snapshots of the files a chat turn changed.

A side the turn record cannot carry whole (past
``chat_turn.file_changes._MAX_SNAPSHOT``) is stored here, and the record keeps
the id as ``before_blob`` / ``after_blob``. ``engine`` and
``dashboard.session_files`` read a stored side back with :func:`open_blob`.

Layout: one file per blob, ``<data home>/file-snapshots/<id>``, where the
id is 64 lowercase hex digits. Two kinds of id share the directory and cannot
collide:

* :func:`put_file` / :func:`put_text`: the SHA-256 of the stored bytes.
* :func:`put_captured_text` / :func:`queue_captured_text`: the keyed SHA-256 of a
  domain tag plus the bytes of the CAPTURED text, while the file holds
  ``transform(text)`` (the turn record's capture-time redaction). The id is
  known before the redaction runs, so the turn can record it at once and the
  redaction runs on the store's own worker thread, outside the turn's bounded
  flush. The same capture always yields the same id and the same bytes, so
  equal sides are stored once. The redaction verdict is read where the capture
  is made, so it is the one the turn record got, and it is part of the id: a
  raw and a redacted capture of the same text are two blobs. A raw capture (the
  owner's switch OFF inside an output seam) is stored as written and the
  transform never runs; a redacted one runs the transform with the credential
  pass forced on, so the owner changing the setting before the store's thread
  gets to it cannot change what an id holds. A captured side is text read with
  ``surrogateescape`` where its file holds a byte that is not UTF-8, and each such
  surrogate is written back as that byte (:func:`_side_bytes`), so two sides that
  differ only in such a byte are two blobs that differ there.

Writes are atomic (a temp file in the same directory, then a rename), so a
reader never sees half a blob. The directory is bounded by
``files.snapshot_store_max_bytes``: after each write the least recently used
blobs (oldest mtime; :func:`open_blob` and a repeated put refresh it) are
removed until the total fits. A blob larger than the whole budget is not
stored. A copy's last budget read, its rename and its prune run under
``_publish_lock``, and so does every prune a lowered budget starts, so a budget
set to ``0`` while a copy is in flight leaves no copy on disk: either the prune
runs first and the copy then reads ``0`` and clears the store itself, or the
copy is published first and the prune removes it. A removed or never-finished blob reads as expired (``open_blob`` returns
None); callers say so rather than show a partial side.

Every function here does disk IO and refuses to run on an event loop thread.

The files sit under the data home, which the agent's own shell can write, so a
blob is untrusted on read: :func:`open_blob` returns only a regular, single-link,
non-symlink file, and a reader opens it without following links and applies its
audience's redaction as it serves it.
"""

from __future__ import annotations

import hashlib
import logging
import os
import queue
import stat
import tempfile
import threading
import time
from collections.abc import Callable, Iterable
from pathlib import Path

from kiro_crew.atomic_write import on_event_loop, replace_with_retry
from kiro_crew.dashboard.file_diff import fingerprint, safe_open
from kiro_crew.owner_only_files import mkdirs_owner_only
from kiro_crew.security.redaction_switch import always_scan, credential_pass_bypassed

logger = logging.getLogger(__name__)

#: ``files.snapshot_store_max_bytes`` when the config cannot be read.
DEFAULT_MAX_BYTES = 2 * 1024 * 1024 * 1024

#: Largest side the turn capture stores, in characters. A captured side is held
#: in memory and redacted as one string (the redactor needs a credential's
#: delimiters in view), so this bounds that memory; a larger side keeps only the
#: record's top cut.
MAX_CAPTURED_SIDE_BYTES = 256 * 1024 * 1024

#: Captured text waiting for the worker thread, in characters. A capture past it
#: is not queued (the record keeps its top cut), so a burst of large writes cannot
#: pile up unbounded memory behind one redaction.
MAX_QUEUED_BYTES = 512 * 1024 * 1024

#: How long :func:`open_blob` waits for a queued capture of the id it was asked for.
DEFAULT_OPEN_WAIT_SECS = 60.0

_ID_LEN = 64
_HEX = frozenset("0123456789abcdef")
_TMP_PREFIX = ".tmp-"
#: A temp file older than this is a crashed write's leftover and is removed by a prune.
_STALE_TMP_SECS = 3600.0
_CHUNK = 1024 * 1024
_CAPTURE_TAG = b"kiro-crew file snapshot capture v1\0"


#: A TOP-LEVEL leaf of the data home, masked in every agent sandbox
#: (``sandbox_leaves._CREW_HIDDEN_LEAVES``) for the reason ``cache.CACHE_DIR_LEAF``
#: gives: the gateway reads these blobs back unsandboxed.
STORE_DIR_LEAF = "file-snapshots"


def store_dir() -> Path:
    """``<data home>/file-snapshots``."""
    from kiro_crew.config.loader import config_dir

    return config_dir() / STORE_DIR_LEAF


def budget_bytes() -> int:
    """``files.snapshot_store_max_bytes``, or :data:`DEFAULT_MAX_BYTES` when it cannot be read."""
    try:
        from kiro_crew.config.loader import KiroCrewConfig

        value = KiroCrewConfig.load().files.snapshot_store_max_bytes
    except Exception:
        logger.debug("Could not read files.snapshot_store_max_bytes", exc_info=True)
        return DEFAULT_MAX_BYTES
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return DEFAULT_MAX_BYTES
    return value


def is_blob_id(value: object) -> bool:
    """Whether *value* has the shape of a blob id: 64 lowercase hex digits."""
    return isinstance(value, str) and len(value) == _ID_LEN and set(value) <= _HEX


def captured_text_id(text: str, *, raw: bool | None = None) -> str:
    """The id :func:`put_captured_text` gives *text*, computed without storing anything.

    *raw* is whether the credential pass stands down for this capture; None reads
    it from the calling context (:func:`credential_pass_bypassed`).
    """
    if raw is None:
        raw = credential_pass_bypassed()
    # Keyed: the id reaches a redacted audience beside text the pass masked, and a plain hash
    # of the unmasked text would be a fingerprint of it.
    return fingerprint.keyed(
        _CAPTURE_TAG + (b"raw\0" if raw else b"redacted\0") + _side_bytes(text)
    )


def _side_bytes(text: str) -> bytes:
    """The bytes a captured side stands for: UTF-8, with each ``surrogateescape`` surrogate as its byte.

    A text holding a surrogate no byte stands for (outside U+DC80 to U+DCFF) is
    encoded with replacement.
    """
    try:
        return text.encode("utf-8", errors="surrogateescape")
    except UnicodeEncodeError:
        return text.encode("utf-8", errors="replace")


def _refuse_on_loop() -> None:
    if on_event_loop():
        raise RuntimeError("the file snapshot store does disk IO; call it off the event loop")


def _touch(path: Path) -> None:
    try:
        os.utime(path, None)
    except OSError:
        logger.debug("Could not refresh the use time of %s", path, exc_info=True)


def _unlink_quietly(path: str | Path) -> None:
    try:
        os.unlink(path)
    except OSError:
        pass


def _usable(path: Path) -> bool:
    """Whether *path* is a regular, single-link, non-symlink file."""
    try:
        st = os.lstat(path)
    except OSError:
        return False
    return stat.S_ISREG(st.st_mode) and st.st_nlink == 1


class _OverBudget(Exception):
    pass


#: Joins a copy's last budget read, rename and prune with every prune a lowered
#: budget starts (see the module docstring). Never held while a copy is written.
_publish_lock = threading.Lock()


def _prune_locked(root: Path, budget: int, *, keep: str | None) -> int:
    with _publish_lock:
        return _prune_dir(root, budget, keep=keep)


def _publish(chunks: Iterable[bytes], blob_id: str | None, root: Path, budget: int) -> str | None:
    """Write *chunks* to a temp file in *root*, then rename it to its id.

    With *blob_id* None the id is the SHA-256 of the bytes written. An id
    already present is refreshed and the temp file discarded. Returns None when
    the write failed or the blob is larger than the whole *budget*.
    """
    mkdirs_owner_only(root)
    # mkstemp creates the file owner-only (0600 on POSIX).
    fd, tmp = tempfile.mkstemp(prefix=_TMP_PREFIX, dir=root)
    size = 0
    digest = hashlib.sha256()
    try:
        with os.fdopen(fd, "wb") as out:
            for chunk in chunks:
                size += len(chunk)
                if size > budget:
                    raise _OverBudget()
                digest.update(chunk)
                out.write(chunk)
            out.flush()
            os.fsync(out.fileno())
    except _OverBudget:
        _unlink_quietly(tmp)
        logger.info("Not storing a %d+ byte file snapshot: the store budget is %d", size, budget)
        return None
    except Exception:
        _unlink_quietly(tmp)
        logger.warning("Could not store a file snapshot", exc_info=True)
        return None
    with _publish_lock:
        # The budget of this moment, which may have been lowered while the copy was
        # built (a redaction pass can take a while).
        budget = min(budget, budget_bytes())
        if size > budget or budget <= 0:
            _unlink_quietly(tmp)
            if budget <= 0:
                _prune_dir(root, 0, keep=None)  # ``0`` keeps nothing, older copies too
            logger.info("Not storing a %d byte file snapshot: the store budget is %d", size, budget)
            return None
        final_id = blob_id or digest.hexdigest()
        target = root / final_id
        try:
            if _usable(target):
                os.unlink(tmp)
                _touch(target)
            else:
                replace_with_retry(tmp, target)
        except Exception:
            _unlink_quietly(tmp)
            logger.warning("Could not store a file snapshot", exc_info=True)
            return None
        _prune_dir(root, budget, keep=final_id)
    return final_id


def _slices(data: bytes) -> Iterable[bytes]:
    view = memoryview(data)
    return (bytes(view[i : i + _CHUNK]) for i in range(0, len(view), _CHUNK))


def put_file(src: Path) -> str | None:
    """Store a copy of *src*; its SHA-256 hex id, or None when it could not be stored.

    *src* is opened without following a final symlink. The copy streams, so a
    file of any size within the budget is stored without holding it in memory.
    """
    _refuse_on_loop()
    # safe_open refuses a link on every platform: O_NOFOLLOW does not exist on
    # Windows, where a reparse point is refused instead.
    try:
        handle = safe_open.open_read(src)
    except OSError:
        return None
    with handle:
        chunks = iter(lambda: handle.read(_CHUNK), b"")
        return _publish(chunks, None, store_dir(), budget_bytes())


def put_text(text: str) -> str | None:
    """Store *text* as UTF-8; the SHA-256 of those bytes, or None when it could not be stored."""
    _refuse_on_loop()
    data = _side_bytes(text)
    return _publish(_slices(data), None, store_dir(), budget_bytes())


def put_captured_text(
    text: str,
    transform: Callable[[str], str],
    *,
    root: Path | None = None,
    budget: int | None = None,
    raw: bool | None = None,
) -> str | None:
    """Store ``transform(text)`` under :func:`captured_text_id` of *text*.

    Returns the id, or None when *text* is over :data:`MAX_CAPTURED_SIDE_BYTES`
    or the write failed. A capture already stored is only refreshed:
    *transform* does not run again. *root* and *budget* default to the current
    data home's store and budget.
    """
    _refuse_on_loop()
    root = store_dir() if root is None else root
    budget = budget_bytes() if budget is None else budget
    if min(budget, budget_bytes()) <= 0:
        # ``0`` keeps nothing: a capture that meets it (queued before the owner set
        # it) clears the store before either return below can skip that.
        _prune_locked(root, 0, keep=None)
        return None
    blob_id = captured_text_id(text, raw=raw)
    target = root / blob_id
    if _usable(target):
        _touch(target)
        return blob_id
    if len(text) > MAX_CAPTURED_SIDE_BYTES:
        return None
    if raw is None:
        raw = credential_pass_bypassed()
    # With the credential pass standing down (the owner's switch off) the text is
    # stored as written: no scan and no rewrite run over it. Otherwise the pass is
    # forced on, so the bytes match the verdict the id was made with.
    if raw:
        data = _side_bytes(text)
    else:
        with always_scan():
            data = _side_bytes(transform(text))
    return _publish(_slices(data), blob_id, root, budget)


# The worker that runs queued captures. One daemon thread: the redaction is
# CPU-bound, so more threads would only contend for the GIL, and a capture still
# queued at exit is lost the same way an evicted one is (it reads as expired).
_Job = tuple[str, str, Callable[[str], str], Path, int, bool]
_lock = threading.Lock()
_idle = threading.Condition(_lock)
_jobs: queue.SimpleQueue[_Job] = queue.SimpleQueue()
_pending: dict[tuple[Path, str], threading.Event] = {}  # process-cache-ok: self-emptying queue
_queued_chars = 0
_worker: threading.Thread | None = None  # process-cache-ok: the one worker thread


def queue_captured_text(text: str, transform: Callable[[str], str]) -> str | None:
    """:func:`put_captured_text` on the store's worker thread; the id at once.

    Returns the id the blob will have, or None when it will not be stored (over
    :data:`MAX_CAPTURED_SIDE_BYTES`, the whole budget, or with
    :data:`MAX_QUEUED_BYTES` already waiting). Until the worker has written it,
    :func:`open_blob` waits for it. The store and budget are those of the data
    home current when this is called.
    """
    global _queued_chars, _worker
    _refuse_on_loop()
    size = len(text)
    budget = budget_bytes()
    if size > MAX_CAPTURED_SIDE_BYTES or size > budget:
        if size > budget:
            # A budget set lower than what the store holds (``0`` keeps nothing) is
            # applied here, at the next capture it refuses: the store drops the copies
            # the budget does not allow and stops serving them.
            _prune_locked(store_dir(), budget, keep=None)
        return None
    root = store_dir()
    raw = credential_pass_bypassed()
    blob_id = captured_text_id(text, raw=raw)
    if _usable(root / blob_id):
        _touch(root / blob_id)
        return blob_id
    with _lock:
        if (root, blob_id) in _pending:
            return blob_id
        if _queued_chars + size > MAX_QUEUED_BYTES:
            logger.info("Not storing a %d-char file snapshot: the capture queue is full", size)
            return None
        _queued_chars += size
        _pending[(root, blob_id)] = threading.Event()
        if _worker is None or not _worker.is_alive():
            _worker = threading.Thread(target=_run_jobs, name="file-snapshot-store", daemon=True)
            _worker.start()
    # The verdict travels with the job: the store's thread has no seam of its own.
    _jobs.put((blob_id, text, transform, root, budget, raw))
    return blob_id


def _run_jobs() -> None:
    global _queued_chars
    while True:
        blob_id, text, transform, root, budget, raw = _jobs.get()
        try:
            # The budget of the moment the copy is written, if it is lower than the
            # one the capture was queued under.
            put_captured_text(
                text, transform, root=root, budget=min(budget, budget_bytes()), raw=raw
            )
        except Exception:
            logger.warning("Could not store a queued file snapshot", exc_info=True)
        finally:
            with _lock:
                _queued_chars -= len(text)
                # Release the side and any closure holding it before reporting idle.
                del text, transform, raw
                done = _pending.pop((root, blob_id), None)
                if not _pending:
                    _idle.notify_all()
            if done is not None:
                done.set()


def wait_idle(timeout: float) -> bool:
    """Block until no capture is queued; False when *timeout* seconds pass first."""
    _refuse_on_loop()
    return _drain(timeout)


def _drain(timeout: float) -> bool:
    """:func:`wait_idle` without the event-loop refusal, for a test's teardown, which runs on any thread."""
    deadline = time.monotonic() + timeout
    with _lock:
        while _pending:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return False
            _idle.wait(remaining)
    return True


def is_pending(blob_id: str) -> bool:
    """Whether a capture of *blob_id* is still queued or being written in this process.

    A reader told :func:`open_blob` found nothing asks this before it calls the
    side expired: a side the worker has not written yet is not gone.
    """
    if not is_blob_id(blob_id):
        return False
    root = store_dir()
    with _lock:
        return (root, blob_id) in _pending


def open_blob(blob_id: str, *, wait: float = DEFAULT_OPEN_WAIT_SECS) -> Path | None:
    """The stored file for *blob_id*, or None when it is unknown or has expired.

    A capture still queued is waited for, up to *wait* seconds. Reading the
    blob refreshes its use time, so the budget evicts it last. The path can
    still vanish before the caller opens it (a concurrent prune); the caller
    treats that open failure as expired too.
    """
    _refuse_on_loop()
    if not is_blob_id(blob_id):
        return None
    root = store_dir()
    if budget_bytes() <= 0:
        # A budget of ``0`` keeps and serves nothing, whenever it was set.
        _prune_locked(root, 0, keep=None)
        return None
    with _lock:
        waiting = _pending.get((root, blob_id))
    if waiting is not None:
        waiting.wait(max(0.0, wait))
    path = root / blob_id
    if not _usable(path):
        return None
    _touch(path)
    return path


def prune(max_bytes: int | None = None, *, keep: str | None = None) -> int:
    """Remove least recently used blobs until the store fits *max_bytes*; bytes freed.

    *max_bytes* defaults to :func:`budget_bytes`. *keep* (the blob just written)
    goes last of all. With a positive *max_bytes* it stays when an older blob
    could not be removed, and the store is over budget until a later prune. A temp file older than an hour, a crashed write's
    leftover, is removed too.
    """
    _refuse_on_loop()
    return _prune_locked(store_dir(), budget_bytes() if max_bytes is None else max_bytes, keep=keep)


def _prune_dir(root: Path, budget: int, *, keep: str | None) -> int:
    now = time.time()
    entries: list[tuple[bool, float, str, int]] = []
    try:
        names = os.listdir(root)
    except OSError:
        return 0
    for name in names:
        path = root / name
        try:
            st = os.lstat(path)
        except OSError:
            continue
        if name.startswith(_TMP_PREFIX):
            if now - st.st_mtime > _STALE_TMP_SECS:
                _unlink_quietly(path)
            continue
        if is_blob_id(name):
            entries.append((name == keep, st.st_mtime, name, st.st_size))
    total = sum(entry[3] for entry in entries)
    freed = 0
    held = False
    for is_keep, _mtime, name, size in sorted(entries):
        if budget > 0 and total <= budget:
            break  # a budget of ``0`` removes every entry, a zero-byte one too
        if is_keep and held and budget > 0:
            # An older blob could not go (Windows refuses to delete a file a reader
            # holds open): the store stays over budget until the next prune rather
            # than drop the blob just stored.
            break
        try:
            os.unlink(root / name)
        except FileNotFoundError:
            pass  # a concurrent prune removed it: its bytes are gone either way
        except OSError:
            held = True
            continue
        total -= size
        freed += size
    return freed
