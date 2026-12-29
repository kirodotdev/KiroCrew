"""Per-test resets of process-global ``kiro_crew.aws_vend`` state.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import os
import sys

from conftest_guards import per_test_guard


@per_test_guard
def _fresh_aws_vend_state():
    """Forget every hand-out table and close a hand-out listener, before and after each test.

    ``aws_vend.state`` keeps its bearers, asks, approvals and confirms per process,
    and ``aws_vend.listener`` its server and socket path; any test that starts the
    dashboard's Unix site starts that listener. Left set, a later test on the same
    worker would see a listener that "listens" and the tables of another test.
    """

    def clear():
        # Only when a test already loaded the module: one loaded later starts clear.
        state = sys.modules.get("kiro_crew.aws_vend.state")
        if state is not None:
            state.reset()
        listener = sys.modules.get("kiro_crew.aws_vend.listener")
        server, path = getattr(listener, "_server", None), getattr(listener, "_path", "")
        if listener is None or (server is None and not path):
            return
        listener._server, listener._path, listener._dashboard = None, "", None
        try:
            # Closing is synchronous and safe on a loop the test already closed.
            if server is not None:
                server.close()
            if path and os.path.exists(path):
                os.unlink(path)
        except Exception:  # noqa: BLE001 -- forgotten either way
            pass

    clear()
    try:
        yield
    finally:
        clear()
