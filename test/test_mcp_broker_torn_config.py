"""The MCP broker's applies keep the settings in force while config.json is torn.

The loader answers an unparseable ``config.json`` with defaults. The live watcher
keeps its previous snapshot for the length of such a tear; the broker's applies
and its declaration watch load the file themselves, so they must keep the same
rule, or a Share press during a tear rebinds ``orch._cfg`` to defaults (tool
approval ``auto``, no Slack channel settings) and a watch poll reads sharing as
turned on and stops the broker.
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from config_live_helpers import cfg_file_fixture  # noqa: F401 -- fixture used by name

from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.config.resolution import DEGRADED_WHOLE_CONFIG
from kiro_crew.slack import gateway as gw
from kiro_crew.slack.events_queue import _configured_approval_mode
from kiro_crew.slack.handler_runtime.access import slack_cfg

_CHANNEL = "C0REVIEW"

_SETTINGS = {
    "agent": {"approval_mode": "interactive"},
    "slack": {"channels": {_CHANNEL: {"activation": "review", "agent": "reviewer"}}},
    "mcp_gateway": {"enabled": False, "stub_servers": ["alpha-mcp"]},
}

_TEARS = {
    "a non-object top level": b"[]",
    "a syntax error": b"{",
    "an empty file": b"",
    "a non-UTF-8 byte": b"\xff",
}


def _orch(cfg: KiroCrewConfig) -> gw.GatewayOrchestrator:
    orch = gw.GatewayOrchestrator.__new__(gw.GatewayOrchestrator)
    orch._cfg = cfg
    orch._approval_mode = None
    orch._mcp_gateway_manager = MagicMock(name="broker", is_running=True, ping=AsyncMock())
    orch._mcp_gateway_pending = None
    orch._mcp_stub_servers_started = frozenset({"alpha-mcp"})
    orch._mcp_target_env = {}
    orch.dashboard_state = None
    orch.sessions = SimpleNamespace(refresh_defaults=AsyncMock())
    orch._init_mcp_gateway = AsyncMock()
    orch._stop_mcp_broker = AsyncMock()
    return orch


async def _share(orch: gw.GatewayOrchestrator) -> object:
    return await orch._apply_mcp_stub()


async def _sharing_switch(orch: gw.GatewayOrchestrator) -> object:
    return await orch._apply_mcp_gateway_enabled(False)


async def _refresh(orch: gw.GatewayOrchestrator) -> object:
    return await orch._refresh_mcp_resolutions()


@pytest.mark.parametrize("tear", list(_TEARS.values()), ids=list(_TEARS))
@pytest.mark.parametrize(
    "apply", [_share, _sharing_switch, _refresh], ids=["share", "sharing-switch", "refresh"]
)
def test_an_apply_during_a_tear_keeps_the_settings_in_force(
    cfg_file: Path, tear: bytes, apply
) -> None:
    cfg_file.write_text(json.dumps(_SETTINGS))
    orch = _orch(KiroCrewConfig.load())
    assert _configured_approval_mode(orch) == "interactive"

    cfg_file.write_bytes(tear)
    asyncio.run(apply(orch))

    assert _configured_approval_mode(orch) == "interactive"
    channel = slack_cfg(orch).channel_config(_CHANNEL)
    assert (channel.activation, channel.agent) == ("review", "reviewer")
    assert DEGRADED_WHOLE_CONFIG in orch._cfg.degraded_sections
    assert orch._cfg.mcp_gateway.stub_servers == ["alpha-mcp"]
    if apply is not _sharing_switch:  # the switch restarts the broker on the served set
        orch._stop_mcp_broker.assert_not_awaited()


@pytest.mark.skipif(sys.platform == "win32", reason="chmod 000 does not deny reads on Windows")
def test_an_unreadable_config_keeps_the_settings_in_force(cfg_file: Path) -> None:
    import os

    if hasattr(os, "geteuid") and os.geteuid() == 0:
        pytest.skip("root reads a mode-000 file")
    cfg_file.write_text(json.dumps(_SETTINGS))
    orch = _orch(KiroCrewConfig.load())

    cfg_file.chmod(0)
    try:
        asyncio.run(_share(orch))
    finally:
        cfg_file.chmod(0o600)

    assert _configured_approval_mode(orch) == "interactive"
    orch._stop_mcp_broker.assert_not_awaited()


def test_a_save_landing_between_the_load_and_the_probe_keeps_the_settings(
    cfg_file: Path, monkeypatch
) -> None:
    """The probe reads the repaired file; the load still holds the torn read's defaults."""
    from kiro_crew.config.live import ConfigWatch

    cfg_file.write_text(json.dumps(_SETTINGS))
    orch = _orch(KiroCrewConfig.load())

    cfg_file.write_bytes(b"{")
    monkeypatch.setattr(ConfigWatch, "_document_is_torn", staticmethod(lambda: False))
    asyncio.run(_refresh(orch))

    assert _configured_approval_mode(orch) == "interactive"
    assert orch._cfg.mcp_gateway.stub_servers == ["alpha-mcp"]


def test_a_valid_stub_change_is_still_adopted(cfg_file: Path) -> None:
    cfg_file.write_text(json.dumps(_SETTINGS))
    orch = _orch(KiroCrewConfig.load())

    cfg_file.write_text(
        json.dumps({**_SETTINGS, "mcp_gateway": {"stub_servers": ["alpha-mcp", "beta-mcp"]}})
    )
    out = asyncio.run(_share(orch))

    assert out["stub_servers"] == ["alpha-mcp", "beta-mcp"]
    orch._stop_mcp_broker.assert_awaited_once_with()
    orch._init_mcp_gateway.assert_awaited_once_with(
        stub_servers=frozenset({"alpha-mcp", "beta-mcp"})
    )


class _StopWatch(Exception):
    """Raised from the injected wait to end a watch that runs for the gateway's lifetime."""


def test_a_watch_poll_during_a_tear_does_not_read_sharing_as_turned_on(
    cfg_file: Path, monkeypatch
) -> None:
    from kiro_crew.mcp_gateway import auto_share

    cfg_file.write_text(json.dumps(_SETTINGS))
    applied: list[bool] = []

    async def _apply(*, launch_approved: bool = False, admit: bool = True) -> dict:
        applied.append(launch_approved)
        return {"applied": True}

    orch = SimpleNamespace(
        _cfg=KiroCrewConfig.load(),
        _apply_mcp_stub=_apply,
        _retry_unsaved_launch_approvals=AsyncMock(),
        _refresh_mcp_overlays=AsyncMock(return_value={"applied": True}),
        _mcp_gateway_pending=None,
        sessions=None,
    )
    monkeypatch.setattr(auto_share, "declaration_files_stat", lambda: ("stat",))
    monkeypatch.setattr(auto_share, "declared_launches", lambda: frozenset())
    monkeypatch.setattr(auto_share, "mcp_sources_fingerprint", lambda: "fp")
    monkeypatch.setattr(auto_share, "share_declared_servers", lambda: [])
    cfg_file.write_bytes(b"[]")
    polls = {"n": 0}

    async def _wait(_secs: float) -> None:
        polls["n"] += 1
        if polls["n"] == 3:
            raise _StopWatch

    with pytest.raises(_StopWatch):
        asyncio.run(
            gw.GatewayOrchestrator._watch_mcp_declarations(
                orch, poll_secs=0, wait=_wait, baseline=(("stat",), frozenset(), "fp")
            )
        )

    assert applied == [], "a torn file must not read as sharing turned on"


def test_a_share_apply_reads_the_config_off_the_event_loop(
    cfg_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The read probes the file on disk; a slow mount must not hold chat replies."""
    import threading

    from kiro_crew.config import live

    cfg_file.write_text(json.dumps(_SETTINGS))
    orch = _orch(KiroCrewConfig.load())
    real = live.load_last_valid
    threads: list[threading.Thread] = []

    def recording(prev: KiroCrewConfig | None) -> KiroCrewConfig:
        threads.append(threading.current_thread())
        return real(prev)

    monkeypatch.setattr(live, "load_last_valid", recording)
    loop_threads: list[threading.Thread] = []

    async def share() -> object:
        loop_threads.append(threading.current_thread())
        return await orch._apply_mcp_stub()

    asyncio.run(share())
    assert threads and loop_threads[0] not in threads


class _UnshareFirst:
    """A broker lock an Unshare holds first: it removes the last routed server and
    stops the broker before the waiting apply gets the lock."""

    def __init__(self, cfg_file: Path, orch: gw.GatewayOrchestrator) -> None:
        self._cfg_file = cfg_file
        self._orch = orch

    async def __aenter__(self) -> None:
        unshared = {**_SETTINGS, "mcp_gateway": {"enabled": False, "stub_servers": []}}
        self._cfg_file.write_text(json.dumps(unshared))
        self._orch._mcp_stub_servers_started = frozenset()
        self._orch._mcp_gateway_manager = None

    async def __aexit__(self, *exc: object) -> None:
        return None


def test_a_broker_restart_waiting_for_the_lock_does_not_serve_an_unshared_server(
    cfg_file: Path,
) -> None:
    """The restart read the roster before the Unshare took the lock and finished."""
    cfg_file.write_text(json.dumps(_SETTINGS))
    orch = _orch(KiroCrewConfig.load())
    orch._start_remote_only_subscriptions = MagicMock()
    orch._mcp_overlay_refresh_lock = _UnshareFirst(cfg_file, orch)

    out = asyncio.run(orch._apply_mcp_stub(restart=True))

    orch._init_mcp_gateway.assert_not_awaited()
    assert out["stub_servers"] == []
    assert orch._cfg.mcp_gateway.stub_servers == []
