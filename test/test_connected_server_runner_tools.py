"""``runner_targets`` and ``runner_run`` end to end: tool, gateway route, server, runner.

A real Kiro Crew Server runs in-process with one pool and a real
runner agent polling it; the gateway's two routes run on a second loopback
listener, signed in with the person's own API token. Faked: the transport's
session attestation, the runner_pools switch and the vault row, which their own
tests cover.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import io
import json
import sys
import tarfile
from pathlib import Path
from typing import Any, AsyncIterator

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from kirocrew_server_pool_helpers import LINUX, World, enroll_token, pool_of, world

from kiro_crew.connected_servers import runner_run, store
from kiro_crew.connected_servers.store import Connection
from kiro_crew.dashboard.handlers import connected_server_runners as routes
from kiro_crew.kirocrew_server.sandboxes.runner_agent import RunnerAgent
from kiro_crew.kirocrew_server.sandboxes.runner_pool_agent import LEASES_ONLY_ENGINE
from kiro_crew.mcp_tools import runner_pools as tools

SESSION = "dashboard:abc"


@web.middleware
async def _internal(request: web.Request, handler: Any) -> web.StreamResponse:
    request["internal_auth"] = True
    return await handler(request)


@contextlib.asynccontextmanager
async def _gateway(w: World, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[TestClient]:
    status, body, _ = await w.ada.post("/api/v1/me/tokens", {"name": "gateway"})
    assert status == 201, body
    row = {"id": "ps-0123456789ab", "url": str(w.client.make_url("")).rstrip("/"), "name": "Corp"}
    monkeypatch.setattr(store, "servers", lambda: [row])
    monkeypatch.setattr(
        store, "connection", lambda _id: Connection(body["secret"], "t", "Ada", "ada@corp")
    )
    monkeypatch.setattr(routes, "session_key_is_attested", lambda _r, key: key == SESSION)
    monkeypatch.setattr("kiro_crew.connected_servers.flag.refusal", lambda cfg=None: None)
    app = web.Application(middlewares=[_internal], client_max_size=60 * (1 << 20))
    app.router.add_post("/api/connected-servers/runner-targets", routes.api_runner_targets)
    app.router.add_post("/api/connected-servers/runner-run", routes.api_runner_run)
    gateway = TestClient(TestServer(app))
    await gateway.start_server()
    try:
        yield gateway
    finally:
        await gateway.close()


@contextlib.asynccontextmanager
async def _runner(w: World, tmp_path: Path, secret: str) -> AsyncIterator[RunnerAgent]:
    agent = RunnerAgent(
        server=str(w.client.make_url("")).rstrip("/"),
        token=secret,
        name="mini-1",
        labels=[],
        capacity=2,
        state_dir=tmp_path / "state",
        engine=LEASES_ONLY_ENGINE,
        facts=LINUX,
    )
    async with aiohttp.ClientSession() as http:
        await agent.register(http)

        async def loop() -> None:
            while True:
                await agent.cycle(http, wait=1)

        task = asyncio.ensure_future(loop())
        try:
            yield agent
        finally:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task


async def _call(gateway: TestClient, path: str, body: Any) -> tuple[int, Any]:
    async with gateway.post(path, json=body, headers={"X-Session-Key": SESSION}) as response:
        return response.status, await response.json()


@pytest.mark.asyncio
@pytest.mark.skipif(sys.platform == "win32", reason="the command is a POSIX shell line")
async def test_an_agent_borrows_a_runner_sends_files_and_gets_results_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with world(tmp_path / "server") as w:
        pool = await pool_of(w, everyone=True, hold={"minutes": 30})
        token = await enroll_token(w, pool["id"])
        async with _gateway(w, monkeypatch) as gateway, _runner(w, tmp_path, token["secret"]):
            status, body = await _call(gateway, "/api/connected-servers/runner-targets", {})
            assert status == 200, body
            assert body["server"] == "Corp"
            [row] = body["pools"]
            # The pool is offered through the Default compute group that shares it.
            assert row["pool"] == "Default" and row["lends_runners"] is True
            assert row["machines"][0]["kind"].startswith("x86_64 · Linux")

            work = tmp_path / "thread"
            (work / "src").mkdir(parents=True)
            (work / "src" / "in.txt").write_text("hello", encoding="utf-8")
            archive, sent, skipped = tools.pack(work, ["src"])
            assert sent == 1 and not skipped
            run = {
                "command": "mkdir -p out && tr a-z A-Z < src/in.txt > out/up.txt && echo built",
                "requires": {"os": "linux"},
                "archive": base64.b64encode(archive).decode("ascii"),
                "collect": ["out"],
                "wait_seconds": 30,
            }
            status, body = await _call(gateway, "/api/connected-servers/runner-run", run)
            assert status == 200, body
            assert body["status"] == "done" and body["exit_code"] == 0, body
            assert body["output"].strip() == "built"
            assert body["runner"]["name"] == "mini-1"
            assert body["held_until"]
            assert tools.unpack(work, base64.b64decode(body["collected"])) == ["out/up.txt"]
            assert (work / "out" / "up.txt").read_text(encoding="utf-8") == "HELLO"
            first = body["lease_id"]

            # The same chat and requirement take the held runner back: its folder stays.
            again = {"command": "cat out/up.txt", "requires": {"os": "linux"}, "wait_seconds": 30}
            status, body = await _call(gateway, "/api/connected-servers/runner-run", again)
            assert status == 200, body
            assert body["lease_id"] == first and body["output"] == "HELLO"

            # Nothing in the pool is a Mac: refused at once, naming what is missing.
            mac = {"command": "true", "requires": {"os": "macos"}, "keep": False}
            status, body = await _call(gateway, "/api/connected-servers/runner-run", mac)
            assert status == 409 and body["code"] == "unsatisfiable", body
            assert "macos" in body["error"]


@pytest.mark.asyncio
async def test_the_routes_refuse_an_unattested_caller_and_a_switched_off_preview(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with world(tmp_path / "server") as w, _gateway(w, monkeypatch) as gateway:
        async with gateway.post(
            "/api/connected-servers/runner-targets", json={}, headers={"X-Session-Key": "other"}
        ) as response:
            assert response.status == 403
            assert (await response.json())["code"] == "session_unattested"
        monkeypatch.setattr("kiro_crew.connected_servers.flag.refusal", lambda cfg=None: "off")
        status, body = await _call(gateway, "/api/connected-servers/runner-targets", {})
        assert status == 409 and body["code"] == "feature_off"


@pytest.mark.asyncio
async def test_a_run_that_outlasts_its_wait_answers_a_continue_value(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with world(tmp_path / "server") as w:
        pool = await pool_of(w, everyone=True, autoscale={"min": 0, "max": 2})
        async with _gateway(w, monkeypatch) as gateway:
            run = {"command": "true", "wait_seconds": 1}
            status, body = await _call(gateway, "/api/connected-servers/runner-run", run)
            assert status == 200, body
            assert body["status"] == "waiting" and body["continue"] == body["lease_id"]
            # The next call with it finds the same lease, still waiting for a runner.
            run["continue"] = body["continue"]
            status, again = await _call(gateway, "/api/connected-servers/runner-run", run)
            assert again["status"] == "waiting" and again["lease_id"] == body["lease_id"]
        assert pool["id"]


def test_pack_sends_no_link_and_nothing_outside_the_folder(tmp_path: Path) -> None:
    work = tmp_path / "thread"
    work.mkdir()
    (work / "a.txt").write_text("a", encoding="utf-8")
    (tmp_path / "outside").write_text("o", encoding="utf-8")
    try:
        (work / "link.txt").symlink_to(tmp_path / "outside")
    except OSError:
        (work / "link.txt").write_bytes(b"")  # no symlinks here; skipped below anyway
        (work / "link.txt").unlink()
    archive, sent, skipped = tools.pack(work, ["a.txt", "link.txt", "../outside", "missing"])
    with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as tar:
        names = tar.getnames()
    assert names == ["a.txt"] and sent == 1
    assert set(skipped) == {"link.txt", "../outside", "missing"}


def test_runner_run_sends_the_tracked_files_and_unpacks_what_comes_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    work = tmp_path / "thread"
    work.mkdir()
    (work / "tracked.txt").write_text("t", encoding="utf-8")
    (work / "untracked.txt").write_text("u", encoding="utf-8")
    monkeypatch.setattr(tools, "_tracked", lambda _folder: ["tracked.txt"])
    monkeypatch.setattr(tools.mcp_core, "require_strict_session_key", lambda refusal: (SESSION, ""))
    back = io.BytesIO()
    with tarfile.open(fileobj=back, mode="w:gz") as tar:
        info = tarfile.TarInfo("dist/app.bin")
        info.size = 3
        tar.addfile(info, io.BytesIO(b"bin"))
    seen: dict[str, Any] = {}

    def post(path: str, body: dict[str, Any], **kw: Any) -> dict[str, Any]:
        seen.update(path=path, body=body)
        return {
            "status": "done",
            "exit_code": 0,
            "output": "ok",
            "collected": base64.b64encode(back.getvalue()).decode("ascii"),
        }

    monkeypatch.setattr(tools.mcp_core, "_post", post)
    answer = json.loads(
        tools.runner_run(
            "runner_run",
            {"command": "make", "workdir": str(work), "bring_back": ["dist"], "keep": False},
        )
    )
    assert seen["path"] == tools.RUN_PATH
    assert seen["body"]["collect"] == ["dist"] and seen["body"]["keep"] is False
    with tarfile.open(
        fileobj=io.BytesIO(base64.b64decode(seen["body"]["archive"])), mode="r:gz"
    ) as tar:
        assert tar.getnames() == ["tracked.txt"]
    assert answer["files_sent"] == 1 and answer["files_brought_back"] == ["dist/app.bin"]
    assert "collected" not in answer
    assert (work / "dist" / "app.bin").read_bytes() == b"bin"


def test_a_label_names_one_chat_and_one_requirement() -> None:
    one = runner_run.label_for("a", {"os": "macos"}, "")
    assert one == runner_run.label_for("a", {"os": "macos"}, "")
    assert one != runner_run.label_for("b", {"os": "macos"}, "")
    assert one != runner_run.label_for("a", {"os": "linux"}, "")
    assert one.startswith(runner_run.LABEL_PREFIX) and len(one) <= 120


def test_a_runners_facts_read_the_way_a_person_writes_them() -> None:
    facts = {"arch": "arm64", "os": "macos", "os_version": "15.6", "cpu": 10, "memory_gb": 32.0}
    assert runner_run.facts_text(facts) == "arm64 · macOS 15.6 · 10 CPU · 32 GB"
    assert runner_run.facts_text({"os": "linux", "memory_gb": 15.5}) == "Linux · 15.5 GB"


def _tool(monkeypatch: pytest.MonkeyPatch, answer: Any) -> list[dict[str, Any]]:
    """The tool in a verified chat whose gateway says ``answer``; the bodies it was sent."""
    sent: list[dict[str, Any]] = []

    def post(_path: str, body: dict[str, Any], **_kw: Any) -> Any:
        sent.append(body)
        return answer

    monkeypatch.setattr(tools.mcp_core, "require_strict_session_key", lambda refusal: (SESSION, ""))
    monkeypatch.setattr(tools.mcp_core, "_post", post)
    return sent


def test_an_unverified_chat_borrows_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    sent = _tool(monkeypatch, {})
    monkeypatch.setattr(tools.mcp_core, "require_strict_session_key", lambda refusal: ("", refusal))
    for name, tool in tools.HANDLERS.items():
        assert tool(name, {"command": "make"}).startswith("Refused:")
    assert sent == []


def test_a_gateway_that_refuses_or_does_not_answer_is_said_so(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = {"command": "make", "workdir": str(tmp_path), "send": []}
    _tool(monkeypatch, {"error": "Every runner is busy.", "code": "POOL_FULL"})
    assert tools.runner_targets("", {}) == "Error: Every runner is busy. (POOL_FULL)"
    assert tools.runner_run("", run) == "Error: Every runner is busy. (POOL_FULL)"
    _tool(monkeypatch, None)
    assert "did not answer" in tools.runner_targets("", {"server": "Corp"})
    # The command may have run: the agent must not be told that it did not.
    assert "nothing is known about the command" in tools.runner_run("", run)


def test_what_cannot_be_sent_or_unpacked_does_not_lose_the_answer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    done = {"status": "done", "exit_code": 0, "output": "x" * 20000}
    sent = _tool(monkeypatch, {**done, "collected": base64.b64encode(b"cut sh").decode()})
    run = {"command": "make", "workdir": str(tmp_path), "bring_back": ["dist"]}
    answer = json.loads(tools.runner_run("", {**run, "send": [f"no-{n}" for n in range(25)]}))
    assert answer["status"] == "done" and "could not be unpacked" in answer["bring_back_error"]
    assert answer["files_not_sent"][-1] == "+5 more" and answer["files_sent"] == 0
    assert len(answer["output"]) == tools.MAX_OUTPUT_CHARS + 1
    # Asked again with a continue value, no file goes a second time.
    tools.runner_run("", {**run, "continue": "c-1"})
    assert "archive" not in sent[-1] and sent[-1]["continue"] == "c-1"

    assert "workdir" in tools.runner_run("", {**run, "workdir": "relative"})
    assert "workdir" in tools.runner_run("", {**run, "workdir": str(tmp_path / "gone")})
    (tmp_path / "big").write_bytes(b"0123456789")
    monkeypatch.setattr(tools, "MAX_SEND_BYTES", 1)
    before = len(sent)
    assert "name fewer with send" in tools.runner_run("", {**run, "send": ["big"]})
    assert len(sent) == before


def test_a_folder_is_sent_whole_and_only_a_checkout_has_tracked_files(tmp_path: Path) -> None:
    (tmp_path / "src" / ".git").mkdir(parents=True)
    (tmp_path / "src" / ".git" / "config").write_text("c", encoding="utf-8")
    (tmp_path / "src" / "a.py").write_text("a", encoding="utf-8")
    assert tools._tracked(tmp_path) == []
    archive, sent, _ = tools.pack(tmp_path, ["src"])
    with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as tar:
        assert tar.getnames() == ["src/a.py"] and sent == 1


@pytest.mark.parametrize("catalog", ["runner_pools", "server_secrets"])
def test_the_tools_are_listed_unless_pools_are_readably_off(
    catalog: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    import importlib

    from kiro_crew.connected_servers import flag

    listed = importlib.import_module(f"kiro_crew.mcp_tools.catalog.{catalog}")
    monkeypatch.setattr(flag, "runner_pools_enabled", lambda: False)
    assert listed.advertised() == []
    monkeypatch.setattr(flag, "runner_pools_enabled", lambda: True)
    assert listed.advertised() == listed.schemas()

    def unreadable() -> bool:
        raise OSError("config.json cannot be read")

    monkeypatch.setattr(flag, "runner_pools_enabled", unreadable)
    assert listed.advertised() == listed.schemas()


@pytest.mark.asyncio
async def test_the_routes_say_which_server_or_field_is_wrong(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run, targets = "/api/connected-servers/runner-run", "/api/connected-servers/runner-targets"
    async with world(tmp_path / "server") as w, _gateway(w, monkeypatch) as gateway:
        for wrong in (
            {},
            {"command": "  "},
            {"command": "make", "requires": "macos"},
            {"command": "make", "archive": "not base64"},
            {"command": "make", "collect": "dist"},
        ):
            status, body = await _call(gateway, run, wrong)
            assert (status, body["code"]) == (400, "invalid_request"), wrong
        status, body = await _call(gateway, targets, {"server": "Elsewhere"})
        assert (status, body["code"]) == (404, "NOT_FOUND") and "Corp" in body["error"]
        assert (await _call(gateway, targets, {"server": "Corp"}))[0] == 200

        [corp] = store.servers()
        monkeypatch.setattr(store, "servers", lambda: [corp, {**corp, "name": "Lab"}])
        status, body = await _call(gateway, targets, {})
        assert (status, body["code"]) == (400, "SERVER_AMBIGUOUS") and "Lab" in body["error"]

        # The server took this computer's sign-in back.
        monkeypatch.setattr(store, "servers", lambda: [corp])
        monkeypatch.setattr(store, "connection", lambda _id: Connection("gone", "t", "Ada", ""))
        for path in (targets, run):
            status, body = await _call(gateway, path, {"command": "make"})
            assert 400 <= status < 500 and body["code"], path
        monkeypatch.setattr(store, "connection", lambda _id: None)
        assert (await _call(gateway, targets, {}))[1]["code"] == "SIGNED_OUT"
        monkeypatch.setattr(store, "servers", list)
        assert (await _call(gateway, targets, {}))[1]["code"] == "NOT_CONNECTED"
