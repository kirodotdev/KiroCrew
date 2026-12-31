"""The temp-residue report names who made each entry it finds, including the hard cases.

A residue entry is reported at session teardown, against the last test the worker ran.
The creator note is what points at the real culprit. These tests cover the two cases the
exact-base record cannot answer: a ``tempfile`` call that reached the base through
another spelling of its path, and an entry a child process made, which only its creation
time can place.
"""

from __future__ import annotations

import os
import pathlib
import tempfile

import pytest
from host_isolation_floor_helpers import _root

# The records live in ``conftest_floor_tmp``, which the live root conftest and the
# ``_root`` copy share, so ``_root`` reads the live records.
_PER_TEST_SKIP = pytest.mark.skipif(
    _root._TMP_PER_TEST,
    reason="per-test diagnostic mode names the culprit by its own base and records nothing",
)


def _born(path: pathlib.Path) -> float:
    info = os.lstat(path)
    return getattr(info, "st_birthtime", info.st_ctime)


def test_an_entry_made_through_another_spelling_of_the_base_names_its_test(
    tmp_path: pathlib.Path,
) -> None:
    spelling = "\\\\?\\C:\\Temp\\kc-pytest-u-1-abc"
    message = _root._tmp_residue_report(
        tmp_path,
        ["tmpspelled"],
        per_test=False,
        creators={},
        elsewhere={"tmpspelled": ("test/test_d.py::test_long", True, "", spelling)},
    )

    assert (
        "tmpspelled  <- made by tempfile during test/test_d.py::test_long, through "
        f"another spelling of this base: {spelling}\n"
    ) in message


def test_an_entry_a_child_made_is_placed_in_this_workers_test_timeline(
    tmp_path: pathlib.Path,
) -> None:
    """No ``tempfile`` call in the worker made it, so its creation time names the test
    that was running when a child process made it."""
    (tmp_path / "tmpchild").mkdir()
    born = _born(tmp_path / "tmpchild")
    starts = [
        (born - 2, "test/test_e.py::test_before"),
        (born - 1, "test/test_e.py::test_spawns_a_child"),
        (born + 1, "test/test_e.py::test_after"),
    ]

    births = _root._tmp_births(tmp_path, ["tmpchild", "tmpgone"], starts)
    message = _root._tmp_residue_report(
        tmp_path, ["tmpchild"], per_test=False, creators={}, births=births
    )

    assert sorted(births) == ["tmpchild"]
    assert "tmpchild  <- not made by tempfile in this worker: a child process" in message
    assert "while or after test/test_e.py::test_spawns_a_child ran\n" in message
    early = _root._tmp_births(tmp_path, ["tmpchild"], starts[2:])
    assert early["tmpchild"].endswith(", before the first test")


def test_a_full_creator_record_is_named_instead_of_blaming_a_child(
    tmp_path: pathlib.Path,
) -> None:
    (tmp_path / "tmpunrecorded").mkdir()
    was = _root._TMP_RECORD_FULL[0]
    _root._TMP_RECORD_FULL[0] = True
    try:
        births = _root._tmp_births(tmp_path, ["tmpunrecorded"], [])
        reset = _root._TMP_RECORD_FULL[0]
    finally:
        _root._TMP_RECORD_FULL[0] = was

    assert births["tmpunrecorded"].endswith(
        "; the creator record was full, so a worker call may have made it"
    )
    assert reset is False


@_PER_TEST_SKIP
def test_the_audit_hook_records_an_entry_under_another_folder_with_that_folder(
    request: pytest.FixtureRequest, tmp_path: pathlib.Path
) -> None:
    made = pathlib.Path(tempfile.mkdtemp(dir=tmp_path))

    assert made.name not in _root._TMP_CREATORS
    assert _root._TMP_ELSEWHERE.get(made.name) == (request.node.nodeid, True, "", str(tmp_path))


@_PER_TEST_SKIP
def test_this_test_is_in_the_workers_timeline(request: pytest.FixtureRequest) -> None:
    assert _root._TMP_TEST_STARTS[-1][1] == request.node.nodeid
