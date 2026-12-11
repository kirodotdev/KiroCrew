"""Per-test resets of process-global required-harness state.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _reset_required_harness_session_picks():
    """Start each test with no required pick marked on any session key.

    ``required_harness`` keeps the required pick of every live session in
    ``_SESSION_PICKS``, process-wide, until the provider that holds it shuts down. A
    test that starts a required session and never shuts its provider down would leave
    the mark, and the next test reusing the session key would run the required checks
    on a session that asked for none.
    """

    def clear():
        module = sys.modules.get("kiro_crew.required_harness")
        if module is not None:
            module._SESSION_PICKS.clear()

    clear()
    try:
        yield
    finally:
        clear()
