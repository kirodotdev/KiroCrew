"""The Slack Web API client takes the system proxy when the environment names none.

``slack_sdk`` reads ``HTTPS_PROXY`` and ``HTTP_PROXY`` itself and nothing else. On a
Windows or macOS host whose only route is in the system settings, a client built
with no ``proxy`` connects directly while Socket Mode uses that route, so the
channel's two legs disagree. Every client here is the real ``slack_sdk`` one, read
back by its ``proxy``.
"""

from __future__ import annotations

import ast
import logging
import threading
import urllib.request
from pathlib import Path
from typing import Any, Callable

import pytest

import kiro_crew
from kiro_crew import cli_setup, http_proxy
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.dashboard import slack_code_settings
from kiro_crew.dashboard.handlers import messaging
from kiro_crew.slack import reconnect, web_api
from kiro_crew.slack.web_api import RelayRoute, async_web_client, sync_web_client

_OS = "http://os-proxy.invalid:8080"
_ENV = "http://env-proxy.invalid:3128"
_FACTORIES = pytest.mark.parametrize("build", [async_web_client, sync_web_client])


@pytest.fixture(autouse=True)
def _socket_mode(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    _floor_monkeypatch.setattr(web_api, "_route", None)
    # The environment's bypass list only, whatever this host's own settings say.
    _floor_monkeypatch.setattr(
        urllib.request, "proxy_bypass", urllib.request.proxy_bypass_environment
    )
    _floor_monkeypatch.setattr(http_proxy, "_os_bypass", lambda: None)


def _os(monkeypatch: pytest.MonkeyPatch, proxies: dict[str, str]) -> None:
    monkeypatch.setattr(http_proxy, "_system_proxies", lambda: dict(proxies))


def _os_unread(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(http_proxy, "_system_proxies", lambda: pytest.fail("read the OS settings"))


@_FACTORIES
def test_the_os_proxy_is_used_when_no_variable_is_set(monkeypatch, build: Callable[..., Any]):
    _os(monkeypatch, {"https": _OS})
    assert build("xoxb-t").proxy == _OS


@_FACTORIES
def test_a_lone_no_proxy_leaves_the_route_to_the_os(monkeypatch, build: Callable[..., Any]):
    monkeypatch.setenv("NO_PROXY", "other.example")
    _os(monkeypatch, {"https": _OS})
    assert build("xoxb-t").proxy == _OS


@_FACTORIES
def test_nothing_set_connects_directly(monkeypatch, build: Callable[..., Any]):
    _os(monkeypatch, {})
    assert build("xoxb-t").proxy is None


@_FACTORIES
@pytest.mark.parametrize(
    ("name", "used"),
    [
        ("HTTPS_PROXY", _ENV),
        ("https_proxy", _ENV),
        ("HTTP_PROXY", _ENV),
        # slack_sdk reads neither; any proxy variable still keeps the OS route out.
        ("ALL_PROXY", None),
        ("WSS_PROXY", None),
    ],
)
def test_a_proxy_variable_wins_and_the_os_is_not_read(
    monkeypatch, build: Callable[..., Any], name: str, used: str | None
):
    monkeypatch.setenv(name, _ENV)
    _os_unread(monkeypatch)
    assert build("xoxb-t").proxy == used


@_FACTORIES
def test_a_proxy_the_caller_passes_wins(monkeypatch, build: Callable[..., Any]):
    _os_unread(monkeypatch)
    assert build("xoxb-t", proxy="http://mine.invalid:1").proxy == "http://mine.invalid:1"


@_FACTORIES
def test_a_no_proxy_host_stays_direct(monkeypatch, build: Callable[..., Any]):
    monkeypatch.setenv("NO_PROXY", "slack.com")
    _os(monkeypatch, {"https": _OS})
    assert build("xoxb-t").proxy is None


@_FACTORIES
def test_a_host_on_the_os_bypass_list_stays_direct(monkeypatch, build: Callable[..., Any]):
    _os(monkeypatch, {"https": _OS})
    monkeypatch.setattr(urllib.request, "proxy_bypass", lambda host: host == "slack.com")
    assert build("xoxb-t").proxy is None


@_FACTORIES
def test_a_socks_entry_does_not_hide_the_http_proxy(monkeypatch, build: Callable[..., Any]):
    # What Windows reports for ``http=...;socks=...``: HTTPS is filled from SOCKS.
    _os(
        monkeypatch, {"http": _OS, "https": "socks4://s.invalid:1080", "socks": "socks://s.invalid"}
    )
    assert build("xoxb-t").proxy == _OS


@_FACTORIES
@pytest.mark.parametrize(
    "os_map",
    [
        {"https": "socks4://user:secret@s.invalid:1080", "socks": "socks://s.invalid:1080"},
        {"socks": "socks://user:secret@s.invalid:1080"},
    ],
    ids=["windows", "macos"],
)
def test_a_socks_only_os_proxy_is_handed_over_not_connected_around(
    monkeypatch, caplog, build: Callable[..., Any], os_map: dict[str, str]
):
    # slack_sdk cannot speak SOCKS: its call fails at that proxy, never direct.
    _os(monkeypatch, os_map)
    with caplog.at_level(logging.WARNING, logger=web_api.__name__):
        proxy = build("xoxb-t").proxy
    assert proxy == next(iter(os_map.values()))
    assert "s.invalid:1080" in caplog.text and "secret" not in caplog.text


@_FACTORIES
def test_relay_mode_reads_no_os_proxy(monkeypatch, build: Callable[..., Any]):
    # The relay connection reads the proxy variables only, and so does its answer door.
    web_api.use_relay(
        RelayRoute(
            api_url=lambda: "https://slack.relay.invalid/api/",
            host_token=lambda: "host-token",
            gate_channel=lambda: "C0GATE",
        )
    )
    _os_unread(monkeypatch)
    assert build("").proxy is None


def _os_off_loop_only(monkeypatch: pytest.MonkeyPatch, proxies: dict[str, str]) -> list[int]:
    """The OS settings answer *proxies*, and fail a read made on the calling thread."""
    loop_thread = threading.get_ident()
    reads: list[int] = []

    def read() -> dict[str, str]:
        reads.append(threading.get_ident())
        assert reads[-1] != loop_thread, "read the OS proxy settings on the event loop"
        return dict(proxies)

    monkeypatch.setattr(http_proxy, "_system_proxies", read)
    return reads


@pytest.mark.asyncio
@pytest.mark.parametrize(("os_map", "expected"), [({"https": _OS}, _OS), ({}, None)])
async def test_a_caller_on_the_loop_reads_the_settings_once_in_a_worker_thread(
    monkeypatch, os_map: dict[str, str], expected: str | None
):
    reads = _os_off_loop_only(monkeypatch, os_map)
    proxy = await web_api.system_proxy_off_loop()
    # ``""`` is "nothing to add": the factory does not read the settings again.
    assert proxy == (expected or "")
    assert async_web_client("xoxb-t", proxy=proxy).proxy == expected
    assert len(reads) == 1


@pytest.mark.asyncio
async def test_relay_mode_answers_the_loop_without_reading_the_settings(monkeypatch):
    web_api.use_relay(
        RelayRoute(
            api_url=lambda: "https://slack.relay.invalid/api/",
            host_token=lambda: "host-token",
            gate_channel=lambda: "C0GATE",
        )
    )
    _os_unread(monkeypatch)
    assert await web_api.system_proxy_off_loop() == ""


@pytest.mark.asyncio
async def test_the_workspace_probe_reads_the_settings_off_the_loop(monkeypatch, recorder):
    reads = _os_off_loop_only(monkeypatch, {"https": _OS})
    assert await reconnect.probe_workspace("xoxb-t") == "T0TEAM"
    assert [built.get("proxy") for built in recorder.built] == [_OS]
    assert len(reads) == 1


def test_every_client_built_outside_the_factories_is_handed_its_proxy():
    """A client built with no ``proxy`` reads the OS settings where it is built, which
    blocks the event loop when that is a coroutine. Every caller under ``src`` passes
    one; the factories and the setup wizard, which run off the loop, are the readers."""
    root = Path(kiro_crew.__file__).parent
    builders = {"async_web_client", "RealSlackClient"}
    missing: list[str] = []
    for path in sorted(root.rglob("*.py")):
        text = path.read_text(encoding="utf-8")
        if path.name == "web_api.py" or not any(name in text for name in builders):
            continue
        for node in ast.walk(ast.parse(text)):
            if not isinstance(node, ast.Call):
                continue
            name = getattr(node.func, "id", None) or getattr(node.func, "attr", None)
            if name in builders and not any(kw.arg == "proxy" for kw in node.keywords):
                missing.append(f"{path.relative_to(root)}:{node.lineno}")
    assert missing == []


class _Recorder:
    """A ``slack_sdk`` client stand-in that keeps the arguments it was built with."""

    built: list[dict[str, Any]] = []

    def __init__(self, **kwargs: Any) -> None:
        self.built.append(kwargs)

    async def auth_test(self) -> dict[str, Any]:
        return {"ok": True, "team_id": "T0TEAM"}

    def apps_connections_open(self, app_token: str) -> dict[str, Any]:
        return {"ok": True}

    def users_info(self, user: str) -> dict[str, Any]:
        return {"user": {"real_name": "Owner"}}


@pytest.fixture()
def recorder(monkeypatch: pytest.MonkeyPatch) -> type[_Recorder]:
    from slack_sdk.web import async_client

    monkeypatch.setattr(_Recorder, "built", [])
    monkeypatch.setattr(async_client, "AsyncWebClient", _Recorder)
    monkeypatch.setattr(cli_setup, "WebClient", _Recorder)
    return _Recorder


@pytest.mark.asyncio
@pytest.mark.parametrize(("os_map", "expected"), [({"https": _OS}, _OS), ({}, None)])
async def test_the_dashboard_token_check_uses_the_channels_proxy(
    monkeypatch, recorder, os_map: dict[str, str], expected: str | None
):
    _os(monkeypatch, os_map)
    assert await messaging._validate_slack_token("SLACK_BOT_TOKEN", "xoxb-t") is None
    assert [built.get("proxy") for built in recorder.built] == [expected]


@pytest.mark.parametrize(("os_map", "expected"), [({"https": _OS}, _OS), ({}, None)])
def test_the_setup_wizard_checks_use_the_channels_proxy(
    monkeypatch, recorder, os_map: dict[str, str], expected: str | None
):
    _os(monkeypatch, os_map)
    assert cli_setup._verify_slack_secret(cli_setup.CRED_SLACK_APP_TOKEN, "xapp-t")[0] is True
    assert cli_setup._verify_slack_owner_id("xoxb-t", "U03T18B4Y23")[0] is True
    assert [built.get("proxy") for built in recorder.built] == [expected] * 2


@pytest.mark.asyncio
async def test_the_code_channel_install_probe_uses_the_channels_proxy(monkeypatch, recorder):
    _os(monkeypatch, {"https": _OS})
    monkeypatch.setattr(slack_code_settings, "_status_cache", {})
    probe = slack_code_settings.scope_probe

    async def _status(client: Any, needed: Any, **kwargs: Any) -> Any:
        return probe.ManifestStatus(probe.STATUS_NOT_CONFIGURED)

    monkeypatch.setattr(probe, "probe_manifest_status", _status)
    await slack_code_settings.manifest_status(KiroCrewConfig(), "xoxb-t")
    assert [built.get("proxy") for built in recorder.built] == [_OS]
