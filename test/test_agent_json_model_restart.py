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


def _models(agents_dir: Path) -> dict[str, str]:
    return {
        stem: json.loads((agents_dir / f"{stem}.json").read_text(encoding="utf-8"))["model"]
        for stem in _STEMS
    }


def _new_chat_model() -> str:
    return resolve_effective_model(KiroCrewConfig.load(), "kirocrew")


def test_agent_json_model_survives_the_restart_rebuild(agents_dir: Path) -> None:
    _write_overrides(json.dumps({"model": _PICK}))
    agent.rebuild_agent_config()
    assert agent_state.get_model_managed("kirocrew") is True

    seen = [(_models(agents_dir), _new_chat_model())]
    for _restart in range(2):
        agent.rebuild_agent_config()
        seen.append((_models(agents_dir), _new_chat_model()))

    assert seen == [(dict.fromkeys(_STEMS, _PICK), _PICK)] * 3


def test_a_torn_agent_json_keeps_the_model_and_a_removed_one_brings_auto_back(
    agents_dir: Path,
) -> None:
    overrides = _write_overrides(json.dumps({"model": _PICK}))
    agent.rebuild_agent_config()

    _write_overrides('{"model": "claude-ha')
    # The rest of the refresh goes on: a field it owns is put right.
    main = agents_dir / "kirocrew.json"
    spec = json.loads(main.read_text(encoding="utf-8"))
    main.write_text(json.dumps({**spec, "includeMcpJson": True}), encoding="utf-8")
    agent.rebuild_agent_config()
    assert _models(agents_dir) == dict.fromkeys(_STEMS, _PICK)
    assert json.loads(main.read_text(encoding="utf-8"))["includeMcpJson"] is False

    overrides.unlink()
    agent.rebuild_agent_config()
    assert _models(agents_dir) == dict.fromkeys(_STEMS, "auto")


def test_no_model_key_changes_nothing(agents_dir: Path) -> None:
    _write_overrides(json.dumps({"description": "mine"}))
    agent.rebuild_agent_config()
    before = (_models(agents_dir), _new_chat_model())
    agent.rebuild_agent_config()
    assert (_models(agents_dir), _new_chat_model()) == before


@pytest.mark.parametrize(
    ("written", "fork", "want"),
    [
        pytest.param("claude-opus-4.6-1m", False, "claude-opus-4.6", id="retired-name"),
        pytest.param(7, False, "auto", id="number"),
        pytest.param(["x"], False, "auto", id="list"),
        pytest.param(_PICK, True, "auto", id="fork"),
    ],
)
def test_what_a_refresh_takes_from_the_file(written: object, fork: bool, want: str) -> None:
    _write_overrides(json.dumps({"model": written}))
    agent_state.set_model_managed("kirocrew", True)
    config: dict = {"name": "kirocrew", "model": "claude-opus-4.8", "tools": []}
    agent._refresh_dynamic_fields(config, fork=fork)
    assert config["model"] == want


@pytest.mark.parametrize(("written", "want"), [("auto", "auto"), ("  ", "claude-opus-4.8")])
def test_auto_in_the_file_outranks_a_shipped_model_and_a_blank_does_not(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, written: str, want: str
) -> None:
    shipped = json.loads(agent._shipped_defaults().read_text(encoding="utf-8"))
    defaults = tmp_path / "defaults.json"
    defaults.write_text(json.dumps({**shipped, "model": "claude-opus-4.8"}), encoding="utf-8")
    monkeypatch.setattr(agent, "_shipped_defaults", lambda: defaults)
    _write_overrides(json.dumps({"model": written}))
    agent_state.set_model_managed("kirocrew", True)
    config: dict = {"name": "kirocrew", "model": _PICK, "tools": []}
    agent._refresh_dynamic_fields(config)
    assert config["model"] == want
