"""One failure on the way does not end a chat whose files can still be kept.

A runner that loses its work, a save that fails, a start that fails: each leaves the
lease somewhere it can go on from, or tells whoever waits for it.
Spec: ``docs/system-specs/modules/kirocrew-server.md`` section 4, "Runner pools".
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import aiohttp
import pytest
from kirocrew_server_pool_helpers import LINUX, World, enroll_token, pool_of, run_out, world
from test_kirocrew_server_cloud_suspend import cloud_pool

from kiro_crew.kirocrew_server.pools import leases as leases_module
from kiro_crew.kirocrew_server.pools import suspend
from kiro_crew.kirocrew_server.pools.cloud_e2b import ProviderError
from kiro_crew.kirocrew_server.pools.store_pools import RunnerLease
from kiro_crew.kirocrew_server.sandboxes.base import SandboxError
from kiro_crew.kirocrew_server.sandboxes.runner_agent import RunnerAgent
from kiro_crew.kirocrew_server.sandboxes.runner_pool_agent import (
    LEASES_ONLY_ENGINE,
    LeaseWorkspaces,
)
from kiro_crew.kirocrew_server.sandboxes.runners import MAX_WORK_CLAIMS

MINUTE = 60.0


class Chat:
    """A workspace lease on a snapshot pool, and the runner agent that serves it."""

    def __init__(self, w: World, agent: RunnerAgent, http: Any, lease_id: str) -> None:
        self.w, self.agent, self.http, self.id = w, agent, http, lease_id
        self.path = f"/api/v1/leases/{lease_id}"

    @property
    def lease(self) -> RunnerLease:
        lease = self.w.ctx.store.runner_lease(self.id)
        assert lease is not None
        return lease

    @property
    def notes(self) -> Path:
        return self.agent.workspaces.path(self.id) / "notes.txt"

    async def cycle(self) -> None:
        await run_out(self.agent, self.http)

    async def save(self) -> None:
        """Release it, let its hold run out and have the runner try the save."""
        await self.w.ada.post(self.path + "/release", {})
        self.w.pass_time(11 * MINUTE)
        await self.agent.cycle(self.http, wait=0)
        self.w.leases.sweep()
        assert self.lease.state == "saving"
        await self.cycle()

    async def save_again(self) -> None:
        """Let the wait after a failed save run out and have the runner try once more."""
        self.w.pass_time(self.lease.hold_until - self.w.clock.now + 1)
        self.w.ctx.store.runner_seen(self.lease.runner_id)
        self.w.leases.sweep()
        await self.cycle()

    async def resume(self) -> None:
        status, body, _ = await self.w.ada.post(self.path + "/resume", {})
        assert status == 200, body


async def _chat(w: World, tmp_path: Path, http: Any, **settings: Any) -> Chat:
    snapshots = {"enabled": True, "retention_days": 2}
    pool = await pool_of(w, everyone=True, hold={"minutes": 10}, snapshots=snapshots, **settings)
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
    status, body, _ = await w.ada.post(
        "/api/v1/leases", {"kind": "workspace", "pools": [pool["id"]]}
    )
    assert status == 201, body
    chat = Chat(w, agent, http, body["lease"]["id"])
    await chat.cycle()
    assert chat.lease.state == "active"
    chat.notes.write_text("keep me", encoding="utf-8")
    return chat


SNAPSHOTS = {"snapshots": {"enabled": True, "retention_days": 2}}


@pytest.fixture
def broken(monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    """What the runner fails at: ``save``, ``answer`` (stored, but not told so), ``start``."""
    fails: dict[str, str] = {}
    save, restore = RunnerAgent._save, RunnerAgent._restore

    async def _save(self: RunnerAgent, *args: Any) -> str:
        if "save" in fails:
            raise SandboxError(fails["save"])
        said = await save(self, *args)
        if "answer" in fails:
            raise SandboxError(fails["answer"])
        return said

    async def _restore(self: RunnerAgent, *args: Any) -> str:
        if "start" in fails:
            raise SandboxError(fails["start"])
        return await restore(self, *args)

    monkeypatch.setattr(RunnerAgent, "_save", _save)
    monkeypatch.setattr(RunnerAgent, "_restore", _restore)
    return fails


@pytest.mark.asyncio
async def test_a_save_that_fails_is_tried_again_and_keeps_the_files(
    tmp_path: Path, broken: dict[str, str]
) -> None:
    async with world(tmp_path) as w, aiohttp.ClientSession() as http:
        chat = await _chat(w, tmp_path, http)
        broken["save"] = "the snapshot upload answered 503"
        await chat.save()
        assert chat.lease.state == "held" and "503" in chat.lease.detail
        # Its owner can still take it back, and the next save then has all its tries.
        await chat.resume()
        assert chat.lease.state == "active" and not chat.lease.detail
        for _ in range(leases_module.SAVE_ATTEMPTS):
            await chat.save()
            await chat.resume()
        assert chat.notes.read_text(encoding="utf-8") == "keep me"

        await chat.save()
        broken.clear()
        await chat.save_again()
        assert chat.lease.state == "parked" and chat.lease.snapshot_id


@pytest.mark.asyncio
async def test_a_folder_that_can_never_be_saved_is_given_up_in_the_end(
    tmp_path: Path, broken: dict[str, str]
) -> None:
    async with world(tmp_path) as w, aiohttp.ClientSession() as http:
        chat = await _chat(w, tmp_path, http)
        broken["save"] = "the snapshot upload answered 413"
        await chat.save()
        for _ in range(leases_module.SAVE_ATTEMPTS - 1):
            assert chat.lease.live
            await chat.save_again()
        assert chat.lease.end_reason == "snapshot_failed" and "413" in chat.lease.detail
        assert w.ctx.store.lease_snapshots(chat.id) == []


@pytest.mark.asyncio
async def test_a_snapshot_the_server_stored_counts_when_its_answer_was_lost(
    tmp_path: Path, broken: dict[str, str]
) -> None:
    async with world(tmp_path) as w, aiohttp.ClientSession() as http:
        chat = await _chat(w, tmp_path, http)
        broken["answer"] = "the server is unreachable"
        await chat.save()
        assert chat.lease.state == "parked" and chat.lease.snapshot_id


@pytest.mark.asyncio
@pytest.mark.parametrize("trouble", ["start fails", "runner lost", "no runner fits"])
async def test_a_chat_that_cannot_come_back_now_keeps_its_snapshot(
    tmp_path: Path, broken: dict[str, str], trouble: str
) -> None:
    async with world(tmp_path) as w, aiohttp.ClientSession() as http:
        chat = await _chat(w, tmp_path, http)
        await chat.save()
        snapshot = chat.lease.snapshot_id
        if trouble == "start fails":
            broken["start"] = "the snapshot download answered 502"
            await chat.resume()
            await chat.cycle()
            broken.clear()
        elif trouble == "runner lost":
            await chat.resume()
            assert chat.lease.state == "starting"
            w.pass_time(leases_module.RUNNER_LOST_SECONDS + 1)
            w.leases.sweep()
        else:
            w.ctx.store._run(
                "UPDATE runner_leases SET requires_json = ? WHERE id = ?",
                ('{"os": "windows"}', chat.id),
            )
            await chat.resume()
            w.leases.sweep()
        assert chat.lease.state == "parked", chat.lease
        assert chat.lease.snapshot_id == snapshot and chat.lease.detail
        assert w.ctx.store.snapshot(snapshot) is not None

        w.ctx.store._run("UPDATE runner_leases SET requires_json = '{}'")
        await chat.agent.cycle(http, wait=0)
        await chat.resume()
        await chat.cycle()
        assert chat.lease.state == "active"
        assert chat.notes.read_text(encoding="utf-8") == "keep me"


@pytest.mark.asyncio
async def test_a_lease_whose_runner_keeps_losing_its_work_does_not_wait_for_ever(
    tmp_path: Path,
) -> None:
    async with world(tmp_path) as w:
        pool = await pool_of(w, everyone=True)
        token = await enroll_token(w, pool["id"])
        runner = await w.enroll(token["secret"], "linux-1", LINUX)
        _s, body, _ = await w.ada.post(
            "/api/v1/leases", {"kind": "workspace", "pools": [pool["id"]]}
        )
        for _ in range(MAX_WORK_CLAIMS + 1):
            await w.poll(runner["runner_token"])
            w.pass_time(1)
        lease = w.ctx.store.runner_lease(body["lease"]["id"])
        assert lease is not None
        assert lease.end_reason == "start_failed" and "never answered" in lease.detail


@pytest.mark.asyncio
async def test_a_lease_is_not_idle_while_its_command_runs(tmp_path: Path) -> None:
    async with world(tmp_path) as w, aiohttp.ClientSession() as http:
        chat = await _chat(w, tmp_path, http, idle_minutes=5)
        member = w.ctx.store.member(chat.lease.owner_id)
        assert member is not None
        made = await w.leases.exec(chat.lease, member, "make", 1800.0)
        w.pass_time(6 * MINUTE)
        w.ctx.store.runner_seen(chat.lease.runner_id)
        w.leases.sweep()
        assert chat.lease.state == "active"
        w.ctx.store.finish_exec(made.id, ok=True, exit_code=0, output="", detail="")
        w.leases.sweep()
        assert chat.lease.state == "held"


@pytest.mark.asyncio
async def test_a_chat_caught_going_to_sleep_by_an_outage_is_kept(tmp_path: Path) -> None:
    async with cloud_pool(tmp_path) as c:
        lease_id, _ = await c.ask()
        box_id = c.box_of(lease_id)
        await c.go_idle(lease_id)
        await c.cycle(box_id)
        # The provider paused it, and nothing it says arrives from then on.
        await c.fake.pause(box_id)
        c.fake.fails.update({k: ProviderError("down", 503) for k in ("list", "pause", "keep")})
        for _ in range(int(suspend.EXCUSED_SECONDS // 30) + 2):
            c.w.pass_time(30)
            await c.service.pass_once()
            c.w.leases.sweep()
        assert c.lease(lease_id).state == "parked"
        c.fake.fails.clear()
        await c.service.pass_once()
        await c.w.ada.post(f"/api/v1/leases/{lease_id}/resume", {})
        await c.service.pass_once()
        await c.cycle(box_id)
        assert c.lease(lease_id).state == "active" and c.fake.killed == []


@pytest.mark.asyncio
async def test_a_sandbox_back_whose_runner_cannot_serve_it_is_suspended_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with cloud_pool(tmp_path) as c:
        lease_id, _ = await c.ask()
        box_id = c.box_of(lease_id)
        await c.suspend(lease_id)
        start = LeaseWorkspaces.start

        async def _full(_self: LeaseWorkspaces, _lease_id: str) -> str:
            raise OSError("no space left on device")

        monkeypatch.setattr(LeaseWorkspaces, "start", _full)
        await c.w.ada.post(f"/api/v1/leases/{lease_id}/resume", {})
        await c.service.pass_once()
        await c.cycle(box_id)
        assert c.lease(lease_id).state == "parked"
        assert "no space left" in c.lease(lease_id).detail
        monkeypatch.setattr(LeaseWorkspaces, "start", start)
        await c.passes(suspend.SETTLE_SECONDS + 30)
        assert c.fake.boxes[box_id][0].paused and c.fake.killed == []
