"""A runner keeps its leases through slow transfers, lost answers and long reports.

Spec: ``docs/system-specs/modules/kirocrew-server.md`` section 4, "Runner pools".
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import aiohttp
import pytest
from kirocrew_server_cloud_helpers import FakeProvider, cloud_service, put_cloud
from kirocrew_server_pool_helpers import LINUX, World, enroll_token, pool_of, run_out, world

from kiro_crew.kirocrew_server.pools import cloud_runners, leases
from kiro_crew.kirocrew_server.pools.cloud_sandboxes import Sandbox
from kiro_crew.kirocrew_server.pools.runner_routes import (
    ROTATE_AFTER_SECONDS,
    ROTATE_OVERLAP_SECONDS,
    ROTATE_PATH,
)
from kiro_crew.kirocrew_server.sandboxes import runner_snapshots
from kiro_crew.kirocrew_server.sandboxes.runner_agent import AgentError, RunnerAgent
from kiro_crew.kirocrew_server.sandboxes.runner_pool_agent import LEASES_ONLY_ENGINE
from kiro_crew.kirocrew_server.sandboxes.runners import MAX_EXEC_OUTPUT, POLL_PATH
from kiro_crew.testing.wait import async_wait_until


async def _runner(w: World, tmp_path: Path, http: Any, **settings: Any) -> tuple[RunnerAgent, str]:
    """A registered runner agent, and its pool."""
    pool = await pool_of(w, everyone=True, **settings)
    token = await enroll_token(w, pool["id"])
    agent = RunnerAgent(
        server=str(w.client.make_url("")).rstrip("/"),
        token=token["secret"],
        name="pool-1",
        labels=[],
        capacity=2,
        state_dir=tmp_path / "state",
        engine=LEASES_ONLY_ENGINE,
        facts=LINUX,
    )
    await agent.register(http)
    return agent, pool["id"]


async def _lease(w: World, pool_id: str) -> str:
    status, body, _ = await w.ada.post("/api/v1/leases", {"kind": "workspace", "pools": [pool_id]})
    assert status == 201, body
    return str(body["lease"]["id"])


def _state(w: World, lease_id: str) -> str:
    lease = w.ctx.store.runner_lease(lease_id)
    assert lease is not None
    return f"{lease.state} {lease.end_reason}".strip()


@pytest.mark.asyncio
async def test_a_runner_saving_one_large_folder_keeps_polling_for_its_other_leases(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    loop = asyncio.get_running_loop()
    may_go, pack = asyncio.Event(), runner_snapshots.pack

    def _slow(*args: Any) -> Any:
        asyncio.run_coroutine_threadsafe(may_go.wait(), loop).result()
        return pack(*args)

    monkeypatch.setattr(runner_snapshots, "pack", _slow)
    async with world(tmp_path) as w, aiohttp.ClientSession() as http:
        agent, pool_id = await _runner(
            w, tmp_path, http, hold={"minutes": 10}, idle_minutes=0, snapshots={"enabled": True}
        )
        saving, other = await _lease(w, pool_id), await _lease(w, pool_id)
        await agent.cycle(http, wait=0)
        await w.ada.post(f"/api/v1/leases/{saving}/release", {})
        w.pass_time(11 * 60)
        await agent.cycle(http, wait=0)
        w.leases.sweep()
        assert _state(w, saving) == "saving"
        try:
            for _ in range(4):
                await asyncio.wait_for(agent.cycle(http, wait=0), timeout=30)
                w.pass_time(leases.RUNNER_LOST_SECONDS / 2)
        finally:
            may_go.set()
        await agent.cycle(http, wait=0)
        w.leases.sweep()
        assert (_state(w, saving), _state(w, other)) == ("saving", "active")
        await run_out(agent, http)
        assert (_state(w, saving), _state(w, other)) == ("parked", "active")


@pytest.mark.asyncio
async def test_a_lost_answer_to_a_token_rotation_leaves_the_runner_its_token(
    tmp_path: Path,
) -> None:
    async with world(tmp_path) as w, aiohttp.ClientSession() as http:
        agent, _pool = await _runner(w, tmp_path, http)
        old = agent._runner_token
        w.pass_time(ROTATE_AFTER_SECONDS + 1)
        # Each answer is lost on its way; the runner goes on with the token it has.
        for _ in range(3):
            assert (await w.runner_call(ROTATE_PATH, old))[0] == 200
            w.pass_time(ROTATE_OVERLAP_SECONDS + 1)
        assert (await w.poll(old))["rotate"] is True
        await agent.cycle(http, wait=0)
        assert agent._runner_token != old
        # The new one is in use, so the old one ends.
        await agent.cycle(http, wait=0)
        w.pass_time(ROTATE_OVERLAP_SECONDS + 1)
        assert (await w.runner_call(POLL_PATH, old, {"wait": 0}))[0] == 401
        assert (await w.poll(agent._runner_token))["rotate"] is False


@pytest.mark.asyncio
async def test_a_new_token_that_cannot_be_kept_is_not_used(tmp_path: Path) -> None:
    async with world(tmp_path) as w, aiohttp.ClientSession() as http:
        agent, _pool = await _runner(w, tmp_path, http)
        old, kept = agent._runner_token, []

        def _keep(_runner_id: str, token: str) -> None:
            if not kept:
                kept.append(token)
                raise OSError("no space left on device")

        agent.keep_token = _keep
        w.pass_time(ROTATE_AFTER_SECONDS + 1)
        with pytest.raises(AgentError):
            await agent.cycle(http, wait=0)
        w.pass_time(ROTATE_OVERLAP_SECONDS + 1)
        await agent.cycle(http, wait=0)
        assert agent._runner_token not in (old, kept[0])


@pytest.mark.asyncio
async def test_results_too_long_for_one_report_go_in_several(tmp_path: Path) -> None:
    async with world(tmp_path) as w, aiohttp.ClientSession() as http:
        agent, pool_id = await _runner(w, tmp_path, http)
        lease_id = await _lease(w, pool_id)
        await agent.cycle(http, wait=0)
        lease = w.ctx.store.runner_lease(lease_id)
        member = w.ctx.store.member(lease.owner_id) if lease else None
        assert lease is not None and member is not None
        made = [await w.leases.exec(lease, member, "make", 60.0) for _ in range(4)]
        works = w.ctx.store.claim_work(agent.runner_id)
        assert [work.payload["exec_id"] for work in works] == [m.id for m in made]
        # Six bytes a character on the wire.
        output = "\u2502" * MAX_EXEC_OUTPUT
        agent._results = [
            {"id": work.id, "ok": True, "detail": "", "exit_code": 0, "output": output}
            for work in works
        ]
        await agent.cycle(http, wait=0)
        for each in made:
            done = w.ctx.store.lease_exec(each.id)
            assert done is not None and done.state == "done" and done.output == output


@pytest.mark.asyncio
async def test_a_slow_pass_over_the_sandboxes_keeps_its_lead(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cloud_runners, "LEAD_RENEW_SECONDS", 0)
    async with world(tmp_path) as w:
        fake = FakeProvider()
        service = await cloud_service(w, fake)
        pool = await pool_of(w, autoscale={"min": 0, "max": 1})
        await put_cloud(w, pool["id"], template="t", api_key="e2b_secretkey1234")
        await service.tick()
        began, renewed = service.lead.since, 0
        hold = service.lead.hold

        def _hold() -> bool:
            nonlocal renewed
            renewed += 1
            return bool(hold())

        async def _slow(_metadata: dict[str, str]) -> list[Sandbox]:
            # Three times as long as the lead lasts.
            for _ in range(9):
                seen = renewed
                w.clock.now += cloud_runners.LEADER_TTL_SECONDS / 3
                await async_wait_until(lambda: renewed > seen)
            return []

        monkeypatch.setattr(service.lead, "hold", _hold)
        monkeypatch.setattr(fake, "list", _slow)
        await service.tick()
        await service.tick()
        assert began is not None and service.lead.since == began
