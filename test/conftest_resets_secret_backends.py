"""Per-test reset of process-global secret-backend state.

Part of ``test/conftest.py``, which imports and re-binds this name so pytest
registers it as the suite conftest's own; see the import block there. Plain
module, never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _forget_secret_backend_state():
    """Give every test no approved 1Password client, no extra registered secret
    backend and no connect generation.

    ``onepassword._APPROVED`` keeps the SDK client a test stubbed, with a clock
    reading; ``backend._REGISTERED`` keeps a backend a test registered; and
    ``dashboard.handlers.secret_backends`` keeps per-backend generations and
    locks (``_GENERATION``, ``_LAST_CHANGE``, ``_LOCKS``, which ``reset_for_tests``
    clears). Nothing in production clears them: one gateway owns the process. Left
    set, a later test on the same worker reads a listing as approved, sees an
    extra backend, or has its connect refused as replaced.

    Reset before and after, so a test that never imported a module pays one
    dict lookup each way.
    """

    def forget() -> None:
        onepassword = sys.modules.get("kiro_crew.secrets.onepassword")
        if onepassword is not None:
            onepassword.forget_approvals()
        backend = sys.modules.get("kiro_crew.secrets.backend")
        if backend is not None:
            backend.reset_registered_for_tests()
        routes = sys.modules.get("kiro_crew.dashboard.handlers.secret_backends")
        if routes is not None:
            routes.reset_for_tests()

    forget()
    yield
    forget()
