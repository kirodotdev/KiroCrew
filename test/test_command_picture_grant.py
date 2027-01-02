"""``command_picture`` asks nobody on a default spec written before it shipped."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from test_guide_server import _seed, _spec, agents_dir, rebuildable  # noqa: F401

from kiro_crew import agent
from kiro_crew import command_picture_grant as picture_grant
from kiro_crew.agent_files import AGENT_FILENAME
from kiro_crew.agent_materialization import guide_platform

CARD = "@kirocrew-mate/decision_card"
PICTURE = "@kirocrew-mate/command_picture"


def _older_install(directory: Path, *dropped: str) -> None:
    """A spec that took the mate set from a build without ``command_picture``."""
    _seed({"agents": {"default": {"kiro_agent": "kirocrew"}}})
    agent.rebuild_agent_config()
    old = _spec(directory, AGENT_FILENAME)
    assert PICTURE in old["allowedTools"]
    _save(directory, old, PICTURE, *dropped)
    assert (agent.config_dir() / guide_platform.MATE_GRANT_MARKER).exists()
    (agent.config_dir() / picture_grant.PICTURE_GRANT_MARKER).unlink()


def _save(directory: Path, spec: dict[str, Any], *dropped: str) -> None:
    spec["allowedTools"] = [t for t in spec["allowedTools"] if t not in dropped]
    (directory / AGENT_FILENAME).write_text(json.dumps(spec), encoding="utf-8")


def test_an_older_default_spec_gains_the_grant_once(rebuildable: Path) -> None:  # noqa: F811
    _older_install(rebuildable)
    agent.rebuild_agent_config()
    upgraded = _spec(rebuildable, AGENT_FILENAME)
    assert upgraded["allowedTools"].count(PICTURE) == 1
    # The user then takes it off: it stays off.
    _save(rebuildable, upgraded, PICTURE)
    agent.rebuild_agent_config()
    assert PICTURE not in _spec(rebuildable, AGENT_FILENAME)["allowedTools"]


def test_a_user_who_removed_the_card_grant_gains_nothing(rebuildable: Path) -> None:  # noqa: F811
    _older_install(rebuildable, CARD)
    agent.rebuild_agent_config()
    allowed = _spec(rebuildable, AGENT_FILENAME)["allowedTools"]
    assert CARD not in allowed and PICTURE not in allowed


def test_a_spec_without_the_server_keeps_the_grant_for_later(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    (agent.config_dir() / picture_grant.PICTURE_GRANT_MARKER).unlink(missing_ok=True)
    audited: list[dict[str, Any]] = []

    class _Sel:
        def log_api_access(self, **kwargs: Any) -> None:
            audited.append(kwargs)

    monkeypatch.setattr(agent, "sel", lambda: _Sel())
    config: dict[str, Any] = {"mcpServers": {}, "allowedTools": [CARD]}
    assert picture_grant.grant_command_picture_once(config, fresh_install=False) is False
    assert config["allowedTools"] == [CARD] and not audited
    config["mcpServers"]["kirocrew-mate"] = {}
    assert picture_grant.grant_command_picture_once(config, fresh_install=False) is True
    assert config["allowedTools"] == [CARD, PICTURE]
    (event,) = audited
    assert event["operation"] == "mcp_tools_added" and PICTURE in event["resources"]
