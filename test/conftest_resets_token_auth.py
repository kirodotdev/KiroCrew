"""Per-test resets of process-global ``kiro_crew.dashboard.token_auth`` family state.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys
from collections import Counter

from conftest_guards import per_test_guard


@per_test_guard
def _fresh_would_refuse_session_key_log(_floor_monkeypatch):
    """Start every test with no would-refuse line throttled and nothing counted.

    Any internal-secret request over TCP in a middleware test can fill
    ``token_auth_callers``' throttle map and counter, which would silence the line
    or shift the count for a later test on the same worker.
    """
    from kiro_crew.dashboard import token_auth_callers

    _floor_monkeypatch.setattr(token_auth_callers, "_would_refuse_log_last", {})
    _floor_monkeypatch.setattr(token_auth_callers, "_WOULD_REFUSE_COUNTS", Counter())


@per_test_guard
def _reset_crew_api_grant_sessions():
    """Forget the local grant's bound and held session keys around every test."""

    def clear():
        module = sys.modules.get("kiro_crew.dashboard.crew_api_grant_engine")
        if module is not None:
            with module._lock:
                module._grant_sessions.clear()
                module._held_sessions.clear()

    clear()
    try:
        yield
    finally:
        clear()


@per_test_guard
def _forget_gateway_instance_log():
    """Start and end every test with no gateway instance-stream log.

    ``crew_api_instance_events._gateway`` holds one ``InstanceLog`` per data home,
    with its open markers, file ends, closed flag and the loop its waits belong to.
    Tests that share a data home would otherwise share it, so a test that closed it
    would end a later test's streams at once.
    """

    def clear():
        module = sys.modules.get("kiro_crew.dashboard.crew_api_instance_events")
        if module is not None:
            with module._gateway_lock:
                module._gateway = None

    clear()
    try:
        yield
    finally:
        clear()


@per_test_guard
def _forget_crew_api_chat_places():
    """Start and end every test with no chat list place remembered.

    ``crew_api_chats._served_places`` and ``_teammate_places`` keep where the chat list
    last served each chat id, so one test's ``after`` would otherwise start at a place
    another test served.
    """

    def clear():
        module = sys.modules.get("kiro_crew.dashboard.crew_api_chats")
        if module is not None:
            for held in ("_served_places", "_teammate_places"):
                getattr(module, held, {}).clear()

    clear()
    try:
        yield
    finally:
        clear()
