"""Sweeps over a tree holding a directory no one can list (a mode-``000`` fixture).

Test suites that exercise "unreadable folder" handling create such directories,
and an agent killed mid-run never restores them. The idle walk read one as a
write just now, so a dead tree holding one was kept forever, and ``rmtree_force``
could not remove it either.

Every clock here is a fixed epoch handed to the sweep, never the wall clock.
"""

from __future__ import annotations

import logging
import os
import stat
import sys
from pathlib import Path

import pytest

from kiro_crew import agent_scratch as sc
from kiro_crew import platform_compat
from kiro_crew import platform_compat_files as pcf
from kiro_crew import work_root as wr
from kiro_crew.mcp_gateway import backend_tmp as bt

pytestmark = [
    pytest.mark.skipif(sys.platform == "win32", reason="POSIX directory modes"),
    pytest.mark.skipif(
        sys.platform != "win32" and os.geteuid() == 0, reason="root lists a mode-000 dir"
    ),
]

#: When every fixture entry was last written.
WRITTEN = 1_700_000_000.0
DAY = 86_400.0
#: A sweep clock three days after the fixtures were written: past every idle grace.
LATER = WRITTEN + 3 * DAY
#: Owner pids the sweep's liveness probe is told are dead and alive (see ``scratch_root``).
DEAD = 4_242
LIVE = 4_343


def _age(tree: Path) -> None:
    """Stamp *tree* and everything under it with :data:`WRITTEN`, links as themselves."""
    for current, dirnames, filenames in os.walk(tree, topdown=False):
        for name in filenames + dirnames:
            os.utime(os.path.join(current, name), (WRITTEN, WRITTEN), follow_symlinks=False)
    os.utime(tree, (WRITTEN, WRITTEN))


def _lock(path: Path) -> None:
    os.chmod(path, 0)


def _messages(caplog: pytest.LogCaptureFixture, logger: str) -> list[str]:
    """What *logger* wrote during the test, and nothing another logger wrote."""
    return [r.getMessage() for r in caplog.records if r.name == logger]


@pytest.fixture
def scratch_root(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(sc, "config_dir", lambda: home)
    monkeypatch.setattr(sc.agent_scratch_users, "scratch_users", lambda root, keys: {})
    monkeypatch.setattr(sc, "_pgroup_alive", lambda pid: pid == LIVE)
    return home / "scratch"


@pytest.fixture(autouse=True)
def _reopen(tmp_path: Path):
    """Give back owner access to whatever a test left shut, so ``tmp_path`` can go."""
    yield
    for current, dirnames, _files in os.walk(tmp_path):
        for name in dirnames:
            try:
                os.chmod(os.path.join(current, name), stat.S_IRWXU, follow_symlinks=False)
            except (OSError, NotImplementedError):
                pass


def _dead_tree(label: str, *, with_file: bool = False) -> Path:
    """A scratch tree owned by a dead pid, idle since :data:`WRITTEN`, holding ``fx/locked``."""
    tree = sc.allocate_scratch(label)
    sc.record_owner(tree, DEAD)
    locked = tree / "fx" / "locked"
    locked.mkdir(parents=True)
    if with_file:
        (locked / "out.txt").write_text("x")
    _age(tree)
    _lock(locked)
    return tree


class TestIdleWalk:
    def test_an_unlistable_dir_counts_by_its_own_time(
        self, tmp_path: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        tree = tmp_path / "t"
        (tree / "fx" / "locked").mkdir(parents=True)
        _age(tree)
        _lock(tree / "fx" / "locked")
        shut: list[str] = []

        with caplog.at_level(logging.WARNING, logger=wr.logger.name):
            newest = wr._tree_newest_mtime(tree, fallback=LATER, unlistable=shut)

        assert newest == WRITTEN
        assert shut == [str(tree / "fx" / "locked")]
        warnings = _messages(caplog, wr.logger.name)
        assert len(warnings) == 1 and str(tree / "fx" / "locked") in warnings[0]

    def test_a_root_that_cannot_be_listed_still_reads_as_active(self, tmp_path: Path) -> None:
        tree = tmp_path / "t"
        tree.mkdir()
        _age(tree)
        _lock(tree)

        assert wr._tree_newest_mtime(tree, fallback=LATER) == LATER

    def test_a_listable_tree_logs_nothing(
        self, tmp_path: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        tree = tmp_path / "t"
        (tree / "fx").mkdir(parents=True)
        _age(tree)

        with caplog.at_level(logging.WARNING, logger=wr.logger.name):
            assert wr._tree_newest_mtime(tree, fallback=LATER) == WRITTEN
        assert _messages(caplog, wr.logger.name) == []

    def test_every_sweep_shares_the_one_walk(self) -> None:
        assert sc._tree_newest_mtime is wr._tree_newest_mtime
        assert bt._tree_newest_mtime is wr._tree_newest_mtime


class TestScratchSweep:
    @pytest.mark.parametrize("with_file", [False, True], ids=["empty", "holding-a-file"])
    def test_a_dead_idle_tree_is_deleted(self, scratch_root: Path, with_file: bool) -> None:
        tree = _dead_tree("locked", with_file=with_file)

        assert sc.sweep_dead_scratch(now=LATER) == 1
        assert not os.path.lexists(tree)
        assert not sc.quarantine_dir().exists()

    def test_a_kill_s_sweep_deletes_it_without_quarantine(self, scratch_root: Path) -> None:
        tree = _dead_tree("killed")

        assert sc.sweep_dead_scratch(now=LATER, only=tree.name) == 1
        assert not os.path.lexists(tree)
        assert not sc.quarantine_dir().exists()

    def test_a_live_owner_keeps_it(self, scratch_root: Path) -> None:
        tree = _dead_tree("live")
        os.chmod(tree / "fx" / "locked", stat.S_IRWXU)
        sc.record_owner(tree, LIVE)
        _age(tree)
        _lock(tree / "fx" / "locked")

        assert sc.sweep_dead_scratch(now=LATER) == 0
        assert tree.is_dir()
        assert stat.S_IMODE(os.lstat(tree / "fx" / "locked").st_mode) == 0

    def test_a_live_user_inside_keeps_it(
        self, scratch_root: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        tree = _dead_tree("used")
        monkeypatch.setattr(
            sc.agent_scratch_users, "scratch_users", lambda root, keys: {tree.name: os.getpid()}
        )

        assert sc.sweep_dead_scratch(now=LATER) == 0
        assert tree.is_dir()
        assert stat.S_IMODE(os.lstat(tree / "fx" / "locked").st_mode) == 0

    def test_a_repository_behind_the_locked_door_is_quarantined(
        self, scratch_root: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        tree = _dead_tree("repo")
        locked = tree / "fx" / "locked"
        os.chmod(locked, stat.S_IRWXU)
        (locked / "clone" / ".git").mkdir(parents=True)
        (locked / "clone" / ".git" / "HEAD").write_text("ref: refs/heads/main\n")
        _age(tree)
        _lock(locked)

        with caplog.at_level(logging.INFO, logger=sc.logger.name):
            assert sc.sweep_dead_scratch(now=LATER) == 0
        assert not os.path.lexists(tree)
        (moved,) = sc.quarantine_dir().iterdir()
        assert (moved / "fx" / "locked" / "clone" / ".git" / "HEAD").is_file()
        messages = _messages(caplog, sc.logger.name)
        assert any("because it holds a git repository" in m for m in messages), messages

    def test_a_door_this_user_cannot_open_is_quarantined_as_a_doubt(
        self, scratch_root: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
    ) -> None:
        tree = _dead_tree("foreign")

        def _refuse(dir_fd: int, name: str, seen: os.stat_result) -> None:
            # Another user's directory: its mode is not this user's to change.
            raise PermissionError(1, "not the owner", name)

        monkeypatch.setattr(pcf, "_add_owner_rwx_at", _refuse)

        with caplog.at_level(logging.INFO, logger=sc.logger.name):
            assert sc.sweep_dead_scratch(now=LATER) == 0
        assert not os.path.lexists(tree)
        messages = _messages(caplog, sc.logger.name)
        assert any(
            "because it may hold a git repository: 1 directories in it cannot be listed" in m
            for m in messages
        ), messages

    def test_a_quarantined_tree_holding_one_expires(self, scratch_root: Path) -> None:
        tree = _dead_tree("expiring")
        stamp = "20231114T221320Z"  # WRITTEN, in the quarantine's own spelling
        holding = sc.quarantine_dir()
        holding.mkdir()
        moved = holding / f"{stamp}-{tree.name}"
        os.rename(tree, moved)
        assert sc._quarantined_at(moved.name) == WRITTEN

        assert sc.sweep_dead_scratch(now=WRITTEN + sc.QUARANTINE_TTL_SECONDS + DAY) == 1
        assert not os.path.lexists(moved)


class TestRemoval:
    @pytest.mark.parametrize("with_file", [False, True], ids=["empty", "holding-a-file"])
    def test_rmtree_force_removes_a_tree_holding_one(self, tmp_path: Path, with_file: bool) -> None:
        tree = tmp_path / "t"
        locked = tree / "a" / "locked"
        (locked / "deeper").mkdir(parents=True)
        if with_file:
            (locked / "deeper" / "f").write_text("x")
        _lock(locked / "deeper")
        _lock(locked)

        assert pcf.rmtree_force(tree) is True
        assert not os.path.lexists(tree)

    def test_a_link_inside_one_is_never_followed_or_changed(self, tmp_path: Path) -> None:
        outside = tmp_path / "outside"
        outside.mkdir()
        (outside / "keep").write_text("x")
        os.chmod(outside, stat.S_IRUSR | stat.S_IXUSR)
        tree = tmp_path / "t"
        locked = tree / "locked"
        locked.mkdir(parents=True)
        (locked / "link").symlink_to(outside, target_is_directory=True)
        _lock(locked)

        assert pcf.rmtree_force(tree) is True
        assert (outside / "keep").read_text() == "x"
        assert stat.S_IMODE(os.lstat(outside).st_mode) == stat.S_IRUSR | stat.S_IXUSR

    def test_the_root_is_left_as_it_is(self, tmp_path: Path) -> None:
        tree = tmp_path / "t"
        (tree / "locked").mkdir(parents=True)
        _lock(tree / "locked")
        os.chmod(tree, stat.S_IRWXU)

        assert platform_compat.grant_owner_dir_access(tree) == []
        assert stat.S_IMODE(os.lstat(tree).st_mode) == stat.S_IRWXU
        assert stat.S_IMODE(os.lstat(tree / "locked").st_mode) == stat.S_IRWXU

    def test_more_sibling_dirs_than_the_descriptor_limit_are_all_opened(
        self, tmp_path: Path
    ) -> None:
        resource = pytest.importorskip("resource")
        soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
        limit = max(int(fd) for fd in os.listdir("/dev/fd")) + 17
        if soft != resource.RLIM_INFINITY and soft <= limit:
            pytest.skip("the descriptor limit is already too low to lower")
        tree = tmp_path / "t"
        siblings = [tree / f"s{i:04d}" for i in range(limit + 8)]
        for sibling in siblings:
            (sibling / "locked").mkdir(parents=True)
            _lock(sibling / "locked")

        resource.setrlimit(resource.RLIMIT_NOFILE, (limit, hard))
        try:
            shut = platform_compat.grant_owner_dir_access(tree)
        finally:
            resource.setrlimit(resource.RLIMIT_NOFILE, (soft, hard))

        assert shut == []
        for sibling in siblings:
            assert stat.S_IMODE(os.lstat(sibling / "locked").st_mode) & stat.S_IRWXU == stat.S_IRWXU


class TestSiblingSweeps:
    def test_the_work_root_reclaims_an_idle_tree_holding_one(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        home = tmp_path / "home"
        home.mkdir()
        monkeypatch.setattr(wr, "config_dir", lambda: home)
        tree = wr.allocate_work("k")
        (tree / "locked").mkdir()
        _age(tree)
        _lock(tree / "locked")

        assert wr.sweep_work_root(now=WRITTEN + wr.IDLE_GRACE_SECONDS + DAY) == 1
        assert not os.path.lexists(tree)

    def test_the_work_root_keeps_a_recent_rewrite_behind_one(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        home = tmp_path / "home"
        home.mkdir()
        monkeypatch.setattr(wr, "config_dir", lambda: home)
        tree = wr.allocate_work("k")
        locked = tree / "locked"
        locked.mkdir()
        (locked / "data").write_text("x")
        _age(tree)
        now = WRITTEN + wr.IDLE_GRACE_SECONDS + DAY
        # Rewritten in place a minute ago: no directory time moves.
        os.utime(locked / "data", (now - 60, now - 60))
        _lock(locked)

        assert wr.sweep_work_root(now=now) == 0
        assert (locked / "data").read_text() == "x"


class TestRecentRewriteBehindALockedDoor:
    def test_the_scratch_sweep_keeps_it(self, scratch_root: Path) -> None:
        tree = _dead_tree("rewritten", with_file=True)
        locked = tree / "fx" / "locked"
        os.chmod(locked, stat.S_IRWXU)
        os.utime(locked / "out.txt", (LATER - 60, LATER - 60))
        _lock(locked)

        assert sc.sweep_dead_scratch(now=LATER) == 0
        assert (locked / "out.txt").read_text() == "x"
