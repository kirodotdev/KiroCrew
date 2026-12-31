"""A link inside the project that points outside it keeps the folder round's card.

The engine names its workspace root here, so the path check runs: the command's
folder and the folder the engine asks about are both resolved through the link,
and a folder that lands outside the session folder stays the command's request.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from test_kas_folder_round import _COMMAND, _folder_round, _is_the_command_again, _turn

from kiro_crew import platform_compat


@pytest.fixture
def project(tmp_path: Path) -> Path:
    folder = tmp_path / "project"
    (folder / "src").mkdir(parents=True)
    return folder


@pytest.fixture
def linked(project: Path, tmp_path: Path) -> tuple[Path, Path]:
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    link = project / "link"
    platform_compat.symlink_or_junction(outside, link)
    return link, outside


@pytest.mark.asyncio
@pytest.mark.parametrize("cwd_form", ["relative", "absolute"])
@pytest.mark.parametrize("resource_form", ["relative", "link", "real"])
async def test_a_link_out_of_the_project_keeps_the_card_with_a_workspace_root(
    project, linked, cwd_form, resource_form
):
    link, outside = linked
    cwd = "link" if cwd_form == "relative" else str(link)
    resource = {"relative": "link", "link": str(link), "real": str(outside)}[resource_form]
    asked, _ = await _turn(
        project, {"command": _COMMAND, "cwd": cwd}, _folder_round(resource, str(project))
    )
    assert _is_the_command_again(asked[1])
