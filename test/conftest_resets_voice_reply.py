"""Per-test reset of the voice inventory in ``kiro_crew.voice_reply``.

Part of ``test/conftest.py``, which imports and re-binds this name so pytest registers
the fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _forget_system_voices():
    """Start and end each test with no host voices known: a test lists made-up ones."""

    def clear() -> None:
        voice_reply = sys.modules.get("kiro_crew.voice_reply")
        if voice_reply is not None:
            voice_reply._system_voices_cache = None
            voice_reply._system_voices_failed_at = None
            voice_reply._system_language = ""

    clear()
    yield
    clear()
