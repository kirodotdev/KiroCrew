"""Per-test resets of the gateway cutover's process-global state (``kiro_crew.gateway_cutover``).

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _fresh_cutover_service_reads(_floor_monkeypatch):
    """Start each test with no cached service read and no installed pointer provider.

    ``gateway_cutover.service`` keeps the health route's start-id cache, the two
    in-flight tasks (start id, service probe), the service-active verdict and the live
    unit it last found running as process globals. A value one test cached would answer
    the next test inside its TTL, and a task left in flight belongs to that test's
    closed event loop. ``gateway_service_facts`` keeps the pointer read's restart
    verdict and its in-flight read the same way. ``gateway_cutover.cutover`` keeps the
    live-worktree cache, the pointer provider a backend installs, and the flag a
    staged restore sets; a provider left installed would route the next test's pointer
    reads to a closed stub, and a flag left set refuses the next test's restarts. Patched only
    when the module is already imported, so a test that never loads the cutover pays
    nothing.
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
        _floor_monkeypatch.setattr(cutover, "_RESTORE_RESTART_PENDING", False)
