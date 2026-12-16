"""An autouse fixture (in a module that imports it by name) answering ``pod_cli.listing`` and
``pod_cli.status`` as the pinned CLI does, from :data:`rt`, off the loop.

:data:`rt` is the pinned pod runtime until a test puts a stand-in in its place
(``monkeypatch.setattr(dev_fleet_pod_cli_helpers, "rt", ...)``): the backend holds no pod
runtime of its own. The config is ``runtime._load_cfg()``'s when a test stubs it, else the
pinned CLI's own ``PodConfig``, the one the real CLI loads.

Its listing names no pod home left behind, and with ``usage`` every row's readout is null,
as on a host with no service-manager query. ``pod_cli.down`` is not answered: a test that
reaches a teardown states the answer it is about.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from kiro_crew.apps.builtins.dev_fleet import _vendored, pod_cli, runtime
from kiro_crew.pod import runtime as pinned_rt
from kiro_crew.pod.config import PodConfig

#: The pod runtime the stand-in CLI reads; a test replaces it here.
rt: Any = pinned_rt


def _cli_cfg() -> Any:
    """A test's stubbed ``runtime._load_cfg()``, else the pinned CLI's ``PodConfig``."""
    cfg = runtime._load_cfg()
    if not isinstance(cfg, _vendored.PodEnvFiles):
        return cfg
    try:
        return PodConfig.load()
    except Exception:  # noqa: BLE001 - a config the CLI cannot load is none
        return None


@pytest.fixture(autouse=True)
def _pod_cli_reads_the_runtime(_floor_monkeypatch):
    def _listing(orphans: bool, usage: bool) -> pod_cli.PodListing:
        try:
            names = rt.active_names(_cli_cfg())
        except Exception as exc:  # noqa: BLE001 - every failure is the CLI's refusal
            raise pod_cli.PodCliError(str(exc), refused=True) from exc
        rows = {n: {"name": n, **({"usage": None} if usage else {})} for n in names}
        return pod_cli.PodListing(rows, () if orphans else None)

    def _status(name: str) -> dict:
        try:  # the pinned CLI's first step, which no stand-in rt replaces
            pinned_rt.validate_name(name)
        except pinned_rt.PodError as exc:
            raise pod_cli.PodCliError(f"pod: {exc}", refused=True) from exc
        cfg = _cli_cfg()
        try:
            rt.require_backend()
        except rt.PodBackendAbsent:
            present = False
        except Exception as exc:  # noqa: BLE001
            raise pod_cli.PodCliError(str(exc), refused=True) from exc
        else:
            present = True
        try:
            up = not present and rt.unit_state(cfg, name)[0] == "active"
        except Exception:  # noqa: BLE001 - liveness that cannot be read is down
            up = False
        try:
            home = str(rt.pod_home(cfg, name))
        except Exception:  # noqa: BLE001
            home = ""
        return {"backend_present": present, "status": "up" if up else "down", "home": home}

    async def listing(*, orphans: bool = False, usage: bool = False) -> pod_cli.PodListing:
        return await asyncio.to_thread(_listing, orphans, usage)

    async def status(name: str) -> dict:
        return await asyncio.to_thread(_status, name)

    _floor_monkeypatch.setattr(pod_cli, "listing", listing)
    _floor_monkeypatch.setattr(pod_cli, "status", status)
