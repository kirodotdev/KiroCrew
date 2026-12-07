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
def _forget_host_exec_grant_cards():
    """Give every test no open host-exec grant card and no owner's no remembered.

    ``host_exec_grant_card`` keeps each app's one open card task in ``_pending`` and the
    apps whose owner said no in ``_declined`` for the gateway's life; left set, the next
    test on the worker would find its card already open, or no card raised at all.
    Cleared before and after, an unfinished task cancelled, so a test that never
    imported the module pays one dict lookup.
    """
    card = sys.modules.get("kiro_crew.apps.host_exec_grant_card")
    if card is not None:
        card.reset()
    yield
    card = sys.modules.get("kiro_crew.apps.host_exec_grant_card")
    if card is not None:
        card.reset()


@per_test_guard
def _forget_app_release_notes_parses():
    """Give every test an empty release-notes parse cache.

    ``apps.release_notes_read._cache`` keeps each app's last parse keyed by app name,
    so an entry left by one test's app would answer a later test whose app of that
    name has a different file with the same stat signature.
    """

    def clear() -> None:
        reader = sys.modules.get("kiro_crew.apps.release_notes_read")
        if reader is not None:
            with reader._cache_lock:
                reader._cache.clear()

    clear()
    yield
    clear()
