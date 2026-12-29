"""``config get`` and ``diagnose_settings`` report an unmodelled key as its reader uses it:
config.local.json over config.json for the keys whose readers merge it, config.json's copy
(the one ``save()`` keeps, ``test_config_extra_keys.py``) for the rest."""

from __future__ import annotations

import argparse
import dataclasses
import json
import logging

import pytest

from kiro_crew.config import loader as L
from kiro_crew.config.loader import KiroCrewConfig, config_local_path, config_path

BASE = {
    "voice_reply": {"enabled": True, "voice_id": "Joanna", "engine": "standard"},
    "dashboard": {"max_background_turns": 4, "export_include_layer_b": False},
    "sel": {"keep": 5},
    "connections": {"tool_aliases": False},
    "channel_presets": [{"id": "team", "label": "base", "agents": []}],
}
OVERLAY = {
    "voice_reply": {"voice_id": "Matthew", "engine": "neural"},
    "dashboard": {"max_background_turns": 8, "export_include_layer_b": True},
    "sel": {"keep": 50},
    "connections": {"tool_aliases": True},
    "channel_presets": [{"id": "team", "label": "overlay", "agents": []}],
}


def _write(base: dict, overlay: dict) -> None:
    config_path().parent.mkdir(parents=True, exist_ok=True)
    config_path().write_text(json.dumps(base), encoding="utf-8")
    config_local_path().write_text(json.dumps(overlay), encoding="utf-8")
    L._invalidate_config_cache()


def _config_get(key: str, capsys) -> str:
    from kiro_crew.cli_config import _run_config_cmd

    _run_config_cmd(argparse.Namespace(config_action="get", key=key))
    return capsys.readouterr().out.strip()


def _printed(value: object) -> str:
    """What ``config get`` prints for *value*."""
    return json.dumps(value, indent=2) if isinstance(value, (dict, list)) else str(value)


def _values_in_effect(monkeypatch) -> dict[str, dict[str, object]]:
    """Per row of ``OVERLAY_READ_UNMODELLED_KEYS``, its keys as the row's reader takes them."""
    from kiro_crew.dashboard import handlers_channel
    from kiro_crew.dashboard.state_parts import dashboard_services
    from kiro_crew.sel_rotation import _read_operator_keep
    from kiro_crew.slack import handler as handler_mod

    # The live voice state is process-wide; monkeypatch restores every field.
    for field in dataclasses.fields(handler_mod._vc):
        monkeypatch.setattr(handler_mod._vc, field.name, getattr(handler_mod._vc, field.name))
    handler_mod.load_voice_reply_config(None)

    class _State:
        MAX_BACKGROUND_TURNS = 3
        MAX_BACKGROUND_TURNS_CEIL = 16
        _log = logging.getLogger("test")

    cap = dashboard_services.effective_max_background_turns(_State())
    return {
        "voice_reply": {
            "voice_reply.voice_id": handler_mod._vc.default_voice,
            "voice_reply.engine": handler_mod._vc.default_engine,
        },
        "sel": {"sel.keep": _read_operator_keep(config_path().parent, set())[1]},
        "dashboard.max_background_turns": {"dashboard.max_background_turns": cap},
        "channel_presets": {"channel_presets": handlers_channel._load_presets()},
    }


def test_config_get_reports_what_an_overlay_reading_key_uses(capsys, monkeypatch) -> None:
    _write(BASE, OVERLAY)
    probes = _values_in_effect(monkeypatch)
    in_effect = {key: value for row in probes.values() for key, value in row.items()}
    assert in_effect == {
        "voice_reply.voice_id": "Matthew",
        "voice_reply.engine": "neural",
        "dashboard.max_background_turns": 8,
        "sel.keep": 50,
        "channel_presets": [{"id": "team", "label": "overlay", "agents": []}],
    }
    for _ in range(2):  # the disk read, then the validated-data cache hit
        for key, value in in_effect.items():
            assert _config_get(key, capsys) == _printed(value), key
    from kiro_crew.config.resolution import OVERLAY_READ_UNMODELLED_KEYS

    rows: set[str] = set()
    for section, keys in OVERLAY_READ_UNMODELLED_KEYS.items():
        rows |= {section} if keys is None else {f"{section}.{k}" for k in keys}
    assert set(probes) == rows, "every row of the table needs a probe of its reader here"


def test_config_get_reports_config_json_for_a_key_read_from_it_alone(capsys) -> None:
    from kiro_crew.agent_materialization.mcp_aliases import _connection_tool_aliases_enabled
    from kiro_crew.dashboard.session_export import _export_layer_b_permitted

    _write(BASE, OVERLAY)
    for key, in_effect in (
        ("connections.tool_aliases", _connection_tool_aliases_enabled()),
        ("dashboard.export_include_layer_b", _export_layer_b_permitted()),
    ):
        assert _config_get(key, capsys) == _printed(in_effect), key
    assert _config_get("connections.tool_aliases", capsys) == "False"


def test_diagnose_settings_rows_carry_the_value_in_effect() -> None:
    from kiro_crew.dashboard.change_cards_settings import non_default_settings

    _write(BASE, OVERLAY)
    rows = {r["key"]: r["current"] for r in non_default_settings()}
    assert rows["voice_reply"]["engine"] == "neural"
    assert rows["voice_reply"]["voice_id"] == {"set": True}  # still withheld
    assert rows["dashboard.max_background_turns"] == 8
    assert rows["sel"] == {"keep": 50}
    assert rows["connections"] == {"tool_aliases": False}
    assert [p["label"] for p in rows["channel_presets"]] == ["overlay"]
    assert rows["dashboard.export_include_layer_b"] is False


@pytest.mark.parametrize("base", [{"language": "en"}, "not an object"], ids=["lacks", "malformed"])
def test_an_overlay_key_missing_from_config_json_section_is_reported(capsys, base) -> None:
    _write({"dashboard": base}, {"dashboard": {"max_background_turns": 8}})
    assert _config_get("dashboard.max_background_turns", capsys) == "8"


def test_a_key_only_config_json_sets_reads_as_it_did(capsys) -> None:
    _write(BASE, {"agent": {"log_level": "debug"}})
    assert _config_get("voice_reply.voice_id", capsys) == "Joanna"
    assert _config_get("sel.keep", capsys) == "5"
    assert _config_get("dashboard.max_background_turns", capsys) == "4"


def test_save_still_writes_config_json_copy() -> None:
    _write(BASE, OVERLAY)
    KiroCrewConfig.load().save()
    after = json.loads(config_path().read_text(encoding="utf-8"))
    assert after["voice_reply"]["voice_id"] == "Joanna"
    assert after["dashboard"]["max_background_turns"] == 4
    assert after["sel"] == {"keep": 5}
