"""The sign-in and MCP registry cases of a KAS chat, each through Crew's own path.

One row per case: who is signed in, whether the host declares
``agent.mcp_registry_mode`` (and so serves the registry loopback site), and what
the engine answered for that case when it was run live against a stand-in service
and registry. The engine's answer is replayed as frames. Everything Crew does
with it is Crew's own code, with no hand-built element: the sign-in it answers
the engine with, the spec its writer emits, the projection, the hoist, the
harness's marking, the site's record, the readiness wait and the session notice.
"""

from __future__ import annotations

import asyncio
import json
import os
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from session_handle_helpers import bare_session_handle

from kiro_crew import kas_registry_loopback as reg
from kiro_crew.acp import kas_agents, session_handle_mcp
from kiro_crew.acp._dispatch import build_session_new_params
from kiro_crew.acp.harness.kas import KasHarness
from kiro_crew.acp.kas_withheld_notice import withheld_credentials_notice
from kiro_crew.acp.mcp_session_report import McpSessionReport, required_managed_servers
from kiro_crew.acp.session_handle_mcp import KasGovernanceOffError
from kiro_crew.acp.types import (
    METHOD_KAS_MCP_GOVERNANCE_DISABLED,
    METHOD_KAS_MCP_STATUS,
    JsonRpcMessage,
)
from kiro_crew.agent_materialization import managed_mcp
from kiro_crew.auth import bridge
from kiro_crew.auth.login.endpoints import AMZN_START_URL
from kiro_crew.auth.provider import KasAuthProvider
from kiro_crew.auth.store import KasToken, TokenStore
from kiro_crew.auth.whoami import START_URL_EXTRA_KEY
from kiro_crew.providers.acp import AcpProvider
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

_SID = "sess-case"
_ARN = "arn:aws:codewhisperer:us-east-1:111122223333:profile/ORG"
_CLIENT = {"kiro": {"resource": {"source": {"origin": "client"}}}}
_LISTED = "run only once that registry lists them"
_UNREAD = "could not read your organization's MCP settings"
#: The read also fails offline and on a dead key, so both texts name those first.
_UNREAD_CHECK = (
    "Check that this machine is online and that your Kiro sign-in or API key still works"
)


def _status(servers: tuple[str, ...] = (), **lists: object) -> JsonRpcMessage:
    """A ``_kiro/mcp/status`` naming *servers* connected, with the registry *lists* given."""
    entries = [
        {
            "name": name,
            "status": "connected",
            "tools": [{"name": "ping", "description": "probe", "disabled": False}],
            "_meta": _CLIENT,
        }
        for name in servers
    ]
    return JsonRpcMessage(
        method=METHOD_KAS_MCP_STATUS, params={"sessionId": _SID, "servers": entries, **lists}
    )


def _connected(required: tuple[str, ...]) -> list[JsonRpcMessage]:
    return [_status(required)]


def _connected_under_a_registry(required: tuple[str, ...]) -> list[JsonRpcMessage]:
    catalog = [{"name": name, "enabled": True} for name in required]
    return [_status(required, accessMode="registry", registryServers=catalog)]


def _catalog_without_crew(required: tuple[str, ...]) -> list[JsonRpcMessage]:
    return [
        _status(
            accessMode="registry",
            unresolvedRegistryServers=list(required),
            registryServers=[{"name": "company-docs", "enabled": False}],
        )
    ]


def _settings_unread(_required: tuple[str, ...]) -> list[JsonRpcMessage]:
    off = JsonRpcMessage(
        method=METHOD_KAS_MCP_GOVERNANCE_DISABLED,
        params={"sessionId": _SID, "reason": "api_failure"},
    )
    return [_status(), off]


@dataclass(frozen=True)
class Case:
    sign_in: str  # builder_id | internal | company | api_key
    registry_mode: bool
    engine: object  # the frames the engine sent for this case
    label: str | None  # the sign-in Crew names to the engine; None: the key signs it in
    crew_tools: bool = True
    notice: str = ""  # what the session's notice says, "" for no notice
    stops: bool = False  # the chat start fails with the "could not read" error


CASES = {
    "a-builder-id": Case("builder_id", False, _connected, "BuilderId"),
    "b-amazon": Case("internal", False, _connected, "Internal"),
    "c-company-no-rules": Case("company", False, _connected, "Enterprise"),
    "d-company-registry-lists-crew": Case(
        "company", True, _connected_under_a_registry, "Enterprise"
    ),
    "e-api-key-registry-lists-crew": Case("api_key", True, _connected_under_a_registry, None),
    "f-company-registry-without-crew": Case(
        "company", True, _catalog_without_crew, "Enterprise", crew_tools=False, notice=_LISTED
    ),
    "g-amazon-mode-on-by-mistake": Case("internal", True, _connected, "Internal"),
    "h-company-settings-unread": Case(
        "company", False, _settings_unread, "Enterprise", crew_tools=False, stops=True
    ),
    "h-company-settings-unread-mode-on": Case(
        "company", True, _settings_unread, "Enterprise", crew_tools=False, notice=_UNREAD
    ),
}


async def _sign_in_label(case: Case, home) -> str | None:
    """What Crew answers the engine's credential callback with for *case*'s sign-in."""
    if case.sign_in == "api_key":
        assert bridge.api_key_sign_in_applies({"KIRO_API_KEY": "kas-api-key-under-test"})
        return None
    amazon = case.sign_in == "internal"
    token = KasToken(
        access_token="at",
        expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
        provider="BuilderId" if case.sign_in == "builder_id" else "Enterprise",
        identity="builder_id" if case.sign_in == "builder_id" else "identity_center",
        profile_arn=None if case.sign_in == "builder_id" else _ARN,
    )
    if case.sign_in != "builder_id":
        token.extra[START_URL_EXTRA_KEY] = (
            AMZN_START_URL if amazon else "https://example-corp.awsapps.com/start"
        )
    store = TokenStore(home)
    store.save(token)
    answer = await KasAuthProvider(store, allow_env_api_key=False).get_access_token_callback()
    return answer.get("provider")


@pytest.mark.asyncio
@pytest.mark.parametrize("name", list(CASES))
async def test_a_sign_in_and_registry_case(name, tmp_path, monkeypatch):
    case = CASES[name]
    home = tmp_path / "crew"
    home.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    monkeypatch.delenv("KIRO_API_KEY", raising=False)
    (home / "config.json").write_text(
        json.dumps(
            {
                "agent": {
                    "mcp_registry_mode": case.registry_mode,
                    "kas_api_key_sign_in": case.sign_in == "api_key",
                }
            }
        ),
        encoding="utf-8",
    )
    assert await _sign_in_label(case, home) == case.label

    # The spec as Crew's writer emits it, then the projection the session start runs.
    servers: dict = {}
    managed_mcp.emit_managed_servers(
        servers, gated_off=frozenset(), registry_mode=case.registry_mode
    )
    spec = {
        "name": "kirocrew",
        "description": "the crew agent",
        "prompt": "p",
        "tools": [f"@{server}" for server in servers],
        "mcpServers": servers,
    }
    withheld: kas_agents.WithheldOut = {}
    agent = kas_agents.to_client_custom_agent(
        "kirocrew", spec, "p", session_key="dashboard:chat-1", withheld_out=withheld
    )

    # The gateway binds the site only where the mode is declared.
    reg.set_listening(case.registry_mode)
    harness = KasHarness()
    monkeypatch.setattr(harness, "bundle_engine_version", "0.66.117", raising=False)
    marked = reg.harness_marks_pointers(harness)
    assert marked is case.registry_mode
    agents, array = kas_agents.hoist_servers_for_session(
        [agent], "kirocrew", [], session_token="tok", registry_pointers=marked
    )
    wire = harness.session_mcp_servers(array, agent_capabilities={})
    params = build_session_new_params(str(tmp_path), mcp_servers=wire, kas_custom_agents=agents)
    required = required_managed_servers(params, "kirocrew")
    assert "kirocrew-core" in required
    assert {e["name"] for e in wire} == set(required), "Crew's servers travel at session level"
    kinds = {((e.get("_meta") or {}).get("kiro") or {}).get("type") for e in wire}
    assert kinds == ({"registry"} if case.registry_mode else {None})
    # The site serves the engine only what a marked session recorded.
    pid = os.getpid()
    assert reg.register(pid, wire, str(tmp_path)) == (len(required) if case.registry_mode else 0)
    assert (reg.resolve(pid, "kirocrew-core") is not None) is case.registry_mode

    # What the engine answered for this case, read by the start's own wait.
    if not case.registry_mode:
        # Undeclared, the settle only delays the "could not read" verdict: expire it
        # at once. Declared, it is the real wait a start with nothing named takes.
        monkeypatch.setattr(session_handle_mcp, "GOVERNED_SETTLE_SECS", 0)
    handle = bare_session_handle(runtime=None)
    handle._session_id = _SID
    handle._mcp_report = McpSessionReport(folded_on_arrival=True)
    handle._mcp_report.begin_session([])
    handle._queue = asyncio.Queue()
    handle._apply_init_notification = lambda *_a, **_k: None  # type: ignore[method-assign]
    for frame in case.engine(required):
        handle._mcp_report.fold_frame(frame)
        handle._queue.put_nowait(frame)
    wait = handle.wait_mcp_ready(
        required,
        FALLBACK_TIMEOUT_SECS,
        injected=frozenset(required),
        governed=case.registry_mode,
    )
    if case.stops:
        with pytest.raises(KasGovernanceOffError, match=_UNREAD) as refused:
            await wait
        assert _UNREAD_CHECK in str(refused.value)
        return
    await wait
    report = handle._mcp_report
    assert (set(report._ready) == set(required)) is case.crew_tools
    assert (set(report._failed) == set(required)) is not case.crew_tools

    # The session's notice, as the dashboard reads it after the start.
    provider = AcpProvider.__new__(AcpProvider)
    provider._client = SimpleNamespace(  # type: ignore[assignment]
        kas_withheld_credentials_notice=withheld_credentials_notice(
            withheld, own_registry=not marked
        ),
        _runtime=SimpleNamespace(_harness=harness),
        mcp_session_report=lambda: report,
    )
    notice = provider.withheld_credentials_notice
    if not case.notice:
        assert notice == "", "a chat that has Crew's tools is told nothing about a registry"
    else:
        assert case.notice in notice
        assert all(f"• {server}" in notice for server in required)
        assert (_LISTED in notice) is (case.notice == _LISTED)
        assert (_UNREAD_CHECK in notice) is (case.notice == _UNREAD)
