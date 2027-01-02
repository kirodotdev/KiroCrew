r"""Which drive letter a WSL folder is read through on a Windows gateway.

``\\wsl$`` and ``\\wsl.localhost`` name one host and a distro's name has no case, but
folders inside a distro differ by case. Any other share keeps Windows' own matching.
The drive table is made up, so no test opens a share.
"""

from __future__ import annotations

import os
from types import SimpleNamespace

import pytest

import kiro_crew.dashboard.chat_folders as cf


@pytest.fixture
def linked(monkeypatch) -> dict[str, str]:
    """A Windows gateway's drive table, empty until the test links a letter."""
    drives: dict[str, str] = {}
    monkeypatch.setattr(cf, "os", SimpleNamespace(name="nt", path=os.path))
    monkeypatch.setattr(cf, "unc_probe_allowed", lambda raw: False)
    monkeypatch.setattr(cf, "_mapped_drives", lambda: drives)
    return drives


@pytest.mark.parametrize(
    "remote, project, expected",
    [
        (r"\\wsl.localhost\Ubuntu", r"\\wsl$\Ubuntu\home\u\Repo", r"W:\home\u\Repo"),
        (r"\\wsl$\Ubuntu", r"\\wsl.localhost\Ubuntu\home\u\Repo", r"W:\home\u\Repo"),
        (r"\\wsl$\Ubuntu", r"\\?\UNC\WSL.LOCALHOST\Ubuntu\home\u", r"W:\home\u"),
        (r"\\wsl$\Ubuntu\home\u\Repo", r"\\wsl.localhost\Ubuntu\home\u\Repo", "W:\\"),
    ],
)
def test_the_two_wsl_host_names_are_one_host(linked, remote, project, expected):
    linked["W:"] = remote

    assert cf._share_as_drive(project) == expected


def test_a_distro_name_is_matched_without_case(linked):
    linked["W:"] = r"\\wsl.localhost\Ubuntu"

    assert cf._share_as_drive(r"\\wsl.localhost\UBUNTU\home\u") == r"W:\home\u"


@pytest.mark.parametrize("host", ["wsl.localhost", "wsl$"])
def test_a_wsl_folder_that_differs_by_case_is_another_folder(linked, host):
    linked["W:"] = rf"\\{host}\Ubuntu\home\u\Repo"
    other = rf"\\{host}\Ubuntu\home\u\repo"

    assert cf._share_as_drive(rf"\\{host}\Ubuntu\home\u\Repo\a.md") == r"W:\a.md"
    assert cf._share_as_drive(other) == other

    linked["X:"] = other
    assert cf._share_as_drive(other) == "X:\\"


def test_another_distro_is_not_matched(linked):
    linked["W:"] = r"\\wsl.localhost\Ubuntu"
    other = r"\\wsl$\Debian\home\u"

    assert cf._share_as_drive(other) == other


@pytest.mark.parametrize(
    "other", [r"\??\wsl$\Ubuntu\README.md", "\\\\wsl.localho\ufb06\\Ubuntu\\README.md"]
)
def test_only_wsl_host_spellings_match_the_wsl_drive(linked, other):
    linked["W:"] = r"\\wsl.localhost\Ubuntu"

    assert cf._share_as_drive(other) == other


def test_an_ordinary_share_is_still_matched_without_case(linked):
    linked["T:"] = r"\\fs\Team\Repo"

    assert cf._share_as_drive(r"\\FS\team\repo\A.md") == r"T:\A.md"


def test_two_ordinary_hosts_stay_two_hosts(linked):
    linked["T:"] = r"\\fs\Team"
    other = r"\\fs.example\Team\a.md"

    assert cf._share_as_drive(other) == other
