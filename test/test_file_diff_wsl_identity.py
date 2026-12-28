r"""Which recorded change a diff finds for a file inside a WSL distro, on a Windows gateway.

``\\wsl$`` and ``\\wsl.localhost`` name one host and a distro's name has no case, but
files inside a distro differ by case. Any other path keeps Windows' own matching.
The drive table is made up, so no test opens a share.
"""

from __future__ import annotations

import pytest

from kiro_crew.dashboard import chat_folders_paths
from kiro_crew.dashboard.file_diff import handlers as routes
from kiro_crew.dashboard.handlers import files as files_mod


@pytest.fixture(autouse=True)
def drives(_floor_monkeypatch) -> dict[str, str]:
    """A Windows gateway's drive table, empty until the test links a letter."""
    table: dict[str, str] = {}
    _floor_monkeypatch.setattr(files_mod.platform_compat, "IS_WINDOWS", True)
    _floor_monkeypatch.setattr(chat_folders_paths, "_mapped_drives", lambda: table)
    return table


@pytest.mark.parametrize(
    "target, recorded",
    [
        (r"\\wsl.localhost\Ubuntu\home\u\A.md", r"\\wsl$\Ubuntu\home\u\A.md"),
        (r"\\wsl$\Ubuntu\home\u\A.md", r"\\wsl.localhost\Ubuntu\home\u\A.md"),
        (r"\\wsl$\Ubuntu\home\u\A.md", r"\\?\UNC\WSL.LOCALHOST\UBUNTU\home\u\A.md"),
        (r"W:\home\u\A.md", r"\\wsl.localhost\Ubuntu\home\u\A.md"),
    ],
)
def test_a_change_is_found_under_either_wsl_host_name(drives, target, recorded):
    drives["W:"] = r"\\wsl$\Ubuntu"

    assert routes._same_file(target)(recorded)


@pytest.mark.parametrize("target", [r"\\wsl$\Ubuntu\home\u\README.md", r"W:\home\u\README.md"])
def test_a_wsl_name_that_differs_by_case_is_another_file(drives, target):
    drives["W:"] = r"\\wsl$\Ubuntu"
    same = routes._same_file(target)

    assert same(r"\\wsl$\Ubuntu\home\u\README.md")
    assert not same(r"\\wsl$\Ubuntu\home\u\readme.md")
    assert not same(r"\\wsl$\Ubuntu\home\U\README.md")
    assert not same(r"w:\home\u\readme.md")


def test_a_verbatim_only_wsl_name_keeps_the_wsl_rules():
    same = routes._same_file(r"\\?\UNC\wsl$\Ubuntu\home\u\README.")

    assert same(r"\\?\UNC\wsl.localhost\Ubuntu\home\u\README.")
    assert not same(r"\\?\UNC\wsl$\Ubuntu\home\u\readme.")
    assert not same(r"\\wsl$\Ubuntu\home\u\README.")


def test_a_verbatim_only_name_on_a_wsl_drive_keeps_the_wsl_rules(drives):
    drives["W:"] = r"\\wsl$\Ubuntu"
    same = routes._same_file(r"\\?\W:\home\u\README.")

    assert same(r"\\?\UNC\wsl.localhost\Ubuntu\home\u\README.")
    assert not same(r"\\?\W:\home\u\readme.")
    assert not same(r"W:\home\u\README.")


def test_a_verbatim_only_name_on_an_ordinary_mapped_drive(drives):
    drives["Y:"] = r"\\fs\Team\sub"
    same = routes._same_file(r"\\?\Y:\proj\README.md.")

    assert same(r"\\?\Y:\PROJ\README.md.")
    assert same(r"\\?\UNC\fs\Team\sub\proj\README.md.")
    assert not same(r"Y:\proj\README.md.")


def test_another_distro_is_another_file():
    assert not routes._same_file(r"\\wsl$\Ubuntu\home\u\A.md")(r"\\wsl$\Debian\home\u\A.md")


@pytest.mark.parametrize(
    "target, recorded",
    [
        (r"C:\Repo\README.md", r"c:\repo\readme.md"),
        (r"\\fs\Team\README.md", r"\\FS\team\readme.md"),
        (r"C:\Repo\wsl$\Src\A.md", r"c:\repo\WSL$\src\a.md"),
    ],
)
def test_any_other_path_is_still_matched_without_case(target, recorded):
    assert routes._same_file(target)(recorded)


def test_a_folder_named_like_a_wsl_host_is_no_host():
    assert not routes._same_file(r"C:\Repo\wsl$\src\A.md")(r"C:\Repo\wsl.localhost\src\A.md")
