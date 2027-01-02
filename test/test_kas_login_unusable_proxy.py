"""A proxy the HTTP clients cannot use is named to the person signing in.

Kiro Crew speaks HTTP and HTTPS proxies only. No request leaves: the
proxy is refused before a connection opens.
"""

from __future__ import annotations

import json

import aiohttp
import pytest
from test_kas_login_unreachable_host import (  # noqa: F401 - fixtures
    _START,
    _company_sign_in,
    _no_proxy,
    _Request,
    owner,
)

from kiro_crew import http_proxy
from kiro_crew.auth.login import control_plane
from kiro_crew.auth.service import KasLoginService
from kiro_crew.auth.store import TokenStore
from kiro_crew.dashboard.handlers import kas_login as handlers

_SOCKS = "socks5://proxy.example:1080"


def _socks_only(monkeypatch) -> None:
    monkeypatch.setenv("HTTPS_PROXY", "socks5://alice:secret@proxy.example:1080")


def _assert_names_the_proxy(resp) -> None:
    body = json.loads(resp.text)
    assert resp.status == 502
    assert (body["code"], body["proxy"]) == ("proxy_unsupported", _SOCKS)
    assert _SOCKS in body["error"]
    assert "alice" not in resp.text and "secret" not in resp.text


@pytest.mark.parametrize("provider", ["builder_id", "idc", "google", "github"])
@pytest.mark.usefixtures("owner")
@pytest.mark.asyncio
async def test_starting_a_sign_in_behind_a_socks_only_proxy_names_it(
    tmp_path, monkeypatch, provider
):
    _socks_only(monkeypatch)
    async with aiohttp.ClientSession() as session:
        service = KasLoginService(TokenStore(tmp_path), session=session)
        body = {"provider": provider, "start_url": _START}
        resp = await handlers.api_kas_login_begin_device(_Request(service, body))
    _assert_names_the_proxy(resp)


@pytest.mark.usefixtures("owner")
@pytest.mark.parametrize("proxy", ["alice:secret@proxy.example:1080", "socks5://a/b@proxy.example"])
@pytest.mark.asyncio
async def test_a_proxy_whose_address_cannot_be_read_is_answered_with_none(
    tmp_path, monkeypatch, proxy
):
    # The card then says what to set and names no proxy (KasLoginGate.test.tsx).
    monkeypatch.setenv("HTTPS_PROXY", proxy)
    async with aiohttp.ClientSession() as session:
        service = KasLoginService(TokenStore(tmp_path), session=session)
        body = {"provider": "builder_id"}
        resp = await handlers.api_kas_login_begin_device(_Request(service, body))
    answer = json.loads(resp.text)
    assert (resp.status, answer["code"], answer["proxy"]) == (502, "proxy_unsupported", "")
    assert proxy not in resp.text


@pytest.mark.usefixtures("owner")
@pytest.mark.asyncio
async def test_a_socks_only_proxy_met_at_the_profile_lookup_is_named(tmp_path, monkeypatch):
    _socks_only(monkeypatch)
    async with _company_sign_in(tmp_path, monkeypatch, ["up", "up"]) as (service, login_id, h, _):
        monkeypatch.setattr(
            control_plane, "control_plane_urls", lambda region: ["https://a.example/"]
        )
        resp = await handlers.api_kas_login_poll(_Request(service, {"login_id": login_id}))
        assert h.asked == []
    _assert_names_the_proxy(resp)


@pytest.mark.asyncio
async def test_a_host_on_the_proxy_bypass_list_still_signs_in(tmp_path, monkeypatch):
    _socks_only(monkeypatch)
    monkeypatch.setenv("NO_PROXY", "localhost")
    async with _company_sign_in(tmp_path, monkeypatch, ["dns", "up"]) as (service, login_id, _, _u):
        assert (await service.poll_device(login_id))["status"] == "authorized"


def test_an_os_socks_setting_reported_as_http_is_named_socks(monkeypatch):
    # macOS hands every proxy over as http://, the SOCKS one included.
    monkeypatch.setattr(
        http_proxy, "_system_proxies", lambda: {"socks": "http://proxy.example:1080"}
    )
    monkeypatch.setattr(http_proxy.urllib.request, "proxy_bypass", lambda host: False)
    with pytest.raises(http_proxy.ProxyUnavailable) as caught:
        http_proxy.resolve_proxy("https://service.example/")
    assert caught.value.proxy == "socks://proxy.example:1080"
    assert "socks://proxy.example:1080" in str(caught.value)
