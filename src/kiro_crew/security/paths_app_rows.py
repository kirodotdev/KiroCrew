"""The state of one listing of the rows installed apps declare for the tool gate.

``paths_targets`` lists each kind of app-declared row (installed apps' credential masks,
agents' read-only directories) on the ``mc-pathres`` threads, and keeps one
:class:`_AppRowsListing` per kind: the last listing to reuse, the listing in flight and
the listing it last abandoned. A change to what a listing keeps goes here; how a check
takes one stays in ``paths_targets._listed_rows``.

``kiro_crew.security.paths`` serves every name defined here, and a patch through it
reaches this module (:mod:`kiro_crew._facade_mirror`); this module imports no other part
of the path floor.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from concurrent.futures import Future
from typing import Generic, TypeVar

#: What one kind of listing holds.
_Listed = TypeVar("_Listed")


class _AppRowsListing(Generic[_Listed]):
    """One kind of app-declared tool-gate rows: how it is listed, and its last listing.

    *lister* scans ``apps/`` and stats each manifest and record, so it runs on the
    ``mc-pathres`` threads within ``paths_targets._APP_ROWS_BUDGET_SECS`` (or on the
    calling thread, for a caller already on its own worker thread). *reuse_off_loop*
    says whether a thread with no event loop reuses a fresh listing too, or takes its
    own every time.
    """

    def __init__(self, name: str, lister: Callable[[], _Listed], *, reuse_off_loop: bool):
        self.name = name
        self.lister = lister
        self.reuse_off_loop = reuse_off_loop
        self.lock = threading.Lock()
        #: ``(expiry, KIROCREW_HOME, declarations generation, rows)`` of the last listing.
        self.cache: tuple[float, str, int, _Listed] | None = None
        #: ``(KIROCREW_HOME, generation it started at, future, missed a deadline, started
        #: at)`` of the listing in flight.
        self.pending: tuple[str, int, Future[_Listed], bool, float] | None = None
        #: The listing last abandoned, which may still hold its thread.
        self.abandoned: Future[_Listed] | None = None

    def last_listed(self) -> _Listed | None:
        """The last listing, without listing (for a log label only)."""
        cached = self.cache
        return None if cached is None else cached[3]

    def reset(self) -> None:
        """Forget the last listing and any listing in flight (tests)."""
        with self.lock:
            self.cache = None
            self.pending = None
            self.abandoned = None
