"""The undelivered-call records a patrol or a needs-you list reads, with the Runtime Fabric on.

A worker has a record (:mod:`kiro_crew.work_ledger_undelivered`) only from a call that was
lost, or a turn that never started, until it gets through again: on most boards nobody has
one. So each of the two lists the folder they lie in once per look and asks the store only
about a worker whose record is there, or about everybody when the folder cannot be listed.
What a record says is the store's to decide.

The list lasts as long as its look. A record written after it was taken is told by the next
look, as one written after the store went to that worker's file is.
"""

from __future__ import annotations

import os
from typing import Any

from kiro_crew import work_ledger
from kiro_crew.session_ledger_layout import _store_name


class Listed:
    """The store's two questions about an item's record, asked only where there can be one."""

    def __init__(self) -> None:
        #: The records' file names; ``None`` when they cannot be listed.
        self._names: frozenset[str] | None
        try:
            self._names = frozenset(os.listdir(work_ledger.undelivered_dir()))
        except FileNotFoundError:
            self._names = frozenset()  # There is no folder until the first record.
        except OSError:
            self._names = None

    def _may_have(self, item: Any) -> bool:
        if self._names is None:
            return True
        worker = item.worker_session_key
        try:
            return bool(self._names and worker) and f"{_store_name(worker)}.json" in self._names
        except UnicodeError:
            # No file can be named for this key: the store finds no record for it either.
            return False

    def read_undelivered(self, conductor_key: str, item: Any) -> dict[str, str] | None:
        return work_ledger.read_undelivered(conductor_key, item) if self._may_have(item) else None

    def not_started_at(self, conductor_key: str, item: Any) -> str:
        return work_ledger.not_started_at(conductor_key, item) if self._may_have(item) else ""
