"""With the runtime fabric off, the readers that show the loaded config hide a
stored fabric setting as main did, and the stored value stays in ``config.json``.

Off, ``to_dict()`` keeps a stored fabric setting so a save does not lose it
(``resolution.drop_fabric_fields``). The readers here show main's view of it
through ``resolution.drop_unserved_fabric_keys``: the dashboard's config GET
(``_masked_config_dict``), the guide's ``diagnose_settings``
(``non_default_settings``) and the config watch (``watch_document``).
"""

from __future__ import annotations

import json

import pytest

from kiro_crew.config import loader as L
from kiro_crew.config.loader import KiroCrewConfig

#: One non-default value for each of the fabric's 5 settings.
_STORED = {
    "agent": {"workflow_default_width": 4},
    "dashboard": {"session_create_rate": 5},
    "resource_limits": {"background_cpu_weight": 50},
    "work_ledger": {"auto_resume": False, "auto_resume_tries": 2},
}
_KEYS = [f"{section}.{key}" for section, block in _STORED.items() for key in block]


@pytest.fixture
def home(tmp_path, monkeypatch):
    cfgp = tmp_path / "config.json"
    monkeypatch.setattr(L, "config_path", lambda: cfgp)
    monkeypatch.setattr(L, "config_dir", lambda: tmp_path)
    monkeypatch.setattr(L, "config_local_path", lambda: tmp_path / "config.local.json")
    return cfgp


def _store(cfgp) -> None:
    cfgp.write_text(json.dumps(_STORED), encoding="utf-8")


def _shown(document: dict) -> dict:
    return {
        path: document[path.split(".")[0]][path.split(".")[1]]
        for path in _KEYS
        if path.split(".")[1] in document.get(path.split(".")[0], {})
    }


def _get_body() -> dict:
    from kiro_crew.dashboard.handlers.core_config_view import _masked_config_dict

    return _masked_config_dict(KiroCrewConfig.load())


def _diagnosed() -> list[str]:
    from kiro_crew.dashboard.change_cards import non_default_settings

    return sorted(row["key"] for row in non_default_settings() if row["key"] in _KEYS)


@pytest.mark.parametrize("fabric", ["0", None])
def test_off_the_config_get_shows_no_stored_fabric_setting(fabric, home, monkeypatch):
    if fabric is None:
        monkeypatch.delenv("KIROCREW_RUNTIME_FABRIC", raising=False)
    else:
        monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", fabric)
    _store(home)
    # MAIN_BASE value: GET /api/config/kirocrew on this home holds none of the 5
    assert _shown(_get_body()) == {}
    assert _shown(json.loads(home.read_text(encoding="utf-8"))) == _shown(_STORED)


@pytest.mark.parametrize("fabric", ["0", None])
def test_off_diagnose_lists_the_stored_fabric_settings_main_listed(fabric, home, monkeypatch):
    if fabric is None:
        monkeypatch.delenv("KIROCREW_RUNTIME_FABRIC", raising=False)
    else:
        monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", fabric)
    _store(home)
    # MAIN_BASE value: main's loader dropped resource_limits.background_cpu_weight
    assert _diagnosed() == [
        "agent.workflow_default_width",
        "dashboard.session_create_rate",
        "work_ledger.auto_resume",
        "work_ledger.auto_resume_tries",
    ]


def test_off_a_home_that_never_stored_one_shows_none(home, monkeypatch):
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    # MAIN_BASE value: neither reader names any of the 5
    assert _shown(_get_body()) == {}
    assert _diagnosed() == []


def test_off_a_save_keeps_every_stored_fabric_setting(home, monkeypatch):
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    _store(home)
    _get_body()
    KiroCrewConfig.load().save()
    saved = json.loads(home.read_text(encoding="utf-8"))
    assert _shown(saved) == _shown(_STORED)


def test_on_both_readers_show_every_stored_fabric_setting(home, monkeypatch):
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "1")
    _store(home)
    # The on value, switch "1": the GET holds the 5 and diagnose lists the 5
    assert _shown(_get_body()) == _shown(_STORED)
    assert _diagnosed() == sorted(_KEYS)


@pytest.mark.parametrize(
    "fabric, expected",
    [
        # MAIN_BASE value: main's document never held the key, so no change
        ("0", []),
        # The on value, switch "1"
        ("1", ["resource_limits.background_cpu_weight"]),
    ],
)
def test_the_watch_sees_a_cpu_weight_change_only_on(fabric, expected, monkeypatch):
    from kiro_crew.config.live import diff_config_docs, watch_document

    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", fabric)
    docs = []
    for weight in (2, 3):
        cfg = KiroCrewConfig()
        cfg.resource_limits.background_cpu_weight = weight
        docs.append(watch_document(cfg))
    assert sorted(diff_config_docs(docs[0], docs[1])) == expected


@pytest.mark.parametrize("fabric, listed", [("0", True), ("1", False)])
def test_an_overlay_fabric_setting_is_not_in_effect_only_off(fabric, listed, monkeypatch):
    from kiro_crew.config.resolution import overlay_keys_not_in_effect

    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", fabric)
    # MAIN_BASE value: main lists each of the 5 as an unmodelled overlay key
    want = {tuple(path.split(".")) for path in _KEYS} if listed else set()
    assert overlay_keys_not_in_effect(_STORED, KiroCrewConfig) == want
