"""An agent's sign-in stays on the server, which puts it on the agent's model requests.

Spec: ``docs/system-specs/modules/kirocrew-server.md``, section 4, "Sign-ins stay on the server".
"""

from __future__ import annotations

import asyncio
import json
import socket
import sys
from contextlib import asynccontextmanager
from dataclasses import replace
from pathlib import Path
from typing import Any, AsyncIterator, Optional

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer
from kirocrew_server_pool_helpers import (
    LINUX,
    World,
    enroll_token,
    lease_secret,
    pool_of,
    world,
)

from kiro_crew.acp.kas_transport import build_kas_bundle_argv
from kiro_crew.connected_servers import session_host_contract as contract
from kiro_crew.kirocrew_server import sign_in_relay
from kiro_crew.kirocrew_server.pools import model_relay
from kiro_crew.kirocrew_server.pools.model_relay import RunningTurns
from kiro_crew.kirocrew_server.sandboxes import lease_kas_engine, session_sign_ins
from kiro_crew.kirocrew_server.sandboxes.runner_lease_shell import LeaseShell
from kiro_crew.kirocrew_server.sandboxes.session_host import SessionHost, model_url
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, async_wait_until

SECRET = "sk-ada-the-real-one"

#: On each prompt it sends one model request where it was told to, and says what it holds
#: and what came back.
_HARNESS = r"""
import json, os, sys, urllib.request

def send(msg):
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", **msg}) + "\n")
    sys.stdout.flush()

def ask():
    req = urllib.request.Request(
        os.environ["ANTHROPIC_BASE_URL"] + "/v1/messages?beta=true",
        data=b'{"model": "m"}',
        headers={"x-api-key": os.environ["ANTHROPIC_API_KEY"], "anthropic-beta": "b-1"},
    )
    with urllib.request.urlopen(req) as came:
        return came.read().decode()

for line in sys.stdin:
    msg = json.loads(line)
    if msg["method"] == "initialize":
        send({"id": msg["id"], "result": {"protocolVersion": 1}})
    elif msg["method"] == "session/new":
        send({"id": msg["id"], "result": {"sessionId": "acp-1"}})
    elif msg["method"] == "session/prompt":
        try:
            said = ask()
        except Exception as exc:
            said = repr(exc)
        params = {"env": dict(os.environ), "said": said, "pid": os.getpid()}
        send({"method": "session/update", "params": params})
        send({"id": msg["id"], "result": {"stopReason": "end_turn"}})
"""


class Provider:
    """Stands for every provider: keeps each request, and answers in two pieces."""

    def __init__(self) -> None:
        self.got: list[tuple[str, str, dict[str, str], bytes]] = []
        self.status = 200

    async def handle(self, request: web.Request) -> web.StreamResponse:
        headers = {k.lower(): v for k, v in request.headers.items()}
        self.got.append((request.method, request.raw_path, headers, await request.read()))
        out = web.StreamResponse(status=self.status, headers={"Set-Cookie": "a=b", "X-Kept": "1"})
        await out.prepare(request)
        await out.write(b"data: one\n\n")
        await out.write(b"data: two\n\n")
        await out.write_eof()
        return out


@asynccontextmanager
async def provider(monkeypatch: pytest.MonkeyPatch, harness: str) -> AsyncIterator[Provider]:
    stand_in = Provider()
    app = web.Application()
    app.router.add_route("*", "/{path:.*}", stand_in.handle)
    async with TestServer(app) as server:
        relay = sign_in_relay.RELAYS[harness]
        root = str(server.make_url("")).rstrip("/")
        there = {m: f"{root}/{m}" for m in relay.providers}
        monkeypatch.setitem(
            sign_in_relay.RELAYS, harness, replace(relay, providers=there)  # type: ignore[index]
        )
        yield stand_in


async def _lease(w: World) -> tuple[dict[str, Any], dict[str, Any]]:
    pool = await pool_of(w, everyone=True)
    token = await enroll_token(w, pool["id"])
    runner = await w.enroll(token["secret"], "linux-1", LINUX)
    status, body, _ = await w.ada.post(
        "/api/v1/leases", {"kind": "workspace", "pools": [pool["id"]]}
    )
    assert status == 201, body
    work = (await w.poll(runner["runner_token"]))["work"]
    await w.runner_call(
        "/runner/v1/report",
        runner["runner_token"],
        {"results": [{"id": i["id"], "ok": True} for i in work]},
    )
    return runner, {**body["lease"], "secret": lease_secret(body)}


async def _share_sign_in(w: World, harness: str, env: dict[str, str]) -> None:
    status, body, _ = await w.ada.request(
        "PUT", f"/api/v1/me/harness-sign-ins/{harness}", json_body={"env": env}
    )
    assert status == 200, body


async def _attach(w: World, lease: dict[str, Any]) -> Any:
    status, body, _ = await w.ada.post("/api/v1/me/tokens", {"name": "test"})
    assert status == 201, body
    token = str(body.get("secret") or body.get("token"))
    return await w.client.ws_connect(
        contract.CLIENT_PATH.format(lease_id=lease["id"]),
        headers={"Authorization": f"Bearer {token}", **lease["secret"]},
    )


def _acp(number: int, method: str, harness: str = "claude", **extra: Any) -> str:
    msg = {"jsonrpc": "2.0", "id": number, "method": method, "params": {}}
    return json.dumps(
        {"type": "acp", "session": "s-1", "harness": harness, "msg": msg, "mode": "ask", **extra}
    )


async def _until(ws: Any, test: Any) -> dict[str, Any]:
    while True:
        msg = await asyncio.wait_for(ws.receive(), timeout=FALLBACK_TIMEOUT_SECS)
        frame = dict(json.loads(msg.data))
        if test(frame):
            return frame


# -- the whole way ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_an_agent_works_signed_in_and_holds_no_credential(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    script = tmp_path / "harness.py"
    script.write_text(_HARNESS, encoding="utf-8")
    folder = tmp_path / "lease" / "work"
    folder.mkdir(parents=True)
    async with provider(monkeypatch, "claude") as there, world(tmp_path) as w:
        runner, lease = await _lease(w)
        await _share_sign_in(w, "claude", {"ANTHROPIC_API_KEY": SECRET})
        url = str(w.client.make_url(contract.HOST_PATH.format(lease_id=lease["id"])))
        host = SessionHost(
            lease["id"],
            LeaseShell(lease["id"], folder),
            "ws" + url[4:],
            lambda: str(runner["runner_token"]),
            argv_for=lambda _h: [sys.executable, "-I", str(script)],
        )
        async with aiohttp.ClientSession() as http:
            host.start(http)
            try:
                await async_wait_until(lambda: host.ws is not None)
                client = await _attach(w, lease)
                await client.send_str(json.dumps({"type": "hello", "since": 0}))
                await client.send_str(_acp(1, "initialize"))
                await client.send_str(_acp(2, "session/new"))
                await _until(client, lambda f: f.get("msg", {}).get("id") == 2)
                await client.send_str(_acp(3, "session/prompt"))
                told = await _until(
                    client, lambda f: f.get("msg", {}).get("method") == "session/update"
                )
                await _until(client, lambda f: f.get("msg", {}).get("id") == 3)
                # A second turn runs in the same process: the sign-in did not change.
                await client.send_str(_acp(4, "session/prompt"))
                again = await _until(
                    client, lambda f: f.get("msg", {}).get("method") == "session/update"
                )
                assert again["msg"]["params"]["pid"] == told["msg"]["params"]["pid"]
                kept = host.sessions["s-1"].env["ANTHROPIC_API_KEY"]
                await client.close()
            finally:
                await host.stop()
        params = told["msg"]["params"]
        assert params["said"] == "data: one\n\ndata: two\n\n"
        assert params["env"]["ANTHROPIC_API_KEY"] == sign_in_relay.PLACEHOLDER
        # Not in the lease in any form: neither the credential, nor what names it.
        everything = json.dumps(params["env"]) + "".join(
            p.read_text(encoding="utf-8", errors="replace")
            for p in folder.rglob("*")
            if p.is_file()
        )
        assert SECRET not in everything and kept not in everything
        assert SECRET not in kept
    method, path, headers, body = there.got[0]
    assert (method, path, body) == ("POST", "/claude/v1/messages?beta=true", b'{"model": "m"}')
    assert headers["x-api-key"] == SECRET and headers["anthropic-beta"] == "b-1"
    assert not [h for h in headers if h.startswith("x-kirocrew")]


@pytest.mark.asyncio
async def test_a_sign_in_with_an_address_of_its_own_goes_to_the_agent(tmp_path: Path) -> None:
    async with world(tmp_path) as w:
        runner, lease = await _lease(w)
        host = await w.client.ws_connect(
            contract.HOST_PATH.format(lease_id=lease["id"]),
            headers={
                "Authorization": f"Bearer {runner['runner_token']}",
                contract.RELAYS_HEADER: "1",
            },
        )
        client = await _attach(w, lease)

        async def frame(number: int) -> dict[str, Any]:
            # A client cannot say itself that a sign-in is kept.
            await client.send_str(_acp(number, "session/prompt", relayed=True))
            return await _until(host, lambda f: f.get("msg", {}).get("id") == number)

        own = {"ANTHROPIC_API_KEY": SECRET, "ANTHROPIC_BASE_URL": "https://llm.corp.example"}
        await _share_sign_in(w, "claude", own)
        got = await frame(1)
        assert got["env"] == own and "relayed" not in got

        await _share_sign_in(w, "claude", {"ANTHROPIC_API_KEY": SECRET})
        got = await frame(2)
        assert got["relayed"] is True and SECRET not in json.dumps(got)
        assert (await frame(3))["env"] == got["env"]

        # The address may be one of the chat's own secrets.
        status, body, _ = await w.ada.post(
            "/api/v1/me/secrets",
            {
                "name": "gateway",
                "kind": "env",
                "fields": {
                    "variable": "ANTHROPIC_BASE_URL",
                    "value": "https://llm.corp.example",
                },
            },
        )
        assert status == 201, body
        got = await frame(4)
        assert got["env"] == {"ANTHROPIC_API_KEY": SECRET} and "relayed" not in got
        await client.close()
        await host.close()


@pytest.mark.asyncio
async def test_a_runner_too_old_for_this_never_gets_the_credential(tmp_path: Path) -> None:
    async with world(tmp_path) as w:
        runner, lease = await _lease(w)
        await _share_sign_in(w, "claude", {"ANTHROPIC_API_KEY": SECRET})
        host = await w.client.ws_connect(
            contract.HOST_PATH.format(lease_id=lease["id"]),
            headers={"Authorization": f"Bearer {runner['runner_token']}"},
        )
        client = await _attach(w, lease)
        await client.send_str(_acp(1, "session/prompt"))
        said = await _until(client, lambda f: f.get("msg", {}).get("id") == 1)
        assert "Update the runner" in said["msg"]["error"]["message"]
        # One without a sign-in to keep goes on as before.
        await client.send_str(_acp(2, "session/prompt", harness="strands"))
        got = await _until(host, lambda f: f["type"] == "acp")
        assert got["msg"]["id"] == 2 and got["env"] == {}
        await client.close()
        await host.close()


@pytest.mark.asyncio
async def test_a_request_waits_for_a_server_that_restarts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        session_sign_ins, "_RETRY_SECONDS", 0.01
    )  # flake-ok: how soon it asks again; no bound
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    lines = session_sign_ins.SessionSignIns(
        LeaseShell("l-1", tmp_path), f"http://127.0.0.1:{port}/m/", lambda: "kcr_1"
    )
    await lines.start(tmp_path)
    given = lines.keep("s-1", "claude", {"ANTHROPIC_API_KEY": "names-it"})
    assert given["ANTHROPIC_API_KEY"] == sign_in_relay.PLACEHOLDER
    asked: list[Any] = []

    async def answer(request: web.Request) -> web.Response:
        asked.append(request.headers)
        return web.Response(text="ok")

    host, back = lines.address.removeprefix("tcp:").split(":")
    reader, writer = await asyncio.open_connection(host, int(back))
    writer.write(json.dumps({"key": lines.key("s-1")}).encode() + b"\n")
    writer.write(b"GET /claude/api/hello HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n")
    # Nobody listens yet; the request is held, not failed.
    ask = asyncio.ensure_future(reader.read())
    app = web.Application()
    app.router.add_get("/m/claude/api/hello", answer)
    started = web.AppRunner(app)
    await started.setup()
    await asyncio.sleep(0)
    await web.TCPSite(started, "127.0.0.1", port).start()
    try:
        assert (await asyncio.wait_for(ask, FALLBACK_TIMEOUT_SECS)).endswith(b"ok")
        [headers] = asked
        assert headers[contract.MODEL_GRANT_HEADER] == "names-it"
        assert headers[contract.MODEL_RUNNER_HEADER] == "kcr_1"
        # Without a line's key a connection is closed unheard.
        reader, writer2 = await asyncio.open_connection(host, int(back))
        writer2.write(b'{"key": "guess"}\nGET /claude/api/hello HTTP/1.1\r\n\r\n')
        try:
            assert await asyncio.wait_for(reader.read(), FALLBACK_TIMEOUT_SECS) == b""
        except ConnectionError:
            pass
        assert len(asked) == 1
        writer.close()
        writer2.close()
    finally:
        await lines.stop()
        await started.cleanup()


# -- what a grant allows -----------------------------------------------------------------------


class Asked:
    """The server's route as a runner's session host calls it."""

    def __init__(self, w: World, runner: dict[str, Any], lease: dict[str, Any]) -> None:
        self.w, self.runner, self.lease = w, runner, lease
        self.ada = w.ctx.store.members_by_email("ada@corp.example")[0]
        self.models = w.leases.sessions.models

    def grant(self, harness: str, env: dict[str, str]) -> str:
        made = self.models.grant(self.lease["id"], "s-1", self.ada.id, harness, env)
        return next(iter(made.values()))

    async def __call__(
        self, path: str, grant: str, *, token: Optional[str] = None, **headers: str
    ) -> tuple[int, str]:
        async with self.w.client.post(
            contract.MODEL_PATH.format(lease_id=self.lease["id"]) + path,
            data=b"{}",
            headers={
                contract.MODEL_RUNNER_HEADER: token or self.runner["runner_token"],
                contract.MODEL_GRANT_HEADER: grant,
                **{k.replace("_", "-"): v for k, v in headers.items()},
            },
        ) as came:
            assert "Set-Cookie" not in came.headers
            return came.status, await came.text()


@pytest.mark.asyncio
async def test_a_grant_is_of_no_use_but_for_its_own_chat(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with provider(monkeypatch, "claude") as there, world(tmp_path) as w:
        runner, lease = await _lease(w)
        env = {"ANTHROPIC_API_KEY": SECRET}
        await _share_sign_in(w, "claude", env)
        ask = Asked(w, runner, lease)
        good = ask.grant("claude", env)
        assert (await ask("claude/v1/messages", good))[0] == 200

        assert (await ask("claude/v1/messages", good, token="kcr_nobody"))[0] == 401
        text, _, mark = good.partition(".")
        assert (await ask("claude/v1/messages", f"{text}.{'0' * len(mark)}"))[0] == 403
        assert (await ask("claude/v1/messages", "\u00e9".encode().decode("latin-1")))[0] == 403
        assert (await ask("kiro-runtime/", good))[0] == 403
        for path in ("claude/v1/organizations/api_keys", "claude/v1/messages/../x", "claude/%2e"):
            assert (await ask(path, good))[0] in (403, 404), path
        other = {**ask.lease, "id": "l-" + "0" * len(lease["id"][2:])}
        assert (await Asked(w, runner, other)("claude/v1/messages", good))[0] == 403
        assert len(there.got) == 1

        # A sign-in taken off the server stops the agent that runs on it.
        status, _body, _ = await w.ada.request("DELETE", "/api/v1/me/harness-sign-ins/claude")
        assert status == 204
        assert (await ask("claude/v1/messages", good))[0] == 401
        assert len(there.got) == 1


@pytest.mark.asyncio
async def test_in_a_shared_folder_a_grant_works_only_while_its_members_turn_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with (
        provider(monkeypatch, "claude"),
        provider(monkeypatch, "kas"),
        world(tmp_path) as w,
    ):
        runner, lease = await _lease(w)
        env, key = {"ANTHROPIC_API_KEY": SECRET}, {"KIRO_API_KEY": SECRET}
        await _share_sign_in(w, "claude", env)
        await _share_sign_in(w, "kas", key)
        monkeypatch.setattr(model_relay.member_secrets, "alone", lambda *_a: False)
        ask = Asked(w, runner, lease)
        grant = ask.grant("claude", env)
        host = await w.client.ws_connect(
            contract.HOST_PATH.format(lease_id=lease["id"]),
            headers={
                "Authorization": f"Bearer {runner['runner_token']}",
                contract.RELAYS_HEADER: "1",
            },
        )
        client = await _attach(w, lease)
        status, said = await ask("claude/v1/messages", grant)
        assert status == 403 and "turn" in said
        # The engine reads its account's models between turns, and runs none.
        assert (await ask("kiro-management/", ask.grant("kas", key)))[0] == 200
        assert (await ask("kiro-runtime/", ask.grant("kas", key)))[0] == 403

        await client.send_str(_acp(1, "session/prompt"))
        got = await _until(host, lambda f: f.get("msg", {}).get("id") == 1)
        assert (await ask("claude/v1/messages", grant))[0] == 200
        await host.send_str(
            json.dumps(
                {
                    "type": "acp",
                    "session": "s-1",
                    "to": got["client"],
                    "msg": {"id": 1, "result": 0},
                }
            )
        )
        await _until(client, lambda f: f.get("msg", {}).get("id") == 1)
        assert (await ask("claude/v1/messages", grant))[0] == 403
        await client.close()
        await host.close()


def test_a_turn_ends_with_its_answer_or_with_a_host_that_no_longer_runs_it() -> None:
    turns = RunningTurns()

    def prompt(number: int, session: str = "s-1") -> dict[str, Any]:
        msg = {"id": number, "method": "session/prompt"}
        return {"session": session, "client": "k-1", "member": "m-1", "msg": msg}

    def state(running: bool) -> dict[str, Any]:
        return {"type": "state", "sessions": {"s-1": {"running": running}}}

    turns.dialed("l-1")
    turns.asked("l-1", prompt(1))
    assert turns.running("l-1", "s-1", "m-1")
    assert not turns.running("l-1", "s-1", "m-2") and not turns.running("l-1", "s-2", "m-1")
    # Said before the host read the prompt: it says nothing about it.
    turns.came("l-1", state(False))
    # The agent's own request to that client may have the same number.
    turns.came("l-1", {"session": "s-1", "to": "k-1", "msg": {"id": 1, "method": "ask"}})
    assert turns.running("l-1", "s-1", "m-1")
    # The runner lost the server for a moment, and the turn went on.
    turns.dialed("l-1")
    turns.came("l-1", state(True))
    assert turns.running("l-1", "s-1", "m-1")
    turns.dialed("l-1")
    turns.came("l-1", state(False))
    assert not turns.running("l-1", "s-1", "m-1")
    turns.asked("l-1", prompt(2))
    turns.came("l-1", {"session": "s-1", "to": "k-1", "msg": {"id": 2, "result": {}}})
    assert not turns.running("l-1", "s-1", "m-1")


@pytest.mark.asyncio
async def test_a_kiro_key_is_used_in_the_region_that_knows_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[tuple[str, str]] = []

    async def handle(request: web.Request) -> web.Response:
        region = request.match_info["region"]
        asked.append((region, request.headers["X-Amz-Target"].rpartition(".")[2]))
        assert request.headers["Authorization"] == f"Bearer {SECRET}"
        return web.json_response({}, status=200 if region == "eu-central-1" else 403)

    app = web.Application()
    app.router.add_post("/{region}/", handle)
    async with TestServer(app) as server, world(tmp_path) as w:
        relay = sign_in_relay.RELAYS["kas"]
        there = {m: str(server.make_url("/")) + "{region}" for m in relay.providers}
        monkeypatch.setitem(
            sign_in_relay.RELAYS, "kas", replace(relay, providers=there)  # type: ignore[index]
        )
        runner, lease = await _lease(w)
        env = {"KIRO_API_KEY": SECRET}
        await _share_sign_in(w, "kas", env)
        ask = Asked(w, runner, lease)
        grant = ask.grant("kas", env)
        for _ in range(2):
            status, _said = await ask(
                "kiro-runtime/", grant, X_Amz_Target="KiroRuntimeService.GenerateAssistantResponse"
            )
            assert status == 200
    # Found once, then remembered.
    assert asked.count(("eu-central-1", "GetProfile")) == 1
    assert [r for r, op in asked if op == "GenerateAssistantResponse"] == ["eu-central-1"] * 2


# -- the table ---------------------------------------------------------------------------------


def test_each_harness_signs_in_with_the_header_its_provider_reads() -> None:
    both = {"ANTHROPIC_API_KEY": "key", "CLAUDE_CODE_OAUTH_TOKEN": "token"}
    header = sign_in_relay.credential_header
    assert header("claude", both, {"X-Api-Key": "p"}) == {"x-api-key": "key"}
    assert header("claude", both, {"Authorization": "p"}) == {"authorization": "Bearer token"}
    assert header("claude", {"CLAUDE_CODE_OAUTH_TOKEN": "token"}, {}) == {
        "authorization": "Bearer token"
    }
    assert header("kas", {"KIRO_API_KEY": "key"}, {}) == {"authorization": "Bearer key"}
    deepseek = {"DEEPSEEK_API_KEY": "key"}
    assert header("deepseek", deepseek, {"x-api-key": "p"}) == {"x-api-key": "key"}
    assert header("deepseek", deepseek, {"Authorization": "p"}) == {"authorization": "Bearer key"}


def test_a_harness_that_cannot_work_so_keeps_its_environment() -> None:
    assert sign_in_relay.relays("claude", {"CLAUDE_CODE_OAUTH_TOKEN": "t"})
    assert not sign_in_relay.relays("claude", {})
    assert not sign_in_relay.relays("strands", {"OPENAI_API_KEY": "k"})
    assert not sign_in_relay.relays("claude", {"ANTHROPIC_API_KEY": "k", "HTTPS_PROXY": "p"})
    assert not sign_in_relay.relays("claude", {"ANTHROPIC_API_KEY": "k"}, {"ANTHROPIC_BASE_URL"})


@pytest.mark.parametrize(
    ("path", "target"),
    [
        ("/", "KiroControlPlaneBearerService.CreateApiKey"),
        ("/", "KiroControlPlaneBearerService.ListApiKeys"),
        ("/", "X.CreateCrewAccessToken"),
        ("/service/KiroWebBearerService/operation/CreateApiKey", ""),
        ("/service/KiroWebBearerService/operation/../CreateApiKey", ""),
        ("/elsewhere", ""),
    ],
)
def test_an_agent_cannot_make_itself_a_kiro_credential(path: str, target: str) -> None:
    headers = {"X-AMZ-Target": target} if target else {}
    assert sign_in_relay.provider_url("kiro-management", path, headers, "us-east-1") is None


def test_kiros_other_operations_pass() -> None:
    target = "S.GetEffectiveEnterpriseManagementResourceWithToken"
    url = sign_in_relay.provider_url("kiro-management", "/", {"x-amz-target": target}, "us-east-1")
    assert url == "https://management.us-east-1.kiro.dev/"
    path = "/service/KiroWebBearerService/operation/GetResolvedConfigManifest"
    assert sign_in_relay.provider_url("kiro-app", path, {}, "") == f"https://app.kiro.dev{path}"


def test_kiros_engine_is_told_its_three_addresses_only_on_loopback() -> None:
    env = sign_in_relay.lease_env("kas", ["KIRO_API_KEY"], "http://127.0.0.1:4321")
    argv = build_kas_bundle_argv("node", "acp.js", environ=env)
    assert argv[-3:] == [
        "--endpoint=http://127.0.0.1:4321/kiro-runtime",
        "--control-plane-endpoint=http://127.0.0.1:4321/kiro-management",
        "--cloud-config-endpoint=http://127.0.0.1:4321/kiro-app",
    ]
    assert len([a for a in argv if a.startswith("--cloud-config-endpoint=")]) == 1
    for elsewhere in ("http://evil.example/kiro", "https://app.kiro.dev", "http://127.0.0.1:x"):
        plain = build_kas_bundle_argv("node", "acp.js", environ={"KIROCREW_KIRO_RELAY": elsewhere})
        assert plain[-1] == "--cloud-config-endpoint=https://app.kiro.dev"


def test_the_server_is_reached_the_way_the_host_reached_it() -> None:
    assert model_url("wss://crew.corp/runner/v1/leases/l-1/host") == (
        "https://crew.corp/runner/v1/leases/l-1/model/"
    )
    assert model_url("ws://h:1/runner/v1/leases/l-1/host").startswith("http://h:1/")
    assert lease_kas_engine.container_argv()[0] == "python3"
