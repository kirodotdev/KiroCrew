"""Per-test resets of process-global remote-dispatch state.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _forget_remote_crew_versions():
    """Give every test an empty remote-dispatch version record and warn-once set.

    ``remote_dispatch_routes.check_version`` records each crew's version in
    ``_PEER_VERSIONS``, when it read it in ``_PEER_VERSION_READ_AT``, and warns once
    per pair in ``_SKEW_WARNED``. All three are process-global, so a test that reads
    a skewed crew would silence the warning, name its version, or let a later test
    on the same worker reuse that read.
    """

    def _clear() -> None:
        # Read from sys.modules, never imported here: a test pins that the route
        # table does not load this module at import.
        mod = sys.modules.get("kiro_crew.dashboard.handlers.remote_dispatch_routes")
        if mod is not None:
            mod._PEER_VERSIONS.clear()
            getattr(mod, "_PEER_VERSION_READ_AT", {}).clear()
            mod._SKEW_WARNED.clear()

    _clear()
    yield
    _clear()


@per_test_guard
def _forget_pending_close_scans():
    """Give every test an empty ``work_ledger_remote._PENDING_CLOSE_MEMO``.

    The close sweep's scan keeps each board's answer by its items directory's
    stamp for the life of the process, so a board a test settled would be answered
    from an earlier test's walk on the same worker.
    ``remote_puller._LEFT_BOUND_DUE`` too: an earlier test's try would hold a sweep's retire.
    """

    def _clear() -> None:
        mod = sys.modules.get("kiro_crew.work_ledger_remote")
        memo = getattr(mod, "_PENDING_CLOSE_MEMO", None)
        if memo is not None:
            memo.clear()
        puller = sys.modules.get("kiro_crew.dashboard.handlers.remote_puller")
        getattr(puller, "_LEFT_BOUND_DUE", {}).clear()

    _clear()
    yield
    _clear()
