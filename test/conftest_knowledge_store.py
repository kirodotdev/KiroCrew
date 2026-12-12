"""The session pin that lets the knowledge store's test seam close other threads' handles."""

from __future__ import annotations

import pytest


@pytest.fixture(autouse=True, scope="session")
def _knowledge_store_cross_thread_close():
    """Let ``KnowledgeStore._close_all_for_tests()`` close other threads' handles.

    Production connections keep SQLite's thread-affinity guard; the test seam
    needs it relaxed so a teardown on the loop thread can close the connections
    executor threads opened. Flipped once per session, before any store is built
    (the flag is read at connect time), and restored at session end.
    """
    from kiro_crew.knowledge import store as knowledge_store

    previous = knowledge_store._ALLOW_CROSS_THREAD_CLOSE_FOR_TESTS
    knowledge_store._ALLOW_CROSS_THREAD_CLOSE_FOR_TESTS = True
    try:
        yield
    finally:
        knowledge_store._ALLOW_CROSS_THREAD_CLOSE_FOR_TESTS = previous
