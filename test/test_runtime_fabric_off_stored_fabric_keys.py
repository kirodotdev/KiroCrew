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
    # main at MAIN_BASE: the base capture, in both views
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
    # The on value: the model's merged value; the save keeps the base one
    assert cfg.to_dict()[section][key] == _default(section, key)
    cfg.save()
    assert json.loads((home / "config.json").read_text())[section][key] == base


@pytest.mark.parametrize("section, key", _MAIN_DROPPED)
def test_off_a_key_mains_loader_dropped_keeps_the_base_value_under_a_null_overlay(
    section, key, home, monkeypatch, capsys
):
    # main at MAIN_BASE: the base file's section is captured raw (base_shadow), so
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


#: Stored values the PR's validation, coercion and normalization would change off.
_ODD_VALUES = ["abc", "7", 1.5, None]


def _store_odd(home, section, key, value, overlay):
    _write(home / "config.json", {section: {key: value}})
    if overlay:
        _write(home / "config.local.json", {section: {}})


def _get_shown(value) -> str:
    return json.dumps(value, indent=2) if isinstance(value, (dict, list)) else str(value)


@pytest.mark.parametrize("overlay", [False, True], ids=["one-file", "overlay"])
@pytest.mark.parametrize("value", _ODD_VALUES, ids=repr)
@pytest.mark.parametrize("section, key", sorted(_CASES))
def test_off_an_odd_stored_value_is_kept_as_stored(
    section, key, value, overlay, home, monkeypatch, capsys
):
    # main at MAIN_BASE (checker's probe10 rows): kept as stored, in all three. For
    # background_cpu_weight main's loader erased it; the PR keeps it (S2, any value).
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    _store_odd(home, section, key, value, overlay)
    cfg = KiroCrewConfig.load()
    assert cfg.to_dict()[section][key] == value
    assert cfg.to_dict(live=True)[section][key] == value
    assert _config_get(f"{section}.{key}", capsys) == _get_shown(value)
    cfg.save()
    assert json.loads((home / "config.json").read_text())[section][key] == value


@pytest.mark.parametrize("section, key", sorted(_CASES))
def test_off_a_cached_load_and_a_same_content_reload_answer_as_the_fresh_load(
    section, key, home, monkeypatch
):
    import os

    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    _store_odd(home, section, key, "abc", overlay=False)
    fresh = KiroCrewConfig.load().to_dict()
    assert fresh[section][key] == "abc"
    assert KiroCrewConfig.load().to_dict() == fresh
    path = home / "config.json"
    path.write_text(path.read_text(), encoding="utf-8")
    st = path.stat()
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + 10**9))
    assert KiroCrewConfig.load().to_dict() == fresh


def test_off_with_no_fabric_key_stored_the_hold_changes_nothing(monkeypatch, caplog):
    from kiro_crew.config.resolution import hold_fabric_keys

    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    agent, limits = {"model": "auto"}, {"cpu_weight": 5}
    data = {"agent": agent, "resource_limits": limits}
    with caplog.at_level("DEBUG"):
        held = hold_fabric_keys(data)
        hold_fabric_keys(data, held)
    said = [r.getMessage() for r in caplog.records if r.name.startswith("kiro_crew.config")]
    assert held == {} and said == []
    assert data["agent"] is agent and data["resource_limits"] is limits
    assert data == {"agent": {"model": "auto"}, "resource_limits": {"cpu_weight": 5}}


def test_on_the_hold_takes_nothing(monkeypatch):
    from kiro_crew.config.resolution import hold_fabric_keys

    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "1")
    data = {"dashboard": {"session_create_rate": "abc"}}
    assert hold_fabric_keys(data) == {}
    assert data == {"dashboard": {"session_create_rate": "abc"}}


def test_off_limit_an_out_of_range_value_is_kept_and_a_warning_is_logged(home, monkeypatch, caplog):
    # The stated limit: the model's range check still reads the put-back value and
    # logs; main had no such field and logged nothing. The value is kept as main keeps it.
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    _write(home / "config.json", {"agent": {"workflow_default_width": -5}})
    with caplog.at_level("WARNING"):
        cfg = KiroCrewConfig.load()
    assert cfg.to_dict()["agent"]["workflow_default_width"] == -5
    assert any("workflow_default_width" in r.getMessage() for r in caplog.records)
    cfg.save()
    assert json.loads((home / "config.json").read_text())["agent"]["workflow_default_width"] == -5
