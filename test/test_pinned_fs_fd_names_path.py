"""Different path spellings require the same regular file."""

import os
import unicodedata

import pytest

from conftest import requires_symlinks
from kiro_crew import pinned_fs_primitives as primitives
from kiro_crew.pinned_fs import fd_names_path


def test_exact_match(tmp_path):
    path = tmp_path.resolve() / "note"
    with path.open("wb") as opened:
        assert fd_names_path(opened.fileno(), str(path))


def test_different_path(tmp_path):
    other = tmp_path / "other"
    other.touch()
    with (tmp_path / "note").open("wb") as opened:
        assert not fd_names_path(opened.fileno(), str(other))


@pytest.mark.skipif(os.name != "nt", reason="Windows requires an exact final path")
def test_windows_rejects_case_only_spelling(tmp_path):
    path = tmp_path.resolve() / "note"
    with path.open("wb") as opened:
        assert not fd_names_path(opened.fileno(), str(path), real=str(path.with_name("Note")))


_PINNED = pytest.mark.skipif(
    not primitives.supports_pinned_walk(), reason="the inode check needs a pinned parent"
)


@_PINNED
def test_case_only_same_file(tmp_path):
    path = tmp_path.resolve() / "note"
    with path.open("wb") as opened:
        assert fd_names_path(opened.fileno(), str(path), real=str(path).upper())


@_PINNED
def test_decomposed_name_same_file(tmp_path):
    path = tmp_path.resolve() / "Caf\u00e9"
    decomposed = unicodedata.normalize("NFD", str(path))
    with path.open("wb") as opened:
        assert fd_names_path(opened.fileno(), str(path), real=decomposed)


def test_case_only_different_inode(tmp_path):
    path = tmp_path.resolve() / "note"
    path.touch()
    with (tmp_path / "other").open("wb") as opened:
        assert not fd_names_path(opened.fileno(), str(path), real=str(path).upper())


@_PINNED
@requires_symlinks
def test_case_only_symlink(tmp_path):
    path = tmp_path.resolve() / "note"
    target = tmp_path / "target"
    with target.open("wb") as opened:
        path.symlink_to(target)
        assert not fd_names_path(opened.fileno(), str(path), real=str(path).upper())
