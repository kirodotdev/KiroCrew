"""`config set` refuses a knowledge extraction or wake judge model id Settings refuses.

The installer copies `knowledge.extraction_model` into the knowledge agent's
spec as written, and the decision gate scrubs a wake judge pin outside the
bare-id grammar, so the CLI holds both to the Settings spec's type, length bound
and pattern instead of storing them. The other model pins keep taking any id,
except the chat picker's ``auto:jev`` entry, which Settings refuses too.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from unittest.mock import patch

import pytest


def _run(config_dir: Path, key: str, value: str, *, local: bool = False) -> None:
    from kiro_crew.cli_config import _config_cmd

    args = argparse.Namespace(config_action="set", key=key, value=value, file=None, local=local)
    with (
        patch("kiro_crew.cli_config.config_path", return_value=config_dir / "config.json"),
        patch(
            "kiro_crew.cli_config.config_local_path",
            return_value=config_dir / "config.local.json",
        ),
        patch("kiro_crew.config.loader.config_dir", return_value=config_dir),
        patch("kiro_crew.cli_config.sel"),
    ):
        _config_cmd(args)


def _config(tmp_path: Path) -> Path:
    config_dir = tmp_path / ".kirocrew"
    config_dir.mkdir()
    (config_dir / "config.json").write_text(
        json.dumps({"knowledge": {"extraction_model": "auto"}}), encoding="utf-8"
    )
    return config_dir


def _saved(config_dir: Path) -> dict:
    return json.loads((config_dir / "config.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("local", [False, True])
@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("knowledge.extraction_model", "provider//model;x"),
        ("knowledge.extraction_model", "my model"),
        ("knowledge.extraction_model", "m" * 65),
        ("knowledge", '{"extraction_model": "provider//model;x"}'),
    ],
)
def test_malformed_extraction_model_is_refused(
    tmp_path: Path, capsys, key: str, value: str, local: bool
) -> None:
    config_dir = _config(tmp_path)

    with pytest.raises(SystemExit) as exc:
        _run(config_dir, key, value, local=local)

    assert exc.value.code == 1
    assert f"{key}:" in capsys.readouterr().err
    assert _saved(config_dir)["knowledge"]["extraction_model"] == "auto"
    assert not (config_dir / "config.local.json").exists()


@pytest.mark.parametrize(
    ("key", "value", "stored"),
    [
        ("knowledge.extraction_model", "model-x-1.5", "model-x-1.5"),
        ("knowledge.extraction_model", "openrouter/model-x", "openrouter/model-x"),
        ("knowledge.extraction_model", "auto", "auto"),
        ("knowledge.extraction_model", "", ""),
        ("knowledge", '{"extraction_model": "model-x-1.5"}', "model-x-1.5"),
    ],
)
def test_well_formed_extraction_model_is_written(
    tmp_path: Path, key: str, value: str, stored: str
) -> None:
    config_dir = _config(tmp_path)

    _run(config_dir, key, value)

    assert _saved(config_dir)["knowledge"]["extraction_model"] == stored


@pytest.mark.parametrize("local", [False, True])
@pytest.mark.parametrize(
    ("key", "value"),
    [
        # The 1M-window suffix a Claude session advertises; the judge picker lists it.
        ("decisions.nudge_wake.llm_model", "example-model[1m]"),
        ("decisions.nudge_wake.llm_model", "example-provider/example-model"),
        ("decisions", '{"nudge_wake": {"llm_model": "-example-model"}}'),
    ],
)
def test_a_wake_judge_pin_the_decision_gate_scrubs_is_refused(
    tmp_path: Path, capsys, key: str, value: str, local: bool
) -> None:
    """Every judge decision on such a pin is scrubbed, so no quiet verdict holds a wake."""
    config_dir = _config(tmp_path)

    with pytest.raises(SystemExit) as exc:
        _run(config_dir, key, value, local=local)

    assert exc.value.code == 1
    assert f"{key}:" in capsys.readouterr().err
    assert "decisions" not in _saved(config_dir)
    assert not (config_dir / "config.local.json").exists()


@pytest.mark.parametrize("local", [False, True])
@pytest.mark.parametrize(
    ("key", "value", "got"),
    [
        ("decisions", '{"nudge_wake": {"llm_model": 123}}', "int"),
        ("decisions.nudge_wake", '{"llm_model": true}', "boolean"),
        ("knowledge", '{"extraction_model": 7}', "int"),
    ],
)
def test_a_model_pin_that_is_not_text_is_refused_inside_an_object(
    tmp_path: Path, capsys, key: str, value: str, got: str, local: bool
) -> None:
    """Settings takes only a string at either pin, and a leaf inside an object is held to
    its declared type as the dotted key is."""
    config_dir = _config(tmp_path)
    pin = "knowledge.extraction_model" if key == "knowledge" else "decisions.nudge_wake.llm_model"

    with pytest.raises(SystemExit) as exc:
        _run(config_dir, key, value, local=local)

    assert exc.value.code == 1
    assert capsys.readouterr().err == f"❌ {pin}: expected string, got {got}\n"
    saved = _saved(config_dir)
    assert saved["knowledge"]["extraction_model"] == "auto"
    assert "decisions" not in saved
    assert not (config_dir / "config.local.json").exists()


def test_a_bare_wake_judge_pin_is_written(tmp_path: Path) -> None:
    config_dir = _config(tmp_path)

    _run(config_dir, "decisions.nudge_wake.llm_model", "example-model")

    assert _saved(config_dir)["decisions"]["nudge_wake"]["llm_model"] == "example-model"


def test_another_model_pin_takes_an_id_no_catalog_claims(tmp_path: Path) -> None:
    config_dir = _config(tmp_path)

    _run(config_dir, "agent.model", "us.vendor.model-x-v1:0")

    assert _saved(config_dir)["agent"]["model"] == "us.vendor.model-x-v1:0"


@pytest.mark.parametrize("local", [False, True])
@pytest.mark.parametrize(
    ("key", "value", "leaf"),
    [
        ("agent.model", "auto:jev", "agent.model"),
        ("agent.model", " auto:jev ", "agent.model"),
        ("agent.model", "AUTO:JEV", "agent.model"),
        ("agent.role_models", '{"background": "auto:jev"}', "agent.role_models.background"),
        ("agent", '{"model": "auto:jev"}', "agent.model"),
        ("agent", '{"role_models": {"subagent": "auto:jev"}}', "agent.role_models.subagent"),
        ("agents.default.model", "auto:jev", "agents.default.model"),
        ("agents", '{"default": {"model": "auto:jev"}}', "agents.default.model"),
    ],
)
def test_the_decision_model_entry_is_refused_as_a_model_pin(
    tmp_path: Path, capsys, key: str, value: str, leaf: str, local: bool
) -> None:
    config_dir = _config(tmp_path)
    _run(config_dir, "agent.model", "auto")
    before = (config_dir / "config.json").read_bytes()

    with pytest.raises(SystemExit) as exc:
        _run(config_dir, key, value, local=local)

    assert exc.value.code == 1
    assert f"{leaf}: auto:jev is the chat picker's Auto (decision model) entry" in (
        capsys.readouterr().err
    )
    assert (config_dir / "config.json").read_bytes() == before
    assert not (config_dir / "config.local.json").exists()


def test_the_refused_entry_is_the_chat_pickers_sentinel() -> None:
    from kiro_crew.cli_config_settings_checks import _JEV_ROUTE_MODEL
    from kiro_crew.dashboard.chat_handlers import JEV_ROUTE_MODEL

    assert _JEV_ROUTE_MODEL == JEV_ROUTE_MODEL


@pytest.mark.parametrize(
    ("key", "value", "path", "stored"),
    [
        ("agent.model", "auto", "agent.model", "auto"),
        ("agent.model", "model-x-1.5", "agent.model", "model-x-1.5"),
        ("agent.model", "openrouter/model-x", "agent.model", "openrouter/model-x"),
        (
            "agent.role_models",
            '{"background": "model-x-1.5"}',
            "agent.role_models.background",
            "model-x-1.5",
        ),
        (
            "agents.default.model",
            "openrouter/model-x",
            "agents.default.model",
            "openrouter/model-x",
        ),
    ],
)
def test_auto_and_real_ids_are_still_written_to_model_pins(
    tmp_path: Path, key: str, value: str, path: str, stored: str
) -> None:
    config_dir = _config(tmp_path)

    _run(config_dir, key, value)

    leaf: object = _saved(config_dir)
    for name in path.split("."):
        assert isinstance(leaf, dict)
        leaf = leaf[name]
    assert leaf == stored
