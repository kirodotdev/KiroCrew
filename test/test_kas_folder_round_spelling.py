"""The listing KAS's folder round becomes names the folder as it is spelled, and shows it safely.

Hooks and cards judge the folder the engine asked about, in its own case: case
folding is never written into the listing, and two folders whose names differ
only in case are not taken for one. The shown input goes through the same
redaction as any input the permission builder renders; the hooks' copy
(``raw_tool_params``) keeps the folder as it is.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from test_kas_folder_round import _COMMAND, _folder_round, _is_the_command_again, _turn

from kiro_crew.testing.synthetic_credentials import github_classic


@pytest.fixture
def folding(monkeypatch: pytest.MonkeyPatch) -> None:
    """``os.path.normcase`` folds case, as it does on Windows."""
    monkeypatch.setattr(os.path, "normcase", lambda path: path.lower())


@pytest.mark.asyncio
async def test_the_listing_keeps_the_folders_own_case(tmp_path: Path, folding: None) -> None:
    project = tmp_path / "Project"
    (project / "Build").mkdir(parents=True)
    asked, _ = await _turn(
        project, {"command": _COMMAND, "cwd": "Build"}, _folder_round("Build", str(project))
    )
    assert asked[1].folder_round
    assert asked[1].raw_tool_params == {"path": os.path.realpath(project / "Build")}
    assert json.loads(asked[1].tool_input) == {"path": os.path.realpath(project / "Build")}


@pytest.mark.asyncio
async def test_a_folder_differing_only_in_case_keeps_the_card(
    tmp_path: Path, folding: None
) -> None:
    project = tmp_path / "project"
    (project / "Build").mkdir(parents=True)
    if (project / "build").exists():
        pytest.skip("this file system folds case: two such folders cannot exist")
    (project / "build").mkdir()
    asked, _ = await _turn(
        project, {"command": _COMMAND, "cwd": "Build"}, _folder_round("build", str(project))
    )
    assert _is_the_command_again(asked[1])


@pytest.mark.asyncio
async def test_the_shown_input_is_redacted_and_says_so(tmp_path: Path) -> None:
    token = github_classic()
    project = tmp_path / f"proj-{token}"
    project.mkdir()
    asked, _ = await _turn(
        project, {"command": _COMMAND, "cwd": "."}, _folder_round(".", str(project))
    )
    listing = asked[1]
    assert listing.folder_round
    assert token not in listing.tool_input
    assert listing.tool_input_redacted is True
    # Hooks and the gate judge the folder as it is.
    assert listing.raw_tool_params == {"path": os.path.realpath(project)}


@pytest.mark.asyncio
async def test_a_plain_folder_is_shown_whole(tmp_path: Path) -> None:
    project = tmp_path / "project"
    project.mkdir()
    asked, _ = await _turn(
        project, {"command": _COMMAND, "cwd": "."}, _folder_round(".", str(project))
    )
    assert asked[1].folder_round
    assert json.loads(asked[1].tool_input) == {"path": os.path.realpath(project)}
    assert asked[1].tool_input_redacted is False
