"""Per-test resets and pins of process-global ``kiro_crew.acp`` state.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys
import threading
import weakref

from conftest_guards import per_test_guard

#: The modules that hold the native skill projections and run their ends.
_NATIVE_PROJECTION = "kiro_crew.acp.skill_projection_parts.native_projection"
_ALIAS_RECLAIM = "kiro_crew.acp.skill_projection_parts.alias_reclaim"
#: The name of the threads a projection end prunes on.
_PRUNE_THREAD = "kirocrew-skill-view-prune"


@per_test_guard
def _reset_mcp_reinject_load_timed_out():
    """Start each test with no session recorded as having timed out its MCP re-inject load.

    ``session_provider_mcp_reinject._LOAD_TIMED_OUT_SIDS`` makes the next start of a
    recorded id skip its native load. Tests reuse session ids, so an id one test left
    would make an unrelated test's resume start fresh.
    """

    def clear():
        module = sys.modules.get("kiro_crew.acp.session_provider_mcp_reinject")
        timed_out = getattr(module, "_LOAD_TIMED_OUT_SIDS", None)
        if timed_out is not None:
            timed_out.clear()

    clear()
    try:
        yield
    finally:
        clear()


@per_test_guard
def _reset_kas_agent_config_error_reports():
    """No agent config error reported yet: ``kas_agent_config_error.report`` warns
    once per report and once at its cap, so leftover state silences the next WARNING."""

    def clear():
        module = sys.modules.get("kiro_crew.acp.kas_agent_config_error")
        if module is not None:
            module._reported.clear()
            module._cap_warned = False

    clear()
    try:
        yield
    finally:
        clear()


@per_test_guard
def _isolate_kas_model_catalog_recording():
    """Start each test with no recorded KAS catalog and no recorded hidden models.

    ``agent_sdk.kas_model_catalog`` keeps the last ``model`` select and the
    account's hidden-model row as module values stamped with a vault identity;
    the bundle-route picker serves whatever they hold. Left set, a test that
    recorded them would mark rows ``hidden_by_account`` in whichever bundle-route
    test runs next on the worker. Only a module already imported can hold them.
    """

    def clear():
        module = sys.modules.get("kiro_crew.agent_sdk.kas_model_catalog")
        if module is not None:
            module._recorded = None
            module._recorded_identity = ""
            module._recorded_hidden = None
            module._recorded_hidden_identity = ""
            module._hidden_models_changed = None
            module._recorded_hidden_seq = 0
            module._hidden_models_seq = 0

    clear()
    try:
        yield
    finally:
        clear()


@per_test_guard
def _isolate_advertised_models_listener():
    """Start each test with no ``model_registry`` advertised-models listener.

    ``start_dashboard`` binds one to its own dashboard state's ``models_changed``
    broadcast. Left set, a later test's model capture on the same worker would call
    a dashboard that test never started. Only a module already imported holds it.
    """

    def clear():
        module = sys.modules.get("kiro_crew.model_registry")
        if module is not None:
            module._advertised_models_changed = None

    clear()
    try:
        yield
    finally:
        clear()


@per_test_guard
def _reset_verdict_log():
    """No projection or autoApprove verdict said yet: ``kiro_crew.verdict_log`` says
    each one at INFO once per process, so leftover state turns the next test's INFO
    line into a DEBUG one."""

    def clear():
        module = sys.modules.get("kiro_crew.verdict_log")
        if module is not None:
            module._said.clear()

    clear()
    try:
        yield
    finally:
        clear()


@per_test_guard
def _reset_kas_secret_storage_unknown_kind_warnings():
    """No unknown engine key kind warned about yet: ``kas_secret_storage`` warns once
    per kind per process, so leftover state silences the next test's WARNING."""

    def clear():
        module = sys.modules.get("kiro_crew.acp.kas_secret_storage")
        if module is not None:
            module._WARNED_UNKNOWN_KINDS.clear()

    clear()
    try:
        yield
    finally:
        clear()


@per_test_guard
def _forget_shared_mcp_clients():
    """No client registration of an earlier test is shared:
    ``kas_secret_storage._SHARED_CLIENTS`` is served to every later engine of the
    process, so one left behind answers a read that should find none."""

    def clear():
        module = sys.modules.get("kiro_crew.acp.kas_secret_storage")
        getattr(module, "_SHARED_CLIENTS", {}).clear()

    clear()
    try:
        yield
    finally:
        clear()


@per_test_guard
def _reset_kas_skill_facts():
    """No skill file's facts kept yet: ``kas_skill_scope._skill_facts`` keeps them
    across session starts by path, so a test's files must not answer a later test's."""

    def clear():
        module = sys.modules.get("kiro_crew.acp.kas_skill_scope")
        if module is not None:
            module._SKILL_FACTS.clear()

    clear()
    try:
        yield
    finally:
        clear()


_ACP = "kiro_crew.acp."

#: Module -> the dicts production code only fills in place (other modules import them by name,
#: so they are emptied, never rebound). Each is keyed by a path, a backend, a view name or a
#: session id.
_CLEARED_IN_PLACE: dict[str, tuple[str, ...]] = {
    _ACP + "client_transport": ("_SAID_OMITTED",),
    _ACP + "harness.claude": ("_STDIN_SETTINGS_REFUSED",),
    _ACP + "harness.pi": ("_pi_gate_launcher_cache", "_HELD_MCP_HANDOFFS"),
    _ACP + "launch": ("_self_served_bin_caches",),
    _ACP + "skill_projection_parts.side_files": ("_LAST_PER_SPAWN_PRUNE",),
    _ACP + "skill_projection_parts.view_ownership": ("_PROVED_CURRENT",),
    _ACP + "skill_projection_parts.view_sources": ("_VIEW_SOURCES",),
}

#: Module -> the single values production code rebinds to what it just resolved or noted.
_CLEARED_TO_NONE: dict[str, tuple[str, ...]] = {
    _ACP + "harness.antigravity": ("_cache",),
    _ACP + "harness.kas": ("_DRIFT_WARNED_VERSION",),
    _ACP + "kas_extract_repair": ("_BLOCKED",),
    _ACP + "runtime_process_tree": ("_CHILDREN_INTERFACE", "_ps_table_cache"),
}


@per_test_guard
def _forget_acp_plain_caches():
    """Start and end each test with these ACP memos empty.

    Each is a resolved path, a once-per-release or once-per-session warning slot, a recorded
    broken extract, a proof of a published view or a name map, keyed by a backend, a
    directory, a view name or a session id that tests reuse under a fresh home, so a value
    one test filled would be answered to the next test on the same xdist worker. Left out
    on purpose: the frame writer thread and its
    stand-down latch (:func:`_stop_frame_recorder_a_test_left` runs the module's own
    ``_reset_for_tests``, which stops and clears them together), the resolution generation
    that fences resolutions still in flight, and the futures a running close awaits
    (:func:`_drop_abandoned_load_barriers_of_closed_loops`).
    Cleared without each module's lock, since a test may hold a replacement lock that refuses
    entry when this guard tears down. Read from ``sys.modules`` so a test that never imports a
    module pays nothing.
    """

    def clear():
        for name, attrs in _CLEARED_IN_PLACE.items():
            module = sys.modules.get(name)
            for attr in attrs if module is not None else ():
                cache = getattr(module, attr)
                # A test may stand a non-mapping in (a fail-safe case); only a dict is emptied.
                if isinstance(cache, dict):
                    cache.clear()
        for name, attrs in _CLEARED_TO_NONE.items():
            module = sys.modules.get(name)
            for attr in attrs if module is not None else ():
                setattr(module, attr, None)

    clear()
    try:
        yield
    finally:
        clear()


@per_test_guard
def _isolate_kas_approve_for_me():
    """Drop the approve-for-me owner check and engine answer a test left behind.

    A gateway boot registers an owner check bound to its own ``DashboardState``
    and may cache the engine's answer; both are process state. Only a module
    already imported can hold them, so a run that never imports it pays nothing.
    """
    module = sys.modules.get("kiro_crew.acp.kas_approve_for_me")
    if module is not None:
        module.reset_owner_check()
    yield
    module = sys.modules.get("kiro_crew.acp.kas_approve_for_me")
    if module is not None:
        module.reset_owner_check()


@per_test_guard
def _reset_kas_parent_notes():
    """Start each test with no noted sub-agent run parents.

    Every manager run notes the session that started it, keyed by run key. Tests
    reuse run keys, so a parent one test noted would join the next test's run and
    hold it to an unrelated agent's denies. The directory noted for a parent goes
    with it: it would anchor the next test's limits in a folder of this one.
    """

    def clear():
        module = sys.modules.get("kiro_crew.acp.kas_parent_limits")
        if module is not None:
            module._NOTED.clear()
            module._NOTED_DIRS.clear()
            module._INCOMPLETE.clear()

    clear()
    try:
        yield
    finally:
        clear()


@per_test_guard
def _kas_projection_relays_no_runner_auth_env(_floor_monkeypatch):
    """Project KAS agents without the runner's own ssh-agent socket or Kerberos cache.

    The projection hands every stdio server the gateway's ``SSH_AUTH_SOCK`` and
    ``KRB5CCNAME`` through Crew's launcher (``kas_env_launch.inherited_auth_env``).
    Read from the host, that would route a projected server through the launcher
    on any runner with an ssh-agent or a ``/tmp/krb5cc_<uid>`` file, and leave it
    bare everywhere else. The tests of the relay put the real one back with
    ``monkeypatch``.
    """
    from kiro_crew.acp import kas_env_launch

    _floor_monkeypatch.setattr(kas_env_launch, "inherited_auth_env", lambda _forward: {})


@per_test_guard
def _end_skill_projections_a_test_left():
    """End every native skill projection the test prepared and left running.

    A test that starts a spawn on its own (``AcpClient._spawn``, ``AcpRuntime.spawn``, a
    stand-in client whose ``shutdown`` is a mock) skips the cleanup that ends the
    projection the spawn prepared. Left to its lease finalizer, that projection ends
    whenever a later collection frees it, on the reaper or a prune thread, during some
    later test, and the prune's sensitive-path check reads that test's ``config.json``.
    Ended here, the work finishes inside the test that started it, while its data home
    is still pinned. A projection registered before the test, such as a wider-scoped
    fixture's, is left alone. Only a module already imported can hold one. This
    teardown runs after the test's ``tmp_path`` is torn down, so a test whose
    projection lives under ``tmp_path`` ends it before then, as the projection suites
    do through ``native_skill_projection_helpers``.

    The teardown fails the test when a projection it prepared is still running after
    the ends: something the test left going prepared it while they ran. It runs while
    the test's own patches still hold, so the wait helpers are bound before the
    ``yield``: an import here would build a second copy of a module the test evicted.
    """
    from kiro_crew.testing.wait import default_timeout, wait_until

    before = _skill_projections_now()
    queue_at_setup = _collected_ends_queue()
    yield
    _end_skill_projections_since(before, queue_at_setup, default_timeout, wait_until)


def _collected_ends_queue():
    """The queue the reaper drains, read before the test can swap in one of its own."""
    reclaim = sys.modules.get(_ALIAS_RECLAIM)
    return None if reclaim is None else reclaim._COLLECTED_ENDS


def _skill_projections_now() -> dict[int, weakref.ref]:
    """The projections registered right now, by identity, held only weakly."""
    module = sys.modules.get(_NATIVE_PROJECTION)
    if module is None:
        return {}
    with module._ACTIVE_PROJECTIONS_LOCK:
        return {key: weakref.ref(each) for key, each in module._ACTIVE_PROJECTIONS.items()}


def _registered_since(module, before: dict[int, weakref.ref]) -> list:
    """The projections registered now that were not registered in *before*."""
    with module._ACTIVE_PROJECTIONS_LOCK:
        live = list(module._ACTIVE_PROJECTIONS.items())
    return [each for key, each in live if key not in before or before[key]() is not each]


def _end_skill_projections_since(
    before: dict[int, weakref.ref], queue_at_setup, default_timeout, wait_until
) -> None:
    """Release every projection registered since *before*, then wait for each end under way."""
    module = sys.modules.get(_NATIVE_PROJECTION)
    if module is None:
        return
    for each in _registered_since(module, before):
        # Off the event loop, so the end runs here, not on a thread of its own. Its
        # prune can still fall to a pass already running for the same home, which
        # the wait below covers.
        each.release()
    _wait_for_projection_ends(queue_at_setup, default_timeout, wait_until)
    left = _registered_since(module, before)
    if left:
        raise AssertionError(
            f"{len(left)} native skill projection(s) were prepared while this test's "
            "teardown ended the ones it left; work the test started is still preparing them"
        )


def _wait_for_projection_ends(queue_at_setup, default_timeout, wait_until) -> None:
    """Wait for the ends a finalizer queued for the reaper, then for the prunes they owe.

    The reaper runs queued ends in order, so a marker queued behind them is reached only
    once they are done. A test that swapped in a queue of its own still has it in place
    here, since its monkeypatch is undone after this teardown, and the reaper still waits
    on the queue it read before. A marker on the test's queue would never be reached, and
    one on the earlier queue would wake the reaper into the test's queue for the rest of
    the run, so the reaper is waited for only on the queue the test started with, or on
    the one the module holds when the test was the first to import it.

    An end on the event loop prunes on a thread of its own, and an end that arrives while
    another end's prune runs leaves its pass to a follow-up thread that prune starts, so
    the wait lasts until no prune thread is alive and no end prune is running or asked for.
    It starts only when one is: a test that fakes a running loop or the wait helpers'
    clock still has the fake in place here, and ``wait_until`` refuses to block under a
    running loop.
    """
    reclaim = sys.modules.get(_ALIAS_RECLAIM)
    if reclaim is None:
        return
    queue = reclaim._COLLECTED_ENDS
    reaper = reclaim._REAPER
    unswapped = queue_at_setup is None or queue_at_setup is queue
    if unswapped and reaper is not None and reaper.is_alive():
        reached = threading.Event()
        queue.put(reached.set)
        if not reached.wait(default_timeout()):
            raise AssertionError("the skill projection reaper did not reach this test's ends")

    def prunes_left() -> list[str]:
        with reclaim._END_PRUNE_GUARD:
            owed = [*reclaim._END_PRUNE_RUNNING, *reclaim._END_PRUNE_REQUESTED]
        alive = [t.name for t in threading.enumerate() if t.name == _PRUNE_THREAD and t.is_alive()]
        return [*map(repr, owed), *alive]

    if not prunes_left():
        return
    wait_until(
        lambda: not prunes_left(),
        describe=lambda: f"skill projection prunes still running after the test: {prunes_left()}",
    )


@per_test_guard
def _reset_user_rate_limit_pause():
    """No per-user rate-limit frame recorded yet: ``user_rate_limit_errors`` keeps the
    last one's time, and a test that raised one would pause the background titles,
    tips and suggestions of the tests after it on the worker."""

    def clear():
        module = sys.modules.get("kiro_crew.acp.user_rate_limit_errors")
        if module is not None:
            module._last_user_rate_limit_at = None

    clear()
    try:
        yield
    finally:
        clear()


@per_test_guard
def _reset_usage_limit_pause():
    """No usage-limit hold, notice, windows or refresh request: ``usage_limit_pause``
    keeps them for the process, and a test that met a Kiro limit would hold the
    background passes, mute the cron bell, or lend its windows' reset to the tests
    after it on the worker. ``reset_state`` clears ``_hold_until``, ``_noticed_reset``,
    ``_windows``, ``_refresh_requested``, ``_limit_met_at``,
    ``_account``, ``_hold_account``, ``_spent_until``, ``_usage_hold_until``,
    ``_wake_owed_until`` and ``_refresher``."""

    def clear():
        module = sys.modules.get("kiro_crew.usage_limit_pause")
        if module is not None:
            module.reset_state()

    clear()
    try:
        yield
    finally:
        clear()


@per_test_guard
def _stop_frame_recorder_a_test_left():
    """Start and end each test with no frame writer, no stand-down latched and no skip noted.

    ``acp._frame_record`` keeps its writer thread (``_writer``), a stand-down reason the
    notifier has not logged yet (``_pending_stand_down``) and the skip-warning pacing
    (``_skipped_frames``, ``_skip_last_error``, ``_skip_warned_at``) for the process. A
    ``_skip_warned_at`` one test left would hold back the next test's skip warning for 60 s,
    and a pending stand-down would be logged into it. The module's own ``_reset_for_tests``
    stops the writer and clears all of them together; it is called only when something is
    set, so a test that never records frames pays nothing. A writer thread that will not
    stop raises here, at the test that left it.
    """

    def clear():
        module = sys.modules.get("kiro_crew.acp._frame_record")
        if module is None:
            return
        if (
            module._writer is not None
            or module._stood_down
            or module._pending_stand_down is not None
            or module._skipped_frames
            or module._skip_last_error is not None
            or module._skip_warned_at is not None
        ):
            module._reset_for_tests()

    clear()
    try:
        yield
    finally:
        clear()


@per_test_guard
def _drop_abandoned_load_barriers_of_closed_loops():
    """End each test with no abandoned-load barrier bound to an event loop that has closed.

    ``acp.runtime_session_load._PENDING_ABANDONED_CLOSES`` holds, by ``(id(runtime),
    session id)``, a future a later load of the same id awaits. Its close normally removes
    it. One whose loop closed first can never resolve, and a later test whose runtime gets
    the same ``id()`` (a freed object's address is reused) and loads a session of the same
    fixture id would wait on it forever. Only those are dropped: a barrier on a live loop
    still fences a close in flight.
    """

    def drop():
        module = sys.modules.get("kiro_crew.acp.runtime_session_load")
        if module is None:
            return
        barriers = module._PENDING_ABANDONED_CLOSES
        for key, barrier in list(barriers.items()):
            if barrier.get_loop().is_closed():
                barriers.pop(key, None)

    drop()
    try:
        yield
    finally:
        drop()


@per_test_guard
def _reset_seed_provenance():
    """No claude settings seed recorded, owned or shared yet: ``seed_provenance`` keeps
    ``_RECORDS``, ``_LIVE`` and ``_SHARERS`` for the process, so a seed one test's session
    left behind would make a later test's seed on the worker read as not Crew's, and the
    later test would pass or fail by which worker ran it. Cleared without ``_LOCK``, as
    the module's own ``release_local`` and ``unshare_local`` do: a test may still hold a
    replacement lock that refuses entry when this guard tears down."""

    def clear():
        module = sys.modules.get("kiro_crew.acp.seed_provenance")
        if module is not None:
            module._RECORDS.clear()
            module._LIVE.clear()
            module._SHARERS.clear()

    clear()
    try:
        yield
    finally:
        clear()


@per_test_guard
def _reset_live_requested_auto_clients():
    """No requested-auto client watched yet: ``client_claude_mode`` keeps them in a weak
    registry that a trust-denying ceiling reads, so a client one test left uncollected
    must not be stopped or recorded by a later test's policy install."""

    def clear():
        module = sys.modules.get("kiro_crew.acp.client_claude_mode")
        if module is not None:
            module._live_requested_auto_clients.clear()

    clear()
    try:
        yield
    finally:
        clear()


@per_test_guard
def _reset_worker_tools_records():
    """Start each test with no conductor-created stamp and no worker-tools mount record.

    ``worker_tools`` keys both by session; tests reuse slot keys, so a stamp or a
    mount one test left would select or narrow a later test's unrelated session.
    """

    def clear():
        module = sys.modules.get("kiro_crew.worker_tools")
        if module is not None:
            module._stamps.clear()
            module._mounts.clear()

    clear()
    try:
        yield
    finally:
        clear()


@per_test_guard
def _no_request_limit_gate():
    """Start and end each test with no Kiro request limit gate installed.

    A test that boots a gateway in-process installs one (``acp.request_limit_gate``),
    a module global. Left behind, every later Kiro prompt on that xdist worker would
    pass through it and read the live config on each admission.
    """

    def clear():
        module = sys.modules.get("kiro_crew.acp.request_limit_gate")
        if module is not None:
            module._gate = None
            module._config_cache.clear()

    clear()
    try:
        yield
    finally:
        clear()


@per_test_guard
def _reset_given_up_engines():
    """No test waits for the engine ends an earlier one left under way, on a closed loop."""

    def clear() -> None:
        hung_start = sys.modules.get("kiro_crew.acp.kas_hung_start")
        getattr(hung_start, "_ENDING", {}).clear()

    clear()
    yield
    clear()


@per_test_guard
def _reset_last_seen_costs():
    """Start each test with no session's last cost reading remembered.

    ``cost_last_seen`` seeds a restored session's baseline from the last reading this
    process saw for its id, and counts the readings its cap dropped. Tests reuse session ids, so a reading one test left would
    make an unrelated test's restore bill a delta instead of adopting its first reading.
    """

    def clear():
        module = sys.modules.get("kiro_crew.acp.cost_last_seen")
        seen = getattr(module, "_last_cumulative", None)
        if seen is not None:
            seen.clear()
            module._evicted = 0

    clear()
    try:
        yield
    finally:
        clear()
