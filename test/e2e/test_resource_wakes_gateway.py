"""A resource change wakes the chat that subscribed, once, through a real gateway.

One real gateway (the packaged fake ACP backend as its engine, as the other real-gateway
modules boot it) with resource subscriptions on. The fake engine makes no tool call, so the
subscription is held through the resource route for the chat's attested session, as the
``resource_subscribe`` tool's MCP leg calls it, and the session's MCP child is a real stub
process for ``fake_pool_mcp_server.py`` claimed for that session, as kiro-cli's would be.
An update is scripted through another connection to the same backend.

* With ``event_service`` on (and ``channel_servers.wakes`` set): one change wakes the chat
  exactly once. And a change made while the chat is busy is stored in its inbox; the gateway
  then restarts, and that wake still comes exactly once, beside the one "may have changed"
  wake the restore sends by today's rule.
* With it off: the change wakes the chat exactly once, as today, and no events store is made.

Gated like the other real-gateway modules (``docs/ci/e2e-gate.md``): ``KIROCREW_E2E`` lifts
the skip, and the module runs with ``-n0``.
"""

from __future__ import annotations

import asyncio
import http.client
import json
import os
import secrets
import subprocess
import sys
import tempfile
from collections.abc import Iterator
from contextlib import AsyncExitStack, contextmanager
from pathlib import Path
from typing import Any

import pytest
from e2e.crew_api_contract_gateway import Gateway
from e2e.test_crew_api_chat_list_events import _dash
from e2e.test_gateway_boot_matrix import _await_memory_recovery, _Client
from fake_pool_mcp_server import recorded
from mcp_resource_subscription_helpers import (
    FAKE_SERVER,
    INIT_PARAMS,
    RawConnection,
    StubProcess,
    clean_env,
    stub_argv,
)

from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, default_timeout, wait_until

pytestmark = pytest.mark.skipif(
    not os.environ.get("KIROCREW_E2E"),
    reason="Boots a real gateway. Set KIROCREW_E2E=1 to run.",
)

SERVER = "fake"
URI = "file:///notes.md"
_INSTRUCTION = "RESOURCE-WAKE read the notes again"


def _configure(event_service: bool) -> Any:
    def before(env: dict[str, str], _cwd: Path) -> None:
        home = Path(env["KIROCREW_HOME"])
        config = home / "config.json"
        data = json.loads(config.read_text()) if config.exists() else {}
        subs = data.setdefault("mcp_gateway", {}).setdefault("resource_subscriptions", {})
        subs["enabled"] = True
        subs["event_service"] = event_service
        if event_service:
            data.setdefault("channel_servers", {})["wakes"] = {
                "path": "wakes.db",
                "account": "crew",
            }
        config.write_text(json.dumps(data, indent=2))
        # A configured stdio server, so the gateway starts its MCP broker and daemon.
        servers = {
            SERVER: {
                "command": sys.executable,
                "args": _fake_argv(home),
                "env": {"FAKE_POOL_SUBSCRIBE_LOG": str(_subscribe_log(home))},
            }
        }
        (home / "mcp.json").write_text(json.dumps({"mcpServers": servers}))

    return before


@contextmanager
def _booted(event_service: bool) -> Iterator[tuple[Any, _Client]]:
    from kiro_crew.testing.fake_kas_engine import seed_placeholder_sign_in
    from kiro_crew.testing.harness import fake_acp_backend_launcher, spawn_feature_gateway

    with tempfile.TemporaryDirectory(prefix="kc-fake-backend-") as launcher_dir:
        with spawn_feature_gateway(
            fixture="minimal",
            approval="reads",
            kas_backend=fake_acp_backend_launcher(Path(launcher_dir)),
            before_spawn=_configure(event_service),
        ) as handle:
            client = _Client(handle.port, handle.token)
            client.diagnostics = handle.diagnostics
            _await_memory_recovery(client)
            seed_placeholder_sign_in(handle.home)
            yield handle, client


def _served(handle: Any, client: _Client) -> Gateway:
    gateway = Gateway(handle)
    gateway.cookie_client = client  # type: ignore[attr-defined]
    return gateway


def _secret(home: Path, port: int) -> str:
    for path in (home / "run" / f"gateway-{port}.secret", home / ".local_secret"):
        if path.is_file():
            return path.read_text().strip()
    raise AssertionError("the gateway's internal secret is not on disk")


def _attest(home: Path, session_key: str) -> str:
    """The token an MCP child of *session_key* carries, published for this home."""
    token = secrets.token_urlsafe(24)
    script = "import sys\nfrom kiro_crew.session_token_sig import publish_session_token\n"
    script += "publish_session_token(sys.argv[1], sys.argv[2])\n"
    env = {**os.environ, "KIROCREW_HOME": str(home)}
    subprocess.run(
        [sys.executable, "-c", script, token, session_key],
        env=env,
        check=True,
        timeout=FALLBACK_TIMEOUT_SECS,
        encoding="utf-8",
    )
    return token


def _subscribe(handle: Any, session_key: str, token: str) -> dict[str, Any]:
    body = json.dumps({"server": SERVER, "uri": URI, "instruction": _INSTRUCTION})
    conn = http.client.HTTPConnection("127.0.0.1", handle.port, timeout=default_timeout())
    try:
        conn.request(
            "POST",
            "/api/resource-subscriptions",
            body=body,
            headers={
                "Content-Type": "application/json",
                "X-Internal-Secret": _secret(handle.home, handle.port),
                "X-Session-Key": session_key,
                "X-Session-Token": token,
            },
        )
        answer = conn.getresponse()
        raw = answer.read()
    finally:
        conn.close()
    return {"status": answer.status, **json.loads(raw or b"{}")}


def _socket(home: Path) -> Path:
    """The daemon socket this home's gateway serves, read as the gateway resolves it."""
    script = "from kiro_crew.mcp_gateway.daemon_control import configured_socket_path\n"
    script += "print(configured_socket_path())\n"
    out = subprocess.run(
        [sys.executable, "-c", script],
        env={**os.environ, "KIROCREW_HOME": str(home)},
        check=True,
        capture_output=True,
        timeout=FALLBACK_TIMEOUT_SECS,
        encoding="utf-8",
    ).stdout
    path = Path(out.strip().splitlines()[-1])
    wait_until(path.exists, timeout=FALLBACK_TIMEOUT_SECS)
    return path


def _subscribe_log(home: Path) -> Path:
    return home / "fake-subscribed.log"


def _fake_argv(home: Path) -> list[str]:
    return [str(FAKE_SERVER), str(home / "fake-launches.log")]


def _stub_argv(sock: Path, home: Path) -> list[str]:
    """The pooled stub argv for the fake server, which takes its launch log as argv[1]."""
    import base64

    argv = _fake_argv(home)
    b64 = base64.urlsafe_b64encode(json.dumps(argv).encode()).decode()
    base = stub_argv(sock, home)
    i = base.index("--target-args")
    env = json.dumps({"FAKE_POOL_SUBSCRIBE_LOG": str(_subscribe_log(home))})
    return [*base[:i], "--target-args-b64", b64, *base[i + 2 :], "--env-json", env]


def _claim(home: Path, sock: Path, session_key: str) -> str:
    """Claim this process's stubs for *session_key*, as the gateway claims a kiro-cli's.

    Sent from a child that resolves *home* as the gateway does, so its frame carries the
    sender proof only a process outside every agent sandbox can make."""
    script = (
        "import asyncio, sys\n"
        "from kiro_crew.mcp_gateway.claim import mint_stub_session_token, send_claim\n"
        "token = mint_stub_session_token()\n"
        "ok = asyncio.run(send_claim(sys.argv[1], int(sys.argv[2]), sys.argv[3], '', token))\n"
        "print(token)\n"
    )
    out = subprocess.run(
        [sys.executable, "-c", script, str(sock), str(os.getpid()), session_key],
        env={**os.environ, "KIROCREW_HOME": str(home)},
        check=True,
        capture_output=True,
        timeout=FALLBACK_TIMEOUT_SECS,
        encoding="utf-8",
    ).stdout
    return out.strip().splitlines()[-1]


async def _with_session_stub(home: Path, sock: Path, session_key: str, then: Any) -> Any:
    """Run *then* while a real stub of *session_key*'s for the fake server is attached."""
    from kiro_crew.mcp_gateway.claim import STUB_SESSION_TOKEN_ENV

    work = home
    token = await asyncio.to_thread(_claim, home, sock, session_key)
    env = clean_env(home)
    env[STUB_SESSION_TOKEN_ENV] = token
    proc = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "kiro_crew.mcp_gateway.stub",
        *_stub_argv(sock, work),
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
        cwd=work,
        env=env,
    )
    stub = StubProcess(proc)
    try:
        reply = await stub.request(1, "initialize", INIT_PARAMS)
        assert "result" in reply, reply
        return await asyncio.to_thread(then)
    finally:
        await stub.close()


async def _emit_update(home: Path, sock: Path) -> None:
    """One ``notifications/resources/updated`` for :data:`URI`, from another connection
    on the same backend."""
    from kiro_crew.mcp_gateway.resource_holder import HolderSpec, holder_register_frame

    spec = HolderSpec(
        session_key="dashboard:update-sender",
        channel_id="",
        server=SERVER,
        register=_register_payload(sock, home),
        initialize={},
    )
    async with AsyncExitStack() as stack:
        conn = await RawConnection.register(sock, holder_register_frame(spec))
        stack.push_async_callback(conn.close)
        assert "result" in await conn.request(1, "initialize", INIT_PARAMS)
        reply = await conn.request(
            2, "tools/call", {"name": "emit_update", "arguments": {"uri": URI}}
        )
        assert "result" in reply, reply


def _register_payload(sock: Path, home: Path) -> dict[str, Any]:
    from kiro_crew.mcp_gateway import stub as stub_mod
    from kiro_crew.mcp_gateway import stub_register

    payload = stub_register.build_register_payload(stub_mod._parse_args(_stub_argv(sock, home)))
    payload.pop("stub_session_token", None)
    return payload


def _messages(gateway: Gateway, key: str) -> list[Any]:
    slot = _dash(gateway, "GET", f"/api/chat/slots/{key}")
    return list(slot.get("messages") or slot.get("history") or [])


def _wakes_in(gateway: Gateway, key: str) -> int:
    """The rows of the chat that carry the subscription's instruction: one per wake."""
    return sum(1 for row in _messages(gateway, key) if _INSTRUCTION in json.dumps(row))


def _nothing_waits(home: Path) -> bool:
    from kiro_crew.portable_events.store import SqliteStore

    port = SqliteStore(home / "channel-host" / "wakes.db").for_account("crew")
    return not any(box["waiting"] or box["parked"] for box in port.backlog()["inboxes"])


def _new_chat(gateway: Gateway) -> tuple[str, str]:
    """A new chat with one finished turn: its slot key and its session key."""
    from kiro_crew.dashboard.chat_utils_slots import session_key_for

    before = gateway._chat_ids()
    key = _dash(gateway, "POST", "/api/chat/slots", {"agent": "default"})["key"]
    _dash(gateway, "POST", "/api/chat?ws=1", {"slot": key, "message": "hello"})
    wait_until(lambda: len(gateway._chat_ids() - before) == 1, timeout=FALLBACK_TIMEOUT_SECS)
    return key, session_key_for(key, "")


def _held(handle: Any, session_key: str) -> dict[str, Any]:
    token = _attest(handle.home, session_key)

    def subscribe() -> dict[str, Any]:
        return _subscribe(handle, session_key, token)

    sock = _socket(handle.home)
    said = asyncio.run(_with_session_stub(handle.home, sock, session_key, subscribe))
    assert said.get("ok") is True, said
    # The server that took the subscribe is the real fake process, launched by the daemon.
    assert recorded(handle.home / "fake-launches.log"), "the fake server never started"
    return said


@pytest.mark.timeout(600)
def test_one_change_wakes_the_chat_once_through_the_event_service(tmp_path: Path) -> None:
    with _booted(True) as (handle, client):
        gateway = _served(handle, client)
        chat, session_key = _new_chat(gateway)
        _held(handle, session_key)
        asyncio.run(_emit_update(handle.home, _socket(handle.home)))
        wait_until(lambda: _wakes_in(gateway, chat) >= 1, timeout=default_timeout())
        wait_until(lambda: _nothing_waits(handle.home), timeout=FALLBACK_TIMEOUT_SECS)
        assert _wakes_in(gateway, chat) == 1
        assert _stored(handle.home)
        # Close the chat, reopen it, then a change: the close ended the subscription (as
        # on main), so no wake reaches the reopened chat or any other tab, and no Event
        # row is left for the old address.
        _dash(gateway, "DELETE", f"/api/chat/slots/{chat}")
        wait_until(lambda: _held_uris(handle.home) == [], timeout=FALLBACK_TIMEOUT_SECS)
        wait_until(lambda: _resource_rows(handle.home) == [], timeout=FALLBACK_TIMEOUT_SECS)
        _dash(gateway, "POST", f"/api/chat/slots/{chat}/resume", {})
        before = gateway._chat_ids()
        asyncio.run(_emit_update(handle.home, _socket(handle.home)))
        wait_until(lambda: _nothing_waits(handle.home), timeout=FALLBACK_TIMEOUT_SECS)
        assert _wakes_in(gateway, chat) == 1
        assert gateway._chat_ids() == before


def _stored(home: Path) -> bool:
    """Whether the Event service has handed its row's wake to the chat's inbox."""
    import sqlite3

    path = home / "events" / "events.db"
    if not path.exists():
        return False
    with sqlite3.connect(path) as db:
        rows = db.execute("SELECT cursor, pending FROM subscription").fetchall()
    return any(cursor and pending is None for cursor, pending in rows)


def _updated_wakes(gateway: Gateway, key: str) -> int:
    """Wakes for the change itself, not the "may have changed" one a restore sends."""
    return sum(
        1
        for row in _messages(gateway, key)
        if _INSTRUCTION in (text := json.dumps(row)) and "resources/updated" in text
    )


@pytest.mark.timeout(900)
def test_a_wake_stored_before_a_restart_comes_once_after_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.testing.fake_acp_backend import SLOW_HOLD_DIR_ENV, slow_hold_trigger

    monkeypatch.setenv(SLOW_HOLD_DIR_ENV, str(tmp_path))
    with _booted(True) as (handle, client):
        gateway = _served(handle, client)
        chat, session_key = _new_chat(gateway)
        said = _held(handle, session_key)
        # The chat is busy, so the wake waits in its inbox and no turn takes it yet.
        _dash(
            gateway,
            "POST",
            "/api/chat?ws=1",
            {"slot": chat, "message": f"{slow_hold_trigger('busy')}\nplease hold"},
        )
        asyncio.run(_emit_update(handle.home, _socket(handle.home)))
        wait_until(lambda: _stored(handle.home), timeout=FALLBACK_TIMEOUT_SECS)
        assert _updated_wakes(gateway, chat) == 0

        later = handle.restart()
        client = _Client(later.port, later.token)
        client.diagnostics = later.diagnostics
        _await_memory_recovery(client)
        gateway = _served(later, client)
        # The stored wake comes after the restart; the restore's own "may have changed"
        # (today's rule) comes after it, inside the 60 s fold.
        wait_until(lambda: _updated_wakes(gateway, chat) >= 1, timeout=default_timeout())
        wait_until(lambda: _wakes_in(gateway, chat) >= 2, timeout=default_timeout())
        wait_until(lambda: _nothing_waits(later.home), timeout=FALLBACK_TIMEOUT_SECS)
        assert _updated_wakes(gateway, chat) == 1
        assert _wakes_in(gateway, chat) == 2
        print(json.dumps({"subscribed": said.get("id"), "updated_wakes": 1, "wakes": 2}))


@pytest.mark.timeout(600)
def test_with_the_switch_off_a_change_wakes_the_chat_once_as_today(tmp_path: Path) -> None:
    with _booted(False) as (handle, client):
        gateway = _served(handle, client)
        chat, session_key = _new_chat(gateway)
        _held(handle, session_key)
        asyncio.run(_emit_update(handle.home, _socket(handle.home)))
        wait_until(lambda: _wakes_in(gateway, chat) >= 1, timeout=default_timeout())
        assert _wakes_in(gateway, chat) == 1
        assert not (handle.home / "events").exists()


def _held_uris(home: Path) -> list[str]:
    path = home / "mcp-resource-subscriptions" / "subscriptions.json"
    if not path.exists():
        return []
    return [u for h in json.loads(path.read_text())["holders"] for u in h["subscriptions"]]


def _resource_rows(home: Path) -> list[tuple[str, str]]:
    import sqlite3

    path = home / "events" / "events.db"
    if not path.exists():
        return []
    with sqlite3.connect(path) as db:
        return db.execute(
            "SELECT id, to_address FROM subscription WHERE source_key LIKE 'resource:%'"
        ).fetchall()
