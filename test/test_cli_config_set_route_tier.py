"""`config set` refuses a name in ``decisions.model_route`` that is not a tier the loader reads.

The loader reads the map tier by tier (``DECISION_MODEL_ROUTE_TIERS``) and drops any other
name, so an object that holds one would be stored and route nothing. The command refuses
such an object, written at the map or at the section above it, and stores nothing. A tier is
saved as written, and the dotted key of a name that is not a tier answers ``Unknown key``.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from unittest.mock import patch

import pytest

from kiro_crew.config.sections import DECISION_MODEL_ROUTE_TIERS, coerce_model_route

REFUSAL = "not a tier the loader reads; tiers: " + ", ".join(DECISION_MODEL_ROUTE_TIERS)
MODEL = "made-up-model"
FILES = ("config.json", "config.local.json")
#: Names the loader does not read: another word, a case variant, a padded tier, an empty
#: name, a name that holds a dot.
NOT_TIERS = ["hard", "Simple", "COMPLEX", "simple ", "", "a.b"]


def _run(home: Path, key: str, value: str, *, local: bool = False) -> int:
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


def _stored_text(home: Path) -> str:
    """What both files hold, as text. The command's first load may rewrite config.json."""
    return "".join(
        (home / name).read_text(encoding="utf-8") for name in FILES if (home / name).exists()
    )


@pytest.mark.parametrize("local", [False, True], ids=["base", "local"])
@pytest.mark.parametrize("name", NOT_TIERS)
def test_an_object_with_a_name_that_is_not_a_tier_is_refused_and_nothing_is_stored(
    tmp_path: Path, capsys, name: str, local: bool
) -> None:
    home = _home(tmp_path)
    written = {"simple": MODEL, name: MODEL}

    assert _run(home, "decisions.model_route", json.dumps(written), local=local) == 1
    assert f"decisions.model_route.{name}: {REFUSAL}" in capsys.readouterr().err
    assert MODEL not in _stored_text(home)


def test_the_name_is_refused_inside_an_object_written_at_the_section(
    tmp_path: Path, capsys
) -> None:
    home = _home(tmp_path)

    assert _run(home, "decisions", json.dumps({"model_route": {"hard": MODEL}})) == 1
    assert f"decisions: decisions.model_route.hard: {REFUSAL}" in capsys.readouterr().err
    assert MODEL not in _stored_text(home)


@pytest.mark.parametrize(
    "held",
    [{"simple": MODEL}, None, 7, True, [MODEL], ""],
    ids=["an-object", "null", "a-number", "a-boolean", "a-list", "an-empty-string"],
)
def test_a_name_that_is_not_a_tier_is_refused_whatever_it_holds(
    tmp_path: Path, capsys, held: object
) -> None:
    home = _home(tmp_path)

    assert _run(home, "decisions.model_route", json.dumps({"hard": held})) == 1
    assert f"decisions.model_route.hard: {REFUSAL}" in capsys.readouterr().err
    assert '"hard"' not in _stored_text(home)


@pytest.mark.parametrize("local", [False, True], ids=["base", "local"])
@pytest.mark.parametrize("tier", DECISION_MODEL_ROUTE_TIERS)
def test_control_a_tier_is_saved_as_written_inside_an_object(
    tmp_path: Path, tier: str, local: bool
) -> None:
    home = _home(tmp_path)

    assert _run(home, "decisions.model_route", json.dumps({tier: MODEL}), local=local) == 0
    stored = json.loads((home / FILES[local]).read_text(encoding="utf-8"))
    assert stored["decisions"]["model_route"] == {tier: MODEL}


def test_control_the_dotted_key_of_a_name_that_is_not_a_tier_answers_unknown_key(
    tmp_path: Path, capsys
) -> None:
    home = _home(tmp_path)

    assert _run(home, "decisions.model_route.hard", json.dumps(MODEL)) == 1
    assert "Unknown key: decisions.model_route.hard" in capsys.readouterr().err
    assert MODEL not in _stored_text(home)


def test_control_the_loader_reads_the_tiers_and_drops_another_name() -> None:
    read = coerce_model_route({"simple": MODEL, "hard": MODEL, "Simple": MODEL})

    assert read == {"simple": MODEL, "medium": "", "complex": ""}
    assert tuple(read) == DECISION_MODEL_ROUTE_TIERS
