"""The rootdir floor that makes ``os.fsync`` check its descriptor without syncing.

A stalled disk must not fail a test that waits with a deadline, and a bad
descriptor must still fail the code that syncs it.
"""

from __future__ import annotations

import errno
import os
import sys
import types

import conftest_floor_seams as seams
import pytest

#: Bound at collection, before any per-test floor: the call the floor stands in for.
_REAL_FSYNC = os.fsync

posix_only = pytest.mark.skipif(sys.platform == "win32", reason="Windows keeps the real fsync")


def _closed_descriptor(tmp_path):
    fd = os.open(tmp_path / "closed", os.O_CREAT | os.O_RDWR)
    os.close(fd)
    return fd


def _outcome(call, value):
    try:
        call(value)
    except (OSError, TypeError, ValueError) as exc:
        return type(exc), getattr(exc, "errno", None)
    return None


@posix_only
def test_a_test_gets_the_checked_stand_in():
    assert os.fsync is seams.checked_noop_fsync


@posix_only
@pytest.mark.parametrize(
    "make",
    [
        _closed_descriptor,
        lambda _tmp: -1,
        lambda _tmp: "3",
        lambda _tmp: None,
        lambda _tmp: 10**6,
    ],
    ids=["closed", "negative", "text", "none", "never-opened"],
)
def test_a_bad_descriptor_fails_as_the_real_call_fails(tmp_path, make):
    value = make(tmp_path)
    real = _outcome(_REAL_FSYNC, value)

    assert real is not None, "the real call accepted the value, so this case shows nothing"
    assert _outcome(os.fsync, value) == real


@posix_only
def test_a_pipe_is_refused():
    read, write = os.pipe()
    try:
        with pytest.raises(OSError) as caught:
            os.fsync(write)
    finally:
        os.close(read)
        os.close(write)
    assert caught.value.errno == errno.EINVAL


@posix_only
def test_a_file_a_file_object_and_a_directory_are_accepted(tmp_path):
    with open(tmp_path / "f", "wb") as handle:
        assert os.fsync(handle) is None
        assert os.fsync(handle.fileno()) is None
    directory = os.open(tmp_path, os.O_RDONLY)
    try:
        assert os.fsync(directory) is None
    finally:
        os.close(directory)


@posix_only
def test_undoing_a_tests_own_patches_leaves_the_stand_in(monkeypatch):
    monkeypatch.setattr(os, "fsync", _REAL_FSYNC)
    # nosemgrep: kirocrew.test-bare-monkeypatch-undo -- the undo is the subject: the floor's own patch must outlive it
    monkeypatch.undo()

    assert os.fsync is seams.checked_noop_fsync


@pytest.mark.real_disk_sync(reason="shows that the marker leaves the real call in place")
def test_the_marker_keeps_the_real_call():
    assert os.fsync is _REAL_FSYNC


@pytest.mark.parametrize(
    "mark",
    [
        pytest.mark.real_disk_sync,
        pytest.mark.real_disk_sync(reason="  "),
        pytest.mark.real_disk_sync("positional"),
        pytest.mark.real_disk_sync(reason=None),
    ],
    ids=["no-reason", "blank", "positional", "not-text"],
)
def test_the_marker_without_a_reason_fails_the_test(mark, monkeypatch):
    node = types.SimpleNamespace(get_closest_marker=lambda _name: mark.mark)
    request = types.SimpleNamespace(node=node)

    with pytest.raises(pytest.fail.Exception, match="reason="):
        seams._disk_sync_is_checked_not_done(request, monkeypatch)
