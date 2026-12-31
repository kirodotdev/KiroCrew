"""Throwaway step timers for the A/B bench, loaded into every process by a .pth file.

Each process appends JSON lines to ``<dir>/trace-<pid>.jsonl`` (the directory is
in ``benchtrace.dir`` beside this file). Events:

* ``ident``: one ``read_member_database_identity`` call and its ms (a miss runs
  ``PRAGMA quick_check``; a hit is well under a millisecond).
* ``qembed``: one recall-query embed (model wait included) and its ms.
* ``lock``: ms spent waiting for a store's ``_db_lock`` in ``_fetch_all_locked``.
* ``sweep``: one ``backfill_missing_embeddings`` call, its ms and whether it was paused.
* ``commit``: one derived vector transaction.

A ``PAUSE`` file in the directory makes the sweep return 0 without work.
"""

from __future__ import annotations

import importlib.abc
import importlib.machinery
import json
import os
import sys
import threading
import time
from pathlib import Path

try:
    _DIR = Path(Path(__file__).with_name("benchtrace.dir").read_text().strip())
except OSError:  # a sandboxed child that cannot read the pointer records nothing
    _DIR = Path("/nonexistent-benchtrace")
_LOCK = threading.Lock()


def _emit(event: str, **fields) -> None:
    line = json.dumps({"ev": event, "t": time.time(), **fields})
    try:
        with _LOCK, open(_DIR / f"trace-{os.getpid()}.jsonl", "a", encoding="utf-8") as out:
            out.write(line + "\n")
    except OSError:
        pass


def _patch_vector_memory(module) -> None:
    real_ident = module.read_member_database_identity

    def ident(*args, **kwargs):
        start = time.perf_counter()
        try:
            return real_ident(*args, **kwargs)
        finally:
            _emit("ident", ms=(time.perf_counter() - start) * 1000)

    module.read_member_database_identity = ident
    store = module.VectorMemoryStore
    real_try = store._try_embed

    def try_embed(self, text, *args, **kwargs):
        if not kwargs.get("query"):
            return real_try(self, text, *args, **kwargs)
        start = time.perf_counter()
        try:
            return real_try(self, text, *args, **kwargs)
        finally:
            _emit("qembed", ms=(time.perf_counter() - start) * 1000)

    store._try_embed = try_embed
    real_commit = store._vector_commit

    def vector_commit(self, *args, **kwargs):
        _emit("commit")
        return real_commit(self, *args, **kwargs)

    store._vector_commit = vector_commit
    real_fetch = store._fetch_all_locked

    def fetch_all_locked(self, *args, **kwargs):
        start = time.perf_counter()
        lock = self._db_lock
        lock.acquire()
        waited = (time.perf_counter() - start) * 1000
        try:
            return real_fetch(self, *args, **kwargs)
        finally:
            lock.release()
            if waited > 1:
                _emit("lock", ms=waited)

    store._fetch_all_locked = fetch_all_locked


def _patch_embedding_repair(module) -> None:
    real = module.backfill_missing_embeddings

    def backfill(*args, **kwargs):
        paused = (_DIR / "PAUSE").exists()
        start = time.perf_counter()
        try:
            return 0 if paused else real(*args, **kwargs)
        finally:
            _emit("sweep", ms=(time.perf_counter() - start) * 1000, paused=paused)

    module.backfill_missing_embeddings = backfill


_PATCHES = {
    "kiro_crew.vector_memory": _patch_vector_memory,
    "kiro_crew.vector_memory_runtime.embedding_repair": _patch_embedding_repair,
}


class _Loader(importlib.abc.Loader):
    def __init__(self, real, patch):
        self._real = real
        self._patch = patch

    def create_module(self, spec):
        return self._real.create_module(spec)

    def exec_module(self, module):
        self._real.exec_module(module)
        try:
            self._patch(module)
        except Exception as exc:  # noqa: BLE001 - a timer must never break the bench
            _emit("patch_error", module=module.__name__, error=repr(exc))


class _Finder(importlib.abc.MetaPathFinder):
    def find_spec(self, name, path, target=None):
        patch = _PATCHES.get(name)
        if patch is None:
            return None
        spec = importlib.machinery.PathFinder.find_spec(name, path)
        if spec is None or spec.loader is None:
            return None
        spec.loader = _Loader(spec.loader, patch)
        return spec


if not any(isinstance(finder, _Finder) for finder in sys.meta_path):
    sys.meta_path.insert(0, _Finder())
