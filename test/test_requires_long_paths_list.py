from __future__ import annotations

import errno
import os
from typing import Any

import conftest_floor_reporting
import pytest
from conftest_floor_reporting import (
    _WINERROR_BUFFER_OVERFLOW,
    _list_entries,
    _mark_listed,
    _root_holds_long_paths,
)

_PORTABILITY = (
    "test/test_portability_sessions.py::TestExportFitsImport::"
    "test_manifest_byte_cap_keeps_newest_whole_chats_and_restores_epochs"
)


_SKIP_REASON = "test builds a path of 260 characters or more; host refuses paths that long"


class _Item:
    def __init__(self, nodeid: str) -> None:
        self.nodeid = nodeid
        self.markers: list[Any] = []

    def add_marker(self, marker: Any) -> None:
        self.markers.append(marker)


@pytest.mark.parametrize(
    ("test", "long_case", "short_case"),
    [(_PORTABILITY, "ascii", "escaped-unicode")],
    ids=["portability"],
)
def test_long_path_skip_leaves_the_case_that_fits_a_short_root(
    test: str, long_case: str, short_case: str
) -> None:
    long = _Item(f"{test}[{long_case}]@grp")
    short = _Item(f"{test}[{short_case}]")

    _mark_listed(
        [long, short],
        _list_entries("requires-long-paths.txt"),
        pytest.mark.skip(reason="long path"),
    )

    assert len(long.markers) == 1
    assert short.markers == []


def test_an_entry_without_params_still_names_every_case() -> None:
    cases = [_Item(f"{_PORTABILITY}[a]"), _Item(f"{_PORTABILITY}[b]@grp")]

    _mark_listed(cases, [_PORTABILITY], pytest.mark.skip(reason="x"))

    assert all(len(c.markers) == 1 for c in cases)


@pytest.mark.parametrize("holds", [False, True], ids=["refused", "held"])
def test_the_collection_hook_skips_a_listed_test_only_when_the_probe_was_refused(
    monkeypatch: pytest.MonkeyPatch, holds: bool
) -> None:
    listed = _Item(f"{_PORTABILITY}[ascii]")
    other = _Item("test/test_requires_long_paths_list.py::test_unlisted")
    monkeypatch.setattr(conftest_floor_reporting, "_ROOT_HOLDS_LONG_PATHS", holds)
    monkeypatch.setattr(conftest_floor_reporting, "_ROOT_HAS_REAL_SYMLINKS", True)

    conftest_floor_reporting.pytest_collection_modifyitems(None, [listed, other])

    skips = [m.kwargs["reason"] for m in listed.markers if m.name == "skip"]
    assert skips == ([] if holds else [_SKIP_REASON])
    assert other.markers == []


def _refused(code: int, winerror: int | None = None) -> OSError:
    exc = OSError(code, "refused")
    if winerror is not None:
        setattr(exc, "winerror", winerror)
    return exc


def _probe_against(monkeypatch: pytest.MonkeyPatch, exc: OSError, on_windows: bool = True) -> bool:
    def makedirs(path: str, *args: Any, **kwargs: Any) -> None:
        raise exc

    with monkeypatch.context() as patch:
        patch.setattr(os, "makedirs", makedirs)
        patch.setattr(conftest_floor_reporting, "_ON_WINDOWS", on_windows)
        return _root_holds_long_paths()


def test_the_probe_holds_when_six_50_character_folders_fit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    made: list[str] = []
    monkeypatch.setattr(os, "makedirs", lambda path, *a, **k: made.append(path))

    assert _root_holds_long_paths() is True
    assert [len(part) for part in made[0].split(os.sep)[-6:]] == [50] * 6
    assert len(made[0].split(os.sep)[-7]) != 50


@pytest.mark.parametrize(
    ("code", "winerror"),
    [
        (errno.ENAMETOOLONG, None),
        (errno.ENOENT, 206),
        (errno.EINVAL, _WINERROR_BUFFER_OVERFLOW),
    ],
    ids=["enametoolong", "filename-exced-range", "buffer-overflow"],
)
def test_the_probe_reads_a_length_refusal_as_no_long_paths(
    monkeypatch: pytest.MonkeyPatch, code: int, winerror: int | None
) -> None:
    assert _probe_against(monkeypatch, _refused(code, winerror)) is False


@pytest.mark.parametrize(
    "code", [errno.ENOSPC, errno.EINVAL], ids=["enospc", "einval-without-winerror"]
)
def test_the_probe_raises_an_error_that_is_not_about_length(
    monkeypatch: pytest.MonkeyPatch, code: int
) -> None:
    with pytest.raises(OSError) as raised:
        _probe_against(monkeypatch, _refused(code))
    assert raised.value.errno == code


def test_the_probe_raises_a_missing_path_off_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(OSError) as raised:
        _probe_against(monkeypatch, _refused(errno.ENOENT), on_windows=False)
    assert raised.value.errno == errno.ENOENT
