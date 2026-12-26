"""`kirocrew doctor` names the address a valid, permitted ``KIROCREW_BIND`` binds.

The gateway resolves its bind through ``urls.bind_address_for``. The doctor's ``bind:``
row answers the same question without the audit row and the log lines of a real bind,
so these tests hold the two to one answer in every state either reads.
"""

from __future__ import annotations

import dataclasses
import logging
from types import SimpleNamespace

import pytest

from kiro_crew.dashboard import urls
from kiro_crew.dashboard.headless import bind_address
from kiro_crew.doctor_checks import services
from kiro_crew.platform import governance_profiles
from kiro_crew.platform.governance import compose_tier_ladder, parse_policy
from kiro_crew.platform.governance_parts.tiers import TIER_CENTRAL

LOOPBACK_ROW = "  bind:        127.0.0.1 (local-only, SSH tunnel for remote)"
OVERRIDE_ROW = "  bind:        0.0.0.0 (set by KIROCREW_BIND; --headless binds 127.0.0.1)"
AUTH_ROW = "  auth:        token required — loopback is not exempt (CLI/MCP use the local secret)"

#: What ``KIROCREW_BIND`` may hold: unset, blank, the two wildcards and a long spelling
#: of one, padded text, loopback in both families, an interface address, a zoned
#: link-local address, and text that is no IP address.
BINDS = (
    None,
    "",
    "  ",
    "0.0.0.0",
    " 0.0.0.0 ",
    "::",
    "0:0:0:0:0:0:0:0",
    "::1",
    "127.0.0.1",
    "127.0.0.2",
    "10.0.0.5",
    "fe80::1%eth0",
    "localhost",
    "example.com",
    "0.0.0.0/0",
)

#: (edition, policy document): no policy, a policy silent on the key, one that names
#: the wildcards, one that names another address.
POLICIES = (
    ("oss", None),
    ("oss", {}),
    ("oss", {"bind_address": {"mode": "allow", "allow": ["0.0.0.0", "::"]}}),
    ("oss", {"bind_address": {"mode": "allow", "allow": ["10.0.0.5"]}}),
    ("lts", None),
    ("lts", {}),
    ("lts", {"bind_address": {"mode": "allow", "allow": ["0.0.0.0", "::"]}}),
)


@pytest.fixture
def audit_rows(monkeypatch):
    """Every governance decision written to the security event log, as it is asked."""
    import kiro_crew.sel as sel_mod

    rows: list[dict] = []
    fake = SimpleNamespace(log_governance_decision=lambda **kw: rows.append(kw))
    monkeypatch.setattr(sel_mod, "sel", lambda: fake)
    return rows


def _install(monkeypatch, edition: str, doc: dict | None) -> None:
    """Run as *edition* under a context whose ceiling is *doc* (``None``: no policy)."""
    from kiro_crew.platform import context as pc

    ceiling = None
    if doc is not None:
        parsed = parse_policy({"version": 1, "boot": {}, **doc})
        ceiling = compose_tier_ladder(dataclasses.replace(parsed, tier=TIER_CENTRAL))
    ctx = SimpleNamespace(governance=ceiling)
    monkeypatch.setattr("kiro_crew.edition.EDITION", edition)
    monkeypatch.setattr(pc, "current_context", lambda: ctx)
    monkeypatch.setattr(pc, "installed_context", lambda: ctx)
    monkeypatch.setattr(governance_profiles, "resolve_active_scope", lambda *a, **k: None)


def _set_bind(monkeypatch, value: str | None) -> None:
    if value is None:
        monkeypatch.delenv("KIROCREW_BIND", raising=False)
    else:
        monkeypatch.setenv("KIROCREW_BIND", value)


def _doctor(capsys, **composed: bool) -> tuple[list[str], list[str], services.DashboardBinding]:
    """The Configuration section's bind and auth rows, its issues and what it returns.

    With no keyword the caller holds a composed platform, as the doctor does after a
    boot that worked; ``platform_composed=False`` and ``say_nothing=True`` are the two
    ways a caller does not.
    """
    kwargs = {} if composed.get("say_nothing") else {"platform_composed": True, **composed}
    cfg = SimpleNamespace(
        agent=SimpleNamespace(provider="kiro", model="auto", approval_mode="auto"),
        dashboard=SimpleNamespace(url="http://localhost:8080"),
        load_credentials=lambda: {},
    )
    issues: list[str] = []
    capsys.readouterr()
    binding = services._doctor_configuration(cfg, issues, **kwargs)
    rows = [
        line
        for line in capsys.readouterr().out.splitlines()
        if line.startswith(("  bind:", "  auth:"))
    ]
    return rows, issues, binding


def test_the_row_names_a_permitted_override(monkeypatch, capsys, audit_rows):
    _install(monkeypatch, "oss", None)
    _set_bind(monkeypatch, "0.0.0.0")

    rows, issues, binding = _doctor(capsys)

    assert rows == [OVERRIDE_ROW, AUTH_ROW]
    # The official container image sets the wildcard on purpose: no issue, and the
    # later sections still read a local-only dashboard.
    assert issues == []
    assert binding.local is True


@pytest.mark.parametrize("bind", BINDS)
@pytest.mark.parametrize(("edition", "doc"), POLICIES)
def test_the_row_names_the_address_the_gateway_binds(
    monkeypatch, capsys, audit_rows, edition, doc, bind
):
    _install(monkeypatch, edition, doc)
    _set_bind(monkeypatch, bind)

    rows, issues, _binding = _doctor(capsys)
    assert audit_rows == []
    bound = urls.bind_address_for(local_only=True)

    assert rows[0].split()[1] == bound
    if bound == "127.0.0.1":
        assert rows == [LOOPBACK_ROW, AUTH_ROW]
    assert issues == []


def test_a_governance_error_keeps_the_loopback_row(monkeypatch, capsys, audit_rows):
    def _boom(*a, **k):
        raise RuntimeError("unreadable")

    _install(monkeypatch, "oss", {"bind_address": {"mode": "allow", "allow": ["0.0.0.0"]}})
    monkeypatch.setattr("kiro_crew.platform.governance.resolve", _boom)
    _set_bind(monkeypatch, "0.0.0.0")

    rows, issues, _binding = _doctor(capsys)

    assert rows == [LOOPBACK_ROW, AUTH_ROW]
    assert issues == []
    assert urls.bind_address_for(local_only=True) == "127.0.0.1"


@pytest.mark.parametrize(
    ("edition", "doc", "outcome"),
    [("oss", {}, "allowed"), ("lts", {}, "denied")],
)
def test_a_doctor_run_asks_without_an_audit_row_or_a_bind_log_line(
    monkeypatch, capsys, caplog, audit_rows, edition, doc, outcome
):
    _install(monkeypatch, edition, doc)
    _set_bind(monkeypatch, "0.0.0.0")

    with caplog.at_level(logging.DEBUG):
        _doctor(capsys)
    assert audit_rows == []
    assert [r for r in caplog.records if r.name == urls.logger.name] == []

    # The same question asked by a real bind is the one that is written down.
    urls.bind_address_for(local_only=True)
    assert [(r["tool_name"], r["item"], r["outcome"]) for r in audit_rows] == [
        ("gateway_bind", "0.0.0.0", outcome)
    ]


@pytest.mark.parametrize("caller", [{"platform_composed": False}, {"say_nothing": True}])
def test_a_caller_without_a_composed_platform_asks_no_policy(
    monkeypatch, capsys, audit_rows, caller
):
    # The section never composes the platform itself: with no composed platform the
    # read is left out and the row is the loopback one.
    monkeypatch.setattr(urls, "bind_permitted", lambda *a, **k: pytest.fail("policy asked"))
    monkeypatch.setattr(
        "kiro_crew.platform.context.current_context", lambda: pytest.fail("context composed")
    )
    _set_bind(monkeypatch, "0.0.0.0")

    rows, issues, _binding = _doctor(capsys, **caller)

    assert rows == [LOOPBACK_ROW, AUTH_ROW]
    assert issues == []
    assert audit_rows == []


@pytest.mark.parametrize(("headless", "bound"), [(True, "127.0.0.1"), (False, "0.0.0.0")])
def test_the_row_says_what_a_headless_gateway_binds(
    monkeypatch, capsys, audit_rows, headless, bound
):
    _install(monkeypatch, "oss", None)
    _set_bind(monkeypatch, "0.0.0.0")

    rows, _issues, _binding = _doctor(capsys)

    # The primary listener's address, resolved as ``dashboard.server`` resolves it.
    assert bind_address(headless, urls.bind_address_for(local_only=True)) == bound
    assert rows[0] == OVERRIDE_ROW
    assert OVERRIDE_ROW.endswith(f"; --headless binds {bind_address(True, '0.0.0.0')})")
