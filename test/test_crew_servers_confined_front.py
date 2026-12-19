"""A runtime confined by its own tier, with no per-chat mark, keeps its user stubs.

Main refuses such a runtime's Register from gatewayd with a fallback class, so each
user server runs per chat inside its sandbox. On the HTTP front the same session's
user servers were granted, then refused by the daemon with no stub to fall back to.
The session's own confinement (``crew_placement.session_confined``) now keeps them
stubs, as the per-chat mark does.
"""

from __future__ import annotations

import os
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew.acp import child_spawn_record, fabric_runtime_session_setup, runtime_session_setup
from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS
from kiro_crew.config.integration_sections import MANAGED_STUB_LEADER
from kiro_crew.mcp_gateway import crew_placement, http_session

# The Runtime Fabric's own behaviour: it runs with the fabric on.
pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

ME = os.getpid()


def _stub(name: str) -> dict[str, Any]:
    args = ["-m", http_session.STUB_MODULE, "--server", name]
    return {"name": name, "command": "/venv/bin/python", "args": args}


@pytest.fixture
def granted(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    sent: list[dict[str, Any]] = []

    async def fake_grant(socket_path: str, frame: dict[str, Any]):
        sent.append(frame)
        return 4321, 77, sorted(frame["servers"]), []

    monkeypatch.setattr(http_session, "_grant", fake_grant)
    monkeypatch.setattr(http_session.http_listener, "held_port", lambda sock: 4321)
    monkeypatch.setattr(http_session.http_listener, "serving_daemon", lambda sock: 77)
    monkeypatch.setattr(http_session, "build_claim_frame", lambda *a: {"caller": {}, "pid": ME})
    yield sent
    http_session._GRANTED.clear()


@pytest.mark.asyncio
@pytest.mark.parametrize(("confined", "served"), [(True, [MANAGED_STUB_LEADER]), (False, None)])
async def test_the_front_takes_only_the_control_plane_of_a_confined_session(
    granted, confined, served
):
    entries = [_stub("browser"), _stub(MANAGED_STUB_LEADER)]
    out = await http_session.serve_over_http(
        "/sock", ME, "dashboard:a", "stub-token", entries, confined=confined
    )
    assert sorted(granted[0]["servers"]) == (served or ["browser", MANAGED_STUB_LEADER])
    by_name = {e["name"]: e for e in out}
    assert (by_name["browser"] == _stub("browser")) is confined


@pytest.mark.asyncio
async def test_a_runtime_confined_by_its_tier_keeps_its_user_stubs(granted, monkeypatch):
    from kiro_crew.acp import runtime as acp_runtime

    async def noop(*a, **k):
        return True

    monkeypatch.setattr(fabric_runtime_session_setup.http_listener, "SUPPORTED", True)
    monkeypatch.setattr(acp_runtime, "send_claim", noop)
    monkeypatch.setattr(runtime_session_setup, "send_agent_binding", noop)
    monkeypatch.setattr(acp_runtime, "publish_session_token", lambda *a: None)
    monkeypatch.setattr(crew_placement, "runtime_confined", lambda backend, mode: mode == "strict")
    rt: Any = SimpleNamespace(
        acp_backend=ACP_BACKEND_KAS,
        _acp_backend=ACP_BACKEND_KAS,
        _mcp_gateway_socket="/sock",
        pid=ME,
        _extra_env={},
        _spawn_sandbox_tier="strict",
    )
    setattr(
        rt,
        child_spawn_record.HOST_ATTR,
        child_spawn_record.ChildSpawnRecord(
            wrap_kwargs={"mode": "strict"},
            background_scope=False,
            scoped=False,
            rlimit_profile="session-host",
            env={"PATH": "/usr/bin"},
            cwd="/work",
            wrapped_by_crew=True,
        ),
    )
    entries, _token = await runtime_session_setup._own_stub_session(
        rt, [_stub("browser"), _stub(MANAGED_STUB_LEADER)], "dashboard:strict", "/w"
    )
    assert [sorted(f["servers"]) for f in granted] == [[MANAGED_STUB_LEADER]]
    by_name = {e["name"]: e for e in entries}
    assert by_name["browser"].get("type") != "http"
    assert by_name[MANAGED_STUB_LEADER]["type"] == "http"


@pytest.mark.asyncio
@pytest.mark.parametrize("tier", ["cc", "strict"])
async def test_an_engine_wrapped_above_standard_grants_no_user_server_so_gets_no_copy(
    granted, monkeypatch, tier
):
    """The real tier rule, end to end: such a session's user servers stay stubs in its sandbox.

    A per-chat copy exists only for a server the grant carries, so this is what keeps a
    copy from ever serving an engine fenced tighter than ``standard``.
    """
    import kiro_crew.sandbox as sandbox_facade
    from kiro_crew.acp import runtime as acp_runtime

    async def noop(*a, **k):
        return True

    monkeypatch.setattr(sandbox_facade, "_governance_sandbox_floor", lambda: None)
    monkeypatch.setattr(fabric_runtime_session_setup.http_listener, "SUPPORTED", True)
    monkeypatch.setattr(acp_runtime, "send_claim", noop)
    monkeypatch.setattr(runtime_session_setup, "send_agent_binding", noop)
    monkeypatch.setattr(acp_runtime, "publish_session_token", lambda *a: None)
    rt: Any = SimpleNamespace(
        acp_backend=ACP_BACKEND_KAS,
        _acp_backend=ACP_BACKEND_KAS,
        _mcp_gateway_socket="/sock",
        pid=ME,
        _extra_env={},
        _spawn_sandbox_tier=tier,
    )
    setattr(
        rt,
        child_spawn_record.HOST_ATTR,
        child_spawn_record.ChildSpawnRecord(
            wrap_kwargs={"mode": "standard"},
            background_scope=False,
            scoped=False,
            rlimit_profile="session-host",
            env={"PATH": "/usr/bin"},
            cwd="/work",
            wrapped_by_crew=True,
        ),
    )
    await runtime_session_setup._own_stub_session(
        rt, [_stub("puppeteer"), _stub(MANAGED_STUB_LEADER)], f"dashboard:{tier}", "/w"
    )
    assert [sorted(f["servers"]) for f in granted] == [[MANAGED_STUB_LEADER]]
