"""``kirocrew workspace update/delete`` on a workspace ``config.local.json`` also sets.

The loader deep-merges ``config.local.json`` over ``config.json``, and the
workspace commands write ``config.json`` only. When the overlay pins the entry
(its ``dir``, or the whole entry for a delete), the write lands but changes
nothing that loads: ``workspace list`` and every reader keep the overlay's
value. The command must say so on stderr, as ``kirocrew config set`` does for
a key the overlay shadows, and keep the write and the exit code.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from kiro_crew import cli_commands  # noqa: F401  (bind the facade before patches)
from kiro_crew.cli import main
from kiro_crew.config.loader import KiroCrewConfig


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    h = tmp_path / "home"
    h.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(h))
    (h / "config.json").write_text(
        json.dumps(
            {
                "workspaces": {
                    "default": {"dir": "workspace"},
                    "proj": {"dir": "workspace-proj"},
                },
                "default_workspace": "default",
            }
        ),
        "utf-8",
    )
    for d in ("workspace", "workspace-proj", "proj-local", "proj-new"):
        (h / d).mkdir()
    return h


def _overlay(home: Path, data: dict) -> None:
    (home / "config.local.json").write_text(json.dumps(data), "utf-8")


def _run(monkeypatch: pytest.MonkeyPatch, argv: list[str]) -> None:
    monkeypatch.setattr("sys.argv", ["kirocrew", *argv])
    main()


def _loaded_dirs() -> dict[str, str]:
    return {name: ws.dir for name, ws in KiroCrewConfig.load().workspaces.items()}


def _overlay_warnings(err: str) -> list[str]:
    return [ln for ln in err.splitlines() if ln.startswith("Warning: config.local.json ")]


@pytest.mark.parametrize(
    "overlay_entry", [{"dir": "proj-local"}, "proj-local"], ids=["dict", "flat"]
)
def test_update_of_overlay_pinned_dir_says_it_does_not_apply(
    home: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    overlay_entry: object,
) -> None:
    _overlay(home, {"workspaces": {"proj": overlay_entry}})

    _run(monkeypatch, ["workspace", "update", "proj", "--dir", "proj-new"])

    out, err = capsys.readouterr()
    stored = json.loads((home / "config.json").read_text("utf-8"))
    assert stored["workspaces"]["proj"]["dir"] == "proj-new"  # the write landed
    assert _loaded_dirs()["proj"] == "proj-local"  # and changed nothing that loads
    assert "Updated workspace: proj" in out
    assert len(_overlay_warnings(err)) == 1, err


def test_update_under_a_non_object_overlay_section_says_it_does_not_apply(
    home: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A non-object ``workspaces`` replaces the base section whole at load."""
    _overlay(home, {"workspaces": []})
    before = _loaded_dirs()

    _run(monkeypatch, ["workspace", "update", "default", "--dir", "proj-new"])

    out, err = capsys.readouterr()
    stored = json.loads((home / "config.json").read_text("utf-8"))
    assert stored["workspaces"]["default"]["dir"] == "proj-new"
    assert _loaded_dirs() == before
    assert "Updated workspace: default" in out
    assert len(_overlay_warnings(err)) == 1, err
    assert "`workspaces` that is not an object" in _overlay_warnings(err)[0]


def test_delete_under_a_non_object_overlay_section_names_the_section(
    home: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """With another default, ``default`` is deletable, and the overlay declares no entry."""
    data = json.loads((home / "config.json").read_text("utf-8"))
    data["default_workspace"] = "proj"
    data["agents"] = {"main": {"workspace": "proj"}}
    data["default_agent"] = "main"
    (home / "config.json").write_text(json.dumps(data), "utf-8")
    _overlay(home, {"workspaces": []})

    _run(monkeypatch, ["workspace", "delete", "default"])

    out, err = capsys.readouterr()
    stored = json.loads((home / "config.json").read_text("utf-8"))
    assert "default" not in stored["workspaces"]
    assert "default" in _loaded_dirs()  # the loader still builds it for an empty table
    assert "Deleted workspace: default" in out
    warnings = _overlay_warnings(err)
    assert len(warnings) == 1, err
    assert "`workspaces` that is not an object" in warnings[0]
    assert "declares workspace" not in warnings[0]


def test_delete_of_overlay_declared_workspace_says_it_is_still_declared(
    home: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _overlay(home, {"workspaces": {"proj": {"dir": "proj-local"}}})

    _run(monkeypatch, ["workspace", "delete", "proj"])

    out, err = capsys.readouterr()
    stored = json.loads((home / "config.json").read_text("utf-8"))
    assert "proj" not in stored["workspaces"]
    assert "proj" in _loaded_dirs()  # still listed and used
    assert len(_overlay_warnings(err)) == 1, err


@pytest.mark.parametrize("name", ["proj", "default"])
def test_delete_under_a_non_object_overlay_section_refuses_before_writing(
    home: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], name: str
) -> None:
    """A non-object ``workspaces`` leaves only ``default`` loaded; here it is the default."""
    _overlay(home, {"workspaces": []})
    before = (home / "config.json").read_bytes()

    monkeypatch.setattr("sys.argv", ["kirocrew", "workspace", "delete", name])
    with pytest.raises(SystemExit) as exc_info:
        main()

    out, err = capsys.readouterr()
    assert exc_info.value.code == 1
    assert (home / "config.json").read_bytes() == before
    assert "Deleted workspace" not in out
    assert [ln for ln in err.splitlines() if ln.startswith("Error:")], err
    assert _overlay_warnings(err) == []


@pytest.mark.parametrize(
    "overlay",
    [
        None,
        {"workspaces": {"other": {"dir": "proj-local"}}},
        # An overlay entry without ``dir`` keeps the base dir: the update applies.
        {"workspaces": {"proj": {}}},
        {"log_level": "INFO"},
        "not json {",
    ],
    ids=["no-overlay", "other-entry", "entry-without-dir", "no-workspaces", "unreadable-overlay"],
)
def test_update_the_overlay_does_not_decide_prints_no_overlay_warning(
    home: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], overlay
) -> None:
    if isinstance(overlay, str):
        (home / "config.local.json").write_text(overlay, "utf-8")
    elif overlay is not None:
        _overlay(home, overlay)

    _run(monkeypatch, ["workspace", "update", "proj", "--dir", "proj-new"])

    out, err = capsys.readouterr()
    assert "Updated workspace: proj" in out
    assert _loaded_dirs()["proj"] == "proj-new"
    assert _overlay_warnings(err) == []


@pytest.mark.parametrize(
    "overlay",
    [None, {"workspaces": {"other": {"dir": "proj-local"}}}, "not json {"],
    ids=["no-overlay", "other-entry", "unreadable-overlay"],
)
def test_delete_the_overlay_does_not_keep_prints_no_overlay_warning(
    home: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], overlay
) -> None:
    if isinstance(overlay, str):
        (home / "config.local.json").write_text(overlay, "utf-8")
    elif overlay is not None:
        _overlay(home, overlay)

    _run(monkeypatch, ["workspace", "delete", "proj"])

    out, err = capsys.readouterr()
    assert "Deleted workspace: proj" in out
    assert "proj" not in _loaded_dirs()
    assert _overlay_warnings(err) == []
