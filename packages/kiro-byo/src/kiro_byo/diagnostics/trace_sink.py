"""Bounded JSONL trace sinks for :mod:`kiro_byo.diagnostics.runtime_trace`.

``RuntimeTraceStore`` owns payload construction and redaction; a sink owns the
write path.  ``AsyncJsonlTraceSink`` keeps the caller cheap: ``emit()`` only
enqueues a payload and a single daemon writer thread appends up to
``MAX_BATCH_RECORDS`` rows (or waits at most ``BATCH_WINDOW_SECONDS`` for a
batch to form) under the existing bounded retention rules.

``SyncJsonlTraceSink`` preserves the historical synchronous write path and is
selected with ``KIRO_BYO_TRACE_SINK=sync`` as a rollback switch.

A full queue never blocks the caller: the row is counted in ``dropped`` and
``emit()`` returns ``False``.  ``flush(timeout)`` waits for every accepted row
to reach disk and reports timeout with ``False`` instead of raising.
"""
from __future__ import annotations

import atexit
import queue
import threading
import time
from pathlib import Path
from typing import Any, Mapping, Protocol, runtime_checkable

from ..state_io import _append_bounded_jsonl, _file_transaction_lock

DEFAULT_QUEUE_CAPACITY = 4096
MAX_BATCH_RECORDS = 64
BATCH_WINDOW_SECONDS = 0.05
_IDLE_POLL_SECONDS = 0.5
_CLOSE_TIMEOUT_SECONDS = 5.0


@runtime_checkable
class TraceSink(Protocol):
    """Write seam shared by the async and synchronous trace sinks."""

    @property
    def dropped(self) -> int:
        """Rows rejected because the queue was full or a batch write failed."""
        ...

    def emit(self, payload: Mapping[str, Any]) -> bool:
        """Accept one already-redacted payload; never blocks the caller."""
        ...

    def flush(self, timeout: float | None = None) -> bool:
        """Wait until accepted payloads are persisted; ``False`` on timeout."""
        ...

    def close(self) -> None:
        """Flush and stop this sink permanently.

        Sinks shared through :func:`get_trace_sink` must not be closed while
        other stores may still emit; ``RuntimeTraceStore`` never closes them.
        """
        ...


def _path_key(path: Path) -> str:
    try:
        return str(path.resolve())
    except OSError:
        return str(path)


_PATH_LOCKS: dict[str, threading.Lock] = {}
_PATH_LOCKS_GUARD = threading.Lock()


def shared_path_lock(path: Path) -> threading.Lock:
    """Return the in-process lock shared by every sink and reader of ``path``."""
    key = _path_key(path)
    with _PATH_LOCKS_GUARD:
        return _PATH_LOCKS.setdefault(key, threading.Lock())


class SyncJsonlTraceSink:
    """Synchronous bounded JSONL appender; the rollback path."""

    def __init__(self, path: Path, *, max_records: int) -> None:
        self.path = Path(path)
        self.max_records = int(max_records)
        self._lock = shared_path_lock(self.path)

    @property
    def dropped(self) -> int:
        return 0

    def emit(self, payload: Mapping[str, Any]) -> bool:
        # Keep historical semantics: write failures propagate to the caller.
        with self._lock, _file_transaction_lock(self.path):
            _append_bounded_jsonl(self.path, payload, self.max_records, batch_trim=True)
        return True

    def flush(self, timeout: float | None = None) -> bool:
        return True

    def close(self) -> None:
        return None


class AsyncJsonlTraceSink:
    """Bounded-queue sink with one batched writer thread per trace file."""

    def __init__(
        self,
        path: Path,
        *,
        max_records: int,
        capacity: int = DEFAULT_QUEUE_CAPACITY,
    ) -> None:
        if capacity < 1:
            raise ValueError("trace queue capacity must be positive")
        self.path = Path(path)
        self.max_records = int(max_records)
        self.capacity = int(capacity)
        self._lock = shared_path_lock(self.path)
        self._queue: queue.Queue[Mapping[str, Any]] = queue.Queue(maxsize=self.capacity)
        self._condition = threading.Condition()
        self._pending = 0  # queued + currently writing
        self._dropped = 0
        self._worker: threading.Thread | None = None
        # Serializes stop/accept decisions with worker startup so an accepted
        # row always has a live worker to drain it.
        self._lifecycle_lock = threading.Lock()
        self._stop = threading.Event()

    @property
    def dropped(self) -> int:
        with self._condition:
            return self._dropped

    def emit(self, payload: Mapping[str, Any]) -> bool:
        with self._lifecycle_lock:
            if self._stop.is_set():
                with self._condition:
                    self._dropped += 1
                return False
            self._start_worker_locked()
            with self._condition:
                try:
                    self._queue.put_nowait(payload)
                except queue.Full:
                    self._dropped += 1
                    return False
                self._pending += 1
                return True

    def flush(self, timeout: float | None = None) -> bool:
        """Wait until every accepted row has been written or ``timeout`` expires."""
        deadline = None if timeout is None else time.monotonic() + max(0.0, float(timeout))
        with self._condition:
            while self._pending:
                remaining = None if deadline is None else deadline - time.monotonic()
                if remaining is not None and remaining <= 0:
                    return False
                self._condition.wait(remaining)
        return True

    def close(self) -> None:
        # Setting stop under the lifecycle lock blocks any later emit/accept;
        # the worker still drains every accepted row before it exits.
        with self._lifecycle_lock:
            self._stop.set()
        self.flush(timeout=_CLOSE_TIMEOUT_SECONDS)
        worker = self._worker
        if worker is not None and worker is not threading.current_thread():
            worker.join(timeout=_CLOSE_TIMEOUT_SECONDS)
        if worker is None or not worker.is_alive():
            # Surface any rows an unexpectedly dead worker never wrote.
            with self._condition:
                if self._pending:
                    self._dropped += self._pending
                    self._pending = 0
                    self._condition.notify_all()

    def _start_worker_locked(self) -> None:
        """Start the writer; caller holds ``_lifecycle_lock``."""
        if self._worker is not None:
            return
        worker = threading.Thread(
            target=self._run,
            name=f"trace-sink-{self.path.name}",
            daemon=True,
        )
        self._worker = worker
        worker.start()

    def _run(self) -> None:
        while True:
            try:
                first = self._queue.get(timeout=_IDLE_POLL_SECONDS)
            except queue.Empty:
                if self._stop.is_set():
                    return
                continue
            batch = self._collect_batch(first)
            try:
                self._write_batch(batch)
            finally:
                with self._condition:
                    self._pending -= len(batch)
                    self._condition.notify_all()
            if self._stop.is_set() and self._queue.empty():
                return

    def _collect_batch(self, first: Mapping[str, Any]) -> list[Mapping[str, Any]]:
        batch = [first]
        deadline = time.monotonic() + BATCH_WINDOW_SECONDS
        while len(batch) < MAX_BATCH_RECORDS:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            try:
                batch.append(self._queue.get(timeout=remaining))
            except queue.Empty:
                break
        return batch

    def _write_batch(self, batch: list[Mapping[str, Any]]) -> None:
        try:
            with self._lock, _file_transaction_lock(self.path):
                for payload in batch:
                    _append_bounded_jsonl(
                        self.path, payload, self.max_records, batch_trim=True,
                    )
        except Exception:
            # A trace write must never kill the writer thread. Count the rows
            # so the loss is observable through ``dropped`` instead of silent.
            with self._condition:
                self._dropped += len(batch)


_SINKS: dict[tuple[str, str, int], TraceSink] = {}
_SINKS_GUARD = threading.Lock()


def get_trace_sink(path: Path, *, kind: str, max_records: int) -> TraceSink:
    """Return the process-wide sink for one file, kind and retention limit.

    RuntimeTraceStore is often instantiated per event; sharing the sink keeps a
    single writer thread and one FIFO ordering per trace file.
    """
    key = (_path_key(path), kind, int(max_records))
    with _SINKS_GUARD:
        sink = _SINKS.get(key)
        if sink is None:
            if kind == "sync":
                sink = SyncJsonlTraceSink(path, max_records=max_records)
            else:
                sink = AsyncJsonlTraceSink(path, max_records=max_records)
            _SINKS[key] = sink
        return sink


def _flush_all_at_exit() -> None:
    """Best-effort drain of accepted rows when the interpreter exits."""
    with _SINKS_GUARD:
        sinks = list(_SINKS.values())
    for sink in sinks:
        try:
            sink.flush(timeout=_CLOSE_TIMEOUT_SECONDS)
        except Exception:
            pass


atexit.register(_flush_all_at_exit)
