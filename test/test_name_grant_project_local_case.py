"""The project-local tool folder test folds case on the Windows model.

Windows folder names are case-insensitive, so ``Node_Modules`` names the same folder
as ``node_modules``. POSIX names are case-sensitive and keep their exact match.
"""

from __future__ import annotations

import pytest

from kiro_crew import name_grant, platform_compat


@pytest.mark.parametrize(
    "entry",
    [
        r"C:\work\Node_Modules\.bin",
        r"C:\work\proj\.Venv\Scripts",
        "C:/tools/Build/bin",
        r"D:\x\NODE_MODULES",
    ],
)
def test_a_mixed_case_tool_folder_is_project_local_on_windows(monkeypatch, entry) -> None:
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    assert name_grant.is_project_local(entry) is True


def test_posix_keeps_the_exact_segment_match(monkeypatch) -> None:
    """A guard: on POSIX ``Node_Modules`` is another folder, as on main."""
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", False)
    assert name_grant.is_project_local("/home/u/Node_Modules/.bin") is False
    assert name_grant.is_project_local("/home/u/node_modules/.bin") is True


def test_an_installed_prefix_is_still_not_project_local(monkeypatch) -> None:
    """A guard: segment-wise, so a folder merely containing the text is not one."""
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    assert name_grant.is_project_local(r"C:\opt\Venv-Tools\bin") is False
