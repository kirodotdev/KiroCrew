"""The ``store`` fixtures and helpers shared by the ``test_knowledge*.py`` modules.

``store`` and ``store_factory`` are defined as ``store_fixture`` and
``store_factory_fixture`` under ``@pytest.fixture(name=...)`` so a test module
can import them without each test's parameter shadowing the import.
``counting_state_rows`` counts the per-document state rows a store read hands
to Python.
"""

from __future__ import annotations

import contextlib
import re

import pytest

from kiro_crew.knowledge.store import KnowledgeStore


@pytest.fixture(name="store")
def store_fixture(tmp_path):
    s = KnowledgeStore(str(tmp_path / "test.db"))
    yield s
    s._close_all_for_tests()


@pytest.fixture(name="store_factory")
def store_factory_fixture(tmp_path):
    """Return a callable that creates a new store at a given path."""
    stores = []

    def _make(name="test.db"):
        s = KnowledgeStore(str(tmp_path / name))
        stores.append(s)
        return s

    yield _make
    for s in stores:
        s._close_all_for_tests()


_STATE_QUERY = re.compile(r"\bFROM (folder_file_state|artifact_item_state|agent_item_state)\b")


class RowCountingConnection:
    """Delegates to the store's connection, counting rows the state queries return."""

    def __init__(self, inner):
        self._inner = inner
        self.state_rows = 0

    def execute(self, sql, params=()):
        cursor = self._inner.execute(sql, params)
        if not _STATE_QUERY.search(sql):
            return cursor
        rows = cursor.fetchall()
        self.state_rows += len(rows)
        return _Fetched(rows)

    def __getattr__(self, name):
        return getattr(self._inner, name)


class _Fetched:
    def __init__(self, rows):
        self._rows = rows

    def fetchall(self):
        return self._rows

    def __iter__(self):
        return iter(self._rows)


@contextlib.contextmanager
def counting_state_rows(store):
    """Route ``store.db`` through a :class:`RowCountingConnection` for the block."""
    inner = store.db
    counting = RowCountingConnection(inner)
    store._thread_local.conn = counting
    try:
        yield counting
    finally:
        store._thread_local.conn = inner
