"""What a pool does on a runner once a lease there ends for good: purge and retire.

A lease's pool says it with ``cleanup`` (``purge`` and ``retire_runners``, both on
by default). The server sends ``purge`` with ``lease_end`` and, in an autoscaled
pool, retires the runner: it takes no other lease, is told to exit, and once idle
its token stops working and the scaler is told to end its machine. A release into
a hold changes nothing on the runner.
Spec: ``docs/system-specs/modules/kirocrew-server.md`` section 4, Runner pools.
"""

from __future__ import annotations

import shlex
import sys
from pathlib import Path
from typing import Any

import aiohttp
import pytest
from kirocrew_server_pool_helpers import LINUX, World, enroll_token, pool_of, world

from kiro_crew import platform_compat
from kiro_crew.kirocrew_server import ids
from kiro_crew.kirocrew_server.pools import model, scaler
from kiro_crew.kirocrew_server.pools.leases import RETIRED_KEEP_SECONDS
from kiro_crew.kirocrew_server.pools.scaler import AsgTarget
from kiro_crew.kirocrew_server.sandboxes.runner_agent import RunnerAgent, RunnerState
from kiro_crew.kirocrew_server.sandboxes.runner_lease_purge import LeasePurge
from kiro_crew.kirocrew_server.sandboxes.runner_pool_agent import (
    LEASES_ONLY_ENGINE,
    LeaseWorkspaces,
    lease_command_argv,
)

LEASE = "l-" + "a" * ids.SHORT_ID_CHARS
SUFFIX = LEASE[2:]
AUTOSCALED = {"everyone": True, "autoscale": {"max": 3}, "hold": {"minutes": 30}}


def _agent(w: World, state_dir: Path, token: str) -> RunnerAgent:
    return RunnerAgent(
        server=str(w.client.make_url("")).rstrip("/"),
        token=token,
        name="i-0123456789abcdef0",
        labels=[],
        capacity=2,
        state_dir=state_dir,
        engine=LEASES_ONLY_ENGINE,
        facts=LINUX,
    )


async def _lease(w: World, pool_id: str) -> dict[str, Any]:
    status, body, _ = await w.ada.post("/api/v1/leases", {"kind": "workspace", "pools": [pool_id]})
    assert status == 201, body
    return dict(body["lease"])


async def _scale(w: World, pool_id: str) -> dict[str, Any]:
    _s, scale, _ = await w.admin.post(f"/api/v1/admin/pools/{pool_id}/tokens", {"kind": "scale"})
    async with w.client.get(
        f"/runner/v1/pools/{pool_id}/scale",
        headers={"Authorization": f"Bearer {scale['secret']}"},
    ) as response:
        assert response.status == 200
        return dict(await response.json())


def test_cleanup_is_on_by_default_and_retires_only_where_an_autoscaler_replaces() -> None:
    settings = model.parse_settings({})
    assert settings.cleanup == model.CleanupSettings(purge=True, retire_runners=True)
    assert settings.to_public()["cleanup"] == {"purge": True, "retire_runners": True}
    assert not settings.retires_runners  # a fixed pool: nothing would start the next one
    assert model.parse_settings({"autoscale": {"max": 2}}).retires_runners
    assert not model.parse_settings(
        {"isolation": "ephemeral", "autoscale": {"max": 2}}
    ).retires_runners
    off = model.parse_settings({"autoscale": {"max": 2}, "cleanup": {"retire_runners": False}})
    assert not off.retires_runners and off.cleanup.purge
    with pytest.raises(model.PoolError) as caught:
        model.parse_settings({"cleanup": {"purge": "yes"}})
    assert caught.value.field == "cleanup.purge"


@pytest.mark.asyncio
async def test_a_hold_ending_purges_and_retires_the_runner_and_the_scaler_ends_it(
    tmp_path: Path,
) -> None:
    async with world(tmp_path) as w:
        pool = await pool_of(w, **AUTOSCALED)
        token = await enroll_token(w, pool["id"])
        state = tmp_path / "state"
        agent = _agent(w, state, token["secret"])
        async with aiohttp.ClientSession() as http:
            await agent.register(http)
            lease = await _lease(w, pool["id"])
            await agent.cycle(http, wait=0)
            folder = agent.workspaces.path(lease["id"])
            assert folder.is_dir()

            # Idle release and the hold: the runner and its folder stay.
            w.pass_time(31 * 60)
            await agent.cycle(http, wait=0)  # seen, so not lost
            w.leases.sweep()
            _s, body, _ = await w.ada.get(f"/api/v1/leases/{lease['id']}")
            assert body["lease"]["state"] == "held"
            await agent.cycle(http, wait=0)
            assert folder.is_dir() and not agent.retiring
            runner = w.ctx.store.runner(agent.runner_id)
            assert runner is not None and not runner.retiring and not runner.draining

            # The hold ends: lease_end carries the purge and the runner retires.
            w.pass_time(31 * 60)
            await agent.cycle(http, wait=0)
            w.leases.sweep()
            queued = w.ctx.store.claim_work(agent.runner_id)
            assert [(i.action, i.payload.get("purge")) for i in queued] == [("lease_end", True)]
            w.ctx.store.reclaim_lost_work(agent.runner_id, w.clock.now + 1, 3)
            runner = w.ctx.store.runner(agent.runner_id)
            assert runner is not None and runner.retiring and runner.draining
            await agent.cycle(http, wait=0)
            assert agent.retiring and agent._done()
            assert not folder.parent.exists()

            # Idle and its end reported: its token stops working.
            assert w.leases.sweep()["retired"] == 1
            runner = w.ctx.store.runner(agent.runner_id)
            assert runner is not None and runner.status == "retired"
            status, _b = await w.runner_call("/runner/v1/poll", agent._runner_token, {"wait": 0})
            assert status == 401
            demand = await _scale(w, pool["id"])
            assert demand["retired_names"] == ["i-0123456789abcdef0"]

            # It exits cleanly and a restart on the same machine serves nothing.
            assert await agent.run(http) == 0
            assert RunnerState(state).retired(agent.server)
            assert RunnerState(state).load(agent.server) is None
            again = _agent(w, state, token["secret"])
            assert await again.run(http) == 0
            assert again.runner_id == ""

        w.pass_time(RETIRED_KEEP_SECONDS + 1)
        w.leases.sweep()
        assert w.ctx.store.runner(agent.runner_id) is None
    actions = [e.action for e in w.ctx.store.audit_entries()]
    assert "runner.retire" in actions and "runner.retired" in actions


@pytest.mark.asyncio
async def test_a_pool_that_turns_cleanup_off_keeps_its_runner(tmp_path: Path) -> None:
    async with world(tmp_path) as w:
        pool = await pool_of(w, **AUTOSCALED, cleanup={"purge": False, "retire_runners": False})
        assert pool["settings"]["cleanup"] == {"purge": False, "retire_runners": False}
        token = await enroll_token(w, pool["id"])
        runner = await w.enroll(token["secret"], "linux-1", LINUX)
        lease = await _lease(w, pool["id"])
        await w.ada.request("DELETE", f"/api/v1/leases/{lease['id']}")
        work = (await w.poll(runner["runner_token"]))["work"]
        assert [(i["action"], i["payload"]) for i in work] == [
            ("lease_end", {"lease_id": lease["id"]})
        ]
        answer = await w.poll(runner["runner_token"])
        assert "retire" not in answer and answer["draining"] is False


@pytest.mark.asyncio
async def test_a_fixed_pool_purges_but_never_retires_its_runner(tmp_path: Path) -> None:
    async with world(tmp_path) as w:
        pool = await pool_of(w, everyone=True)
        token = await enroll_token(w, pool["id"])
        runner = await w.enroll(token["secret"], "linux-1", LINUX)
        lease = await _lease(w, pool["id"])
        await w.ada.request("DELETE", f"/api/v1/leases/{lease['id']}")
        work = (await w.poll(runner["runner_token"]))["work"]
        end = [i for i in work if i["action"] == "lease_end"]
        assert end and end[0]["payload"] == {"lease_id": lease["id"], "purge": True}
        stored = w.ctx.store.runner(runner["runner_id"])
        assert stored is not None and not stored.retiring and not stored.draining


@pytest.mark.asyncio
async def test_the_scaler_ends_each_retired_instance_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[str, ...]] = []

    async def fake_aws(*args: str) -> None:
        calls.append(args)

    monkeypatch.setattr(scaler, "_aws", fake_aws)
    target = AsgTarget("runners")
    demand = {
        "desired_runners": 1,
        "protected_names": ["i-00000000000000001"],
        "retired_names": ["i-00000000000000002", "not-an-instance"],
    }
    await target.apply(demand)
    await target.apply(demand)
    ended = [c for c in calls if c[1] == "terminate-instance-in-auto-scaling-group"]
    assert ended == [
        (
            "autoscaling",
            "terminate-instance-in-auto-scaling-group",
            "--instance-id",
            "i-00000000000000002",
            "--should-decrement-desired-capacity",
        )
    ]


def test_every_lease_container_carries_its_lease_label(tmp_path: Path) -> None:
    argv = lease_command_argv(
        "make", tmp_path, engine="/usr/bin/docker", image="builder:1", lease_id="l-abc"
    )
    assert argv[argv.index("--label") + 1] == "kirocrew.lease=l-abc"


@pytest.mark.skipif(sys.platform == "win32", reason="a shell-script stand-in for the engine")
@pytest.mark.asyncio
async def test_a_purge_removes_every_lease_container_with_its_volumes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    log = tmp_path / "engine.log"
    engine = tmp_path / "engine"
    engine.write_text(
        f'#!/bin/sh\necho "$@" >> {shlex.quote(str(log))}\n'
        'if [ "$1" = ps ]; then case "$4" in label=*) echo c1; echo c2;; *) echo c2;; esac; fi\n',
        encoding="utf-8",
    )
    engine.chmod(0o755)
    purge = LeasePurge(LEASE, engine=str(engine), image="builder:1")
    assert await purge.containers() == 2
    lines = log.read_text(encoding="utf-8").splitlines()
    assert lines[:3] == [
        f"ps -aq --filter label=kirocrew.lease={LEASE}",
        f"ps -aq --filter name=^kcl-{SUFFIX}-",
        f"ps -aq --filter name=^kcw-{SUFFIX}$",
    ]
    assert lines[3] == "rm -f -v c1 c2"

    # The folder its user cannot remove is cleared from a throwaway container.
    workspaces = LeaseWorkspaces(tmp_path / "state")
    await workspaces.start(LEASE)
    calls: list[Path] = []

    class Clearer:
        async def folder(self, home: Path) -> None:
            calls.append(home)

    results = iter([False, True])
    monkeypatch.setattr(platform_compat, "rmtree_force", lambda path: next(results))
    assert await workspaces.end(LEASE, Clearer()) == "workspace purged"
    assert calls == [tmp_path / "state" / "leases" / LEASE]

    await purge.folder(tmp_path / "state" / "leases" / LEASE)
    last = log.read_text(encoding="utf-8").splitlines()[-1]
    assert last.startswith(f"run --rm --user 0:0 --network none --label kirocrew.lease={LEASE}")
    assert last.endswith("builder:1 -rf /purge/work")
