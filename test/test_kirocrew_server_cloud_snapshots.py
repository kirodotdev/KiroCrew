"""An idle chat's files outlive its cloud sandbox, by default.

Every suspension saves a snapshot first; the chat goes on from it once the sandbox is
purged, lost or was never suspended. Runs on the real server and runner agent of
``test_kirocrew_server_cloud_suspend``.
Spec: ``docs/system-specs/modules/kirocrew-server.md``, "Cloud sandbox pools".
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from kirocrew_server_cloud_helpers import put_cloud
from kirocrew_server_pool_helpers import run_out
from test_kirocrew_server_cloud_suspend import DAY, Cloud, cloud_pool

from kiro_crew.kirocrew_server.pools import cloud_sandboxes as cloud
from kiro_crew.kirocrew_server.pools import model, snapshots, suspend
from kiro_crew.kirocrew_server.pools.cloud_e2b import ProviderError
from kiro_crew.kirocrew_server.sandboxes.base import SandboxError
from kiro_crew.kirocrew_server.sandboxes.runner_agent import RunnerAgent

DAYS = cloud.DEFAULT_SNAPSHOT_DAYS


async def _chat(c: Cloud, text: str = "kept") -> str:
    lease_id, _secret = await c.ask()
    _notes(c, lease_id).write_text(text, encoding="utf-8")
    return lease_id


def _notes(c: Cloud, lease_id: str) -> Path:
    agent = c.agents[c.box_of(lease_id)]
    return Path(agent.workspaces.path(lease_id)) / "notes.txt"


async def _settle(c: Cloud, box_id: str) -> None:
    """The runner stops the chat's agents, then saves its folder and says so."""
    await c.cycle(box_id)
    await run_out(c.agents[box_id], c.http)


async def _suspend(c: Cloud, lease_id: str) -> str:
    box_id = c.box_of(lease_id)
    await c.go_idle(lease_id)
    await _settle(c, box_id)
    await c.service.pass_once()
    assert c.lease(lease_id).state == "parked"
    return box_id


async def _resume(c: Cloud, lease_id: str) -> None:
    status, body, _ = await c.w.ada.post(f"/api/v1/leases/{lease_id}/resume", {})
    assert status == 200, body


async def _in_a_new_sandbox(c: Cloud, lease_id: str) -> None:
    """The passes and cycles that take a waiting lease to a sandbox started for it."""
    before = set(c.agents)
    await c.pass_once()
    (box_id,) = set(c.agents) - before
    await c.cycle(box_id)
    c.w.leases.sweep()
    await _settle(c, box_id)
    assert c.lease(lease_id).state == "active" and c.box_of(lease_id) == box_id


def _saved(c: Cloud) -> list[str]:
    return sorted(p.stem for p in snapshots.snapshot_dir(c.w.ctx).glob("*.snap"))


@pytest.fixture
def cloud_default(monkeypatch: pytest.MonkeyPatch) -> None:
    """``cloud_pool`` with no ``snapshot_days`` of its own, as an admin leaves it."""
    import test_kirocrew_server_cloud_suspend as base

    async def put(w: Any, pool_id: str, **body: Any) -> tuple[int, Any]:
        del body["snapshot_days"]
        return await put_cloud(w, pool_id, **body)

    monkeypatch.setattr(base, "put_cloud", put)


@pytest.mark.asyncio
@pytest.mark.usefixtures("cloud_default")
async def test_by_default_a_chat_outlives_the_days_its_sandbox_is_kept(tmp_path: Path) -> None:
    async with cloud_pool(tmp_path) as c:
        lease_id = await _chat(c)
        box_id = await _suspend(c, lease_id)
        assert _saved(c) == [c.lease(lease_id).snapshot_id]
        c.w.pass_time(cloud.DEFAULT_SUSPEND_DAYS * DAY + 1)
        c.w.leases.sweep()
        await c.service.pass_once()
        lease = c.lease(lease_id)
        assert lease.state == "parked" and c.fake.killed == [box_id]
        assert lease.parked_until == pytest.approx(c.w.clock.now + DAYS * DAY, abs=60)

        await _resume(c, lease_id)
        await _in_a_new_sandbox(c, lease_id)
        assert _notes(c, lease_id).read_text(encoding="utf-8") == "kept"

        # And it does not stay for ever.
        await _suspend(c, lease_id)
        for days in (cloud.DEFAULT_SUSPEND_DAYS, DAYS):
            c.w.pass_time(days * DAY + 1)
            c.w.leases.sweep()
        assert c.lease(lease_id).end_reason == "snapshot_expired" and _saved(c) == []


@pytest.mark.asyncio
async def test_the_sandbox_itself_comes_back_while_it_is_there(tmp_path: Path) -> None:
    async with cloud_pool(tmp_path, snapshot_days=DAYS) as c:
        lease_id = await _chat(c, "first")
        box_id = await _suspend(c, lease_id)
        first = c.lease(lease_id).snapshot_id
        await _resume(c, lease_id)
        await c.service.pass_once()
        await c.cycle(box_id)
        assert c.lease(lease_id).state == "active" and c.box_of(lease_id) == box_id
        # The next suspension replaces the snapshot.
        _notes(c, lease_id).write_text("second", encoding="utf-8")
        await _suspend(c, lease_id)
        assert _saved(c) == [c.lease(lease_id).snapshot_id] != [first]


@pytest.mark.asyncio
async def test_a_persons_oldest_chat_past_the_limit_keeps_its_files(tmp_path: Path) -> None:
    async with cloud_pool(tmp_path, snapshot_days=DAYS, suspend_per_person=1) as c:
        oldest = await _chat(c)
        box_id = await _suspend(c, oldest)
        await _suspend(c, await _chat(c))
        await c.service.pass_once()
        assert c.lease(oldest).state == "parked" and c.fake.killed == [box_id]
        await _resume(c, oldest)
        await _in_a_new_sandbox(c, oldest)
        assert _notes(c, oldest).read_text(encoding="utf-8") == "kept"


@pytest.mark.asyncio
async def test_a_chat_whose_sandbox_is_lost_as_it_comes_back_goes_on_in_a_new_one(
    tmp_path: Path,
) -> None:
    async with cloud_pool(tmp_path, snapshot_days=DAYS) as c:
        lease_id = await _chat(c)
        await _suspend(c, lease_id)
        c.fake.boxes.clear()
        await _resume(c, lease_id)
        before = set(c.agents)
        for _ in range(int(cloud.ABSENT_SECONDS // 30) + 1):
            assert set(c.agents) == before
            c.w.pass_time(30)
            await c.pass_once()
        (box_id,) = set(c.agents) - before
        await c.cycle(box_id)
        c.w.leases.sweep()
        await _settle(c, box_id)
        assert c.lease(lease_id).state == "active"
        assert _notes(c, lease_id).read_text(encoding="utf-8") == "kept"


@pytest.mark.asyncio
async def test_turning_the_cloud_setting_off_keeps_the_files(tmp_path: Path) -> None:
    async with cloud_pool(tmp_path, snapshot_days=DAYS) as c:
        lease_id = await _chat(c)
        await _suspend(c, lease_id)
        await put_cloud(c.w, c.pool_id, template="t", enabled=False)
        await c.service.pass_once()
        lease = c.lease(lease_id)
        assert c.fake.boxes == {} and lease.state == "parked"
        assert lease.detail == suspend.SAVED_DETAIL and _saved(c) == [lease.snapshot_id]


@pytest.mark.asyncio
async def test_a_chat_asked_for_while_it_is_saved_does_not_wait_for_that(tmp_path: Path) -> None:
    async with cloud_pool(tmp_path, snapshot_days=DAYS) as c:
        lease_id = await _chat(c)
        box_id = c.box_of(lease_id)
        await c.go_idle(lease_id)
        await c.cycle(box_id)
        row = c.w.ctx.store.suspension(lease_id)
        assert row is not None and row.state == "copying"
        await c.service.pass_once()
        assert c.fake.calls == []
        await _resume(c, lease_id)
        await c.service.pass_once()
        await c.service.pass_once()
        # The save comes too late, and changes nothing.
        await _settle(c, box_id)
        await _settle(c, box_id)
        lease = c.lease(lease_id)
        assert (lease.state, lease.snapshot_id) == ("active", "") and _saved(c) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("slow", [False, True])
async def test_a_folder_that_cannot_be_saved_is_suspended_all_the_same(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, slow: bool
) -> None:
    async def _refuse(*_args: Any) -> str:
        raise SandboxError("the snapshot upload answered 507")

    monkeypatch.setattr(RunnerAgent, "_save", _refuse)
    async with cloud_pool(tmp_path, snapshot_days=DAYS) as c:
        lease_id = await _chat(c)
        box_id = c.box_of(lease_id)
        await c.go_idle(lease_id)
        await c.cycle(box_id)
        if slow:
            c.w.pass_time(suspend.COPY_SECONDS + 1)
            await c.service.pass_once()
        else:
            await run_out(c.agents[box_id], c.http)
        await c.service.pass_once()
        assert c.lease(lease_id).state == "parked"
        assert c.w.ctx.store.lease_snapshots(lease_id) == []
        await _resume(c, lease_id)
        await c.service.pass_once()
        await c.cycle(box_id)
        assert c.lease(lease_id).state == "active"


@pytest.mark.asyncio
async def test_a_sandbox_that_will_not_pause_leaves_the_chat_on_its_snapshot(
    tmp_path: Path,
) -> None:
    async with cloud_pool(tmp_path, snapshot_days=DAYS) as c:
        lease_id = await _chat(c)
        box_id = c.box_of(lease_id)
        c.fake.fails["pause"] = ProviderError("not supported", 501)
        await c.go_idle(lease_id)
        await _settle(c, box_id)
        await c.service.pass_once()
        c.w.pass_time(suspend.PROVIDER_SECONDS + 1)
        await c.service.pass_once()
        lease = c.lease(lease_id)
        # Not saved a second time: nothing ran since.
        assert lease.state == "parked" and _saved(c) == [lease.snapshot_id]
        assert c.w.ctx.store.suspension(lease_id) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("hold", [0, 30])
async def test_with_suspending_off_an_idle_chat_is_saved_not_ended(
    tmp_path: Path, hold: int
) -> None:
    async with cloud_pool(tmp_path, snapshot_days=DAYS, suspend_days=0) as c:
        lease_id, _secret = await c.ask(hold_minutes=hold)
        _notes(c, lease_id).write_text("kept", encoding="utf-8")
        box_id = c.box_of(lease_id)
        await c.go_idle(lease_id)
        await _settle(c, box_id)
        assert c.lease(lease_id).state == "parked" and c.fake.calls == []
        await _resume(c, lease_id)
        await _in_a_new_sandbox(c, lease_id)
        assert _notes(c, lease_id).read_text(encoding="utf-8") == "kept"


@pytest.mark.asyncio
async def test_ending_a_suspended_chat_deletes_its_snapshot(tmp_path: Path) -> None:
    async with cloud_pool(tmp_path, snapshot_days=DAYS) as c:
        lease_id = await _chat(c)
        await _suspend(c, lease_id)
        assert _saved(c)
        await c.w.ada.request("DELETE", f"/api/v1/leases/{lease_id}")
        assert c.lease(lease_id).state == "ended" and _saved(c) == []


@pytest.mark.asyncio
async def test_a_snapshot_never_fills_the_servers_disk(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with cloud_pool(tmp_path, snapshot_days=DAYS) as c:
        lease_id = await _chat(c)
        free = SimpleNamespace(free=snapshots.MIN_FREE_BYTES)
        monkeypatch.setattr(snapshots, "shutil", SimpleNamespace(disk_usage=lambda _path: free))
        await _suspend(c, lease_id)
        assert _saved(c) == [] and not c.lease(lease_id).snapshot_id


def test_a_runner_pool_still_saves_nothing_unless_asked() -> None:
    assert not model.parse_settings({}).snapshots
