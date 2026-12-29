"""`config set` refuses a name in ``agent.child_env_defaults`` the loader does not read.

The loader reads the map name by name (``CHILD_ENV_DEFAULT_NAMES``) and drops any other
name, so an object that holds one would be stored and reach no child. The command refuses
such an object, written at the map or at the section above it, and stores nothing. A name
the loader reads is saved as written, and the dotted key of another name answers
``Unknown key``.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from unittest.mock import patch

import pytest

from kiro_crew.config.sections import CHILD_ENV_DEFAULT_NAMES, coerce_child_env_defaults

NAMES = sorted(CHILD_ENV_DEFAULT_NAMES)
REFUSAL = "not a name the loader reads; names: " + ", ".join(NAMES)
COUNT = "37"
FILES = ("config.json", "config.local.json")
#: Names the loader does not read: another variable, a case variant, a padded name, an
#: empty name, a name that holds a dot.
NOT_NAMES = ["OMP_NUM_THREADS", "rayon_num_threads", "TOKIO_WORKER_THREADS ", "", "a.b"]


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


def _stored_maps(home: Path) -> list[object]:
    """Every ``agent.child_env_defaults`` the two files hold. The first load may rewrite
    config.json, so the files are read, never compared byte for byte."""
    held = []
    for name in FILES:
        if (home / name).exists():
            agent = json.loads((home / name).read_text(encoding="utf-8")).get("agent") or {}
            if "child_env_defaults" in agent:
                held.append(agent["child_env_defaults"])
    return held


@pytest.mark.parametrize("local", [False, True], ids=["base", "local"])
@pytest.mark.parametrize("name", NOT_NAMES)
def test_an_object_with_a_name_the_loader_does_not_read_is_refused_and_nothing_is_stored(
    tmp_path: Path, capsys, name: str, local: bool
) -> None:
    home = _home(tmp_path)
    written = {NAMES[0]: "4", name: COUNT}

    assert _run(home, "agent.child_env_defaults", json.dumps(written), local=local) == 1
    assert f"agent.child_env_defaults.{name}: {REFUSAL}" in capsys.readouterr().err
    assert _stored_maps(home) == []


def test_the_name_is_refused_inside_an_object_written_at_the_section(
    tmp_path: Path, capsys
) -> None:
    home = _home(tmp_path)

    written = {"child_env_defaults": {"OMP_NUM_THREADS": COUNT}}
    assert _run(home, "agent", json.dumps(written)) == 1
    assert f"agent: agent.child_env_defaults.OMP_NUM_THREADS: {REFUSAL}" in (
        capsys.readouterr().err
    )
    assert _stored_maps(home) == []


@pytest.mark.parametrize(
    "held",
    [COUNT, {"a": COUNT}, None, 37, True, [COUNT], ""],
    ids=[
        "a-digit-string",
        "an-object",
        "null",
        "a-number",
        "a-boolean",
        "a-list",
        "an-empty-string",
    ],
)
def test_a_name_the_loader_does_not_read_is_refused_whatever_it_holds(
    tmp_path: Path, capsys, held: object
) -> None:
    home = _home(tmp_path)

    assert _run(home, "agent.child_env_defaults", json.dumps({"OMP_NUM_THREADS": held})) == 1
    assert f"agent.child_env_defaults.OMP_NUM_THREADS: {REFUSAL}" in capsys.readouterr().err
    assert _stored_maps(home) == []


@pytest.mark.parametrize("local", [False, True], ids=["base", "local"])
@pytest.mark.parametrize("name", NAMES)
def test_control_a_name_the_loader_reads_is_saved_as_written_inside_an_object(
    tmp_path: Path, name: str, local: bool
) -> None:
    home = _home(tmp_path)

    written = {name: COUNT}
    assert _run(home, "agent.child_env_defaults", json.dumps(written), local=local) == 0
    stored = json.loads((home / FILES[local]).read_text(encoding="utf-8"))
    assert stored["agent"]["child_env_defaults"] == written


def test_control_the_dotted_key_of_a_name_the_loader_does_not_read_answers_unknown_key(
    tmp_path: Path, capsys
) -> None:
    home = _home(tmp_path)

    assert _run(home, "agent.child_env_defaults.OMP_NUM_THREADS", json.dumps(COUNT)) == 1
    assert "Unknown key: agent.child_env_defaults.OMP_NUM_THREADS" in capsys.readouterr().err
    assert _stored_maps(home) == []


def test_control_the_loader_reads_its_names_and_drops_another_name() -> None:
    read = coerce_child_env_defaults({NAMES[0]: COUNT, "OMP_NUM_THREADS": COUNT})

    assert read == {NAMES[0]: COUNT}
