"""A chat's agent on a runner: harness sign-ins and the session channel.

Spec: ``docs/system-specs/modules/kirocrew-server.md``, Runner pools, "A chat on a
runner pool".
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest
from kirocrew_server_pool_helpers import (
    LINUX,
    World,
    enroll_token,
    lease_secret,
    pool_of,
    world,
)

from kiro_crew.connected_servers import session_host_contract as contract
from kiro_crew.kirocrew_server import harness_sign_ins
from kiro_crew.kirocrew_server.sign_in_relay import PLACEHOLDER
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, async_wait_until

# -- harness sign-ins ----------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_profile_is_kept_sealed_and_read_back_by_name_only(tmp_path: Path) -> None:
    async with world(tmp_path) as w:
        status, body, _ = await w.ada.request(
            "PUT",
            "/api/v1/me/harness-sign-ins/claude",
            json_body={"env": {"ANTHROPIC_API_KEY": "sk-secret-1234"}},
        )
        assert status == 200, body
        assert body["harness"]["variables"][0]["name"] == "ANTHROPIC_API_KEY"
        _s, listed, _ = await w.ada.get("/api/v1/me/harness-sign-ins")
        assert "sk-secret-1234" not in json.dumps(listed)
        assert listed["suggested"]["claude"] == ["ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN"]
        assert [r["harness"] for r in listed["harnesses"]] == ["claude"]
        # Sealed at rest; the server opens it only for the member it belongs to.
        ada = w.ctx.store.members_by_email("ada@corp.example")[0]
        stored = w.ctx.store.harness_sign_in(ada.id, "claude")
        assert stored is not None and "sk-secret-1234" not in str(stored.sealed)
        assert harness_sign_ins.env_for(w.ctx, ada.id, "claude") == {
            "ANTHROPIC_API_KEY": "sk-secret-1234"
        }
        assert harness_sign_ins.env_for(w.ctx, ada.id, "kiro") is None
        admin = w.ctx.store.members_by_email("boss@corp.example")[0]
        assert harness_sign_ins.env_for(w.ctx, admin.id, "claude") is None

        status, body, _ = await w.ada.request("DELETE", "/api/v1/me/harness-sign-ins/claude")
        assert status == 204
        assert harness_sign_ins.env_for(w.ctx, ada.id, "claude") is None
    actions = [e.action for e in w.ctx.store.audit_entries()]
    assert {"harness_sign_in.set", "harness_sign_in.remove"} <= set(actions)
    assert "sk-secret-1234" not in json.dumps(
        [e.__dict__ for e in w.ctx.store.audit_entries()], default=str
    )


@pytest.mark.asyncio
async def test_a_variable_that_changes_how_a_process_starts_is_refused(tmp_path: Path) -> None:
    async with world(tmp_path) as w:
        for name in ("PATH", "LD_PRELOAD", "PYTHONPATH", "lower case"):
            status, body, _ = await w.ada.request(
                "PUT", "/api/v1/me/harness-sign-ins/claude", json_body={"env": {name: "x"}}
            )
            assert status == 400, (name, body)
        status, _b, _h = await w.ada.request(
            "PUT", "/api/v1/me/harness-sign-ins/Not!A-Harness", json_body={"env": {"A": "b"}}
        )
        assert status in (400, 404)


# -- the session channel -------------------------------------------------------------------


async def _active_lease(w: World) -> tuple[dict[str, Any], dict[str, Any]]:
    pool = await pool_of(w, everyone=True)
    token = await enroll_token(w, pool["id"])
    runner = await w.enroll(token["secret"], "linux-1", LINUX)
    status, body, _ = await w.ada.post(
        "/api/v1/leases", {"kind": "workspace", "pools": [pool["id"]]}
    )
    assert status == 201, body
    lease = {**body["lease"], "secret": lease_secret(body)}
    work = (await w.poll(runner["runner_token"]))["work"]
    await w.runner_call(
        "/runner/v1/report",
        runner["runner_token"],
        {"results": [{"id": i["id"], "ok": True} for i in work]},
    )
    return runner, lease


async def _ada_token(w: World) -> str:
    status, body, _ = await w.ada.post("/api/v1/me/tokens", {"name": "test"})
    assert status == 201, body
    return str(body.get("secret") or body.get("token"))


async def _next(ws: Any) -> dict[str, Any]:
    msg = await asyncio.wait_for(ws.receive(), timeout=FALLBACK_TIMEOUT_SECS)
    return dict(json.loads(msg.data))


@pytest.mark.asyncio
async def test_a_client_frame_reaches_the_host_stamped_and_signed_in(tmp_path: Path) -> None:
    async with world(tmp_path) as w:
        runner, lease = await _active_lease(w)
        await w.ada.request(
            "PUT",
            "/api/v1/me/harness-sign-ins/claude",
            json_body={"env": {"ANTHROPIC_API_KEY": "sk-ada"}},
        )
        token = await _ada_token(w)
        host = await w.client.ws_connect(
            contract.HOST_PATH.format(lease_id=lease["id"]),
            headers={
                "Authorization": f"Bearer {runner['runner_token']}",
                contract.RELAYS_HEADER: "1",
            },
        )
        client = await w.client.ws_connect(
            contract.CLIENT_PATH.format(lease_id=lease["id"]),
            headers={"Authorization": f"Bearer {token}", **lease["secret"]},
        )
        # A client may not send its own env, client id or member.
        await client.send_str(
            json.dumps(
                {
                    "type": "acp",
                    "session": "s-1",
                    "harness": "claude",
                    "env": {"LD_PRELOAD": "/evil.so"},
                    "member": "m-someone-else",
                    "msg": {"jsonrpc": "2.0", "id": 1, "method": "session/prompt", "params": {}},
                }
            )
        )
        got = await _next(host)
        ada = w.ctx.store.members_by_email("ada@corp.example")[0]
        assert got["member"] == ada.id and got["client"].startswith("k-")
        # What names the sign-in, which itself stays on the server.
        assert set(got["env"]) == {"ANTHROPIC_API_KEY"} and got["relayed"] is True
        assert "sk-ada" not in json.dumps(got)
        # A frame that starts no harness work carries no sign-in.
        await client.send_str(
            json.dumps(
                {
                    "type": "acp",
                    "session": "s-1",
                    "harness": "claude",
                    "msg": {"jsonrpc": "2.0", "id": 1, "result": {}},
                }
            )
        )
        assert "env" not in await _next(host)
        # The host answers one client by name, and everyone without.
        await host.send_str(
            json.dumps({"type": "acp", "session": "s-1", "to": got["client"], "msg": {"id": 1}})
        )
        answer = await _next(client)
        assert answer["msg"] == {"id": 1} and "to" not in answer
        await host.send_str(json.dumps({"type": "state", "sessions": {}}))
        state = await _next(client)
        assert state["type"] == "state" and state["clients"] == 1
        await client.close()
        await host.close()


@pytest.mark.asyncio
async def test_only_the_leases_runner_hosts_and_only_its_owner_attaches(tmp_path: Path) -> None:
    async with world(tmp_path) as w:
        _runner, lease = await _active_lease(w)
        async with w.client.get(
            contract.HOST_PATH.format(lease_id=lease["id"]),
            headers={"Authorization": "Bearer pcr_nope"},
        ) as response:
            assert response.status == 401
        status, body, _ = await w.admin.post("/api/v1/me/tokens", {"name": "test"})
        assert status == 201, body
        admin_token = str(body.get("secret") or body.get("token"))
        async with w.client.get(
            contract.CLIENT_PATH.format(lease_id=lease["id"]),
            headers={"Authorization": f"Bearer {admin_token}"},
        ) as response:
            assert response.status == 404


# -- the runner's session host, with a stand-in harness ------------------------------------

_FAKE_HARNESS = r"""
import json, os, sys

def send(msg):
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", **msg}) + "\n")
    sys.stdout.flush()

prompt_id = None
for line in sys.stdin:
    msg = json.loads(line)
    method = msg.get("method")
    if method == "initialize":
        send({"id": msg["id"], "result": {"protocolVersion": 1}})
    elif method == "session/new":
        send({"id": msg["id"], "result": {"sessionId": "acp-1"}})
    elif method == "session/load":
        send({"id": msg["id"], "result": {}})
    elif method == "session/prompt":
        prompt_id = msg["id"]
        key = os.environ.get("ANTHROPIC_API_KEY", "none")
        send({"method": "session/update", "params": {"text": "signed in as " + key}})
        send({"id": 900, "method": "session/request_permission",
              "params": {"options": [{"optionId": "yes", "kind": "allow_once"}]}})
    elif method is None and msg.get("id") == 900:
        send({"method": "session/update", "params": {"text": "answered " + json.dumps(msg["result"])}})
        send({"id": prompt_id, "result": {"stopReason": "end_turn"}})
"""


async def _until(ws: Any, test: Any) -> dict[str, Any]:
    while True:
        frame = await _next(ws)
        if test(frame):
            return frame


@pytest.mark.asyncio
async def test_the_session_host_runs_the_harness_signed_in_and_replays_its_history(
    tmp_path: Path,
) -> None:
    import sys

    import aiohttp

    from kiro_crew.kirocrew_server.sandboxes.runner_lease_shell import LeaseShell
    from kiro_crew.kirocrew_server.sandboxes.session_host import HISTORY_FILE, HOST_DIR, SessionHost

    script = tmp_path / "fake_harness.py"
    script.write_text(_FAKE_HARNESS, encoding="utf-8")
    async with world(tmp_path) as w:
        runner, lease = await _active_lease(w)
        await w.ada.request(
            "PUT",
            "/api/v1/me/harness-sign-ins/claude",
            json_body={"env": {"ANTHROPIC_API_KEY": "sk-ada"}},
        )
        token = await _ada_token(w)
        folder = tmp_path / "lease"
        folder.mkdir()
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
                client_path = contract.CLIENT_PATH.format(lease_id=lease["id"])
                auth = {"Authorization": f"Bearer {token}", **lease["secret"]}
                # The host leg dials in the background.
                await async_wait_until(lambda: host.ws is not None)
                client = await w.client.ws_connect(client_path, headers=auth)
                await client.send_str(json.dumps({"type": "hello", "since": 0}))

                def acp(msg: dict[str, Any], **extra: Any) -> str:
                    return json.dumps(
                        {"type": "acp", "session": "s-1", "harness": "claude", "msg": msg, **extra}
                    )

                await client.send_str(
                    acp({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
                )
                await _until(client, lambda f: f.get("msg", {}).get("id") == 1)
                await client.send_str(
                    acp(
                        {
                            "jsonrpc": "2.0",
                            "id": 2,
                            "method": "session/new",
                            "params": {"cwd": "/x"},
                        }
                    )
                )
                made = await _until(client, lambda f: f.get("msg", {}).get("id") == 2)
                assert made["msg"]["result"]["sessionId"] == "acp-1"
                await client.send_str(
                    acp(
                        {"jsonrpc": "2.0", "id": 3, "method": "session/prompt", "params": {}},
                        mode="ask",
                    )
                )
                said = await _until(
                    client, lambda f: f.get("msg", {}).get("method") == "session/update"
                )
                assert (
                    said["msg"]["params"]["text"] == f"signed in as {PLACEHOLDER}"
                    and said["seq"] >= 1
                )
                ask = await _until(
                    client, lambda f: f.get("msg", {}).get("method") == "session/request_permission"
                )
                await client.send_str(
                    acp(
                        {
                            "jsonrpc": "2.0",
                            "id": ask["msg"]["id"],
                            "result": {"outcome": {"outcome": "selected", "optionId": "yes"}},
                        }
                    )
                )
                done = await _until(client, lambda f: f.get("msg", {}).get("id") == 3)
                assert done["msg"]["result"] == {"stopReason": "end_turn"}
                await client.close()

                # A client that comes back later sees the turn from the history.
                again = await w.client.ws_connect(client_path, headers=auth)
                await again.send_str(json.dumps({"type": "hello", "since": 0}))
                first = await _until(again, lambda f: "seq" in f)
                assert first["msg"]["params"]["text"] == f"signed in as {PLACEHOLDER}"
                await again.close()
            finally:
                await host.stop()
        history = (folder / HOST_DIR / HISTORY_FILE).read_text(encoding="utf-8")
        assert "sk-ada" not in history
        assert '"env"' not in history


#: A harness whose answer to a prompt follows one line of ``SIZE`` characters.
_LONG_LINE_HARNESS = r"""
import json, sys

def send(msg):
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", **msg}) + "\n")
    sys.stdout.flush()

for line in sys.stdin:
    msg = json.loads(line)
    if msg["method"] == "initialize":
        send({"id": msg["id"], "result": {"protocolVersion": 1}})
    elif msg["method"] == "session/prompt":
        send({"method": "session/update", "params": {"text": "x" * msg["params"]["size"]}})
        send({"id": msg["id"], "result": {"stopReason": "end_turn"}})
"""


@pytest.mark.asyncio
async def test_a_long_harness_line_does_not_end_the_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A tool's output or a reloaded conversation is one line, often past 64 KiB."""
    import sys

    from kiro_crew.kirocrew_server.sandboxes.runner_lease_shell import LeaseShell
    from kiro_crew.kirocrew_server.sandboxes.session_host import SessionHost

    script = tmp_path / "harness.py"
    script.write_text(_LONG_LINE_HARNESS, encoding="utf-8")
    folder = tmp_path / "l-abc" / "work"
    folder.mkdir(parents=True)
    host = SessionHost(
        "l-abc",
        LeaseShell("l-abc", folder),
        "ws://unused",
        lambda: "",
        argv_for=lambda _h: [sys.executable, "-I", str(script)],
    )
    host.dir.mkdir()
    sent: "asyncio.Queue[dict[str, Any]]" = asyncio.Queue()
    monkeypatch.setattr(host, "_send", sent.put)

    async def prompt(msg_id: int, size: int) -> list[dict[str, Any]]:
        msg = {"id": msg_id, "method": "session/prompt", "params": {"size": size}}
        frame = {"type": "acp", "session": "s-1", "harness": "claude", "msg": msg}
        await host._on_frame(json.dumps({**frame, "client": "c-1", "member": "m-1"}))
        seen = []
        while True:
            got = (await asyncio.wait_for(sent.get(), 30)).get("msg", {})
            seen.append(got)
            if got.get("id") == msg_id:
                return seen

    try:
        first = await prompt(1, 300_000)
        assert first[-1]["result"] == {"stopReason": "end_turn"}
        assert any(len(m.get("params", {}).get("text", "")) == 300_000 for m in first)
        proc = host.sessions["s-1"].proc
        # Past what a frame may carry: that line is dropped, the turn still ends.
        second = await prompt(2, contract.MAX_FRAME_BYTES + 1000)
        assert second[-1]["result"] == {"stopReason": "end_turn"}
        assert host.sessions["s-1"].proc is proc, "the same harness served both turns"
    finally:
        await host.stop()


@pytest.mark.asyncio
async def test_a_harness_the_host_stops_reading_is_ended(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Else every retry would leave another one running."""
    import sys

    from kiro_crew.kirocrew_server.sandboxes.runner_lease_shell import LeaseShell
    from kiro_crew.kirocrew_server.sandboxes.session_host import SessionHost

    script = tmp_path / "harness.py"
    script.write_text(_LONG_LINE_HARNESS, encoding="utf-8")
    folder = tmp_path / "l-abc" / "work"
    folder.mkdir(parents=True)
    host = SessionHost(
        "l-abc",
        LeaseShell("l-abc", folder),
        "ws://unused",
        lambda: "",
        argv_for=lambda _h: [sys.executable, "-I", str(script)],
    )

    async def broken(_key: str, _msg: dict[str, Any]) -> None:
        raise OSError("the disk is full")

    monkeypatch.setattr(host, "_publish", broken)
    msg = {"id": 1, "method": "session/prompt", "params": {"size": 1}}
    frame = {"type": "acp", "session": "s-1", "harness": "claude", "msg": msg}
    try:
        await host._on_frame(json.dumps({**frame, "client": "c-1", "member": "m-1"}))
        session = host.sessions["s-1"]
        proc = session.proc
        assert proc is not None
        await asyncio.wait_for(proc.wait(), 30)
        assert session.reader is not None
        with pytest.raises(OSError):
            await session.reader
        assert session.proc is None
    finally:
        await host.stop()


#: Asks at each prompt, always with the id 1, and says which prompt was allowed. Told
#: to ``die``, it exits with the ask open and leaves a child holding its stderr.
_ASKING_HARNESS = r"""
import json, subprocess, sys

def send(msg):
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", **msg}) + "\n")
    sys.stdout.flush()

prompt = None
for line in sys.stdin:
    msg = json.loads(line)
    if msg.get("method") == "initialize":
        send({"id": msg["id"], "result": {"protocolVersion": 1}})
    elif msg.get("method") == "session/prompt":
        prompt = msg
        text = msg["params"]["text"]
        send({"id": 1, "method": "session/request_permission", "params": {
            "about": text, "options": [{"optionId": "yes", "kind": "allow_once"}]}})
        if text == "die":
            subprocess.Popen(
                [sys.executable, "-c", "import time; time.sleep(4)"],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            )
            sys.exit(0)
    elif "method" not in msg and msg["id"] == 1:
        send({"id": prompt["id"], "result": {"allowed": prompt["params"]["text"]}})
"""


@pytest.mark.asyncio
async def test_an_ask_ends_with_the_agent_that_made_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An answer to a stopped agent's ask must not approve what the next one asks."""
    import sys

    from kiro_crew.kirocrew_server.sandboxes.runner_lease_shell import LeaseShell
    from kiro_crew.kirocrew_server.sandboxes.session_host import SessionHost

    script = tmp_path / "harness.py"
    script.write_text(_ASKING_HARNESS, encoding="utf-8")
    folder = tmp_path / "l-abc" / "work"
    folder.mkdir(parents=True)
    host = SessionHost(
        "l-abc",
        LeaseShell("l-abc", folder),
        "ws://unused",
        lambda: "",
        argv_for=lambda _h: [sys.executable, "-I", str(script)],
    )
    host.dir.mkdir()
    host.clients["c-1"] = "m-1"
    sent: "asyncio.Queue[dict[str, Any]]" = asyncio.Queue()
    monkeypatch.setattr(host, "_send", sent.put)

    async def say(msg: dict[str, Any]) -> None:
        frame = {"type": "acp", "session": "s-1", "harness": "claude", "msg": msg}
        await host._on_frame(json.dumps({**frame, "client": "c-1", "member": "m-1"}))

    async def prompt(msg_id: int, text: str) -> None:
        await say({"id": msg_id, "method": "session/prompt", "params": {"text": text}})

    async def heard(test: Any) -> dict[str, Any]:
        while True:
            msg = (await asyncio.wait_for(sent.get(), 30)).get("msg", {})
            if test(msg):
                return msg

    def asks_about(text: str) -> Any:
        return lambda m: m.get("params", {}).get("about") == text

    allow = {"outcome": {"outcome": "selected", "optionId": "yes"}}
    try:
        await prompt(1, "die")
        old = await heard(asks_about("die"))
        proc = host.sessions["s-1"].proc
        assert proc is not None
        await asyncio.wait_for(proc.wait(), 30)
        # At once: the host is still reading what the stopped agent left behind.
        await prompt(2, "delete it")
        new = await heard(asks_about("delete it"))
        assert list(host.sessions["s-1"].asks) == [new["id"]]
        await say({"id": old["id"], "result": allow})
        assert list(host.sessions["s-1"].asks) == [new["id"]], "the old answer approved it"
        await say({"id": new["id"], "result": allow})
        done = await heard(lambda m: m.get("id") == 2 and "method" not in m)
        assert done["result"] == {"allowed": "delete it"}
    finally:
        await host.stop()
