"""Time the server was off or asleep never ends a lease, a hold or a sandbox.

Each test runs a whole server, stops it (cleanly or as a crash does), moves the
clock and starts another on the same records. Spec:
``docs/system-specs/modules/kirocrew-server.md`` section 4, "Time the server was off".
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, AsyncIterator

import aiohttp
import pytest
from kirocrew_server_cloud_helpers import FakeProvider, cloud_service
from kirocrew_server_helpers import Browser, Clock, make_ctx, running
from kirocrew_server_pool_helpers import ADMIN, LINUX, World, enroll_token, pool_of

from kiro_crew.kirocrew_server.context import ServerContext
from kiro_crew.kirocrew_server.pools import cloud_runners
from kiro_crew.kirocrew_server.pools import cloud_sandboxes as cloud
from kiro_crew.kirocrew_server.pools.cloud_runners import (
    ENROLLMENT_TOKEN_ENV,
)
from kiro_crew.kirocrew_server.pools.leases import (
    LEADER_TTL_SECONDS,
    ONLINE_SECONDS,
    RETIRED_KEEP_SECONDS,
    RUNNER_LOST_SECONDS,
)
from kiro_crew.kirocrew_server.pools.store_pools import RunnerLease
from kiro_crew.kirocrew_server.sandboxes.runner_agent import RunnerAgent
from kiro_crew.kirocrew_server.sandboxes.runner_pool_agent import LEASES_ONLY_ENGINE

HOUR = 3600.0
MINUTE = 60.0


class Machine:
    """The computer the server runs on: it starts, stops, loses power and sleeps."""

    def __init__(self, home: Path) -> None:
        self.home = home
        self.clock = Clock()

    @asynccontextmanager
    async def server(self, *, crash: bool = False) -> AsyncIterator[World]:
        ctx = make_ctx(self.home, self.clock)
        async with running(ctx) as client:
            admin, ada = Browser(client), Browser(client)
            await admin.dev_login(ADMIN)
            await ada.dev_login("ada@corp.example", "Ada")
            yield World(ctx, client, self.clock, admin, ada)
            if crash:
                # Nothing a stopping server writes is written.
                ctx.store.release_leader = lambda *_a: None  # type: ignore[method-assign]
        ctx.store.close()


async def _lease(w: World, pool_id: str) -> dict[str, Any]:
    status, body, _ = await w.ada.post("/api/v1/leases", {"kind": "workspace", "pools": [pool_id]})
    assert status == 201, body
    return dict(body["lease"])


async def _active(w: World, pool_id: str, token: str) -> dict[str, Any]:
    """A lease its runner has started."""
    lease = await _lease(w, pool_id)
    work = (await w.poll(token))["work"]
    await w.runner_call(
        "/runner/v1/report", token, {"results": [{"id": i["id"], "ok": True} for i in work]}
    )
    assert _now(w.ctx, lease).state == "active"
    return lease


def _now(ctx: ServerContext, lease: dict[str, Any]) -> RunnerLease:
    found = ctx.store.runner_lease(lease["id"])
    assert found is not None
    return found


async def _tick(w: World) -> None:
    """One turn of the lease loop, as the server runs it."""
    await w.leases.tick()


@pytest.mark.asyncio
@pytest.mark.parametrize("crash", [True, False])
async def test_a_chats_folder_outlives_a_long_outage(tmp_path: Path, crash: bool) -> None:
    machine = Machine(tmp_path / "server")
    async with machine.server(crash=crash) as w:
        pool = await pool_of(w, everyone=True)
        token = await enroll_token(w, pool["id"])
        agent = RunnerAgent(
            server=str(w.client.make_url("")).rstrip("/"),
            token=token["secret"],
            name="pool-1",
            labels=[],
            capacity=2,
            state_dir=tmp_path / "runner",
            engine=LEASES_ONLY_ENGINE,
            facts=LINUX,
        )
        async with aiohttp.ClientSession() as http:
            await agent.register(http)
            lease = await _lease(w, pool["id"])
            await agent.cycle(http, wait=0)
        work = agent.workspaces.path(lease["id"])
        (work / "notes.txt").write_text("kept", encoding="utf-8")

    machine.clock.now += 5 * HOUR
    async with machine.server() as w:
        await _tick(w)
        assert _now(w.ctx, lease).state == "active"
        agent.server = str(w.client.make_url("")).rstrip("/")
        async with aiohttp.ClientSession() as http:
            await agent.cycle(http, wait=0)
            await _tick(w)
            await agent.cycle(http, wait=0)
        assert _now(w.ctx, lease).state == "active"
        assert (work / "notes.txt").read_text(encoding="utf-8") == "kept"


@pytest.mark.asyncio
async def test_a_runner_that_never_returns_is_lost_a_full_wait_after_the_start(
    tmp_path: Path,
) -> None:
    machine = Machine(tmp_path)
    async with machine.server(crash=True) as w:
        pool = await pool_of(w, everyone=True)
        runner = await w.enroll((await enroll_token(w, pool["id"]))["secret"], "r1", LINUX)
        lease = await _active(w, pool["id"], runner["runner_token"])
    machine.clock.now += HOUR
    async with machine.server() as w:
        # A lease nobody asked for before is not placed on a runner not back yet.
        assert (await _lease(w, pool["id"]))["state"] == "waiting"
        for _ in range(int(RUNNER_LOST_SECONDS // 20)):
            machine.clock.now += 20
            await _tick(w)
            assert _now(w.ctx, lease).state == "active"
        machine.clock.now += 1
        await _tick(w)
        assert _now(w.ctx, lease).end_reason == "runner_lost"


@pytest.mark.asyncio
async def test_a_second_restart_soon_after_still_waits_for_the_runner(tmp_path: Path) -> None:
    machine = Machine(tmp_path)
    async with machine.server(crash=True) as w:
        pool = await pool_of(w, everyone=True)
        runner = await w.enroll((await enroll_token(w, pool["id"]))["secret"], "r1", LINUX)
        lease = await _active(w, pool["id"], runner["runner_token"])
    machine.clock.now += HOUR
    async with machine.server():
        machine.clock.now += 5
    async with machine.server() as w:
        await _tick(w)
        assert _now(w.ctx, lease).state == "active"


@pytest.mark.asyncio
async def test_a_computer_that_slept_is_an_outage_too(tmp_path: Path) -> None:
    machine = Machine(tmp_path)
    async with machine.server() as w:
        pool = await pool_of(w, everyone=True)
        runner = await w.enroll((await enroll_token(w, pool["id"]))["secret"], "r1", LINUX)
        lease = await _active(w, pool["id"], runner["runner_token"])
        machine.clock.now += 8 * HOUR
        await _tick(w)
        assert _now(w.ctx, lease).state == "active"


@pytest.mark.asyncio
@pytest.mark.parametrize("crash", [True, False])
async def test_holds_idle_limits_and_parked_leases_stand_still_while_off(
    tmp_path: Path, crash: bool
) -> None:
    machine = Machine(tmp_path)
    async with machine.server(crash=crash) as w:
        pool = await pool_of(
            w, everyone=True, idle_minutes=20, hold={"minutes": 30, "per_person": 1}
        )
        secret = (await enroll_token(w, pool["id"]))["secret"]
        runner = await w.enroll(secret, "r1", LINUX, capacity=4)
        token = runner["runner_token"]
        held, idle, other = [await _active(w, pool["id"], token) for _ in range(3)]
        await w.leases.release(_now(w.ctx, held), "test")
        parked = await _active(w, pool["id"], token)
        store = w.ctx.store
        now = machine.clock.now
        store.update_lease(parked["id"], state="parked", runner_id="", parked_until=now + HOUR)
        await _tick(w)
        before = {i["id"]: _now(w.ctx, i) for i in (held, idle, other, parked)}

    off = 6 * HOUR
    machine.clock.now += off
    async with machine.server() as w:
        await _tick(w)
        await w.poll(token)
        await _tick(w)
        # Past the cap of one hold, an idle lease would have ended with its folder.
        assert [_now(w.ctx, i).state for i in (held, idle, other, parked)] == [
            "held",
            "active",
            "active",
            "parked",
        ]
        # A crash is noticed from the leader row's last renewal, one term early at most.
        slack = LEADER_TTL_SECONDS if crash else 0
        for lease_id, was in before.items():
            is_now = w.ctx.store.runner_lease(lease_id)
            assert is_now is not None
            for field in ("hold_until", "parked_until"):
                moved = getattr(is_now, field) - getattr(was, field)
                assert moved == (off - slack if getattr(was, field) else 0)
        # What was left of the hold runs from here.
        w.pass_time(31 * MINUTE)
        await w.poll(token)
        w.leases.sweep()
        assert _now(w.ctx, held).end_reason == "hold_expired"


@pytest.mark.asyncio
async def test_a_hold_nearly_over_waits_for_its_runner_to_return(tmp_path: Path) -> None:
    machine = Machine(tmp_path)
    async with machine.server(crash=True) as w:
        pool = await pool_of(w, everyone=True, hold={"minutes": 1})
        runner = await w.enroll((await enroll_token(w, pool["id"]))["secret"], "r1", LINUX)
        lease = await _active(w, pool["id"], runner["runner_token"])
        await w.leases.release(_now(w.ctx, lease), "test")
    machine.clock.now += HOUR
    async with machine.server() as w:
        await _tick(w)
        for _ in range(5):
            machine.clock.now += 25
            await _tick(w)
        assert _now(w.ctx, lease).state == "held"
        await w.poll(runner["runner_token"])
        await _tick(w)
        assert _now(w.ctx, lease).end_reason == "hold_expired"


@pytest.mark.asyncio
async def test_spent_and_retired_runner_rows_outlive_an_outage(tmp_path: Path) -> None:
    machine = Machine(tmp_path)
    async with machine.server(crash=True) as w:
        pool = await pool_of(w, everyone=True)
        secret = (await enroll_token(w, pool["id"]))["secret"]
        spent = (await w.enroll(secret, "spent", LINUX, ephemeral=True))["runner_id"]
        retired = (await w.enroll(secret, "retired", LINUX))["runner_id"]
        store = w.ctx.store
        store.set_runner_draining(spent, True)
        store.set_runner_retiring(retired)
        store.retire_runner(retired)
    machine.clock.now += HOUR
    async with machine.server() as w:
        store = w.ctx.store
        await _tick(w)
        # The scaler has yet to read the retired one, to end its machine.
        assert store.runner(spent) is not None and store.runner(retired) is not None
        w.pass_time(RETIRED_KEEP_SECONDS + 1)
        w.leases.sweep()
        assert store.runner(spent) is None and store.runner(retired) is None


@pytest.mark.asyncio
async def test_a_busy_sandbox_is_kept_until_its_runner_had_time_to_return(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    machine = Machine(tmp_path)
    fake = FakeProvider()
    # Before either server starts: its first pass runs at boot, and the second
    # server's finds the pool's saved key.
    monkeypatch.setattr(cloud_runners, "E2BProvider", fake)

    async with machine.server(crash=True) as w:
        service = await cloud_service(w, fake)
        pool = await pool_of(w, everyone=True, autoscale={"min": 0, "max": 2})
        status, body, _ = await w.admin.request(
            "PUT",
            f"/api/v1/admin/pools/{pool['id']}/cloud",
            json_body={
                "template": "t",
                "api_key": "e2b_secretkey1234",
                "max_lifetime_minutes": 600,
            },
        )
        assert status == 200, body
        lease = await _lease(w, pool["id"])
        await service.tick()
        ((box_id, _command, env),) = fake.runs
        runner = await w.enroll(env[ENROLLMENT_TOKEN_ENV], box_id, LINUX, ephemeral=True)
        await _tick(w)
        await w.poll(runner["runner_token"])
        assert _now(w.ctx, lease).runner_id == runner["runner_id"]
        await service.tick()

    machine.clock.now += 5 * MINUTE  # inside the sandbox's own timeout at its provider
    async with machine.server() as w:
        service = await cloud_service(w, fake)
        await service.tick()
        for _ in range(int(ONLINE_SECONDS // 50) + 1):
            machine.clock.now += 50
            await service.tick()
        assert fake.killed == [] and len(fake.runs) == 1
        # Never back: it goes in the end, as a runner's leases do.
        for _ in range(int(RUNNER_LOST_SECONDS // 50)):
            machine.clock.now += 50
            await service.tick()
        assert fake.killed[0] == box_id
        stop = [r for r in w.ctx.store.audit_entries(limit=500) if r.action.endswith("box_stop")]
        assert stop[-1].detail["reason"] == cloud.KILL_RUNNER_GONE
