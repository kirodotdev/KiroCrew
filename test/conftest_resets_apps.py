"""Per-test resets of process-global ``kiro_crew.apps`` state.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import os
import sys

from conftest_guards import per_test_guard


@per_test_guard
def _reset_app_event_runs():
    """A test must not inherit hook tasks or worker futures from another loop."""

    def clear():
        module = sys.modules.get("kiro_crew.apps.lifecycle")
        if module is not None:
            module._EVENT_RUNS.clear()

    clear()
    try:
        yield
    finally:
        clear()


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
def _forget_frame_script_hashes():
    """Give every test no published app-frame script hashes.

    ``frame_script_hashes._published`` holds the hashes the last refresh found under
    that test's data home; left set, the next test on the worker would read hashes
    for apps it never installed from ``frame_script_src_extra()``. Cleared before
    and after, so a test that never imported the module pays one dict lookup.
    """
    hashes = sys.modules.get("kiro_crew.apps.frame_script_hashes")
    if hashes is not None:
        hashes._published = ""
    yield
    hashes = sys.modules.get("kiro_crew.apps.frame_script_hashes")
    if hashes is not None:
        hashes._published = ""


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


@per_test_guard
def _reopen_sign_in_renewals():
    """Give every test a gateway that admits sign-in renewals.

    ``connections.renewal_tasks`` stops admitting them when a restart or an exit drains,
    and a test that drives either ends no process: left closed, every later renewal and
    Disconnect on the worker would be refused. Cleared before and after, so a test that
    never imported the module pays one dict lookup.
    """
    renewals = sys.modules.get("kiro_crew.connections.renewal_tasks")
    if renewals is not None:
        renewals._closed_by.clear()
    yield
    renewals = sys.modules.get("kiro_crew.connections.renewal_tasks")
    if renewals is not None:
        renewals._closed_by.clear()


@per_test_guard
def _forget_app_start():
    """Give every test a process that is starting no apps and has paused no boot group.

    ``boot_start._current`` keeps the apps the last gateway start in this process armed,
    and ``cautious_boot`` when its last group's pause ends (``_window_ends``) and that its
    start is over (``_battery_started``). Left set, a later test on the same worker that
    asks for an app of the same name would wait for a start whose event loop is gone, a
    paused group would wait out another test's window, or a staggered start would read as
    over. ``starting_servers`` holds session starts for that same start, so it is
    released too. ``tracking._launches`` names the spawns with a child no record names
    yet: a spawn a test left behind on a thread would make a later shutdown sweep wait
    for it. ``teardown._UNTOLD_CLOSES`` names the tabs an app is told of once it starts, each
    with an event loop that is gone, and ``teardown._telling`` the tasks that tell it.
    Cleared before and after, so a test that never imported these modules pays four dict
    lookups.
    """

    def clear() -> None:
        start = sys.modules.get("kiro_crew.apps.boot_start")
        if start is not None:
            start._current = None
            start.starting_servers.release()
        cautious = sys.modules.get("kiro_crew.dashboard.cautious_boot")
        if cautious is not None:
            cautious._window_ends = 0.0
            cautious._battery_started = False
        tracking = sys.modules.get("kiro_crew.apps.backend_runtime.tracking")
        if tracking is not None:
            tracking._launches.clear()
        teardown = sys.modules.get("kiro_crew.apps.teardown")
        if teardown is not None:
            teardown._UNTOLD_CLOSES.clear()
            teardown._telling.clear()

    clear()
    yield
    clear()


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
def _forget_agent_copy_notifier(_floor_monkeypatch):
    """Give every test an ``apps.agent_copies`` with no owner notifier and no notice waiting.

    The notifier a dashboard start sets holds that test's event loop, so a later test on
    the worker that puts a copy aside would notify through a closed one. ``_untold`` keeps
    the notices from before a notifier is set, so a later test that sets one would be told
    an earlier test's. The notices are cleared before and after; a test that never imported
    the module pays two dict lookups.
    """
    copies = sys.modules.get("kiro_crew.apps.agent_copies")
    if copies is not None:
        _floor_monkeypatch.setattr(copies, "_tell_owner", None)
        copies._untold.clear()
    yield
    copies = sys.modules.get("kiro_crew.apps.agent_copies")
    if copies is not None:
        copies._untold.clear()


@per_test_guard
def _forget_parsed_app_declarations(_floor_monkeypatch):
    """Give every test an app declaration engine with no manifest of its own on record.

    ``credential_masks._cache`` keeps each ``credentialMasks`` and ``agentReadOnlyDirs``
    declaration it parsed, keyed on the manifest's path and kept while the file's
    ``(dev, ino, size, mtime_ns)`` matches. Tests reuse temporary paths, so a later
    test's manifest of the same size written in the same clock tick would answer with
    an earlier test's entries, and the write gate and the backend SDK's write-tier read
    would fence the wrong rows. So each test gets a fresh dict, and the worker's is put
    back after it. A test that never imported the module pays one dict lookup.

    The fresh dict keeps the shipped built-ins' entries: the ``security`` import parses
    those manifests once and a gateway keeps them for its life. An empty dict would make
    each test's first path check parse them again, through any ``Path.read_text`` the
    test patched. A kept entry still answers only while its file's identity matches.
    """
    masks = sys.modules.get("kiro_crew.apps.credential_masks")
    if masks is None:
        return
    shipped = os.path.join(str(masks._builtins_root()), "")
    with masks._lock:
        kept = {key: hit for key, hit in masks._cache.items() if key[1].startswith(shipped)}
    _floor_monkeypatch.setattr(masks, "_cache", kept)


@per_test_guard
def _forget_crew_api_stops_in_memory():
    """Give every test no installed-grant stop or App record write held in memory.

    ``local_authorization._WORKING`` (the grants that work in each record's last read or
    write, and those a write in progress stops), its ``_RENEWED``, what each grant gives
    (``local_authorization_given.GIVEN``), the owner's revokes that
    are not stored yet (``local_authorization_revoke_asked``) with what still runs for one
    (``_marking``, ``_STILL_STOPPING``), and ``crew_api_grant._RECORD_WRITES`` and
    ``_RECORD_WRITERS`` (each App's record writes, and the writers holding its lock now)
    live at module level and are read by an
    unattended call's last check (``crew_api_unattended``). Left set, a later test on the
    same worker would see another test's stops. Cleared before and after; a test that never
    imported these modules pays a few dict lookups.
    """

    def clear() -> None:
        for name, attr in (
            ("kiro_crew.dashboard.local_authorization", "_WORKING"),
            ("kiro_crew.dashboard.local_authorization", "_RENEWED"),
            ("kiro_crew.dashboard.local_authorization_given", "GIVEN"),
            ("kiro_crew.dashboard.local_authorization_revoke_asked", "_ASKED"),
            ("kiro_crew.dashboard.local_authorization_revoke_asked", "_UNSETTLED"),
            ("kiro_crew.dashboard.local_authorization_streams", "_marking"),
            ("kiro_crew.dashboard.crew_api_grant_requests", "_STILL_STOPPING"),
            ("kiro_crew.apps.crew_api_grant", "_RECORD_WRITES"),
            ("kiro_crew.apps.crew_api_grant", "_RECORD_WRITERS"),
        ):
            module = sys.modules.get(name)
            if module is not None:
                getattr(module, attr).clear()

    clear()
    yield
    clear()


@per_test_guard
def _forget_hook_reconciler_stop():
    """Give every test an app hook reconciler that no gateway stop has ended.

    ``hook_reconcile._stopping`` stays set after a gateway stop until the next start, so
    that no app's hooks load once the stop has begun. Left set, a later test on the same
    worker that reconciles an app without starting a gateway would never see its hooks
    load. Cleared before and after, so a test that never imported the module pays one dict
    lookup.
    """
    reconciler = sys.modules.get("kiro_crew.apps.hook_reconcile")
    if reconciler is not None:
        reconciler._stopping = False
    yield
    reconciler = sys.modules.get("kiro_crew.apps.hook_reconcile")
    if reconciler is not None:
        reconciler._stopping = False


@per_test_guard
def _forget_open_tree_swap_trees():
    """Give every test no staging tree an open update swap made.

    ``manager_records._tree_swap_trees`` holds the trees of each open swap, and the app
    seal trusts their ``app.json``. A test that left a swap open would hand its tmp paths
    to a later test on the same worker. Cleared before and after.
    """
    records = sys.modules.get("kiro_crew.apps.manager_records")
    if records is not None:
        records._tree_swap_trees.clear()
    yield
    records = sys.modules.get("kiro_crew.apps.manager_records")
    if records is not None:
        records._tree_swap_trees.clear()
