"""A chat subscribes to a local MCP server's event on a real gateway, and is woken once.

One real gateway (the packaged fake ACP backend as its engine) with
``mcp_gateway.event_subscriptions.enabled`` and ``channel_servers.wakes`` set in its
``config.json``, and one local MCP server routed through its MCP gateway
(``fake_pool_mcp_server.py`` in events mode). The fake engine starts no MCP child, so the
test starts the server's stub itself, exactly as the rewritten agent spec names it and
claimed for the chat's session, as a harness does. While a turn of the chat holds, the
``subscribe`` tool's route is called for that chat's attested session. Then one event
happens on the server, and the chat gets exactly one untrusted wake-up turn for it.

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
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest
from e2e.crew_api_contract_gateway import Gateway
from e2e.test_crew_api_chat_list_events import _dash, _json
from e2e.test_gateway_boot_matrix import _await_memory_recovery, _Client
from fake_pool_mcp_server import recorded

from kiro_crew import platform_compat as pc
from kiro_crew.testing.fake_acp_backend import SLOW_HOLD_DIR_ENV, slow_hold_path, slow_hold_trigger
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, wait_until

pytestmark = [
    pytest.mark.skipif(
        not os.environ.get("KIROCREW_E2E"),
        reason="Boots a real gateway. Set KIROCREW_E2E=1 to run.",
    ),
    pytest.mark.skipif(pc.IS_WINDOWS, reason="claims resolve the peer's ancestry via SO_PEERCRED"),
]

SERVER = "eventsfake"
AGENT = "events-probe"
EVENT = "thing.happened"
_TEXT = "MCP-EVENT-WAKE read the event and report"
_FAKE_SERVER = Path(__file__).resolve().parents[1] / "fake_pool_mcp_server.py"


def _configure(events_file: Path, extra_env: dict[str, str]) -> Any:
    def before_spawn(env: dict[str, str], _cwd: Path) -> None:
        home = Path(env["KIROCREW_HOME"])
        config = home / "config.json"
        data = json.loads(config.read_text()) if config.exists() else {}
        data.setdefault("channel_servers", {})["wakes"] = {"path": "wakes.db", "account": "crew"}
        gateway = data.setdefault("mcp_gateway", {})
        gateway.update(enabled=True, stub_servers=[SERVER])
        gateway["event_subscriptions"] = {"enabled": True}
        config.write_text(json.dumps(data, indent=2))
        agents = Path(env["KIRO_HOME"]) / "agents"
        agents.mkdir(parents=True, exist_ok=True)
        spec = {
            "name": AGENT,
            "description": "probe",
            # A server outside ``tools`` gets no stub.
            "tools": [f"@{SERVER}"],
            "mcpServers": {
                SERVER: {
                    "command": sys.executable,
                    "args": [str(_FAKE_SERVER), str(events_file.with_suffix(".launches"))],
                    "env": {
                        "FAKE_POOL_EVENTS_FILE": str(events_file),
                        # Its subscription mode also answers ping, as a real server does.
                        "FAKE_POOL_SUBSCRIBE_LOG": str(events_file.with_suffix(".subscribes")),
                        **extra_env,
                    },
                }
            },
        }
        (agents / f"{AGENT}.json").write_text(json.dumps(spec, indent=2))

    return before_spawn


@contextmanager
def _booted(
    events_file: Path, extra_env: dict[str, str] | None = None
) -> Iterator[tuple[Any, _Client]]:
    from kiro_crew.testing.fake_kas_engine import seed_placeholder_sign_in
    from kiro_crew.testing.harness import fake_acp_backend_launcher, spawn_feature_gateway

    with tempfile.TemporaryDirectory(prefix="kc-fake-backend-") as launcher_dir:
        with spawn_feature_gateway(
            fixture="minimal",
            approval="reads",
            kas_backend=fake_acp_backend_launcher(Path(launcher_dir)),
            before_spawn=_configure(events_file, extra_env or {}),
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
    """The token an MCP child of *session_key* carries, published for this home by a child
    process that resolves the home as the gateway does."""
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


def _stub_entry(home: Path) -> dict[str, Any]:
    """The stub the gateway's rewrite put in place of the server, in an overlay spec."""
    for path in sorted(home.rglob(f"{AGENT}.json")):
        try:
            spec = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        entry = (spec.get("mcpServers") or {}).get(SERVER)
        if isinstance(entry, dict) and "kiro_crew.mcp_gateway.stub" in json.dumps(entry):
            return dict(entry)
    raise AssertionError(f"the gateway's rewrite put no stub for {SERVER} under {home}")


def _socket_of(entry: dict[str, Any]) -> Path:
    import base64

    args = list(entry.get("args") or [])
    for arg in args:
        if arg.startswith("--stub-flags-b64="):
            args = json.loads(base64.b64decode(arg.split("=", 1)[1]))
    return Path(args[args.index("--socket") + 1])


def _call(handle: Any, session_key: str, token: str, body: dict[str, Any]) -> str:
    conn = http.client.HTTPConnection("127.0.0.1", handle.port, timeout=FALLBACK_TIMEOUT_SECS)
    try:
        conn.request(
            "POST",
            "/api/automation",
            body=json.dumps(body),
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
    if answer.status != 200:
        return f"HTTP {answer.status}: {raw[:300]!r}"
    return str(json.loads(raw)["text"])


def _wakes_in(gateway: Gateway, chat: str) -> int:
    items = _json(
        gateway._owner_call("GET", f"/v1/crew/chats/{chat}/items?order=asc"), 200, "items"
    )["data"]
    return sum(
        1
        for item in items
        if item.get("role") == "user"
        and "untrusted" in json.dumps(item)
        and _TEXT in json.dumps(item)
    )


async def _stub(entry: dict[str, Any], home: Path, session_key: str, token: str) -> Any:
    from mcp_resource_subscription_helpers import INIT_PARAMS, StubProcess, clean_env

    from kiro_crew.mcp_gateway import transport
    from kiro_crew.mcp_gateway.claim import STUB_SESSION_TOKEN_ENV
    from kiro_crew.testing.wait import async_wait_until

    socket_path = _socket_of(entry)
    # The broker starts after the gateway's ready line.
    await async_wait_until(
        lambda: transport.endpoint_exists(socket_path),
        off_loop=True,
        timeout=180,  # flake-ok: the broker starts after the ready line, on a loaded host too
        describe=lambda: f"the MCP gateway never bound {socket_path}",
    )
    # Signed with the gateway home's key, as a local ``kirocrew chat`` claims its runtime:
    # a child that resolves that home, naming this process, the stub's parent.
    script = (
        "import asyncio, logging, sys\nlogging.basicConfig()\n"
        "from kiro_crew.mcp_gateway.claim import send_claim\n"
        "asyncio.run(send_claim(sys.argv[1], int(sys.argv[2]), sys.argv[3], '', sys.argv[4]))\n"
        "sys.exit(0)\n"
    )
    claimed = subprocess.run(
        [sys.executable, "-c", script, str(socket_path), str(os.getpid()), session_key, token],
        env={**os.environ, "KIROCREW_HOME": str(home)},
        capture_output=True,
        timeout=FALLBACK_TIMEOUT_SECS,
        encoding="utf-8",
    )
    # Sent before the stub registers, so ``claim-noop`` is the usual answer.
    assert claimed.returncode == 0 and "claim-" not in claimed.stderr, claimed.stderr[-1500:]
    env = {**clean_env(home), **(entry.get("env") or {}), STUB_SESSION_TOKEN_ENV: token}
    proc = await asyncio.create_subprocess_exec(
        entry["command"],
        *entry.get("args", []),
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
        env=env,
    )
    stub = StubProcess(proc)
    reply = await stub.request(1, "initialize", INIT_PARAMS)
    assert "result" in reply, reply
    return stub


def _state(handle: Any, gateway: Gateway, chat: str) -> str:
    """What the row and the chat hold, for a failure message."""
    import sqlite3

    db = sqlite3.connect(str(handle.home / "events" / "events.db"))
    rows = db.execute(
        "SELECT id, health, reason, cursor, seq, pending IS NOT NULL FROM subscription"
    )
    found = [list(r) for r in rows.fetchall()]
    db.close()
    items = _json(
        gateway._owner_call("GET", f"/v1/crew/chats/{chat}/items?order=asc"), 200, "items"
    )["data"]
    said = [(i.get("role"), json.dumps(i)[:300]) for i in items]
    return f"rows {found}; items {said}"


def _settled(home: Path, cursor: str = "1") -> bool:
    """Whether nothing is left that could bring a second wake: the row read past the one
    event and owes no send, and nothing waits in the chat's inbox."""
    import sqlite3

    from kiro_crew.portable_events.store import SqliteStore

    db = sqlite3.connect(str(home / "events" / "events.db"))
    try:
        rows = db.execute("SELECT state, pending FROM subscription").fetchall()
    finally:
        db.close()
    if len(rows) != 1 or rows[0][1] is not None or json.loads(rows[0][0]).get("cursor") != cursor:
        return False
    port = SqliteStore(home / "channel-host" / "wakes.db").for_account("crew")
    return not any(box["waiting"] or box["parked"] for box in port.backlog()["inboxes"])


@pytest.mark.timeout(600)
def test_one_local_mcp_event_wakes_the_chat_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.dashboard.chat_utils_slots import session_key_for

    monkeypatch.setenv(SLOW_HOLD_DIR_ENV, str(tmp_path))
    events_file = tmp_path / "events.jsonl"
    events_file.write_text("")
    loop = asyncio.new_event_loop()
    stub = None
    try:
        with _booted(events_file) as (handle, client):
            gateway = _served(handle, client)
            before = gateway._chat_ids()
            key = _dash(gateway, "POST", "/api/chat/slots", {"agent": AGENT})["key"]
            (chat,) = gateway._chat_ids() - before
            _dash(
                gateway,
                "POST",
                "/api/chat?ws=1",
                {"slot": key, "message": f"{slow_hold_trigger('subscribe')}\nplease hold"},
            )
            session_key = session_key_for(key, "")
            token = _attest(handle.home, session_key)
            entry = _stub_entry(handle.home)
            stub = loop.run_until_complete(_stub(entry, handle.home, session_key, token))

            # The agent finds the server and its event first.
            find = {"kind": "sources"}
            listed = wait_until(
                lambda: (lambda text: text if SERVER in text else "")(
                    _call(handle, session_key, token, {"op": "list", "tool": "list", "args": find})
                ),
                timeout=FALLBACK_TIMEOUT_SECS,
            )
            page = json.loads(listed.split("\n", 1)[1])["outside_data"]
            assert page == {
                "servers": [{"server": SERVER, "health": "ok", "events": [EVENT]}],
                "next": None,
            }, listed
            # A server this session does not have reads as an empty page, as one hidden.
            none = {"kind": "sources", "server": "nowhere"}
            nowhere = _call(
                handle, session_key, token, {"op": "list", "tool": "list", "args": none}
            )
            assert json.loads(nowhere.split("\n", 1)[1])["outside_data"] == {
                "servers": [],
                "next": None,
            }

            args = {"server": SERVER, "event": EVENT, "arguments": {"topic": "a"}, "text": _TEXT}
            body = {"op": "subscribe", **args, "tool": "subscribe", "args": args}
            # The held turn may not be running yet when the first call comes.
            said = wait_until(
                lambda: (lambda text: text if text.startswith("Subscribed.") else "")(
                    _call(handle, session_key, token, body)
                ),
                timeout=FALLBACK_TIMEOUT_SECS,
            )
            Path(slow_hold_path(str(tmp_path), "subscribe")).write_text("go")

            with events_file.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps({"eventId": "e1", "topic": "a", "data": {"n": 1}}) + "\n")
            wait_until(
                lambda: _wakes_in(gateway, chat) >= 1,
                timeout=FALLBACK_TIMEOUT_SECS,
                # A read while the wake's own turn runs answers 409: read again.
                ignoring=(AssertionError,),
                describe=lambda: f"no wake came; {said!r}; " + _state(handle, gateway, chat),
            )
            wait_until(lambda: _settled(handle.home), timeout=FALLBACK_TIMEOUT_SECS)
            wakes = wait_until(
                lambda: _wakes_in(gateway, chat) or None,
                timeout=FALLBACK_TIMEOUT_SECS,
                ignoring=(AssertionError,),
            )
            assert wakes == 1
            # The gateway's daemon ran the server; the fake engine starts none.
            assert recorded(events_file.with_suffix(".launches"))
    finally:
        if stub is not None:
            loop.run_until_complete(stub.close())
        loop.close()
