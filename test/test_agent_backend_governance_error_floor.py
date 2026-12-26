"""An error that stops the ``agent_backend`` recompute fails closed only under a policy.

Under a policy that constrains the scope, the error leaves the floor alone, as a
per-backend evaluation error already does. An install with no such policy keeps
every harness, as before.
"""

from __future__ import annotations

import dataclasses
import logging

import pytest

from kiro_crew import agent_backend_governance as abg
from kiro_crew.agent_sdk import backends as acp_backends
from kiro_crew.platform import context as ctx_mod
from kiro_crew.platform import governance_profiles as gp
from kiro_crew.platform.bootstrap import build_default_context
from kiro_crew.platform.governance import parse_policy

FLOOR = acp_backends.GOVERNANCE_FLOOR_BACKEND


@pytest.fixture(autouse=True)
def _isolate(tmp_path, _floor_monkeypatch):
    d = tmp_path / "profiles"
    d.mkdir()
    _floor_monkeypatch.setattr(gp, "_PROFILES_DIR", d)
    gp.reset_store()
    baseline = set(acp_backends._baseline)
    selectable = set(acp_backends._selectable)
    yield
    acp_backends._baseline.clear()
    acp_backends._baseline.update(baseline)
    acp_backends._selectable.clear()
    acp_backends._selectable.update(selectable)
    gp.reset_store()
    ctx_mod.reset_context()


def _install(policy_body):
    from kiro_crew.config.loader import KiroCrewConfig

    base = build_default_context(KiroCrewConfig.load())
    ceiling = parse_policy(policy_body) if policy_body is not None else None
    ctx_mod.set_context(dataclasses.replace(base, governance=ceiling))


def _policy(rule):
    return {"version": 1, "boot": {"fail_closed": True}, "agent_backend": rule}


def _registered(monkeypatch, *backends):
    monkeypatch.setattr(acp_backends, "_baseline", set(backends))
    monkeypatch.setattr(acp_backends, "_selectable", set(backends))


def _registry_read_fails(monkeypatch):
    def _boom():
        raise RuntimeError("registry read failed")

    monkeypatch.setattr(abg, "registered_backends", _boom)


class TestAnErrorUnderAPolicy:
    def test_a_floor_only_policy_leaves_only_the_floor(self, monkeypatch):
        _registered(monkeypatch, FLOOR, "claude", "codex")
        _install(_policy({"mode": "allow", "allow": ["kas"]}))
        _registry_read_fails(monkeypatch)
        removed = abg.narrow_selectable_backends()
        assert acp_backends.selectable_backends() == frozenset({FLOOR})
        assert removed == ["claude", "codex"]

    def test_a_deny_policy_leaves_only_the_floor(self, monkeypatch):
        _registered(monkeypatch, FLOOR, "claude", "codex")
        _install(_policy({"mode": "deny", "deny": ["codex"]}))
        _registry_read_fails(monkeypatch)
        abg.narrow_selectable_backends()
        assert acp_backends.selectable_backends() == frozenset({FLOOR})

    def test_the_failure_is_still_logged_with_its_traceback(self, monkeypatch, caplog):
        _registered(monkeypatch, FLOOR, "claude")
        _install(_policy({"mode": "allow", "allow": ["kas"]}))
        _registry_read_fails(monkeypatch)
        with caplog.at_level(logging.WARNING, logger=abg.__name__):
            abg.narrow_selectable_backends()
        failed = [r for r in caplog.records if "narrow_selectable_backends failed" in r.message]
        assert failed and failed[0].exc_info is not None


class TestNoPolicyKeepsEveryHarness:
    def test_no_policy_keeps_every_harness_on_an_error(self, monkeypatch):
        _registered(monkeypatch, FLOOR, "claude", "codex")
        _install(None)
        _registry_read_fails(monkeypatch)
        assert abg.narrow_selectable_backends() == []
        assert acp_backends.selectable_backends() == frozenset({FLOOR, "claude", "codex"})

    def test_a_policy_without_the_scope_keeps_every_harness_on_an_error(self, monkeypatch):
        _registered(monkeypatch, FLOOR, "claude")
        _install({"version": 1, "boot": {"fail_closed": True}})
        _registry_read_fails(monkeypatch)
        assert abg.narrow_selectable_backends() == []
        assert acp_backends.selectable_backends() == frozenset({FLOOR, "claude"})

    def test_no_policy_error_still_logs_registry_unchanged(self, monkeypatch, caplog):
        _registered(monkeypatch, FLOOR, "claude")
        _install(None)
        _registry_read_fails(monkeypatch)
        with caplog.at_level(logging.WARNING, logger=abg.__name__):
            abg.narrow_selectable_backends()
        assert any("registry unchanged" in r.message and r.exc_info for r in caplog.records)

    def test_a_permitting_policy_without_an_error_leaves_the_backend(self, monkeypatch):
        _registered(monkeypatch, FLOOR, "claude", "codex")
        _install(_policy({"mode": "allow", "allow": ["claude"]}))
        assert abg.narrow_selectable_backends() == ["codex"]
        assert acp_backends.selectable_backends() == frozenset({FLOOR, "claude"})


class TestAnExplicitFloorDenyHoldsOnAnError:
    def test_a_denied_floor_is_kept_listed_but_refuses(self, monkeypatch):
        monkeypatch.setattr(acp_backends, "floor_is_deniable", lambda: True)
        monkeypatch.setattr(abg, "floor_is_deniable", lambda: True)
        _registered(monkeypatch, FLOOR, "claude")
        _install(_policy({"mode": "deny", "deny": ["kas", "claude"]}))
        _registry_read_fails(monkeypatch)
        abg.narrow_selectable_backends()
        assert acp_backends.selectable_backends() == frozenset({FLOOR})
        assert acp_backends.floor_denied_by_policy() is True

    def test_each_removal_is_audited(self, monkeypatch):
        records: list = []
        monkeypatch.setattr(abg, "_audit", lambda b, d, p, **kw: records.append((b, p, kw)))
        _registered(monkeypatch, FLOOR, "claude")
        _install(_policy({"mode": "allow", "allow": ["kas"]}))
        _registry_read_fails(monkeypatch)
        abg.narrow_selectable_backends()
        assert (
            "claude",
            False,
            {"rule": "recompute-error", "reason": abg.RECOMPUTE_ERROR_REASON},
        ) in records
