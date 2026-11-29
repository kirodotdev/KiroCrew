"""Per-test resets of process-global MCP discovery and agent-rebuild state.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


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
    runs again once the list arrives. One test's server would otherwise make a later
    test's session start rebuild a spec it never scheduled.
    """

    def clear():
        module = sys.modules.get("kiro_crew.platform.operator_deny_grants")
        if module is not None:
            with module._UNLISTED_LOCK:
                module._UNLISTED.clear()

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
            site._RUNNER = site._SWEEPER = site._WEB_RUNNER = None
            site._WEB_PORT = 0

    clear()
    try:
        yield
    finally:
        clear()
