"""How a stored ``agent.codex_external_sandbox`` meets the default that changed to on.

The 0.17 builds wrote ``false`` into a new install's first config file, and a person may
have written the same. So a stored ``false`` is kept and reported, never changed.
"""

from __future__ import annotations

import json

import pytest

from kiro_crew.config import loader as L
from kiro_crew.config import superseded_defaults as SD
from kiro_crew.config.loader import KiroCrewConfig

_KEY = "agent.codex_external_sandbox"


@pytest.fixture(autouse=True)
def _forget_process_warnings():
    """The warned-keys set is process-global; each test starts from empty."""
    L._REPORTED_SUPERSEDED_KEYS.clear()
    yield
    L._REPORTED_SUPERSEDED_KEYS.clear()


def _load(tmp_path, monkeypatch, data: dict) -> KiroCrewConfig:
    """Load *data* as the config, with every config path sent to *tmp_path*."""
    monkeypatch.setattr(L, "config_path", lambda: tmp_path / "config.json")
    monkeypatch.setattr(L, "config_dir", lambda: tmp_path)
    monkeypatch.setattr(L, "config_local_path", lambda: tmp_path / "config.local.json")
    (tmp_path / "config.json").write_text(json.dumps(data), encoding="utf-8")
    L._invalidate_config_cache()
    return KiroCrewConfig.load()


@pytest.mark.parametrize("stamp", ["0.17.0-rc.6", "0.17.0", "0.18.0", None])
def test_a_stored_codex_false_is_kept_and_reported(tmp_path, monkeypatch, stamp):
    data: dict = {"agent": {"codex_external_sandbox": False}}
    if stamp is not None:
        data["meta"] = {"lastTouchedVersion": stamp}

    assert _load(tmp_path, monkeypatch, data).agent.codex_external_sandbox is False
    on_disk = json.loads((tmp_path / "config.json").read_text(encoding="utf-8"))
    assert on_disk["agent"]["codex_external_sandbox"] is False
    assert SD.adopted_superseded() == {}
    assert [entry.dotted_key for entry in SD.superseded_default_drift(data)] == [_KEY]


def test_a_config_from_before_the_codex_setting_gets_the_default(tmp_path, monkeypatch):
    data = {"meta": {"lastTouchedVersion": "0.16.1"}, "agent": {"session_control": True}}

    assert _load(tmp_path, monkeypatch, data).agent.codex_external_sandbox is True
    assert SD.superseded_default_drift(data) == []
