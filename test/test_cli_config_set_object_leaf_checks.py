"""`config set` holds a leaf inside an object to the value checks of its dotted key.

`config set agent '{"chat_runtime_sharing_max_sessions": "nope"}'` was confirmed and the
loader then kept the default, while `config set agent.chat_runtime_sharing_max_sessions nope`
is refused. The declared type, `stt.threads`, `agent.acp_failover`, the slack keys written
from outside their section and the two administrator pins were each read at the dotted key only.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from unittest.mock import patch

import pytest


def _run(home: Path, key: str, value: str, *, local: bool) -> int:
    """Run ``config set`` and return its exit code (0 when the command returns)."""
    from kiro_crew.cli_config import _config_cmd

    args = argparse.Namespace(config_action="set", key=key, value=value, file=None, local=local)
    with (
        patch("kiro_crew.cli_config.config_path", return_value=home / "config.json"),
        patch("kiro_crew.cli_config.config_local_path", return_value=home / "config.local.json"),
        patch("kiro_crew.config.loader.config_dir", return_value=home),
        patch("kiro_crew.cli_config.sel"),
    ):
        try:
            _config_cmd(args)
        except SystemExit as exc:
            return int(exc.code) if isinstance(exc.code, int) else 1
    return 0


def _home(tmp_path: Path) -> Path:
    home = tmp_path / ".kirocrew"
    home.mkdir()
    (home / "config.json").write_text(json.dumps({"agent": {"sandbox": "auto"}}), encoding="utf-8")
    return home


_TAILNET = "kiro_crew.dashboard.tailnet"


def _inside(key: str, leaf: str, value: object) -> str:
    """The JSON object that writes *value* at *leaf* when it is set at *key* above it."""
    for name in reversed(leaf[len(key) + 1 :].split(".")):
        value = {name: value}
    return json.dumps(value)


@pytest.mark.parametrize("local", [False, True], ids=["base", "local"])
@pytest.mark.parametrize(
    ("key", "leaf", "typed", "value"),
    [
        ("agent", "agent.chat_runtime_sharing_max_sessions", "nope", "nope"),
        ("agent", "agent.chat_runtime_sharing_max_sessions", "true", True),
        ("agent", "agent.streaming", "maybe", "maybe"),
        ("agent", "agent.role_models", "fast", "fast"),
        ("dashboard", "dashboard.terminal.max_sessions", "nope", "nope"),
        ("dashboard.terminal", "dashboard.terminal.max_sessions", "1.5", 1.5),
        ("stt", "stt.threads", "banana", "banana"),
        ("stt", "stt.threads", "true", True),
        ("agent", "agent.acp_failover", '{"enabled": "maybe"}', {"enabled": "maybe"}),
        ("agent", "agent.acp_failover", "7", 7),
        ("slack", "slack.dm_activation", "zzz", "zzz"),
        ("slack", "slack.observe_max_messages", "nope", "nope"),
    ],
)
def test_a_leaf_its_dotted_key_refuses_is_refused_inside_an_object(
    tmp_path: Path, capsys, key: str, leaf: str, typed: str, value: object, local: bool
) -> None:
    home = _home(tmp_path)
    before = (home / "config.json").read_bytes()

    assert _run(home, key, _inside(key, leaf, value), local=local) == 1
    object_err = capsys.readouterr().err
    assert (home / "config.json").read_bytes() == before
    assert not (home / "config.local.json").exists()
    assert _run(home, leaf, typed, local=local) == 1
    assert capsys.readouterr().err == object_err
    assert object_err.startswith(f"❌ {leaf}: ") and object_err.count("\n") == 1


@pytest.mark.parametrize("local", [False, True], ids=["base", "local"])
def test_a_string_or_list_leaf_is_refused_by_its_declared_type(
    tmp_path: Path, capsys, local: bool
) -> None:
    """The dotted key's extra lines are about a bare word, which an object does not hold."""
    home = _home(tmp_path)
    before = (home / "config.json").read_bytes()

    assert _run(home, "dashboard", '{"terminal": {"shell": 7}}', local=local) == 1
    object_err = capsys.readouterr().err
    assert object_err == "❌ dashboard.terminal.shell: expected string, got int\n"
    assert _run(home, "stt", '{"transcribe_languages": "en"}', local=local) == 1
    assert capsys.readouterr().err == "❌ stt.transcribe_languages: expected array, got str\n"
    assert (home / "config.json").read_bytes() == before
    assert not (home / "config.local.json").exists()
    assert _run(home, "dashboard.terminal.shell", "7", local=local) == 1
    assert capsys.readouterr().err.splitlines(keepends=True)[0] == object_err


@pytest.mark.parametrize("local", [False, True], ids=["base", "local"])
@pytest.mark.parametrize(
    ("key", "leaf", "pin"),
    [
        ("telemetry", "telemetry.beacon_enabled", "kiro_crew.beacon"),
        ("dashboard", "dashboard.tailscale.enabled", _TAILNET),
        ("dashboard.tailscale", "dashboard.tailscale.trust_identity", _TAILNET),
        ("dashboard.shared_crew", "dashboard.shared_crew.tailnet_direct", _TAILNET),
    ],
)
def test_a_setting_an_administrator_pinned_off_is_refused_inside_an_object(
    tmp_path: Path, capsys, monkeypatch, key: str, leaf: str, pin: str, local: bool
) -> None:
    """Only the enable direction: the same object with ``false`` is written, unasked."""
    home = _home(tmp_path)
    before = (home / "config.json").read_bytes()
    tool = "config_set_cli_tailnet" if pin == _TAILNET else "config_set_cli"
    asked: list[dict] = []
    monkeypatch.setattr(f"{pin}.is_governance_pinned_off", lambda **kw: asked.append(kw) or True)

    assert _run(home, key, _inside(key, leaf, True), local=local) == 1
    object_err = capsys.readouterr().err
    assert (home / "config.json").read_bytes() == before
    assert not (home / "config.local.json").exists()
    assert _run(home, leaf, "true", local=local) == 1
    assert capsys.readouterr().err == object_err
    assert "pinned OFF by your administrator" in object_err
    assert asked == [{"audit_tool": tool}, {"audit_tool": tool}]
    assert _run(home, key, _inside(key, leaf, False), local=local) == 0
    assert len(asked) == 2


@pytest.mark.parametrize("local", [False, True], ids=["base", "local"])
def test_a_member_whose_name_holds_a_dot_is_one_name_and_not_a_path(
    tmp_path: Path, monkeypatch, local: bool
) -> None:
    """``{"tailscale.enabled": true}`` stores a member of that name, not the setting."""
    home = _home(tmp_path)
    asked: list[dict] = []
    monkeypatch.setattr(
        f"{_TAILNET}.is_governance_pinned_off", lambda **kw: asked.append(kw) or True
    )
    dashboard = {
        "tailscale.enabled": True,
        "terminal.max_sessions": "nope",
        "terminal.external_app": "zzz",
    }

    assert _run(home, "dashboard", json.dumps(dashboard), local=local) == 0
    assert asked == []
    stored = json.loads((home / ("config.local.json" if local else "config.json")).read_text())
    assert stored["dashboard"] == dashboard


@pytest.mark.parametrize("local", [False, True], ids=["base", "local"])
def test_a_leaf_its_dotted_key_accepts_is_stored_as_that_key_stores_it(
    tmp_path: Path, local: bool
) -> None:
    home = _home(tmp_path)
    agent = {
        "chat_runtime_sharing_max_sessions": 3,
        "session_start_concurrency": "auto",
        "acp_failover": {"enabled": False},
        "streaming": None,
    }
    slack = {"dm_activation": "observe", "observe_ttl_hours": 1.5}

    assert _run(home, "stt", '{"threads": "AUTO", "polish": true}', local=local) == 0
    assert _run(home, "agent", json.dumps(agent), local=local) == 0
    assert _run(home, "slack", json.dumps(slack), local=local) == 0
    stored = json.loads((home / ("config.local.json" if local else "config.json")).read_text())
    assert stored["stt"] == {"threads": 0, "polish": True}
    assert stored["agent"] == agent
    assert stored["slack"] == slack
