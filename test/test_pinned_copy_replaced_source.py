"""A source renamed over between ``copy_file_pinned``'s open and its ``fstat``."""

from __future__ import annotations

import os
import sys

import pytest

from kiro_crew.pinned_fs import (
    SKIP_IDENTITY_CHANGED,
    SKIP_NOT_REGULAR,
    SKIP_SYMLINK,
    copy_file_pinned,
    omits_wanted_data,
)

pytestmark = pytest.mark.skipif(
    sys.platform == "win32", reason="renaming over an open file is POSIX behaviour"
)


def _replace_after_opens(monkeypatch, src, times, then=None):
    """Rename a fresh file onto *src* right after each of the copy's first *times* opens.

    *then*, when given, runs after the last rename, before the copy's next open.
    """
    real_open = os.open
    count = {"n": 0}

    def _open(path, flags, *args, **kwargs):
        fd = real_open(path, flags, *args, **kwargs)
        if os.fspath(path) == str(src) and count["n"] < times:
            count["n"] += 1
            tmp = src.with_name(src.name + f".tmp{count['n']}")
            tmp.write_text(f"version {count['n'] + 1}")
            os.replace(tmp, src)
            if then is not None and count["n"] == times:
                then()
        return fd

    # On ``os`` itself, never on a pinned_fs owner: ``os`` is a name the whole
    # mirrored family binds, so it is not patched on one owner alone.
    monkeypatch.setattr(os, "open", _open)
    return count


def test_a_source_replaced_after_the_open_is_copied_from_its_new_file(tmp_path, monkeypatch):
    src = tmp_path / "state.json"
    src.write_text("version 1")
    dst = tmp_path / "copy.json"
    skips: list[tuple[str, str]] = []
    count = _replace_after_opens(monkeypatch, src, 1)

    assert copy_file_pinned(str(src), str(dst), on_skip=lambda r, p: skips.append((r, p)))

    assert count["n"] == 1
    assert skips == []
    assert dst.read_text() == "version 2"


def test_a_source_replaced_on_every_open_is_reported_as_missing_data(tmp_path, monkeypatch):
    src = tmp_path / "state.json"
    src.write_text("version 1")
    dst = tmp_path / "copy.json"
    skips: list[str] = []
    _replace_after_opens(monkeypatch, src, 100)

    assert not copy_file_pinned(str(src), str(dst), on_skip=lambda r, p: skips.append(r))

    assert skips == [SKIP_IDENTITY_CHANGED]
    assert omits_wanted_data(skips[0])
    assert not dst.exists()


def test_a_reopen_refused_as_a_link_reports_that_refusal(tmp_path, monkeypatch):
    src = tmp_path / "state.json"
    src.write_text("version 1")
    target = tmp_path / "elsewhere.json"
    target.write_text("not this")

    def _link_at_the_name():
        src.unlink()
        src.symlink_to(target)

    _replace_after_opens(monkeypatch, src, 1, then=_link_at_the_name)
    skips: list[str] = []

    assert not copy_file_pinned(
        str(src), str(tmp_path / "copy.json"), on_skip=lambda r, p: skips.append(r)
    )

    assert skips == [SKIP_SYMLINK]
    assert not (tmp_path / "copy.json").exists()


def test_a_reopen_that_raises_propagates_its_own_error(tmp_path, monkeypatch):
    src = tmp_path / "state.json"
    src.write_text("version 1")
    _replace_after_opens(monkeypatch, src, 1, then=src.unlink)

    with pytest.raises(FileNotFoundError):
        copy_file_pinned(str(src), str(tmp_path / "copy.json"))

    assert not (tmp_path / "copy.json").exists()


def test_a_caller_descriptor_whose_name_was_replaced_is_missing_data(tmp_path):
    src = tmp_path / "state.json"
    src.write_text("version 1")
    fd = os.open(src, os.O_RDONLY)
    tmp = tmp_path / "state.json.tmp"
    tmp.write_text("version 2")
    os.replace(tmp, src)
    skips: list[str] = []

    assert not copy_file_pinned(
        str(src), str(tmp_path / "copy.json"), src_fd=fd, on_skip=lambda r, p: skips.append(r)
    )

    assert skips == [SKIP_IDENTITY_CHANGED]


def test_a_hardlinked_source_is_still_screened(tmp_path):
    src = tmp_path / "state.json"
    src.write_text("data")
    os.link(src, tmp_path / "alias.json")
    skips: list[str] = []

    assert not copy_file_pinned(
        str(src), str(tmp_path / "copy.json"), on_skip=lambda r, p: skips.append(r)
    )

    assert skips == [SKIP_NOT_REGULAR]
