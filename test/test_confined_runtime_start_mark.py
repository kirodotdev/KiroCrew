"""A strict KAS chat's own runtime carries main's per-chat mark into its session's stubs.

The provider factory marks a session confined past ``standard`` per chat
(``session_confinement.PER_CHAT_ENV`` in its ``extra_env``). On this line a chat's
start builds its ``AcpRuntime`` from the provider's placeholder client
(``providers/acp_runtime_start._start_kiro_runtime_impl``), and that runtime stamps
the mark onto every stub element ``session/new`` declares
(``runtime_session_setup._own_stub_session``). Dropping the copy at either step
would let a confined chat's user servers reach a shared backend.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from kiro_crew.acp import fabric_runtime_session_setup
from kiro_crew.mcp_gateway import session_confinement
from kiro_crew.mcp_gateway.http_session import STUB_MODULE

# The Runtime Fabric's own behaviour: it runs with the fabric on.
pytestmark = pytest.mark.usefixtures("runtime_fabric_on")


class _Stop(Exception):
    pass


@pytest.fixture
def no_floor(monkeypatch):
    import kiro_crew.sandbox as sandbox_facade

    monkeypatch.setattr(sandbox_facade, "_governance_sandbox_floor", lambda: None)


def _strict_kas_provider(monkeypatch) -> Any:
    from kiro_crew import members
    from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS
    from kiro_crew.config.loader import KiroCrewConfig

    monkeypatch.setattr(members, "select_provider_backend", lambda *a, **k: ACP_BACKEND_KAS)
    cfg = KiroCrewConfig()
    cfg.agent.sandbox = "strict"
    cfg.mcp_gateway.overlay_dir = "/run/overlay"
    cfg.mcp_gateway.socket_path = "/run/gw.sock"
    return cfg.create_provider_factory()(session_key="dashboard:strict", agent="kirocrew")


def _started_runtime(monkeypatch, provider) -> Any:
    """The ``AcpRuntime`` the chat's start builds, stopped right after it is built."""
    from kiro_crew.acp.runtime import AcpRuntime

    built: list[Any] = []

    def _capture(**kwargs):
        built.append(AcpRuntime(**kwargs))
        raise _Stop

    monkeypatch.setattr("kiro_crew.providers.acp.AcpRuntime", _capture)

    async def run():
        with pytest.raises(_Stop):
            await provider._start_kiro_runtime_impl({}, {})

    asyncio.run(run())
    (runtime,) = built
    return runtime


def test_a_strict_kas_chats_runtime_and_its_stubs_carry_the_per_chat_mark(
    no_floor, monkeypatch
) -> None:
    import kiro_crew.acp.runtime as rt_mod
    from kiro_crew.acp import runtime_session_setup

    provider = _strict_kas_provider(monkeypatch)
    runtime = _started_runtime(monkeypatch, provider)
    assert runtime._extra_env.get(session_confinement.PER_CHAT_ENV) == "1"

    async def noop(*_a, **_k):
        return True

    monkeypatch.setattr(rt_mod, "publish_session_token", lambda *_a: None)
    monkeypatch.setattr(rt_mod, "send_claim", noop)
    monkeypatch.setattr(runtime_session_setup, "send_agent_binding", noop)
    monkeypatch.setattr(fabric_runtime_session_setup.http_listener, "SUPPORTED", False)
    monkeypatch.setattr(type(runtime), "pid", property(lambda _self: 4242))

    def stub(name: str) -> dict[str, Any]:
        return {"name": name, "command": "python", "args": ["-m", STUB_MODULE, "--server", name]}

    entries, _token = asyncio.run(
        runtime._own_stub_session([stub("browser"), stub("kirocrew-core")], "dashboard:strict")
    )

    marked = {"name": session_confinement.PER_CHAT_ENV, "value": "1"}
    assert entries and all(marked in e["env"] for e in entries), entries
