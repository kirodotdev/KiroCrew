"""Per-test resets of process-global security-log state: the route clients and the end watch.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import os
import signal
import sys

from conftest_guards import per_test_guard


def _settle_and_forget_sel_route_clients() -> None:
    # The claim of the route client is process-wide env: ``cli.main()`` run in a test marks
    # the process as a non-claimer, and a client a test built names its pid.
    os.environ.pop("KIROCREW_SEL_CLIENT_PID", None)
    routes_module = sys.modules.get("kiro_crew.apps.sel_routes")
    if routes_module is not None:
        routes_module._written.clear()
        routes_module._inflight.clear()
        routes_module._writes_in_flight = 0
        routes_module._buckets.clear()
    client_module = sys.modules.get("kiro_crew.apps.sel_client")
    if client_module is None:
        return
    # Every client built, cached or not: send its rows (bounded), then stop its sender.
    for client in list(client_module._live_clients):
        # A client's boot window retries a row the gateway does not take for a minute: a
        # test's teardown must not wait that out for a gateway that never serves.
        client._born = float("-inf")
        client.close(_SEL_CLIENT_SETTLE_SECS)
    with client_module._clients_lock:
        client_module._clients.clear()
    # A client built on the main thread takes SIGTERM over for the whole process.
    if signal.getsignal(signal.SIGTERM) is client_module._drain_on_sigterm:
        signal.signal(signal.SIGTERM, signal.SIG_DFL)


#: The most a test's teardown waits for a route client's queued rows to be sent.
_SEL_CLIENT_SETTLE_SECS = 10.0


@per_test_guard
def _forget_sel_route_clients():
    """Give every test its own route clients, with no row still queued from another.

    ``kiro_crew.apps.sel_client`` caches one client per (app, origin, secret) for the
    process, and each client sends its queued rows from a daemon thread. A client a test
    built (through ``sel()`` in a spawned-backend environment) would otherwise outlive it,
    and a row it still held would be sent, or fail and warn, inside whichever test runs
    next on the worker. Queued rows are sent (bounded), then the map is cleared, on both
    sides of the test. A test that never imported the module pays one dict lookup.
    """
    _settle_and_forget_sel_route_clients()
    yield
    _settle_and_forget_sel_route_clients()


def _stop_audit_end_watch() -> None:
    module = sys.modules.get("kiro_crew.audit_end")
    if module is not None:
        module.stop()
        module._thread = None
        module._failed = False


@per_test_guard
def _forget_audit_end_watch():
    """Give every test no watch of the security log's end, and no failed look of another's.

    ``kiro_crew.audit_end`` keeps one thread per process, which a gateway start begins. A test
    that never imported the module pays one dict lookup.
    """
    _stop_audit_end_watch()
    yield
    _stop_audit_end_watch()
