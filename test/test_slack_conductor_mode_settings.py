"""``slack.conductor_mode`` on Settings > Slack: its save, its pins and code channels.

The basic "Always use conductor mode". Code channels follow it once it
is set, else the earlier ``slack.code_channel_defaults.conductor_mode``; a
``config.local.json`` pin of either key wins as on main: the toggle is refused a
save, and the earlier key's pin decides code channels over any ``config.json`` value.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path

import pytest
from test_slack_code_settings import _call, _stored, _with_slack, env, loader  # noqa: F401


@pytest.fixture(autouse=True)
def _keep_remembered_agent(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    # The GET reads ``crew_mode.crew_mode_agent(cfg)``, which remembers it.
    from kiro_crew import crew_mode

    _floor_monkeypatch.setattr(crew_mode, "_configured", crew_mode._configured)


@pytest.fixture
def overlay(env: dict) -> Iterator[Path]:  # noqa: F811
    path = loader.config_local_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    yield path
    path.unlink(missing_ok=True)


def test_saves_true_and_false_and_reads_unset_as_none(env: dict) -> None:  # noqa: F811
    _, body = _call(env, "GET")
    assert body["conductor_mode"] is None and body["conductor_mode_overlay_state"] == "absent"
    for value in (True, False):
        status, res = _call(env, "PUT", {"conductor_mode": value})
        assert status == 200, res
        assert _stored(env)["conductor_mode"] is value


@pytest.mark.parametrize("raw", ["true", 1, None])
def test_anything_but_a_boolean_is_refused(env: dict, raw: object) -> None:  # noqa: F811
    status, res = _call(env, "PUT", {"conductor_mode": raw})
    assert status == 400 and "conductor_mode must be a boolean" in res["error"]


def test_an_explicit_off_wins_over_the_earlier_key_for_code_channels(
    env: dict,  # noqa: F811
) -> None:
    _with_slack(env, {"conductor_mode": False, "code_channel_defaults": {"conductor_mode": True}})
    _, body = _call(env, "GET")
    assert body["code_channel_effective"]["agent_source"] != "conductor"


@pytest.mark.parametrize(
    "pin",
    [
        {"slack": {"conductor_mode": True}},
        {"slack": {"code_channel_defaults": {"conductor_mode": True}}},
    ],
)
def test_a_pin_of_either_key_refuses_the_save(
    env: dict, overlay: Path, pin: dict  # noqa: F811
) -> None:
    overlay.write_text(json.dumps(pin), encoding="utf-8")
    status, res = _call(env, "PUT", {"conductor_mode": False})
    assert status == 409 and "config.local.json" in res["error"]
    assert not env["cfg"].exists() or "conductor_mode" not in _stored(env)
    overlay.write_text("{ torn", encoding="utf-8")
    status, res = _call(env, "PUT", {"conductor_mode": False})
    assert status == 409 and "cannot be read" in res["error"]


def test_the_earlier_keys_pin_beats_a_config_json_value_for_code_channels(
    env: dict, overlay: Path  # noqa: F811
) -> None:
    _with_slack(env, {"conductor_mode": False})
    overlay.write_text(
        json.dumps({"slack": {"code_channel_defaults": {"conductor_mode": True}}}),
        encoding="utf-8",
    )
    _, body = _call(env, "GET")
    assert body["code_channel_conductor_mode_overlay_state"] == "pinned"
    assert body["code_channel_effective"]["agent_source"] == "conductor"


def test_turning_it_off_alone_judges_a_missing_stored_agent(env: dict) -> None:  # noqa: F811
    # The stored agent runs again once the switch is off, so a gone one is refused,
    # as the earlier key's off is; turning it on never judges the agent it overrides.
    _with_slack(env, {"conductor_mode": True, "code_channel_defaults": {"agent": "ghost"}})
    status, res = _call(env, "PUT", {"conductor_mode": False})
    assert status == 400 and "'ghost' not found" in res["error"]
    assert _stored(env)["conductor_mode"] is True
    _with_slack(env, {"code_channel_defaults": {"agent": "ghost"}})
    assert _call(env, "PUT", {"conductor_mode": True})[0] == 200
