"""The runner agent in a pool: enrollment, facts, lease folders, rotation, drain, ephemeral.

The agent talks to a whole server on a loopback ``TestServer``; its engine is the
leases-only one (``--engine none``), so no container engine is needed.
Spec: ``docs/system-specs/modules/kirocrew-server.md`` section 4, Runner pools.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import aiohttp
import pytest
from kirocrew_server_pool_helpers import (
    LINUX,
    World,
    enroll_token,
    lease_secret,
    pool_of,
    run_out,
    world,
)

from kiro_crew.kirocrew_server.ids import new_lease_id
from kiro_crew.kirocrew_server.pools.leases import PARKED_LOST_DETAIL
from kiro_crew.kirocrew_server.pools.scaler import Scaler, ScalerError
from kiro_crew.kirocrew_server.pools.scaler import main as scaler_main
from kiro_crew.kirocrew_server.sandboxes.base import SandboxError
from kiro_crew.kirocrew_server.sandboxes.runner_agent import (
    RunnerAgent,
    RunnerState,
    lease_isolation_problem,
    main,
)
from kiro_crew.kirocrew_server.sandboxes.runner_pool_agent import (
    DELETION_COST_ANNOTATION,
    LEASES_ONLY_ENGINE,
    EcsProtection,
    LeaseWorkspaces,
    detect_facts,
    lease_command_argv,
    lease_command_env,
    protection_for,
    run_lease_command,
)
from kiro_crew.kirocrew_server.sandboxes.session_host import HOST_DIR


class RecordingProtection:
    name = "kubernetes"

    def __init__(self) -> None:
        self.calls: list[bool] = []

    async def set(self, http: aiohttp.ClientSession, busy: bool) -> None:
        self.calls.append(busy)


def _agent(w: World, state_dir: Path, token: str, **kw: Any) -> RunnerAgent:
    return RunnerAgent(
        server=str(w.client.make_url("")).rstrip("/"),
        token=token,
        name=kw.pop("name", "pool-1"),
        labels=[],
        capacity=2,
        state_dir=state_dir,
        engine=LEASES_ONLY_ENGINE,
        facts=kw.pop("facts", LINUX),
        **kw,
    )


async def _lease(w: World, pool_id: str) -> dict[str, Any]:
    status, body, _ = await w.ada.post("/api/v1/leases", {"kind": "workspace", "pools": [pool_id]})
    assert status == 201, body
    return {**body["lease"], "secret": lease_secret(body)}


@pytest.mark.asyncio
async def test_an_enrolled_runner_reports_facts_and_keeps_a_folder_per_lease(
    tmp_path: Path,
) -> None:
    async with world(tmp_path) as w:
        pool = await pool_of(w, everyone=True, hold={"minutes": 30})
        token = await enroll_token(w, pool["id"])
        agent = _agent(w, tmp_path / "state", token["secret"], protection=RecordingProtection())
        async with aiohttp.ClientSession() as http:
            await agent.register(http)
            assert agent.pooled and not agent.ephemeral
            assert RunnerState(tmp_path / "state").load(agent.server) is not None
            runner = w.ctx.store.runner(agent.runner_id)
            assert runner is not None and runner.facts["os"] == "linux"

            lease = await _lease(w, pool["id"])
            assert await agent.cycle(http, wait=0) == 1
            await agent._protect(http)
            folder = agent.workspaces.path(lease["id"])
            assert folder.is_dir() and (folder.stat().st_mode & 0o077) == 0
            _s, body, _ = await w.ada.get(f"/api/v1/leases/{lease['id']}")
            assert body["lease"]["state"] == "active"

            # A hold keeps the folder; the end removes it.
            await w.ada.post(f"/api/v1/leases/{lease['id']}/release", {})
            await agent.cycle(http, wait=0)
            assert folder.is_dir()
            await w.ada.request("DELETE", f"/api/v1/leases/{lease['id']}")
            assert await agent.cycle(http, wait=0) == 1
            await agent._protect(http)
            assert not folder.parent.exists()
            assert agent.protection is not None
            assert agent.protection.calls == [True, False]  # type: ignore[attr-defined]


@pytest.mark.asyncio
async def test_an_ephemeral_runner_serves_one_lease_and_writes_no_token(tmp_path: Path) -> None:
    async with world(tmp_path) as w:
        # An ephemeral pool autoscales: with no runner online a lease waits for one.
        pool = await pool_of(w, everyone=True, isolation="ephemeral", autoscale={"max": 3})
        token = await enroll_token(w, pool["id"])
        agent = _agent(w, tmp_path / "state", token["secret"], ephemeral=True)
        async with aiohttp.ClientSession() as http:
            await agent.register(http)
            assert not (tmp_path / "state" / "runner.json").exists()
            first = await _lease(w, pool["id"])
            # Spent at placement: a second lease waits instead of landing here too.
            second = await _lease(w, pool["id"])
            assert second["state"] == "waiting"
            await agent.cycle(http, wait=0)
            assert not agent._done()
            await w.ada.request("DELETE", f"/api/v1/leases/{first['id']}")
            await agent.cycle(http, wait=0)
            assert agent._done()

        # Gone quiet, its row is removed; the waiting lease stays for the next runner.
        w.pass_time(300)
        assert w.leases.sweep()["retired"] == 1
        assert w.ctx.store.runner(agent.runner_id) is None
        _s, body, _ = await w.ada.get(f"/api/v1/leases/{second['id']}")
        assert body["lease"]["state"] == "waiting"


@pytest.mark.asyncio
async def test_a_poll_that_asks_rotates_the_token_and_saves_it(tmp_path: Path) -> None:
    async with world(tmp_path) as w:
        pool = await pool_of(w, everyone=True)
        token = await enroll_token(w, pool["id"])
        agent = _agent(w, tmp_path / "state", token["secret"])
        async with aiohttp.ClientSession() as http:
            await agent.register(http)
            before = agent._runner_token
            w.pass_time(25 * 3600)
            await agent.cycle(http, wait=0)
            stored = RunnerState(tmp_path / "state").load(agent.server)
            assert stored is not None and stored[1] == agent._runner_token != before
            await agent.cycle(http, wait=0)  # the new token polls


@pytest.mark.asyncio
async def test_the_first_stop_drains_a_busy_runner_and_it_exits_once_idle(
    tmp_path: Path,
) -> None:
    async with world(tmp_path) as w:
        pool = await pool_of(w, everyone=True)
        token = await enroll_token(w, pool["id"])
        agent = _agent(w, tmp_path / "state", token["secret"])
        async with aiohttp.ClientSession() as http:
            await agent.register(http)
            lease = await _lease(w, pool["id"])
            await agent.cycle(http, wait=0)
            agent.stop()
            assert agent.draining and not agent._stopping.is_set()
            await agent.cycle(http, wait=0)
            runner = w.ctx.store.runner(agent.runner_id)
            assert runner is not None and runner.draining
            assert not agent._done()
            await w.ada.request("DELETE", f"/api/v1/leases/{lease['id']}")
            await agent.cycle(http, wait=0)
            assert agent._done()
        agent.stop()
        assert agent._stopping.is_set()


@pytest.mark.asyncio
async def test_a_runner_started_again_after_draining_itself_takes_work(tmp_path: Path) -> None:
    """A stop that drained it, then a kill and a start (a service restart): it serves again."""
    async with world(tmp_path) as w:
        pool = await pool_of(w, everyone=True)
        token = await enroll_token(w, pool["id"])
        first = _agent(w, tmp_path / "state", token["secret"])
        async with aiohttp.ClientSession() as http:
            await first.register(http)
            await _lease(w, pool["id"])
            await first.cycle(http, wait=0)
            first.stop()
            await first.cycle(http, wait=0)
            runner_id = first.runner_id
            assert w.ctx.store.runner(runner_id).draining
            again = _agent(w, tmp_path / "state", token["secret"])
            await again.register(http)
            await again.cycle(http, wait=0)
            assert not w.ctx.store.runner(runner_id).draining
            await again.cycle(http, wait=0)
            assert not w.ctx.store.runner(runner_id).draining


@pytest.mark.asyncio
async def test_a_drain_an_admin_set_outlives_a_restart(tmp_path: Path) -> None:
    async with world(tmp_path) as w:
        pool = await pool_of(w, everyone=True)
        token = await enroll_token(w, pool["id"])
        first = _agent(w, tmp_path / "state", token["secret"])
        async with aiohttp.ClientSession() as http:
            await first.register(http)
            await first.cycle(http, wait=0)
            status, _b, _h = await w.admin.post(
                f"/api/v1/admin/runners/{first.runner_id}/drain", {}
            )
            assert status == 204
            again = _agent(w, tmp_path / "state", token["secret"])
            await again.register(http)
            await again.cycle(http, wait=0)
            assert w.ctx.store.runner(first.runner_id).draining


@pytest.mark.asyncio
async def test_a_restarted_runner_serves_its_held_chats_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A chat lease outlives its runner's restart; its session host comes back with it."""
    async with world(tmp_path) as w:
        pool = await pool_of(w, everyone=True)
        token = await enroll_token(w, pool["id"])
        agent = _agent(w, tmp_path / "state", token["secret"])
        chat, step = new_lease_id(), new_lease_id()
        # What the runner left: the chat's folder holds its host's records, a step's does not.
        (agent.workspaces.path(chat) / HOST_DIR).mkdir(parents=True)
        agent.workspaces.path(step).mkdir(parents=True)
        started: list[str] = []
        monkeypatch.setattr(RunnerAgent, "_start_host", lambda self, lid, http: started.append(lid))
        async with aiohttp.ClientSession() as http:
            await agent.register(http)
            await agent.cycle(http, wait=0)
            await agent.cycle(http, wait=0)
        assert started == [chat]


def test_a_lease_folder_is_named_by_a_lease_id_only(tmp_path: Path) -> None:
    folders = LeaseWorkspaces(tmp_path)
    for bad in ("../x", "c-abc", ""):
        with pytest.raises(SandboxError):
            folders.path(bad)


def test_facts_say_what_this_machine_is() -> None:
    facts = detect_facts("docker", gpu=2)
    assert facts["os"] == sys.platform and facts["engine"] == "docker" and facts["gpu"] == 2
    assert facts["cpu"] >= 1 and "gpu" not in detect_facts("docker")


def test_protection_needs_its_platform() -> None:
    assert protection_for("") is None
    with pytest.raises(SandboxError, match="ECS_AGENT_URI"):
        protection_for("ecs", {})
    ecs = protection_for("ecs", {"ECS_AGENT_URI": "http://169.254.170.2/v3/x/"})
    assert isinstance(ecs, EcsProtection)
    assert ecs.url == "http://169.254.170.2/v3/x/task-protection/v1/state"
    with pytest.raises(SandboxError, match="service account"):
        protection_for("kubernetes", {})
    assert DELETION_COST_ANNOTATION == "controller.kubernetes.io/pod-deletion-cost"


def test_ephemeral_needs_an_enrollment_token(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code = main(
        [
            "--server",
            "http://127.0.0.1:1",
            "--token",
            "pcreg_x",
            "--ephemeral",
            "--state-dir",
            str(tmp_path),
        ]
    )
    assert code == 2 and "--ephemeral needs a pool enrollment token" in capsys.readouterr().err


@pytest.mark.asyncio
async def test_the_scaler_reads_demand_and_applies_only_a_change(tmp_path: Path) -> None:
    async with world(tmp_path) as w:
        pool = await pool_of(w, everyone=True, autoscale={"max": 5, "spare": 1})
        status, scale, _ = await w.admin.post(
            f"/api/v1/admin/pools/{pool['id']}/tokens", {"kind": "scale"}
        )
        assert status == 201
        applied: list[int] = []

        async def apply(count: int) -> None:
            applied.append(count)

        scaler = Scaler(
            server=str(w.client.make_url("")).rstrip("/"),
            pool_id=pool["id"],
            token=scale["secret"],
            apply=apply,
        )
        async with aiohttp.ClientSession() as http:
            assert await scaler.tick(http) == 1  # the spare
            await scaler.tick(http)
            await _lease(w, pool["id"])
            assert await scaler.tick(http) == 2
            assert applied == [1, 2]
            bad = Scaler(server=scaler.server, pool_id=pool["id"], token="pcs_scale_nope")
            with pytest.raises(ScalerError, match="refused"):
                await bad.tick(http)


def test_the_scaler_checks_its_flags(capsys: pytest.CaptureFixture[str]) -> None:
    base = ["--server", "https://crews.example.com", "--pool", "p-bxpwtxo5hrcm7wln"]
    assert scaler_main([*base, "--token", "pcr_x", "--once"]) == 2
    assert "scale token" in capsys.readouterr().err
    assert scaler_main([*base, "--token", "pcs_scale_x", "--ecs-cluster", "c", "--once"]) == 2
    assert "go together" in capsys.readouterr().err


@pytest.mark.asyncio
async def test_an_expired_hold_saves_parks_and_a_resume_restores_the_folder(
    tmp_path: Path,
) -> None:
    async with world(tmp_path) as w:
        pool = await pool_of(
            w,
            everyone=True,
            hold={"minutes": 10},
            snapshots={"enabled": True, "retention_days": 2},
        )
        token = await enroll_token(w, pool["id"])
        agent = _agent(w, tmp_path / "state", token["secret"])
        async with aiohttp.ClientSession() as http:
            await agent.register(http)
            lease = await _lease(w, pool["id"])
            path = f"/api/v1/leases/{lease['id']}"
            await agent.cycle(http, wait=0)
            folder = agent.workspaces.path(lease["id"])
            (folder / "notes.txt").write_text("keep me", encoding="utf-8")
            await w.ada.post(path + "/release", {})

            w.pass_time(11 * 60)
            await agent.cycle(http, wait=0)  # stays seen
            w.leases.sweep()
            _s, body, _ = await w.ada.get(path)
            assert body["lease"]["state"] == "saving"
            await run_out(agent, http)  # packs, uploads, reports
            await agent.cycle(http, wait=0)  # the folder's lease_end
            _s, body, _ = await w.ada.get(path)
            parked = body["lease"]
            assert parked["state"] == "parked" and parked["has_snapshot"]
            assert parked["runner_id"] is None
            assert parked["parked_until"] == w.clock.now + 2 * 86400
            assert not folder.parent.exists()
            stored = list((w.ctx.config.home / "snapshots").glob("*.snap"))
            assert len(stored) == 1 and b"keep me" not in stored[0].read_bytes()

            await w.ada.post(path + "/resume", {})
            await run_out(agent, http)
            _s, body, _ = await w.ada.get(path)
            assert body["lease"]["state"] == "active"
            assert (folder / "notes.txt").read_text(encoding="utf-8") == "keep me"

            # Its runner goes quiet: a restored lease parks from its snapshot again.
            w.pass_time(601)
            w.leases.sweep()
            _s, body, _ = await w.ada.get(path)
            assert body["lease"]["state"] == "parked"
            assert body["lease"]["detail"] == PARKED_LOST_DETAIL

            await w.ada.request("DELETE", path)
            assert not list((w.ctx.config.home / "snapshots").glob("*.snap"))


@pytest.mark.asyncio
async def test_only_the_saving_runner_may_upload_a_snapshot(tmp_path: Path) -> None:
    async with world(tmp_path) as w:
        pool = await pool_of(w, everyone=True, snapshots={"enabled": True})
        token = await enroll_token(w, pool["id"])
        other = await w.enroll(token["secret"], "other", LINUX)
        async with w.client.put(
            "/runner/v1/snapshots/w-bxpwtxo5hrcm7wln",
            data=b"x",
            headers={"Authorization": f"Bearer {other['runner_token']}"},
        ) as response:
            assert response.status == 404
        async with w.client.put("/runner/v1/snapshots/w-bxpwtxo5hrcm7wln", data=b"x") as response:
            assert response.status == 401


@pytest.mark.asyncio
@pytest.mark.skipif(sys.platform == "win32", reason="the command is a POSIX shell line")
async def test_a_command_runs_in_the_lease_folder_and_reports_its_output(
    tmp_path: Path,
) -> None:
    async with world(tmp_path) as w:
        pool = await pool_of(w, everyone=True)
        token = await enroll_token(w, pool["id"])
        agent = _agent(w, tmp_path / "state", token["secret"])
        async with aiohttp.ClientSession() as http:
            await agent.register(http)
            lease = await _lease(w, pool["id"])
            await agent.cycle(http, wait=0)
            path = f"/api/v1/leases/{lease['id']}/exec"

            status, body, _ = await w.ada.post(
                path,
                {
                    "command": "echo hi > made.txt; pwd; echo ${KIROCREW_SERVER_RUNNER_TOKEN:-none}; exit 3",
                    "wait_seconds": 0,
                },
                headers=lease["secret"],
            )
            assert status == 202 and body["exec"]["state"] == "queued"
            exec_id = body["exec"]["id"]
            await agent.cycle(http, wait=0)  # claims it; it runs in the background
            for _ in range(50):
                await agent.cycle(http, wait=0)
                _s, got, _ = await w.ada.get(f"{path}/{exec_id}", headers=lease["secret"])
                if got["exec"]["state"] != "queued":
                    break
            done = got["exec"]
            folder = agent.workspaces.path(lease["id"])
            assert done["state"] == "done" and done["exit_code"] == 3
            assert done["output"].splitlines() == [str(folder), "none"]
            assert (folder / "made.txt").read_text(encoding="utf-8") == "hi\n"

            # A held lease wakes for a command; an ended one takes none.
            await w.ada.post(f"/api/v1/leases/{lease['id']}/release", {})
            status, body, _ = await w.ada.post(
                path, {"command": "true", "wait_seconds": 0}, headers=lease["secret"]
            )
            assert status == 202
            await w.ada.request("DELETE", f"/api/v1/leases/{lease['id']}")
            _s, got, _ = await w.ada.get(f"{path}/{body['exec']['id']}", headers=lease["secret"])
            assert got["exec"]["state"] == "failed"
            status, body, _ = await w.ada.post(path, {"command": "true"}, headers=lease["secret"])
            assert status == 409 and body["error"]["code"] == "lease_not_running"


@pytest.mark.asyncio
async def test_a_command_times_out_and_another_persons_lease_is_not_found(
    tmp_path: Path,
) -> None:
    async with world(tmp_path) as w:
        pool = await pool_of(w, everyone=True)
        token = await enroll_token(w, pool["id"])
        agent = _agent(w, tmp_path / "state", token["secret"])
        async with aiohttp.ClientSession() as http:
            await agent.register(http)
            lease = await _lease(w, pool["id"])
            await agent.cycle(http, wait=0)
        # An admin may read any lease, but a command runs only as the lease's owner.
        status, body, _ = await w.admin.post(
            f"/api/v1/leases/{lease['id']}/exec", {"command": "true"}
        )
        assert status == 404 and body["error"]["code"] == "not_found"
        folder = tmp_path / "f"
        folder.mkdir()
        code, _out, detail = await run_lease_command(
            f'"{sys.executable}" -c "import time; time.sleep(30)"',
            folder,
            timeout=0,
            lease_id="l-bxpwtxo5hrcm7wln",
        )
        assert code is None and detail == "stopped after 0 seconds"


def test_a_pool_runner_must_isolate_lease_commands() -> None:
    base = {"pooled": True, "engine": "docker"}
    assert "--lease-image" in lease_isolation_problem(
        ephemeral=False, lease_image="", unisolated=False, **base
    )
    assert not lease_isolation_problem(ephemeral=True, lease_image="", unisolated=False, **base)
    assert not lease_isolation_problem(ephemeral=False, lease_image="img", unisolated=False, **base)
    assert not lease_isolation_problem(ephemeral=False, lease_image="", unisolated=True, **base)
    assert "container engine" in lease_isolation_problem(
        pooled=True,
        engine="none",
        ephemeral=True,
        lease_image="img",
        unisolated=False,
    )


def test_a_contained_command_mounts_only_its_folder(tmp_path: Path) -> None:
    argv = lease_command_argv(
        "make", tmp_path, engine="/usr/bin/docker", image="builder:1", lease_id="l-abc"
    )
    assert argv[:3] == ["/usr/bin/docker", "run", "--rm"]
    assert ["-v", f"{tmp_path}:/workspace"] == argv[argv.index("-v") : argv.index("-v") + 2]
    assert "--cap-drop" in argv and argv[-4:] == ["builder:1", "/bin/sh", "-c", "make"]
    folder = tmp_path / "l-abc" / "work"
    env = lease_command_env(folder, "l-abc")
    assert env["HOME"] == str(folder) and env["KIROCREW_LEASE_ID"] == "l-abc"
    assert not any("TOKEN" in k for k in env)
