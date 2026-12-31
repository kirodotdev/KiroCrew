"""The model in the operator's ``agent.json`` survives the rebuild every gateway start runs."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from agent_helpers import _pinned_kiro_cli_version  # noqa: F401 -- autouse fixture

from kiro_crew import agent, agent_state
from kiro_crew.config import config_dir
from kiro_crew.config.loader import KiroCrewConfig, resolve_effective_model

_PICK = "claude-haiku-4.5"
_STEMS = ("kirocrew", "kirocrew-worker", "kirocrew-conductor")


@pytest.fixture
def agents_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "agents"
    path.mkdir()
    monkeypatch.setattr(agent, "kiro_agents_dir_path", lambda: path)
    monkeypatch.setattr("kiro_crew.config.loader.kiro_agents_dir", lambda: path)
    monkeypatch.setattr(agent, "_decline_shared_agent_home", lambda **_k: None)
    return path


def _write_overrides(text: str) -> Path:
    path = config_dir() / "agent.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _rebuilt(agents_dir: Path) -> tuple[dict[str, str], str]:
    """Each agent's model after one rebuild, and the one a new chat gets."""
    agent.rebuild_agent_config()
    specs = {s: json.loads((agents_dir / f"{s}.json").read_text(encoding="utf-8")) for s in _STEMS}
    new_chat = resolve_effective_model(KiroCrewConfig.load(), "kirocrew")
    return {stem: spec["model"] for stem, spec in specs.items()}, new_chat


def test_the_model_survives_a_restart_and_a_torn_file_until_the_file_is_gone(agents_dir) -> None:
    kept = (dict.fromkeys(_STEMS, _PICK), _PICK)
    overrides = _write_overrides(json.dumps({"model": _PICK}))
    assert [_rebuilt(agents_dir) for _start in range(3)] == [kept] * 3

    # Cut off, the file holds the model, and the rest of the refresh goes on.
    _write_overrides('{"model": "claude-ha')
    main = agents_dir / "kirocrew.json"
    spec = json.loads(main.read_text(encoding="utf-8"))
    main.write_text(json.dumps({**spec, "includeMcpJson": True}), encoding="utf-8")
    assert _rebuilt(agents_dir) == kept
    assert json.loads(main.read_text(encoding="utf-8"))["includeMcpJson"] is False

    overrides.unlink()
    assert _rebuilt(agents_dir) == (dict.fromkeys(_STEMS, "auto"), "")


def test_a_file_without_a_model_changes_nothing(agents_dir) -> None:
    _write_overrides(json.dumps({"description": "mine"}))
    assert _rebuilt(agents_dir) == _rebuilt(agents_dir)


@pytest.mark.parametrize(
    ("written", "fork", "shipped", "want"),
    [
        pytest.param("auto", False, "claude-opus-4.8", "auto", id="auto-counts"),
        pytest.param("  ", False, "claude-opus-4.8", "claude-opus-4.8", id="blank"),
        pytest.param(7, False, "claude-opus-4.8", "claude-opus-4.8", id="number"),
        pytest.param("claude-opus-4.6-1m", False, None, "claude-opus-4.6", id="retired-name"),
        pytest.param(_PICK, True, None, "auto", id="fork"),
    ],
)
def test_what_a_refresh_takes(tmp_path, monkeypatch, written, fork, shipped, want) -> None:
    defaults = json.loads(agent._shipped_defaults().read_text(encoding="utf-8"))
    path = tmp_path / "defaults.json"
    path.write_text(json.dumps({**defaults, "model": shipped}), encoding="utf-8")
    monkeypatch.setattr(agent, "_shipped_defaults", lambda: path)
    _write_overrides(json.dumps({"model": written}))
    agent_state.set_model_managed("kirocrew", True)
    config: dict = {"name": "kirocrew", "model": "claude-sonnet-5", "tools": []}
    agent._refresh_dynamic_fields(config, fork=fork)
    assert config["model"] == want
