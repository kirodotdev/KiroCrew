"""scripts/gui-user-test/seed_home.py runs end to end on each path boot.sh calls it with."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

SEED_HOME_PY = Path(__file__).resolve().parents[2] / "scripts" / "gui-user-test" / "seed_home.py"


def _run_seed_home(*argv: str) -> int | str:
    """``main(argv)``'s exit code, or the exception it raised, named, for the assertion."""
    spec = importlib.util.spec_from_file_location("gui_seed_home_main", SEED_HOME_PY)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    try:
        return module.main(list(argv))
    except Exception as exc:  # the outcome under test, reported as a value
        return f"{type(exc).__name__}: {exc}"


def test_a_plain_seed_run_onboards_the_home_and_adds_the_members(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "gui-home"
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    project = tmp_path / "sample-project"
    project.mkdir()

    outcome = _run_seed_home(
        "--fixture", "rich", "--member", "sample-member", "--project", str(project)
    )

    assert outcome == 0
    cfg = json.loads((home / "config.json").read_text(encoding="utf-8"))
    assert cfg["dashboard"]["onboarded"] is True
    assert cfg["import_onboarded"] is True
    assert "sample-member" in cfg["agents"]


def test_the_fake_kas_engine_root_is_written_under_the_given_directory(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    outcome = _run_seed_home("--fake-kas-engine-root", str(tmp_path / "kas-engine"))

    assert outcome == 0
    printed = Path(capsys.readouterr().out.strip())
    assert printed.is_relative_to(tmp_path / "kas-engine")
    assert printed.is_dir()
