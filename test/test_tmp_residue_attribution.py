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
from host_isolation_floor_helpers import _ROOT_CONFTEST, _root


def _live_root_conftest(config: pytest.Config):
    """The rootdir conftest as pytest loaded it, whose records are the live ones."""
    for plugin in config.pluginmanager.get_plugins():
        file = getattr(plugin, "__file__", None)
        if file and pathlib.Path(file).resolve() == _ROOT_CONFTEST.resolve():
            return plugin
    raise AssertionError("the rootdir conftest is not a registered plugin")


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
    info = os.lstat(tmp_path / "tmpchild")
    born = getattr(info, "st_birthtime", info.st_ctime)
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


@pytest.mark.skipif(
    bool(os.environ.get("KIROCREW_TMP_PER_TEST")),
    reason="per-test diagnostic mode gives each test its own base, which is not recorded",
)
def test_the_audit_hook_records_an_entry_under_another_folder_with_that_folder(
    request: pytest.FixtureRequest, tmp_path: pathlib.Path
) -> None:
    live = _live_root_conftest(request.config)
    made = pathlib.Path(tempfile.mkdtemp(dir=tmp_path))

    assert made.name not in live._TMP_CREATORS
    assert live._TMP_ELSEWHERE.get(made.name) == (request.node.nodeid, True, "", str(tmp_path))


@pytest.mark.skipif(
    bool(os.environ.get("KIROCREW_TMP_PER_TEST")),
    reason="per-test diagnostic mode gives each test its own base, which is not recorded",
)
def test_this_test_is_in_the_workers_timeline(request: pytest.FixtureRequest) -> None:
    live = _live_root_conftest(request.config)

    assert live._TMP_TEST_STARTS[-1][1] == request.node.nodeid
