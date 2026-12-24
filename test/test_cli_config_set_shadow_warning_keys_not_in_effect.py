"""A base ``config set`` does not name an unmodelled overlay key that no reader takes.

``config.local.json`` is read merged over ``config.json`` for a modelled key and for the
keys of ``OVERLAY_READ_UNMODELLED_KEYS``. An unmodelled key outside that registry is kept
in the file and not in effect, so the "also set in config.local.json ... the value just
saved does not apply" line is false for it: ``config get`` shows the value just saved.
The rows are top-level keys and keys directly inside a modelled section or a named record.
The parametrized test and the two object tests fail when the line names such a key. Two
more fail without the change: a record the overlay gains while the command runs is judged
like any other, and the keys named and their judgement come from one read of the overlay
(the row whose later read holds the key; the other row passes on both trees). Whether the
loader builds a record is not judged: a record it skips loses its made-up key's line only.
The control tests pass without the change: they name a modelled key, two keys of the registry,
an overlay scalar over a modelled section, ``slack.dm_activation`` and the legacy ``wechat``
section when neither file holds ``wecom`` (the loader reads it merged), and show the value
``config get`` answers. Each test builds its own two files and drives ``_config_cmd`` in
process under a temp data home.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from unittest.mock import patch

import pytest

from kiro_crew.cli_config import _config_cmd, update_config_locked
from kiro_crew.config import KiroCrewConfig

SHADOWED = "is also set in config.local.json"
BASE = {"agent": {"log_level": "INFO", "admit_wait_secs": 60}}


def _run(home: Path, action: str, key: str, value: str | None) -> None:
    args = argparse.Namespace(
        config_action=action,
        key=key,
        value=value,
        value_base64=None,
        file=None,
        local=False,
    )
    with (
        patch("kiro_crew.cli_config.config_path", return_value=home / "config.json"),
        patch("kiro_crew.cli_config.config_local_path", return_value=home / "config.local.json"),
        patch("kiro_crew.config.loader.config_path", return_value=home / "config.json"),
        patch("kiro_crew.config.loader.config_dir", return_value=home),
        patch("kiro_crew.cli_config.sel"),
    ):
        _config_cmd(args)


def _set(home: Path, key: str, value: str) -> None:
    _run(home, "set", key, value)


def _files(home: Path, base: dict, overlay: dict) -> None:
    merged = {**BASE, **{k: v for k, v in base.items() if k not in BASE}}
    for key, value in base.items():
        if key in BASE and isinstance(value, dict):
            merged[key] = {**BASE[key], **value}
    (home / "config.json").write_text(json.dumps(merged), encoding="utf-8")
    (home / "config.local.json").write_text(json.dumps(overlay), encoding="utf-8")


def _named(err: str) -> list[str]:
    return [line.split(SHADOWED)[0].split()[-1] for line in err.splitlines() if SHADOWED in line]


def _stored(home: Path, dotted: str) -> object:
    node: object = json.loads((home / "config.json").read_text(encoding="utf-8"))
    for part in dotted.split("."):
        assert isinstance(node, dict) and part in node, dotted
        node = node[part]
    return node


@pytest.fixture
def home(tmp_path: Path) -> Path:
    d = tmp_path / "crew"
    d.mkdir()
    return d


# Each row: id, config.json, config.local.json, the key written, its value, the key read back,
# the value stored there. Every overlay key is one no reader takes.
NOT_IN_EFFECT = [
    pytest.param(
        {"made_up_flag": True},
        {"made_up_flag": True},
        "made_up_flag",
        "false",
        "made_up_flag",
        False,
        id="U1-made-up-top-level-key",
    ),
    pytest.param(
        {"made_up_section": {"k": 1}},
        {"made_up_section": {"k": 2}},
        "made_up_section.k",
        "3",
        "made_up_section.k",
        3,
        id="U2-leaf-of-a-made-up-section",
    ),
    pytest.param(
        {},
        {"agent": {"made_up_names": ["overlay"]}},
        "agent",
        json.dumps({"made_up_names": ["saved"], "admit_wait_secs": 60}),
        "agent.made_up_names",
        ["saved"],
        id="U3-made-up-member-of-an-agent-object",
    ),
    pytest.param(
        {"connections": {"made-up-service": {"enabled": True}}},
        {"connections": {"made-up-service": {"enabled": True}}},
        "connections.made-up-service.enabled",
        "false",
        "connections.made-up-service.enabled",
        False,
        id="U4-connections",
    ),
    pytest.param(
        {"dashboard": {"export_include_layer_b": True}},
        {"dashboard": {"export_include_layer_b": True}},
        "dashboard",
        json.dumps({"export_include_layer_b": False}),
        "dashboard.export_include_layer_b",
        False,
        id="U5-dashboard-export_include_layer_b",
    ),
    pytest.param(
        {"agents": {"made-up-bot": {"model": "auto", "made_up": 1}}},
        {"agents": {"made-up-bot": {"made_up": 2}}},
        "agents.made-up-bot",
        json.dumps({"model": "auto", "made_up": 3}),
        "agents.made-up-bot.made_up",
        3,
        id="R1-made-up-key-in-a-record-object",
    ),
    pytest.param(
        {"slack": {"channels": {"C0MADEUP1": {"activation": "mention", "made_up": 1}}}},
        {"slack": {"channels": {"C0MADEUP1": {"made_up": 2}}}},
        "slack.channels.C0MADEUP1",
        json.dumps({"activation": "mention", "made_up": 3}),
        "slack.channels.C0MADEUP1.made_up",
        3,
        id="R2-made-up-key-in-a-channel-object",
    ),
    pytest.param(
        {"made_up_section": {"k": 1}},
        {"made_up_section": 5},
        "made_up_section.k",
        "3",
        "made_up_section.k",
        3,
        id="R3-overlay-scalar-at-a-made-up-section",
    ),
    pytest.param(
        {"wecom": {"enabled": False}, "wechat": {"enabled": False}},
        {"wechat": {"enabled": False}},
        "wechat.enabled",
        "true",
        "wechat.enabled",
        True,
        id="A1-legacy-wechat-beside-a-wecom-section",
    ),
]


@pytest.mark.parametrize(("base", "overlay", "key", "value", "read_back", "stored"), NOT_IN_EFFECT)
def test_an_overlay_key_no_reader_takes_is_not_named_and_the_write_is_stored(
    home: Path, capsys, base, overlay, key, value, read_back, stored
) -> None:
    _files(home, base, overlay)
    capsys.readouterr()
    _set(home, key, value)
    assert _named(capsys.readouterr().err) == []
    assert _stored(home, read_back) == stored


def test_a_dashboard_object_names_the_modelled_and_the_registry_key_only(
    home: Path, capsys
) -> None:
    # auto_open_browser is a field of the dashboard section, max_background_turns is a key of
    # OVERLAY_READ_UNMODELLED_KEYS, export_include_layer_b is read from config.json alone.
    _files(
        home,
        {"dashboard": {"auto_open_browser": True, "export_include_layer_b": True}},
        {
            "dashboard": {
                "auto_open_browser": False,
                "max_background_turns": 9,
                "export_include_layer_b": True,
            }
        },
    )
    capsys.readouterr()
    value = {"auto_open_browser": True, "max_background_turns": 5, "export_include_layer_b": False}
    _set(home, "dashboard", json.dumps(value))
    assert _named(capsys.readouterr().err) == [
        "dashboard.auto_open_browser",
        "dashboard.max_background_turns",
    ]
    assert _stored(home, "dashboard.export_include_layer_b") is False


def test_a_record_object_names_the_modelled_field_and_not_the_made_up_key(
    home: Path, capsys
) -> None:
    # model is a field of KiroCrewAgentConfig, the record type of agents.<name>.
    _files(
        home,
        {"agents": {"made-up-bot": {"model": "auto", "made_up": 1}}},
        {"agents": {"made-up-bot": {"model": "other-model", "made_up": 2}}},
    )
    capsys.readouterr()
    _set(home, "agents.made-up-bot", json.dumps({"model": "auto", "made_up": 3}))
    assert _named(capsys.readouterr().err) == ["agents.made-up-bot.model"]
    assert _stored(home, "agents.made-up-bot.made_up") == 3


@pytest.mark.parametrize(
    ("section", "name"),
    [("apps", ""), ("agents", "made/up")],
    ids=["an-empty-app-name", "an-unsafe-agent-name"],
)
def test_a_record_the_loader_builds_no_record_for_loses_only_its_made_up_key_line(
    home: Path, capsys, section, name
) -> None:
    # Whether the loader builds a record is not judged, so the record type's field stays named.
    record = {"model": "other-model", "made_up": 2}
    _files(home, {section: {name: {"model": "auto"}}}, {section: {name: record}})
    capsys.readouterr()
    _set(home, section, json.dumps({name: {"model": "auto", "made_up": 3}}))
    assert _named(capsys.readouterr().err) == [f"{section}.{name}.model"]


def test_a_record_the_overlay_gains_while_the_command_runs_is_judged_by_its_record_type(
    home: Path, capsys
) -> None:
    # The overlay gains agents.new after the key check has loaded the config and before the
    # write, so no load of this command built that record.
    _files(home, {}, {})
    gained = {"agents": {"new": {"model": "other-model", "made_up": 2}}}

    def gain_then_write(*args, **kwargs):
        (home / "config.local.json").write_text(json.dumps(gained), encoding="utf-8")
        return update_config_locked(*args, **kwargs)

    capsys.readouterr()
    with patch("kiro_crew.cli_config.update_config_locked", gain_then_write):
        _set(home, "agents", json.dumps({"new": {"model": "auto", "made_up": 3}}))
    assert _named(capsys.readouterr().err) == ["agents.new.model"]


MADE_UP_RECORD_KEY = {"agents": {"new": {"made_up": 2}}}


@pytest.mark.parametrize(
    ("first", "later"),
    [({}, MADE_UP_RECORD_KEY), (MADE_UP_RECORD_KEY, {})],
    ids=["a-later-read-holds-the-key", "only-the-first-read-holds-the-key"],
)
def test_the_keys_named_and_their_judgement_come_from_one_read_of_the_overlay(
    home: Path, capsys, first, later
) -> None:
    # Keys listed from one read and judged on another would name agents.new.made_up.
    _files(home, {}, {})
    reads = iter([first])
    capsys.readouterr()
    with patch("kiro_crew.cli_config._read_overlay", side_effect=lambda: next(reads, later)):
        _set(home, "agents", json.dumps({"new": {"model": "auto", "made_up": 3}}))
    assert _named(capsys.readouterr().err) == []


def test_control_voice_reply_key_of_the_registry_is_named(home: Path, capsys) -> None:
    _files(home, {"voice_reply": {"enabled": False}}, {"voice_reply": {"enabled": True}})
    capsys.readouterr()
    _set(home, "voice_reply.enabled", "false")
    assert _named(capsys.readouterr().err) == ["voice_reply.enabled"]


def test_control_channel_presets_of_the_registry_is_named(home: Path, capsys) -> None:
    # The New Channel dialog reads the overlay's list over config.json's.
    _files(home, {"channel_presets": ["a"]}, {"channel_presets": ["overlay"]})
    capsys.readouterr()
    _set(home, "channel_presets", '["saved"]')
    assert _named(capsys.readouterr().err) == ["channel_presets"]
    assert _stored(home, "channel_presets") == ["saved"]
    _run(home, "get", "channel_presets", None)
    assert json.loads(capsys.readouterr().out) == ["overlay"]


def test_control_modelled_leaf_is_named(home: Path, capsys) -> None:
    _files(home, {}, {"agent": {"log_level": "DEBUG"}})
    capsys.readouterr()
    _set(home, "agent.log_level", "WARNING")
    assert _named(capsys.readouterr().err) == ["agent.log_level"]


def test_control_overlay_scalar_at_a_modelled_section_is_named(home: Path, capsys) -> None:
    # The section loads its defaults under the scalar: config get shows the default, not DEBUG.
    default = KiroCrewConfig().agent.log_level
    assert default != "DEBUG"
    _files(home, {}, {"agent": "off"})
    capsys.readouterr()
    _set(home, "agent.log_level", "DEBUG")
    assert _named(capsys.readouterr().err) == ["agent"]
    _run(home, "get", "agent.log_level", None)
    assert capsys.readouterr().out.split() == [default]


def test_control_legacy_wechat_section_with_no_wecom_is_named(home: Path, capsys) -> None:
    # With no wecom section in either file the loader reads wechat from the merged document.
    _files(home, {"wechat": {"enabled": False}}, {"wechat": {"enabled": False}})
    capsys.readouterr()
    _set(home, "wechat.enabled", "true")
    assert _named(capsys.readouterr().err) == ["wechat.enabled"]


def test_control_slack_dm_activation_read_in_its_section_is_named(home: Path, capsys) -> None:
    _files(home, {}, {"slack": {"dm_activation": "always"}})
    capsys.readouterr()
    _set(home, "slack.dm_activation", "mention")
    assert _named(capsys.readouterr().err) == ["slack.dm_activation"]


def test_control_config_get_shows_the_value_just_written_for_a_key_no_reader_takes(
    home: Path, capsys
) -> None:
    _files(home, {"made_up_flag": True}, {"made_up_flag": True})
    _set(home, "made_up_flag", "false")
    capsys.readouterr()
    _run(home, "get", "made_up_flag", None)
    assert capsys.readouterr().out.split() == ["False"]
