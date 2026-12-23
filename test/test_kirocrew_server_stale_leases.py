"""A runner back from ``runner_lost`` clears its failed leases' folders; temp files live beside a folder.

A lease that fails ``runner_lost`` queues no ``lease_end``. The runner lists the
folders it keeps in each poll and the server names the ones no live lease owns
(``stale_leases``), with the pool's ``purge``. A process lease's temporary files
go to ``tmp`` beside its folder, so they leave with it. Spec:
``docs/system-specs/modules/kirocrew-server.md`` section 4, Runner pools.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import aiohttp
import pytest
from kirocrew_server_pool_helpers import LINUX, World, enroll_token, pool_of, world

from kiro_crew.kirocrew_server.pools.leases import RUNNER_LOST_SECONDS
from kiro_crew.kirocrew_server.sandboxes.runner_agent import RunnerAgent
from kiro_crew.kirocrew_server.sandboxes.runner_pool_agent import (
    LEASES_ONLY_ENGINE,
    TMP_DIR,
    lease_command_env,
)


def _agent(w: World, state_dir: Path, token: str) -> RunnerAgent:
    return RunnerAgent(
        server=str(w.client.make_url("")).rstrip("/"),
        token=token,
        name="pool-1",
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


@pytest.mark.asyncio
async def test_a_poll_names_the_folders_no_live_lease_owns(tmp_path: Path) -> None:
    async with world(tmp_path) as w:
        pool = await pool_of(w, everyone=True)
        token = await enroll_token(w, pool["id"])
        runner = await w.enroll(token["secret"], "r1", LINUX)
        live = await _lease(w, pool["id"])
        await w.poll(runner["runner_token"])
        gone = "l-" + "a" * 16
        status, answer = await w.runner_call(
            "/runner/v1/poll",
            runner["runner_token"],
            {"wait": 0, "leases": [live["id"], gone, "../etc"]},
        )
        assert status == 200, answer
        assert answer["stale_leases"] == [{"lease_id": gone, "purge": True}]
        _s, again = await w.runner_call(
            "/runner/v1/poll", runner["runner_token"], {"wait": 0, "leases": [live["id"]]}
        )
        assert "stale_leases" not in again


@pytest.mark.asyncio
async def test_a_pool_without_purge_names_stale_folders_without_it(tmp_path: Path) -> None:
    async with world(tmp_path) as w:
        pool = await pool_of(w, everyone=True, cleanup={"purge": False})
        token = await enroll_token(w, pool["id"])
        runner = await w.enroll(token["secret"], "r1", LINUX)
        lease = await _lease(w, pool["id"])
        await w.poll(runner["runner_token"])
        await w.ada.request("DELETE", f"/api/v1/leases/{lease['id']}")
        _s, answer = await w.runner_call(
            "/runner/v1/poll", runner["runner_token"], {"wait": 0, "leases": [lease["id"]]}
        )
        assert answer["stale_leases"] == [{"lease_id": lease["id"]}]


@pytest.mark.asyncio
async def test_a_runner_back_from_lost_clears_its_failed_leases_folders(tmp_path: Path) -> None:
    async with world(tmp_path) as w:
        pool = await pool_of(w, everyone=True)
        token = await enroll_token(w, pool["id"])
        agent = _agent(w, tmp_path / "state", token["secret"])
        async with aiohttp.ClientSession() as http:
            await agent.register(http)
            lease = await _lease(w, pool["id"])
            await agent.cycle(http, wait=0)
            home = agent.workspaces.path(lease["id"]).parent
            assert (home / TMP_DIR).is_dir()

            # Unseen past the limit, its lease fails with no lease_end queued.
            w.pass_time(RUNNER_LOST_SECONDS + 1)
            w.leases.sweep()
            failed = w.ctx.store.runner_lease(lease["id"])
            assert failed is not None and failed.end_reason == "runner_lost"

            await agent.cycle(http, wait=0)  # back: its poll lists the folder
            assert not home.exists()


def test_a_process_lease_keeps_its_temporary_files_beside_its_folder(tmp_path: Path) -> None:
    folder = tmp_path / "l-abc" / "work"
    folder.mkdir(parents=True)
    env = lease_command_env(folder, "l-abc")
    tmp = str(tmp_path / "l-abc" / TMP_DIR)
    assert env["TMPDIR"] == env["TEMP"] == env["TMP"] == tmp
    assert Path(tmp).is_dir() and env["HOME"] == str(folder)
