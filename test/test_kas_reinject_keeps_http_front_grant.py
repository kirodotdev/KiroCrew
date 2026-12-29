"""With the Runtime Fabric on, a no-op MCP write keeps a KAS session on the HTTP front resident.

Each composition mints a new HTTP grant token (``http_session.serve_over_http``) and
puts it in every front element's ``Authorization`` header. The re-inject compare
(``mcp_projection_fingerprint``) replaces that composition's own grant token as it
replaces the stub token, so an unchanged set sends no load and the session keeps
its first grant. The grant minted for the declined load is revoked
(``revoke_on_failed_start``). Every real change still reloads: the front's port, a
server added or removed, a server moved between stub and front, a ``url``, any
other header, a user server's own bearer.

The runtime is a real ``AcpRuntime`` on a fake process that records the verbs;
gatewayd's grant answer and revoke are fakes, and every token is a made-up value.
"""

from __future__ import annotations

import asyncio
import copy
import itertools
from typing import Any, Callable
from unittest.mock import MagicMock

import pytest
from acp_runtime_helpers import _fast_no_report_ceiling  # noqa: F401
from acp_runtime_helpers import _pinned_kiro_cli_version  # noqa: F401
from acp_runtime_helpers import _stub_sel_for_permission_tests  # noqa: F401
from acp_runtime_helpers import _make_runtime
from test_kas_mcp_reinject_unchanged_set import _BATCH, _hold_a_job, _old_handle

from kiro_crew.acp import fabric_runtime_session_setup
from kiro_crew.acp import runtime as acp_runtime
from kiro_crew.acp import runtime_session_load, runtime_session_setup
from kiro_crew.acp.session_provider import AcpSessionProvider
from kiro_crew.acp.types import ACP_BACKEND_KAS, METHOD_SESSION_CLOSE, METHOD_SESSION_LOAD
from kiro_crew.edition_locks import RUNTIME_FABRIC_ENV, runtime_fabric_on
from kiro_crew.mcp_gateway import http_session

SOCK = "/sock-keep-resident"
DAEMON = 77


def _stub(name: str) -> dict[str, Any]:
    args = ["-m", http_session.STUB_MODULE, "--server", name]
    return {"name": name, "command": "/venv/bin/python", "args": args, "env": []}


def _user_http(url: str = "https://mcp.example.test/a", key: str = "made-up-key") -> dict:
    """A user's own remote server, which no grant token names."""
    return {
        "type": "http",
        "name": "remote",
        "url": url,
        "headers": [
            {"name": "X-Api-Key", "value": key},
            {"name": "Authorization", "value": "Bearer made-up-user-bearer"},
        ],
    }


class _World:
    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.pooled: list[dict[str, Any]] = [_stub("docs"), _stub("web"), _user_http()]
        self.port = 4321
        self.serve: Callable[[list[str]], list[str]] = lambda names: names
        self.sent: list[str] = []
        self.revoked: list[str] = []
        counter = itertools.count(1)
        # Made-up grant tokens, 64 hex digits each, never a real one.
        monkeypatch.setattr(http_session.secrets, "token_hex", lambda n: f"{next(counter):064x}")

        async def noop(*a: Any, **k: Any) -> bool:
            return True

        async def grant(socket_path: str, frame: dict[str, Any]) -> tuple:
            return self.port, DAEMON, self.serve(sorted(frame["servers"])), []

        async def revoke(socket_path: str, stub: str) -> None:
            self.revoked.append(stub)

        monkeypatch.setattr(http_session, "_GRANTED", {})
        monkeypatch.setattr(http_session, "_grant", grant)
        monkeypatch.setattr(http_session, "_revoke", revoke)
        monkeypatch.setattr(http_session.http_listener, "held_port", lambda sock: self.port)
        monkeypatch.setattr(http_session.http_listener, "serving_daemon", lambda sock: DAEMON)
        monkeypatch.setattr(
            http_session, "build_claim_frame", lambda *a: {"caller": {}, "pid": 4242}
        )
        monkeypatch.setattr(fabric_runtime_session_setup.http_listener, "SUPPORTED", True)
        for module in (acp_runtime, runtime_session_setup):
            monkeypatch.setattr(module, "send_claim", noop)
            monkeypatch.setattr(module, "publish_session_token", lambda *a: None)
        monkeypatch.setattr(runtime_session_setup, "send_agent_binding", noop)
        monkeypatch.setattr(
            acp_runtime,
            "_pooled_session_servers_and_ref_spec",
            lambda *a, **k: (copy.deepcopy(self.pooled), None, (), ()),
        )
        monkeypatch.setattr(runtime_session_load, "MOUNTED_MCP_WAIT_SECS", 0)
        from kiro_crew.acp.harness import SessionExtras

        runtime, _, _ = _make_runtime()
        runtime._can_load_session = True
        runtime._acp_backend = ACP_BACKEND_KAS
        runtime._mcp_gateway_socket = SOCK

        async def send(method: str, params: dict, timeout: float | None = None) -> dict:
            if method in (METHOD_SESSION_CLOSE, METHOD_SESSION_LOAD):
                self.sent.append(method)
            if method == METHOD_SESSION_LOAD:
                self.last_servers = params.get("mcpServers") or []
                if runtime_fabric_on():
                    # The engine names the session's organization rule (none in force)
                    # before it answers the load, as the reader loop records it.
                    from kiro_crew.mcp_gateway import http_rule

                    rule = {"sessionId": params.get("sessionId"), "isEnterprise": False}
                    http_rule.note_frame(runtime, http_rule.GOVERNANCE, rule)
                return {"modes": {"currentModeId": "kirocrew"}, "models": []}
            return {}

        async def agents(agent: str, **_kwargs: object) -> SessionExtras:
            return SessionExtras(custom_agents=copy.deepcopy(_BATCH), mcp_prereg_clients={})

        monkeypatch.setattr(runtime, "_send_and_await", send)
        monkeypatch.setattr(runtime, "_kas_custom_agents", agents)
        self.provider = AcpSessionProvider(
            _old_handle(),  # type: ignore[arg-type]
            runtime,
            session_key="dashboard:keep",
            kas_memory_mode="",
        )
        self.provider.reclaim = MagicMock()  # type: ignore[method-assign]

    async def reinject(self) -> None:
        self.provider.mark_mcp_config_changed()
        await self.provider.apply_pending_mcp_reinjection()
        # Each revoke is a task the loop runs; wait for exactly those.
        await asyncio.gather(*list(http_session._REVOKES))

    async def start(self) -> str:
        """Load once so the handle records its set; the stub token its grant is under."""
        await self.reinject()
        assert self.sent == [METHOD_SESSION_CLOSE, METHOD_SESSION_LOAD]
        self.sent.clear()
        self.revoked.clear()
        return str(self.provider._handle.stub_session_token)


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch) -> _World:
    return _World(monkeypatch)


def _front_elements(servers: list[dict[str, Any]]) -> list[str]:
    return sorted(e["name"] for e in servers if e.get("type") == "http" and e["name"] != "remote")


@pytest.mark.asyncio
@pytest.mark.usefixtures("runtime_fabric_on")
async def test_a_write_that_changes_nothing_keeps_the_session_and_its_grant(world) -> None:
    resident = await world.start()
    assert _front_elements(world.last_servers) == ["docs", "web"]
    held = http_session.granted_frame(resident)["token"]
    handle = world.provider._handle

    await world.reinject()

    assert world.sent == []
    assert world.provider._handle is handle
    # The session's MCP calls go on over the grant it already holds.
    assert http_session.granted_frame(resident)["token"] == held
    assert resident not in world.revoked


@pytest.mark.asyncio
@pytest.mark.usefixtures("runtime_fabric_on")
async def test_the_declined_grant_is_revoked(world) -> None:
    resident = await world.start()

    await world.reinject()

    assert world.sent == []
    assert list(http_session._GRANTED) == [resident]
    assert len(world.revoked) == 1 and world.revoked[0] != resident


@pytest.mark.asyncio
@pytest.mark.usefixtures("runtime_fabric_on")
async def test_the_front_not_serving_keeps_stubs_and_sends_no_load(world) -> None:
    world.serve = lambda names: []
    await world.start()
    assert _front_elements(world.last_servers) == []

    await world.reinject()

    assert world.sent == []


@pytest.mark.asyncio
@pytest.mark.usefixtures("runtime_fabric_on")
async def test_some_servers_on_the_front_and_some_stubs_send_no_load(world) -> None:
    world.serve = lambda names: [n for n in names if n != "web"]
    await world.start()
    assert _front_elements(world.last_servers) == ["docs"]

    await world.reinject()

    assert world.sent == []


def _port_moved(world: _World) -> None:
    world.port = 4322


def _server_added(world: _World) -> None:
    world.pooled.append(_stub("extra"))


def _server_removed(world: _World) -> None:
    world.pooled = [e for e in world.pooled if e["name"] != "web"]


def _moved_to_a_stub(world: _World) -> None:
    world.serve = lambda names: [n for n in names if n != "web"]


def _other_header(world: _World) -> None:
    world.pooled[2] = _user_http(key="made-up-key-2")


def _user_bearer(world: _World) -> None:
    world.pooled[2]["headers"][1]["value"] = "Bearer made-up-user-bearer-2"


def _url(world: _World) -> None:
    world.pooled[2] = _user_http(url="https://mcp.example.test/b")


@pytest.mark.asyncio
@pytest.mark.usefixtures("runtime_fabric_on")
@pytest.mark.parametrize(
    "change",
    [
        _port_moved,
        _server_added,
        _server_removed,
        _moved_to_a_stub,
        _other_header,
        _user_bearer,
        _url,
    ],
)
async def test_a_real_change_reloads(world, change) -> None:
    await world.start()
    change(world)

    await world.reinject()

    assert world.sent == [METHOD_SESSION_CLOSE, METHOD_SESSION_LOAD]


def _other_argv(world: _World) -> None:
    """A front element shows the server's name alone: its command is in the grant."""
    world.pooled[0]["args"].append("--verbose")


@pytest.mark.asyncio
@pytest.mark.usefixtures("runtime_fabric_on")
@pytest.mark.parametrize(
    "change, waits",
    [(_server_added, True), (_server_removed, False), (_other_argv, False), (_user_bearer, False)],
)
async def test_only_an_added_server_waits_for_a_background_job(
    world, monkeypatch, change, waits
) -> None:
    resident = await world.start()
    held = http_session.granted_frame(resident)["token"]
    _hold_a_job(monkeypatch, world.provider.session_id)
    change(world)

    await world.reinject()

    assert world.sent == ([] if waits else [METHOD_SESSION_CLOSE, METHOD_SESSION_LOAD])
    assert world.provider._mcp_reinject_pending is waits
    if waits:
        assert http_session.granted_frame(resident)["token"] == held


@pytest.mark.asyncio
@pytest.mark.usefixtures("runtime_fabric_on")
@pytest.mark.parametrize("change", [None, _server_added], ids=["alone", "with an added server"])
async def test_a_lost_grant_waits_for_no_job(world, monkeypatch, change) -> None:
    """Nothing the front serves answers the session until it reloads."""
    resident = await world.start()
    _hold_a_job(monkeypatch, world.provider.session_id)
    if change is not None:
        change(world)
    http_session._GRANTED.pop(resident)

    await world.reinject()

    assert world.sent == [METHOD_SESSION_CLOSE, METHOD_SESSION_LOAD]


@pytest.mark.asyncio
@pytest.mark.usefixtures("runtime_fabric_on")
async def test_the_first_server_on_the_front_waits_for_a_background_job(world, monkeypatch) -> None:
    """The session had nothing on the front, so it held no grant that could be lost."""
    world.pooled = [_user_http()]
    await world.start()
    assert http_session._GRANTED == {}
    _hold_a_job(monkeypatch, world.provider.session_id)
    _server_added(world)

    await world.reinject()

    assert world.sent == [] and world.provider._mcp_reinject_pending is True


@pytest.mark.asyncio
async def test_fabric_off_reaches_no_grant_code(world, monkeypatch) -> None:
    # Unset even under a run that forces the fabric on for every test.
    monkeypatch.delenv(RUNTIME_FABRIC_ENV, raising=False)
    calls: list[str] = []
    monkeypatch.setattr(http_session, "granted_frame", lambda stub: calls.append(stub) or {})
    monkeypatch.setattr(http_session, "grant_lost", lambda stub: calls.append(stub) or False)
    await world.start()
    assert _front_elements(world.last_servers) == []

    await world.reinject()

    assert world.sent == []
    assert calls == []
    assert http_session._GRANTED == {}
