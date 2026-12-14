"""``consolidation_gate.keys()``: main's one consolidation key off, every lane's on.

Each reader of a consolidation key (the telemetry label, the audit source, the
unattended governance check) answers main's value for a lane key with the runtime
fabric off, and treats it as the consolidation session with it on.
"""

from __future__ import annotations

import pytest

from kiro_crew import consolidation_gate
from kiro_crew.messaging.link import telemetry_channel_of
from kiro_crew.platform.governance_profiles import resolve_active_scope
from kiro_crew.sel import _infer_source

_LANES = ("_consolidate-2", "_consolidate-8")


def test_off_there_is_main_s_one_key() -> None:
    assert consolidation_gate.keys() == ("_consolidate",)


def test_on_every_lane_has_a_key(monkeypatch) -> None:
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "1")
    assert consolidation_gate.keys() == consolidation_gate.CONSOLIDATE_KEYS
    assert len(consolidation_gate.keys()) == consolidation_gate.CONSOLIDATION_LANES


@pytest.mark.parametrize("key", _LANES)
def test_off_a_lane_key_reads_as_on_main(key) -> None:
    # B=41b3bb88f3c value: [telemetry_channel_of(k), _infer_source(k)] for _consolidate-2/-8
    assert [telemetry_channel_of(key), _infer_source(key)] == ["other", "slack"]
    # B=41b3bb88f3c value: governance_profiles.resolve_active_scope(k) is None
    assert resolve_active_scope(key) is None


@pytest.mark.parametrize("key", _LANES)
def test_on_a_lane_key_is_the_consolidation_session(monkeypatch, key) -> None:
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "1")
    assert telemetry_channel_of(key) == "consolidation"
    assert _infer_source(key) == "background"
    profile = resolve_active_scope(key)
    assert profile is not None and profile.name == "_deny_all:background"


def test_the_first_key_reads_the_same_either_way(monkeypatch) -> None:
    off = [telemetry_channel_of("_consolidate"), _infer_source("_consolidate")]
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "1")
    assert [telemetry_channel_of("_consolidate"), _infer_source("_consolidate")] == off
    assert off == ["consolidation", "background"]


@pytest.mark.parametrize("fabric", ["0", "1"])
def test_the_lane_keys_are_stateless_only_on(monkeypatch, fabric) -> None:
    """On, every consolidation lane's key keeps no conversation, as ``_consolidate``
    does; off the set is main's ``{"_consolidate"}``."""
    from unittest.mock import MagicMock

    from kiro_crew.config import KiroCrewConfig
    from kiro_crew.session import SessionManager

    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", fabric)
    mgr = SessionManager(KiroCrewConfig(), provider_factory=MagicMock())
    allocation = mgr._allocation_deps().constants.stateless_keys
    lifecycle = mgr._lifecycle_deps().constants().stateless_keys
    want = (
        frozenset(consolidation_gate.CONSOLIDATE_KEYS)
        if fabric == "1"
        else frozenset({"_consolidate"})
    )
    assert allocation == lifecycle == want
