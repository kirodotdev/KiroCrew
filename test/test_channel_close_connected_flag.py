"""A restartable channel whose client was closed reads as not connected, with no stale reason.

``GatewayOrchestrator._close_channel_locked`` closes a channel's live client for every
restart and every disable. The ``<channel>_connected`` flag that client's start published
on the dashboard state describes that client, and most clients never report their own
shutdown. So the close itself has to clear the flag: ``GET /api/<channel>/config`` and
``DashboardState.channel_status`` (System > Services) read it, and would keep answering
"connected" for a channel that is off. A restart that leaves the channel off (disabled,
uncredentialed or denied) also drops ``<channel>_connect_error``, the reason its last
start failed: nothing starts that would replace it.

Faked: the client handle (only ``close()`` is asked of it) and the readiness badge, which
reads the credential store. Real: the orchestrator, every channel's hoist and descriptor,
the restart lock and generation, the config applier, and ``DashboardState.channel_status``.
"""

from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import patch

import pytest
from _hot_reload_helpers import cfg_with as _cfg_with
from _hot_reload_helpers import change as _change

from kiro_crew.channels import builtin_channel_descriptors
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.dashboard.state import DashboardState
from kiro_crew.messaging import registry
from kiro_crew.slack import gateway as gw
from kiro_crew.slack.gateway import GatewayOrchestrator
from kiro_crew.testing.wait import default_timeout

_BOOTABLE = tuple(d.channel_type for d in registry.bootable(builtin_channel_descriptors()))


class _Client:
    """A live handle: ``close()`` is all the lifecycle asks of it."""

    def __init__(self, *, fail: bool = False) -> None:
        self.closed = False
        self._fail = fail

    async def close(self) -> None:
        self.closed = True
        if self._fail:
            raise RuntimeError("close failed")


@pytest.fixture(autouse=True)
def _no_readiness_badge(_floor_monkeypatch) -> None:
    """The badge reads the credential store; nothing here is about it."""
    _floor_monkeypatch.setattr(
        GatewayOrchestrator, "_badge_unready_channels", lambda self, descs: None
    )


def _running(
    channels: tuple[str, ...], *, fail_close: bool = False
) -> tuple[GatewayOrchestrator, Any, dict[str, _Client]]:
    """An orchestrator whose dashboard state reports every one of *channels* connected."""
    cfg = KiroCrewConfig()
    with patch.object(cfg, "load_credentials", return_value={"KIROCREW_OWNER_ID": "U_OWNER"}):
        orch = GatewayOrchestrator(cfg, no_dashboard=True, no_crons=True, no_open=True)
    orch._channel_transports_started = True
    # ``__init__`` needs a session manager and a cron service; the status read and the
    # lifecycle only touch these attributes.
    state = object.__new__(DashboardState)
    state.slack_client = None
    state.slack_socket_connected = False
    state.channel_transports = {}
    clients: dict[str, _Client] = {}
    for channel in channels:
        setattr(state, f"{channel}_connected", True)
        setattr(state, f"{channel}_connect_error", "")
        clients[channel] = _Client(fail=fail_close)
    orch.dashboard_state = state
    orch._channel_handles.update(clients)
    return orch, state, clients


@pytest.mark.parametrize("channel", _BOOTABLE)
def test_a_restart_that_ends_with_the_channel_off_reads_as_not_connected(channel):
    other = next(c for c in _BOOTABLE if c != channel)
    orch, state, clients = _running((channel, other))
    cfg = _cfg_with(channel, enabled=False)
    with patch.object(cfg, "load_credentials", return_value={}):
        assert asyncio.run(orch.restart_channel(channel, cfg=cfg)) is None

    assert clients[channel].closed is True
    assert getattr(state, f"{channel}_connected") is False
    assert state.channel_status()[channel]["connected"] is False
    # Only the restarted channel: its neighbour is still up.
    assert getattr(state, f"{other}_connected") is True
    assert state.channel_status()[other]["connected"] is True


@pytest.mark.parametrize("channel", _BOOTABLE)
def test_the_inline_close_of_a_boot_key_change_clears_the_flag_before_the_reconnect(channel):
    """A save handler answers once the applier returns; the reconnect runs after that."""
    orch, state, clients = _running((channel,))
    release = asyncio.Event()

    async def hanging_restart(channel_type, *, cfg=None):
        await release.wait()

    orch.restart_channel = hanging_restart  # type: ignore[method-assign]

    async def run():
        cfg = _cfg_with(channel, enabled=False)
        await orch._on_channel_config_change(_change(cfg, f"{channel}.enabled"))
        assert clients[channel].closed is True
        assert getattr(state, f"{channel}_connected") is False
        assert state.channel_status()[channel]["connected"] is False
        release.set()
        await orch.channel_restarts_settled()

    asyncio.run(run())


def test_a_close_that_raises_still_leaves_the_channel_not_connected():
    orch, state, clients = _running(("telegram",), fail_close=True)
    cfg = _cfg_with("telegram", enabled=False)
    with patch.object(cfg, "load_credentials", return_value={}):
        assert asyncio.run(orch.restart_channel("telegram", cfg=cfg)) is None

    assert clients["telegram"].closed is True
    assert state.telegram_connected is False


def test_a_restart_that_reconnects_reports_what_the_new_start_publishes(monkeypatch):
    """The reset lands before the factory runs, so the new start's own value stands."""
    seen_by_the_factory: list[bool] = []

    async def start(orch):
        seen_by_the_factory.append(orch.dashboard_state.whatsapp_connected)
        orch.dashboard_state.whatsapp_connected = True
        return _Client()

    desc = registry.ChannelDescriptor(
        channel_type="whatsapp", start=start, boot_keys=frozenset({"enabled"})
    )
    monkeypatch.setattr(gw, "builtin_channel_descriptors", lambda: (desc,))
    monkeypatch.setattr(gw, "_channel_transport_permitted", lambda member, **_: True)
    orch, state, clients = _running(("whatsapp",))
    cfg = _cfg_with("whatsapp", enabled=True)
    with patch.object(cfg, "load_credentials", return_value={}):
        new = asyncio.run(orch.restart_channel("whatsapp", cfg=cfg))

    assert clients["whatsapp"].closed is True
    assert new is not None and new is not clients["whatsapp"]
    assert seen_by_the_factory == [False]
    assert state.whatsapp_connected is True
    assert state.channel_status()["whatsapp"]["connected"] is True


def _whatsapp_only(monkeypatch, start, *, permitted: bool = True) -> None:
    """Make WhatsApp the only bootable channel, started by *start*."""
    desc = registry.ChannelDescriptor(
        channel_type="whatsapp", start=start, boot_keys=frozenset({"enabled"})
    )
    monkeypatch.setattr(gw, "builtin_channel_descriptors", lambda: (desc,))
    monkeypatch.setattr(gw, "_channel_transport_permitted", lambda member, **_: permitted)


def _restart(orch, channel: str, cfg) -> Any:
    with patch.object(cfg, "load_credentials", return_value={}):
        return asyncio.run(orch.restart_channel(channel, cfg=cfg))


@pytest.mark.parametrize("channel", _BOOTABLE)
def test_a_channel_switched_off_drops_the_reason_its_last_start_failed(channel):
    other = next(c for c in _BOOTABLE if c != channel)
    orch, state, clients = _running((channel, other))
    setattr(state, f"{channel}_connect_error", "Unauthorized")
    setattr(state, f"{other}_connect_error", "Unauthorized")

    assert _restart(orch, channel, _cfg_with(channel, enabled=False)) is None

    assert state.channel_status()[channel] == {"connected": False, "error": ""}
    # Only the restarted channel: its neighbour keeps its own reason.
    assert state.channel_status()[other]["error"] == "Unauthorized"


@pytest.mark.parametrize("channel", _BOOTABLE)
def test_a_badged_channel_switched_off_in_settings_drops_its_badge(channel):
    """Enabled without its token, so no client ever ran: only the badge is there."""
    orch, state, _clients = _running((channel,))
    orch._channel_handles.clear()
    setattr(state, f"{channel}_connected", False)
    setattr(state, f"{channel}_connect_error", "Enabled but not started: missing TOKEN")
    saved = _cfg_with(channel, enabled=False)
    restart = orch.restart_channel

    async def restart_from_the_saved_document(channel_type, *, cfg=None):
        # The applier's restart reads the watcher's snapshot; hand it the saved one.
        return await restart(channel_type, cfg=saved)

    orch.restart_channel = restart_from_the_saved_document  # type: ignore[method-assign]

    async def run():
        with patch.object(saved, "load_credentials", return_value={}):
            await orch._on_channel_config_change(_change(saved, f"{channel}.enabled"))
            await orch.channel_restarts_settled()

    asyncio.run(run())
    assert state.channel_status()[channel] == {"connected": False, "error": ""}


def test_a_channel_denied_by_governance_drops_its_reason(monkeypatch):
    async def start(orch):
        raise AssertionError("a denied channel must not start")

    _whatsapp_only(monkeypatch, start, permitted=False)
    orch, state, _clients = _running(("whatsapp",))
    state.whatsapp_connect_error = "logged_out: scan the QR code again"
    state.whatsapp_connect_failed = True

    assert _restart(orch, "whatsapp", _cfg_with("whatsapp", enabled=True)) is None

    assert state.channel_status()["whatsapp"] == {"connected": False, "error": ""}
    # The flag that says the reason is a failure goes with it.
    assert state.whatsapp_connect_failed is False


def test_an_enabled_channel_without_its_token_is_badged_again_after_the_reason_is_dropped(
    monkeypatch,
):
    """The old reason is cleared first, then the badge names what is missing now."""
    badge = "Enabled but not started: missing TELEGRAM_BOT_TOKEN"

    def badge_unready(self, descs):
        for d in descs:
            setattr(self.dashboard_state, f"{d.channel_type}_connect_error", badge)

    monkeypatch.setattr(GatewayOrchestrator, "_badge_unready_channels", badge_unready)
    orch, state, _clients = _running(("telegram",))
    state.telegram_connect_error = "Unauthorized"

    assert _restart(orch, "telegram", _cfg_with("telegram", enabled=True)) is None

    assert state.channel_status()["telegram"] == {"connected": False, "error": badge}


@pytest.mark.parametrize("switched_on", [True, False], ids=["enabled", "disabled"])
def test_a_badge_that_cannot_run_keeps_the_reason_of_a_channel_still_switched_on(
    monkeypatch, switched_on
):
    """The badge reports it could not run: an enabled channel keeps its old reason."""
    monkeypatch.setattr(GatewayOrchestrator, "_badge_unready_channels", lambda self, descs: False)
    orch, state, _clients = _running(("telegram",))
    state.telegram_connect_error = "Unauthorized"
    state.telegram_connect_failed = True

    assert _restart(orch, "telegram", _cfg_with("telegram", enabled=switched_on)) is None

    expected = "Unauthorized" if switched_on else ""
    assert state.channel_status()["telegram"] == {"connected": False, "error": expected}
    assert state.telegram_connect_failed is switched_on


def test_a_new_start_that_fails_shows_its_own_reason(monkeypatch):
    async def start(orch):
        orch.dashboard_state.whatsapp_connect_error = "ConnectionError: network down"
        return None

    _whatsapp_only(monkeypatch, start)
    orch, state, _clients = _running(("whatsapp",))
    state.whatsapp_connect_error = "logged_out: scan the QR code again"

    assert _restart(orch, "whatsapp", _cfg_with("whatsapp", enabled=True)) is None

    assert state.channel_status()["whatsapp"] == {
        "connected": False,
        "error": "ConnectionError: network down",
    }


@pytest.mark.parametrize("returns_client", [True, False], ids=["client", "no-client"])
def test_a_start_overtaken_by_a_disable_leaves_no_reason_behind(monkeypatch, returns_client):
    """A slow start finishes after the switch-off; what it wrote does not stay."""
    started = asyncio.Event()
    release = asyncio.Event()
    late = _Client()

    async def start(orch):
        started.set()
        await release.wait()
        orch.dashboard_state.whatsapp_connected = returns_client
        orch.dashboard_state.whatsapp_connect_error = "not connected within 15s"
        orch.dashboard_state.whatsapp_connect_failed = True
        return late if returns_client else None

    _whatsapp_only(monkeypatch, start)
    orch, state, _clients = _running(("whatsapp",))
    state.whatsapp_connect_failed = False
    on = _cfg_with("whatsapp", enabled=True)
    off = _cfg_with("whatsapp", enabled=False)

    async def run():
        with (
            patch.object(on, "load_credentials", return_value={}),
            patch.object(off, "load_credentials", return_value={}),
        ):
            slow = asyncio.create_task(orch.restart_channel("whatsapp", cfg=on))
            await asyncio.wait_for(started.wait(), default_timeout())
            assert await orch.restart_channel("whatsapp", cfg=off) is None
            release.set()
            assert await asyncio.wait_for(slow, default_timeout()) is None

    asyncio.run(run())
    assert state.channel_status()["whatsapp"] == {"connected": False, "error": ""}
    assert state.whatsapp_connect_failed is False
    assert "whatsapp" not in orch._channel_handles
    assert late.closed is returns_client
