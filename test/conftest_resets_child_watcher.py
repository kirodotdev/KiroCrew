"""Per-test reset of ``kqueue_child_watcher._attached``. Bound in ``test/conftest.py``."""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


def _forget() -> None:
    module = sys.modules.get("kiro_crew.kqueue_child_watcher")
    if module is not None:
        module._attached = None


@per_test_guard
def _forget_attached_child_watcher():
    """A watcher one test left attached must not tell a later teardown to skip its reap."""
    _forget()
    try:
        yield
    finally:
        _forget()
