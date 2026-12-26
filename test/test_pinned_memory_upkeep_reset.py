"""The test floor clears pinned memory upkeep's per-chat records around every test.

``pinned_memory_upkeep._chats`` is filled by every turn of a dashboard chat and keyed
by session key, which tests reuse. ``_reset_pinned_memory`` in
``conftest_resets_pinned_memory.py`` is the floor's guard for it; the conftest's seal
refuses a guard it does not bind, so these tests drive the guard itself.
"""

from __future__ import annotations

import sys

from conftest_resets_pinned_memory import _reset_pinned_memory

from kiro_crew import pinned_memory_upkeep


def test_a_chat_recorded_by_an_earlier_test_is_gone_at_setup_and_after_teardown():
    pinned_memory_upkeep.measured("dashboard:reused", 10, ("earlier",), 1)
    assert pinned_memory_upkeep._chats
    guard = _reset_pinned_memory()
    next(guard)
    assert not pinned_memory_upkeep._chats
    pinned_memory_upkeep.measured("dashboard:reused", 10, ("this",), 1)
    for _ in guard:
        pass
    assert not pinned_memory_upkeep._chats


def test_the_guard_never_imports_the_module(monkeypatch):
    # A None entry makes an import in this window raise instead of building a
    # second module, and monkeypatch puts the real module back at teardown.
    monkeypatch.setitem(sys.modules, "kiro_crew.pinned_memory_upkeep", None)
    for _ in _reset_pinned_memory():
        pass
    assert sys.modules["kiro_crew.pinned_memory_upkeep"] is None
