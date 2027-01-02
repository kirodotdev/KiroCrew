"""Tool-call egress and the registry host scope judge every reading of a URL's host.

A deny naming a host or IP refuses each spelling a client could connect to
(percent-encoding, an ideographic full stop, a backslash, numeric IPv4 forms), on
the tool-call path and in ``registry_host_denied``. An allow list still admits the
plain host and an entry written with a root dot, and refuses a backslash placed
before an at-sign. Hostless URLs still yield no ``network.egress`` pair.
"""

from __future__ import annotations

import dataclasses
from unittest.mock import MagicMock

import pytest

from kiro_crew import extension_governance as eg
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.platform import bootstrap as bootstrap_mod
from kiro_crew.platform import context as ctx_mod
from kiro_crew.platform.bootstrap import build_default_context
from kiro_crew.platform.defaults import DefaultExternalAccessPolicy
from kiro_crew.platform.governance import parse_policy
from kiro_crew.platform.governance_parts.tool_calls import classify_tool_args

EGRESS = "network.egress"

DENY = {"mode": "deny", "deny": ["blocked.test", "10.0.0.5"]}
ALLOW = {"mode": "allow", "allow": ["ok.test", "dotted.test."]}

# Each spelling reaches blocked.test or 10.0.0.5 through at least one client.
DENIED_SPELLINGS = [
    "https://blocked.test/x",
    "https://blocked%2Etest/x",
    "https://%62locked.test/x",
    "https://blocked\u3002test/x",
    "https://blocked.test\\@ok.test/x",
    "https://blocked.test\\x",
    "http://167772165/",
    "http://0x0a000005/",
    "http://10.5/",
    "http://[::ffff:10.0.0.5]/",
    "http://10.0.0.5./",
    "http://0x0a000005./",
]


def _egress(rule: dict):
    return parse_policy({"version": 1, "boot": {}, EGRESS: rule}).get(EGRESS)


def _permitted(rule: dict, kind, params: dict) -> bool:
    ruleset = _egress(rule)
    pairs = classify_tool_args(kind, params)
    return all(ruleset.permits(item).permitted for scope, item in pairs if scope == EGRESS)


# -- the tool-call path ------------------------------------------------------


@pytest.mark.parametrize("url", DENIED_SPELLINGS)
def test_fetch_kind_refuses_every_spelling_of_a_denied_host(url):
    assert not _permitted(DENY, "fetch", {"url": url})


@pytest.mark.parametrize("url", DENIED_SPELLINGS)
def test_kindless_call_refuses_every_spelling_of_a_denied_host(url):
    assert not _permitted(DENY, None, {"url": url})


@pytest.mark.parametrize("url", DENIED_SPELLINGS)
def test_diff_routed_call_refuses_every_spelling_of_a_denied_host(url):
    params = {"url": url, "content": [{"type": "diff", "path": "/tmp/x", "newText": "x"}]}
    assert not _permitted(DENY, "edit", params)


def test_a_deny_still_admits_other_hosts():
    assert _permitted(DENY, "fetch", {"url": "https://ok.test/x"})
    assert _permitted(DENY, "fetch", {"url": "http://10.0.0.6/"})


def test_allow_admits_the_plain_host_and_a_root_dot_entry():
    assert _permitted(ALLOW, "fetch", {"url": "https://ok.test/x"})
    assert _permitted(ALLOW, "fetch", {"url": "https://user:pw@ok.test:8443/x?q=1"})
    assert _permitted(ALLOW, "fetch", {"url": "https://dotted.test./x"})
    assert _permitted(ALLOW, "fetch", {"url": "ok.test:8080"})


def test_allow_refuses_a_backslash_before_an_at_sign():
    assert not _permitted(ALLOW, "fetch", {"url": "https://blocked.test\\@ok.test/x"})


def test_allow_reads_a_root_dot_host_as_written_as_before():
    assert not _permitted(ALLOW, "fetch", {"url": "https://ok.test./x"})


def test_hostless_urls_yield_no_egress_pair():
    for url in ("file:///etc/hosts", "mailto:a@blocked.test", "s3://bucket/key"):
        assert classify_tool_args("fetch", {"url": url}) == ()


# -- the discovery registry key ----------------------------------------------


@pytest.fixture(scope="module")
def base_ctx():
    with pytest.MonkeyPatch.context() as patched:
        patched.setattr(bootstrap_mod, "load_security_policy", lambda: None)
        return build_default_context(KiroCrewConfig())


@pytest.fixture
def install(base_ctx, tmp_path, monkeypatch):
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    import kiro_crew.sel as sel_mod

    monkeypatch.setattr(sel_mod, "sel", lambda: MagicMock())

    def _install(rule: dict) -> None:
        ceiling = parse_policy({"version": 1, "boot": {}, eg.REGISTRY_HOSTS_SCOPE: rule})
        ctx = dataclasses.replace(
            base_ctx, governance=ceiling, external_access=DefaultExternalAccessPolicy()
        )
        monkeypatch.setattr(ctx_mod, "current_context", lambda: ctx)

    return _install


def test_registry_refuses_every_spelling_of_a_denied_host(install):
    install(DENY)
    for url in DENIED_SPELLINGS:
        assert eg.registry_host_denied("skill", url) is not None, url
    assert eg.registry_host_denied("skill", "https://ok.test/api") is None


def test_registry_allow_admits_the_plain_host_and_refuses_a_backslash_before_at(install):
    install(ALLOW)
    assert eg.registry_host_denied("mcp", "https://ok.test/api") is None
    assert eg.registry_host_denied("mcp", "https://dotted.test./api") is None
    assert eg.registry_host_denied("mcp", "https://blocked.test\\@ok.test/api") is not None


def test_each_reading_keeps_its_own_root_dot():
    rule = {"mode": "allow", "allow": ["first.test", "second.test."]}
    assert _permitted(rule, "fetch", {"url": "https://first.test\\@second.test./x"})
    rule = {"mode": "allow", "allow": ["docs.example%2e", "docs.example."]}
    assert _permitted(rule, "fetch", {"url": "https://docs.example%2E/x"})


def test_a_dotted_ip_deny_entry_refuses_a_dotted_numeric_spelling():
    rule = {"mode": "deny", "deny": ["10.0.0.5."]}
    assert not _permitted(rule, "fetch", {"url": "http://0x0a000005./"})
    assert not _permitted(rule, "fetch", {"url": "http://167772165./"})


def test_registry_readings_share_one_profile_snapshot(install, monkeypatch):
    from kiro_crew.platform import governance_profiles as gp

    install(DENY)
    calls = []
    real = gp.resolve_active_scope

    def _counted(*args, **kwargs):
        calls.append(args)
        return real(*args, **kwargs)

    monkeypatch.setattr(gp, "resolve_active_scope", _counted)
    assert eg.registry_host_denied("skill", "https://blocked%2Etest/api") is not None
    assert len(calls) == 1


def test_a_host_only_another_parser_reads_is_still_judged():
    # ``_url_host`` reads no host here; urllib3 and yarl read ``blocked.test``.
    assert not _permitted(DENY, "fetch", {"url": "https://blocked.test\\@/x"})
    assert not _permitted(DENY, None, {"url": "https://blocked.test\\@/x"})


def test_a_deny_entry_with_a_root_dot_refuses_the_plain_host():
    rule = {"mode": "deny", "deny": ["blocked.test.", "10.0.0.5."]}
    assert not _permitted(rule, "fetch", {"url": "https://blocked.test/x"})
    assert not _permitted(rule, "fetch", {"url": "http://10.0.0.5/"})
    assert _permitted(rule, "fetch", {"url": "https://ok.test/x"})


def test_an_uncompressed_ipv6_allow_entry_admits_its_own_address():
    rule = {"mode": "allow", "allow": ["2001:db8:0:0:0:0:0:1"]}
    assert _permitted(rule, "fetch", {"url": "http://[2001:db8:0:0:0:0:0:1]/"})
    assert _permitted(rule, "fetch", {"url": "http://[2001:db8::1]/"})
    assert not _permitted(rule, "fetch", {"url": "http://[2001:db8::2]/"})


def test_a_python_only_integer_spelling_stays_a_host_name():
    rule = {"mode": "allow", "allow": ["0b101"]}
    assert _permitted(rule, "fetch", {"url": "http://0b101/"})
    assert classify_tool_args("fetch", {"url": "http://0b101/"}) == ((EGRESS, "0b101"),)


def test_registry_judges_a_host_only_another_parser_reads(install):
    install(DENY)
    assert eg.registry_host_denied("skill", "https://blocked.test\\@/api") is not None
