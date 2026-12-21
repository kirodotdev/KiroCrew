"""Per-test reset of the running bot messaging ``kiro_crew.channel_host.bot_messaging`` names.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _forget_running_bot_messaging():
    """Start and end each test with no running bot messaging.

    ``bot_messaging._RUNNING`` is the gateway's live bot messaging, which the Crew API's
    ``/v1/crew/bot-messaging`` routes read, and ``_NOT_STARTED`` why a start left it
    off; one test's must not answer the next one's routes.
    """

    def clear():
        module = sys.modules.get("kiro_crew.channel_host.bot_messaging")
        if module is not None:
            module._RUNNING = None
            module._NOT_STARTED = None

    clear()
    try:
        yield
    finally:
        clear()
