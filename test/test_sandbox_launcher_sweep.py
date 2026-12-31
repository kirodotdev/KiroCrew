"""Regression tests for namespace launcher file placement and cleanup sweep.

Verifies:
  (a) namespace_argv() writes the launcher to ~/.kirocrew/run/ with PID in name
  (b) cleanup_stale_sandbox_profiles() removes dead-PID files (.py and .sb)
  (c) cleanup_stale_sandbox_profiles() removes old-mtime live-PID files (age-based)
  (d) cleanup_stale_sandbox_profiles() sweeps legacy /tmp files (age threshold only)
  (e) OverflowError from absurdly long PID strings is handled gracefully
  (f) makedirs-failure falls back to system tmpdir
  (g) run_dir is created with mode 0o700
  (h) non-conforming filenames are left untouched
"""

from __future__ import annotations

import logging
import os
import sys
import time
from pathlib import Path
from unittest.mock import patch

import pytest

import kiro_crew.sandbox as sandbox_mod
from kiro_crew.sandbox import (
    _LAUNCHER_MAX_AGE_SECONDS,
    _ensure_run_dir,
    cleanup_stale_sandbox_profiles,
    namespace_argv,
)


@pytest.fixture()
def fake_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Redirect HOME so the sandbox run dir resolves under ``tmp_path/.kirocrew``.

    The run dir moved from ``os.path.expanduser("~")/".kirocrew"/"run"`` to
    ``config_dir()/run`` (data home now ``~/.kiro/crew``). ``config_dir()`` reads
    ``KIROCREW_HOME`` (pinned to a different tmp dir by conftest), so also
    redirect ``sandbox.config_dir`` to ``tmp_path/".kirocrew"`` — keeping the
    ``.kirocrew/run`` layout these tests assert. ``expanduser``/``HOME`` are still
    patched for the non-run-dir ``~`` lookups in this module.
    """
    monkeypatch.setenv("HOME", str(tmp_path))
    (tmp_path / ".kirocrew").mkdir()
    monkeypatch.setattr("os.path.expanduser", lambda p: str(tmp_path) + p[1:] if p.startswith("~") else p)
    monkeypatch.setattr("kiro_crew.sandbox.config_dir", lambda: tmp_path / ".kirocrew")
    return tmp_path


@pytest.fixture(autouse=True)
def _pin_ssh_accept_new(monkeypatch: pytest.MonkeyPatch) -> None:
    """Pin ``_ssh_supports_accept_new`` at the seam ``_build_launcher_script`` reads.

    The real probe runs the host's ``ssh -V``. It is ``lru_cache``d, but any test
    that clears the cache (``TestSshSupportsAcceptNew`` does) hands the next
    launcher-building test in the process a real spawn -- 32 across the three
    launcher suites on a five-run hygiene sweep, a host program none of them is about
    (test-hygiene class 7). ``True`` is what a modern host answers.
    """
    monkeypatch.setattr("kiro_crew.sandbox._ssh_supports_accept_new", lambda: True)


@pytest.fixture(autouse=True)
def _isolated_legacy_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Point the legacy /tmp sweep at an empty per-test dir.

    Without this, cleanup_stale_sandbox_profiles() sweeps the REAL /tmp and
    any stale kirocrew_sandbox_*.py files on the host inflate removal counts.
    Tests that exercise the legacy sweep pass legacy_dir= explicitly.
    """
    empty = tmp_path / "isolated_legacy"
    empty.mkdir(exist_ok=True)
    monkeypatch.setattr("kiro_crew.sandbox._LEGACY_LAUNCHER_DIR", str(empty))
    return empty


class TestNamespaceArgvPlacement:
    """namespace_argv() launcher lands in ~/.kirocrew/run/ with PID."""

    @staticmethod
    def _launcher_of(argv: list[str]) -> str:
        """The generated launcher script within *argv*.

        Located by suffix rather than a fixed index: the argv is
        ``[python, *interpreter_flags, launcher_path, *real_argv]`` and that flag
        list is itself a security control that can legitimately grow (it gained
        ``-I -S`` to stop startup-time code execution), so indexing would make
        these placement tests break on unrelated hardening.
        """
        return next(a for a in argv if a.endswith(".py"))

    @patch("kiro_crew.sandbox.detect_backend", return_value="namespace")
    def test_launcher_in_run_dir(self, _mock_detect, fake_home: Path):
        run_dir = fake_home / ".kirocrew" / "run"
        result = namespace_argv(["kiro-cli", "--version"])

        assert len(result) >= 2
        launcher = self._launcher_of(result)
        assert launcher.startswith(str(run_dir)), f"launcher {launcher} not under {run_dir}"

    @patch("kiro_crew.sandbox.detect_backend", return_value="namespace")
    def test_launcher_has_pid_in_name(self, _mock_detect, fake_home: Path):
        result = namespace_argv(["kiro-cli", "--version"])
        launcher = Path(self._launcher_of(result))
        # Filename pattern: kirocrew_sandbox_{pid}_{random}.py
        assert launcher.name.startswith(f"kirocrew_sandbox_{os.getpid()}_")
        assert launcher.suffix == ".py"

    @patch("kiro_crew.sandbox.detect_backend", return_value="namespace")
    def test_launcher_is_executable(self, _mock_detect, fake_home: Path):
        result = namespace_argv(["kiro-cli", "--version"])
        launcher = self._launcher_of(result)
        stat = os.stat(launcher)
        assert stat.st_mode & 0o700 == 0o700


class TestRunDirMode:
    """_ensure_run_dir() creates directory with 0o700 permissions."""

    def test_run_dir_mode_0o700(self, fake_home: Path):
        run_dir = _ensure_run_dir()
        stat = os.stat(run_dir)
        assert stat.st_mode & 0o777 == 0o700

    def test_run_dir_mode_enforced_on_existing(self, fake_home: Path):
        """Even if the dir already exists with wrong perms, chmod fixes it."""
        run_dir = fake_home / ".kirocrew" / "run"
        run_dir.mkdir(parents=True, mode=0o755)
        result = _ensure_run_dir()
        stat = os.stat(result)
        assert stat.st_mode & 0o777 == 0o700

    def test_makedirs_failure_falls_back(self, fake_home: Path, monkeypatch: pytest.MonkeyPatch):
        """If makedirs raises, fall back to system tmpdir."""
        # Create a regular file at the expected dir path to cause makedirs failure
        kirocrew_dir = fake_home / ".kirocrew"
        kirocrew_dir.mkdir(parents=True, exist_ok=True)
        # Put a regular file where "run" dir should be
        (kirocrew_dir / "run").write_text("blocker")

        run_dir = _ensure_run_dir()
        import tempfile
        assert run_dir == tempfile.gettempdir()


class TestCleanupSweep:
    """cleanup_stale_sandbox_profiles() sweeps both .py and .sb dead-PID files."""

    def test_removes_dead_pid_py(self, fake_home: Path):
        run_dir = fake_home / ".kirocrew" / "run"
        run_dir.mkdir(parents=True)
        # PID 99999999 is almost certainly dead
        dead_file = run_dir / "kirocrew_sandbox_99999999_abc123.py"
        dead_file.write_text("# dead launcher")

        removed = cleanup_stale_sandbox_profiles(data_home=sandbox_mod.config_dir())
        assert not dead_file.exists()
        assert removed == 1

    def test_removes_dead_pid_sb(self, fake_home: Path):
        run_dir = fake_home / ".kirocrew" / "run"
        run_dir.mkdir(parents=True)
        dead_file = run_dir / "kirocrew_sandbox_99999999_xyz789.sb"
        dead_file.write_text("(version 1)")

        removed = cleanup_stale_sandbox_profiles(data_home=sandbox_mod.config_dir())
        assert not dead_file.exists()
        assert removed == 1

    def test_removes_old_mtime_live_pid(self, fake_home: Path):
        """Age-based reaping: old file removed even if tagged PID is alive."""
        run_dir = fake_home / ".kirocrew" / "run"
        run_dir.mkdir(parents=True)
        # Use our own PID — definitely alive
        live_file = run_dir / f"kirocrew_sandbox_{os.getpid()}_old123.py"
        live_file.write_text("# old launcher")
        # Set mtime to 2 hours ago (well past threshold)
        old_time = time.time() - _LAUNCHER_MAX_AGE_SECONDS - 100
        os.utime(live_file, (old_time, old_time))

        removed = cleanup_stale_sandbox_profiles(data_home=sandbox_mod.config_dir())
        assert not live_file.exists()
        assert removed == 1

    def test_keeps_fresh_live_pid(self, fake_home: Path):
        """Fresh file with live PID is kept."""
        run_dir = fake_home / ".kirocrew" / "run"
        run_dir.mkdir(parents=True)
        live_file = run_dir / f"kirocrew_sandbox_{os.getpid()}_fresh123.py"
        live_file.write_text("# fresh launcher")

        removed = cleanup_stale_sandbox_profiles(data_home=sandbox_mod.config_dir())
        assert live_file.exists()
        assert removed == 0

    def test_keeps_live_pid_sb(self, fake_home: Path):
        run_dir = fake_home / ".kirocrew" / "run"
        run_dir.mkdir(parents=True)
        live_file = run_dir / f"kirocrew_sandbox_{os.getpid()}_live456.sb"
        live_file.write_text("(version 1)")

        removed = cleanup_stale_sandbox_profiles(data_home=sandbox_mod.config_dir())
        assert live_file.exists()
        assert removed == 0

    def test_overflow_error_resilience(self, fake_home: Path):
        """Absurdly long digit string doesn't crash the sweep."""
        run_dir = fake_home / ".kirocrew" / "run"
        run_dir.mkdir(parents=True)
        # PID that exceeds sys.maxsize causing OverflowError in os.kill
        huge_pid = "9" * 30  # 30 digits > sys.maxsize on 64-bit
        bad_file = run_dir / f"kirocrew_sandbox_{huge_pid}_x.py"
        bad_file.write_text("# overflow")
        # Also add a normal dead-PID file to confirm sweep continues
        normal_dead = run_dir / "kirocrew_sandbox_99999999_y.py"
        normal_dead.write_text("# dead")

        removed = cleanup_stale_sandbox_profiles(data_home=sandbox_mod.config_dir())
        # Both should be removed (huge via age fallback or error, normal via dead-PID)
        assert not normal_dead.exists()
        assert removed >= 1  # at least the normal dead one

    def test_legacy_tmp_sweep(self, fake_home: Path, tmp_path: Path):
        """Legacy /tmp files are swept by age threshold."""
        legacy_dir = tmp_path / "legacy_tmp"
        legacy_dir.mkdir()
        # Old legacy file
        old_legacy = legacy_dir / "kirocrew_sandbox_abc123.py"
        old_legacy.write_text("# old legacy")
        old_time = time.time() - _LAUNCHER_MAX_AGE_SECONDS - 100
        os.utime(old_legacy, (old_time, old_time))
        # Fresh legacy file (should be kept)
        fresh_legacy = legacy_dir / "kirocrew_sandbox_fresh.py"
        fresh_legacy.write_text("# fresh legacy")

        removed = cleanup_stale_sandbox_profiles(legacy_dir=str(legacy_dir), data_home=sandbox_mod.config_dir())
        assert not old_legacy.exists()
        assert fresh_legacy.exists()
        assert removed == 1

    def test_legacy_sweep_ignores_non_py(self, fake_home: Path, tmp_path: Path):
        """Legacy sweep only touches .py files."""
        legacy_dir = tmp_path / "legacy_tmp2"
        legacy_dir.mkdir()
        non_py = legacy_dir / "kirocrew_sandbox_abc.txt"
        non_py.write_text("not a launcher")
        old_time = time.time() - _LAUNCHER_MAX_AGE_SECONDS - 100
        os.utime(non_py, (old_time, old_time))

        removed = cleanup_stale_sandbox_profiles(legacy_dir=str(legacy_dir), data_home=sandbox_mod.config_dir())
        assert non_py.exists()
        assert removed == 0

    def test_ignores_nonconforming_filenames(self, fake_home: Path):
        run_dir = fake_home / ".kirocrew" / "run"
        run_dir.mkdir(parents=True)
        # Wrong prefix
        f1 = run_dir / "other_file_99999999_abc.py"
        f1.write_text("# unrelated")
        # Wrong suffix
        f2 = run_dir / "kirocrew_sandbox_99999999_abc.txt"
        f2.write_text("# unrelated")
        # No PID (no underscore separator)
        f3 = run_dir / "kirocrew_sandbox_nopid.py"
        f3.write_text("# unrelated")
        # Right prefix, right suffix, but non-digit PID
        f4 = run_dir / "kirocrew_sandbox_notapid_abc.py"
        f4.write_text("# unrelated")

        removed = cleanup_stale_sandbox_profiles(data_home=sandbox_mod.config_dir())
        assert f1.exists()
        assert f2.exists()
        assert f3.exists()
        assert f4.exists()
        assert removed == 0

    def test_no_run_dir_is_noop(self, fake_home: Path):
        """If ~/.kirocrew/run/ doesn't exist, no crash."""
        removed = cleanup_stale_sandbox_profiles(data_home=sandbox_mod.config_dir())  # should not raise
        assert removed == 0


class TestTheSweepIsRootedAtTheHomeItIsHanded:
    """``cleanup_stale_sandbox_profiles(data_home=...)`` never asks ``config_dir()``.

    The sweep runs on the maintenance pool. A pool thread that resolves the data
    home for itself resolves it whenever it is scheduled: under the suite, that
    was routinely after the queuing test had dropped its ``KIROCREW_HOME`` pin,
    and the third full-run audit counted 60+ ``mkdir`` calls on the operator's
    real ``~/.kiro/crew`` from ``mc-maint`` threads, plus the retired-snapshot
    ``rmtree`` and the legacy-residue marker aimed at the same tree. The caller
    that knows the home resolves it on its own thread and hands it in.
    """

    def test_an_explicit_home_is_used_and_config_dir_is_never_consulted(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import kiro_crew.sandbox as sandbox

        def _forbidden():
            raise AssertionError("the sweep resolved the data home on the pool thread")

        monkeypatch.setattr(sandbox, "config_dir", _forbidden)
        home = tmp_path / "handed-home"
        retired = home / "run" / "kiro-cli-snapshots"
        retired.mkdir(parents=True)
        (retired / "gen-1").write_bytes(b"old binary copy")

        removed = cleanup_stale_sandbox_profiles(
            legacy_dir=str(tmp_path / "no-legacy"), data_home=home
        )

        assert removed >= 1, "the retired snapshot tree under the handed home was not reclaimed"
        assert not retired.exists()

    def test_the_session_manager_resolves_the_home_when_it_builds_the_deps(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The deps lambda carries a home resolved at construction, not at run time."""
        import kiro_crew.session as session_mod

        pinned = tmp_path / "pinned-home"
        pinned.mkdir()
        monkeypatch.setattr(session_mod, "config_dir", lambda: pinned)
        seen: list[Path | None] = []
        monkeypatch.setattr(
            session_mod,
            "cleanup_stale_sandbox_profiles",
            lambda *, data_home=None, **_kw: seen.append(data_home) or 0,
        )
        manager = session_mod.SessionManager.__new__(session_mod.SessionManager)
        deps = session_mod.SessionManager._cleanup_deps(manager)

        # Simulate the pool thread running the job AFTER the home has moved on.
        monkeypatch.setattr(session_mod, "config_dir", lambda: tmp_path / "somewhere-else")
        deps.cleanup_stale_sandbox_profiles()

        assert seen == [pinned]


# An mtime from 2001: older than any age threshold, and no clock read in the test.
_LONG_AGO = 1_000_000_000


class TestCleanupSweepDirectoryArms:
    """Both ways the sweep opens an artifact directory: the Windows listing and the POSIX pinned fd."""

    @pytest.fixture()
    def windows_arm(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Take the Windows listing arm, and leave the mount-source sweeps out of the count."""
        from kiro_crew import platform_compat, sandbox_mount_sweep

        monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
        monkeypatch.setattr(
            sandbox_mount_sweep, "_cleanup_stale_sandbox_mount_sources", lambda **_kw: 0
        )
        monkeypatch.setattr(
            sandbox_mount_sweep, "_cleanup_legacy_mount_source_residue", lambda _home: 0
        )
        monkeypatch.setattr(
            sandbox_mount_sweep, "_cleanup_retired_acp_snapshot_dir", lambda _home: 0
        )

    def test_windows_arm_removes_stale_and_dead_pid_files(
        self, fake_home: Path, windows_arm: None
    ) -> None:
        run_dir = fake_home / ".kirocrew" / "run"
        run_dir.mkdir(parents=True)
        stale = run_dir / f"kirocrew_sandbox_{os.getpid()}_old.py"
        stale.write_text("# old launcher")
        os.utime(stale, (_LONG_AGO, _LONG_AGO))
        dead = run_dir / "kirocrew_sandbox_99999999_dead.py"
        dead.write_text("# dead launcher")
        fresh = run_dir / f"kirocrew_sandbox_{os.getpid()}_fresh.py"
        fresh.write_text("# fresh launcher")

        removed = cleanup_stale_sandbox_profiles(data_home=sandbox_mod.config_dir())

        assert not stale.exists()
        assert not dead.exists()
        assert fresh.exists()
        assert removed == 2

    def test_windows_arm_refuses_a_linked_run_dir(
        self,
        fake_home: Path,
        windows_arm: None,
        monkeypatch: pytest.MonkeyPatch,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        from kiro_crew import platform_compat

        run_dir = fake_home / ".kirocrew" / "run"
        run_dir.mkdir(parents=True)
        dead = run_dir / "kirocrew_sandbox_99999999_dead.py"
        dead.write_text("# dead launcher")
        monkeypatch.setattr(
            platform_compat, "is_link_or_junction", lambda path: str(path) == str(run_dir)
        )

        with caplog.at_level(logging.WARNING, logger="kiro_crew.sandbox"):
            removed = cleanup_stale_sandbox_profiles(data_home=sandbox_mod.config_dir())

        assert dead.exists()
        assert removed == 0
        assert "Refusing to sweep linked or non-directory artifact directory" in caplog.text

    @pytest.mark.skipif(sys.platform == "win32", reason="the pinned-fd arm is POSIX only")
    def test_posix_arm_refuses_a_symlinked_run_dir(
        self, fake_home: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        target = fake_home / "elsewhere"
        target.mkdir()
        dead = target / "kirocrew_sandbox_99999999_dead.py"
        dead.write_text("# dead launcher")
        (fake_home / ".kirocrew" / "run").symlink_to(target, target_is_directory=True)

        with caplog.at_level(logging.WARNING, logger="kiro_crew.sandbox"):
            removed = cleanup_stale_sandbox_profiles(data_home=sandbox_mod.config_dir())

        assert dead.exists()
        assert removed == 0
        assert "Refusing to sweep linked or non-directory artifact directory" in caplog.text

    @pytest.mark.skipif(sys.platform == "win32", reason="the pinned-fd arm is POSIX only")
    def test_posix_arm_refuses_a_run_path_that_is_a_file(
        self, fake_home: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        (fake_home / ".kirocrew" / "run").write_text("not a directory")

        with caplog.at_level(logging.WARNING, logger="kiro_crew.sandbox"):
            removed = cleanup_stale_sandbox_profiles(data_home=sandbox_mod.config_dir())

        assert removed == 0
        assert "Refusing to sweep linked or non-directory artifact directory" in caplog.text
