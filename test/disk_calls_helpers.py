"""Counting what one request asks of the disk and of the worker threads, for the count
budgets of the page lists."""

from __future__ import annotations

import asyncio
import builtins
import io
import os
import sys
import threading
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest

from kiro_crew import pinned_fs_primitives

#: Python's ways to the disk, by the budget each counts towards.
_CALLS: dict[str, list[tuple[Any, str]]] = {
    "opens": [(builtins, "open"), (io, "open"), (os, "open")],
    "stats": [(os, "stat"), (os, "lstat"), (os, "readlink")],
    "listings": [(os, "scandir"), (os, "listdir")],
}
if sys.platform == "win32":
    # CreateFileW opens this one; elsewhere it ends in os.open and would count twice.
    _CALLS["opens"].append((pinned_fs_primitives, "open_file_no_reparse"))


class DiskCalls:
    """Counts opens, stats and listings of paths below *roots*, from any thread.

    ``os.DirEntry`` answers from its own C code and is not counted.
    """

    def __init__(self, monkeypatch: pytest.MonkeyPatch, *roots: Path) -> None:
        self._roots = tuple(str(root) for root in roots)
        self._guard = threading.Lock()
        self._on = False
        self.counts: Counter[str] = Counter()
        self.paths: list[str] = []
        for kind, calls in _CALLS.items():
            for module, name in calls:
                monkeypatch.setattr(module, name, self._counting(kind, getattr(module, name)))

    def _counting(self, kind: str, real: Any) -> Any:
        def call(path: Any = ".", *args: Any, **kwargs: Any) -> Any:
            if self._on and isinstance(path, (str, bytes, os.PathLike)):
                text = os.fsdecode(path)
                if text.startswith(self._roots):
                    with self._guard:
                        self.counts[kind] += 1
                        self.paths.append(f"{kind} {text}")
            return real(path, *args, **kwargs)

        return call

    @contextmanager
    def counted(self) -> Iterator[Counter[str]]:
        """The calls made inside the block, by kind."""
        self.counts, self.paths, self._on = Counter(), [], True
        try:
            yield self.counts
        finally:
            self._on = False


class ThreadHops:
    """Counts the hops from an event loop to a worker thread, whatever the pool."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self._on = False
        self.made: list[str] = []
        real = asyncio.base_events.BaseEventLoop.run_in_executor

        def counting(loop: Any, executor: Any, func: Any, *args: Any) -> Any:
            if self._on:
                self.made.append(repr(func))
            return real(loop, executor, func, *args)

        monkeypatch.setattr(asyncio.base_events.BaseEventLoop, "run_in_executor", counting)

    @contextmanager
    def counted(self) -> Iterator[list[str]]:
        """What hopped inside the block."""
        self.made, self._on = [], True
        try:
            yield self.made
        finally:
            self._on = False
