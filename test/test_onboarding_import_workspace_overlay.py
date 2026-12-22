"""An imported workspace is checked against the ``config.local.json`` workspaces too.

``config.local.json`` deep-merges over ``config.json`` on every load, so its
``workspaces`` entries load beside the base's and win a shared name. A folder the
overlay already registers (even written with ``~``) must read as already there, and a
name the overlay holds for another folder is taken, not "imported" into a base entry
the overlay then replaces.
"""

from __future__ import annotations

import json
import ntpath
from pathlib import Path

import pytest
from onboarding_import_helpers import (  # noqa: F401 -- the autouse fixture registers by import
    _register_predecessor_source,
)

from kiro_crew import onboarding_import as api
from kiro_crew.config.loader import KiroCrewConfig

pytestmark = pytest.mark.usefixtures("isolate_mcp_host_paths")


def _apply(
    tmp_path: Path,
    monkeypatch,
    project: Path,
    overlay: dict | str | None,
    strategy: str = "skip",
    base: dict | None = None,
) -> tuple[dict, Path]:
    home = tmp_path / "home"
    (home / ".claude").mkdir(parents=True, exist_ok=True)
    (home / ".claude.json").write_text(json.dumps({"projects": {str(project): {}}}), "utf-8")
    destination = tmp_path / "data"
    destination.mkdir()
    (destination / "config.json").write_text(json.dumps({"workspaces": base or {}}), "utf-8")
    if overlay is not None:
        text = overlay if isinstance(overlay, str) else json.dumps(overlay)
        (destination / "config.local.json").write_text(text, "utf-8")
    monkeypatch.setenv("KIROCREW_HOME", str(destination))
    for var in ("HOME", "USERPROFILE"):  # ~ reads USERPROFILE on Windows
        monkeypatch.setenv(var, str(home))
    plan = api.preview_import(home=home, env={})
    return api.apply_import(plan, data_home=destination, conflict_strategy=strategy), destination


def _loaded_dirs() -> list[str]:
    return [
        str(Path(entry.dir).expanduser().resolve())
        for entry in KiroCrewConfig.load().workspaces.values()
    ]


def _base_workspaces(destination: Path) -> dict:
    return json.loads((destination / "config.json").read_text("utf-8"))["workspaces"]


@pytest.mark.parametrize("form", ["tilde", "bare-string"])
def test_folder_the_overlay_registers_is_already_there(tmp_path, monkeypatch, form) -> None:
    project = tmp_path / "home" / "code" / "alpha"
    project.mkdir(parents=True)
    registered = {"my-alpha": {"dir": "~/code/alpha"}} if form == "tilde" else {"g": str(project)}

    result, destination = _apply(tmp_path, monkeypatch, project, {"workspaces": registered})

    # The tilde must reach this temporary home on either platform's lookup.
    assert Path("~/code/alpha").expanduser() == project
    assert ntpath.expanduser("~") == str(tmp_path / "home")

    assert result["imported"]["workspaces"] == 0
    assert result["already_imported"] == 1
    assert _base_workspaces(destination) == {}
    # One folder, listed once.
    assert _loaded_dirs().count(str(project.resolve())) == 1


@pytest.mark.parametrize("strategy", ["skip", "rename"])
def test_name_the_overlay_holds_for_another_folder_is_taken(
    tmp_path, monkeypatch, strategy
) -> None:
    project = tmp_path / "home" / "code" / "beta"
    other = tmp_path / "home" / "code" / "beta-old"
    project.mkdir(parents=True)
    other.mkdir(parents=True)
    overlay = {"workspaces": {"beta": {"dir": str(other)}}}

    result, destination = _apply(tmp_path, monkeypatch, project, overlay, strategy=strategy)

    # Written as base "beta", the overlay's "beta" would replace it on every load:
    # skip reports the conflict, rename loads the folder under another name.
    assert "beta" not in _base_workspaces(destination)
    if strategy == "skip":
        assert result["imported"]["workspaces"] == 0
        assert [c["category_id"] for c in result["conflicts"]] == ["workspaces"]
    else:
        assert result["imported"]["workspaces"] == 1
        assert str(project.resolve()) in _loaded_dirs()


@pytest.mark.parametrize(
    "case",
    ["no-overlay", "malformed", "unrelated", "relative", "stale-tilde-account", "nul-dir"],
)
def test_overlay_that_registers_another_folder_leaves_the_import_alone(
    tmp_path, monkeypatch, case
) -> None:
    project = tmp_path / "home" / "code" / "gamma"
    unrelated = tmp_path / "home" / "code" / "delta"
    project.mkdir(parents=True)
    unrelated.mkdir(parents=True)
    # A relative dir sits under the data home, whatever the working directory is.
    monkeypatch.chdir(tmp_path / "home")
    overlay = {
        "no-overlay": None,
        "malformed": "{not json",
        "unrelated": {"workspaces": {"delta": {"dir": str(unrelated)}}},
        "relative": {"workspaces": {"delta": {"dir": "code/gamma"}}},
        # ~account of an account that does not exist: expanding it raises on POSIX.
        "stale-tilde-account": {"workspaces": {"gone": {"dir": "~no-such-account-x/p"}}},
        "nul-dir": {"workspaces": {"bad": {"dir": "code/\u0000x"}}},
    }[case]

    result, destination = _apply(tmp_path, monkeypatch, project, overlay)

    assert result["imported"]["workspaces"] == 1
    assert _base_workspaces(destination) == {"gamma": {"dir": str(project.resolve())}}
    if case not in ("stale-tilde-account", "nul-dir"):
        assert str(project.resolve()) in _loaded_dirs()


@pytest.mark.parametrize("strategy", ["skip", "rename"])
def test_a_base_entry_the_overlay_shadows_is_not_already_there(
    tmp_path, monkeypatch, strategy
) -> None:
    project = tmp_path / "home" / "code" / "alpha"
    other = tmp_path / "home" / "code" / "other"
    project.mkdir(parents=True)
    other.mkdir(parents=True)

    result, _destination = _apply(
        tmp_path,
        monkeypatch,
        project,
        {"workspaces": {"alpha": {"dir": str(other)}}},
        strategy=strategy,
        base={"alpha": {"dir": str(project)}},
    )

    # The overlay's "alpha" is what loads, so the folder is not there: skip reports
    # the name collision and rename loads it under a new name.
    assert result["already_imported"] == 0
    assert result["imported"]["workspaces"] == (strategy == "rename")
    assert (str(project.resolve()) in _loaded_dirs()) == (strategy == "rename")


@pytest.mark.parametrize("overlay_dir", [True, False])
def test_same_folder_under_the_same_name_in_both_files_is_already_there(
    tmp_path, monkeypatch, overlay_dir
) -> None:
    project = tmp_path / "home" / "code" / "alpha"
    project.mkdir(parents=True)
    entry = {"alpha": {"dir": str(project)}}
    # An overlay entry with no dir deep-merges onto the base's, which keeps its dir.
    overlay = {"workspaces": entry if overlay_dir else {"alpha": {}}}

    result, destination = _apply(tmp_path, monkeypatch, project, overlay, base=dict(entry))

    assert result["already_imported"] == 1
    assert _base_workspaces(destination) == entry
