"""A lease's commands and their output are deleted some time after it ends
(``pools.store_execs``, ``Store.prune``)."""

from __future__ import annotations

from pathlib import Path

import pytest
from kirocrew_server_helpers import Clock
from kirocrew_server_pool_helpers import LINUX, World, enroll_token, lease_secret, pool_of, world

from kiro_crew.kirocrew_server.pools.leases import END_RUNNER_LOST
from kiro_crew.kirocrew_server.store import Store

WEEK = 7 * 86400.0


def _count(store: Store, table: str, lease_id: str) -> int:
    row = store._one(f"SELECT COUNT(*) AS n FROM {table} WHERE lease_id = ?", (lease_id,))
    assert row is not None
    return int(row["n"])


def _lease(store: Store) -> str:
    return store.create_lease(
        kind="aux", owner_id="m-ada", pools=("p-1",), requires={}, class_key="any"
    ).id


async def _leased(w: World) -> tuple[str, dict[str, str], str]:
    """A lease of Ada's on a runner: its id, its secret's header, the runner's token."""
    pool = await pool_of(w, everyone=True)
    token = await enroll_token(w, pool["id"])
    runner = await w.enroll(token["secret"], "pool-1", LINUX)
    status, body, _ = await w.ada.post("/api/v1/leases", {"kind": "aux", "pools": [pool["id"]]})
    assert status == 201, body
    work = (await w.poll(runner["runner_token"]))["work"]
    status, _r = await w.runner_call(
        "/runner/v1/report",
        runner["runner_token"],
        {"results": [{"id": item["id"], "ok": True} for item in work]},
    )
    assert status == 200
    return body["lease"]["id"], lease_secret(body), runner["runner_token"]


@pytest.mark.asyncio
async def test_a_command_and_its_output_go_a_while_after_the_lease_ends(tmp_path: Path) -> None:
    async with world(tmp_path) as w:
        store = w.ctx.store
        lease_id, secret, _token = await _leased(w)
        path = f"/api/v1/leases/{lease_id}/exec"
        status, body, _ = await w.ada.post(
            path, {"command": "cat notes.txt", "wait_seconds": 0}, headers=secret
        )
        assert status == 202, body
        exec_id = body["exec"]["id"]
        assert store.finish_exec(exec_id, ok=True, exit_code=0, output="private", detail="")

        # However old, a command stays while its lease goes on.
        w.pass_time(WEEK * 2)
        store.prune()
        assert _count(store, "lease_execs", lease_id) == 1

        lease = store.runner_lease(lease_id)
        assert lease is not None
        w.leases.finish(lease, "released", "test")
        w.pass_time(WEEK - 1)
        store.prune()
        status, body, _ = await w.ada.get(f"{path}/{exec_id}", headers=secret)
        assert status == 200 and body["exec"]["output"] == "private", body

        w.pass_time(1)
        store.prune()
        status, body, _ = await w.ada.get(f"{path}/{exec_id}", headers=secret)
        assert status == 404, body
        assert _count(store, "lease_execs", lease_id) == 0


@pytest.mark.asyncio
async def test_a_command_a_lost_runner_never_reported_goes_too(tmp_path: Path) -> None:
    async with world(tmp_path) as w:
        store = w.ctx.store
        lease_id, secret, token = await _leased(w)
        for command in ("claimed", "queued"):
            status, body, _ = await w.ada.post(
                f"/api/v1/leases/{lease_id}/exec",
                {"command": command, "wait_seconds": 0},
                headers=secret,
            )
            assert status == 202, body
            if command == "claimed":
                await w.poll(token)
        lease = store.runner_lease(lease_id)
        assert lease is not None
        w.leases.finish(lease, END_RUNNER_LOST, "test", failed=True)
        store._run("DELETE FROM runner_work WHERE action != 'lease_exec'")

        w.pass_time(WEEK - 1)
        store.prune()
        assert _count(store, "runner_work", lease_id) == 2
        w.pass_time(1)
        store.prune()
        assert _count(store, "runner_work", lease_id) == 0
        assert _count(store, "lease_execs", lease_id) == 0


def test_an_ended_leases_commands_go_in_bounded_batches(tmp_path: Path) -> None:
    clock = Clock()
    store = Store(tmp_path / "state.db", clock=clock)
    try:
        over, live = _lease(store), _lease(store)
        for lease_id in (over, live):
            for _ in range(3):
                store.create_exec(lease_id, "m-ada", "true", 10)
        store.update_lease(over, state="ended", ended_at=clock.now)
        clock.now += WEEK
        assert store.prune(batch=2) is True
        assert _count(store, "lease_execs", over) == 1
        assert store.prune(batch=2) is False
        assert _count(store, "lease_execs", over) == 0
        assert _count(store, "lease_execs", live) == 3
    finally:
        store.close()
