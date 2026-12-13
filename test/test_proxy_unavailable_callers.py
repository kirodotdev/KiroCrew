"""Existing caller contracts for a configured proxy they cannot use."""

from __future__ import annotations

from pathlib import Path

import aiohttp
import pytest

from kiro_crew import http_proxy
from kiro_crew.testing.wait import default_timeout

pytestmark = pytest.mark.asyncio


@pytest.fixture(params=[("socks5", 1080), ("ftp", 21)], ids=["socks-only", "ftp-only"])
def unsupported_proxy(monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest) -> str:
    scheme, port = request.param
    value = f"{scheme}://alice:secret@proxy.example:{port}"
    monkeypatch.setattr(
        http_proxy.urllib.request, "getproxies_environment", lambda: {"https": value}
    )
    monkeypatch.setattr(http_proxy.urllib.request, "proxy_bypass", lambda host: False)
    monkeypatch.setattr(http_proxy, "_os_reader", lambda: None)
    return value


async def test_proxy_unavailable_is_the_transport_type_existing_callers_catch(
    unsupported_proxy: str,
) -> None:
    with pytest.raises(http_proxy.ProxyUnavailable) as caught:
        http_proxy.resolve_proxy("https://service.example/v1")
    assert isinstance(caught.value, aiohttp.ClientError)
    assert "alice:secret" not in str(caught.value)


async def test_official_registry_keeps_provider_unavailable_contract(
    unsupported_proxy: str,
) -> None:
    from kiro_crew.mcp_providers import official
    from kiro_crew.mcp_providers.base import ProviderUnavailableError

    with pytest.raises(ProviderUnavailableError) as caught:
        await official._fetch_json("https://registry.example/servers")
    assert "alice:secret" not in str(caught.value)


async def test_desktop_download_keeps_desktop_update_error_contract(
    unsupported_proxy: str, tmp_path: Path
) -> None:
    from kiro_crew.platform import desktop_installer_update as desktop

    release = desktop.FeedRelease("1.0.0", "https://downloads.example/setup.exe", "", 1, "stable")
    with pytest.raises(desktop.DesktopUpdateError) as caught:
        await desktop._download(release, tmp_path / "out.part")
    assert "alice:secret" not in str(caught.value)


async def test_kiro_app_call_keeps_kiro_unreachable_contract(unsupported_proxy: str) -> None:
    from kiro_crew.apps import kiro_calls

    signed = kiro_calls.SignedCall(
        base_url="https://kiro.example", headers={"authorization": "secret-token"}
    )
    with pytest.raises(kiro_calls.KiroCallError) as caught:
        await kiro_calls._post("https://kiro.example/service/x", b"body", signed)
    assert (caught.value.status, caught.value.code) == (502, "kiro_unreachable")
    assert "alice:secret" not in str(caught.value)
    assert "secret-token" not in str(caught.value)


async def test_update_feed_keeps_its_aiohttp_transport_contract(unsupported_proxy: str) -> None:
    from kiro_crew.dashboard.handlers._update_feed import fetch_feed_bytes

    with pytest.raises(http_proxy.ProxyUnavailable):
        await fetch_feed_bytes(
            "https://updates.example/feed", timeout_secs=default_timeout(), max_bytes=10
        )


async def test_wakatime_verify_keeps_auth_error_contract(unsupported_proxy: str) -> None:
    from kiro_crew.wakatime.client import WakaTimeAuthError, WakaTimeClient

    client = WakaTimeClient(api_key="waka_test_key")
    try:
        with pytest.raises(WakaTimeAuthError):
            await client.verify()
    finally:
        await client.close()


async def test_wakatime_oauth_keeps_oauth_error_contract(unsupported_proxy: str) -> None:
    from kiro_crew.wakatime import oauth

    with pytest.raises(oauth.WakaTimeOAuthError) as caught:
        await oauth._post_token({"grant_type": "authorization_code"})
    assert caught.value.code == "unreachable"


async def test_teams_send_keeps_send_error_contract(unsupported_proxy: str) -> None:
    from kiro_crew.teams.client import TeamsClient, TeamsSendError

    client = TeamsClient(app_id="app", app_password="pw")
    try:
        with pytest.raises(TeamsSendError):
            await client.send_message("conversation", "hello", "https://teams.example")
    finally:
        await client.close()
