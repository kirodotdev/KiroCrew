"""Per-test resets of what the gateway keeps about a chat across its hibernation.

Part of ``test/conftest.py``, which binds the fixtures so pytest runs it for every test.
Plain module, never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _forget_hibernation_marks():
    """Drop the sessions a test's idle sweep hibernated (``session_hibernate._left_early``).

    A mark left by one test would put the "tools restarted" line into the first prompt a
    later test builds under the same key. Not imported here: off, nothing loads it.
    """
    yield
    hibernate = sys.modules.get("kiro_crew.session_hibernate")
    if hibernate is not None:
        hibernate._left_early.clear()


@per_test_guard
def _forget_handed_back_chats():
    """Drop the chats a test handed back to the engine (``http_rule._HANDED_BACK``).

    One left by a test would keep a later test's chat under the same key off the HTTP
    front. Not imported here: off, nothing loads it.
    """
    yield
    http_rule = sys.modules.get("kiro_crew.mcp_gateway.http_rule")
    if http_rule is not None:
        http_rule._HANDED_BACK.clear()
