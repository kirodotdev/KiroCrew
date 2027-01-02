"""Shared explicit proxy selection, independent of host proxy settings."""

import contextlib
import logging
import subprocess
import sys
from types import ModuleType, SimpleNamespace
from unittest.mock import MagicMock

import pytest

from kiro_crew import http_proxy
from kiro_crew.discord import client as discord_client
from kiro_crew.webex import client as webex_client
from kiro_crew.wecom import client as wecom_client
from kiro_crew.weixin import client as weixin_client

_HTTPS_PROXY = "http://https-proxy.example:3128"
_HTTP_PROXY = "http://http-proxy.example:3128"


@pytest.mark.parametrize(
    ("proxies", "expected"),
    [
        ({"https": _HTTPS_PROXY, "http": _HTTP_PROXY}, _HTTPS_PROXY),
        ({"https": _HTTPS_PROXY}, _HTTPS_PROXY),
        ({"http": _HTTP_PROXY}, _HTTP_PROXY),
        ({"https": "", "http": _HTTP_PROXY}, _HTTP_PROXY),
        ({}, None),
    ],
)
@pytest.mark.parametrize("scheme", ["https", "http"])
def test_proxy_priority(monkeypatch, proxies, expected, scheme):
    monkeypatch.setattr(http_proxy.urllib.request, "getproxies_environment", lambda: proxies)
    monkeypatch.setattr(http_proxy, "_system_proxies", lambda: {})
    bypass = MagicMock(return_value=False)
    monkeypatch.setattr(http_proxy.urllib.request, "proxy_bypass", bypass)

    assert http_proxy.resolve_proxy(f"{scheme}://updates.example:8443/feed") == expected

    if expected:
        assert [c.args for c in bypass.call_args_list] == [
            ("updates.example",),
            ("updates.example:8443",),
        ]
    else:
        bypass.assert_not_called()


@pytest.mark.parametrize(
    ("no_proxy", "expected"),
    [
        ("updates.example", None),
        (".example", None),
        ("*", None),
        ("other.example", _HTTPS_PROXY),
        ("updates.example:443", None),
        ("updates.example:8443", _HTTPS_PROXY),
    ],
)
def test_environment_bypass(monkeypatch, no_proxy, expected):
    # Pin the readers to environment-only variants on every OS.
    for name in ("http_proxy", "https_proxy", "no_proxy", "all_proxy"):
        monkeypatch.delenv(name, raising=False)
        monkeypatch.delenv(name.upper(), raising=False)
    monkeypatch.setenv("HTTPS_PROXY", _HTTPS_PROXY)
    monkeypatch.setenv("NO_PROXY", no_proxy)
    monkeypatch.setattr(
        http_proxy.urllib.request, "getproxies", http_proxy.urllib.request.getproxies_environment
    )
    monkeypatch.setattr(
        http_proxy.urllib.request,
        "proxy_bypass",
        http_proxy.urllib.request.proxy_bypass_environment,
    )

    assert http_proxy.resolve_proxy("https://updates.example/feed") == expected


def _env_proxy(monkeypatch, no_proxy):
    for name in ("http_proxy", "https_proxy", "no_proxy", "all_proxy"):
        monkeypatch.delenv(name, raising=False)
        monkeypatch.delenv(name.upper(), raising=False)
    monkeypatch.setenv("NO_PROXY", no_proxy)


@pytest.mark.parametrize(
    ("no_proxy", "url", "expected"),
    [
        ("discord.com", "https://discord.com/api/v10/x", None),
        (".discord.gg", "wss://gateway.discord.gg/?v=10", None),
        ("*", "https://webexapis.com/v1/people/me", None),
        ("webexapis.com:443", "https://webexapis.com/v1/x", None),
        ("webexapis.com:8443", "https://webexapis.com/v1/x", _HTTPS_PROXY),
        ("example.org:80", "ws://example.org/ws", None),
        ("fd00::1", "https://[fd00::1:2]/api", _HTTPS_PROXY),
        ("fd00::1:2", "https://[fd00::1:2]/api", None),
        ("other.example", "https://discord.com/api", _HTTPS_PROXY),
        ("discord.com", "not a url", _HTTPS_PROXY),
        ("discord.com", "https://discord.com:bad/", _HTTPS_PROXY),
    ],
)
def test_proxy_for_url_honours_no_proxy(monkeypatch, no_proxy, url, expected):
    _env_proxy(monkeypatch, no_proxy)

    assert http_proxy.proxy_for_url(_HTTPS_PROXY, url) == expected


def test_proxy_for_url_without_proxy_is_direct(monkeypatch):
    _env_proxy(monkeypatch, "")

    assert http_proxy.proxy_for_url(None, "https://discord.com/api") is None
    assert http_proxy.proxy_for_url(_HTTPS_PROXY, "https://discord.com/api") == _HTTPS_PROXY


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://git.lan.example/x", None),
        ("http://localhost:9/", None),
        ("http://127.0.0.1:9/", None),
        ("http://intranet/x", None),
        ("http://169.254.10.20/meta", None),
        ("https://sub.corp.example/api", None),
        ("https://host.with.port:8443/x", None),
        ("https://host.with.port:9443/x", _HTTPS_PROXY),
        ("https://api.example.com/x", _HTTPS_PROXY),
    ],
)
def test_proxy_for_url_honours_os_bypass_when_no_env_proxy(monkeypatch, url, expected):
    _env_proxy(monkeypatch, "")
    rules = http_proxy.OsBypassRules(
        patterns=("*.lan.example", "127.*", "169.254/16", ".corp.example", "host.with.port:8443"),
        exclude_simple=True,
    )
    monkeypatch.setattr(http_proxy, "_system_proxies", lambda: {"https": _HTTPS_PROXY})
    monkeypatch.setattr(http_proxy, "_read_os_bypass_rules", lambda: rules)

    proxy = http_proxy.env_or_system_proxy()
    assert proxy == _HTTPS_PROXY

    # Hot path must never perform blocking OS bypass or DNS lookups.
    monkeypatch.setattr(
        http_proxy.urllib.request,
        "proxy_bypass",
        MagicMock(side_effect=AssertionError("proxy_bypass must not run on the hot path")),
    )
    monkeypatch.setattr(
        http_proxy,
        "_read_os_bypass_rules",
        MagicMock(side_effect=AssertionError("OS bypass must be read off-loop once")),
    )

    assert http_proxy.proxy_for_url(proxy, url) == expected


def test_proxy_for_url_combines_lone_no_proxy_with_os_bypass(monkeypatch):
    _env_proxy(monkeypatch, "git.lan.example")
    rules = http_proxy.OsBypassRules(patterns=("127.*",), exclude_simple=True)
    monkeypatch.setattr(http_proxy, "_system_proxies", lambda: {"https": _HTTPS_PROXY})
    monkeypatch.setattr(http_proxy, "_read_os_bypass_rules", lambda: rules)

    proxy = http_proxy.env_or_system_proxy()
    assert http_proxy.proxy_for_url(proxy, "https://git.lan.example/x") is None
    assert http_proxy.proxy_for_url(proxy, "http://intranet/x") is None
    assert http_proxy.proxy_for_url(proxy, "http://127.0.0.1:9/") is None
    assert http_proxy.proxy_for_url(proxy, "https://api.example.com/x") == _HTTPS_PROXY


def test_proxy_for_url_ignores_os_bypass_when_env_proxy_is_set(monkeypatch):
    _env_proxy(monkeypatch, "")
    monkeypatch.setenv("HTTPS_PROXY", _HTTPS_PROXY)
    read_rules = MagicMock(side_effect=AssertionError("OS bypass should not run for env proxy"))
    monkeypatch.setattr(http_proxy, "_read_os_bypass_rules", read_rules)

    proxy = http_proxy.env_or_system_proxy()
    assert http_proxy.proxy_for_url(proxy, "http://intranet/x") == _HTTPS_PROXY
    read_rules.assert_not_called()

    # Even if an OS-sourced proxy was captured before HTTPS_PROXY appeared, env proxy wins.
    os_proxy = http_proxy._SystemProxy(_HTTPS_PROXY, http_proxy.OsBypassRules(exclude_simple=True))
    assert http_proxy.proxy_for_url(os_proxy, "http://intranet/x") == _HTTPS_PROXY


def test_proxy_for_url_explicit_plain_string_proxy_does_not_inherit_os_bypass(monkeypatch):
    _env_proxy(monkeypatch, "")
    read_rules = MagicMock(side_effect=AssertionError("explicit proxy must not read OS bypass"))
    monkeypatch.setattr(http_proxy, "_read_os_bypass_rules", read_rules)

    assert http_proxy.proxy_for_url(_HTTPS_PROXY, "http://intranet/x") == _HTTPS_PROXY
    read_rules.assert_not_called()


def test_proxy_for_url_os_bypass_runs_before_unusable_proxy_validation(monkeypatch):
    _env_proxy(monkeypatch, "")
    rules = http_proxy.OsBypassRules(patterns=("intranet",))
    monkeypatch.setattr(
        http_proxy, "_system_proxies", lambda: {"https": "socks5://proxy.example:1080"}
    )
    monkeypatch.setattr(http_proxy, "_read_os_bypass_rules", lambda: rules)

    proxy = http_proxy.env_or_system_proxy()
    assert http_proxy.proxy_for_url(proxy, "http://intranet/x") is None
    with pytest.raises(http_proxy.ProxyUnavailable):
        http_proxy.proxy_for_url(proxy, "https://api.example.com/x")


def test_parse_windows_proxy_override_and_scheme_prefix():
    rules = http_proxy._parse_windows_proxy_override("<local>;*.lan.example;http://plain.internal")
    assert rules == http_proxy.OsBypassRules(
        patterns=("*.lan.example", "http://plain.internal"),
        exclude_simple=True,
    )
    assert http_proxy._matches_os_bypass("http://plain.internal/x", rules) is True
    assert http_proxy._matches_os_bypass("https://plain.internal/x", rules) is False
    assert http_proxy._matches_os_bypass("https://git.lan.example/x", rules) is True
    assert http_proxy._matches_os_bypass("http://intranet/x", rules) is True


@pytest.mark.skipif(sys.platform != "win32", reason="Windows ProxyOverride registry check")
def test_proxy_for_url_honours_windows_registry_proxy_override(monkeypatch):
    import socket
    import winreg

    _env_proxy(monkeypatch, "")
    settings = {
        "ProxyEnable": 1,
        "ProxyServer": "proxy.example:8080",
        "ProxyOverride": "<local>;*.lan.example;127.*",
    }

    class _FakeKey:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def Close(self):
            pass

    orig_open = winreg.OpenKey
    orig_query = winreg.QueryValueEx
    orig_close = winreg.CloseKey
    monkeypatch.setattr(
        winreg,
        "OpenKey",
        lambda hive, sub, *a, **k: (
            _FakeKey() if sub.endswith("Internet Settings") else orig_open(hive, sub, *a, **k)
        ),
    )
    monkeypatch.setattr(
        winreg,
        "QueryValueEx",
        lambda key, name: (
            (settings[name], 1) if isinstance(key, _FakeKey) else orig_query(key, name)
        ),
    )
    monkeypatch.setattr(
        winreg,
        "CloseKey",
        lambda key: None if isinstance(key, _FakeKey) else orig_close(key),
    )

    # Off-loop step captures both the OS proxy URL and ProxyOverride without DNS.
    monkeypatch.setattr(
        socket,
        "gethostbyname",
        MagicMock(side_effect=AssertionError("DNS gethostbyname must not run")),
    )
    monkeypatch.setattr(
        socket,
        "getfqdn",
        MagicMock(side_effect=AssertionError("DNS getfqdn must not run")),
    )
    proxy = http_proxy.env_or_system_proxy()
    assert proxy == "http://proxy.example:8080"

    # Hot-path proxy_for_url performs neither registry I/O nor DNS.
    monkeypatch.setattr(
        winreg,
        "OpenKey",
        MagicMock(side_effect=AssertionError("registry must not be read on proxy_for_url")),
    )
    for url, expected in [
        ("https://git.lan.example/x", None),
        ("http://localhost:9/", None),
        ("http://127.0.0.1:9/", None),
        ("http://intranet/x", None),
        ("https://api.example.com/x", "http://proxy.example:8080"),
    ]:
        assert http_proxy.proxy_for_url(proxy, url) == expected

    monkeypatch.setenv("NO_PROXY", "extra.example")
    assert http_proxy.proxy_for_url(proxy, "https://extra.example/x") is None
    assert http_proxy.proxy_for_url(proxy, "http://intranet/x") is None
    assert (
        http_proxy.proxy_for_url(proxy, "https://api.example.com/x") == "http://proxy.example:8080"
    )


def test_proxy_settings_are_read_per_call(monkeypatch):
    proxies = MagicMock(side_effect=[{"https": _HTTPS_PROXY}, {"http": _HTTP_PROXY}])
    bypass = MagicMock(side_effect=[False, False, True])
    monkeypatch.setattr(http_proxy.urllib.request, "getproxies_environment", proxies)
    monkeypatch.setattr(http_proxy.urllib.request, "proxy_bypass", bypass)

    assert http_proxy.resolve_proxy("https://updates.example/feed") == _HTTPS_PROXY
    assert http_proxy.resolve_proxy("https://updates.example/feed") is None
    assert proxies.call_count == 2
    assert bypass.call_count == 3


def _clear_proxy_env(monkeypatch):
    for name in http_proxy._PROXY_ENV_VARS:
        monkeypatch.delenv(name, raising=False)


@pytest.mark.parametrize("var", http_proxy._PROXY_ENV_VARS)
def test_env_or_system_proxy_prefers_the_environment(monkeypatch, var):
    _clear_proxy_env(monkeypatch)
    monkeypatch.setenv(var, _HTTP_PROXY)
    system = MagicMock(return_value={"https": _HTTPS_PROXY})
    monkeypatch.setattr(http_proxy, "_system_proxies", system)

    assert http_proxy.env_or_system_proxy() == _HTTP_PROXY
    system.assert_not_called()


@pytest.mark.skipif(
    sys.platform == "win32",
    reason="Windows environment names are case-insensitive, so both spellings are one variable",
)
@pytest.mark.parametrize(
    "client_module", [discord_client, webex_client, wecom_client, weixin_client]
)
def test_channel_startup_keeps_uppercase_before_lowercase(monkeypatch, client_module):
    _clear_proxy_env(monkeypatch)
    monkeypatch.setenv("HTTPS_PROXY", _HTTPS_PROXY)
    monkeypatch.setenv("https_proxy", _HTTP_PROXY)
    monkeypatch.setattr(
        http_proxy, "_system_proxies", MagicMock(side_effect=AssertionError("OS read"))
    )

    assert client_module._resolve_proxy() == _HTTPS_PROXY


@pytest.mark.parametrize(
    ("proxies", "expected"),
    [
        ({"https": _HTTPS_PROXY, "http": _HTTP_PROXY}, _HTTPS_PROXY),
        ({"http": _HTTP_PROXY}, _HTTP_PROXY),
        ({"https": "", "ftp": _HTTP_PROXY}, None),
        ({}, None),
    ],
)
def test_env_or_system_proxy_falls_back_to_os_settings(monkeypatch, proxies, expected):
    _clear_proxy_env(monkeypatch)
    monkeypatch.setenv("HTTPS_PROXY", "")
    monkeypatch.setattr(http_proxy, "_system_proxies", lambda: proxies)

    assert http_proxy.env_or_system_proxy() == expected


@pytest.mark.parametrize("reader", ["getproxies_registry", "getproxies_macosx_sysconf"])
def test_a_lone_no_proxy_does_not_hide_the_os_proxy(monkeypatch, reader):
    # ``getproxies()`` would return the environment's {"no": ...} and stop there.
    _clear_proxy_env(monkeypatch)
    monkeypatch.setenv("NO_PROXY", "internal.example")
    for name in ("getproxies_registry", "getproxies_macosx_sysconf"):
        monkeypatch.delattr(http_proxy.urllib.request, name, raising=False)
    monkeypatch.setattr(
        http_proxy.urllib.request, reader, lambda: {"https": _HTTPS_PROXY}, raising=False
    )

    assert http_proxy.env_or_system_proxy() == _HTTPS_PROXY


def test_no_os_proxy_reader_means_no_os_proxy(monkeypatch):
    for name in ("getproxies_registry", "getproxies_macosx_sysconf"):
        monkeypatch.delattr(http_proxy.urllib.request, name, raising=False)

    assert http_proxy._system_proxies() == {}


@pytest.mark.parametrize("client_module", [discord_client, wecom_client, webex_client])
def test_channel_clients_take_the_os_proxy(monkeypatch, client_module):
    _clear_proxy_env(monkeypatch)
    monkeypatch.setattr(http_proxy, "_system_proxies", lambda: {"https": _HTTPS_PROXY})

    assert client_module._resolve_proxy() == _HTTPS_PROXY


def _make_client(kind, proxy):
    if kind == "discord":
        return discord_client.DiscordClient(token="t", proxy=proxy)
    if kind == "webex":
        return webex_client.WebexClient(token="t", proxy=proxy)
    return wecom_client.WeComClient(
        wecom_bot_id="b", secret="s", ws_url="ws://127.0.0.1:1", proxy=proxy
    )


@pytest.mark.parametrize("kind", ["discord", "webex", "wecom"])
def test_resolved_direct_proxy_skips_a_second_os_read(monkeypatch, kind):
    _clear_proxy_env(monkeypatch)
    system = MagicMock(return_value={"https": _HTTPS_PROXY})
    monkeypatch.setattr(http_proxy, "_system_proxies", system)

    assert _make_client(kind, "")._proxy is None
    system.assert_not_called()
    assert _make_client(kind, None)._proxy == _HTTPS_PROXY


_PAC_URL = "http://pac.example/proxy.pac"


def _winreg_with_pac(monkeypatch, auto_config_url):
    """Install a ``winreg`` with *auto_config_url* (``None``: unset) and return its reads."""
    reads = []
    reg = ModuleType("winreg")
    reg.HKEY_CURRENT_USER = "HKCU"

    @contextlib.contextmanager
    def open_key(hive, sub_key):
        reads.append((hive, sub_key))
        yield sub_key

    def query_value_ex(_key, name):
        if auto_config_url is None:
            raise FileNotFoundError(name)
        return auto_config_url, 1

    reg.OpenKey = open_key
    reg.QueryValueEx = query_value_ex
    monkeypatch.setitem(sys.modules, "winreg", reg)
    return reads


@pytest.mark.parametrize(
    ("platform", "environment", "system", "auto_config_url", "warned", "route"),
    [
        ("win32", {}, {}, _PAC_URL, True, None),
        ("win32", {"NO_PROXY": "internal.example"}, {}, _PAC_URL, True, None),
        ("win32", {}, {"https": _HTTPS_PROXY}, _PAC_URL, False, _HTTPS_PROXY),
        ("win32", {"HTTPS_PROXY": _HTTP_PROXY}, {}, _PAC_URL, False, _HTTP_PROXY),
        ("win32", {}, {}, None, False, None),
        ("linux", {}, {}, _PAC_URL, False, None),
    ],
    ids=["pac-only", "pac-and-lone-no-proxy", "static-proxy", "env-proxy", "no-pac", "not-windows"],
)
def test_a_windows_setup_script_alone_logs_one_warning(
    monkeypatch, caplog, platform, environment, system, auto_config_url, warned, route
):
    for name, value in environment.items():
        monkeypatch.setenv(name, value)
    monkeypatch.delattr(http_proxy.urllib.request, "getproxies_macosx_sysconf", raising=False)
    monkeypatch.setattr(
        http_proxy.urllib.request, "getproxies_registry", lambda: dict(system), raising=False
    )
    monkeypatch.setattr(
        http_proxy.urllib.request,
        "proxy_bypass",
        http_proxy.urllib.request.proxy_bypass_environment,
    )
    monkeypatch.setattr(http_proxy, "sys", SimpleNamespace(platform=platform))
    reads = _winreg_with_pac(monkeypatch, auto_config_url)

    with caplog.at_level(logging.WARNING, logger=http_proxy.__name__):
        http_proxy.warn_pac_only_proxy()

    notices = [r.getMessage() for r in caplog.records if r.name == http_proxy.__name__]
    assert len(notices) == int(warned)
    assert all("HTTPS_PROXY" in notice for notice in notices)
    read_registry = platform == "win32" and route is None
    assert reads == ([("HKCU", http_proxy._INTERNET_SETTINGS_KEY)] if read_registry else [])
    assert http_proxy.resolve_proxy("https://updates.example/feed") == route


#: ``scutil --proxy`` on a Mac whose only proxy setting is a setup script.
_SCUTIL_PAC = f"""<dictionary> {{
  ExceptionsList : <array> {{
    0 : *.local
    1 : 169.254/16
  }}
  FTPPassive : 1
  ProxyAutoConfigEnable : 1
  ProxyAutoConfigURLString : {_PAC_URL}
  __SCOPED__ : <dictionary> {{
    en0 : <dictionary> {{
      ProxyAutoConfigEnable : 1
      ProxyAutoConfigURLString : {_PAC_URL}
    }}
  }}
}}
"""
#: The global setting off; ``en0``'s nested copy still on.
_SCUTIL_PAC_OFF = _SCUTIL_PAC.replace("ProxyAutoConfigEnable : 1", "ProxyAutoConfigEnable : 0", 1)
#: A setup script set for one interface only, none in the global settings.
_SCUTIL_ONE_INTERFACE_PAC = f"""<dictionary> {{
  FTPPassive : 1
  __SCOPED__ : <dictionary> {{
    en0 : <dictionary> {{
      ProxyAutoConfigEnable : 1
      ProxyAutoConfigURLString : {_PAC_URL}
    }}
  }}
}}
"""


@pytest.mark.parametrize(
    ("environment", "system", "dump", "warned", "route"),
    [
        ({}, {}, _SCUTIL_PAC, True, None),
        ({"NO_PROXY": "internal.example"}, {}, _SCUTIL_PAC, True, None),
        ({}, {"https": _HTTPS_PROXY}, _SCUTIL_PAC, False, _HTTPS_PROXY),
        ({"HTTPS_PROXY": _HTTP_PROXY}, {}, _SCUTIL_PAC, False, _HTTP_PROXY),
        ({}, {}, _SCUTIL_PAC_OFF, False, None),
        ({}, {}, _SCUTIL_ONE_INTERFACE_PAC, False, None),
    ],
    ids=[
        "pac-only",
        "pac-and-lone-no-proxy",
        "static-proxy",
        "env-proxy",
        "pac-off",
        "one-interface-pac",
    ],
)
def test_a_macos_setup_script_alone_logs_one_warning(
    monkeypatch, caplog, environment, system, dump, warned, route
):
    _clear_proxy_env(monkeypatch)
    for name, value in environment.items():
        monkeypatch.setenv(name, value)
    monkeypatch.delattr(http_proxy.urllib.request, "getproxies_registry", raising=False)
    monkeypatch.setattr(
        http_proxy.urllib.request, "getproxies_macosx_sysconf", lambda: dict(system), raising=False
    )
    monkeypatch.setattr(
        http_proxy.urllib.request,
        "proxy_bypass",
        http_proxy.urllib.request.proxy_bypass_environment,
    )
    monkeypatch.setattr(http_proxy, "sys", SimpleNamespace(platform="darwin"))
    runs = []

    def scutil(argv, **_kwargs):
        runs.append(argv)
        return subprocess.CompletedProcess(argv, 0, stdout=dump, stderr="")

    monkeypatch.setattr(subprocess, "run", scutil)

    with caplog.at_level(logging.WARNING, logger=http_proxy.__name__):
        http_proxy.warn_pac_only_proxy()

    notices = [r.getMessage() for r in caplog.records if r.name == http_proxy.__name__]
    assert len(notices) == int(warned)
    assert all(
        notice.startswith("macOS proxy:") and "HTTPS_PROXY" in notice and "NO_PROXY" in notice
        for notice in notices
    )
    assert runs == ([["/usr/sbin/scutil", "--proxy"]] if route is None else [])
    assert http_proxy.resolve_proxy("https://updates.example/feed") == route


@pytest.mark.parametrize(
    ("env", "expected"),
    [
        ({}, None),
        ({"NO_PROXY": "a.example"}, None),
        ({"HTTPS_PROXY": "socks5://p.example:1080"}, None),
        ({"HTTPS_PROXY": "http://up:1", "https_proxy": "http://low:1"}, "http://low:1"),
        ({"HTTPS_PROXY": "http://up:1", "https_proxy": ""}, None),
        ({"HTTP_PROXY": "http://plain:1"}, "http://plain:1"),
    ],
)
def test_child_proxy_reads_the_childs_environment(monkeypatch, env, expected):
    monkeypatch.setenv("HTTPS_PROXY", "http://gateway-only:1")
    monkeypatch.setattr(http_proxy, "_system_proxies", dict)
    chosen = http_proxy.child_proxy(env)
    assert (chosen and chosen[0]) == expected


def test_child_proxy_takes_the_os_bypass_list_only_with_the_os_proxy(monkeypatch):
    monkeypatch.setattr(http_proxy, "_system_proxies", lambda: {"https": "http://os-proxy:1"})
    monkeypatch.setattr(
        http_proxy,
        "_read_os_bypass_rules",
        lambda: http_proxy.OsBypassRules(patterns=("*.corp.example",), exclude_simple=True),
    )

    def direct(env, host):
        chosen = http_proxy.child_proxy(env)
        assert chosen is not None
        return any(http_proxy._rule_matches(rule, host, 443, "https") for rule in chosen[1])

    assert direct({}, "wiki.corp.example")
    assert direct({}, "intranet")
    assert not direct({}, "corp.example")
    assert direct({"NO_PROXY": "extra.example"}, "a.extra.example")
    assert not direct({"HTTPS_PROXY": "http://env:1"}, "wiki.corp.example")


@pytest.mark.parametrize(
    ("no_proxy", "host", "port"),
    [
        ("a.example", "a.example", 443),
        ("a.example", "x.a.example", 443),
        (".a.example", "a.example", 443),
        ("a.example", "ba.example", 443),
        ("a.example", "aXexample", 443),
        ("a.example:8443", "a.example", 443),
        ("a.example:443", "a.example", 443),
        ("*", "any.example", 443),
        ("10.0.0.5", "10.0.0.5", 443),
        ("10.0.0.0/8", "10.0.0.5", 443),
        ("fd00::1", "fd00::1", 443),
        ("a.example:\u00b2", "a.example", 443),
    ],
)
def test_child_proxy_reads_no_proxy_as_resolve_proxy_does(monkeypatch, no_proxy, host, port):
    _env_proxy(monkeypatch, no_proxy)
    monkeypatch.setenv("HTTPS_PROXY", _HTTPS_PROXY)
    request = http_proxy.urllib.request
    monkeypatch.setattr(request, "getproxies", request.getproxies_environment)
    monkeypatch.setattr(request, "proxy_bypass", request.proxy_bypass_environment)
    chosen = http_proxy.child_proxy({"HTTPS_PROXY": _HTTPS_PROXY, "NO_PROXY": no_proxy})
    assert chosen is not None
    named = any(http_proxy._rule_matches(rule, host, port, "https") for rule in chosen[1])
    url_host = f"[{host}]" if ":" in host else host
    assert named == (http_proxy.resolve_proxy(f"https://{url_host}:{port}/") is None)


@pytest.mark.parametrize(
    ("platform", "pattern", "host", "expected"),
    [
        ("win32", "cdn[12]*.example.org", "cdn2-a.example.org", True),
        ("win32", "cdn[12]*.example.org", "cdn3-a.example.org", False),
        ("win32", "cdn[!12]*.example.org", "cdn3-a.example.org", True),
        ("darwin", "cdn[12].example.org", "cdn2.example.org", True),
        ("win32", "a?c.example", "abc.example", True),
        ("win32", "a.c*", "abc.example", False),
        ("win32", "[z-a]*", "z.example", False),
        ("darwin", "17.253", "17.253.4.5", True),
        ("darwin", "17.253", "17.254.4.5", False),
        ("darwin", "10", "10.9.8.7", True),
        ("win32", "17.253", "17.253.4.5", False),
    ],
)
def test_an_os_bypass_pattern_keeps_its_platforms_meaning(
    monkeypatch, platform, pattern, host, expected
):
    monkeypatch.setattr(http_proxy.sys, "platform", platform)
    assert http_proxy._match_bypass_pattern(host, 443, "https", pattern) is expected
