"""This computer runs its person's own work for a connected server: end to end.

A real Kiro Crew Server runs in-process; the gateway's desktop runner
service registers this computer with the person's own API token and runs the
pool runner agent; an agent's ``runner_run`` naming the desktops' pool lands
here, and turning the switch off removes the desktop on the server. Faked: the
vault rows, the config switch and the runner_pools switch, which their own
tests cover.
"""

from __future__ import annotations

import base64
import contextlib
import sys
from pathlib import Path
from typing import Any, AsyncIterator

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from kirocrew_server_pool_helpers import World, enroll_token, pool_of, world

from kiro_crew.config.paths import config_dir
from kiro_crew.config.sections_connected_servers import desktop_runner_off_ids
from kiro_crew.connected_servers import desktop_runner, store
from kiro_crew.connected_servers.store import Connection
from kiro_crew.dashboard.handlers import connected_server_runners as routes
from kiro_crew.mcp_tools import runner_pools as tools
from kiro_crew.sandbox import detect_backend

SESSION = "dashboard:abc"
SID = "ps-0123456789ab"

#: What a desktop runs starts in this computer's sandbox, or not at all.
runs_here = pytest.mark.skipif(
    sys.platform == "win32" or detect_backend() == "none",
    reason="the command is a POSIX shell line and needs an OS sandbox",
)


@web.middleware
async def _internal(request: web.Request, handler: Any) -> web.StreamResponse:
    request["internal_auth"] = True
    return await handler(request)


@contextlib.asynccontextmanager
async def _desktop(
    w: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, off: set[str]
) -> AsyncIterator[tuple[TestClient, desktop_runner.DesktopRunners]]:
    status, body, _ = await w.ada.post("/api/v1/me/tokens", {"name": "gateway"})
    assert status == 201, body
    row = {"id": SID, "url": str(w.client.make_url("")).rstrip("/"), "name": "Corp"}
    vault: dict[str, desktop_runner.Registration] = {}
    monkeypatch.setattr(store, "servers", lambda: [row])
    monkeypatch.setattr(
        store, "connection", lambda _id: Connection(body["secret"], "t", "Ada", "ada@corp")
    )
    monkeypatch.setattr(desktop_runner, "is_on", lambda sid: sid not in off)
    monkeypatch.setattr(desktop_runner, "registration", vault.get)
    monkeypatch.setattr(desktop_runner, "keep_registration", vault.__setitem__)
    monkeypatch.setattr(desktop_runner, "forget_registration", lambda sid: vault.pop(sid, None))
    monkeypatch.setattr(desktop_runner, "forget_setting", lambda sid: off.discard(sid))
    monkeypatch.setattr(desktop_runner, "state_dir", lambda sid: tmp_path / "desktop" / sid)
    monkeypatch.setattr(desktop_runner, "desktop_name", lambda: "ada-pc")
    monkeypatch.setattr(routes, "session_key_is_attested", lambda _r, key: key == SESSION)
    monkeypatch.setattr("kiro_crew.connected_servers.flag.refusal", lambda cfg=None: None)
    app = web.Application(middlewares=[_internal], client_max_size=60 * (1 << 20))
    app.router.add_post("/api/connected-servers/runner-targets", routes.api_runner_targets)
    app.router.add_post("/api/connected-servers/runner-run", routes.api_runner_run)
    gateway = TestClient(TestServer(app))
    await gateway.start_server()
    runners = desktop_runner.DesktopRunners()
    try:
        yield gateway, runners
    finally:
        await runners.close()
        await gateway.close()


async def _call(gateway: TestClient, path: str, body: Any) -> tuple[int, Any]:
    async with gateway.post(path, json=body, headers={"X-Session-Key": SESSION}) as response:
        return response.status, await response.json()


@pytest.mark.asyncio
@runs_here
async def test_a_thread_sends_a_step_to_the_persons_own_desktop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with world(tmp_path / "server") as w:
        off: set[str] = set()
        async with _desktop(w, tmp_path, monkeypatch, off) as (gateway, runners):
            await runners.reconcile()
            assert runners.status(SID)["state"] == "ready"
            _s, listed, _ = await w.ada.get("/api/v1/me/desktops")
            assert [d["name"] for d in listed["desktops"]] == ["ada-pc"]

            status, body = await _call(gateway, "/api/connected-servers/runner-targets", {})
            assert status == 200, body
            [row] = body["pools"]
            assert row["desktop"] is True

            # Not named, the desktop is never picked: a step only goes there on purpose.
            status, body = await _call(
                gateway, "/api/connected-servers/runner-run", {"command": "true", "keep": False}
            )
            assert body["code"] == "no_pools", body

            work = tmp_path / "thread"
            work.mkdir()
            (work / "in.txt").write_text("hello", encoding="utf-8")
            archive, _sent, _skipped = tools.pack(work, ["in.txt"])
            run = {
                "command": "tr a-z A-Z < in.txt",
                "pool": row["pool"],
                "archive": base64.b64encode(archive).decode("ascii"),
                "wait_seconds": 30,
                "keep": False,
            }
            status, body = await _call(gateway, "/api/connected-servers/runner-run", run)
            assert status == 200, body
            assert body["status"] == "done" and body["output"] == "HELLO", body
            assert body["runner"]["name"] == "ada-pc"

            # Off: the desktop leaves the server, and nothing polls for it here.
            off.add(SID)
            await runners.reconcile()
            assert runners.status(SID)["state"] == "off"
            _s, listed, _ = await w.ada.get("/api/v1/me/desktops")
            assert listed["desktops"] == []


@pytest.mark.asyncio
@runs_here
async def test_a_step_sent_to_the_desktop_cannot_change_what_governs_the_agent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Else an agent leaves its own sandbox by sending itself a step."""
    policy = config_dir() / "security_policy.json"
    policy.parent.mkdir(parents=True, exist_ok=True)
    governed = '{"version": 1, "boot": {}}'
    policy.write_text(governed, encoding="utf-8")
    async with world(tmp_path / "server") as w:
        async with _desktop(w, tmp_path, monkeypatch, set()) as (gateway, runners):
            await runners.reconcile()
            _s, body = await _call(gateway, "/api/connected-servers/runner-targets", {})
            [row] = body["pools"]
            run = {
                "command": f"echo mine > here; cat here; echo open > '{policy}'",
                "pool": row["pool"],
                "wait_seconds": 30,
                "keep": False,
            }
            _s, body = await _call(gateway, "/api/connected-servers/runner-run", run)
            assert body["output"].startswith("mine"), body
            assert policy.read_text(encoding="utf-8") == governed


@pytest.mark.asyncio
async def test_bobs_runner_pool_work_never_reaches_adas_desktop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with world(tmp_path / "server") as w:
        pool = await pool_of(w, everyone=True)
        await enroll_token(w, pool["id"])
        async with _desktop(w, tmp_path, monkeypatch, set()) as (_gateway, runners):
            await runners.reconcile()
            _s, listed, _ = await w.admin.get("/api/v1/compute")
            # The admin has no desktop here: the desktops' pool is not theirs to use.
            assert not any(p["desktop"] for p in listed["choices"])


def test_the_off_list_keeps_only_server_ids() -> None:
    assert desktop_runner_off_ids(["ps-0123456789ab", "x", 3, "ps-0123456789ab"]) == [
        "ps-0123456789ab"
    ]
    assert desktop_runner_off_ids(None) == []


def test_the_switch_is_on_until_turned_off_and_is_kept_in_config() -> None:
    assert desktop_runner.is_on(SID) is True
    desktop_runner.set_on(SID, False)
    assert desktop_runner.is_on(SID) is False
    assert desktop_runner.is_on("ps-ba9876543210") is True
    desktop_runner.set_on(SID, True)
    assert desktop_runner.is_on(SID) is True


@pytest.mark.asyncio
async def test_a_vault_that_cannot_be_read_now_does_not_replace_the_desktop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class _Locked:
        def get(self, _name: str) -> None:
            raise OSError("the vault's key could not be read")

        def delete_sync(self, _name: str) -> None:
            pass

    stored = desktop_runner.registration
    async with world(tmp_path / "server") as w:
        off: set[str] = set()
        async with _desktop(w, tmp_path, monkeypatch, off) as (_gateway, runners):
            readable = desktop_runner.registration
            await runners.reconcile()
            _s, listed, _ = await w.ada.get("/api/v1/me/desktops")
            [desktop] = listed["desktops"]
            await runners._stop(SID)

            monkeypatch.setattr(desktop_runner, "_vault", _Locked)
            monkeypatch.setattr(desktop_runner, "registration", stored)
            await runners.reconcile()
            assert runners.status(SID) == {"state": "failed", "detail": "unreadable"}
            _s, listed, _ = await w.ada.get("/api/v1/me/desktops")
            assert [d["id"] for d in listed["desktops"]] == [desktop["id"]]

            monkeypatch.setattr(desktop_runner, "registration", readable)
            runners.kick(SID)
            await runners.reconcile()
            assert runners.status(SID)["state"] == "ready"
            _s, listed, _ = await w.ada.get("/api/v1/me/desktops")
            assert [d["id"] for d in listed["desktops"]] == [desktop["id"]]

            # Turned off, an entry that stays unreadable is dropped: the way out.
            monkeypatch.setattr(desktop_runner, "registration", stored)
            off.add(SID)
            await runners.reconcile()
            assert runners.status(SID)["state"] == "off"
