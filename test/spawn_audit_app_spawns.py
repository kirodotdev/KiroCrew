"""The spawn audit's benign-spawn rows for the builtin apps under ``apps/builtins/``.

``test_spawn_audit.py`` checks the unrouted spawns in ``src/kiro_crew`` against
``BENIGN_SPAWNS``, the union of this table and ``BENIGN_PACKAGE_SPAWNS`` in
``spawn_audit_helpers.py``. A row is keyed by ``<relpath>::<enclosing function>``, and a
comment above a row or a run of rows justifies them; the rule for adding one is the
comment above ``BENIGN_SPAWNS`` in ``test_spawn_audit.py``.
"""

from __future__ import annotations

BENIGN_APP_SPAWNS: frozenset[str] = frozenset(
    {
        # Stand-in for a run's writer: fixed command and argv, cwd=tmp_path, not agent-influenced.
        "apps/builtins/workflows/server.py::handle_run",
    }
)
