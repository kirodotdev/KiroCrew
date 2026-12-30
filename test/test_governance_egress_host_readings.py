"""A host deny refuses the host with or without its trailing root dot.

``example.test.`` is the fully qualified spelling of ``example.test``: a fetch to
either reaches the same server, so a deny naming one refuses both. Allow lists
read the host as written, as before.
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


def _egress(rule: dict):
    return parse_policy({"version": 1, "boot": {}, EGRESS: rule}).get(EGRESS)


def _fetch_permitted(rule: dict, url: str) -> bool:
    """Whether every egress pair a fetch of *url* yields is permitted by *rule*."""
    ruleset = _egress(rule)
    pairs = classify_tool_args("fetch", {"url": url})
    return all(ruleset.permits(item).permitted for scope, item in pairs if scope == EGRESS)


DENY = {"mode": "deny", "deny": ["example.test"]}
ALLOW = {"mode": "allow", "allow": ["ok.test", "dotted.test."]}


# -- bad cases ---------------------------------------------------------------


def test_trailing_dot_fetch_is_refused_by_a_host_deny():
    assert not _fetch_permitted(DENY, "https://example.test./x")
    assert not _fetch_permitted(DENY, "https://EXAMPLE.test../x")


def test_trailing_dot_fetch_is_refused_by_a_glob_host_deny():
    assert not _fetch_permitted(
        {"mode": "deny", "deny": ["*.example.test"]}, "https://a.example.test./"
    )


# -- legit uses --------------------------------------------------------------


def test_plain_fetch_to_a_deny_listed_host_is_refused_and_others_pass():
    assert not _fetch_permitted(DENY, "https://example.test/x")
    assert _fetch_permitted(DENY, "https://other.test./x")


def test_plain_https_url_to_an_allowed_host_is_permitted():
    assert _fetch_permitted(ALLOW, "https://ok.test/x")


def test_url_with_port_and_userinfo_to_an_allowed_host_is_permitted():
    assert _fetch_permitted(ALLOW, "https://user:pw@ok.test:8443/x?q=1")


def test_allow_entry_written_with_a_trailing_dot_still_admits_that_spelling():
    assert _fetch_permitted(ALLOW, "https://dotted.test./x")


def test_file_and_mailto_urls_yield_no_egress_pair():
    assert classify_tool_args("fetch", {"url": "file:///etc/hosts"}) == ()
    assert classify_tool_args("fetch", {"url": "mailto:a@example.test"}) == ()


def test_s3_and_file_urls_under_an_allow_list_behave_as_before():
    # Neither names a network host, so no egress pair is judged.
    assert classify_tool_args("fetch", {"url": "s3://bucket/key"}) == ()
    assert _fetch_permitted(ALLOW, "s3://bucket/key")
    assert _fetch_permitted(ALLOW, "file:///x")


def test_scheme_less_host_and_port_is_recovered_and_matched():
    assert classify_tool_args("fetch", {"url": "example.com:8080"}) == ((EGRESS, "example.com"),)
    assert not _fetch_permitted({"mode": "deny", "deny": ["example.com"]}, "example.com:8080")
    assert _fetch_permitted({"mode": "allow", "allow": ["example.com"]}, "example.com:8080")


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


def test_registry_deny_refuses_a_trailing_dot_base(install):
    install({"mode": "deny", "deny": ["example.test"]})
    assert eg.registry_host_denied("skill", "https://example.test./api") is not None


def test_registry_base_on_an_allowed_host_passes(install):
    install({"mode": "allow", "allow": ["skills.sh"]})
    assert eg.registry_host_denied("skill", "https://skills.sh/api") is None
    install({"mode": "deny", "deny": ["example.test"]})
    assert eg.registry_host_denied("skill", "https://skills.sh./api") is None
