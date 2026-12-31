"""``harnessSignInUnused``: an MCP Servers row whose sign-in the chat harness skips.

While ordinary chats run on a backend whose capability record does not honour
a remote MCP entry's OAuth and that is not KAS, a row that asked for OAuth and
whose sign-in Crew does not hold says those chats do not use it. The row's
Sign in runs on kiro-cli there, and the grant it reads as Signed in is
kiro-cli's (or the KAS vault's), neither of which such a chat reads. The value
names the backend, and ``crewSignIn`` says whether turning on Crew's own sign-in
would give those chats one that works (the backend is bridged, the bridge serves
the entry, and the build lets the preview be turned on).
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from dashboard_owner_helpers import as_owner

from kiro_crew import edition_locks
from kiro_crew.agent_sdk.backends import (
    ACP_BACKEND_CLAUDE,
    ACP_BACKEND_KAS,
    ACP_BACKEND_KIRO,
    ACP_BACKEND_OPENCODE,
    ACP_BACKENDS_CREW_OAUTH_BRIDGE,
    ACP_BACKENDS_REMOTE_MCP_OAUTH,
)
from kiro_crew.agent_sdk.capabilities import capabilities_for
from kiro_crew.config import KiroCrewConfig
from kiro_crew.dashboard.handlers import mcp_probe
from kiro_crew.mcp_discovery_server_info import MCP_REDACTED_HEADER_VALUE, McpServerInfo

_URL = "http://127.0.0.1:9/mcp"


def _row(name: str = "standin", **fields: Any) -> dict[str, Any]:
    """A probed row that met an OAuth challenge, as ``McpServerInfo.to_dict`` writes it."""
    return {"name": name, "url": _URL, "status": "needs_auth", "authChallenge": True, **fields}


def _on_backend(monkeypatch: pytest.MonkeyPatch, backend: str) -> None:
    fake = SimpleNamespace(agent=SimpleNamespace(acp_backend=backend))
    monkeypatch.setattr(KiroCrewConfig, "load", classmethod(lambda cls, *a, **kw: fake))


async def _served(
    monkeypatch: pytest.MonkeyPatch,
    rows: list[dict[str, Any]],
    servers: tuple[McpServerInfo, ...] = (),
) -> list[dict]:
    """*rows* as ``GET /api/mcp/probe`` serves them from the probe cache, beside *servers*."""
    from kiro_crew import mcp_discovery

    monkeypatch.setattr(mcp_probe, "_mcp_probe_cache", rows)
    # Never stale, so the handler arms no re-probe; no clock is read here.
    monkeypatch.setattr(mcp_probe, "_mcp_probe_ts", float("inf"))
    monkeypatch.setattr(mcp_discovery, "list_servers", lambda: list(servers))
    for name in (
        "_annotate_quarantine",
        "_annotate_owner_sign_in",
        "_annotate_unconfigured_connection",
        "_annotate_agent_drops",
    ):
        monkeypatch.setattr(mcp_probe, name, lambda *_args: None)

    async def _no_kas_note(rows: list[dict]) -> None:
        return None

    monkeypatch.setattr(mcp_probe, "_annotate_kas_chat_sign_in", _no_kas_note)
    app = web.Application()
    app.router.add_get("/api/mcp/probe", mcp_probe.api_mcp_probe_cached)
    client = TestClient(TestServer(as_owner(app)))
    await client.start_server()
    try:
        resp = await client.get("/api/mcp/probe")
        body = await resp.json()
    finally:
        await client.close()
    assert resp.status == 200, body
    return body


def _notes(body: list[dict]) -> dict[str, Any]:
    return {row["name"]: row.get("harnessSignInUnused") for row in body}


def test_the_backends_this_file_names_have_the_records_it_assumes() -> None:
    # The fixtures below lean on these records, never on a backend name.
    assert capabilities_for(ACP_BACKEND_CLAUDE).honors_remote_mcp_oauth is False
    assert ACP_BACKEND_CLAUDE in ACP_BACKENDS_CREW_OAUTH_BRIDGE
    assert capabilities_for(ACP_BACKEND_OPENCODE).honors_remote_mcp_oauth is False
    assert ACP_BACKEND_OPENCODE not in ACP_BACKENDS_CREW_OAUTH_BRIDGE
    assert ACP_BACKEND_KIRO in ACP_BACKENDS_REMOTE_MCP_OAUTH


@pytest.mark.asyncio
async def test_a_claude_chat_backend_marks_both_sign_in_states_with_the_crew_sign_in(
    monkeypatch,
):
    _on_backend(monkeypatch, ACP_BACKEND_CLAUDE)
    monkeypatch.setattr(edition_locks, "local_enable_locked", lambda control: False)
    body = await _served(
        monkeypatch,
        [_row("required", authGrantPresent=False), _row("signedIn", authGrantPresent=True)],
    )

    expected = {"backend": ACP_BACKEND_CLAUDE, "crewSignIn": True}
    assert _notes(body) == {"required": expected, "signedIn": expected}


@pytest.mark.asyncio
async def test_a_build_whose_previews_are_locked_gets_the_statement_alone(monkeypatch):
    _on_backend(monkeypatch, ACP_BACKEND_CLAUDE)
    monkeypatch.setattr(edition_locks, "local_enable_locked", lambda control: True)
    body = await _served(monkeypatch, [_row(authGrantPresent=True)])

    assert _notes(body) == {"standin": {"backend": ACP_BACKEND_CLAUDE, "crewSignIn": False}}


@pytest.mark.asyncio
async def test_a_backend_the_bridge_does_not_serve_gets_the_statement_alone(monkeypatch):
    _on_backend(monkeypatch, ACP_BACKEND_OPENCODE)
    monkeypatch.setattr(edition_locks, "local_enable_locked", lambda control: False)
    body = await _served(monkeypatch, [_row(authGrantPresent=True)])

    assert _notes(body) == {"standin": {"backend": ACP_BACKEND_OPENCODE, "crewSignIn": False}}


@pytest.mark.asyncio
async def test_with_the_crew_sign_in_on_a_bridged_row_signed_in_elsewhere_keeps_the_statement(
    monkeypatch,
):
    # A Sign in runs through Crew now, but a signed-in row read a grant these chats never use.
    fake = SimpleNamespace(
        agent=SimpleNamespace(acp_backend=ACP_BACKEND_CLAUDE),
        dashboard=SimpleNamespace(feature_previews={"crew_oauth": True}),
    )
    monkeypatch.setattr(KiroCrewConfig, "load", classmethod(lambda cls, *a, **kw: fake))
    monkeypatch.setattr(edition_locks, "local_enable_locked", lambda control: False)
    body = await _served(
        monkeypatch,
        [_row("required", authGrantPresent=False), _row("signedIn", authGrantPresent=True)],
    )

    assert _notes(body) == {
        "required": None,
        "signedIn": {"backend": ACP_BACKEND_CLAUDE, "crewSignIn": False},
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("preview_on", [False, True])
async def test_an_entry_the_bridge_never_serves_gets_the_statement_alone_whatever_the_crew_sign_in(
    monkeypatch, preview_on
):
    # The bridge serves neither legacy SSE nor an entry sending its own credential header.
    fake = SimpleNamespace(
        agent=SimpleNamespace(acp_backend=ACP_BACKEND_CLAUDE),
        dashboard=SimpleNamespace(feature_previews={"crew_oauth": preview_on}),
    )
    monkeypatch.setattr(KiroCrewConfig, "load", classmethod(lambda cls, *a, **kw: fake))
    monkeypatch.setattr(edition_locks, "local_enable_locked", lambda control: False)
    legacy = McpServerInfo(name="legacySse", url=_URL, declared_type="sse")
    own_header = {"Authorization": MCP_REDACTED_HEADER_VALUE}
    body = await _served(
        monkeypatch,
        [
            _row("legacySse", authGrantPresent=True),
            _row("ownHeader", headers=own_header, authGrantPresent=True),
            _row("streamable", authGrantPresent=False),
        ],
        (legacy,),
    )

    unserved = {"backend": ACP_BACKEND_CLAUDE, "crewSignIn": False}
    plain = None if preview_on else {"backend": ACP_BACKEND_CLAUDE, "crewSignIn": True}
    assert _notes(body) == {"legacySse": unserved, "ownHeader": unserved, "streamable": plain}


@pytest.mark.asyncio
async def test_an_owner_row_at_a_cards_url_gets_the_statement_alone_and_the_cards_own_row_does_not(
    monkeypatch,
):
    # The card claims its url under any other name, so the bridge never serves that row.
    from kiro_crew.connections import crew_oauth
    from kiro_crew.connections.owner_servers import is_signable_name
    from kiro_crew.connections.registry import get_all_registry_providers, get_provider

    _on_backend(monkeypatch, ACP_BACKEND_CLAUDE)
    monkeypatch.setattr(edition_locks, "local_enable_locked", lambda control: False)
    card_url = get_provider("atlassian")["mcp_url"]
    # A registry slug with no Crew sign-in, which no owner-added sign-in can carry either.
    unsignable = [
        slug
        for slug in sorted(str(p["slug"]) for p in get_all_registry_providers())
        if slug not in crew_oauth.SUPPORTED_SLUGS and not is_signable_name(slug, {"url": _URL})
    ]
    assert unsignable
    body = await _served(
        monkeypatch,
        [
            _row("jira", url=card_url, authGrantPresent=True),
            _row("atlassian", url=card_url, authGrantPresent=True),
            _row(unsignable[0], authGrantPresent=True),
        ],
    )

    assert _notes(body) == {
        "jira": {"backend": ACP_BACKEND_CLAUDE, "crewSignIn": False},
        "atlassian": {"backend": ACP_BACKEND_CLAUDE, "crewSignIn": True},
        unsignable[0]: {"backend": ACP_BACKEND_CLAUDE, "crewSignIn": False},
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("backend", [ACP_BACKEND_KIRO, ACP_BACKEND_KAS])
async def test_kiro_cli_and_kas_chat_backends_get_no_field(monkeypatch, backend):
    _on_backend(monkeypatch, backend)
    body = await _served(monkeypatch, [_row(authGrantPresent=True)])

    assert "harnessSignInUnused" not in body[0]


@pytest.mark.asyncio
async def test_a_crew_held_row_and_a_row_without_a_challenge_get_no_field(monkeypatch):
    _on_backend(monkeypatch, ACP_BACKEND_CLAUDE)
    held = _row("held", authCrewHeld=True, authGrantPresent=True)
    plain = {"name": "plain", "url": _URL, "status": "connected"}
    body = await _served(monkeypatch, [held, plain])

    assert _notes(body) == {"held": None, "plain": None}


@pytest.mark.asyncio
async def test_an_unreadable_config_makes_no_claim_and_clears_a_stale_value(monkeypatch):
    def _boom(cls, *a, **kw):
        raise OSError("unreadable")

    monkeypatch.setattr(KiroCrewConfig, "load", classmethod(_boom))
    stale = _row(harnessSignInUnused={"backend": ACP_BACKEND_CLAUDE, "crewSignIn": True})
    body = await _served(monkeypatch, [stale])

    assert "harnessSignInUnused" not in body[0]
