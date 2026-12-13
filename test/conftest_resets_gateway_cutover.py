"""Per-test resets of the gateway cutover's process-global state (``kiro_crew.gateway_cutover``).

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _fresh_dev_fleet_service_reads(_floor_monkeypatch):
    """Start each test with no cached service read and no installed pointer provider.

    ``gateway_cutover.service`` keeps the health route's start-id cache, the two
    in-flight tasks (start id, service probe), the service-active verdict and the live
    unit it last found running as process globals. A value one test cached would answer
    the next test inside its TTL, and a task left in flight belongs to that test's
    closed event loop. ``gateway_service_facts`` keeps the pointer read's restart
    verdict and its in-flight read the same way. ``gateway_cutover.cutover`` keeps the
    live-worktree cache and the pointer provider a backend installs; a provider left
    installed would route the next test's pointer reads to a closed stub.
    ``runtime._TRUSTED_BIN_CACHE`` keeps each resolved tool, ``None`` included, so a git
    resolved under one test's patched ``IS_WINDOWS`` would refuse every later bare
    ``git``. Patched only when the module is already imported, so a test that never
    loads the cutover pays nothing.
    """
    service = sys.modules.get("kiro_crew.gateway_cutover.service")
    if service is not None:
        _floor_monkeypatch.setattr(service, "_GATEWAY_START_ID_CACHE", None)
        _floor_monkeypatch.setattr(service, "_GATEWAY_START_ID_INFLIGHT", None)
        _floor_monkeypatch.setattr(service, "_GATEWAY_SERVICE_INFLIGHT", None)
        _floor_monkeypatch.setattr(service, "_GATEWAY_SERVICE_ACTIVE", None)
        _floor_monkeypatch.setattr(service, "_GATEWAY_SERVICE_CHECK_AT", 0.0)
        _floor_monkeypatch.setattr(service, "_LIVE_GATEWAY_UNIT_RUNNING", None)
    facts = sys.modules.get("kiro_crew.gateway_service_facts")
    if facts is not None:
        _floor_monkeypatch.setattr(facts, "_VERDICT", None)
        _floor_monkeypatch.setattr(facts, "_VERDICT_INFLIGHT", None)
    cutover = sys.modules.get("kiro_crew.gateway_cutover.cutover")
    if cutover is not None:
        _floor_monkeypatch.setattr(cutover, "_LIVE_WORKTREE", None)
        _floor_monkeypatch.setattr(cutover, "_LIVE_CHECK_AT", 0.0)
        _floor_monkeypatch.setattr(cutover, "_POINTER_PROVIDER", None)
    runtime = sys.modules.get("kiro_crew.apps.builtins.dev_fleet.runtime")
    if runtime is not None:
        _floor_monkeypatch.setattr(runtime, "_TRUSTED_BIN_CACHE", {})
    # A failed pod trust baseline write one test made must not close another's upgrade.
    pod_trust = sys.modules.get("kiro_crew.apps.builtins.dev_fleet.pod_trust")
    if pod_trust is not None:
        _floor_monkeypatch.setattr(pod_trust, "_BASELINE_PENDING", False)
    # A service-manager relay one test installed would send the next test's pod reads
    # to a closed stub, as a left pointer provider would.
    service_manager = sys.modules.get("kiro_crew.apps.builtins.dev_fleet.service_manager")
    if service_manager is not None:
        _floor_monkeypatch.setattr(service_manager, "_relay", None)
        _floor_monkeypatch.setattr(service_manager, "_gateway_facts", None)


@per_test_guard
def _cutover_spawns_through_dev_fleet_seam(_floor_monkeypatch):
    """While Dev Fleet's copy ships, the cutover's spawn path defers to Dev Fleet's seam.

    The cutover's service-manager calls moved from Dev Fleet into
    ``gateway_cutover.host_tools.run_tool``, and Dev Fleet's tests stub every spawn by
    patching ``runtime._run_cmd``. So that one patch keeps reaching them, ``run_tool``
    answers through whatever ``runtime._run_cmd`` is at the call: a test that stubs it
    stubs the cutover too, and one that does not spawns as it did before the move. A
    test that patches ``run_tool`` itself replaces this. Only while both modules are
    already imported, so a test that never loads Dev Fleet runs the core path.
    """
    host_tools = sys.modules.get("kiro_crew.gateway_cutover.host_tools")
    runtime = sys.modules.get("kiro_crew.apps.builtins.dev_fleet.runtime")
    if host_tools is None or runtime is None:
        return

    async def _through_dev_fleet(cmd, *, timeout=30, env=None, keep_session_services=False):
        keep = {"keep_session_services": True} if keep_session_services else {}
        return await runtime._run_cmd(
            list(cmd), timeout=timeout, env=None if env is None else dict(env), **keep
        )

    _floor_monkeypatch.setattr(host_tools, "run_tool", _through_dev_fleet)
