"""The AutoNudge boot pacer's host posture with the runtime fabric on.

Off it is main's probe answer (``test_autonudge_boot_pacer.py``,
``test_the_host_posture_is_the_memory_probe_alone``). On, a gateway whose host memory
limit is lifted (``limits_off.HOST_MEMORY``) paces no wake by memory, so every probe
answer reads ample; a gateway that keeps the limit reads main's answer. The stored
config is primed into the watcher as the gateway does (``_kick_config_watch``).
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from kiro_crew import resource_status
from kiro_crew.acp_backends import ACP_BACKEND_CLAUDE, ACP_BACKEND_KAS
from kiro_crew.autonudge_service import boot_pacer
from kiro_crew.config import live
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.notifications import resource_pressure

pytestmark = pytest.mark.usefixtures("runtime_fabric_on")


def _prime(agent: dict, tmp_path: Path) -> None:
    """Load a stored config.json and prime the watcher with it, as the gateway does."""
    cfg_file = tmp_path / "config.json"
    cfg_file.write_text(json.dumps({"agent": agent}), encoding="utf-8")
    with patch("kiro_crew.config.loader.config_path", return_value=cfg_file):
        cfg = KiroCrewConfig.load()
    live.watch().prime(cfg)


@pytest.mark.parametrize(
    ("backend", "reported", "probed", "expected"),
    [
        # KAS chats share, so the host memory limit is lifted: every answer is ample.
        (ACP_BACKEND_KAS, "ample", "ample", "ample"),
        (ACP_BACKEND_KAS, "tight", "tight", "ample"),
        (ACP_BACKEND_KAS, "critical", "critical", "ample"),
        (ACP_BACKEND_KAS, "unknown", "ample", "ample"),
        (ACP_BACKEND_KAS, None, None, "ample"),
        # Claude chats do not share: the limit holds and main's answer stays.
        (ACP_BACKEND_CLAUDE, "ample", "ample", "ample"),
        (ACP_BACKEND_CLAUDE, "tight", "tight", "tight"),
        (ACP_BACKEND_CLAUDE, "critical", "critical", "critical"),
        (ACP_BACKEND_CLAUDE, "unknown", "ample", "ample"),
        (ACP_BACKEND_CLAUDE, None, None, "unknown"),
    ],
)
def test_on_the_host_posture_is_ample_where_memory_is_lifted(
    monkeypatch, tmp_path, backend, reported, probed, expected
):
    _prime({"acp_backend": backend}, tmp_path)

    def _probe(cfg=None):
        if probed is None:
            raise OSError("probe failed")
        return SimpleNamespace(posture=reported, decision_posture=probed)

    monkeypatch.setattr(resource_status, "probe", _probe)
    monkeypatch.setattr(resource_pressure, "_current_posture", ("critical", "temp disk 1% free"))
    assert asyncio.run(boot_pacer.probe_host_posture()) == expected
