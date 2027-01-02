"""Per-test resets of process-global MCP discovery and agent-rebuild state, and the
bound that keeps the ``.mcp.json`` walk inside the run's temp tree.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import functools
import os
import sys
from typing import Callable

from conftest_guards import per_test_guard

#: The modules that bind ``claude_mcp_json_folders``: where it is defined, and its caller,
#: which imports it by name.
_MCP_JSON_WALK_MODULES = (
    "kiro_crew.project_mcp_approvals",
    "kiro_crew.agent_sdk.project_mcp_holds",
)


def bounded_walk(walk: Callable[..., list[str]], root: str | os.PathLike[str]):
    """*walk*, keeping the session folder and only the parents inside *root*.

    ``claude_mcp_json_folders`` reads the ``.mcp.json`` of every folder above the session
    folder, as Claude Code does, and leaves out only the home folder. A test points
    ``HOME`` at a temp folder, so on a machine whose temp tree sits under the real home
    the real home's ``.mcp.json`` would join the test's project servers.
    """
    walk = getattr(walk, "__wrapped__", walk)

    @functools.wraps(walk)
    def bounded(folder, *args, **kwargs):
        folders = walk(folder, *args, **kwargs)
        top = os.path.realpath(root)
        prefix = top.rstrip(os.sep) + os.sep
        return folders[:1] + [f for f in folders[1:] if f == top or f.startswith(prefix)]

    return bounded


@per_test_guard
def _reset_handed_mcp_path_dirs():
    """Start each test with no registered MCP dirs handed to gatewayd.

    ``env.adopt_registered_path_dirs`` rebinds a process global that every later
    ``mcp_search_path`` appends, so dirs one test adopted would reach the next.
    """

    def clear():
        module = sys.modules.get("kiro_crew.env")
        if module is not None:
            module._handed_path_dirs = ()

    clear()
    try:
        yield
    finally:
        clear()


@per_test_guard
def _forget_checked_transports():
    """Forget which transport each address answered a status check over."""

    def clear():
        module = sys.modules.get("kiro_crew.mcp_discovery_sse")
        if module is not None:
            module._CHECKED_URLS.clear()

    clear()
    try:
        yield
    finally:
        clear()


@per_test_guard
def _project_mcp_walk_stays_in_basetemp(request, _floor_monkeypatch):
    """Drop each parent folder above pytest's basetemp from the ``.mcp.json`` walk.

    Patched where it is defined, and in its caller when that is already imported; a
    caller imported during a test binds the patched walk, which stays bounded by the
    same basetemp afterwards.
    """
    import kiro_crew.project_mcp_approvals  # noqa: F401 -- light; the definition site

    root = request.getfixturevalue("tmp_path_factory").getbasetemp()
    for name in _MCP_JSON_WALK_MODULES:
        walk = getattr(sys.modules.get(name), "claude_mcp_json_folders", None)
        if walk is not None:
            _floor_monkeypatch.setattr(
                sys.modules[name], "claude_mcp_json_folders", bounded_walk(walk, root)
            )


@per_test_guard
def _reset_mcp_sources_read_snapshot():
    """Start each test with no remembered read of the user's MCP files.

    The rebuild keeps the agents directory it wrote and the digest of every MCP
    file it read, so a session start can tell whether a file changed since. Tests
    use their own homes and files, so a snapshot one test left would make the next
    test's start rebuild, or skip a rebuild, for files it never wrote.
    """

    def clear():
        # The kiro_crew.agent facade composes spec_rebuild's functions onto its own
        # globals, so the rebuild reads and writes the facade's copy; clear both.
        for name in ("kiro_crew.agent_parts.spec_rebuild", "kiro_crew.agent"):
            module = sys.modules.get(name)
            if module is not None and hasattr(module, "_mcp_sources_read"):
                module._mcp_sources_read = None

    clear()
    try:
        yield
    finally:
        clear()


@per_test_guard
def _forget_mcp_store_checks():
    """Start every test with no MCP store checked yet.

    ``dashboard.handlers.mcp_sources`` keeps each store's last answer for a minute, so a
    test that lists the stores would hand the next one an answer it never asked for.
    """

    def clear() -> None:
        module = sys.modules.get("kiro_crew.dashboard.handlers.mcp_sources")
        getattr(module, "_checks", {}).clear()

    clear()
    yield
    clear()


@per_test_guard
def _reset_light_wait_resumed():
    """Start each test with no light wait to resume from.

    ``mcp_light_wait.resumed`` is set once per process, by the wait a relayed server ran
    before its package imported anything, and ``relay_before_boot`` resumes from it. One
    test's value would hand a later test on the same worker stale frames and framing
    instead of its own relay attempt.
    """

    def clear():
        module = sys.modules.get("kiro_crew.mcp_light_wait")
        if module is not None:
            module.resumed = None

    clear()
    try:
        yield
    finally:
        clear()


@per_test_guard
def _reset_live_broker_manager():
    """Start each test with no ``live_manager._LIVE_MANAGER`` and no ``_BOOT_APPLY`` hold.

    The broker publishes its manager there for the KAS readiness barrier; one a test
    published would answer the next test's spawn-gate reads. A hold a test's boot took
    and never released would make the next test's background chat starts wait.
    """

    def clear():
        module = sys.modules.get("kiro_crew.mcp_gateway.live_manager")
        if module is not None:
            module.set_live_manager(None)
            # A boot a test ran takes the hold on background chat starts.
            module._BOOT_APPLY = None

    clear()
    try:
        yield
    finally:
        clear()


@per_test_guard
def _reset_managed_server_tool_spellings():
    """Start each test with no remembered tool list of Kiro Crew's own MCP servers.

    ``platform.server_pattern_reach`` keeps, per managed server, every name the gate
    judges its calls under, read once from the servers' own modules. A test that
    patches a server's tool list would otherwise leave the next test its answer.
    """

    def clear():
        module = sys.modules.get("kiro_crew.platform.server_pattern_reach")
        if module is not None and hasattr(module, "_managed_spellings"):
            module._managed_spellings.cache_clear()

    clear()
    try:
        yield
    finally:
        clear()


@per_test_guard
def _reset_declared_mcp_servers():
    """Start each test with no remembered spec servers for the ``mcp-not-given`` row,
    and no session remembered as carrying a selection.

    ``worker_mcp_selection._declared`` keeps the servers an agent's spec declares, keyed
    on the agents folder's path and mtime but read from the spec file's content. Tests
    reuse agent names and can land on the same folder and mtime, so a set one test read
    would answer for the next test's own spec. ``worker_mcp_selection._SEEN_SELECTED``
    keeps the session keys whose record was read carrying a selection; tests reuse
    session keys, so one test's narrowed worker would make the next test's own chat of
    that key refuse every server once its record cannot be read.
    """

    def clear():
        module = sys.modules.get("kiro_crew.worker_mcp_selection")
        cached = getattr(module, "_declared", None)
        if callable(getattr(cached, "cache_clear", None)):
            cached.cache_clear()
        seen = getattr(module, "_SEEN_SELECTED", None)
        if seen is not None:
            with module._SEEN_LOCK:
                seen.clear()

    clear()
    try:
        yield
    finally:
        clear()


@per_test_guard
def _reset_mcp_probe_same_process_locks():
    """Start each test with no probe lock entry for a server's launch line.

    An entry lives only while a probe holds or waits on its lock. A test that
    leaves a probe suspended inside one leaves its count behind, so the entry
    never drops and the next test with the same command starts with a waiter
    that does not exist.
    """

    def clear():
        # A test may stand a stand-in module in for this one; clear only real tables.
        module = sys.modules.get("kiro_crew.mcp_discovery")
        for name in ("_same_process_locks", "_same_process_users"):
            table = getattr(module, name, None)
            if isinstance(table, dict):
                table.clear()

    clear()
    try:
        yield
    finally:
        clear()


@per_test_guard
def _fresh_kas_env_left_out_marks():
    """Start and end each test with no KAS self-reference left-out line already logged.

    ``acp.kas_env_launch._LEFT_OUT_LOGGED`` holds the (agent, server, keys) marks
    whose "left out, the engine's own value reaches the server" INFO line this
    process gave, so a mark an earlier test on the same worker logged would silence
    this test's line. Only when already imported, and read with ``getattr`` so a
    tree without the set still runs its tests.
    """
    launch = sys.modules.get("kiro_crew.acp.kas_env_launch")
    marks = getattr(launch, "_LEFT_OUT_LOGGED", None)
    if marks is not None:
        marks.clear()
    yield
    launch = sys.modules.get("kiro_crew.acp.kas_env_launch")
    marks = getattr(launch, "_LEFT_OUT_LOGGED", None)
    if marks is not None:
        marks.clear()


@per_test_guard
def _fresh_backend_tmp_socket_room_warnings(_floor_monkeypatch):
    """Start each test with no low socket room warning given, and room to spare.

    ``mcp_gateway.backend_tmp._warned_roots`` holds the managed roots whose low
    socket room warning this process logged, so a root an earlier test on the same
    worker warned about would silence this test's warning. And whether a path is
    too long depends on how long this runner's temp folder is, so every failed
    probe's error would gain a hint on one runner and not on another. The budget is
    pinned out of reach here; the socket room tests put the real one back.
    """
    from kiro_crew.mcp_gateway import backend_tmp

    _floor_monkeypatch.setattr(backend_tmp, "_warned_roots", set(), raising=False)
    _floor_monkeypatch.setattr(backend_tmp, "_SUN_PATH_BYTES", sys.maxsize, raising=False)


@per_test_guard
def _reset_operator_deny_unlisted_servers():
    """Start each test with no server waiting for a tool list to get its grants.

    ``platform.operator_deny_grants`` remembers, process-wide, each server a grant
    writer found withheld by a deny rule with no cached tool list, so the rebuild
    runs again once the list arrives, and the tool list each server's exact grants were
    written from. One test's server would otherwise make a later
    test's session start rebuild a spec it never scheduled.
    """

    def clear():
        module = sys.modules.get("kiro_crew.platform.operator_deny_grants")
        if module is not None:
            with module._UNLISTED_LOCK:
                module._UNLISTED.clear()
                module._WRITTEN_FROM.clear()
            module._BUILD.lists = None

    clear()
    try:
        yield
    finally:
        clear()


@per_test_guard
def _reset_noted_session_servers():
    """Start each test with no session's started servers noted (``mcp_server_policy``).

    Tests reuse session keys, and a noted server outranks the agent file a test writes.
    """

    def clear():
        module = sys.modules.get("kiro_crew.mcp_server_policy")
        if module is not None:
            module._session_servers.clear()

    clear()
    try:
        yield
    finally:
        clear()


@per_test_guard
def _reset_mcp_folder_scope_folders():
    """Start each test with no chat folders recorded by the MCP gateway.

    ``mcp_gateway.folder_scope`` keeps each session's folder from its claim
    frame. Tests reuse session keys with their own ``tmp_path`` folders, so a
    folder one test left would scope the next test's calls to the wrong place.
    """

    def clear():
        module = sys.modules.get("kiro_crew.mcp_gateway.folder_scope")
        if module is not None:
            module.forget_session_folders()
        bound = sys.modules.get("kiro_crew.mcp_gateway.live_bound")
        if bound is not None:
            # When each table next scans, and which overflowed: per daemon, per test here.
            bound._NEXT_PASS.clear()
            bound._OVER_LOGGED.clear()
            bound._CEILING_LOGGED.clear()
        front_audit = sys.modules.get("kiro_crew.mcp_gateway.daemon.audit")
        if front_audit is not None:
            # The HTTP front's refusal windows: one test's would coalesce the next's.
            front_audit._FRONT_REFUSALS.clear()
        control = sys.modules.get("kiro_crew.mcp_gateway.daemon.control")
        if control is not None:
            control._REGRANTED[0] = 0
        scope = sys.modules.get("kiro_crew.mcp_gateway.backend_caller_scope")
        if scope is not None:
            # The owner's Shared Crew answer is daemon-wide: a test that set it
            # would otherwise open roots sharing for the next.
            scope.set_shared_roots(False)
            scope.set_tab_tenancy(False)

    clear()
    try:
        yield
    finally:
        clear()


@per_test_guard
def _close_held_mcp_front_listeners():
    """Close every MCP front listener a test's gateway spawn bound and held.

    ``http_listener`` keeps the gateway's listening socket for the process's life,
    so a socket one test's spawn bound would stay bound for every later test.
    """
    yield
    module = sys.modules.get("kiro_crew.mcp_gateway.http_listener")
    if module is not None:
        for held in list(module._HELD.values()):
            held.sock.close()
        module._HELD.clear()


@per_test_guard
def _cold_registry_loopback():
    """Start each test with no registry loopback session, listener or child recorded.

    ``kas_registry_loopback`` keeps its session table and its governed and
    listening flags process-wide, and ``dashboard.registry_loopback_site`` its
    runner, sweeper and children. A session left by one test names an engine pid
    to the next, a flag left set marks a later test's servers as pointers, and a
    runner bound on a closed loop makes a later ``start()`` answer True without
    listening.
    """

    def clear():
        loopback = sys.modules.get("kiro_crew.kas_registry_loopback")
        if loopback is not None:
            loopback._reset_for_tests()
        site = sys.modules.get("kiro_crew.dashboard.registry_loopback_site")
        if site is not None:
            site._BRIDGES.clear()
            site._RUNNER = site._SWEEPER = site._WEB_RUNNER = site._REBIND = site._GUARD = None
            site._WEB_PORT = 0

    clear()
    try:
        yield
    finally:
        clear()


@per_test_guard
def _no_mcp_auto_share(request, _floor_monkeypatch):
    """Keep the gateway start's auto-share pass off the host's own MCP servers.

    ``mcp_gateway.auto_share`` lists every configured server (the host's
    ``~/.kiro`` included) and writes a stub for each into config, so a test that
    starts the gateway would otherwise stub servers it never declared. A module
    that tests the pass itself sets ``AUTO_SHARE = True``.
    """
    if getattr(request.module, "AUTO_SHARE", False):
        return
    from kiro_crew.mcp_gateway import auto_share

    _floor_monkeypatch.setattr(auto_share, "share_declared_servers", lambda: [])
    # The declaration watch it starts polls for as long as the gateway runs;
    # with nothing to watch it returns at once.
    _floor_monkeypatch.setattr(auto_share, "declaration_files_stat", lambda: None)


@per_test_guard
def _no_first_sight_measure(request, _floor_monkeypatch):
    """Keep a probe round from starting its unasked pre-flight pass.

    ``mcp_probe._start_first_sight_measure`` spawns each fake ``status="ok"``
    server twice in the background after a test's probe round, which the test
    never asked for. A module that tests that pass sets ``FIRST_SIGHT_MEASURE = True``.
    """
    if getattr(request.module, "FIRST_SIGHT_MEASURE", False):
        return
    from kiro_crew.dashboard.handlers import mcp_probe

    _floor_monkeypatch.setattr(mcp_probe, "_start_first_sight_measure", lambda *_a: None)


@per_test_guard
def _no_backend_sandbox(request, _floor_monkeypatch):
    """Spawn gateway backends without the global sandbox, except where it is the subject.

    ``backend.spawn_backend`` wraps a shared backend in the host's sandbox and
    refuses the share where none can be built, as inside a test worker that is
    already sandboxed. Tests that start a real backend pin what it does once
    running. A module that tests the wrap itself sets ``BACKEND_SANDBOX = True``.
    """
    if getattr(request.module, "BACKEND_SANDBOX", False):
        return
    from kiro_crew.mcp_gateway import backend

    async def _unwrapped(argv, _env, _tmp, _secrets=(), **_kwargs):
        return argv, None, False

    _floor_monkeypatch.setattr(backend, "_sandboxed_backend_argv", _unwrapped)


@per_test_guard
def _no_call_meta_provider_kept(_floor_monkeypatch):
    """No test inherits the gateway's call-meta provider another test composed.

    ``backend_wire`` keeps the edition's MCP tooling provider and its
    once-per-process warning flag as module values (gatewayd composes the provider
    once at start); left set, a later test would read an earlier test's patched provider.
    """
    from kiro_crew.mcp_gateway import backend_wire

    _floor_monkeypatch.setattr(backend_wire, "_CALL_META_PROVIDER", None)
    _floor_monkeypatch.setattr(backend_wire, "_CALL_META_FAILED_SAID", False)


@per_test_guard
def _no_inherited_reply_limit(_floor_monkeypatch):
    """Keep the reply limit of the process that started pytest out of every test.

    ``mcp_reply_limit`` reads ``KIROCREW_TOOL_REPLY_LIMIT`` on every call of a tool, so
    an inherited value would page and trim answers a test expects whole. A test of a
    limit sets the variable itself.
    """
    _floor_monkeypatch.delenv("KIROCREW_TOOL_REPLY_LIMIT", raising=False)


@per_test_guard
def _reset_saved_answer_sweep():
    """Start each test with no sweep of old saved answers done.

    ``mcp_reply_limit`` looks for them at most hourly per process, so a sweep in one
    test would keep the next from doing its own.
    """

    def clear():
        module = sys.modules.get("kiro_crew.mcp_reply_limit")
        if module is not None:
            module._swept_at = None

    clear()
    try:
        yield
    finally:
        clear()
