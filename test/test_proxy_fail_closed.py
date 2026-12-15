"""Fail-closed contracts for explicit outbound HTTP proxy selection."""

from __future__ import annotations

import logging
import os

import pytest

from kiro_crew import http_proxy

_TARGET = "https://service.example/v1"
_HTTP = "http://http-proxy.example:3128"


def _maps(monkeypatch: pytest.MonkeyPatch, *, env: dict[str, str], os_map: dict[str, str]) -> None:
    """Install deterministic environment and OS proxy maps with no bypass."""
    monkeypatch.setattr(http_proxy.urllib.request, "getproxies_environment", lambda: dict(env))
    monkeypatch.setattr(
        http_proxy.urllib.request,
        "getproxies",
        lambda: dict(env) if any(k in env for k in ("https", "http", "all")) else dict(os_map),
    )
    monkeypatch.setattr(http_proxy, "_system_proxies", lambda: dict(os_map))
    monkeypatch.setattr(http_proxy.urllib.request, "proxy_bypass", lambda host: False)


def _assert_refused(call, *, redacted: str, secret: str) -> None:
    with pytest.raises(Exception) as caught:
        call()
    assert type(caught.value).__name__ == "ProxyUnavailable"
    assert redacted in str(caught.value)
    assert secret not in str(caught.value)
    assert secret not in repr(caught.value)


@pytest.mark.parametrize(
    ("scheme", "port"),
    [("socks5", 1080), ("ftp", 21)],
)
def test_an_unsupported_environment_proxy_fails_closed_and_redacts_credentials(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, scheme: str, port: int
) -> None:
    proxy = f"{scheme}://alice:secret@proxy.example:{port}"
    _maps(monkeypatch, env={"https": proxy}, os_map={})
    _assert_refused(
        lambda: http_proxy.resolve_proxy(_TARGET),
        redacted=f"{scheme}://proxy.example:{port}",
        secret="alice:secret",
    )
    assert "alice:secret" not in caplog.text


@pytest.mark.parametrize(
    ("scheme", "port"),
    [("socks5", 1080), ("ftp", 21)],
)
def test_an_unsupported_os_proxy_fails_closed(
    monkeypatch: pytest.MonkeyPatch, scheme: str, port: int
) -> None:
    proxy = f"{scheme}://proxy.example:{port}"
    _maps(monkeypatch, env={}, os_map={"https": proxy})
    _assert_refused(lambda: http_proxy.resolve_proxy(_TARGET), redacted=proxy, secret="not-present")


@pytest.mark.parametrize("unsupported", ["socks5://s:1080", "ftp://f:21"])
def test_a_later_http_proxy_wins_over_an_unsupported_entry(
    monkeypatch: pytest.MonkeyPatch, unsupported: str
) -> None:
    _maps(monkeypatch, env={}, os_map={"https": unsupported, "http": _HTTP})
    assert http_proxy.resolve_proxy(_TARGET) == _HTTP


def test_no_proxy_still_connects_direct(monkeypatch: pytest.MonkeyPatch) -> None:
    _maps(monkeypatch, env={}, os_map={})
    assert http_proxy.resolve_proxy(_TARGET) is None


@pytest.mark.parametrize(
    "proxy", ["http:///proxy.example:3128", "https://:8443", "proxy.example:bad"]
)
def test_a_proxy_with_no_host_or_a_bad_port_fails_closed(
    monkeypatch: pytest.MonkeyPatch, proxy: str
) -> None:
    # A caller that cannot parse the value would otherwise leave its client direct.
    _maps(monkeypatch, env={"https": proxy}, os_map={})
    _assert_refused(
        lambda: http_proxy.resolve_proxy(_TARGET),
        redacted="<unparseable proxy>",
        secret="not-present",
    )


def test_nothing_configured_reads_the_settings_once_as_on_main(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # main: one getproxies() read and no bypass read; this sits on the event loop.
    reads: list[str] = []
    _maps(monkeypatch, env={}, os_map={})
    monkeypatch.setattr(http_proxy, "_system_proxies", lambda: reads.append("proxy") or {})
    monkeypatch.setattr(
        http_proxy.urllib.request, "proxy_bypass", lambda host: reads.append(host) or False
    )
    assert http_proxy.resolve_proxy(_TARGET) is None
    assert reads == ["proxy"]


@pytest.mark.parametrize("key", ["https", "http", "all"])
def test_a_schemeless_proxy_with_userinfo_fails_closed(
    monkeypatch: pytest.MonkeyPatch, key: str
) -> None:
    # aiohttp's InvalidURL would repeat the whole value, password included.
    _maps(monkeypatch, env={key: "alice:secret@proxy.example:3128"}, os_map={})
    _assert_refused(
        lambda: http_proxy.resolve_proxy(_TARGET),
        redacted="<unparseable proxy>",
        secret="alice:secret",
    )


def test_a_channel_schemeless_proxy_with_userinfo_fails_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(http_proxy.urllib.request, "proxy_bypass_environment", lambda h: False)
    _assert_refused(
        lambda: http_proxy.proxy_for_url("alice:secret@proxy.example:3128", _TARGET),
        redacted="<unparseable proxy>",
        secret="alice:secret",
    )


def test_schemeless_proxy_gets_an_http_scheme_only_for_aiohttp(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _maps(monkeypatch, env={"all": "proxy.example:3128"}, os_map={})
    monkeypatch.setattr(http_proxy.urllib.request, "proxy_bypass_environment", lambda h: False)
    assert http_proxy.resolve_proxy(_TARGET) == "http://proxy.example:3128"
    assert http_proxy.proxy_for_url("proxy.example:3128", _TARGET) == "http://proxy.example:3128"
    assert http_proxy.resolve_proxy(_TARGET, for_aiohttp=False) == "proxy.example:3128"


def test_a_lone_no_proxy_takes_the_os_route_and_keeps_both_bypass_lists(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # NO_PROXY lists bypass hosts and names no route; the route, and so the OS
    # bypass list too, comes from the OS settings.
    _maps(monkeypatch, env={"no": "internal.example"}, os_map={"https": _HTTP})
    monkeypatch.setattr(
        http_proxy.urllib.request, "proxy_bypass", lambda host: host.startswith("internal.")
    )
    monkeypatch.setattr(
        http_proxy, "_os_bypass", lambda: lambda host: host.startswith("intranet."), raising=False
    )
    assert http_proxy.resolve_proxy(_TARGET) == _HTTP
    assert http_proxy.resolve_proxy("https://internal.example/v1") is None
    assert http_proxy.resolve_proxy("https://intranet.example/v1") is None


def test_another_proxy_variable_beside_no_proxy_keeps_the_environment_route(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Only a lone NO_PROXY changes: a SOCKS_PROXY the HTTP clients cannot use
    # still names the environment's route, which is direct for them, as before.
    _maps(
        monkeypatch,
        env={"no": "internal.example", "socks": "socks5://socks.example:1080"},
        os_map={"https": _HTTP},
    )
    assert http_proxy.resolve_proxy(_TARGET) is None


def test_an_explicit_bypass_still_connects_direct(monkeypatch: pytest.MonkeyPatch) -> None:
    _maps(monkeypatch, env={"https": _HTTP}, os_map={})
    monkeypatch.setattr(http_proxy.urllib.request, "proxy_bypass", lambda host: True)
    assert http_proxy.resolve_proxy(_TARGET) is None


def test_no_proxy_bypasses_an_unusable_environment_proxy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ALL_PROXY", "socks5://proxy.example:1080")
    monkeypatch.setenv("NO_PROXY", "service.example")
    monkeypatch.setattr(http_proxy, "_os_reader", lambda: None)
    assert http_proxy.resolve_proxy(_TARGET) is None


def test_a_socks_only_os_setting_fails_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    # Windows and macOS report a SOCKS-only setting under the "socks" key alone.
    proxy = "socks://proxy.example:1080"
    _maps(monkeypatch, env={}, os_map={"socks": proxy})
    _assert_refused(lambda: http_proxy.resolve_proxy(_TARGET), redacted=proxy, secret="not-present")


def test_os_bypass_runs_before_an_unusable_os_proxy(monkeypatch: pytest.MonkeyPatch) -> None:
    _maps(monkeypatch, env={}, os_map={"socks": "socks://proxy.example:1080"})
    monkeypatch.setattr(http_proxy, "_os_reader", lambda: dict)
    monkeypatch.setattr(
        http_proxy.urllib.request, "proxy_bypass", lambda host: host == "service.example"
    )
    assert http_proxy.resolve_proxy(_TARGET) is None


def test_channel_destination_bypass_runs_before_proxy_validation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    proxy = "socks5://proxy.example:1080"
    monkeypatch.setenv("NO_PROXY", "service.example")
    assert http_proxy.proxy_for_url(proxy, _TARGET) is None
    with pytest.raises(http_proxy.ProxyUnavailable):
        http_proxy.proxy_for_url(proxy, "https://other.example/v1")


@pytest.mark.parametrize(
    "proxy",
    [
        "socks5://alice:1234#x@proxy.example:1080",
        "socks5://alice:secret?x@proxy.example:1080",
        "socks5://alice:secret/x@proxy.example:1080",
    ],
    ids=["fragment-in-userinfo", "query-in-userinfo", "slash-in-userinfo"],
)
def test_ambiguous_userinfo_redacts_the_whole_proxy(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, proxy: str
) -> None:
    _maps(monkeypatch, env={"https": proxy}, os_map={})
    with pytest.raises(http_proxy.ProxyUnavailable) as caught:
        http_proxy.resolve_proxy(_TARGET)
    assert "<unparseable proxy>" in str(caught.value)
    assert "<unparseable proxy>" in repr(caught.value)
    for fragment in ("alice", "1234", "secret", "proxy.example", "1080"):
        assert fragment not in str(caught.value)
        assert fragment not in repr(caught.value)
    logging.getLogger("test.proxy").error("proxy failed: %s", caught.value)
    assert "<unparseable proxy>" in caplog.text
    assert proxy not in caplog.text
    assert "alice" not in caplog.text
    assert "proxy.example" not in caplog.text


def test_proxy_tests_do_not_inherit_cgi_mode() -> None:
    assert "REQUEST_METHOD" not in os.environ
