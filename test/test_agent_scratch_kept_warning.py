"""How often the scratch sweep names a dead tree that a live process still holds.

``agent_scratch.sweep_dead_scratch`` keeps a tree whose owners are dead while
another live process still uses it (``agent_scratch_users.scratch_users``), and
the hourly sweep keeps it for as long as that process lives. The keep line is a
WARNING the first time the sweep keeps the tree for a process, then about once a
day (``_KEPT_REWARN_SECONDS``); the sweeps between log it at DEBUG. A different
process on the tree, a recycled pid included, warns at once.
"""

from __future__ import annotations

import logging
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from kiro_crew import agent_scratch as sc

_DAY = 24 * 3600.0


@pytest.fixture
def scratch_root(monkeypatch, tmp_path: Path) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(sc, "config_dir", lambda: home)
    # Every recorded owner is dead, whatever this host runs.
    monkeypatch.setattr(sc, "_pgroup_alive", lambda pid: False)
    return home / "scratch"


def _held_tree(monkeypatch, user: int) -> tuple[Path, dict[str, int]]:
    """A tree with a dead owner, used by live *user* as the sweep's process table says."""
    path = sc.allocate_scratch("held")
    sc.record_owner(path, 2**22 - 1)
    users = {path.name: user}
    monkeypatch.setattr(sc.agent_scratch_users, "scratch_users", lambda root, keys, hidden: users)
    return path, users


def _keep_lines(caplog, path: Path) -> list[tuple[str, str]]:
    """The sweep's own keep lines for *path*, as (level, message)."""
    return [
        (r.levelname, r.getMessage())
        for r in caplog.records
        if r.name == sc.logger.name
        and "still uses it" in r.getMessage()
        and repr(path.name) in r.getMessage()
    ]


def test_a_kept_tree_warns_once_a_day_per_user_not_on_every_sweep(
    scratch_root: Path, monkeypatch, caplog
) -> None:
    first, second = os.getpid(), os.getppid()  # both alive for the whole test
    path, users = _held_tree(monkeypatch, first)
    later = time.time() + 2 * sc._UNOWNED_GRACE_SECONDS
    line = (
        f"agent-scratch: keeping {path.name!r}: its owners are dead, but live pid %d still uses it"
    )

    with caplog.at_level(logging.DEBUG, logger=sc.logger.name):
        for at in (later, later, later + _DAY - 1):
            assert sc.sweep_dead_scratch(now=at) == 0
        assert _keep_lines(caplog, path) == [
            ("WARNING", line % first),
            ("DEBUG", line % first),
            ("DEBUG", line % first),
        ]
        caplog.clear()

        assert sc.sweep_dead_scratch(now=later + _DAY) == 0
        users[path.name] = second
        assert sc.sweep_dead_scratch(now=later + _DAY) == 0
        assert sc.sweep_dead_scratch(now=later + _DAY) == 0
        assert _keep_lines(caplog, path) == [
            ("WARNING", line % first),
            ("WARNING", line % second),
            ("DEBUG", line % second),
        ]
    assert path.is_dir(), "every sweep still keeps the tree"

    users.clear()
    assert sc.sweep_dead_scratch(now=later + _DAY) == 1, "once nothing uses it, it is reclaimed"
    assert not path.exists()
    assert sc._KEPT_WARNED == {}, "a tree that is gone leaves no entry"


def test_a_recycled_pid_is_a_new_user(scratch_root: Path, monkeypatch, caplog) -> None:
    # The same pid number with another start id is another process.
    path, _ = _held_tree(monkeypatch, os.getpid())
    later = time.time() + 2 * sc._UNOWNED_GRACE_SECONDS
    start = {"id": "100"}
    monkeypatch.setattr(sc.platform_compat, "get_process_start_id", lambda pid: start["id"])

    with caplog.at_level(logging.DEBUG, logger=sc.logger.name):
        for start_id in ("100", "100", "200"):
            start["id"] = start_id
            assert sc.sweep_dead_scratch(now=later) == 0
    assert [level for level, _ in _keep_lines(caplog, path)] == ["WARNING", "DEBUG", "WARNING"]


def test_a_kept_tree_user_that_exits_is_forgotten(scratch_root: Path, monkeypatch, caplog) -> None:
    # The sweep remembers a tree's user only while that pid lives, so the same
    # pid number handed to a later process is named afresh.
    later = time.time() + 2 * sc._UNOWNED_GRACE_SECONDS
    user = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        path, _ = _held_tree(monkeypatch, user.pid)
        with caplog.at_level(logging.DEBUG, logger=sc.logger.name):
            assert sc.sweep_dead_scratch(now=later) == 0
            assert sc.sweep_dead_scratch(now=later) == 0
    finally:
        user.kill()
        user.wait(timeout=30)
    assert [level for level, _ in _keep_lines(caplog, path)] == ["WARNING", "DEBUG"]

    with caplog.at_level(logging.DEBUG, logger=sc.logger.name):
        # Freshly written, so this sweep stops before the user check: only the
        # end-of-sweep drop can forget the exited pid.
        assert sc.sweep_dead_scratch() == 0
        assert path.is_dir()
        assert sc._KEPT_WARNED == {}, "an exited user leaves no entry"
        # The same pid number holding the tree again is a new user.
        assert sc.sweep_dead_scratch(now=later) == 0
    assert [level for level, _ in _keep_lines(caplog, path)] == ["WARNING", "DEBUG", "WARNING"]
