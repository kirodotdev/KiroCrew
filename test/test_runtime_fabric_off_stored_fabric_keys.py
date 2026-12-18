"""With the runtime fabric off, a fabric setting a stored file holds goes through
main's unknown-key capture and restore (``resolution._unknown_keys_of``), so
``to_dict()``, ``config get`` and a save keep it exactly as main kept a key it did
not know, whatever its value. A fabric setting no file holds is not emitted.
"""

from __future__ import annotations

import argparse
import json

import pytest

from kiro_crew.config import loader as L
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.config.resolution import _FABRIC_FIELDS, _FABRIC_KEYS_MAIN_DROPPED

#: Per fabric key: the value config.json stores, and the default, which the overlay sets.
_CASES = {
    ("agent", "chat_runtime_sharing_isolate_people"): (True, None),
    ("agent", "workflow_default_width"): (4, None),
    ("dashboard", "session_create_rate"): (7, 20),
    ("resource_limits", "background_cpu_weight"): (50, None),
    ("work_ledger", "auto_resume"): (False, None),
    ("work_ledger", "auto_resume_tries"): (2, None),
}


@pytest.fixture
def home(tmp_path, monkeypatch):
    cfgp = tmp_path / "config.json"
    monkeypatch.setattr(L, "config_path", lambda: cfgp)
    monkeypatch.setattr(L, "config_dir", lambda: tmp_path)
    monkeypatch.setattr(L, "config_local_path", lambda: tmp_path / "config.local.json")
    return tmp_path


def _default(section: str, key: str):
    return getattr(getattr(KiroCrewConfig(), section), key)


def _write(path, document) -> None:
    path.write_text(json.dumps(document), encoding="utf-8")


def _two_files(home, section, key):
    base, _ = _CASES[(section, key)]
    _write(home / "config.json", {section: {key: base}})
    _write(home / "config.local.json", {section: {key: _default(section, key)}})
    return base


def _config_get(key: str, capsys) -> str:
    from kiro_crew.cli_config import _run_config_cmd

    _run_config_cmd(argparse.Namespace(config_action="get", key=key))
    return capsys.readouterr().out.strip()


#: The keys main kept as unknown keys; main's loader dropped the rest.
_MAIN_KEPT = sorted(c for c in _CASES if f"{c[0]}.{c[1]}" not in _FABRIC_KEYS_MAIN_DROPPED)
_MAIN_DROPPED = sorted(c for c in _CASES if f"{c[0]}.{c[1]}" in _FABRIC_KEYS_MAIN_DROPPED)


def test_the_cases_cover_every_fabric_field():
    assert sorted(_CASES) == sorted(_FABRIC_FIELDS)
    assert _MAIN_DROPPED == [("resource_limits", "background_cpu_weight")]


@pytest.mark.parametrize("section, key", _MAIN_KEPT)
def test_off_the_two_file_case_keeps_the_base_value_in_to_dict_and_a_save(
    section, key, home, monkeypatch
):
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    base = _two_files(home, section, key)
    cfg = KiroCrewConfig.load()
    # main 2d18f978d99: the base capture, in both views
    assert cfg.to_dict()[section][key] == base
    assert cfg.to_dict(live=True)[section][key] == base
    cfg.save()
    assert json.loads((home / "config.json").read_text())[section][key] == base
    assert json.loads((home / "config.local.json").read_text()) == {
        section: {key: _default(section, key)}
    }


def test_off_config_get_finds_the_two_file_key(home, monkeypatch, capsys):
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    base = _two_files(home, "dashboard", "session_create_rate")
    assert _config_get("dashboard.session_create_rate", capsys) == str(base)


@pytest.mark.parametrize("section, key", _MAIN_KEPT)
def test_off_a_stored_default_value_is_kept(section, key, home, monkeypatch):
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    value = _default(section, key)
    _write(home / "config.json", {section: {key: value}})
    cfg = KiroCrewConfig.load()
    assert key in cfg.to_dict()[section] and cfg.to_dict()[section][key] == value
    cfg.save()
    assert json.loads((home / "config.json").read_text())[section][key] == value


def test_off_a_key_no_file_holds_is_not_emitted_and_a_save_adds_none(home, monkeypatch):
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    _write(home / "config.json", {"dashboard": {}})
    cfg = KiroCrewConfig.load()
    d = cfg.to_dict()
    assert [(s, k) for s, k in _FABRIC_FIELDS if k in d.get(s, {})] == []
    cfg.save()
    saved = json.loads((home / "config.json").read_text())
    assert [(s, k) for s, k in _FABRIC_FIELDS if k in saved.get(s, {})] == []


def test_off_the_loaded_object_holds_the_merged_value(home, monkeypatch):
    # main has no such attribute; off, nothing reads it (only the fabric's own
    # modules do), so holding the merged value changes nothing main shows.
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    _two_files(home, "dashboard", "session_create_rate")
    assert KiroCrewConfig.load().dashboard.session_create_rate == 20


@pytest.mark.parametrize("section, key", sorted(_CASES))
def test_on_the_document_and_a_save_are_unchanged(section, key, home, monkeypatch):
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "1")
    base = _two_files(home, section, key)
    cfg = KiroCrewConfig.load()
    # 359faf94ff9 value: on, the model's merged value; the save keeps the base one
    assert cfg.to_dict()[section][key] == _default(section, key)
    cfg.save()
    assert json.loads((home / "config.json").read_text())[section][key] == base


@pytest.mark.parametrize("section, key", _MAIN_DROPPED)
def test_off_a_key_mains_loader_dropped_keeps_the_base_value_under_a_null_overlay(
    section, key, home, monkeypatch, capsys
):
    # main 2d18f978d99: the base file's section is captured raw (base_shadow), so
    # main shows and keeps the base value; the normalization's None is not stored.
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    base = _two_files(home, section, key)
    cfg = KiroCrewConfig.load()
    assert (cfg.to_dict()[section][key], cfg.to_dict(live=True)[section][key]) == (base, base)
    assert _config_get(f"{section}.{key}", capsys) == str(base)
    cfg.save()
    assert json.loads((home / "config.json").read_text())[section][key] == base


@pytest.mark.parametrize("section, key", _MAIN_DROPPED)
def test_off_a_stored_non_default_of_a_key_mains_loader_dropped_is_kept(
    section, key, home, monkeypatch
):
    # The PR's exception (test_runtime_fabric_exception_pins S2): main erased it.
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    value, _ = _CASES[(section, key)]
    _write(home / "config.json", {section: {key: value}})
    cfg = KiroCrewConfig.load()
    assert cfg.to_dict()[section][key] == value
    cfg.save()
    assert json.loads((home / "config.json").read_text())[section][key] == value


def test_off_a_key_mains_loader_dropped_is_shown_as_main_showed_it_unstored(home, monkeypatch):
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    _write(home / "config.json", {"resource_limits": {"background_cpu_weight": None}})
    cfg = KiroCrewConfig.load()
    # main 2d18f978d99: ResourceLimitsConfig.from_raw keeps only modelled keys
    assert "background_cpu_weight" not in cfg.to_dict()["resource_limits"]
    assert cfg._extra_keys == {}
