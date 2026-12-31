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

    ``crew_api_instance_events._gateways`` holds one ``InstanceLog`` per data home,
    with its open markers, file ends, closed flag and the loop its waits belong to.
    Tests that share a data home would otherwise share it, so a test that closed it
    would end a later test's streams at once.
    """

    def clear():
        module = sys.modules.get("kiro_crew.dashboard.crew_api_instance_events")
        if module is not None:
            with module._gateway_lock:
                module._gateways.clear()

    clear()
    try:
        yield
    finally:
        clear()


@per_test_guard
def _forget_token_state_stores():
    """Start and end every test with no refresh-token or revoked-nonce store built.

    ``refresh_tokens._state_singleton`` and ``token_auth_tokens._revoked_store_singleton``
    are built at first use on ``config_dir()``, so without this every later test on the
    worker would read and write the token state of the test that built them.
    """

    def clear():
        refresh = sys.modules.get("kiro_crew.dashboard.refresh_tokens")
        if refresh is not None:
            refresh._state_singleton = None
        tokens = sys.modules.get("kiro_crew.dashboard.token_auth_tokens")
        if tokens is not None:
            tokens._revoked_store_singleton = None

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


@per_test_guard
def _reset_serve_owner_connections():
    """Start each test with no connection remembered as reached over serve's HTTP handler.

    The verdict is keyed by the connection and comes from a daemon read a test mocks.
    """

    def clear():
        module = sys.modules.get("kiro_crew.dashboard.tailnet_serve_owner")
        if module is not None:
            module._connections.clear()

    clear()
    try:
        yield
    finally:
        clear()
