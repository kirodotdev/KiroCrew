"""``SshTunnelManager.restart_in_progress``: the window of a restart this hub runs.

The sidebar's poll routes read it to answer a crew that does not answer
``proxy_peer_restarting``; the routes' half is in ``test_remote_crew_peer_slots.py``
and ``test_instances_proxy_handler.py``.
"""

from __future__ import annotations

import asyncio

import pytest

from kiro_crew.testing.wait import async_wait_until, await_until


def _manager(tmp_path, back: asyncio.Event):
    """A real manager whose crew answers ``/api/version`` only once *back* is set."""
    from kiro_crew.instances.registry import InstancesRegistry
    from kiro_crew.instances.ssh_tunnel_manager import SshTunnelManager

    reg = InstancesRegistry(path=tmp_path / "instances.json")

    async def _no_mint(*_a, **_k):
        raise AssertionError("a restart never mints a token")

    mgr = SshTunnelManager(reg, base_port=53810, mint_token=_no_mint)

    async def _peer_capability(iid, path):
        if path == "/api/status":
            return True, {}
        if not back.is_set():
            return False, {"code": "capability_peer_not_connected"}
        return True, {"version": "0.9.1"}

    mgr.peer_capability = _peer_capability
    mgr._remote_update_verify_secs = 600.0
    mgr._remote_update_verify_interval_secs = 0.0
    reg.add(name="Box", ssh_host="box-alias", instance_id="box")
    return mgr


def _runner(monkeypatch, *answers, hold: asyncio.Event | None = None) -> asyncio.Event:
    """Answer each remote ``kirocrew`` call from *answers*; the returned event marks a call."""
    from kiro_crew.instances import ssh_tunnel_manager as stm

    pending = list(answers)
    entered = asyncio.Event()

    async def _ssh(host, sub, **kwargs):
        entered.set()
        if hold is not None:
            await hold.wait()
        return pending.pop(0)

    monkeypatch.setattr(stm, "run_remote_kirocrew", _ssh)
    return entered


@pytest.mark.asyncio
class TestRestartWindow:
    async def test_a_plain_restart_holds_until_the_crew_answers_again(self, tmp_path, monkeypatch):
        """From the command's start until the crew answers, not until the command returns:
        a service-managed crew's restart returns before its new gateway serves."""
        back = asyncio.Event()
        mgr = _manager(tmp_path, back)
        hold = asyncio.Event()
        entered = _runner(monkeypatch, (0, ""), hold=hold)

        restart = asyncio.create_task(mgr.restart_remote("box"))
        await await_until(entered, what="the restart command started")
        during = mgr.restart_in_progress("box")
        hold.set()
        assert (await await_until(restart, what="restart_remote"))["ok"] is True
        after_command = mgr.restart_in_progress("box")
        back.set()
        await async_wait_until(lambda: not mgr.restart_in_progress("box"))

        assert (during, after_command) == (True, True)
        await mgr.shutdown()

    async def test_a_restart_that_did_not_happen_holds_nothing(self, tmp_path, monkeypatch):
        """A busy crew restarted nothing, so a poll failing after it is a real failure."""
        from kiro_crew.cli_restart_idle import busy_marker

        mgr = _manager(tmp_path, asyncio.Event())
        _runner(monkeypatch, (75, busy_marker(1, 0)))

        busy = await mgr.restart_remote("box")

        assert busy["code"] == "busy"
        assert mgr.restart_in_progress("box") is False
        await mgr.shutdown()

    async def test_an_update_job_reads_as_restarting_through_its_version_check(
        self, tmp_path, monkeypatch
    ):
        back = asyncio.Event()
        mgr = _manager(tmp_path, back)
        _runner(monkeypatch, (0, ""), (0, ""))

        await mgr.start_remote_update("box")
        await async_wait_until(
            lambda: (mgr.remote_update_job("box") or {}).get("phase") == "verifying"
        )
        verifying = mgr.restart_in_progress("box")
        back.set()
        await async_wait_until(lambda: mgr.remote_update_job("box")["state"] != "running")

        assert verifying is True
        assert mgr.restart_in_progress("box") is False
        await mgr.shutdown()
