"""Files into and out of a lease's folder around one command (``pools.transfers``)."""

from __future__ import annotations

import io
import sys
import tarfile
from pathlib import Path
from typing import Any

import aiohttp
import pytest
from kirocrew_server_pool_helpers import LINUX, World, enroll_token, lease_secret, pool_of, world

from kiro_crew.kirocrew_server.pools.transfers import collect_paths
from kiro_crew.kirocrew_server.sandboxes.base import SandboxError
from kiro_crew.kirocrew_server.sandboxes.runner_agent import RunnerAgent
from kiro_crew.kirocrew_server.sandboxes.runner_pool_agent import (
    LEASES_ONLY_ENGINE,
    pack_collected,
    unpack_upload,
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


def _tgz(files: dict[str, bytes]) -> bytes:
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w:gz") as tar:
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return raw.getvalue()


def _members(data: bytes) -> dict[str, bytes]:
    out: dict[str, bytes] = {}
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
        for member in tar.getmembers():
            if member.isfile():
                handle = tar.extractfile(member)
                assert handle is not None
                out[member.name] = handle.read()
    return out


async def _upload(w: World, lease_id: str, data: bytes, secret: dict[str, str]) -> tuple[int, Any]:
    status, body, _ = await w.ada.request(
        "POST",
        f"/api/v1/leases/{lease_id}/uploads",
        data=data,
        headers={"Content-Type": "application/gzip", **secret},
    )
    return status, body


@pytest.mark.asyncio
@pytest.mark.skipif(sys.platform == "win32", reason="the command is a POSIX shell line")
async def test_a_command_gets_its_upload_and_brings_back_what_it_names(tmp_path: Path) -> None:
    async with world(tmp_path) as w:
        pool = await pool_of(w, everyone=True)
        token = await enroll_token(w, pool["id"])
        agent = _agent(w, tmp_path / "state", token["secret"])
        async with aiohttp.ClientSession() as http:
            await agent.register(http)
            status, body, _ = await w.ada.post(
                "/api/v1/leases", {"kind": "aux", "pools": [pool["id"]]}
            )
            assert status == 201, body
            lease_id, secret = body["lease"]["id"], lease_secret(body)
            await agent.cycle(http, wait=0)

            status, body = await _upload(w, lease_id, _tgz({"src/in.txt": b"hello"}), secret)
            assert status == 201, body
            upload_id = body["upload"]["id"]
            assert upload_id.startswith("u-") and body["upload"]["size"] > 0

            path = f"/api/v1/leases/{lease_id}/exec"
            status, body, _ = await w.ada.post(
                path,
                {
                    "command": "mkdir -p out && tr a-z A-Z < src/in.txt > out/up.txt",
                    "upload_id": upload_id,
                    "collect": ["out", "missing.txt", "./out"],
                    "wait_seconds": 0,
                },
                headers=secret,
            )
            assert status == 202, body
            assert body["exec"]["collect"] == ["out", "missing.txt"]
            exec_id = body["exec"]["id"]
            for _ in range(50):
                await agent.cycle(http, wait=0)
                _s, got, _ = await w.ada.get(f"{path}/{exec_id}", headers=secret)
                if got["exec"]["state"] != "queued":
                    break
            done = got["exec"]
            assert done["state"] == "done" and done["exit_code"] == 0, done
            assert "missing.txt" in done["detail"]
            assert done["collected_bytes"] > 0

            async with w.client.get(
                f"{path}/{exec_id}/collected", headers=w.ada._headers(secret, False)
            ) as response:
                assert response.status == 200
                assert response.headers["Content-Type"] == "application/gzip"
                assert _members(await response.read()) == {"out/up.txt": b"HELLO"}

            # An administrator sees the lease but neither sends nor reads its files.
            status, _b, _ = await w.admin.request(
                "POST",
                f"/api/v1/leases/{lease_id}/uploads",
                data=b"x",
                headers={"Content-Type": "application/gzip"},
            )
            assert status == 404
            status, _b, _ = await w.admin.get(f"{path}/{exec_id}/collected")
            assert status == 404

            # A command naming an upload the lease does not have is refused.
            status, body, _ = await w.ada.post(
                path, {"command": "true", "upload_id": "u-bxpwtxo5hrcm7wln"}, headers=secret
            )
            assert status == 404 and body["error"]["code"] == "upload_not_found"
            status, body, _ = await w.ada.post(
                path, {"command": "true", "collect": ["../x"]}, headers=secret
            )
            assert status == 400 and body["error"]["code"] == "invalid_collect"

            folder = w.ctx.config.home / "transfers" / lease_id
            assert folder.is_dir()
            await w.ada.request("DELETE", f"/api/v1/leases/{lease_id}")
            assert not folder.exists()


@pytest.mark.asyncio
async def test_only_the_leases_runner_may_fetch_or_store_its_files(tmp_path: Path) -> None:
    async with world(tmp_path) as w:
        pool = await pool_of(w, everyone=True)
        token = await enroll_token(w, pool["id"])
        mine = await w.enroll(token["secret"], "mine", LINUX)
        other = await w.enroll(token["secret"], "other", LINUX)
        status, body, _ = await w.ada.post("/api/v1/leases", {"kind": "aux", "pools": [pool["id"]]})
        lease_id = body["lease"]["id"]
        await w.poll(mine["runner_token"])
        await w.poll(other["runner_token"])
        placed = await w.ada.get(f"/api/v1/leases/{lease_id}")
        holder = placed[1]["lease"]["runner_id"]
        stranger = other if holder == mine["runner_id"] else mine
        url = f"/runner/v1/leases/{lease_id}/uploads/u-bxpwtxo5hrcm7wln"
        async with w.client.get(
            url, headers={"Authorization": f"Bearer {stranger['runner_token']}"}
        ) as response:
            assert response.status == 404
        async with w.client.get(url) as response:
            assert response.status == 401
        async with w.client.put(
            f"/runner/v1/leases/{lease_id}/execs/x-bxpwtxo5hrcm7wln/collected",
            data=b"x",
            headers={"Authorization": f"Bearer {stranger['runner_token']}"},
        ) as response:
            assert response.status == 404


@pytest.mark.asyncio
async def test_an_upload_waits_for_the_lease_to_be_on_a_runner(tmp_path: Path) -> None:
    async with world(tmp_path) as w:
        pool = await pool_of(w, everyone=True, autoscale={"min": 0, "max": 2})
        status, body, _ = await w.ada.post("/api/v1/leases", {"kind": "aux", "pools": [pool["id"]]})
        assert status == 201 and body["lease"]["state"] == "waiting"
        status, body = await _upload(w, body["lease"]["id"], _tgz({"a": b"1"}), lease_secret(body))
        assert status == 409 and body["error"]["code"] == "lease_not_running"


def test_collect_paths_stay_inside_the_folder() -> None:
    assert collect_paths(["a/b", "./a/b", "c\\d"]) == ("a/b", "c/d")
    for bad in ("/etc/passwd", "../up", "a/../../up", ""):
        with pytest.raises(ValueError):
            collect_paths([bad])
    with pytest.raises(ValueError):
        collect_paths([f"f{i}" for i in range(65)])


def test_pack_skips_what_leaves_the_folder_and_unpack_refuses_an_escape(tmp_path: Path) -> None:
    folder = tmp_path / "work"
    (folder / "out").mkdir(parents=True)
    (folder / "out" / "a.txt").write_text("a", encoding="utf-8")
    outside = tmp_path / "secret.txt"
    outside.write_text("s", encoding="utf-8")
    try:
        (folder / "link.txt").symlink_to(outside)
    except OSError:
        pass  # no symlinks here: the path is simply missing, and skipped the same way
    archive = tmp_path / "out.tgz"
    skipped = pack_collected(folder, ["out", "link.txt", "nope"], archive, 1 << 20)
    assert set(skipped) == {"link.txt", "nope"}
    assert _members(archive.read_bytes()) == {"out/a.txt": b"a"}
    with pytest.raises(SandboxError):
        pack_collected(folder, ["out"], archive, 1)

    evil = tmp_path / "evil.tgz"
    evil.write_bytes(_tgz({"../escaped.txt": b"x"}))
    with pytest.raises(SandboxError):
        unpack_upload(evil, folder)
    assert not (tmp_path / "escaped.txt").exists()
