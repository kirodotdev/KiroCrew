"""An owner-only step reads the mode back before it says the path is private.

A filesystem that takes its modes from its mount options (FAT, exFAT) accepts a
``chmod`` and keeps the mode it had. The call returning is therefore no proof,
so each owner-only step on the start path reads the mode back:

* the data home (``config.paths.ensure_data_home``) warns;
* ``.env`` (``config.loader_credentials.enforce_env_permissions``) warns;
* the startup sweep (``owner_only_files``) counts the entry as one it could not
  tighten, so its warning fires and its "Removed" line does not.

Each one warns and goes on: a gateway whose home is on such a mount still starts.
The mount is stood in for by ``chmod``/``fchmod`` that return without changing
anything, patched at the OS calls so the real code paths run.
"""

from __future__ import annotations

import errno
import logging
import os
import stat
from collections.abc import Iterator
from pathlib import Path

import pytest

from kiro_crew import owner_only_files as oof
from kiro_crew import platform_compat
from kiro_crew.config import loader_credentials, paths

pytestmark = pytest.mark.skipif(not platform_compat.IS_POSIX, reason="POSIX mode bits")

_HOME_WARNING = "Cannot restrict the data home"
_ENV_WARNING = "SECURITY: cannot enforce owner-only permissions on"


@pytest.fixture(autouse=True)
def _umask_022() -> Iterator[None]:
    previous = os.umask(0o022)
    try:
        yield
    finally:
        os.umask(previous)


def _mode(path: Path | str) -> int:
    return stat.S_IMODE(os.lstat(path).st_mode)


def _ignore_mode_changes(monkeypatch: pytest.MonkeyPatch) -> list[object]:
    """Make every ``chmod``/``fchmod`` return success and change nothing.

    Returns the list of attempted targets, so a test can show the step did try.
    """
    calls: list[object] = []

    def _chmod(path: object, mode: int, *_a: object, **_k: object) -> None:
        calls.append(path)

    def _fchmod(fd: int, mode: int) -> None:
        calls.append(fd)

    monkeypatch.setattr(os, "chmod", _chmod)
    monkeypatch.setattr(os, "fchmod", _fchmod)
    # The by-name fallback is chosen by membership in os.supports_*, which a
    # replaced os.chmod is not in: keep the platform's real mechanism selected.
    monkeypatch.setattr(oof, "_file_chmod_supported", lambda **_k: True)
    return calls


def _refuse_mode_changes(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*args: object, **kwargs: object) -> None:
        raise PermissionError(errno.EPERM, os.strerror(errno.EPERM))

    monkeypatch.setattr(os, "chmod", refuse)
    monkeypatch.setattr(os, "fchmod", refuse)
    monkeypatch.setattr(oof, "_file_chmod_supported", lambda **_k: True)


def _messages(caplog: pytest.LogCaptureFixture, logger_name: str, needle: str) -> list[str]:
    return [
        r.getMessage() for r in caplog.records if r.name == logger_name and needle in r.getMessage()
    ]


# ── the data home ────────────────────────────────────────────────────────────


def _existing_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "home"
    home.mkdir(mode=0o755)
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    return home


def test_a_home_whose_mode_the_mount_kept_is_warned_about_and_still_usable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    home = _existing_home(tmp_path, monkeypatch)
    calls = _ignore_mode_changes(monkeypatch)

    with caplog.at_level(logging.WARNING, logger=paths.logger.name):
        assert paths.ensure_data_home() == home.resolve()

    assert home.resolve() in [
        Path(os.fspath(c)) for c in calls if not isinstance(c, int)
    ], "the test did not reach the home's chmod"
    assert _mode(home) == 0o755
    messages = _messages(caplog, paths.logger.name, _HOME_WARNING)
    assert len(messages) == 1, messages
    message = messages[0]
    assert str(home.resolve()) in message
    assert "may be readable by other users" in message
    assert "0755" in message, "the warning names the mode that survived"
    assert "Traceback" not in caplog.text, "an ignored chmod is not an unexpected error"
    assert (home / "crew-log").is_dir(), "the crew log root is still established"


def test_a_home_whose_mode_changed_logs_no_warning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    home = _existing_home(tmp_path, monkeypatch)

    with caplog.at_level(logging.WARNING, logger=paths.logger.name):
        paths.ensure_data_home()

    assert _mode(home) == 0o700
    assert _messages(caplog, paths.logger.name, _HOME_WARNING) == []


def test_off_posix_the_home_s_mode_bits_are_not_read_as_access(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Windows reports a mode with group and other bits for every folder."""
    home = _existing_home(tmp_path, monkeypatch)
    monkeypatch.setattr(platform_compat, "IS_POSIX", False)
    monkeypatch.setattr(platform_compat, "restrict_dir_to_owner", lambda _path: None)

    with caplog.at_level(logging.WARNING, logger=paths.logger.name):
        paths.ensure_data_home()

    assert _mode(home) == 0o755
    assert _messages(caplog, paths.logger.name, _HOME_WARNING) == []


# ── .env ─────────────────────────────────────────────────────────────────────


def _env_file(tmp_path: Path) -> Path:
    env = tmp_path / ".env"
    env.write_text("TELEGRAM_BOT_TOKEN=x\n", encoding="utf-8")
    env.chmod(0o644)
    return env


def test_an_env_file_whose_mode_the_mount_kept_gets_the_security_warning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    env = _env_file(tmp_path)
    calls = _ignore_mode_changes(monkeypatch)

    with caplog.at_level(logging.WARNING, logger=loader_credentials.logger.name):
        loader_credentials.enforce_env_permissions(env)  # must not raise

    assert calls == [env], "the test did not reach the chmod"
    assert _mode(env) == 0o644
    assert _messages(caplog, loader_credentials.logger.name, _ENV_WARNING) == [
        f"{_ENV_WARNING} {env}"
    ]


def test_an_env_file_whose_mode_changed_logs_no_warning(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    env = _env_file(tmp_path)

    with caplog.at_level(logging.WARNING, logger=loader_credentials.logger.name):
        loader_credentials.enforce_env_permissions(env)

    assert _mode(env) == 0o600
    assert _messages(caplog, loader_credentials.logger.name, _ENV_WARNING) == []


def test_off_posix_the_env_file_is_neither_chmodded_nor_warned_about(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    env = _env_file(tmp_path)
    calls = _ignore_mode_changes(monkeypatch)
    monkeypatch.setattr(platform_compat, "IS_POSIX", False)

    with caplog.at_level(logging.WARNING, logger=loader_credentials.logger.name):
        loader_credentials.enforce_env_permissions(env)

    assert calls == []
    assert _messages(caplog, loader_credentials.logger.name, _ENV_WARNING) == []


# ── the startup sweep ────────────────────────────────────────────────────────


def _loose_store(home: Path) -> tuple[Path, Path]:
    """A ``sessions`` store at ``0755`` holding one transcript at ``0644``."""
    sessions = home / "sessions"
    sessions.mkdir()
    sessions.chmod(0o755)
    transcript = sessions / "old.jsonl"
    transcript.write_text("{}\n", encoding="utf-8")
    transcript.chmod(0o644)
    return sessions, transcript


def test_the_sweep_does_not_count_a_mode_change_the_mount_ignored(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sessions, transcript = _loose_store(tmp_path)
    calls = _ignore_mode_changes(monkeypatch)

    report = oof.tighten_stores_to_owner(
        tmp_path, ("sessions",), max_seconds=30.0, max_entries=1_000
    )

    assert len(calls) == 2, "the sweep did not try the directory and the file"
    assert (_mode(sessions), _mode(transcript)) == (0o755, 0o644)
    assert report.tightened == 0
    assert report.errors == 2
    assert report.mode_kept == 2
    assert report.complete, "an ignored chmod does not end the walk"


def test_the_startup_sweep_warns_instead_of_saying_it_removed_access(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    _loose_store(tmp_path)
    _ignore_mode_changes(monkeypatch)

    with caplog.at_level(logging.INFO, logger=oof.logger.name):
        report = oof.tighten_data_home(tmp_path)  # must not raise

    assert report.tightened == 0
    assert _messages(caplog, oof.logger.name, "Removed group/other access") == []
    warnings = [
        r.getMessage()
        for r in caplog.records
        if r.name == oof.logger.name and r.levelno >= logging.WARNING
    ]
    assert len(warnings) == 1, warnings
    assert warnings[0].startswith(
        "SECURITY: Owner-only sweep of the data home could not tighten 2 "
    )


def test_a_startup_sweep_that_stops_early_still_reports_what_it_could_not_tighten(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    sessions, _transcript = _loose_store(tmp_path)
    for name in ("b.jsonl", "c.jsonl"):
        (sessions / name).write_text("{}\n", encoding="utf-8")
        (sessions / name).chmod(0o644)
    _ignore_mode_changes(monkeypatch)
    # Enough to reach the folder, too little to finish: the roots and the folder cost
    # an entry each, and so does each of the three transcripts.
    budget = len(oof.STARTUP_SWEEP_ROOTS) + 3
    monkeypatch.setattr(oof, "STARTUP_SWEEP_MAX_ENTRIES", budget)

    with caplog.at_level(logging.INFO, logger=oof.logger.name):
        report = oof.tighten_data_home(tmp_path)

    assert not report.complete, "the test did not exercise an early stop"
    assert report.mode_kept >= 1
    assert report.errors >= 1, "the sweep stopped before it tried any entry"
    assert report.tightened == 0
    assert _messages(caplog, oof.logger.name, "Removed group/other access") == []
    assert len(_messages(caplog, oof.logger.name, "stopped early (entry budget of")) == 1
    assert _messages(caplog, oof.logger.name, "SECURITY: Owner-only sweep") == [
        "SECURITY: Owner-only sweep of the data home could not tighten "
        f"{report.mode_kept} entr(ies); they keep their current permissions"
    ]


def test_a_startup_sweep_reports_refused_changes_when_its_entry_budget_runs_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    sessions, _ = _loose_store(tmp_path)
    sessions.chmod(0o700)  # Reach the transcripts without needing to narrow the directory.
    for name in ("b.jsonl", "c.jsonl"):
        (sessions / name).write_text("{}\n", encoding="utf-8")
        (sessions / name).chmod(0o644)
    _refuse_mode_changes(monkeypatch)
    monkeypatch.setattr(oof, "STARTUP_SWEEP_MAX_ENTRIES", len(oof.STARTUP_SWEEP_ROOTS) + 3)

    with caplog.at_level(logging.WARNING, logger=oof.logger.name):
        report = oof.tighten_data_home(tmp_path)

    assert not report.complete
    assert report.mode_kept >= 1
    assert report.tightened == 0
    assert len(_messages(caplog, oof.logger.name, "stopped early (entry budget of")) == 1
    assert _messages(caplog, oof.logger.name, "SECURITY:") == [
        "SECURITY: Owner-only sweep of the data home could not tighten "
        f"{report.mode_kept} entr(ies); they keep their current permissions"
    ]


def test_a_startup_sweep_that_could_not_open_the_home_names_no_entry_count(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """No entry was visited, so there is no entry the sweep tried and left as it was."""
    with caplog.at_level(logging.INFO, logger=oof.logger.name):
        report = oof.tighten_data_home(tmp_path / "missing")

    assert (report.visited, report.errors, report.complete) == (0, 1, False)
    assert len(_messages(caplog, oof.logger.name, "stopped early (cannot open the root")) == 1
    assert _messages(caplog, oof.logger.name, "could not tighten") == []


def test_a_home_listing_failure_does_not_count_as_a_failed_mode_change(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    for name in oof.STARTUP_SWEEP_ROOTS:
        (tmp_path / name).mkdir(mode=0o700)
    real_scandir = os.scandir

    def refusing_scandir(target: object = ".") -> object:
        if isinstance(target, int):
            raise OSError(errno.EMFILE, os.strerror(errno.EMFILE))
        return real_scandir(target)  # type: ignore[arg-type]

    monkeypatch.setattr(os, "scandir", refusing_scandir)
    with caplog.at_level(logging.WARNING, logger=oof.logger.name):
        report = oof.tighten_data_home(tmp_path)

    assert report.visited >= len(oof.STARTUP_SWEEP_ROOTS)
    assert (report.errors, report.mode_kept, report.tightened) == (1, 0, 0)
    assert len(_messages(caplog, oof.logger.name, "stopped early (cannot list the data home)")) == 1
    assert _messages(caplog, oof.logger.name, "could not tighten") == []


def test_the_startup_sweep_still_says_what_it_removed_when_the_mode_changed(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    sessions, transcript = _loose_store(tmp_path)

    with caplog.at_level(logging.INFO, logger=oof.logger.name):
        report = oof.tighten_data_home(tmp_path)

    assert (_mode(sessions), _mode(transcript)) == (0o700, 0o600)
    assert (report.tightened, report.errors) == (2, 0)
    assert len(_messages(caplog, oof.logger.name, "Removed group/other access from 2 ")) == 1


@pytest.mark.parametrize("by_name", [False, True], ids=["platform-mechanism", "by-name"])
def test_a_file_whose_mode_the_mount_kept_is_not_reported_tightened(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, by_name: bool
) -> None:
    """Both ways a file's mode is changed read it back: Linux's and the by-name one."""
    planted = tmp_path / "memory.db-wal"
    planted.write_text("x", encoding="utf-8")
    planted.chmod(0o644)
    if by_name:
        monkeypatch.setattr(oof, "_proc_fd_chmod_available", lambda: False)
    calls = _ignore_mode_changes(monkeypatch)

    assert oof._tighten_entry(str(planted)) is False

    assert len(calls) == 1, "the test did not reach the chmod"
    assert _mode(planted) == 0o644


@pytest.mark.parametrize("afterwards", ["removed", "replaced"])
def test_a_file_that_is_gone_at_the_read_back_is_not_reported_as_keeping_its_mode(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    afterwards: str,
) -> None:
    """A log rolled over, or a sidecar removed, between the by-name chmod and its read-back."""
    planted = tmp_path / "audit.log"
    planted.write_text("x", encoding="utf-8")
    planted.chmod(0o644)
    real_chmod = os.chmod

    def _chmod_then_lose_the_name(
        path: str, mode: int, *, dir_fd: int | None = None, **_k: object
    ) -> None:
        real_chmod(path, mode, dir_fd=dir_fd)  # Linux has no no-follow chmod
        if afterwards == "replaced":
            # Renamed over while both exist, so the new file cannot reuse the inode.
            successor = tmp_path / "audit.log.next"
            successor.write_text("y", encoding="utf-8")
            os.replace(successor, planted)  # rename-ok: the rename is the event under test
        else:
            planted.unlink()

    monkeypatch.setattr(oof, "_proc_fd_chmod_available", lambda: False)
    monkeypatch.setattr(oof, "_file_chmod_supported", lambda **_k: True)
    monkeypatch.setattr(os, "chmod", _chmod_then_lose_the_name)

    with caplog.at_level(logging.INFO, logger=oof.logger.name):
        report = oof.tighten_data_home(tmp_path)

    assert report.complete, report
    assert (report.tightened, report.mode_kept, report.errors) == (0, 0, 0)
    assert _messages(caplog, oof.logger.name, "could not tighten") == []
    assert _messages(caplog, oof.logger.name, "Removed group/other access") == []


def test_the_by_name_mechanism_reports_a_mode_change_that_took_effect(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The read-back after a by-name chmod is relative to the same directory descriptor."""
    planted = tmp_path / "audit.log"
    planted.write_text("x", encoding="utf-8")
    planted.chmod(0o644)
    real_chmod = os.chmod

    def _chmod(path: str, mode: int, *, dir_fd: int | None = None, **_k: object) -> None:
        # Linux has no no-follow chmod, so the stand-in drops that argument only.
        real_chmod(path, mode, dir_fd=dir_fd)

    monkeypatch.setattr(oof, "_proc_fd_chmod_available", lambda: False)
    monkeypatch.setattr(oof, "_file_chmod_supported", lambda **_k: True)
    monkeypatch.setattr(os, "chmod", _chmod)
    dir_fd = os.open(tmp_path, os.O_RDONLY)
    try:
        expected = os.stat(planted.name, dir_fd=dir_fd, follow_symlinks=False)
        assert oof._chmod_file_to_owner(planted.name, expected, dir_fd=dir_fd) is True
    finally:
        os.close(dir_fd)

    assert _mode(planted) == 0o600
