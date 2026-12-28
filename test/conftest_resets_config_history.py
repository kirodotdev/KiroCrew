"""Per-test reset of what ``config_history`` remembers about its last failed copy.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _forget_config_history_failure(_floor_monkeypatch):
    """Start every test with no failed ``config.json`` copy on record.

    A copy that could not be kept is remembered until one is written, and the bell for
    it rings once per run of failures. A test that makes a copy fail would otherwise
    leave the warning, or a bell that already rang, to every later test on the worker.

    ``raising=False`` lets the tests of that module run, and fail on what they assert,
    against a source tree without these two names.
    """
    history = sys.modules.get("kiro_crew.config.config_history")
    if history is not None:
        _floor_monkeypatch.setattr(history, "_failure", None)
        _floor_monkeypatch.setattr(history, "_failed_at", 0.0)
        _floor_monkeypatch.setattr(history, "_writes_land", False)
        _floor_monkeypatch.setattr(history, "_newest_at", 0.0, raising=False)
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
            _floor_monkeypatch.setattr(missing, name, start)
    note = sys.modules.get("kiro_crew.notifications.config_history_note")
    if note is not None:
        _floor_monkeypatch.setattr(note, "_raised", False)
        _floor_monkeypatch.setattr(note, "_unsaved", False, raising=False)
