"""The state the hub reports for a crew while its token is still being minted."""

from __future__ import annotations

import asyncio

import pytest
from closed_peer_helpers import refused_peer_connects  # noqa: F401
from instances_helpers import _FakeTunnel, _patch_port_probe, _State

from kiro_crew.testing.wait import await_until

pytestmark = pytest.mark.usefixtures("refused_peer_connects")


def _mgr(reg, monkeypatch, mint):
    from kiro_crew.instances.ssh_tunnel_manager import SshTunnelManager

    _patch_port_probe(monkeypatch)
    return SshTunnelManager(reg, mint_token=mint, tunnel_factory=_FakeTunnel)


def _gated_mgr(reg, monkeypatch, release: asyncio.Event, entered: asyncio.Event):
    async def gated_mint(
        host,
        *,
        remote_bin="",
        ttl="20h",
        remote_port=None,
        embed_parent_port=None,
        embed_forward_port=None,
        timeout_secs=None,
    ):
        entered.set()
        await release.wait()
        return "TOK"

    return _mgr(reg, monkeypatch, gated_mint)


def _registry(tmp_path, **row):
    from kiro_crew.instances.registry import InstancesRegistry

    reg = InstancesRegistry(path=tmp_path / "instances.json")
    reg.add(name="CD", ssh_host="cd-1-alias", instance_id="cd-1", remote_port=7900, **row)
    return reg


class TestReportedStateDuringMint:
    @pytest.mark.asyncio
    async def test_crew_is_not_reported_connected_before_its_token_is_stored(
        self, tmp_path, monkeypatch
    ):
        from kiro_crew.dashboard.handlers_instances_gate import _status_for
        from kiro_crew.instances.ssh_tunnel_manager import TunnelState

        reg = _registry(tmp_path)
        release, entered = asyncio.Event(), asyncio.Event()
        mgr = _gated_mgr(reg, monkeypatch, release, entered)
        state = _State(reg, manager=mgr)

        connect = asyncio.ensure_future(mgr.connect("cd-1"))
        try:
            await await_until(entered, what="the token mint to start")
            assert mgr._tokens.get("cd-1", "") == ""
            assert _status_for(state, "cd-1")["state"] == "connecting"
            # The forward itself is up all the while, and the manager says so;
            # only what the dashboard reports differs.
            assert mgr.status("cd-1").state is TunnelState.CONNECTED
        finally:
            release.set()
            await await_until(connect, what="connect to finish")
            await mgr.shutdown()

    @pytest.mark.asyncio
    async def test_crew_is_reported_connected_once_its_token_is_stored(self, tmp_path, monkeypatch):
        from kiro_crew.dashboard.handlers_instances_gate import _status_for

        reg = _registry(tmp_path)
        release, entered = asyncio.Event(), asyncio.Event()
        release.set()
        mgr = _gated_mgr(reg, monkeypatch, release, entered)
        state = _State(reg, manager=mgr)

        try:
            await await_until(asyncio.ensure_future(mgr.connect("cd-1")), what="connect to finish")
            assert _status_for(state, "cd-1")["state"] == "connected"
        finally:
            await mgr.shutdown()

    @pytest.mark.asyncio
    async def test_headless_crew_is_reported_connected_without_a_token(self, tmp_path, monkeypatch):
        from kiro_crew.dashboard.handlers_instances_gate import _status_for

        reg = _registry(tmp_path, provisioner_id="microvm")
        release, entered = asyncio.Event(), asyncio.Event()
        mgr = _gated_mgr(reg, monkeypatch, release, entered)
        state = _State(reg, manager=mgr)

        try:
            await await_until(asyncio.ensure_future(mgr.connect("cd-1")), what="connect to finish")
            assert not entered.is_set()
            assert _status_for(state, "cd-1")["state"] == "connected"
        finally:
            release.set()
            await mgr.shutdown()

    @pytest.mark.asyncio
    async def test_a_connect_cancelled_mid_mint_reads_connecting_until_a_later_store(
        self, tmp_path, monkeypatch
    ):
        from kiro_crew.dashboard.handlers_instances_gate import _status_for
        from kiro_crew.instances.ssh_tunnel_manager import TunnelState

        reg = _registry(tmp_path)
        release, entered = asyncio.Event(), asyncio.Event()
        mgr = _gated_mgr(reg, monkeypatch, release, entered)
        state = _State(reg, manager=mgr)

        connect = asyncio.ensure_future(mgr.connect("cd-1"))
        try:
            await await_until(entered, what="the token mint to start")
            connect.cancel()
            with pytest.raises(asyncio.CancelledError):
                await connect
            # The forward outlived the cancelled connect with no credential.
            assert mgr.status("cd-1").state is TunnelState.CONNECTED
            assert _status_for(state, "cd-1")["state"] == "connecting"
            # The re-mint the connect handler runs on a tokenless crew.
            release.set()
            assert await mgr.refresh_token("cd-1") == "TOK"
            assert _status_for(state, "cd-1")["state"] == "connected"
        finally:
            release.set()
            await mgr.shutdown()

    @pytest.mark.asyncio
    async def test_a_connected_crew_with_no_stored_token_reads_connecting(
        self, tmp_path, monkeypatch
    ):
        from kiro_crew.dashboard.handlers_instances_gate import _status_for

        reg = _registry(tmp_path)
        release, entered = asyncio.Event(), asyncio.Event()
        release.set()
        mgr = _gated_mgr(reg, monkeypatch, release, entered)
        state = _State(reg, manager=mgr)

        try:
            await await_until(asyncio.ensure_future(mgr.connect("cd-1")), what="connect to finish")
            # The report is derived from the token store on each read, whatever
            # emptied it: the forward stays up, the credential is gone.
            mgr._tokens.pop("cd-1")
            assert _status_for(state, "cd-1")["state"] == "connecting"
        finally:
            await mgr.shutdown()
