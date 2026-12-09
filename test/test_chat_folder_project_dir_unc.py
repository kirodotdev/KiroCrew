"""A chat folder's ``project_dir`` is screened for a network share before it is resolved.

On Windows ``realpath``/``isdir`` on ``\\\\host\\share\\dir`` opens an SMB
connection to that host, so ``_validate_project_dir`` must refuse UNC-shaped
text lexically, before any filesystem call, unless it names a share this
gateway already writes to (``unc_probe_allowed``) -- the rule its sibling
``_validate_steering_dirs`` already follows.
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

import kiro_crew.dashboard.chat_folders as cf
import kiro_crew.dashboard.chat_folders_paths as cfp
from kiro_crew.dashboard.chat_folders_paths import (
    _validate_project_dir,
    _validate_steering_dirs,
)

_UNC_SPELLINGS = [
    r"\\host.invalid\share\proj",
    "//host.invalid/share/proj",
    r"\\?\UNC\host.invalid\share\proj",
]


def _record_filesystem(monkeypatch) -> dict[str, MagicMock]:
    """Replace every collaborator that would touch the filesystem with a recorder."""
    calls = {
        "realpath": MagicMock(side_effect=lambda p: p),
        "isdir": MagicMock(return_value=True),
        "canonical_path_refusal": MagicMock(return_value=None),
    }
    monkeypatch.setattr(cfp.os.path, "realpath", calls["realpath"])
    monkeypatch.setattr(cfp.os.path, "isdir", calls["isdir"])
    monkeypatch.setattr(cfp, "canonical_path_refusal", calls["canonical_path_refusal"])
    return calls


@pytest.mark.parametrize("unc", _UNC_SPELLINGS)
def test_project_dir_refuses_a_unc_path_before_resolving_it(monkeypatch, unc):
    monkeypatch.setattr(cf, "unc_probe_allowed", lambda raw: False)
    calls = _record_filesystem(monkeypatch)

    resolved, err = _validate_project_dir(unc)

    assert resolved == ""
    assert err == "Project directory must not be a network (UNC) path"
    for name, recorder in calls.items():
        assert not recorder.called, f"{name} was called with UNC text"


@pytest.mark.parametrize("unc", _UNC_SPELLINGS)
def test_steering_dirs_keep_their_unc_refusal(monkeypatch, unc):
    monkeypatch.setattr(cf, "unc_probe_allowed", lambda raw: False)

    resolved, err = _validate_steering_dirs([unc])

    assert resolved == []
    assert err == "Steering directory must not be a network (UNC) path"


def test_project_dir_refuses_a_local_spelling_that_resolves_to_a_share(monkeypatch, tmp_path):
    """A mapped network drive resolves to a share: refuse it at save time.

    Otherwise the stored resolved value fails the raw gate on every later read,
    and the folder saves but can never start a chat.
    """
    monkeypatch.setattr(cf, "unc_probe_allowed", lambda raw: False)
    calls = _record_filesystem(monkeypatch)
    calls["realpath"].side_effect = lambda p: "//host.invalid/share/proj"

    resolved, err = _validate_project_dir(str(tmp_path))

    assert resolved == ""
    assert err == "Project directory must not be a network (UNC) path"
    assert not calls["isdir"].called
    assert not calls["canonical_path_refusal"].called


def test_project_dir_lets_an_allowed_share_reach_resolution(monkeypatch):
    """A share ``unc_probe_allowed`` admits is resolved as before, like the sibling."""
    monkeypatch.setattr(cf, "unc_probe_allowed", lambda raw: True)
    calls = _record_filesystem(monkeypatch)

    resolved, err = _validate_project_dir("//host.invalid/share/proj")

    assert err is None
    assert resolved == "//host.invalid/share/proj"
    assert calls["realpath"].called and calls["isdir"].called


def test_project_dir_still_validates_a_local_directory(tmp_path):
    resolved, err = _validate_project_dir(str(tmp_path))

    assert err is None
    assert resolved


def test_project_dir_still_expands_a_home_path(tmp_path, monkeypatch):
    project = tmp_path / "proj"
    project.mkdir()
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))

    resolved, err = _validate_project_dir("~/proj")

    assert err is None
    assert resolved == str(project.resolve())
