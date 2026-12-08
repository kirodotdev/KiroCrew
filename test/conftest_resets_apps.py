"""Per-test resets of process-global ``kiro_crew.apps`` state.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _forget_app_auto_update_state():
    """Give every test an app update loop with no stop, hold, applying app or outcome.

    ``apps.auto_update`` keeps the stop request gateway shutdown sets, the
    restart hold count, the apps mid-apply and ``_RECORDED``, the outcomes this
    process recorded, at module level. A test that ends a gateway or drives an update
    leaves them set, and a later test on the same worker would then have every
    update put off, or read ledger entries from an earlier data home. Cleared
    before and after, so a test that never imported the module pays one dict
    lookup.
    """
    updater = sys.modules.get("kiro_crew.apps.auto_update")
    if updater is not None:
        updater.reset_for_tests()
    yield
    updater = sys.modules.get("kiro_crew.apps.auto_update")
    if updater is not None:
        updater.reset_for_tests()


@per_test_guard
def _forget_hook_load_backoff():
    """Give every test an app hook reconciler with no failed load on record.

    ``hook_load_backoff._backoffs`` holds each app's failed hook loads, the time
    its next retry is due and the last error it logged in full. A test that fails
    a load leaves its app there, so a later test on the same worker with that app
    name would see its load put off, or its first traceback logged as a repeat.
    Cleared before and after, so a test that never imported the module pays one
    dict lookup.
    """
    backoff = sys.modules.get("kiro_crew.apps.hook_load_backoff")
    if backoff is not None:
        backoff.forget_all()
    yield
    backoff = sys.modules.get("kiro_crew.apps.hook_load_backoff")
    if backoff is not None:
        backoff.forget_all()


@per_test_guard
def _forget_connection_call_state():
    """Give every test a Connection call path with no cached tool list or call in flight.

    ``apps.connection_calls`` keeps each Connection's tool list in ``_tools_cache``
    and each app's running calls in ``_in_flight``. A test that leaves either set
    would hand a later test on the same worker another server's tools, or refuse
    its calls as too many. Cleared before and after, so a test that never imported
    the module pays one dict lookup.
    """
    calls = sys.modules.get("kiro_crew.apps.connection_calls")
    if calls is not None:
        calls._tools_cache.clear()
        calls._in_flight.clear()
    yield
    calls = sys.modules.get("kiro_crew.apps.connection_calls")
    if calls is not None:
        calls._tools_cache.clear()
        calls._in_flight.clear()
