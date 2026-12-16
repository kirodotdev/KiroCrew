"""The learned throttle cap has no setting: a ``config.json`` that still stores
``agent.learned_throttle_cap`` loads and saves as main treats any unknown ``agent`` key,
and the cap follows the runtime fabric switch alone."""

from __future__ import annotations

import dataclasses
import json
import logging

import pytest

from kiro_crew.agent_sdk.backends import ACP_BACKEND_CLAUDE, ACP_BACKEND_KAS, ACP_BACKEND_KIRO
from kiro_crew.config import loader as L
from kiro_crew.config.loader import KiroCrewConfig

_KEY = "learned_throttle_cap"


@pytest.fixture
def home(tmp_path, monkeypatch):
    cfgp = tmp_path / "config.json"
    monkeypatch.setattr(L, "config_path", lambda: cfgp)
    monkeypatch.setattr(L, "config_dir", lambda: tmp_path)
    monkeypatch.setattr(L, "config_local_path", lambda: tmp_path / "config.local.json")
    return cfgp


def _store(cfgp, value: bool) -> None:
    cfgp.write_text(json.dumps({"agent": {_KEY: value, "max_subagents": 3}}), encoding="utf-8")


def test_the_agent_section_has_no_such_field_and_the_schema_has_no_row():
    from kiro_crew.config.schema import SCHEMA_REGISTRY

    assert _KEY not in {f.name for f in dataclasses.fields(KiroCrewConfig().agent)}
    assert f"agent.{_KEY}" not in {entry.path for entry in SCHEMA_REGISTRY}


@pytest.mark.parametrize("stored", [True, False])
@pytest.mark.parametrize("fabric", ["0", "1"])
def test_a_stored_value_loads_quietly_and_a_save_keeps_it(
    stored, fabric, home, monkeypatch, caplog
):
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", fabric)
    _store(home, stored)
    with caplog.at_level(logging.WARNING):
        cfg = KiroCrewConfig.load()
        cfg.save()
    assert cfg.agent.max_subagents == 3
    assert not [r for r in caplog.records if _KEY in r.getMessage()]
    assert json.loads(home.read_text(encoding="utf-8"))["agent"][_KEY] is stored


@pytest.mark.parametrize("stored", [True, False])
@pytest.mark.usefixtures("runtime_fabric_on")
def test_a_stored_false_does_not_turn_the_cap_off(stored, home):
    from kiro_crew.learned_throttle_cap import enabled_now

    _store(home, stored)
    KiroCrewConfig.load()
    assert enabled_now() is True


def test_off_the_cap_is_off_whatever_is_stored(home, monkeypatch):
    from kiro_crew.learned_throttle_cap import enabled_now

    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    _store(home, True)
    assert enabled_now() is False


@pytest.mark.parametrize("stored", [True, False])
def test_a_stored_switch_frozen_as_the_gateway_freezes_it_turns_the_cap_on(
    stored, home, monkeypatch
):
    from kiro_crew import edition_locks
    from kiro_crew.learned_throttle_cap import enabled_now

    home.write_text(
        json.dumps(
            {
                "agent": {_KEY: stored},
                "dashboard": {"feature_previews": {"runtime_fabric": True}},
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    assert edition_locks.freeze_runtime_fabric(KiroCrewConfig.load()) is True
    assert enabled_now() is True


def test_the_deleted_setting_is_not_a_fabric_field():
    from kiro_crew.config import resolution

    assert ("agent", _KEY) not in resolution._FABRIC_FIELDS


@pytest.mark.parametrize(
    ("backend", "expected"),
    [(ACP_BACKEND_CLAUDE, False), (ACP_BACKEND_KIRO, True), (ACP_BACKEND_KAS, True)],
    ids=["claude", "kiro", "kas"],
)
def test_truly_on_the_cap_follows_the_harness(backend, expected, monkeypatch):
    from types import SimpleNamespace

    from kiro_crew.config import live
    from kiro_crew.learned_throttle_cap import enabled_now

    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "1")
    monkeypatch.setattr(
        live, "snapshot", lambda: SimpleNamespace(agent=SimpleNamespace(acp_backend=backend))
    )
    assert enabled_now() is expected
