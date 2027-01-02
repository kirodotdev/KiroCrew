"""A config file nested too deep to parse gets each reader's answer for a damaged file.

``json.loads`` raises ``RecursionError`` for such a file, which is no ``ValueError``, so a reader
that handles a half-written file crashed on it. ``read_config_text`` and
``read_endorsed_config_text`` raise ``json.JSONDecodeError`` for it instead, so each reader, a new
one included, needs nothing of its own. ``test_config_json_bom`` pins that every reader of the two
files comes through them.
"""

from __future__ import annotations

import argparse
import ast
import asyncio
import json
from pathlib import Path

import pytest

import kiro_crew
from kiro_crew.config import loader_locations
from kiro_crew.config.paths import config_dir

DEPTH = 200_000
TOO_DEEP = '{"agent": ' + "[" * DEPTH + "]" * DEPTH + "}"
HALF = '{"agent": {"apps_tru'


def _preflight(home: Path) -> object:
    from kiro_crew.dashboard.handlers import security_trusted_apps

    return asyncio.run(security_trusted_apps._preflight_agent_config_mutable())


def _call(module: str, name: str, *args: object, **kwargs: object):
    import importlib

    return lambda home: getattr(importlib.import_module(f"kiro_crew.{module}"), name)(
        *args, **kwargs
    )


READERS = {
    "the pin check": _call("agent_spec_pin_ops", "_refuse_overlay_owned_pin", "a", "b"),
    "the app adoption marks": _call("apps.builtin_adoption_state", "_base_agent_raw"),
    "the default installs": _call("apps.default_installs", "_applied_names"),
    "an uninstall's check": _call("apps.manager_uninstall", "trust_grant_removal_blocked", "a"),
    "an uninstall's revoke": _call("apps.manager_uninstall", "_drop_trust_grant", "a"),
    "an app's grant": _call("apps.manager_uninstall", "_has_trust_grant", "a"),
    "an app's repository": _call("apps.manager_uninstall", "_trust_grant_repository", "a"),
    "an app's local grant": _call("apps.manager_uninstall", "_trust_grant_local", "a"),
    "the approval window": _call("channel", "_written_approval_window"),
    "the shared crew": _call("config.sections_shared_crew", "load_shared_crew_config"),
    "the computer use switch": _call("dashboard.handlers.computer_use", "_read_state_strict"),
    "the computer use limits": _call("dashboard.handlers.computer_use", "_read_config_strict"),
    "the MCP gateway overlay": _call(
        "dashboard.handlers.mcp_gateway_routes", "_local_overlay_section"
    ),
    "the trust overlay": _call(
        "dashboard.handlers.security_trusted_apps", "_overlay_owned_trust_settings"
    ),
    "the trust preflight": _preflight,
    "a Weixin save": _call(
        "dashboard.handlers.weixin_qr", "_stage_weixin_config", account_id="a", base_url=""
    ),
    "the Slack code overlay": _call("dashboard.slack_code_settings", "_overlay_doc"),
    "the share census": _call("mcp_gateway.auto_share", "_overlay_section"),
    "the tool rules": _call("platform.governance", "_config_files_state"),
    "the sandbox's read-only paths": _call("sandbox_tiers", "configured_readonly_layer"),
    "the service's launchers": lambda home: _call(
        "service.inherited_env", "_configured_launcher_dirs", home / ".env", "someone", "/home/x"
    )(home),
    "the task runner switch": _call("taskrunner_switch", "_switch_written"),
    "the agent spec": lambda home: _call("agent", "_load_json", home / "config.json")(home),
    "the config editor": _call("cli_config", "_read_base"),
}


def _answer(reader, home: Path, text: str) -> object:
    """What *reader* does with both files saying *text*: its answer, or the error it raises."""
    for name in ("config.json", "config.local.json", "computer_use.json"):
        (home / name).write_text(text, encoding="utf-8")
    from kiro_crew.config import loader

    loader._invalidate_config_cache()
    try:
        return reader(home)
    except Exception as exc:
        return type(exc)


@pytest.fixture
def home(monkeypatch) -> Path:
    monkeypatch.setattr("kiro_crew.shared_crew.preview.preview_enabled", lambda: True)
    config_dir().mkdir(parents=True, exist_ok=True)
    return config_dir()


@pytest.mark.parametrize("name", READERS)
def test_too_deep_reads_as_half_written(home, name) -> None:
    half = _answer(READERS[name], home, HALF)

    deep = _answer(READERS[name], home, TOO_DEEP)

    # An error from the reason given may name the reason; the answer is the same one.
    if name == "an uninstall's check":
        assert "is unreadable" in str(half) and "is unreadable" in str(deep)
    else:
        assert deep == half
    assert deep is not RecursionError


def test_the_security_listing_goes_on_past_it(home, capsys) -> None:
    from kiro_crew import cli_commands_security

    (home / "config.json").write_text(TOO_DEEP, encoding="utf-8")

    cli_commands_security._security(argparse.Namespace(sec_action="deny-list"))

    assert "Could not read user-configured deny patterns" in capsys.readouterr().out


def test_the_editor_still_opens_a_file_nested_too_deep(home) -> None:
    """``kirocrew config edit`` is how the owner repairs such a file."""
    from kiro_crew import cli_config

    (home / "config.json").write_text(TOO_DEEP, encoding="utf-8")

    assert cli_config._read_config_for_edit() == TOO_DEEP


def test_a_spec_is_not_rebuilt_without_the_settings(home) -> None:
    from kiro_crew import agent

    (home / "config.json").write_text(TOO_DEEP, encoding="utf-8")

    with pytest.raises(agent.CrewConfigUnreadable, match="fix its JSON"):
        agent._load_crew_config(home / "config.json")


@pytest.mark.parametrize("read", ["read_config_text", "read_endorsed_config_text"])
def test_the_reads_refuse_it_as_bad_json(home, read) -> None:
    path = home / "config.json"
    path.write_text(TOO_DEEP, encoding="utf-8")

    with pytest.raises(json.JSONDecodeError, match="Nested too deep"):
        getattr(loader_locations, read)(path)
    assert getattr(loader_locations, read)(path, any_depth=True) == TOO_DEEP
    path.write_text(HALF, encoding="utf-8")
    assert getattr(loader_locations, read)(path) == HALF, "any other fault is the reader's"


def test_a_read_at_any_depth_is_only_for_a_caller_that_answers_for_it() -> None:
    """``any_depth`` text handed straight to ``json.loads`` brings the crash back."""
    src = Path(kiro_crew.__file__).parent
    asked, offenders = set(), []
    for path in src.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        if "any_depth=True" not in text:
            continue
        asked.add(path.relative_to(src).as_posix())
        for node in ast.walk(ast.parse(text)):
            if isinstance(node, ast.Call) and getattr(node.func, "attr", "") == "loads":
                if "any_depth=True" in (ast.get_source_segment(text, node) or ""):
                    offenders.append(f"{path.name}:{node.lineno}")
    assert offenders == []
    assert asked == {
        "agent_parts/spec_build.py",
        "cli_config.py",
        "config/loader_document.py",
        "config/loader_locations.py",
        "config/loader_pipeline.py",
        "platform/governance.py",
    }, "a new caller must catch RecursionError where it parses; then name it here"
