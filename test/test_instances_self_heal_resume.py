"""Self-heal resumes after a dashboard connect supersedes it and then fails.

A connect landing mid-rebuild stands the recovery down. When that connect fails,
its tunnel is popped, so the recovery resumes from the registry row rather than
leaving the crew to the dashboard's own backoff, and stands down again only for
a newer connect, a disconnect, a crew that is disabled, cloud-stopped or chained,
or a recorded port another row records or a hop lease covers.
"""

from __future__ import annotations

import asyncio

import pytest
from closed_peer_helpers import refused_peer_connects  # noqa: F401
from instances_helpers import _FakeTunnel, _patch_port_probe

from kiro_crew.testing.wait import await_until

pytestmark = pytest.mark.usefixtures("refused_peer_connects")


class _Rig:
    """A manager whose first recovery parks inside tier 1's ``old.stop()``.

    ``fail_starts`` fails that many tunnel starts, newest first, so the test
    decides which connect or rebuild finds the host down; ``starts`` counts the
    forwards that dialled. ``gate`` holds the resumed recovery in its backoff
    until the test releases it.
    """

    def __init__(self, tmp_path, monkeypatch):
        from kiro_crew.instances.registry import InstancesRegistry
        from kiro_crew.instances.ssh_tunnel_manager import SshTunnelManager

        _patch_port_probe(monkeypatch)
        self.arm = asyncio.Event()
        self.parked = asyncio.Event()
        self.release = asyncio.Event()
        self.gate = asyncio.Event()
        self.resumed = asyncio.Event()
        self.fail_starts = 0
        self.starts = 0
        rig = self

        class _Tunnel(_FakeTunnel):
            async def start(self):
                rig.starts += 1
                if rig.fail_starts > 0:
                    rig.fail_starts -= 1
                    self.start_result = False
                return await super().start()

            async def stop(self):
                if rig.arm.is_set():
                    rig.arm.clear()
                    rig.parked.set()
                    await await_until(rig.release, what="the test releasing the rebuild")
                await super().stop()

        self.tunnel_cls = _Tunnel

        def factory(*a, **k):
            return _Tunnel(*a, **k)

        async def mint(host, **_kw):
            return "TOK"

        self.reg = InstancesRegistry(path=tmp_path / "instances.json")
        self.mgr = SshTunnelManager(
            self.reg, base_port=53900, mint_token=mint, tunnel_factory=factory
        )
        self.mgr._recover_backoff_max = 0.0
        original = self.mgr._recover_after

        async def gated_recover_after(instance_id, delay):
            # Every scheduled attempt parks here in place of its backoff: the exit
            # seam's own first one and each resumed one. A recovery the test drives
            # through ``_recover`` directly does not pass through it.
            rig.resumed.set()
            await await_until(rig.gate, what="the test releasing the resumed recovery")
            await original(instance_id, 0.0)

        monkeypatch.setattr(self.mgr, "_recover_after", gated_recover_after)

    async def connect_then_park_a_recovery(self) -> asyncio.Task:  # type: ignore[type-arg]
        from kiro_crew.instances.ssh_tunnel_manager import TunnelState

        self.reg.add(name="CD", ssh_host="cd-1-alias", instance_id="cd-1")
        await self.mgr.connect("cd-1")
        self.mgr._tunnels["cd-1"].status.state = TunnelState.ERROR
        self.arm.set()
        recovery = asyncio.create_task(self.mgr._recover("cd-1"))
        await await_until(self.parked, what="the rebuild parking")
        return recovery

    async def drain_recoveries(self) -> None:
        """Await every recovery task for cd-1, and the ones those schedule, to its end.

        A task schedules its successor before it finishes, so each round sees the
        next one; a bucket entry whose done-callback has not run yet is already done.
        """
        for _ in range(8):
            pending = [t for t in self.mgr._recovery_by_instance.get("cd-1", ()) if not t.done()]
            if not pending:
                return
            await await_until(
                asyncio.gather(*pending, return_exceptions=True),
                what="the recovery tasks finishing",
            )
        assert all(
            t.done() for t in self.mgr._recovery_by_instance.get("cd-1", ())
        ), "recovery tasks for cd-1 kept scheduling successors"


@pytest.fixture
def rig(tmp_path, monkeypatch):
    return _Rig(tmp_path, monkeypatch)


@pytest.mark.asyncio
async def test_a_superseding_connect_that_fails_resumes_self_heal(rig):
    """The host is down: the dashboard connect that superseded the rebuild fails
    and pops its tunnel. The recovery resumes from the row and reconnects once
    the host answers again."""
    from kiro_crew.instances.ssh_tunnel_manager import TunnelState

    recovery = await rig.connect_then_park_a_recovery()
    rig.fail_starts = 1
    failed = await rig.mgr.connect("cd-1")
    assert failed.state == TunnelState.ERROR
    assert "cd-1" not in rig.mgr._tunnels

    rig.release.set()
    await await_until(recovery, what="the superseded recovery finishing")
    await await_until(rig.resumed, what="self-heal resuming")

    # The host is back by the time the backoff ends.
    rig.gate.set()
    await rig.drain_recoveries()

    assert rig.mgr.status("cd-1").state == TunnelState.CONNECTED
    assert rig.reg.get("cd-1").was_connected is True


@pytest.mark.asyncio
@pytest.mark.parametrize("park_in", ["mint", "rebuild"])
async def test_a_connect_that_fails_during_tier_2_resumes_self_heal(rig, monkeypatch, park_in):
    """Tier 1 found the host down, and tier 2 is re-minting (or rebuilding) when
    the dashboard connect lands and fails. Tier 2 stands down for it the way
    tier 1 does, so the recovery resumes instead of ending."""
    from kiro_crew.instances.ssh_tunnel_manager import TunnelState

    rig.reg.add(name="CD", ssh_host="cd-1-alias", instance_id="cd-1")
    await rig.mgr.connect("cd-1")
    rig.mgr._tunnels["cd-1"].status.state = TunnelState.ERROR
    mint_for = rig.mgr._mint_for

    async def tier_2_mint(inst, params):
        if park_in == "rebuild":
            rig.arm.set()  # the rebuild right after this parks in its ``old.stop()``
        else:
            rig.parked.set()
            await await_until(rig.release, what="the test releasing the mint")
        return await mint_for(inst, params)

    monkeypatch.setattr(rig.mgr, "_mint_for", tier_2_mint)
    rig.fail_starts = 1
    recovery = asyncio.create_task(rig.mgr._recover("cd-1"))
    await await_until(rig.parked, what=f"tier 2's {park_in} parking")
    monkeypatch.setattr(rig.mgr, "_mint_for", mint_for)
    rig.fail_starts = 1
    failed = await rig.mgr.connect("cd-1")
    assert failed.state == TunnelState.ERROR
    assert "cd-1" not in rig.mgr._tunnels

    rig.release.set()
    await await_until(recovery, what="the superseded recovery finishing")
    await await_until(rig.resumed, what="self-heal resuming")
    rig.gate.set()
    await rig.drain_recoveries()

    assert rig.mgr.status("cd-1").state == TunnelState.CONNECTED
    assert rig.reg.get("cd-1").was_connected is True


@pytest.mark.asyncio
async def test_a_connect_that_fails_during_the_backoff_leaves_the_recovery_running(rig):
    """The exit seam's recovery is still in its backoff when the dashboard
    connect lands and fails. The recovery finds no tunnel but an open outage
    and the intent still set, so it runs from the row instead of reading the
    crew as disconnected."""
    from kiro_crew.instances.ssh_tunnel_manager import TunnelState

    rig.reg.add(name="CD", ssh_host="cd-1-alias", instance_id="cd-1")
    await rig.mgr.connect("cd-1")
    rig.mgr._tunnels["cd-1"].status.state = TunnelState.ERROR
    rig.mgr._on_tunnel_exit("cd-1")
    await await_until(rig.resumed, what="the exit seam's recovery reaching its backoff")

    rig.fail_starts = 1
    failed = await rig.mgr.connect("cd-1")
    assert failed.state == TunnelState.ERROR
    assert "cd-1" not in rig.mgr._tunnels

    rig.gate.set()
    await rig.drain_recoveries()

    assert rig.mgr.status("cd-1").state == TunnelState.CONNECTED
    assert rig.reg.get("cd-1").was_connected is True


@pytest.mark.asyncio
async def test_a_disconnect_during_the_resume_backoff_stops_it(rig):
    """A Disconnect while the resumed recovery waits out its backoff ends it:
    the row carries no intent and the generation has moved."""
    recovery = await rig.connect_then_park_a_recovery()
    rig.fail_starts = 1
    await rig.mgr.connect("cd-1")
    rig.release.set()
    await await_until(recovery, what="the superseded recovery finishing")
    await await_until(rig.resumed, what="self-heal resuming")
    starts = rig.starts

    await rig.mgr.disconnect("cd-1")
    rig.gate.set()
    await rig.drain_recoveries()

    assert rig.starts == starts, "the resumed recovery rebuilt a crew the user turned off"
    assert "cd-1" not in rig.mgr._tunnels
    assert rig.reg.get("cd-1").was_connected is False


@pytest.mark.asyncio
@pytest.mark.parametrize("flag", ["disabled", "cloud_stopped"])
async def test_a_disabled_or_cloud_stopped_crew_is_not_resumed(rig, flag):
    """The row is re-read when the backoff ends, the way the startup revive
    reads it: a crew turned off or whose machine was stopped keeps its intent
    but gets no rebuild."""
    recovery = await rig.connect_then_park_a_recovery()
    rig.fail_starts = 1
    await rig.mgr.connect("cd-1")
    rig.release.set()
    await await_until(recovery, what="the superseded recovery finishing")
    await await_until(rig.resumed, what="self-heal resuming")
    starts = rig.starts

    rig.reg.update("cd-1", **{flag: True})
    rig.gate.set()
    await rig.drain_recoveries()

    assert rig.starts == starts, f"the resumed recovery rebuilt a {flag} crew"
    assert "cd-1" not in rig.mgr._tunnels
    assert rig.reg.get("cd-1").was_connected is True


@pytest.mark.asyncio
async def test_a_live_superseding_connect_leaves_no_second_loop(rig):
    """The connect that superseded the rebuild succeeded: it owns the crew, and
    the recovery schedules nothing."""
    from kiro_crew.instances.ssh_tunnel_manager import TunnelState

    recovery = await rig.connect_then_park_a_recovery()
    live = await rig.mgr.connect("cd-1")
    assert live.state == TunnelState.CONNECTED
    live_tunnel = rig.mgr._tunnels["cd-1"]
    starts = rig.starts

    rig.release.set()
    await await_until(recovery, what="the superseded recovery finishing")
    await rig.drain_recoveries()

    assert not rig.resumed.is_set()
    assert not rig.mgr._recovery_by_instance.get("cd-1")
    assert rig.mgr._tunnels["cd-1"] is live_tunnel
    assert rig.starts == starts


@pytest.mark.asyncio
async def test_a_newer_connect_during_the_resume_backoff_wins(rig):
    """A connect that lands and succeeds while the resumed recovery waits is the
    newer generation: the recovery stands down instead of rebuilding over it."""
    from kiro_crew.instances.ssh_tunnel_manager import TunnelState

    recovery = await rig.connect_then_park_a_recovery()
    rig.fail_starts = 1
    await rig.mgr.connect("cd-1")
    rig.release.set()
    await await_until(recovery, what="the superseded recovery finishing")
    await await_until(rig.resumed, what="self-heal resuming")

    live = await rig.mgr.connect("cd-1")
    assert live.state == TunnelState.CONNECTED
    live_tunnel = rig.mgr._tunnels["cd-1"]
    starts = rig.starts

    rig.gate.set()
    await rig.drain_recoveries()

    assert rig.mgr._tunnels["cd-1"] is live_tunnel
    assert rig.starts == starts


@pytest.mark.asyncio
async def test_a_resumed_recovery_counts_against_the_same_attempt_cap(rig, monkeypatch):
    """The resumed attempt is the next one of the same outage: past the cap it
    hands the crew to diagnosis like any other, and the later give-up cycle is
    what reconnects it."""
    from kiro_crew.instances import ssh_tunnel_manager_self_heal as heal
    from kiro_crew.instances.ssh_tunnel_manager import TunnelState

    monkeypatch.setattr(heal, "_GIVE_UP_RETRY_SECS", 0.0)
    recovery = await rig.connect_then_park_a_recovery()
    # The parked attempt is the last one the cap allows.
    rig.mgr._recover_attempts["cd-1"] = rig.mgr._max_recovery
    rig.fail_starts = 1
    await rig.mgr.connect("cd-1")
    rig.release.set()
    await await_until(recovery, what="the superseded recovery finishing")
    await await_until(rig.resumed, what="self-heal resuming")
    assert rig.mgr._recover_attempts["cd-1"] == rig.mgr._max_recovery

    diagnosed: list[str] = []
    monkeypatch.setattr(rig.mgr, "_schedule_diagnosis", diagnosed.append)
    rig.gate.set()
    await rig.drain_recoveries()

    assert diagnosed == ["cd-1"], "the resumed recovery rebuilt past the attempt cap"
    assert rig.mgr.status("cd-1").state == TunnelState.CONNECTED


@pytest.mark.asyncio
async def test_a_chained_crew_is_not_run_from_the_row(rig, caplog):
    """A chained crew's connect refuses a forward on its cycle guard and its
    far-end identity check; self-heal runs neither, so with no forward tracked it
    schedules nothing rather than store the carried token on an unverified hop."""
    import logging
    import time

    rig.reg.add(name="Parent", ssh_host="cd-1-alias", instance_id="cd-1")
    await rig.mgr.connect("cd-1")
    rig.reg.add(
        name="Chained",
        ssh_host="ch-1-host",
        instance_id="ch-1",
        via_instance_id="cd-1",
        via_remote_port=53999,
        via_remote_id="peer-id",
    )
    rig.reg.update("ch-1", was_connected=True, local_port=53901)
    rig.mgr._recover_since["ch-1"] = time.monotonic()
    starts = rig.starts

    with caplog.at_level(logging.INFO, logger="kiro_crew.instances.ssh_tunnel_manager"):
        await rig.mgr._recover("ch-1")

    assert "Self-heal for ch-1 not run: the crew is chained" in caplog.text
    assert rig.starts == starts
    assert "ch-1" not in rig.mgr._tunnels
    assert not rig.mgr._recovery_by_instance.get("ch-1")


@pytest.mark.asyncio
@pytest.mark.parametrize("hold", ["shared", "lent"])
async def test_a_recorded_port_connect_would_not_reuse_is_not_run_from_the_row(rig, caplog, hold):
    """Another row records the crew's port, or a hop lease still covers it: connect
    would take a fresh port, so a recovery with no forward tracked does not bind it."""
    import logging
    import time

    rig.reg.add(name="CD", ssh_host="cd-1-alias", instance_id="cd-1")
    rig.reg.update("cd-1", was_connected=True, local_port=53901)
    if hold == "shared":
        rig.reg.add(name="Other", ssh_host="other-alias", instance_id="other-1")
        rig.reg.update("other-1", local_port=53901)
    else:
        rig.reg.lend_hop(53901, time.time() + 600)
    rig.mgr._recover_since["cd-1"] = time.monotonic()

    with caplog.at_level(logging.INFO, logger="kiro_crew.instances.ssh_tunnel_manager"):
        await rig.mgr._recover("cd-1")

    assert "Self-heal for cd-1 not run: its recorded port is shared or lent" in caplog.text
    assert rig.starts == 0
    assert "cd-1" not in rig.mgr._tunnels


@pytest.mark.asyncio
async def test_a_child_dying_during_shutdown_schedules_no_recovery_from_the_row(rig):
    """shutdown() clears every outage window before it stops the tunnels, but a
    child that dies while those stops run reaches the exit seam afterwards. With
    the registry hints left intact for the next start, that seam must schedule
    nothing: a recovery past shutdown's cancel loop would run from the row."""
    from kiro_crew.instances.ssh_tunnel_manager import TunnelState

    rig.reg.add(name="CD", ssh_host="cd-1-alias", instance_id="cd-1")
    await rig.mgr.connect("cd-1")
    stopped_during_shutdown = asyncio.Event()

    async def stop_and_exit(self):
        self.status.state = TunnelState.STOPPED
        if not stopped_during_shutdown.is_set():
            stopped_during_shutdown.set()
            rig.mgr._on_tunnel_exit("cd-1")

    rig.tunnel_cls.stop = stop_and_exit
    await rig.mgr.shutdown()
    assert stopped_during_shutdown.is_set()
    rig.gate.set()
    await rig.drain_recoveries()

    assert "cd-1" not in rig.mgr._tunnels
    assert rig.starts == 1, "a recovery ran from the row after shutdown"
    assert rig.reg.get("cd-1").was_connected is True


@pytest.mark.asyncio
async def test_a_rebuild_leaves_a_newer_live_connect_alone(rig):
    """A rebuild whose generation has already moved stops nothing: the live
    tunnel it would have read as ``old`` belongs to a newer connect."""
    from kiro_crew.instances.ssh_tunnel_manager import TunnelState, _RecoverySuperseded

    rig.reg.add(name="CD", ssh_host="cd-1-alias", instance_id="cd-1")
    await rig.mgr.connect("cd-1")
    live = rig.mgr._tunnels["cd-1"]
    inst = rig.reg.get("cd-1")
    params = rig.mgr._resolve_transport(inst)
    stale = rig.mgr._tunnel_epoch["cd-1"] - 1

    with pytest.raises(_RecoverySuperseded):
        await rig.mgr._rebuild(inst, params, live.status.local_port, expected_epoch=stale)

    assert rig.mgr._tunnels["cd-1"] is live
    assert live.status.state == TunnelState.CONNECTED
