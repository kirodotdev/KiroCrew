"""The gateway boot waits, bounded, for a saved workspace root that is not there yet.

A saved root on a volume that unlocks a few seconds after login does not exist when
a login-started gateway fixes its task runner's folder. The boot waits for it up to
``SAVED_WORKSPACE_WAIT_SECS``, one off-loop check at a time; a root that can never
appear (a file in the way) is not waited for.
"""

from __future__ import annotations

import asyncio
import importlib
import importlib.util
import logging
import os
import sys
import threading
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from conftest import requires_symlinks
from kiro_crew.config import loader_locations

_WAIT_MODULE = "kiro_crew.workspace_boot_wait"


def _wait_module() -> object:
    """The boot wait's module, read at test time so its absence fails an assertion."""
    assert importlib.util.find_spec(_WAIT_MODULE) is not None, f"{_WAIT_MODULE} is missing"
    return importlib.import_module(_WAIT_MODULE)


def _pending_check() -> Callable[[], Path | None]:
    check = getattr(loader_locations, "pending_saved_workspace_root", None)
    assert check is not None, "loader_locations has no pending_saved_workspace_root"
    return check


def _save(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, saved: str | None) -> None:
    monkeypatch.delenv("KIROCREW_WORKSPACE", raising=False)
    path = tmp_path / "crewhome" / "workspace_dir"
    path.parent.mkdir()
    if saved is not None:
        path.write_text(f"{saved}\n", encoding="utf-8")
    monkeypatch.setattr(loader_locations, "_workspace_dir_file", lambda: path)


def _read_only_parent(tmp_path: Path, request: pytest.FixtureRequest) -> Path:
    if sys.platform == "win32" or os.geteuid() == 0:
        pytest.skip("a 0o555 directory refuses mkdir only for a non-root POSIX user")
    parent = tmp_path / "mnt"
    parent.mkdir()
    parent.chmod(0o555)
    request.addfinalizer(lambda: parent.chmod(0o755))
    return parent


def _dangling_link(tmp_path: Path, mp: pytest.MonkeyPatch, rq: pytest.FixtureRequest) -> str:
    (tmp_path / "vol").symlink_to(tmp_path / "late-volume", target_is_directory=True)
    return str(tmp_path / "vol" / "ws")


def _link_target_created(tmp_path: Path, mp: pytest.MonkeyPatch, rq: pytest.FixtureRequest) -> str:
    saved = _dangling_link(tmp_path, mp, rq)
    (tmp_path / "late-volume").mkdir()
    return saved


def _child_of_read_only_parent(
    tmp_path: Path, mp: pytest.MonkeyPatch, rq: pytest.FixtureRequest
) -> str:
    return str(_read_only_parent(tmp_path, rq) / "vol" / "ws")


def _child_of_read_only_parent_created(
    tmp_path: Path, mp: pytest.MonkeyPatch, rq: pytest.FixtureRequest
) -> str:
    parent = _read_only_parent(tmp_path, rq)
    parent.chmod(0o755)
    (parent / "vol").mkdir()
    parent.chmod(0o555)
    return str(parent / "vol" / "ws")


def _file_mid_path(tmp_path: Path, mp: pytest.MonkeyPatch, rq: pytest.FixtureRequest) -> str:
    (tmp_path / "blocker").write_text("")
    return str(tmp_path / "blocker" / "ws")


def _link_to_a_file(tmp_path: Path, mp: pytest.MonkeyPatch, rq: pytest.FixtureRequest) -> str:
    (tmp_path / "file").write_text("")
    (tmp_path / "vol").symlink_to(tmp_path / "file")
    return str(tmp_path / "vol" / "ws")


def _existing_root(tmp_path: Path, mp: pytest.MonkeyPatch, rq: pytest.FixtureRequest) -> str:
    (tmp_path / "ws").mkdir()
    return str(tmp_path / "ws")


def _env_override(tmp_path: Path, mp: pytest.MonkeyPatch, rq: pytest.FixtureRequest) -> str:
    saved = _dangling_link(tmp_path, mp, rq)
    mp.setenv("KIROCREW_WORKSPACE", str(tmp_path / "override"))
    return saved


def _relative(tmp_path: Path, mp: pytest.MonkeyPatch, rq: pytest.FixtureRequest) -> str:
    return "relative/ws"


Setup = Callable[[Path, pytest.MonkeyPatch, pytest.FixtureRequest], "str | None"]

_CASES: list[tuple[str, Setup | None, bool]] = [
    ("dangling-link-on-path", _dangling_link, True),
    ("missing-child-under-0o555-parent", _child_of_read_only_parent, True),
    ("link-target-created", _link_target_created, False),
    ("child-under-0o555-parent-created", _child_of_read_only_parent_created, False),
    ("regular-file-mid-path", _file_mid_path, False),
    ("link-to-an-existing-file", _link_to_a_file, False),
    ("saved-root-exists", _existing_root, False),
    ("no-saved-root", None, False),
    ("env-override", _env_override, False),
    ("relative-saved-root", _relative, False),
]
_NEEDS_SYMLINKS = {
    "dangling-link-on-path",
    "link-target-created",
    "link-to-an-existing-file",
    "env-override",
}


@pytest.mark.parametrize(
    ("setup", "pending"),
    [
        pytest.param(
            setup,
            pending,
            id=case_id,
            marks=[requires_symlinks] if case_id in _NEEDS_SYMLINKS else [],
        )
        for case_id, setup, pending in _CASES
    ],
)
def test_pending_truth_table(
    setup: Setup | None,
    pending: bool,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    request: pytest.FixtureRequest,
) -> None:
    _save(tmp_path, monkeypatch, None)
    saved = setup(tmp_path, monkeypatch, request) if setup is not None else None
    if saved is not None:
        loader_locations._workspace_dir_file().write_text(f"{saved}\n", encoding="utf-8")

    answer = _pending_check()()

    if pending:
        assert answer == Path(saved or "")
        assert not os.path.exists(answer)
    else:
        assert answer is None


@requires_symlinks
def test_a_root_whose_volume_appears_is_created_and_no_longer_pending(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest
) -> None:
    saved = _dangling_link(tmp_path, monkeypatch, request)
    _save(tmp_path, monkeypatch, saved)
    assert _pending_check()() == Path(saved)
    # Waiting for it never creates anything through the dangling link.
    assert not os.path.lexists(tmp_path / "late-volume")

    (tmp_path / "late-volume").mkdir()

    assert _pending_check()() is None
    assert (tmp_path / "late-volume" / "ws").is_dir()


class _FakeClock:
    """The wait's loop clock and sleep, advanced only by the wait's own sleeps."""

    def __init__(self) -> None:
        self.now = 0.0
        self.sleeps: list[float] = []

    def time(self) -> float:
        return self.now

    async def sleep(self, delay: float) -> None:
        self.sleeps.append(delay)
        self.now += delay
        await asyncio.sleep(0)


def _install_clock(monkeypatch: pytest.MonkeyPatch, wait_module: object) -> _FakeClock:
    clock = _FakeClock()
    fake_asyncio = SimpleNamespace(
        to_thread=asyncio.to_thread,
        sleep=clock.sleep,
        get_running_loop=lambda: clock,
    )
    monkeypatch.setattr(wait_module, "asyncio", fake_asyncio)
    return clock


class _CountingCheck:
    """Wraps a check, counting calls and the most that ever ran at once."""

    def __init__(self, check: Callable[[], Path | None]) -> None:
        self._check = check
        self._lock = threading.Lock()
        self._running = 0
        self.calls = 0
        self.most_at_once = 0

    def __call__(self) -> Path | None:
        with self._lock:
            self.calls += 1
            self._running += 1
            self.most_at_once = max(self.most_at_once, self._running)
        try:
            return self._check()
        finally:
            with self._lock:
                self._running -= 1


def _start_lines(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [r.getMessage() for r in caplog.records if "is not there yet" in r.getMessage()]


@requires_symlinks
@pytest.mark.asyncio
async def test_the_wait_returns_once_the_root_appears(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    request: pytest.FixtureRequest,
    caplog: pytest.LogCaptureFixture,
) -> None:
    wait_module: Any = _wait_module()
    clock = _install_clock(monkeypatch, wait_module)
    saved = _dangling_link(tmp_path, monkeypatch, request)
    _save(tmp_path, monkeypatch, saved)
    real_check = _pending_check()

    def volume_mounts_on_the_third_check() -> Path | None:
        if check.calls == 3:
            (tmp_path / "late-volume").mkdir()
        return real_check()

    check = _CountingCheck(volume_mounts_on_the_third_check)
    monkeypatch.setattr(loader_locations, "pending_saved_workspace_root", check)
    caplog.set_level(logging.DEBUG, logger=_WAIT_MODULE)

    await asyncio.wait_for(wait_module.wait_for_saved_workspace(), timeout=30)

    assert check.calls == 3
    assert check.most_at_once == 1
    assert clock.sleeps == [wait_module._RECHECK_SECS] * 2
    assert (tmp_path / "late-volume" / "ws").is_dir()
    lines = _start_lines(caplog)
    assert len(lines) == 1
    assert saved in lines[0]
    assert "15s" in lines[0]
    assert "kirocrew setup" in lines[0] and "KIROCREW_WORKSPACE" in lines[0]
    warned = [r for r in caplog.records if r.name == _WAIT_MODULE and r.levelno >= logging.WARNING]
    assert [r.getMessage() for r in warned] == lines


@pytest.mark.asyncio
async def test_the_wait_gives_up_after_the_bound(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    wait_module: Any = _wait_module()
    clock = _install_clock(monkeypatch, wait_module)
    check = _CountingCheck(lambda: tmp_path / "never" / "ws")
    monkeypatch.setattr(loader_locations, "pending_saved_workspace_root", check)
    caplog.set_level(logging.DEBUG, logger=_WAIT_MODULE)

    await asyncio.wait_for(wait_module.wait_for_saved_workspace(), timeout=30)

    bound = wait_module.SAVED_WORKSPACE_WAIT_SECS
    assert bound == 15.0
    assert clock.now == pytest.approx(bound)
    # The first check, then one after each one-second sleep, never two at once.
    assert check.calls == 1 + len(clock.sleeps)
    assert len(clock.sleeps) == int(bound / wait_module._RECHECK_SECS)
    assert check.most_at_once == 1
    assert len(_start_lines(caplog)) == 1
    # Running out is a warning that names the root, so a resolve error after it is
    # not the only line the log keeps.
    gave_up = [
        r for r in caplog.records if r.name == _WAIT_MODULE and "still not there" in r.getMessage()
    ]
    assert len(gave_up) == 1
    assert gave_up[0].levelno == logging.WARNING
    assert str(tmp_path / "never" / "ws") in gave_up[0].getMessage()
    assert "15s" in gave_up[0].getMessage()
    assert "default" not in gave_up[0].msg


@pytest.mark.asyncio
async def test_the_ran_out_warning_names_the_root_the_last_check_returned(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    wait_module: Any = _wait_module()
    _install_clock(monkeypatch, wait_module)
    old_root = tmp_path / "old" / "ws"
    new_root = tmp_path / "new" / "ws"

    def corrected_after_the_first_check() -> Path | None:
        return old_root if check.calls == 1 else new_root

    check = _CountingCheck(corrected_after_the_first_check)
    monkeypatch.setattr(loader_locations, "pending_saved_workspace_root", check)
    caplog.set_level(logging.DEBUG, logger=_WAIT_MODULE)

    await asyncio.wait_for(wait_module.wait_for_saved_workspace(), timeout=30)

    gave_up = [
        r for r in caplog.records if r.name == _WAIT_MODULE and "still not there" in r.getMessage()
    ]
    assert len(gave_up) == 1
    assert gave_up[0].levelno == logging.WARNING
    assert str(new_root) in gave_up[0].getMessage()
    assert str(old_root) not in gave_up[0].getMessage()


@pytest.mark.asyncio
async def test_a_healthy_boot_checks_once_and_logs_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    wait_module: Any = _wait_module()
    clock = _install_clock(monkeypatch, wait_module)
    (tmp_path / "ws").mkdir()
    _save(tmp_path, monkeypatch, str(tmp_path / "ws"))
    check = _CountingCheck(_pending_check())
    monkeypatch.setattr(loader_locations, "pending_saved_workspace_root", check)
    caplog.set_level(logging.DEBUG, logger=_WAIT_MODULE)

    await asyncio.wait_for(wait_module.wait_for_saved_workspace(), timeout=30)

    assert check.calls == 1
    assert clock.sleeps == []
    assert [r for r in caplog.records if r.name == _WAIT_MODULE] == []
