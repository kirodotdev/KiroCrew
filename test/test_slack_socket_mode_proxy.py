"""Slack Socket Mode picks its proxy explicitly (``slack/socket_mode_proxy.py``).

websockets 15 prefers a SOCKS proxy for ``wss://`` and needs ``python-socks``
to speak it. On macOS the system proxy settings usually carry HTTP, HTTPS and
SOCKS together, so without an explicit choice the Socket Mode connect failed
with ``ImportError`` although the HTTPS proxy would have worked.

The proxy map (``_proxies``), ``urllib.request.proxy_bypass`` and the
python-socks probe are replaced at the module seams, so no test depends on the
host's proxy settings, its environment, or whether python-socks happens to be
installed.
"""

from __future__ import annotations

import os
import urllib.request
from unittest.mock import AsyncMock, MagicMock

import pytest
import websockets

import kiro_crew.slack.socket_mode_proxy as smp
from kiro_crew import http_proxy
from kiro_crew.slack.events import WSSocketModeClient
from kiro_crew.slack.socket_mode_proxy import SocksProxyUnavailable, select_socket_mode_proxy

WSS = "wss://wss-primary.slack.com/link/?ticket=t&app_id=a"

# What macOS reports with SOCKS, HTTP and HTTPS enabled in System Settings.
MACOS_ALL_THREE = {
    "http": "http://127.0.0.1:7890",
    "https": "http://127.0.0.1:7890",
    "socks": "http://127.0.0.1:7890",
}


@pytest.fixture
def proxies(monkeypatch):
    """Install the proxy map Socket Mode picks from and an empty bypass list; return the dict.

    ``getproxies`` is the map the module read before ``_proxies``; both are set
    so these tests also run against that version.
    """
    table: dict[str, str] = {}
    monkeypatch.setattr(urllib.request, "getproxies", lambda: dict(table))
    monkeypatch.setattr(smp, "_proxies", lambda env: dict(table), raising=False)
    monkeypatch.setattr(http_proxy, "_os_bypass", lambda: None, raising=False)
    monkeypatch.setattr(urllib.request, "proxy_bypass", lambda host: False)
    return table


@pytest.fixture
def no_python_socks(monkeypatch):
    monkeypatch.setattr(smp, "_socks_supported", lambda: False)


class TestSelectSocketModeProxy:
    def test_macos_socks_falls_back_to_https_proxy_without_python_socks(
        self, proxies, no_python_socks
    ):
        proxies.update(MACOS_ALL_THREE)
        assert select_socket_mode_proxy(WSS) == "http://127.0.0.1:7890"

    def test_socks_is_kept_when_python_socks_is_installed(self, proxies, monkeypatch):
        proxies.update(MACOS_ALL_THREE)
        monkeypatch.setattr(smp, "_socks_supported", lambda: True)
        assert select_socket_mode_proxy(WSS) == "socks5h://127.0.0.1:7890"

    def test_socks_only_raises_an_actionable_error(self, proxies, no_python_socks):
        proxies["socks"] = "http://127.0.0.1:7890"
        with pytest.raises(SocksProxyUnavailable) as caught:
            select_socket_mode_proxy(WSS)
        reason = caught.value.status_reason
        assert "python-socks" in reason and "*.slack.com*" in reason
        assert len(reason) <= 120  # the settings badge's cap

    def test_env_socks_https_proxy_falls_back_to_http_proxy(self, proxies, no_python_socks):
        # The env-var form: HTTPS_PROXY=socks5h://..., HTTP_PROXY=http://...
        proxies.update({"https": "socks5h://127.0.0.1:1080", "http": "http://127.0.0.1:3128"})
        assert select_socket_mode_proxy(WSS) == "http://127.0.0.1:3128"

    def test_env_socks_https_proxy_alone_raises(self, proxies, no_python_socks):
        proxies["https"] = "socks5h://127.0.0.1:1080"
        with pytest.raises(SocksProxyUnavailable):
            select_socket_mode_proxy(WSS)

    def test_plain_https_proxy_is_used_as_is(self, proxies, no_python_socks):
        proxies["https"] = "http://proxy.example:3128"
        assert select_socket_mode_proxy(WSS) == "http://proxy.example:3128"

    def test_no_proxy_connects_directly(self, proxies, no_python_socks):
        assert select_socket_mode_proxy(WSS) is None

    def test_an_http_only_setting_serves_the_websocket_like_the_web_api(
        self, proxies, no_python_socks
    ):
        # A Windows per-scheme setting that names only ``http=host:port``.
        proxies["http"] = "http://proxy.example:3128"
        assert select_socket_mode_proxy(WSS) == "http://proxy.example:3128"

    @pytest.mark.parametrize(
        "entry",
        [
            "socks5h://127.0.0.1:1080",
            "ftp://proxy.example:21",
            "user:pw@proxy.example:3128",
            "http://user@proxy.example:3128",
            "http://proxy.example:3128/x",
            "http://proxy.example:3128/?q=1",
        ],
    )
    def test_an_http_entry_either_client_refuses_still_connects_directly(
        self, proxies, no_python_socks, monkeypatch, entry
    ):
        # The environment form, so a schemeless value is read as the HTTP clients read it.
        monkeypatch.setenv("HTTP_PROXY", entry)
        proxies["http"] = entry
        assert select_socket_mode_proxy(WSS) is None

    def test_an_upper_case_http_scheme_still_routes(self, proxies, no_python_socks):
        proxies["http"] = "HTTP://proxy.example:3128"
        assert select_socket_mode_proxy(WSS) == "HTTP://proxy.example:3128"

    def test_a_schemeless_http_entry_gets_the_http_scheme(
        self, proxies, no_python_socks, monkeypatch
    ):
        monkeypatch.setenv("HTTP_PROXY", "proxy.example:3128")
        proxies["http"] = "proxy.example:3128"
        assert select_socket_mode_proxy(WSS) == "http://proxy.example:3128"

    def test_host_only_bypass_pattern_connects_directly(
        self, proxies, no_python_socks, monkeypatch
    ):
        # macOS matches exception patterns against the whole string, so
        # ``*.slack.com`` matches the bare host but not ``host:443``.
        proxies.update(MACOS_ALL_THREE)
        monkeypatch.setattr(
            urllib.request, "proxy_bypass", lambda host: host == "wss-primary.slack.com"
        )
        assert select_socket_mode_proxy(WSS) is None


OS_PROXY = "http://proxy.example.com:8080"


@pytest.fixture
def lone_no_proxy(monkeypatch):
    """Only ``NO_PROXY`` in the environment; install an OS proxy map and return it."""
    os_map: dict[str, str] = {}
    for name in [name for name in os.environ if name.lower().endswith("_proxy")]:
        monkeypatch.delenv(name)
    monkeypatch.setenv("NO_PROXY", "localhost,127.0.0.1")
    monkeypatch.setattr(http_proxy, "_system_proxies", lambda: dict(os_map))
    monkeypatch.setattr(urllib.request, "proxy_bypass", urllib.request.proxy_bypass_environment)
    monkeypatch.setattr(http_proxy, "_os_bypass", lambda: None, raising=False)
    return os_map


class TestALoneNoProxy:
    """``NO_PROXY`` alone lists bypass hosts; the OS settings still name the route."""

    def test_every_resolver_takes_the_os_proxy(self, lone_no_proxy, no_python_socks):
        lone_no_proxy.update({"http": OS_PROXY, "https": OS_PROXY})
        answers = {
            http_proxy.env_or_system_proxy(),
            http_proxy.resolve_proxy("https://slack.com/api/apps.connections.open"),
            select_socket_mode_proxy(WSS),
        }
        assert answers == {OS_PROXY}

    def test_an_os_http_only_setting_takes_one_route_for_both_legs(
        self, lone_no_proxy, no_python_socks
    ):
        lone_no_proxy["http"] = OS_PROXY
        answers = {
            http_proxy.resolve_proxy("https://slack.com/api/apps.connections.open"),
            select_socket_mode_proxy(WSS),
        }
        assert answers == {OS_PROXY}

    def test_os_socks_falls_back_to_the_os_https_proxy(self, lone_no_proxy, no_python_socks):
        lone_no_proxy.update(MACOS_ALL_THREE)
        assert select_socket_mode_proxy(WSS) == "http://127.0.0.1:7890"

    @pytest.mark.parametrize(
        ("variable", "value"),
        [
            ("WSS_PROXY", "http://wss-proxy.example:3128"),
            ("SOCKS_PROXY", "socks5h://s.example:1080"),
        ],
    )
    def test_an_environment_websockets_proxy_still_names_the_route(
        self, lone_no_proxy, monkeypatch, variable, value
    ):
        lone_no_proxy["https"] = OS_PROXY
        monkeypatch.setenv(variable, value)
        monkeypatch.setattr(smp, "_socks_supported", lambda: True)
        assert select_socket_mode_proxy(WSS) == value


class TestConnectPassesTheChosenProxy:
    """The gateway's Socket Mode client (``events.WSSocketModeClient``)."""

    @pytest.mark.asyncio
    async def test_macos_socks_settings_connect_through_https_proxy(
        self, proxies, no_python_socks, monkeypatch
    ):
        proxies.update(MACOS_ALL_THREE)
        session = MagicMock()
        session.close = AsyncMock()
        fake_connect = AsyncMock(return_value=session)
        monkeypatch.setattr(websockets, "connect", fake_connect)

        client = WSSocketModeClient(app_token="xapp-test")
        client.wss_uri = WSS
        monkeypatch.setattr(client, "monitor_current_session", AsyncMock())
        monkeypatch.setattr(client, "receive_messages", AsyncMock())
        try:
            await client.connect()
        finally:
            await client.close()

        fake_connect.assert_awaited_once()
        kwargs = fake_connect.await_args.kwargs
        assert kwargs["uri"] == WSS
        assert kwargs["proxy"] == "http://127.0.0.1:7890"
        assert client.current_session is session
