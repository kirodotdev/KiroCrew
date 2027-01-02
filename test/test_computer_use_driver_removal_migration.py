"""The gateway removes the old downloaded driver's files, and nothing else, after bind.

``computer_use.driver_removal_migration`` runs once per start from
``maintenance._kick_driver_removal``. It removes a closed list under
``<data-home>/computer-use/``, refuses a link at the leaf or at a listed entry, adds
the owner's write bit back to the read-only directories the installer sealed, logs one
WARNING line (the gateway's default level), leaves a held entry for the next start,
touches nothing unless this process holds the data home's gateway lock, and never opens
the keystone or the native check's record.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import stat
import threading
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace

import pytest

from kiro_crew import gateway_lock, platform_compat
from kiro_crew.atomic_write import rename_with_retry
from kiro_crew.computer_use import check_record
from kiro_crew.computer_use import driver_removal_migration as mig

_LOGGER = mig.__name__
_POSIX_LINKS = pytest.mark.skipif(os.name == "nt", reason="POSIX symlinks; junctions are proof W1")


@pytest.fixture
def sole_gateway(tmp_path: Path) -> Iterator[None]:
    """This process holds the data home's lock, as a running gateway does."""
    with gateway_lock.GatewayLock(tmp_path):
        yield


pytestmark = pytest.mark.usefixtures("sole_gateway")


def _names(directory: Path) -> list[str]:
    return sorted(p.name for p in directory.iterdir())


def _plant(home: Path) -> Path:
    """An older release's tree: a sealed version, staging, the private home and records."""
    leaf = check_record.leaf_dir(home)
    version = leaf / "driver" / "0.47.8"
    (version / "bin").mkdir(parents=True)
    (version / "bin" / "driver").write_bytes(b"\x7fELF")
    (version / "LICENSE").write_text("license", encoding="utf-8")
    (leaf / "driver" / ".staging-abc123" / "tree").mkdir(parents=True)
    (leaf / "driver" / ".staging-abc123" / "tree" / "x").write_text("x", encoding="utf-8")
    (leaf / "home" / ".config").mkdir(parents=True)
    (leaf / "home" / ".config" / "state").write_text("s", encoding="utf-8")
    for name in mig.FILES:
        (leaf / name).write_text("{}", encoding="utf-8")
    (leaf / check_record.RECORD_FILE).write_text('{"entries": []}', encoding="utf-8")
    if os.name != "nt":
        # As ``install._make_read_only`` left a version: no write bit on a file, 0o555 dirs.
        for dirpath, _dirs, files in os.walk(version, topdown=False):
            for name in files:
                os.chmod(os.path.join(dirpath, name), 0o444)
            os.chmod(dirpath, 0o555)
    return leaf


def _keystone(home: Path) -> Path:
    path = home / "computer_use.json"
    path.write_text(json.dumps({"enabled": True, "driver": "upstream"}), encoding="utf-8")
    return path


def _warning_lines(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [
        r.getMessage() for r in caplog.records if r.name == _LOGGER and r.levelno == logging.WARNING
    ]


def test_a_planted_tree_loses_only_the_listed_files(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    leaf = _plant(tmp_path)
    (leaf / "notes.txt").write_text("not ours to judge", encoding="utf-8")
    keystone = _keystone(tmp_path)
    keystone_bytes = keystone.read_bytes()
    record_bytes = (leaf / check_record.RECORD_FILE).read_bytes()

    with caplog.at_level(logging.INFO, logger=_LOGGER):
        outcome = mig.run(tmp_path)

    assert outcome.removed == (*mig.TREES, *mig.FILES)
    assert (outcome.refused, outcome.left) == ((), ())
    assert sorted(p.name for p in leaf.iterdir()) == [check_record.RECORD_FILE, "notes.txt"]
    assert (leaf / check_record.RECORD_FILE).read_bytes() == record_bytes
    assert keystone.read_bytes() == keystone_bytes
    assert len(_warning_lines(caplog)) == 1
    assert "removed driver, home, install.json" in _warning_lines(caplog)[0]


def test_a_second_pass_finds_nothing_and_logs_nothing(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    _plant(tmp_path)
    mig.run(tmp_path)
    caplog.clear()  # the first pass's own WARNING line is not the second pass's
    with caplog.at_level(logging.INFO, logger=_LOGGER):
        assert mig.run(tmp_path) == mig.Removal()
    assert _warning_lines(caplog) == []


def test_a_home_with_no_leaf_is_left_as_it_is(tmp_path: Path) -> None:
    before = _names(tmp_path)
    assert mig.run(tmp_path) == mig.Removal()
    assert _names(tmp_path) == before


@pytest.fixture
def unlocked_home(tmp_path: Path) -> Path:
    """A second data home, whose lock this process does not hold."""
    home = tmp_path / "other"
    home.mkdir()
    return home


def test_nothing_is_touched_unless_this_process_holds_the_gateway_lock(
    unlocked_home: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """An older gateway may still run the driver from this tree. It would hold the lock."""
    leaf = _plant(unlocked_home)
    before = sorted(leaf.rglob("*"))

    # The lock of another home is held here (``sole_gateway``), and proves nothing.
    assert mig.run(unlocked_home) == mig.Removal(not_sole_gateway=True)
    (line,) = _warning_lines(caplog)
    assert "does not hold the data home's gateway lock" in line

    with gateway_lock.GatewayLock(unlocked_home):
        pass
    assert mig.run(unlocked_home) == mig.Removal(not_sole_gateway=True), "released again"
    assert sorted(leaf.rglob("*")) == before

    with gateway_lock.GatewayLock(unlocked_home):
        assert mig.run(unlocked_home).removed == (*mig.TREES, *mig.FILES)


def test_the_lock_answer_does_not_read_the_pid_stamp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """On Windows the lock hides the stamp from every other handle, the holder's own too."""

    def _hidden(home: Path) -> gateway_lock.LockHolder:
        raise gateway_lock.LockProbeError(home / gateway_lock.LOCK_FILENAME, OSError(13, "locked"))

    _plant(tmp_path)
    monkeypatch.setattr(gateway_lock, "lock_holder", _hidden)
    assert mig.run(tmp_path).removed == (*mig.TREES, *mig.FILES)


@pytest.mark.parametrize("name", ["notes.txt", "9.9.9"])
def test_a_driver_folder_that_holds_something_else_is_left_whole(tmp_path: Path, name: str) -> None:
    """``driver/`` goes only with the pinned version and staging directories in it."""
    leaf = _plant(tmp_path)
    if name == "9.9.9":
        (leaf / "driver" / name).mkdir()
    else:
        (leaf / "driver" / name).write_text("mine", encoding="utf-8")
    before = sorted((leaf / "driver").rglob("*"))

    outcome = mig.run(tmp_path)

    assert outcome.refused == ("driver",)
    assert sorted((leaf / "driver").rglob("*")) == before
    assert outcome.removed == ("home", *mig.FILES)


@pytest.mark.skipif(os.name == "nt", reason="POSIX binds the removal to the inode")
def test_a_driver_folder_replaced_after_it_was_read_is_not_removed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _plant(tmp_path)
    outside = tmp_path / "outside"
    (outside / "0.47.8").mkdir(parents=True)
    (outside / "0.47.8" / "keep").write_text("keep", encoding="utf-8")
    real = mig._only_the_installers

    def swapped(driver: Path) -> bool:
        rename_with_retry(driver, tmp_path / "moved")
        driver.symlink_to(outside, target_is_directory=True)
        return real(driver)

    monkeypatch.setattr(mig, "_only_the_installers", swapped)
    assert "driver" in mig.run(tmp_path).left
    assert (outside / "0.47.8" / "keep").read_text(encoding="utf-8") == "keep"


@_POSIX_LINKS
@pytest.mark.parametrize("name", ["0.47.8", ".staging-linked"])
def test_a_link_inside_the_driver_folder_is_left_and_never_followed(
    tmp_path: Path, name: str
) -> None:
    leaf = _plant(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep").write_text("keep", encoding="utf-8")
    link = leaf / "driver" / name
    if link.exists():
        assert platform_compat.rmtree_force(link)
    link.symlink_to(outside, target_is_directory=True)

    assert mig.run(tmp_path).refused == ("driver",)
    assert name in _names(leaf / "driver")
    assert link.is_symlink() and (outside / "keep").read_text(encoding="utf-8") == "keep"


@_POSIX_LINKS
@pytest.mark.parametrize("name", mig.TREES)
def test_a_link_at_a_tree_is_refused_and_never_followed(tmp_path: Path, name: str) -> None:
    leaf = _plant(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep").write_text("keep", encoding="utf-8")
    assert platform_compat.rmtree_force(leaf / name)
    (leaf / name).symlink_to(outside, target_is_directory=True)

    outcome = mig.run(tmp_path)

    assert outcome.refused == (name,)
    assert (leaf / name).is_symlink()
    assert (outside / "keep").read_text(encoding="utf-8") == "keep"
    assert name not in outcome.removed and "install.json" in outcome.removed


@_POSIX_LINKS
def test_a_link_at_a_file_is_refused_and_its_target_kept(tmp_path: Path) -> None:
    leaf = _plant(tmp_path)
    target = tmp_path / "elsewhere.json"
    target.write_text("{}", encoding="utf-8")
    (leaf / "install.json").unlink()
    (leaf / "install.json").symlink_to(target)

    outcome = mig.run(tmp_path)

    assert "install.json" in outcome.refused
    assert (leaf / "install.json").is_symlink() and target.exists()


@_POSIX_LINKS
def test_a_linked_leaf_is_refused_whole(tmp_path: Path) -> None:
    real = tmp_path / "real-leaf"
    real.mkdir()
    (real / "install.json").write_text("{}", encoding="utf-8")
    (tmp_path / check_record.LEAF).symlink_to(real, target_is_directory=True)

    outcome = mig.run(tmp_path)

    assert outcome == mig.Removal(refused=(check_record.LEAF,))
    assert (real / "install.json").exists()


def test_a_junction_that_reads_as_a_directory_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """On Windows ``lstat`` reports a junction as a directory; its name-surrogate tag is
    what marks it, so the pass asks ``lstat_is_name_surrogate`` before the kind."""
    leaf = _plant(tmp_path)
    junction = os.lstat(leaf / "home").st_ino
    monkeypatch.setattr(
        platform_compat, "lstat_is_name_surrogate", lambda info: info.st_ino == junction
    )

    outcome = mig.run(tmp_path)

    assert outcome.refused == ("home",)
    assert (leaf / "home" / ".config" / "state").read_text(encoding="utf-8") == "s"
    assert "driver" in outcome.removed


def test_an_entry_of_another_kind_is_refused(tmp_path: Path) -> None:
    leaf = check_record.leaf_dir(tmp_path)
    (leaf / "install.json").mkdir(parents=True)
    (leaf / "home").write_text("not a directory", encoding="utf-8")

    outcome = mig.run(tmp_path)

    assert outcome.refused == ("home", "install.json")
    assert (leaf / "install.json").is_dir() and (leaf / "home").is_file()


def test_a_held_entry_stays_for_the_next_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """A file another process holds open on Windows fails the removal; the next start
    removes it, since there is no marker."""
    leaf = _plant(tmp_path)
    real_tree, real_unlink = platform_compat.rmtree_force, os.unlink

    def held_tree(path, **kwargs):  # type: ignore[no-untyped-def]
        if Path(path).name == "driver":
            return False
        return real_tree(path, **kwargs)

    def held_unlink(path, *args, **kwargs):  # type: ignore[no-untyped-def]
        if Path(path).name == "install.json":
            raise PermissionError(13, "held", str(path))
        return real_unlink(path, *args, **kwargs)

    with monkeypatch.context() as held, caplog.at_level(logging.INFO, logger=_LOGGER):
        held.setattr(platform_compat, "rmtree_force", held_tree)
        held.setattr(mig.os, "unlink", held_unlink)
        first = mig.run(tmp_path)
    assert first.left == ("driver", "install.json")
    assert (leaf / "driver").is_dir() and (leaf / "install.json").exists()
    (line,) = _warning_lines(caplog)
    assert "left for the next start driver, install.json" in line

    second = mig.run(tmp_path)
    assert second.removed == ("driver", "install.json")
    assert sorted(p.name for p in leaf.iterdir()) == [check_record.RECORD_FILE]


@pytest.mark.skipif(os.name == "nt", reason="POSIX modes")
def test_the_read_only_version_is_made_writable_without_following_a_link(tmp_path: Path) -> None:
    leaf = _plant(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    os.chmod(outside, 0o555)
    version = leaf / "driver" / "0.47.8"
    os.chmod(version, stat.S_IRWXU)
    (version / "out").symlink_to(outside, target_is_directory=True)
    os.chmod(version, 0o555)

    assert mig.run(tmp_path).removed[:1] == ("driver",)

    assert stat.S_IMODE(os.stat(outside).st_mode) == 0o555
    os.chmod(outside, stat.S_IRWXU)


def test_an_unreadable_leaf_is_left_for_the_next_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _plant(tmp_path)

    def refused(_home: object) -> mig.Removal:
        raise PermissionError(13, "denied")

    monkeypatch.setattr(mig, "remove_downloaded_driver_files", refused)
    assert mig.run(tmp_path).left == (f"{check_record.LEAF} (PermissionError)",)


def test_the_kick_runs_the_pass_on_a_worker_thread_as_a_tracked_task(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.dashboard import server as srv

    leaf = _plant(tmp_path)
    monkeypatch.setattr(srv, "data_home", lambda: tmp_path)
    threads: list[int] = []
    real_run = mig.run

    def _recording_run(home: Path) -> mig.Removal:
        threads.append(threading.get_ident())
        return real_run(home)

    monkeypatch.setattr(mig, "run", _recording_run)
    state = SimpleNamespace(_background_tasks=set())

    async def _run() -> int:
        srv._kick_driver_removal(state)  # type: ignore[arg-type]
        assert len(state._background_tasks) == 1
        await asyncio.wait_for(asyncio.gather(*state._background_tasks), timeout=30)
        return threading.get_ident()

    loop_thread = asyncio.run(_run())
    assert len(threads) == 1 and threads[0] != loop_thread, "the pass ran on the loop thread"
    assert sorted(p.name for p in leaf.iterdir()) == [check_record.RECORD_FILE]
    assert state._background_tasks == set()


def test_a_failing_kick_is_logged_not_raised(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    from kiro_crew.dashboard import server as srv

    def _boom() -> Path:
        raise RuntimeError("boom")

    monkeypatch.setattr(srv, "data_home", _boom)
    state = SimpleNamespace(_background_tasks=set())

    async def _run() -> None:
        srv._kick_driver_removal(state)  # type: ignore[arg-type]
        await asyncio.wait_for(asyncio.gather(*state._background_tasks), timeout=30)

    with caplog.at_level(logging.WARNING, logger=srv.logger.name):
        asyncio.run(_run())
    assert any("old driver's files failed" in r.getMessage() for r in caplog.records)
