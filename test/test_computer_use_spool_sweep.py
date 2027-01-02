"""Computer-use screenshots expire after 24 hours, with no new capture needed.

Every test works in its own temp folder. The module under test is imported inside the
tests, so that the two loop tests fail on their own assertion without it.
"""

from __future__ import annotations

import asyncio
import dataclasses
import gc
import importlib.util
import os
import tempfile
import threading
import time
from pathlib import Path
from types import ModuleType
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from runtime_reconcile_helpers import _cleanup

from conftest import make_dir_link
from kiro_crew import platform_compat
from kiro_crew.computer_use import capture_macos
from kiro_crew.computer_use import service as service_mod
from kiro_crew.computer_use.types import SCREENSHOT_DIR_NAME, AppRef, Snapshot
from kiro_crew.session_cleanup import SessionCleanup
from kiro_crew.testing.harness import harness_environment
from kiro_crew.watchdog import SessionWatchdog

_HOUR = 3600
_JPEG = b"\xff\xd8\xff\xd9"


@pytest.fixture
def sweeper() -> ModuleType:
    from kiro_crew.computer_use import spool_sweep

    return spool_sweep


@pytest.fixture
def temp_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "temp"
    root.mkdir()
    monkeypatch.setattr(service_mod.tempfile, "tempdir", str(root))
    monkeypatch.delenv("XDG_RUNTIME_DIR", raising=False)
    monkeypatch.setenv("KIROCREW_HARNESS_USER_TEMP", str(root))
    return root


@pytest.fixture
def folder(temp_root: Path) -> Path:
    path = temp_root / SCREENSHOT_DIR_NAME
    path.mkdir(mode=0o700)
    return path


def _dirs(sweeper: ModuleType) -> list[str]:
    return sweeper.spool_dirs(tempfile.gettempdir(), os.environ.get("XDG_RUNTIME_DIR", ""))


def _age(path: Path, hours: float) -> None:
    then = time.time() - hours * _HOUR
    os.utime(path, (then, then))


def _frame(folder: Path, tag: str, hours: float) -> Path:
    path = folder / f"shot-1769472013411-{tag:_<8}.jpeg"
    path.write_bytes(_JPEG)
    _age(path, hours)
    return path


def test_a_frame_past_a_day_goes_and_a_fresh_one_stays(sweeper: ModuleType, folder: Path) -> None:
    old = _frame(folder, "old", 24.1)
    fresh = _frame(folder, "fresh", 23.9)
    assert sweeper.remove_expired_frames([str(folder)]) == 1
    assert not old.exists()
    assert fresh.read_bytes() == _JPEG


def test_a_frame_in_a_cloud_backed_folder_expires(
    sweeper: ModuleType, folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    old = _frame(folder, "old", 48)
    real_pin = platform_compat.pin_directory

    def pin(path: str, *, links_only: bool = False) -> int:
        if not links_only:
            raise NotADirectoryError(path)
        return real_pin(path, links_only=links_only)

    monkeypatch.setattr(platform_compat, "pin_directory", pin)
    assert sweeper.remove_expired_frames([str(folder)]) == 1
    assert not old.exists()


@pytest.mark.parametrize("writer", ["service", "capture_macos"])
def test_a_frame_a_real_writer_named_is_recognised(
    sweeper: ModuleType, temp_root: Path, writer: str
) -> None:
    """The name rule is held to the writers; Windows uses the same ``mkstemp`` call."""
    if writer == "service":
        snap = Snapshot(
            app=AppRef(name="A", pid=1, bundle_id="com.acme.a", window_id=7),
            elements=(),
            captured_at=time.monotonic(),
            image_jpeg=_JPEG,
            image_width=1,
            image_height=1,
        )
        path = Path(service_mod.ComputerUseService()._persist_image(snap).image_path)
    else:
        path = Path(capture_macos.persist_jpeg(_JPEG))
    assert path.is_file()
    assert sweeper.remove_expired_frames(_dirs(sweeper)) == 0
    _age(path, 25)
    assert sweeper.remove_expired_frames(_dirs(sweeper)) == 1
    assert not path.exists()


@pytest.mark.parametrize(
    "name",
    [
        "notes.txt",
        "shot-1769472013411.jpeg",
        "shot-holiday.jpeg",
        "shot-1769472013411-abcdefgh.png",
        "shot-1769472013411-abcdefgh.jpeg.bak",
        "my-shot-1769472013411-abcdefgh.jpeg",
    ],
)
def test_a_foreign_file_stays_whatever_its_age(
    sweeper: ModuleType, folder: Path, name: str
) -> None:
    foreign = folder / name
    foreign.write_bytes(b"mine")
    _age(foreign, 24 * 400)
    assert sweeper.remove_expired_frames([str(folder)]) == 0
    assert foreign.read_bytes() == b"mine"


def test_a_folder_with_a_frames_name_stays(sweeper: ModuleType, folder: Path) -> None:
    nested = folder / "shot-1769472013411-abcdefgh.jpeg"
    nested.mkdir()
    _age(nested, 48)
    assert sweeper.remove_expired_frames([str(folder)]) == 0
    assert nested.is_dir()


def test_a_link_in_the_folder_is_not_followed_or_removed(
    sweeper: ModuleType, folder: Path, tmp_path: Path
) -> None:
    target = tmp_path / "outside.jpeg"
    target.write_bytes(b"outside")
    _age(target, 48)
    link = folder / "shot-1769472013411-abcdefgh.jpeg"
    try:
        link.symlink_to(target)
    except OSError:
        pytest.skip("this account cannot make links")
    if os.utime in os.supports_follow_symlinks:
        then = time.time() - 48 * _HOUR
        os.utime(link, (then, then), follow_symlinks=False)
    assert sweeper.remove_expired_frames([str(folder)]) == 0
    assert link.is_symlink()
    assert target.read_bytes() == b"outside"


def test_a_link_at_the_folders_name_is_not_followed(
    sweeper: ModuleType, temp_root: Path, tmp_path: Path
) -> None:
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    kept = _frame(elsewhere, "kept", 48)
    make_dir_link(temp_root / SCREENSHOT_DIR_NAME, elsewhere)
    assert sweeper.remove_expired_frames(_dirs(sweeper)) == 0
    assert kept.exists()


@pytest.mark.skipif(not platform_compat.IS_POSIX, reason="Windows reports no owner")
def test_another_accounts_folder_is_left_alone(
    sweeper: ModuleType, folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    kept = _frame(folder, "kept", 48)
    monkeypatch.setattr(platform_compat, "stat_owned_by_current_user", lambda _st: False)
    assert sweeper.remove_expired_frames([str(folder)]) == 0
    assert kept.exists()


def test_a_frame_that_cannot_be_removed_is_skipped(
    sweeper: ModuleType, folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stuck = _frame(folder, "a_stuck", 48)
    others = [_frame(folder, tag, 48) for tag in ("b", "c")]
    real = platform_compat.PinnedDirectory.unlink

    def unlink(self: Any, name: str) -> None:
        if name == stuck.name:
            raise PermissionError(name)
        real(self, name)

    monkeypatch.setattr(platform_compat.PinnedDirectory, "unlink", unlink)
    assert sweeper.remove_expired_frames([str(folder)]) == 2
    assert stuck.exists()
    assert not any(path.exists() for path in others)


@pytest.mark.skipif(platform_compat.IS_POSIX, reason="POSIX removes a file that is open")
def test_a_frame_in_use_is_skipped_on_windows(sweeper: ModuleType, folder: Path) -> None:
    busy = _frame(folder, "busy", 48)
    with busy.open("rb"):
        assert sweeper.remove_expired_frames([str(folder)]) == 0
    assert busy.exists()


def test_a_missing_folder_is_not_made(sweeper: ModuleType, temp_root: Path) -> None:
    assert sweeper.remove_expired_frames(_dirs(sweeper)) == 0
    assert os.listdir(temp_root) == []


@pytest.mark.parametrize("fallback", ["runtime", "mac"])
def test_a_frame_in_a_fallback_goes_after_the_cause_is_gone(
    sweeper: ModuleType,
    folder: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    fallback: str,
) -> None:
    """A writer used the fallback while something held the spool's name, as nothing does now."""
    parent = tmp_path / fallback
    other = parent / SCREENSHOT_DIR_NAME
    other.mkdir(parents=True, mode=0o700)
    old, fresh = _frame(other, "old", 48), _frame(other, "fresh", 1)
    monkeypatch.delenv("KIROCREW_HARNESS_USER_TEMP", raising=False)
    monkeypatch.setattr(sweeper.spool, "private_dir", lambda _path: True)
    monkeypatch.setattr(os, "confstr", lambda _n: str(tmp_path / "mac"), raising=False)
    if fallback == "runtime":
        monkeypatch.setenv("XDG_RUNTIME_DIR", str(parent))
    assert str(other) in _dirs(sweeper), "a gateway with no redirect sweeps the real folders"
    assert sweeper.remove_expired_frames(_dirs(sweeper)) == 1
    assert not old.exists()
    assert fresh.exists()


def test_the_writer_and_the_sweep_name_the_same_mac_folder(
    sweeper: ModuleType, temp_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With the spool's name held, a Mac capture falls back; a test run redirects both."""
    (temp_root / SCREENSHOT_DIR_NAME).write_bytes(b"a file holds the name")
    user_temp = tmp_path / "user-temp"
    user_temp.mkdir(mode=0o700)
    monkeypatch.setattr(sweeper.spool, "private_dir", lambda _path: True)
    monkeypatch.setenv("KIROCREW_HARNESS_USER_TEMP", str(user_temp))
    path = Path(capture_macos.persist_jpeg(_JPEG))
    assert path.parent == user_temp / SCREENSHOT_DIR_NAME
    _age(path, 25)
    assert sweeper.remove_expired_frames(_dirs(sweeper)) == 1
    assert not path.exists()


@pytest.mark.asyncio
async def test_with_no_usable_temp_folder_the_gateway_starts_and_sweeps_the_rest(
    sweeper: ModuleType,
    temp_root: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    folder, runtime = temp_root / SCREENSHOT_DIR_NAME, tmp_path / "run" / SCREENSHOT_DIR_NAME
    folder.mkdir()
    runtime.mkdir(parents=True)
    old, old_in_runtime = _frame(folder, "old", 48), _frame(runtime, "old", 48)
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(runtime.parent))
    monkeypatch.setenv("KIROCREW_HARNESS_USER_TEMP", str(tmp_path / "none"))
    service, _ = _cleanup(candidates=[])

    monkeypatch.setattr(tempfile, "tempdir", None)
    with monkeypatch.context() as broken:
        gone = str(tmp_path / "gone")
        broken.setattr(tempfile, "_candidate_tempdir_list", lambda: [gone])
        # A gateway start imports the module: a private copy, so no other test sees it.
        spec = importlib.util.spec_from_file_location("spool_sweep_at_start", sweeper.__file__)
        assert spec is not None and spec.loader is not None
        started = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(started)
        with caplog.at_level("WARNING", logger=started.logger.name):
            await started.sweep(service)
    assert not old_in_runtime.exists()
    assert old.exists()
    assert [r.getMessage() for r in caplog.records if "no usable temp folder" in r.getMessage()]

    monkeypatch.setattr(tempfile, "_candidate_tempdir_list", lambda: [str(temp_root)])
    await started.sweep(service)
    service._deps.get_maintenance_executor().shutdown(wait=True)
    assert not old.exists()


def test_only_a_test_gateway_gets_its_own_mac_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(os, "confstr", lambda _n: "/per/user/T/", raising=False)
    monkeypatch.delenv("KIROCREW_HARNESS_USER_TEMP", raising=False)
    rig = harness_environment(tmp_path, tmp_path / "src")
    assert rig["KIROCREW_HARNESS_USER_TEMP"] == str(tmp_path)
    assert "KIROCREW_HARNESS_USER_TEMP" not in os.environ
    assert capture_macos.spool.darwin_user_temp() == "/per/user/T/"
    monkeypatch.setenv("KIROCREW_HARNESS_USER_TEMP", "/the/run")
    assert harness_environment(tmp_path, tmp_path)["KIROCREW_HARNESS_USER_TEMP"] == "/the/run"


def test_a_test_run_reaches_no_real_screenshot_folder(sweeper: ModuleType) -> None:
    """A test that drives the cleanup loop, or a gateway it starts, sweeps these."""
    assert _dirs(sweeper) == [os.path.join(tempfile.gettempdir(), SCREENSHOT_DIR_NAME)]
    assert os.environ["KIROCREW_HARNESS_USER_TEMP"] == tempfile.gettempdir()


# ── the gateway's cleanup loop ──


_OTHER_TICK_STEPS = (
    "_sweep_session_roots",
    "_sweep_sandbox_artifacts",
    "_sweep_session_pid_mappings",
    "_maybe_sweep_session_token_mappings",
    "_sweep_member_pid_bindings",
    "_sweep_session_staging_temps",
    "_sweep_shell_audit_log",
    "_maybe_prune_pycache",
    "_sweep_periodic_pids",
    "_sweep_untracked_mcps",
    "_reconcile_runtimes_hook",
)


@pytest.mark.asyncio
async def test_the_loop_removes_an_expired_frame_as_it_starts(
    folder: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fallback = tmp_path / "run" / SCREENSHOT_DIR_NAME
    fallback.mkdir(parents=True)
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(fallback.parent))
    old, fresh = _frame(folder, "old", 48), _frame(folder, "fresh", 1)
    old_in_fallback = _frame(fallback, "old", 48)
    service, _ = _cleanup(candidates=[])
    pool = service._deps.get_maintenance_executor()

    async def no_tick(_self: Any, _interval: float) -> None:
        await asyncio.sleep(0)  # the boot passes are queued
        await asyncio.get_running_loop().run_in_executor(pool, lambda: None)  # and have run

    with patch.object(SessionCleanup, "_run_cleanup_ticks", no_tick):
        await service._cleanup_loop()
    pool.shutdown(wait=True)
    assert not old.exists()
    assert not old_in_fallback.exists()
    assert fresh.exists()


@pytest.mark.asyncio
async def test_a_stop_during_the_start_passes_is_not_an_error(folder: Path) -> None:
    """An exception nobody reads is written to the gateway's crash log."""
    service, _ = _cleanup(candidates=[])
    pool = service._deps.get_maintenance_executor()
    release = threading.Event()
    pool.submit(release.wait)  # the one worker is busy, so both passes stay pending
    reported: list[dict[str, Any]] = []
    asyncio.get_running_loop().set_exception_handler(
        lambda _loop, context: reported.append(context)
    )

    async def stop_at_once(_self: Any, _interval: float) -> None:
        await asyncio.sleep(0)

    try:
        with patch.object(SessionCleanup, "_run_cleanup_ticks", stop_at_once):
            await service._cleanup_loop()
        for _ in range(5):
            await asyncio.sleep(0)
        gc.collect()
    finally:
        release.set()
        pool.shutdown(wait=True)
    assert reported == []


@pytest.mark.asyncio
@pytest.mark.parametrize("fails", [False, True], ids=["works", "fails"])
async def test_every_tick_removes_what_expired_since(
    folder: Path, monkeypatch: pytest.MonkeyPatch, fails: bool
) -> None:
    """A pass that fails does not stop the loop, and the next one catches up."""
    old = _frame(folder, "old", 48)
    service, _ = _cleanup(candidates=[])
    pool = service._deps.get_maintenance_executor()
    done = asyncio.Event()
    service._deps = dataclasses.replace(service._deps, get_shutdown_signal=lambda: done)
    service._owner._watchdog = SessionWatchdog([])
    wakes = 0
    real_names = platform_compat.PinnedDirectory.names

    def names(self: Any) -> list[str]:
        if fails and wakes == 1:
            raise RuntimeError("planted")
        return real_names(self)

    def adopt(_self: Any) -> float:
        nonlocal wakes
        wakes += 1
        if wakes == 3:
            done.set()
        return 0.01

    monkeypatch.setattr(platform_compat.PinnedDirectory, "names", names)
    with (
        patch.object(SessionCleanup, "_adopt_idle_policy", adopt),
        patch.multiple(SessionCleanup, **{name: AsyncMock() for name in _OTHER_TICK_STEPS}),
    ):
        await service._run_cleanup_ticks(0.01)
    pool.shutdown(wait=True)
    assert wakes == 3
    assert not old.exists()
