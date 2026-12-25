"""Per-test reset of ``platform_compat_trust``'s cached desktop session.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import math
import sys

from conftest_guards import per_test_guard


@per_test_guard
def _no_desktop_session(_floor_monkeypatch):
    """Start each test with the user's systemd manager naming no desktop session.

    Browser discovery asks it whenever the environment names no display, so a test
    host's own login would decide which browser a test sees. Nothing spawns
    ``systemctl``; a test of the lookup sets ``_desktop_session_cache`` to ``None``
    itself. Rebound only when the module is already imported.
    """
    trust = sys.modules.get("kiro_crew.platform_compat_trust")
    if trust is not None:
        _floor_monkeypatch.setattr(trust, "_user_manager_environment", lambda: None)
        _floor_monkeypatch.setattr(trust, "_desktop_session_cache", (math.inf, {}))
    yield
