"""Per-test resets of process-global dev-fleet state, and the gateway's bindings of the copy.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import functools
import json
import os
import sys
from pathlib import Path

from conftest_guards import per_test_guard

_DEV_FLEET = "kiro_crew.apps.builtins.dev_fleet"


@per_test_guard
def _fresh_dev_fleet_inflight_begun(_floor_monkeypatch):
    """Start every test with dev-fleet's in-flight fleet build not yet begun.

    ``fleet_state._fleet_build`` sets ``_FLEET_INFLIGHT_BEGUN`` on its first step,
    and a ``fresh=1`` read that finds it set waits for a newer build. A test that
    drives a build would otherwise leave it set for the next test on the worker.
    Read from ``sys.modules`` so a test that never imports dev-fleet pays nothing.
    """
    fleet_state = sys.modules.get("kiro_crew.apps.builtins.dev_fleet.fleet_state")
    if fleet_state is not None:
        _floor_monkeypatch.setattr(fleet_state, "_FLEET_INFLIGHT_BEGUN", False)


@functools.lru_cache(maxsize=1)
def _dev_fleet_permissions(manifest: str) -> dict:
    """The copy's declared permissions, read once from its manifest."""
    return json.loads(Path(manifest).read_text(encoding="utf-8"))["permissions"]


@per_test_guard
def _dev_fleet_backend_lease_client(_floor_monkeypatch):
    """Give Dev Fleet's removals the lease client ``server.main`` installs, answered here.

    In the running backend each call goes to Kiro Crew's lease route, whose handler
    takes, renews and releases the lease in the gateway's registry
    (``gateway_cutover.cutover.acquire_removal_lease``, ``leases.renew_removal_lease``,
    ``leases.release_removal_lease``). A removal under test takes its lease through those
    same calls in this process, against empty tables. A test that plays the gateway,
    which runs no removal, sets the client to ``None``. Read from ``sys.modules`` so a
    test that never imports dev-fleet pays nothing.
    """
    live = sys.modules.get(f"{_DEV_FLEET}.live")
    if live is None:
        return
    from kiro_crew.gateway_cutover import cutover, leases

    _floor_monkeypatch.setattr(leases, "_REMOVAL_LEASES", {})
    _floor_monkeypatch.setattr(leases, "_POD_STARTS", {})

    async def acquire(path: str) -> str | None:
        return cutover.acquire_removal_lease(path)

    async def renew(token: str) -> bool:
        return leases.renew_removal_lease(token)

    async def release(token: str) -> None:
        leases.release_removal_lease(token)

    _floor_monkeypatch.setattr(live, "_REMOVAL_LEASE_CLIENT", (acquire, renew, release))


@per_test_guard
def _dev_fleet_forget_pod_relay(_floor_monkeypatch):
    """Start every test with no pod CLI relay installed in Dev Fleet's ``pod_cli``.

    ``server.main`` installs the backend's relay once (``pod_cli.install_relay``), and
    every later pod read and pinned stop in the process goes through it; one test's relay
    left installed would answer the next test's pod calls from a closed stub. Read from
    ``sys.modules`` so a test that never imports dev-fleet pays nothing.
    """
    pod_cli = sys.modules.get(f"{_DEV_FLEET}.pod_cli")
    if pod_cli is not None:
        _floor_monkeypatch.setattr(pod_cli, "_relay", None)


@per_test_guard
def _dev_fleet_gateway_ctx(_floor_monkeypatch):
    """Bind Dev Fleet's ``_host`` to the App Kit context the gateway hands its hooks.

    The gateway binds that context on each hook and route call (``gateway_hooks``), and
    every gate the copy runs in the gateway reads it: the owner gate, the local-caller
    gate, the enable state, the audit writer, the scrubber and ``ctx.pods``. Kiro Crew's
    own factory builds it from the copy's manifest permissions, as the gateway does, and
    each seam reads the data home at call time. A test that plays the spawned backend,
    which binds none, rebinds; the floor's patch restores the module. Read from
    ``sys.modules`` so a test that never imports dev-fleet pays nothing.
    """
    host = sys.modules.get(f"{_DEV_FLEET}._host")
    if host is None:
        return
    from kiro_crew.apps.context import build_app_context

    permissions = _dev_fleet_permissions(str(Path(host.__file__).with_name("app.json")))
    data_dir = Path(os.environ["KIROCREW_HOME"]) / "_dev_fleet_app_data"
    ctx = build_app_context(host.APP_NAME, data_dir, permissions=dict(permissions))
    _floor_monkeypatch.setattr(host, "_ctx", ctx)
