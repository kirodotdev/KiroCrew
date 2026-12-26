"""Root check: credential homes fence the targets of links inside them."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from kiro_crew.connected_computers.root_policy import (
    RootRefused,
    _protected_dirs,
    resolve_root,
)
from kiro_crew.testing.links import make_dir_link


def test_root_refuses_folder_holding_a_credential_file_link_target(tmp_path: Path) -> None:
    home = tmp_path / "home"
    aws = home / ".aws"
    aws.mkdir(parents=True)
    vault = tmp_path / "vault"
    vault.mkdir()
    secret = vault / "credentials"
    secret.write_text("not-a-real-secret", encoding="utf-8")
    try:
        (aws / "credentials").symlink_to(secret)
    except OSError:
        pytest.skip("file symlinks are not available on this host")

    protected = _protected_dirs(home)
    assert Path(os.path.realpath(secret)) in protected
    with pytest.raises(RootRefused):
        resolve_root(str(vault), home=home, protected=protected)

    project = tmp_path / "project"
    project.mkdir()
    assert resolve_root(str(project), home=home, protected=protected) == os.path.realpath(project)


def test_root_refuses_nested_credential_directory_link_target(tmp_path: Path) -> None:
    home = tmp_path / "home"
    cache = home / ".aws" / "sso" / "cache"
    cache.mkdir(parents=True)
    vault = tmp_path / "vault"
    vault.mkdir()
    make_dir_link(cache / "tokens", vault)

    protected = _protected_dirs(home)
    assert Path(os.path.realpath(vault)) in protected
    with pytest.raises(RootRefused):
        resolve_root(str(vault), home=home, protected=protected)
