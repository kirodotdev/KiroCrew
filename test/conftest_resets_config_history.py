"""Per-test reset of what ``config_history`` remembers about its last failed copy.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected. ``test/integration/conftest.py`` applies the same
:func:`config_history_fresh_values` before each of its boots.
"""

from __future__ import annotations

import sys
from types import ModuleType
from typing import Iterator

from conftest_guards import per_test_guard


def config_history_fresh_values() -> Iterator[tuple[ModuleType, str, object]]:
    """``(module, name, value)`` for each global a fresh process starts with.

    Only for the modules already imported: one that is not has nothing to forget.
    """
    history = sys.modules.get("kiro_crew.config.config_history")
    if history is not None:
        yield history, "_failure", None
        yield history, "_failed_at", 0.0
        yield history, "_writes_land", False
        yield history, "_newest_at", 0.0
    missing = sys.modules.get("kiro_crew.config.bots_missing")
    if missing is not None:
        for name, start in (
            ("_known", None),
            ("_seen", None),
            ("_kept", None),
            ("_early", None),
            ("_saving", 0),
            ("_saves", 0),
            ("_loss", None),
            ("_unwritten", None),
            ("_over", False),
            ("_accepted", None),
            ("_undo", None),
        ):
            yield missing, name, start
    note = sys.modules.get("kiro_crew.notifications.config_history_note")
    if note is not None:
        yield note, "_raised", False


@per_test_guard
def _forget_config_history_failure(_floor_monkeypatch):
    """Start every test with no failed ``config.json`` copy on record.

    A copy that could not be kept is remembered until one is written, and the bell for
    it rings once per run of failures. A test that makes a copy fail would otherwise
    leave the warning, or a bell that already rang, to every later test on the worker.

    ``raising=False`` lets the tests of that module run, and fail on what they assert,
    against a source tree without ``_newest_at``.
    """
    for module, name, value in config_history_fresh_values():
        _floor_monkeypatch.setattr(module, name, value, raising=name != "_newest_at")
