"""The declared-name scan keeps a spec's name across session starts, by file identity.

Only with the runtime fabric on: off every build reads the file again, as on main.
"""

from __future__ import annotations

import json
import os
import pathlib
import time

import pytest

from kiro_crew import agent as agent_mod
from kiro_crew.agent_discovery_parts import dir_revision
from kiro_crew.atomic_write import replace_with_retry


@pytest.fixture(autouse=True)
def _fresh_table(_floor_monkeypatch, runtime_fabric_on):
    _floor_monkeypatch.setattr(agent_mod, "_SCANNED_NAMES", {})


def _count_reads(monkeypatch):
    calls: list[str] = []
    real = agent_mod._read_spec_capped

    def counted(path):
        calls.append(str(path))
        return real(path)

    monkeypatch.setattr(agent_mod, "_read_spec_capped", counted)
    return calls


def _uncached(path):
    data = agent_mod._read_agent_spec(path, operation="agent_spec_lookup", source="unknown")
    if not isinstance(data, dict):
        return None
    declared = data.get("name")
    return (declared if isinstance(declared, str) else None,)


@pytest.mark.parametrize(
    "content",
    [
        {"name": "a"},
        {"name": 7},
        {"prompt": "no name"},
        ["not", "an", "object"],
        "{broken",
    ],
)
def test_a_kept_name_equals_a_fresh_read(tmp_path, monkeypatch, content):
    monkeypatch.setattr(dir_revision, "_PIN_EVERY_ENTRY_ON_BYTES", False)  # POSIX's rule
    path = tmp_path / "a.json"
    path.write_text(content if isinstance(content, str) else json.dumps(content))
    _held_stat(monkeypatch, path, age_ns=10 * dir_revision._AGENTS_DIR_RACY_WINDOW_NS)
    calls = _count_reads(monkeypatch)
    first = agent_mod._scanned_name(path)
    second = agent_mod._scanned_name(path)
    assert first == second == _uncached(path)
    # A usable spec is read once; anything unusable is asked again every time.
    assert len(calls) == (1 if first is not None else 2)


def test_a_rewritten_spec_is_read_again(tmp_path, monkeypatch):
    path = tmp_path / "a.json"
    path.write_text(json.dumps({"name": "a"}))
    assert agent_mod._scanned_name(path) == ("a",)
    path.write_text(json.dumps({"name": "renamed-longer"}))
    assert agent_mod._scanned_name(path) == ("renamed-longer",) == _uncached(path)
    # Same size, forced to a different mtime: still read again.
    path.write_text(json.dumps({"name": "renamed-longes"}))
    st = path.stat()
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000_000))
    assert agent_mod._scanned_name(path) == ("renamed-longes",)


def test_a_replaced_inode_is_read_again(tmp_path):
    path = tmp_path / "a.json"
    path.write_text(json.dumps({"name": "a"}))
    assert agent_mod._scanned_name(path) == ("a",)
    other = tmp_path / "b.tmp"
    other.write_text(json.dumps({"name": "b"}))
    replace_with_retry(other, path)
    assert agent_mod._scanned_name(path) == ("b",)


def test_the_path_fence_still_runs_on_every_lookup(tmp_path, monkeypatch):
    (tmp_path / "a.json").write_text(json.dumps({"name": "a"}))
    fenced: list[str] = []
    real = agent_mod._spec_path_is_safe

    def counted(path, agents_dir):
        fenced.append(str(path))
        return real(path, agents_dir)

    monkeypatch.setattr(agent_mod, "_spec_path_is_safe", counted)
    for _ in range(3):
        assert agent_mod.agent_spec_path("a", agents_dir=tmp_path) == tmp_path / "a.json"
    assert len(fenced) == 3


@pytest.mark.parametrize("length, kept", [(64, True), (65, False)])
def test_a_name_too_long_for_an_agent_is_read_but_not_kept(tmp_path, monkeypatch, length, kept):
    """The table bounds what each row holds: a spec may be megabytes of ``name``."""
    monkeypatch.setattr(dir_revision, "_PIN_EVERY_ENTRY_ON_BYTES", False)  # POSIX's rule
    path = tmp_path / "a.json"
    path.write_text(json.dumps({"name": "n" * length}))
    _held_stat(monkeypatch, path, age_ns=10 * dir_revision._AGENTS_DIR_RACY_WINDOW_NS)
    assert agent_mod._scanned_name(path) == ("n" * length,)
    assert bool(agent_mod._SCANNED_NAMES) is kept


def test_the_table_is_bounded(tmp_path, monkeypatch):
    monkeypatch.setattr(agent_mod, "_SCANNED_NAMES_MAX", 2)
    for i in range(5):
        p = tmp_path / f"s{i}.json"
        p.write_text(json.dumps({"name": f"s{i}"}))
        assert agent_mod._scanned_name(p) == (f"s{i}",)
    assert len(agent_mod._SCANNED_NAMES) <= 2


#: The racy window the tests below pin: about three years, so no pause between placing
#: a stat time and a lookup carries it across the edge, while ten windows back from
#: now (10**18 ns, about 32 years) is still a positive time in the past.
_PINNED_WINDOW_NS = 10**17


@pytest.fixture
def pinned_window(monkeypatch):
    """The racy window ``_scanned_name`` reads, through ``agent_discovery``, pinned."""
    monkeypatch.setattr(dir_revision, "_AGENTS_DIR_RACY_WINDOW_NS", _PINNED_WINDOW_NS)


def _held_stat(monkeypatch, path, age_ns: int) -> None:
    """*path*'s lstat answers one fixed identity whose times are *age_ns* old."""
    st = path.lstat()
    at = time.time_ns() - age_ns
    held = os.stat_result(
        (
            st.st_mode,
            st.st_ino,
            st.st_dev,
            st.st_nlink,
            st.st_uid,
            st.st_gid,
            st.st_size,
            at // 10**9,
            at // 10**9,
            at // 10**9,
        ),
        {"st_atime_ns": at, "st_mtime_ns": at, "st_ctime_ns": at},
    )
    real = pathlib.Path.lstat
    monkeypatch.setattr(
        pathlib.Path, "lstat", lambda self: held if str(self) == str(path) else real(self)
    )


def _rewrite_in_place(path, name: str) -> None:
    fd = os.open(path, os.O_WRONLY)
    try:
        os.write(fd, json.dumps({"name": name}).encode())
    finally:
        os.close(fd)


def test_a_same_tick_rewrite_of_the_same_size_is_read_again(tmp_path, monkeypatch, pinned_window):
    path = tmp_path / "a.json"
    path.write_text(json.dumps({"name": "alpha"}))
    # Inside one clock tick a second in-place write of the same size leaves every
    # stat field equal; the times are held here instead of waiting for a tick.
    _held_stat(monkeypatch, path, age_ns=0)
    assert agent_mod._scanned_name(path) == ("alpha",)
    _rewrite_in_place(path, "betaa")
    assert agent_mod._scanned_name(path) == ("betaa",)


def test_a_file_older_than_the_window_is_read_once(tmp_path, monkeypatch, pinned_window):
    path = tmp_path / "a.json"
    path.write_text(json.dumps({"name": "alpha"}))
    _held_stat(monkeypatch, path, age_ns=10 * dir_revision._AGENTS_DIR_RACY_WINDOW_NS)
    monkeypatch.setattr(dir_revision, "_PIN_EVERY_ENTRY_ON_BYTES", False)  # POSIX's rule
    calls = _count_reads(monkeypatch)
    assert [agent_mod._scanned_name(path) for _ in range(5)] == [("alpha",)] * 5
    assert len(calls) == 1


def test_where_the_change_time_is_the_creation_time_nothing_is_kept(
    tmp_path, monkeypatch, pinned_window
):
    path = tmp_path / "a.json"
    path.write_text(json.dumps({"name": "alpha"}))
    _held_stat(monkeypatch, path, age_ns=10 * dir_revision._AGENTS_DIR_RACY_WINDOW_NS)
    monkeypatch.setattr(dir_revision, "_PIN_EVERY_ENTRY_ON_BYTES", True)  # Windows' rule
    calls = _count_reads(monkeypatch)
    assert [agent_mod._scanned_name(path) for _ in range(3)] == [("alpha",)] * 3
    assert len(calls) == 3


def test_an_old_mtime_with_a_new_change_time_is_not_kept(tmp_path, monkeypatch, pinned_window):
    path = tmp_path / "a.json"
    path.write_text(json.dumps({"name": "alpha"}))
    st = path.stat()
    # The mtime set back ten windows; the change time this sets is now, inside the window.
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns - 10 * _PINNED_WINDOW_NS))
    calls = _count_reads(monkeypatch)
    assert [agent_mod._scanned_name(path) for _ in range(3)] == [("alpha",)] * 3
    assert len(calls) == 3


@pytest.mark.parametrize("mtime_offset_ns", [0, 3600 * 10**9], ids=["new", "future"])
def test_a_new_or_future_mtime_with_an_old_change_time_is_not_kept(
    tmp_path, monkeypatch, pinned_window, mtime_offset_ns
):
    path = tmp_path / "a.json"
    path.write_text(json.dumps({"name": "alpha"}))
    st = path.lstat()
    now = time.time_ns()
    old = now - 10 * dir_revision._AGENTS_DIR_RACY_WINDOW_NS
    mtime = now + mtime_offset_ns
    # No real file has a change time older than its mtime; the lstat is held instead.
    held = os.stat_result(
        (
            st.st_mode,
            st.st_ino,
            st.st_dev,
            st.st_nlink,
            st.st_uid,
            st.st_gid,
            st.st_size,
            mtime // 10**9,
            mtime // 10**9,
            old // 10**9,
        ),
        {"st_atime_ns": mtime, "st_mtime_ns": mtime, "st_ctime_ns": old},
    )
    real = pathlib.Path.lstat
    monkeypatch.setattr(
        pathlib.Path, "lstat", lambda self: held if str(self) == str(path) else real(self)
    )
    calls = _count_reads(monkeypatch)
    assert [agent_mod._scanned_name(path) for _ in range(3)] == [("alpha",)] * 3
    assert len(calls) == 3


def test_a_racy_file_is_read_once_inside_a_build_and_again_in_the_next(
    tmp_path, monkeypatch, pinned_window
):
    from kiro_crew.build_reuse import one_build

    path = tmp_path / "a.json"
    path.write_text(json.dumps({"name": "alpha"}))
    _held_stat(monkeypatch, path, age_ns=0)
    calls = _count_reads(monkeypatch)
    with one_build():
        assert [agent_mod._scanned_name(path) for _ in range(3)] == [("alpha",)] * 3
    assert len(calls) == 1
    with one_build():
        assert agent_mod._scanned_name(path) == ("alpha",)
    assert len(calls) == 2
    assert agent_mod._SCANNED_NAMES == {}


def test_off_every_build_reads_the_spec_again(tmp_path, monkeypatch, pinned_window):
    """With the runtime fabric off nothing is kept across builds, as on main."""
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    path = tmp_path / "a.json"
    path.write_text(json.dumps({"name": "alpha"}))
    _held_stat(monkeypatch, path, age_ns=10 * dir_revision._AGENTS_DIR_RACY_WINDOW_NS)
    monkeypatch.setattr(dir_revision, "_PIN_EVERY_ENTRY_ON_BYTES", False)
    calls = _count_reads(monkeypatch)
    assert [agent_mod._scanned_name(path) for _ in range(3)] == [("alpha",)] * 3
    assert len(calls) == 3
    assert agent_mod._SCANNED_NAMES == {}
