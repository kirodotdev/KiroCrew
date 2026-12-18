"""Structured failures for surfaces whose proxy lookup precedes their request."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

pytestmark = pytest.mark.asyncio


@pytest.fixture
def socks_only(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HTTPS_PROXY", "socks5://proxy.example:1080")


async def test_bitbucket_proxy_refusal_is_a_source_provider_error(
    monkeypatch: pytest.MonkeyPatch, socks_only: None
) -> None:
    from kiro_crew.dashboard.source_providers import bitbucket_server as mod
    from kiro_crew.dashboard.source_providers.contract import SourceProviderError

    client = object.__new__(mod._Client)
    client.ref = SimpleNamespace(host="bitbucket.example")
    client.session = object()
    client.has_token = True
    monkeypatch.setattr(mod, "_require_listed", lambda host: None)
    with pytest.raises(SourceProviderError, match="ProxyUnavailable"):
        await client.get("https://bitbucket.example/rest/api", cap=100)


async def test_gerrit_proxy_refusal_is_a_source_provider_error(
    monkeypatch: pytest.MonkeyPatch, socks_only: None
) -> None:
    from kiro_crew.dashboard.source_providers import gerrit as mod
    from kiro_crew.dashboard.source_providers.contract import SourceProviderError

    client = object.__new__(mod._Client)
    client.ref = SimpleNamespace(host="gerrit.example")
    client.session = object()
    client.has_credential = True
    client.secret_name = "GERRIT_HTTP_CREDENTIAL"
    client.change_visible = True
    monkeypatch.setattr(mod, "_require_listed", lambda host: None)
    with pytest.raises(SourceProviderError, match="ProxyUnavailable"):
        await client.get("https://gerrit.example/a/changes/1", cap=100)


async def test_jira_proxy_refusal_is_a_source_provider_error(socks_only: None) -> None:
    from kiro_crew.dashboard.source_providers import jira
    from kiro_crew.dashboard.source_providers.contract import SourceProviderError

    with pytest.raises(SourceProviderError, match="ProxyUnavailable"):
        await jira._jira_get_json(
            "https://jira.example/rest/api/2/issue/X-1",
            {},
            host="jira.example",
            subject="this issue",
            not_found="not found",
            what="issue",
        )


async def test_tailscale_proxy_refusal_keeps_unavailable_code(socks_only: None) -> None:
    from kiro_crew.shared_crew.tailscale_api import (
        CODE_UNAVAILABLE,
        TailscaleApi,
        TailscaleApiError,
    )

    api = TailscaleApi("test-tailscale-token")
    with pytest.raises(TailscaleApiError) as caught:
        await api._call("GET", "/tailnet/example")
    assert caught.value.code == CODE_UNAVAILABLE


async def test_sprites_websocket_proxy_refusal_is_a_sprites_error(socks_only: None) -> None:
    from kiro_crew.sprites_session.client import SpritesClient, SpritesError

    client = SpritesClient("token")
    with pytest.raises(SpritesError, match="ProxyUnavailable"):
        await client._ws("/v1/sprites/example/exec", [])
