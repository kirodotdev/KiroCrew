"""A lease on a copy of another lease's cloud sandbox.

The copy is made by a fake provider inside a whole server, driven pass by pass:
who may ask for one, that its runner serves that lease alone, what happens when
no copy comes, and that a copy ends with its lease.
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, AsyncIterator, Optional

import pytest
from kirocrew_server_cloud_helpers import FakeProvider, audit_rows, cloud_service, put_cloud
from kirocrew_server_pool_helpers import LINUX, World, lease_secret, pool_of, world

from kiro_crew.kirocrew_server.pools import cloud_forks
from kiro_crew.kirocrew_server.pools import cloud_sandboxes as cloud
from kiro_crew.kirocrew_server.pools import fork_leases
from kiro_crew.kirocrew_server.pools.cloud_e2b import ProviderError
from kiro_crew.kirocrew_server.pools.cloud_runners import ENROLLMENT_TOKEN_ENV, CloudRunners
from kiro_crew.kirocrew_server.pools.cloud_sandboxes import Sandbox, SandboxRunner
from kiro_crew.kirocrew_server.pools.runner_routes import demand_of
from kiro_crew.kirocrew_server.pools.store_forks import (
    FORK_DONE,
    FORK_READY,
    LeaseFork,
)

LEASES = "/api/v1/leases"


@dataclass
class Forks:
    """A pool with one lease of Ada's active on a sandbox, ready to be copied."""

    w: World
    fake: FakeProvider
    service: CloudRunners
    pool: dict[str, Any]
    source: dict[str, Any]
    tokens: dict[str, str]

    async def ask(self, asker: Any = None, secret: Any = None, **body: Any) -> tuple[int, Any]:
        headers = lease_secret(self.source) if secret is None else secret
        status, answer, _ = await (asker or self.w.ada).request(
            "POST",
            LEASES,
            json_body={
                "kind": "workspace",
                "pools": [self.pool["id"]],
                "fork_from": self.source["lease"]["id"],
                **body,
            },
            headers=headers,
        )
        return status, answer

    async def step(self) -> None:
        """One pass, and the copy it began, to its end."""
        await self.service.pass_once()
        await asyncio.gather(*self.service.forks._making.values())

    async def enroll(self, box_id: str) -> str:
        """The sandbox's runner starts with the token it was last given."""
        env = next(e for box, _line, e in reversed(self.fake.runs) if box == box_id and e)
        got = await self.w.enroll(env[ENROLLMENT_TOKEN_ENV], box_id, LINUX, ephemeral=True)
        self.tokens[box_id] = got["runner_token"]
        return str(got["runner_id"])

    async def serve(self, box_id: str) -> list[dict[str, Any]]:
        """The sandbox's runner polls once and reports its work done."""
        work = (await self.w.poll(self.tokens[box_id]))["work"]
        if work:
            await self.w.runner_call(
                "/runner/v1/report",
                self.tokens[box_id],
                {"results": [{"id": item["id"], "ok": True} for item in work]},
            )
        return list(work)

    async def lease(self, lease_id: str) -> dict[str, Any]:
        _s, body, _ = await self.w.ada.get(f"{LEASES}/{lease_id}")
        return dict(body["lease"])

    def record(self, lease_id: str) -> LeaseFork:
        fork = self.w.ctx.store.lease_fork(lease_id)
        assert fork is not None
        return fork


@asynccontextmanager
async def forks(tmp_path: Path, **settings: Any) -> AsyncIterator[Forks]:
    async with world(tmp_path) as w:
        fake = FakeProvider()
        service = await cloud_service(w, fake)

        async def no_wait(_seconds: float) -> None:
            return None

        service.sleep = no_wait  # type: ignore[assignment]
        pool = await pool_of(w, **{"autoscale": {"min": 0, "max": 6, "spare": 0}, **settings})
        status, _body = await put_cloud(w, pool["id"], template="t", api_key="e2b_secretkey1234")
        assert status == 200
        status, source, _ = await w.ada.post(LEASES, {"kind": "workspace", "pools": [pool["id"]]})
        assert status == 201, source
        f = Forks(w, fake, service, pool, source, {})
        await service.pass_once()
        await f.enroll("sbx1")
        w.leases.sweep()
        assert [i["action"] for i in await f.serve("sbx1")] == ["lease_start"]
        assert (await f.lease(source["lease"]["id"]))["state"] == "active"
        yield f


@pytest.mark.asyncio
@pytest.mark.parametrize("untagged", [False, True])
async def test_a_lease_starts_on_a_copy_and_the_copy_ends_with_it(
    tmp_path: Path, untagged: bool
) -> None:
    async with forks(tmp_path) as f:
        f.fake.untagged = untagged
        status, asked = await f.ask()
        assert status == 201, asked
        lease = asked["lease"]
        assert lease["state"] == "waiting" and lease["forked_from"] == f.source["lease"]["id"]
        assert lease["availability"] is None
        assert asked["exec_secret"] != f.source["exec_secret"]

        await f.step()
        # Stopped while it is copied, then resumed; the copy is cleaned before its runner starts.
        assert f.fake.ran("sbx1")[-2:] == ["freeze", "thaw"]
        assert f.fake.ran("sbx2") == ["adopt", "--ephemeral"]
        adopt = next(line for box, line, _e in f.fake.runs if box == "sbx2")
        assert adopt.endswith(f"--from {f.source['lease']['id']} --to {lease['id']}")
        assert f.record(lease["id"]).state == FORK_READY
        # The pool started nothing for the waiting lease beside its copy.
        assert sorted(f.fake.boxes) == ["sbx1", "sbx2"]

        runner_id = await f.enroll("sbx2")
        # Its folder is there before it is placed: the runner is not told to clear it.
        answer = await f.w.runner_call(
            "/runner/v1/poll", f.tokens["sbx2"], {"wait": 0, "leases": [lease["id"]]}
        )
        assert not answer[1].get("stale_leases")
        f.w.leases.sweep()
        await f.serve("sbx2")
        placed = await f.lease(lease["id"])
        assert (placed["state"], placed["runner_id"]) == ("active", runner_id)
        await f.step()
        assert sorted(f.fake.boxes) == ["sbx1", "sbx2"] and f.fake.killed == []
        assert f.service.status[f.pool["id"]].running == 2

        _s, _b, _ = await f.w.ada.request("DELETE", f"{LEASES}/{lease['id']}")
        await f.step()
        assert f.fake.killed == ["sbx2"] and list(f.fake.boxes) == ["sbx1"]
        assert f.record(lease["id"]).state == FORK_DONE
        runner = f.w.ctx.store.runner(runner_id)
        assert runner is not None and runner.status == "revoked"
        assert audit_rows(f.w, "lease.fork") and audit_rows(f.w, "pool.cloud_sandbox_fork")


@pytest.mark.asyncio
async def test_the_copy_outlives_the_sandbox_it_was_made_from(tmp_path: Path) -> None:
    async with forks(tmp_path) as f:
        _s, asked = await f.ask()
        await f.step()
        await f.enroll("sbx2")
        f.w.leases.sweep()
        await f.serve("sbx2")
        await f.w.ada.request("DELETE", f"{LEASES}/{f.source['lease']['id']}")
        await f.step()
        assert f.fake.killed == ["sbx1"]
        assert (await f.lease(asked["lease"]["id"]))["state"] == "active"
        # And is kept alive on its own.
        f.w.clock.now += cloud.KEEPALIVE_SECONDS - 10
        await f.serve("sbx2")
        await f.step()
        assert f.fake.extended == ["sbx2"]


@pytest.mark.asyncio
async def test_a_copy_said_to_be_gone_is_believed_gone_only_once_it_stays_so(
    tmp_path: Path,
) -> None:
    async with forks(tmp_path) as f:
        # Not in the pool's list, so its timeout's answer is all there is to go by.
        f.fake.untagged = True
        _s, asked = await f.ask()
        await f.step()
        await f.enroll("sbx2")
        f.w.leases.sweep()
        await f.serve("sbx2")

        async def passes(seconds: float) -> None:
            for _ in range(int(seconds // 30)):
                f.w.pass_time(30)
                for box_id in ("sbx1", "sbx2"):
                    await f.serve(box_id)
                await f.step()

        await passes(cloud.KEEPALIVE_SECONDS / 2 - 30)
        f.fake.denied.add("sbx2")
        await passes(60)
        f.fake.denied.clear()
        await passes(30)
        assert "sbx2" in f.fake.extended and f.fake.killed == []
        assert (await f.lease(asked["lease"]["id"]))["state"] == "active"

        await passes(cloud.KEEPALIVE_SECONDS / 2 - 30)
        f.fake.denied.add("sbx2")
        await passes(cloud.ABSENT_SECONDS + 60)
        assert f.fake.killed == ["sbx2"]


@pytest.mark.asyncio
async def test_a_copys_runner_serves_only_its_own_lease(tmp_path: Path) -> None:
    async with forks(tmp_path) as f:
        # An older lease waits on the same pool: the copy's runner still is not for it.
        _s, other, _ = await f.w.ada.post(LEASES, {"kind": "workspace", "pools": [f.pool["id"]]})
        _s, asked = await f.ask()
        demand = demand_of(f.w.ctx, f.pool["id"])
        assert demand is not None and (demand.waiting, demand.active) == (1, 1)
        await f.step()
        copy = f.record(asked["lease"]["id"]).sandbox_id
        runner_id = await f.enroll(copy)
        demand = demand_of(f.w.ctx, f.pool["id"])
        assert demand is not None and demand.online_runners == 1
        f.w.leases.sweep()
        assert (await f.lease(other["lease"]["id"]))["state"] == "waiting"
        assert (await f.lease(asked["lease"]["id"]))["runner_id"] == runner_id


@pytest.mark.asyncio
async def test_only_the_owner_with_the_secret_copies_a_running_cloud_lease(tmp_path: Path) -> None:
    async with forks(tmp_path) as f:

        def code(answer: tuple[int, Any]) -> tuple[int, str]:
            return answer[0], answer[1]["error"]["code"]

        # Another person, even an administrator holding the secret.
        assert code(await f.ask(f.w.admin)) == (404, "not_found")
        assert code(await f.ask(secret={})) == (403, "lease_secret_required")
        assert code(await f.ask(kind="aux")) == (400, "invalid_request")
        await put_cloud(f.w, f.pool["id"], template="t", enabled=False)
        assert code(await f.ask()) == (409, "fork_unsupported")
        assert f.w.ctx.store.open_forks() == []


@pytest.mark.asyncio
async def test_a_runner_no_provider_started_cannot_be_copied(tmp_path: Path) -> None:
    async with world(tmp_path) as w:
        pool = await pool_of(w)
        _s, token, _ = await w.admin.post(
            f"/api/v1/admin/pools/{pool['id']}/tokens", {"kind": "enroll"}
        )
        runner = await w.enroll(token["secret"], "linux-1", LINUX)
        _s, source, _ = await w.ada.post(LEASES, {"kind": "workspace", "pools": [pool["id"]]})
        f = Forks(w, FakeProvider(), None, pool, source, {"r": runner["runner_token"]})  # type: ignore[arg-type]
        await f.serve("r")
        status, answer = await f.ask()
        assert (status, answer["error"]["code"]) == (409, "fork_unsupported")


@pytest.mark.asyncio
async def test_copies_stay_within_the_pools_and_the_sources_limits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with forks(tmp_path, autoscale={"min": 0, "max": 2, "spare": 0}) as f:
        assert (await f.ask())[0] == 201
        status, answer = await f.ask()
        assert (status, answer["error"]["code"]) == (409, "fork_limit")
        # Together they stay within the maximum: the pool starts no more of its own.
        await f.w.ada.post(LEASES, {"kind": "workspace", "pools": [f.pool["id"]]})
        await f.step()
        await f.step()
        assert sorted(f.fake.boxes) == ["sbx1", "sbx2"]
    monkeypatch.setattr(fork_leases, "MAX_COPIES_PER_SOURCE", 1)
    async with forks(tmp_path / "b") as f:
        assert (await f.ask())[0] == 201
        status, answer = await f.ask()
        assert status == 409 and "1 copies" in answer["error"]["message"]
    async with forks(tmp_path / "c", per_person=1) as f:
        status, answer = await f.ask()
        assert (status, answer["error"]["code"]) == (409, "fork_limit")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "error, same_key",
    [
        (ProviderError("busy", 429), True),
        (asyncio.TimeoutError(), True),
        (ProviderError(""), False),
    ],
)
async def test_a_copy_that_did_not_come_is_asked_for_again(
    tmp_path: Path, error: Exception, same_key: bool
) -> None:
    async with forks(tmp_path) as f:
        f.fake.fork_answers = [error]
        _s, asked = await f.ask()
        await f.step()
        # The source goes on whatever came of it.
        assert f.fake.ran("sbx1")[-1] == "thaw"
        assert (await f.lease(asked["lease"]["id"]))["state"] == "waiting"
        await f.step()
        assert f.record(asked["lease"]["id"]).state == FORK_READY
        first, second = [key for _box, key in f.fake.forks]
        assert (first == second) is same_key


@pytest.mark.asyncio
async def test_a_service_that_makes_no_copies_fails_the_lease_and_says_why(tmp_path: Path) -> None:
    async with forks(tmp_path) as f:
        f.fake.fork_answers = [ProviderError("no such route", 404)]
        _s, asked = await f.ask()
        await f.step()
        lease = await f.lease(asked["lease"]["id"])
        assert (lease["state"], lease["end_reason"]) == ("failed", "fork_failed")
        assert "does not copy sandboxes" in lease["detail"]
        assert len(f.fake.forks) == 1

        f.fake.fork_answers = [ProviderError("down", 503)] * cloud_forks.ATTEMPTS
        _s, asked = await f.ask()
        for _ in range(cloud_forks.ATTEMPTS):
            await f.step()
        lease = await f.lease(asked["lease"]["id"])
        assert lease["state"] == "failed" and "down" in lease["detail"]
        # Never an empty sandbox instead.
        assert list(f.fake.boxes) == ["sbx1"]


@pytest.mark.asyncio
async def test_a_copy_the_answer_does_not_name_is_stopped(tmp_path: Path) -> None:
    async with forks(tmp_path) as f:
        # Made, and unknown to this server: only the pool's tags tell of it.
        await f.fake.fork("sbx1", 600, "an answer nobody could read")
        assert "sbx2" in f.fake.boxes
        f.fake.fork_answers = [ProviderError("the provider's answer is malformed", 201)]
        _s, asked = await f.ask()
        await f.step()
        # Not asked for again, which could make a second.
        assert (await f.lease(asked["lease"]["id"]))["state"] == "failed"
        assert len(f.fake.forks) == 2
        await f.step()
        assert f.fake.killed == ["sbx2"] and list(f.fake.boxes) == ["sbx1"]


@pytest.mark.asyncio
@pytest.mark.parametrize("code, says", [(2, "rebuild it"), (127, "rebuild it"), (1, "exit 1")])
async def test_a_template_that_cannot_copy_is_never_copied(
    tmp_path: Path, code: int, says: str
) -> None:
    async with forks(tmp_path) as f:
        f.fake.exits = {"freeze": code}
        _s, asked = await f.ask()
        for _ in range(cloud_forks.ATTEMPTS):
            await f.step()
        assert f.fake.forks == []
        lease = await f.lease(asked["lease"]["id"])
        assert lease["state"] == "failed" and says in lease["detail"]


@pytest.mark.asyncio
async def test_a_copy_that_cannot_be_cleaned_is_stopped(tmp_path: Path) -> None:
    async with forks(tmp_path) as f:
        f.fake.exits = {"adopt": 1}
        _s, asked = await f.ask()
        await f.step()
        assert f.fake.killed == ["sbx2"] and f.fake.ran("sbx2") == ["adopt"]
        assert "could not be cleaned" in (await f.lease(asked["lease"]["id"]))["detail"]


@pytest.mark.asyncio
async def test_a_server_that_stopped_half_way_finishes_the_copy(tmp_path: Path) -> None:
    async with forks(tmp_path) as f:
        _s, asked = await f.ask()
        fork = f.record(asked["lease"]["id"])
        # The provider made the copy; the server stopped before it heard.
        await f.fake.fork("sbx1", 600, fork.request_key)
        await f.step()
        assert sorted(f.fake.boxes) == ["sbx1", "sbx2"] and f.fake.killed == []
        # It heard, and stopped before the copy's runner started.
        f.w.ctx.store._run("UPDATE lease_forks SET state = 'forking'")
        await f.step()
        assert f.fake.ran("sbx2") == ["adopt", "--ephemeral"] * 2
        assert f.record(asked["lease"]["id"]).state == FORK_READY


@pytest.mark.asyncio
async def test_turning_the_pools_sandboxes_off_ends_the_copies(tmp_path: Path) -> None:
    async with forks(tmp_path) as f:
        f.fake.untagged = True
        _s, first = await f.ask()
        await f.step()
        _s, second = await f.ask()
        await put_cloud(f.w, f.pool["id"], template="t", enabled=False)
        await f.step()
        assert f.fake.boxes == {}
        for asked in (first, second):
            lease = await f.lease(asked["lease"]["id"])
            assert lease["state"] == "failed" and "turned off" in lease["detail"]


@pytest.mark.asyncio
async def test_a_lease_ended_before_its_copy_is_made_gets_none(tmp_path: Path) -> None:
    async with forks(tmp_path) as f:
        _s, asked = await f.ask()
        assert f.w.ctx.store.forking_sources() == {"sbx1"}
        await f.w.ada.request("DELETE", f"{LEASES}/{asked['lease']['id']}")
        await f.step()
        assert f.fake.forks == [] and f.w.ctx.store.forking_sources() == set()


# -- the rules of one pass ------------------------------------------------------------------


def _fork(state: str = FORK_READY, sandbox: str = "c", created: float = 1000.0) -> LeaseFork:
    return LeaseFork("l-n", "l-s", "s", "p", state, sandbox, "k", 0, created, 1000.0, 1000.0)


class _Lease:
    live = True


@pytest.mark.parametrize(
    "runner, now, why",
    [
        (None, 1010.0, ""),
        (None, 1001.0 + cloud.BOOT_GRACE_SECONDS, cloud.KILL_NEVER_ENROLLED),
        (SandboxRunner(True, True, True, True), 1010.0, ""),
        (SandboxRunner(True, True, True, True), 5000.0, cloud.KILL_LIFETIME),
        (SandboxRunner(True, True, False, True), 1010.0, cloud.KILL_LEASE_ENDED),
        (SandboxRunner(True, False, True, True), 1010.0, cloud.KILL_RUNNER_GONE),
        (SandboxRunner(False, False, False, True), 1010.0, cloud.KILL_REVOKED),
    ],
)
def test_when_a_copy_is_stopped(runner: Optional[SandboxRunner], now: float, why: str) -> None:
    lease: Any = _Lease()
    assert cloud_forks.verdict(_fork(), lease, runner, now=now, lifetime_seconds=3600) == why
    gone = cloud_forks.verdict(_fork(), None, runner, now=now, lifetime_seconds=3600)
    assert gone == cloud.KILL_LEASE_ENDED


def test_the_pools_plan_never_sees_a_copy_or_one_being_made() -> None:
    boxes = [Sandbox("old", 100.0, 0.0), Sandbox("c", 1000.0, 0.0), Sandbox("new", 1001.0, 0.0)]
    assert [b.id for b in cloud_forks.not_copies(boxes, [_fork()], ())] == ["old", "new"]
    making = _fork(state="forking", sandbox="")
    assert [b.id for b in cloud_forks.not_copies(boxes, [_fork(), making], ())] == ["old"]
    # One the pool started itself is still the plan's.
    kept = cloud_forks.not_copies(boxes, [_fork(), making], {"new"})
    assert [b.id for b in kept] == ["old", "new"]


# -- with chats that are suspended when idle ------------------------------------------------


async def _on_copy(f: Forks) -> str:
    """A lease active on its own copy, ``sbx2``."""
    status, asked = await f.ask()
    assert status == 201, asked
    await f.step()
    await f.enroll("sbx2")
    f.w.leases.sweep()
    await f.serve("sbx2")
    lease_id = str(asked["lease"]["id"])
    assert (await f.lease(lease_id))["state"] == "active"
    return lease_id


async def _go_idle(f: Forks, lease_id: str) -> None:
    """Its hold is over, with every runner heard from since."""
    status, _body, _ = await f.w.ada.post(f"{LEASES}/{lease_id}/release", {})
    assert status == 200
    f.w.pass_time(61 * 60)
    for box_id in f.tokens:
        await f.serve(box_id)
    f.w.leases.sweep()


@pytest.mark.asyncio
@pytest.mark.parametrize("untagged", [False, True])
async def test_an_idle_copy_is_suspended_and_comes_back(tmp_path: Path, untagged: bool) -> None:
    async with forks(tmp_path, hold={"minutes": 60}) as f:
        await put_cloud(
            f.w, f.pool["id"], template="t", max_lifetime_minutes=24 * 60, snapshot_days=0
        )
        f.fake.untagged = untagged
        lease_id = await _on_copy(f)
        await _go_idle(f, lease_id)
        assert [i["action"] for i in await f.serve("sbx2")] == ["lease_suspend"]
        await f.step()
        assert (await f.lease(lease_id))["state"] == "parked"
        # Asleep it is nobody's to stop or extend, however long its runner is silent.
        f.w.pass_time(3600)
        await f.serve("sbx1")
        f.fake.extended.clear()
        await f.step()
        assert "sbx2" in f.fake.boxes and "sbx2" not in f.fake.extended
        assert f.fake.boxes["sbx2"][0].paused

        status, _body, _ = await f.w.ada.post(f"{LEASES}/{lease_id}/resume", {})
        assert status == 200
        await f.step()
        assert [i["action"] for i in await f.serve("sbx2")] == ["lease_start"]
        assert (await f.lease(lease_id))["state"] == "active"
        # Its lifetime starts over, and nothing else was started for it.
        f.w.pass_time(23.5 * 3600)
        for box_id in f.tokens:
            await f.serve(box_id)
        await f.step()
        assert "sbx2" not in f.fake.killed and "sbx3" not in f.fake.boxes

        await f.w.ada.request("DELETE", f"{LEASES}/{lease_id}")
        await f.step()
        assert "sbx2" in f.fake.killed


@pytest.mark.asyncio
async def test_a_suspended_copy_whose_chat_ends_is_stopped(tmp_path: Path) -> None:
    async with forks(tmp_path, hold={"minutes": 60}) as f:
        await put_cloud(
            f.w, f.pool["id"], template="t", max_lifetime_minutes=24 * 60, snapshot_days=0
        )
        lease_id = await _on_copy(f)
        await _go_idle(f, lease_id)
        await f.serve("sbx2")
        await f.step()
        await f.w.ada.request("DELETE", f"{LEASES}/{lease_id}")
        await f.step()
        assert f.fake.killed.count("sbx2") == 1
        assert f.record(lease_id).state == FORK_DONE


@pytest.mark.asyncio
@pytest.mark.parametrize("hold", [0, 60])
async def test_a_sandbox_is_not_suspended_while_it_is_copied(tmp_path: Path, hold: int) -> None:
    async with forks(tmp_path, hold={"minutes": hold}) as f:
        await put_cloud(
            f.w, f.pool["id"], template="t", max_lifetime_minutes=24 * 60, snapshot_days=0
        )
        source_id = f.source["lease"]["id"]
        status, asked = await f.ask()
        assert status == 201, asked
        await _go_idle(f, source_id)
        assert (await f.lease(source_id))["state"] == "held"
        await f.step()
        assert f.record(asked["lease"]["id"]).state == FORK_READY

        # The copy is made: now it is.
        await f.serve("sbx1")
        f.w.leases.sweep()
        assert (await f.lease(source_id))["state"] == "saving"
        await f.serve("sbx1")
        await f.step()
        assert (await f.lease(source_id))["state"] == "parked"
        # One that is suspended runs nowhere to be copied from.
        status, refused = await f.ask()
        assert (status, refused["error"]["code"]) == (409, "lease_not_running")
        assert "message" in refused["error"]["message"]
