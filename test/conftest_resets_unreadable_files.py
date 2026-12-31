"""Per-test resets of the log-once records of readers that skipped or refused a file.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard

#: (module, set) pairs: each set holds what this process already logged about a skipped read
#: (the files; for ``kiro_crew.hooks``, the reasons a validated read refused, logged at DEBUG).
_SKIPPED_READ_SETS = (
    ("kiro_crew.acp.harness.codex", "_SKIPPED_CONFIG_LOGGED"),
    ("kiro_crew.skills_review", "_UNREADABLE_PENDING_LOGGED"),
    ("kiro_crew.subagent_persistence_tombstones", "_UNREADABLE_PRIOR_LOGGED"),
    ("kiro_crew.hooks", "_VALIDATED_READ_REFUSALS_LOGGED"),
    # A saved prompt read as UTF-8 that is UTF-16 or UTF-32 is warned about once per file.
    ("kiro_crew.quick_prompts", "_WARNED_WIDE"),
    # A project hook-file cap is reported once per folder and file-name list.
    ("kiro_crew.agent_sdk.project_hook_files", "_truncation_audited"),
    # A config file that is listed but cannot be stat'ed is warned about once per errno.
    ("kiro_crew.config.unstatable", "_warned"),
)


@per_test_guard
def _fresh_unreadable_file_warnings(_floor_monkeypatch):
    """No skipped or refused file read logged yet: an entry or the ``kiro_crew.beacon``
    ``_process_local_id_logged`` flag an earlier test on the same worker left would
    silence this test's log line. Cleared before and after, only when the module is
    already imported, and read with ``getattr`` so a tree without these names
    (``prove.py``'s revert of the change) still runs its tests."""

    def clear():
        for module_name, name in _SKIPPED_READ_SETS:
            logged = getattr(sys.modules.get(module_name), name, None)
            if logged is not None:
                logged.clear()

    clear()
    beacon = sys.modules.get("kiro_crew.beacon")
    if hasattr(beacon, "_process_local_id_logged"):
        _floor_monkeypatch.setattr(beacon, "_process_local_id_logged", False)
    try:
        yield
    finally:
        clear()
