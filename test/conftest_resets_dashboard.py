"""Per-test resets of process-global ``kiro_crew.dashboard`` state.

The suite conftest imports and re-binds these names so pytest registers each fixture as
its own. Plain module, never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _no_full_chat_lapse_timers():
    """No lapse timer left: ``full_chat_waits._place`` keeps the earlier of two timers,
    so one an earlier test left on a state would decide this test's timer."""

    def clear():
        module = sys.modules.get("kiro_crew.dashboard.full_chat_waits")
        if module is not None:
            for _loop, timer in list(module._LAPSE_TIMERS.values()):
                timer.cancel()
            module._LAPSE_TIMERS.clear()

    clear()
    try:
        yield
    finally:
        clear()


@per_test_guard
def _reset_creator_titles():
    """Give every test an EMPTY last-known-title registry (``dashboard.creator_titles``).

    Every lineage join remembers the titles of the live rows it sees, process-wide, and
    a remembered title rides any later ``parent`` that cites that slot as closed. Left
    over, one test's titles would add a ``title`` key to another test's exact-payload
    assertion -- and the module that writes them is not the one that misreads them.
    Read from ``sys.modules`` rather than imported, so a test that pins what a code
    path imports never sees this fixture load the module for it.
    """
    import sys as _sys

    def _reset() -> None:
        mod = _sys.modules.get("kiro_crew.dashboard.creator_titles")
        if mod is not None:
            mod._reset_for_tests()

    _reset()
    try:
        yield
    finally:
        _reset()


@per_test_guard
def _isolate_builtin_template_scan(_floor_monkeypatch):
    """Give each test no kept shipped-template scan (``dashboard_templates.catalog``).

    A kept scan is keyed on its folder's names and stats, so a test that counts or
    patches the loader would otherwise see an earlier test's scan answer for it. Only
    an imported module can hold one, so a run that never imports it pays nothing.
    """
    catalog = sys.modules.get("kiro_crew.dashboard_templates.catalog")
    if catalog is None:
        return
    _floor_monkeypatch.setattr(catalog, "_builtin_memo", None)


@per_test_guard
def _forget_seen_notifications_file(_floor_monkeypatch):
    """Give each test no remembered notifications-file line count (``_seen_file``).

    A count kept from an earlier test's file would let an append skip the read that
    decides the trim. Only an imported module can hold one.
    """
    module = sys.modules.get("kiro_crew.dashboard.state_parts.notification_log")
    if module is not None:
        # ``raising=False``: a tree with the production change reverted (prove.py)
        # has no such global, and the guard must not turn every test there into a
        # setup error.
        _floor_monkeypatch.setattr(module, "_seen_file", None, raising=False)
