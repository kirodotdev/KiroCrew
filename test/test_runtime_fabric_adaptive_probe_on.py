"""The adaptive controller's host probe with the runtime fabric on.

``probe_host`` runs in a worker thread and reads the host, not config (main's rule,
``test_adaptive_controller.py::TestTick::test_probe_host_reads_only_live_signals``).
With the fabric on it also asks whether the host memory limit is lifted
(``limits_off.HOST_MEMORY``); that read goes through ``config.live.adopted()``, which
the gateway's primed snapshot answers without a load. The gateway primes it in
``_kick_config_watch`` (``dashboard/server_runtime/config_watch.py``) before the
controller starts (``slack/gateway_runtime/service_boot.py``).
"""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

import pytest

from kiro_crew import resource_status
from kiro_crew.acp_backends import ACP_BACKEND_CLAUDE, ACP_BACKEND_KAS
from kiro_crew.adaptive import controller as ctl_mod
from kiro_crew.config import live
from kiro_crew.config.loader import KiroCrewConfig

pytestmark = pytest.mark.usefixtures("runtime_fabric_on")


def _prime(agent: dict, tmp_path: Path) -> None:
    """Load a stored config.json and prime the watcher with it, as the gateway does."""
    cfg_file = tmp_path / "config.json"
    cfg_file.write_text(json.dumps({"agent": agent}), encoding="utf-8")
    with patch("kiro_crew.config.loader.config_path", return_value=cfg_file):
        cfg = KiroCrewConfig.load()
    live.watch().prime(cfg)


@pytest.mark.parametrize(
    ("backend", "free_mem_mb"),
    [
        # KAS chats share: the memory signal is lifted, as for an unreadable probe.
        (ACP_BACKEND_KAS, -1.0),
        # Claude chats do not share: main's reading (2.0 GB) stays.
        (ACP_BACKEND_CLAUDE, 2048.0),
    ],
)
def test_a_primed_probe_loads_no_config_and_keeps_its_value(
    monkeypatch, tmp_path, backend, free_mem_mb
) -> None:
    _prime({"acp_backend": backend}, tmp_path)
    monkeypatch.setattr(resource_status, "_read_available_gb", lambda: 2.0)
    loads: list[int] = []
    monkeypatch.setattr(KiroCrewConfig, "load", lambda *_a, **_kw: loads.append(1))
    assert ctl_mod.probe_host().free_mem_mb == free_mem_mb
    assert loads == []
