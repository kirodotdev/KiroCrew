"""Tests for the macOS launchd pod backend.

These run on EVERY platform: like ``test_pod_systemd.py`` fakes ``systemctl``, they fake
``launchctl`` at the module boundary, so a Linux CI runner exercises the darwin
code path without launchd being present. That matters because the repo's macOS CI
job is deliberately narrow — without these, the backend would ship with no
coverage at all.
"""

from __future__ import annotations

import errno
import os
import plistlib
import subprocess

import pytest

from kiro_crew import gateway_lock, platform_compat
from kiro_crew.pod import home_liveness, launchd
from kiro_crew.pod import runtime as rt
from kiro_crew.pod import runtime_home, runtime_lifecycle
from kiro_crew.pod.config import PodConfig
from kiro_crew.testing.clock import ManualClock


def _cp(stdout: str = "", returncode: int = 0, stderr: str = "") -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess(args=[], returncode=returncode, stdout=stdout, stderr=stderr)


@pytest.fixture
def cfg(tmp_path, monkeypatch) -> PodConfig:
    monkeypatch.setenv("HOME", str(tmp_path))
    # Windows Path.home() reads USERPROFILE, not HOME — without this the plist
    # dir resolved to the runner's REAL profile, and a plist left by one test
    # made another test's teardown sweep think the name had been reclaimed.
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("KIROCREW_POD_ROOT", str(tmp_path / "pods"))
    monkeypatch.setenv("KIROCREW_POD_ENV_DIR", str(tmp_path / "pods-env"))
    monkeypatch.setenv("KIROCREW_POD_ARTIFACTS_DIR", str(tmp_path / "artifacts"))
    return PodConfig.load()


@pytest.fixture(autouse=True)
def _no_real_launchctl(monkeypatch):
    """Never drive a real service manager from the launchd unit tests."""
    monkeypatch.setattr(launchd, "require_backend", lambda: None)
    monkeypatch.setattr(rt, "require_backend", lambda: None)


@pytest.mark.parametrize(
    ("platform", "is_macos", "is_windows"),
    [("darwin", True, False), ("win32", False, True)],
)
def test_up_user_bus_preflight_is_linux_only(
    monkeypatch, platform: str, is_macos: bool, is_windows: bool
):
    """A pod-up preflight must never drive launchd or Task Scheduler."""
    from kiro_crew.pod import cli as pod_cli

    monkeypatch.setattr(rt, "IS_LINUX", False)
    monkeypatch.setattr(rt, "IS_MACOS", is_macos)
    monkeypatch.setattr(rt, "IS_WINDOWS", is_windows)
    monkeypatch.setattr(rt.sys, "platform", platform)
    monkeypatch.setattr(
        rt,
        "require_backend",
        lambda: pytest.fail("off-Linux pod up reached the user-bus preflight"),
    )

    pod_cli._require_up_user_bus("smoke")


# plist rendering
def test_plist_declares_no_resource_ceiling(cfg):
    """macOS cannot enforce the cgroup ceiling, so the plist must not imply it.

    This is the documented decision, not an oversight: RLIMIT_AS bounds one
    process's address space, not resident memory and not the subprocess tree the
    gateway spawns, so any limit key here would read as the 4G guarantee while
    delivering something materially weaker. Asserted so nobody "improves" it.
    """
    body = launchd.render_plist(cfg, "smoke")
    for key in (
        "SoftResourceLimits",
        "HardResourceLimits",
        "MemoryMax",
        "CPUQuota",
        "ProcessType",
    ):
        assert key not in body, f"{key} must not be emitted — see launchd module docstring"


def test_plist_boots_the_named_pod_through_python(cfg):
    body = launchd.render_plist(cfg, "smoke")
    argv = body["ProgramArguments"]
    assert argv[-3:] == ["pod", "_run", "smoke"]
    assert body["Label"] == "dev.kirocrew.pod.kirocrew-pod.smoke"
    assert body["RunAtLoad"] is True
    # Restart on crash, but never fight a deliberate bootout.
    assert body["KeepAlive"] == {"SuccessfulExit": False}


def test_plist_routes_logs_to_files_since_launchd_has_no_journal(cfg):
    body = launchd.render_plist(cfg, "smoke")
    out, err = launchd.log_paths(cfg, "smoke")
    assert body["StandardOutPath"] == str(out)
    assert body["StandardErrorPath"] == str(err)


def test_plist_is_valid_and_written_per_pod(cfg):
    dst = launchd.write_plist(cfg, "smoke")
    assert dst.name == "dev.kirocrew.pod.kirocrew-pod.smoke.plist"
    # Deliberately NOT ~/Library/LaunchAgents: launchd loads that directory at
    # login, which would resurrect pods after a reboot — the systemd path is
    # transient (start, never enable) and macOS must match.
    assert dst.parent == cfg.pods_dir
    assert "LaunchAgents" not in str(dst)
    with dst.open("rb") as fh:
        parsed = plistlib.load(fh)
    assert parsed["Label"] == "dev.kirocrew.pod.kirocrew-pod.smoke"


def test_label_honours_a_hermetic_unit_prefix(cfg, monkeypatch):
    """A test plane must not be able to collide with a developer's real pods."""
    monkeypatch.setenv("KIROCREW_POD_UNIT_PREFIX", "kirocrew-pod-test")
    hermetic = PodConfig.load()
    assert launchd.pod_label(hermetic, "smoke") == "dev.kirocrew.pod.kirocrew-pod-test.smoke"
    # The default plane carries its prefix segment too: without it, the default
    # prefix is a strict prefix of every custom plane's labels and a hermetic
    # plane's pods surface in the default plane's listing.
    assert launchd.pod_label(cfg, "smoke") == "dev.kirocrew.pod.kirocrew-pod.smoke"
    assert not launchd.pod_label(cfg, "").startswith(launchd.pod_label(hermetic, ""))
    assert not launchd.pod_label(hermetic, "").startswith(launchd.pod_label(cfg, ""))


def test_env_selection_is_shared_with_the_systemd_backend(cfg):
    """Both backends must pin the SAME plane, or a pod boots differently per OS."""
    from kiro_crew.pod.config import environment_vars

    body = launchd.render_plist(cfg, "smoke")
    env = dict(body.get("EnvironmentVariables") or {})
    env.pop("HOME", None)  # the fixture's own HOME, carried as it is (``_moved_home``)
    assert env == environment_vars(cfg)


# launchctl print parsing
_RUNNING = "state = running\n\tpid = 4242\n\tlast exit code = 0\n"
_DEAD = "state = waiting\n\tlast exit code = 1\n"
_ABSENT = _cp(returncode=113, stderr='Could not find service "x" in domain')


def test_is_active_needs_a_live_pid(cfg, monkeypatch):
    monkeypatch.setattr(launchd, "launchctl", lambda *a, **k: _cp(_RUNNING))
    assert launchd.is_active(cfg, "smoke") is True


def test_is_active_false_when_loaded_but_dead(cfg, monkeypatch):
    """Loaded is not running — the distinction systemd's is-active makes for us."""
    monkeypatch.setattr(launchd, "launchctl", lambda *a, **k: _cp(_DEAD))
    assert launchd.is_active(cfg, "smoke") is False


def test_is_active_false_when_label_absent(cfg, monkeypatch):
    monkeypatch.setattr(launchd, "launchctl", lambda *a, **k: _ABSENT)
    assert launchd.is_active(cfg, "smoke") is False


def test_is_active_refuses_to_guess_on_an_operational_error(cfg, monkeypatch):
    """A non-absent launchctl failure must not read as "not running" —
    down/removal guards would then fail open and delete live state."""
    monkeypatch.setattr(
        launchd, "launchctl", lambda *a, **k: _cp(returncode=5, stderr="Input/output error")
    )
    with pytest.raises(launchd.LaunchdError):
        launchd.is_active(cfg, "smoke")


def test_unit_state_reports_active_with_a_pid(cfg, monkeypatch):
    monkeypatch.setattr(launchd, "launchctl", lambda *a, **k: _cp(_RUNNING))
    assert launchd.unit_state(cfg, "smoke") == ("active", 0)


def test_unit_state_preserves_the_crash_signal_without_nrestarts(cfg, monkeypatch):
    """launchd has no NRestarts; reporting 0 would lose the crash-loop signal
    that stops the up-path waiting on a pod that cannot boot."""
    monkeypatch.setattr(launchd, "launchctl", lambda *a, **k: _cp(_DEAD))
    state, restarts = launchd.unit_state(cfg, "smoke")
    assert state == "failed"
    assert restarts > 0


def test_unit_state_inactive_when_not_loaded(cfg, monkeypatch):
    monkeypatch.setattr(launchd, "launchctl", lambda *a, **k: _cp(returncode=1))
    assert launchd.unit_state(cfg, "smoke") == ("inactive", 0)


def test_active_names_filters_to_our_prefix_and_liveness(cfg, monkeypatch):
    domain_dump = (
        "dev.kirocrew.pod.kirocrew-pod.alpha\n"
        "dev.kirocrew.pod.kirocrew-pod.beta\n"
        "com.apple.something\n"
        "dev.other.pod.gamma\n"
    )

    def fake(*args, **kwargs):
        # `print <domain>` lists labels; `print <domain>/<label>` probes one.
        target = args[1] if len(args) > 1 else ""
        if target.count("/") <= 1:
            return _cp(domain_dump)
        return _cp(_RUNNING if target.endswith("alpha") else _DEAD)

    monkeypatch.setattr(launchd, "launchctl", fake)
    assert launchd.active_names(cfg) == {"alpha"}


# journal stand-in + the teardown gap
def test_recent_journal_tails_the_pod_log_files(cfg):
    out, err = launchd.log_paths(cfg, "smoke")
    out.parent.mkdir(parents=True, exist_ok=True)
    err.write_text("boom-1\nboom-2\n")
    out.write_text("hello\n")
    text = launchd.recent_journal(cfg, "smoke", lines=1)
    assert "boom-2" in text
    assert "boom-1" not in text  # honours the line cap
    assert "hello" in text


def test_recent_journal_says_why_it_is_empty(cfg):
    text = launchd.recent_journal(cfg, "smoke")
    assert "no pod log yet" in text


def _earlier_failed_start(cfg):
    """Log files as an earlier failed boot left them (launchd appends)."""
    out, err = launchd.log_paths(cfg, "smoke")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(b"kirocrew-pod: name=smoke earlier boot\n")
    err.write_bytes(b"FATAL: no built dist for smoke (build the worktree first)\n")
    return out, err


def test_journal_since_mark_leaves_out_an_earlier_starts_fatal(cfg):
    """A start that wrote nothing is not blamed on an earlier start's FATAL."""
    _earlier_failed_start(cfg)
    mark = launchd.journal_mark(cfg, "smoke")
    text = launchd.recent_journal(cfg, "smoke", since=mark)
    assert "FATAL" not in text and "earlier boot" not in text
    assert "no pod log from this start" in text
    assert "kirocrew pod logs smoke" in text
    # Negative control: without the mark the same files still yield the stale line.
    assert "FATAL: no built dist" in launchd.recent_journal(cfg, "smoke")


def test_journal_since_mark_keeps_this_starts_fatal(cfg):
    """A FATAL this start wrote is still shown, and only this start's lines."""
    out, err = _earlier_failed_start(cfg)
    mark = launchd.journal_mark(cfg, "smoke")
    with out.open("ab") as fh:
        fh.write(b"kirocrew-pod: name=smoke this boot\n")
    with err.open("ab") as fh:
        fh.write(b"FATAL: venv missing for smoke\n")
    text = launchd.recent_journal(cfg, "smoke", since=mark)
    assert "FATAL: venv missing for smoke" in text and "this boot" in text
    assert "no built dist" not in text and "earlier boot" not in text


def test_journal_mark_of_absent_logs_reads_a_first_start_whole(cfg):
    """No log yet marks at 0, so the first start's own output is all shown."""
    mark = launchd.journal_mark(cfg, "smoke")
    assert mark == {"pod.out.log": 0, "pod.err.log": 0}
    out, err = launchd.log_paths(cfg, "smoke")
    out.parent.mkdir(parents=True, exist_ok=True)
    err.write_bytes(b"FATAL: first boot\n")
    assert "FATAL: first boot" in launchd.recent_journal(cfg, "smoke", since=mark)


def test_runtime_threads_the_journal_mark_to_launchd(cfg, monkeypatch):
    """On macOS the facade marks and reads through the launchd backend."""
    monkeypatch.setattr(rt, "IS_MACOS", True)
    monkeypatch.setattr(rt, "IS_WINDOWS", False)
    out, err = _earlier_failed_start(cfg)
    mark = rt.journal_mark(cfg, "smoke")
    assert mark == {"pod.out.log": out.stat().st_size, "pod.err.log": err.stat().st_size}
    with err.open("ab") as fh:
        fh.write(b"FATAL: venv missing for smoke\n")
    text = rt.recent_journal(cfg, "smoke", since=mark)
    assert "FATAL: venv missing for smoke" in text and "no built dist" not in text


def test_orphan_homes_skips_a_pod_with_an_installed_plist(cfg, monkeypatch):
    """A per-pod plist means "installed", not orphaned — a name mid-`up` whose
    gateway has not gone active yet must not be reported as reapable."""
    cfg.pod_root.mkdir(parents=True, exist_ok=True)
    (cfg.pod_root / "orphan").mkdir()
    (cfg.pod_root / "running").mkdir()
    (cfg.pod_root / "installed").mkdir()
    (cfg.pod_root / ".e2e-artifacts").mkdir()  # dot dirs are not pods
    launchd.write_plist(cfg, "installed")
    monkeypatch.setattr(rt, "IS_MACOS", True)
    monkeypatch.setattr(rt, "active_names", lambda c: {"running"})
    assert rt.orphan_homes(cfg) == ["orphan"]


def _macos_teardown(monkeypatch) -> None:
    """The macOS branch with launchd confirming every unload."""
    monkeypatch.setattr(rt, "IS_MACOS", True)
    monkeypatch.setattr(rt, "IS_WINDOWS", False)
    monkeypatch.setattr(rt, "active_names", lambda c: set())
    monkeypatch.setattr(rt.launchd, "stop", lambda c, n: _cp(returncode=0))


def _pod_home_with_state(cfg):
    home = cfg.home_dir("served")
    home.mkdir(parents=True)
    (home / "state.json").write_text("{}")
    return home


def test_orphan_homes_skips_a_home_a_gateway_still_serves_on_macos(cfg, monkeypatch):
    """A gateway started by hand has no plist or label, so only its lock shows it."""
    _macos_teardown(monkeypatch)
    cfg.home_dir("orphan").mkdir(parents=True)
    with gateway_lock.GatewayLock(_pod_home_with_state(cfg)):
        assert rt.orphan_homes(cfg) == ["orphan"]
    assert rt.orphan_homes(cfg) == ["orphan", "served"]


_renames_a_locked_home = pytest.mark.skipif(
    platform_compat.IS_WINDOWS,
    reason="Windows cannot rename a directory whose lock file is open; no macOS pod runs there",
)


@_renames_a_locked_home
def test_stop_pod_keeps_a_home_a_gateway_still_serves_on_macos(cfg, monkeypatch):
    _macos_teardown(monkeypatch)
    ManualClock().install(monkeypatch, runtime_lifecycle)
    home = _pod_home_with_state(cfg)
    with gateway_lock.GatewayLock(home):
        cp = rt.stop_pod(cfg, "served")
        assert cp.returncode == 1
        assert "gateway.lock" in cp.stderr and "NOT deleted" in cp.stderr
        assert rt.HOME_IN_USE_MARKER in cp.stdout
        assert (home / "state.json").exists()
    assert rt.stop_pod(cfg, "served").returncode == 0
    assert not home.exists()


def test_stop_pod_keeps_a_home_whose_lock_cannot_be_probed_on_macos(cfg, monkeypatch):
    """A probe that cannot answer is not "nobody": the HOME stays and is not listed."""
    _macos_teardown(monkeypatch)
    ManualClock().install(monkeypatch, runtime_lifecycle)
    home = _pod_home_with_state(cfg)

    def cannot_tell(probed):
        raise gateway_lock.LockProbeError(probed / "gateway.lock", OSError("probe failed"))

    monkeypatch.setattr(gateway_lock, "lock_holder", cannot_tell)
    assert rt.orphan_homes(cfg) == []
    cp = rt.stop_pod(cfg, "served")
    assert cp.returncode == 1
    assert "cannot be determined" in cp.stderr
    assert (home / "state.json").exists()


class _HookClock(ManualClock):
    """A clock whose first wait runs *hook*."""

    def __init__(self, hook) -> None:
        super().__init__()
        self._hook = hook

    def sleep(self, seconds: float) -> None:
        super().sleep(seconds)
        hook, self._hook = self._hook, None
        if hook is not None:
            hook()


@_renames_a_locked_home
def test_stop_pod_waits_out_a_lock_its_own_gateway_is_still_releasing_on_macos(cfg, monkeypatch):
    """A child can hold the lock a beat after `bootout`; an ordinary down still succeeds."""
    _macos_teardown(monkeypatch)
    home = _pod_home_with_state(cfg)
    lock = gateway_lock.GatewayLock(home)
    lock.acquire()
    _HookClock(lock.release).install(monkeypatch, runtime_lifecycle)
    assert rt.stop_pod(cfg, "served").returncode == 0
    assert not home.exists()


@_renames_a_locked_home
def test_stop_pod_keeps_a_home_a_gateway_takes_between_two_sweeps_on_macos(cfg, monkeypatch):
    """The sweeps run for 3 s, so each asks again before it deletes."""
    _macos_teardown(monkeypatch)
    home = cfg.home_dir("served")
    home.mkdir(parents=True)
    lock = gateway_lock.GatewayLock(home)

    def start_by_hand():
        home.mkdir(parents=True, exist_ok=True)
        lock.acquire()

    _HookClock(start_by_hand).install(monkeypatch, runtime_lifecycle)
    try:
        cp = rt.stop_pod(cfg, "served")
        assert cp.returncode == 1
        assert rt.HOME_IN_USE_MARKER in cp.stdout
        assert home.exists()
    finally:
        lock.release()


@_renames_a_locked_home
def test_stop_pod_keeps_a_home_a_gateway_takes_right_after_the_look_on_macos(cfg, monkeypatch):
    """The look and the delete are two steps, and starting a gateway by hand takes no
    pod mutex, so the delete takes the HOME's lock itself."""
    _macos_teardown(monkeypatch)
    ManualClock().install(monkeypatch, runtime_lifecycle)
    home = _pod_home_with_state(cfg)
    lock = gateway_lock.GatewayLock(home)
    real_look = home_liveness.reclaim_blocker
    looks: list[str | None] = []

    def look_then_start_by_hand(h, links):
        looks.append(real_look(h, links))
        if len(looks) == 1:
            lock.acquire()
        return looks[-1]

    monkeypatch.setattr(home_liveness, "reclaim_blocker", look_then_start_by_hand)
    try:
        cp = rt.stop_pod(cfg, "served")
    finally:
        lock.release()
    assert looks[0] is None
    assert cp.returncode == 1
    assert rt.HOME_IN_USE_MARKER in cp.stdout
    assert (home / "state.json").exists()


@_renames_a_locked_home
def test_cleanup_never_deletes_a_home_made_during_the_delete_on_macos(cfg, monkeypatch):
    """Only the tree renamed under the lock is deleted, also on a retry."""
    _macos_teardown(monkeypatch)
    home = _pod_home_with_state(cfg)
    real_rmtree = platform_compat.rmtree_force
    deleted: list[str] = []

    def start_by_hand_then_delete(path, **kwargs):
        deleted.append(path.name)
        if len(deleted) == 1:
            home.mkdir()
            (home / "new.json").write_text("{}")
            return
        real_rmtree(path, **kwargs)

    monkeypatch.setattr(platform_compat, "rmtree_force", start_by_hand_then_delete)
    ManualClock().install(monkeypatch, runtime_home)
    assert rt.cleanup_home(cfg, "served") == 0
    assert len(deleted) == 2 and len(set(deleted)) == 1
    assert deleted[0].startswith("served.reclaim-")
    assert [p.name for p in cfg.pod_root.iterdir()] == ["served"]
    assert [p.name for p in home.iterdir()] == ["new.json"]


@_renames_a_locked_home
def test_no_gateway_starts_on_the_renamed_tree_during_the_delete_on_macos(cfg, monkeypatch):
    """The renamed tree is listed like a pod HOME, so the delete keeps its lock."""
    _macos_teardown(monkeypatch)
    _pod_home_with_state(cfg)
    real_rmtree = platform_compat.rmtree_force
    refused: list[str] = []

    def start_by_hand_then_delete(path, **kwargs):
        with pytest.raises(gateway_lock.GatewayLockError):
            gateway_lock.GatewayLock(path).acquire()
        refused.append(path.name)
        real_rmtree(path, **kwargs)

    monkeypatch.setattr(platform_compat, "rmtree_force", start_by_hand_then_delete)
    assert rt.cleanup_home(cfg, "served") == 0
    assert len(refused) == 1


@_renames_a_locked_home
def test_stop_pod_reports_a_tree_left_under_another_name_on_macos(cfg, monkeypatch):
    """A child writes the HOME back while the old tree cannot be deleted. Later sweeps
    would clear the child's HOME and call the stop clean."""
    _macos_teardown(monkeypatch)
    ManualClock().install(monkeypatch, runtime_lifecycle)
    home = _pod_home_with_state(cfg)

    def child_writes_back(path, **kwargs):
        home.mkdir(exist_ok=True)
        (home / "settings.json").write_text("{}")

    monkeypatch.setattr(platform_compat, "rmtree_force", child_writes_back)
    ManualClock().install(monkeypatch, runtime_home)
    cp = rt.stop_pod(cfg, "served")
    assert cp.returncode == 1
    assert "under another name" in cp.stderr
    (left,) = set(rt.orphan_homes(cfg)) - {"served"}
    assert (cfg.home_dir(left) / "state.json").exists()


_needs_mode_enforcement = pytest.mark.skipif(
    platform_compat.effective_uid() == 0, reason="root can write read-only files and directories"
)


@_needs_mode_enforcement
@_renames_a_locked_home
def test_stop_pod_reclaims_a_home_whose_lock_file_is_read_only_on_macos(cfg, monkeypatch):
    _macos_teardown(monkeypatch)
    ManualClock().install(monkeypatch, runtime_lifecycle)
    home = _pod_home_with_state(cfg)
    (home / "gateway.lock").touch()
    (home / "gateway.lock").chmod(0o400)
    assert rt.stop_pod(cfg, "served").returncode == 0
    assert not home.exists()


@_needs_mode_enforcement
@_renames_a_locked_home
def test_reclaim_removes_an_empty_read_only_home(cfg, monkeypatch):
    _macos_teardown(monkeypatch)
    home = cfg.home_dir("served")
    home.mkdir(parents=True)
    home.chmod(0o555)
    fchmod = os.fchmod

    def refuses_a_deleted_directory(fd, mode):
        if not list(cfg.pod_root.iterdir()):
            raise FileNotFoundError(errno.ENOENT, "the directory is gone")
        fchmod(fd, mode)

    monkeypatch.setattr(os, "fchmod", refuses_a_deleted_directory)
    try:
        assert rt.cleanup_home(cfg, "served") == 0
        assert not home.exists()
    finally:
        if home.exists():
            home.chmod(0o700)


@_needs_mode_enforcement
@_renames_a_locked_home
def test_failed_reclaim_leaves_a_read_only_home_read_only(cfg, monkeypatch):
    _macos_teardown(monkeypatch)
    ManualClock().install(monkeypatch, runtime_home)
    home = _pod_home_with_state(cfg)
    monkeypatch.setattr(platform_compat, "rmtree_force", lambda path, **kwargs: None)
    home.chmod(0o555)
    try:
        assert rt.cleanup_home(cfg, "served") == 1
        assert home.stat().st_mode & 0o777 == 0o555
    finally:
        home.chmod(0o700)


@_renames_a_locked_home
def test_reclaim_removes_an_unused_home_without_directory_lock_support(cfg, monkeypatch):
    _macos_teardown(monkeypatch)
    home = _pod_home_with_state(cfg)

    def unsupported(fd, *, exclusive):
        raise OSError(errno.ENOTSUP, "directory locks unsupported")

    monkeypatch.setattr(platform_compat, "try_acquire_lock_or_raise", unsupported)
    assert rt.cleanup_home(cfg, "served") == 0
    assert not home.exists()


@_renames_a_locked_home
def test_reclaim_keeps_a_home_whose_directory_lock_cannot_be_measured(cfg, monkeypatch):
    _macos_teardown(monkeypatch)
    home = _pod_home_with_state(cfg)

    def unknown(fd, *, exclusive):
        raise OSError(errno.ENOLCK, "no locks available")

    monkeypatch.setattr(platform_compat, "try_acquire_lock_or_raise", unknown)
    assert rt.cleanup_home(cfg, "served") == 1
    assert (home / "state.json").is_file()


@_renames_a_locked_home
def test_failed_reclaim_preserves_an_empty_replacement_home(cfg, monkeypatch):
    _macos_teardown(monkeypatch)
    ManualClock().install(monkeypatch, runtime_home)
    home = _pod_home_with_state(cfg)
    monkeypatch.setattr(
        platform_compat, "rmtree_force", lambda path, **kwargs: home.mkdir(exist_ok=True)
    )
    assert rt.cleanup_home(cfg, "served") == runtime_home.HOME_STRANDED
    assert list(home.iterdir()) == []
    (aside,) = cfg.pod_root.glob("served.reclaim-*")
    assert (aside / "state.json").is_file()


@_renames_a_locked_home
def test_failed_reclaim_preserves_an_empty_home_created_at_restore(cfg, monkeypatch):
    _macos_teardown(monkeypatch)
    ManualClock().install(monkeypatch, runtime_home)
    home = _pod_home_with_state(cfg)
    rename = platform_compat.rename_noreplace

    def claim_then_rename(src, dst, **kwargs):
        dst.mkdir()
        rename(src, dst, **kwargs)

    monkeypatch.setattr(platform_compat, "rmtree_force", lambda path, **kwargs: None)
    monkeypatch.setattr(platform_compat, "rename_noreplace", claim_then_rename)
    assert rt.cleanup_home(cfg, "served") == runtime_home.HOME_STRANDED
    assert list(home.iterdir()) == []
    (aside,) = cfg.pod_root.glob("served.reclaim-*")
    assert (aside / "state.json").is_file()


@_needs_mode_enforcement
@_renames_a_locked_home
def test_reclaim_removes_a_home_with_a_read_only_hard_linked_lock_on_macos(
    cfg, monkeypatch, tmp_path
):
    """The mode belongs to the file, so changing it would change the backup too."""
    _macos_teardown(monkeypatch)
    home = _pod_home_with_state(cfg)
    (home / "gateway.lock").touch()
    backup = tmp_path / "backup.lock"
    backup.hardlink_to(home / "gateway.lock")
    backup.chmod(0o400)
    assert rt.cleanup_home(cfg, "served") == 0
    assert not home.exists()
    assert backup.stat().st_mode & 0o777 == 0o400


@_renames_a_locked_home
def test_what_an_interrupted_delete_leaves_is_listed_and_reclaimed_on_macos(cfg, monkeypatch):
    _macos_teardown(monkeypatch)
    ManualClock().install(monkeypatch, runtime_lifecycle)
    long_name = "a" * 61
    (cfg.home_dir(long_name) / "sessions").mkdir(parents=True)

    def interrupted(path, **kwargs):
        raise KeyboardInterrupt

    with monkeypatch.context() as m:
        m.setattr(platform_compat, "rmtree_force", interrupted)
        with pytest.raises(KeyboardInterrupt):
            rt.stop_pod(cfg, long_name)
    (left,) = rt.orphan_homes(cfg)
    assert left != long_name
    assert rt.stop_pod(cfg, left).returncode == 0
    assert list(cfg.pod_root.iterdir()) == []


@_renames_a_locked_home
def test_cleanup_gives_an_undeletable_home_its_name_back_on_macos(cfg, monkeypatch):
    """Its owner looks for it, and retries, under the pod's own name."""
    _macos_teardown(monkeypatch)
    home = _pod_home_with_state(cfg)
    monkeypatch.setattr(platform_compat, "rmtree_force", lambda path, **kwargs: None)
    ManualClock().install(monkeypatch, runtime_home)
    assert rt.cleanup_home(cfg, "served") == 1
    assert (home / "state.json").exists()
    assert [p.name for p in cfg.pod_root.iterdir()] == ["served"]


@_needs_mode_enforcement
@_renames_a_locked_home
def test_failed_reclaim_gives_the_name_back_in_a_pod_root_it_cannot_list(cfg, monkeypatch):
    _macos_teardown(monkeypatch)
    ManualClock().install(monkeypatch, runtime_home)
    home = _pod_home_with_state(cfg)
    monkeypatch.setattr(platform_compat, "rmtree_force", lambda path, **kwargs: None)
    cfg.pod_root.chmod(0o300)
    try:
        assert rt.cleanup_home(cfg, "served") == 1
        assert (home / "state.json").is_file()
    finally:
        cfg.pod_root.chmod(0o700)


def test_stop_pod_hands_over_a_name_claimed_as_the_old_lock_clears_on_macos(cfg, monkeypatch):
    """The new pod has written its plist but not yet taken the lock: the HOME is its own."""
    _macos_teardown(monkeypatch)
    home = _pod_home_with_state(cfg)
    lock = gateway_lock.GatewayLock(home)
    lock.acquire()

    def claim_then_release():
        launchd.write_plist(cfg, "served")
        lock.release()

    _HookClock(claim_then_release).install(monkeypatch, runtime_lifecycle)
    cp = rt.stop_pod(cfg, "served")
    assert cp.returncode == 0
    assert rt.RECLAIMED_MARKER in cp.stdout
    assert (home / "state.json").exists()


def test_stop_pod_hands_over_a_name_claimed_while_its_lock_is_held_on_macos(cfg, monkeypatch):
    """A lock held by the new pod that claimed the name is the hand-over, not a refusal."""
    _macos_teardown(monkeypatch)
    home = _pod_home_with_state(cfg)
    _HookClock(lambda: launchd.write_plist(cfg, "served")).install(monkeypatch, runtime_lifecycle)
    with gateway_lock.GatewayLock(home):
        cp = rt.stop_pod(cfg, "served")
    assert cp.returncode == 0
    assert rt.RECLAIMED_MARKER in cp.stdout
    assert home.exists()


# dispatch: the runtime must route to launchd on darwin and nowhere else
def test_runtime_dispatches_to_launchd_on_macos(cfg, monkeypatch):
    monkeypatch.setattr(rt, "IS_MACOS", True)
    monkeypatch.setattr(rt.launchd, "is_active", lambda c, n: "sentinel")
    assert rt.is_active(cfg, "smoke") == "sentinel"


def test_runtime_does_not_touch_launchd_off_macos(cfg, monkeypatch):
    """The Linux contract: dispatch must not reach the launchd module.

    ``IS_WINDOWS`` is pinned False too, so on the Windows shards this exercises
    the systemd branch it stubs rather than the Task Scheduler backend.
    """
    monkeypatch.setattr(rt, "IS_MACOS", False)
    monkeypatch.setattr(rt, "IS_WINDOWS", False)
    monkeypatch.setattr(rt, "require_systemd", lambda: None)
    monkeypatch.setattr(rt, "systemctl", lambda *a, **k: _cp(returncode=0))

    def explode(*a, **k):  # pragma: no cover - must never run
        raise AssertionError("launchd was consulted on a non-darwin host")

    monkeypatch.setattr(rt.launchd, "is_active", explode)
    assert rt.is_active(cfg, "smoke") is True


def test_stop_pod_reaps_the_home_on_macos(cfg, monkeypatch):
    """launchd has no ExecStopPost, so stop_pod owns the teardown obligation.

    The reap sweeps the WHOLE grace window (a dying child can flush state after
    a clean early sample — observed live) plus one final authoritative pass, so
    cleanup_home runs multiple times by design.
    """
    monkeypatch.setattr(rt, "IS_MACOS", True)
    monkeypatch.setattr(rt.launchd, "stop", lambda c, n: _cp(returncode=0))
    monkeypatch.setattr(rt.time, "sleep", lambda _s: None)
    reaped: list[str] = []
    monkeypatch.setattr(rt, "cleanup_home", lambda c, n: reaped.append(n))
    cp = rt.stop_pod(cfg, "smoke")
    assert cp.returncode == 0
    assert set(reaped) == {"smoke"}
    assert len(reaped) == 7  # 6 sweeps + 1 final authoritative pass


def test_stop_waits_for_the_asynchronous_unload(cfg, monkeypatch):
    """`bootout` returns before launchd has unloaded.

    Found by a real bring-up: returning immediately let the caller reap the pod's
    HOME while the gateway was still alive, the removal failed silently, and the
    CLI reported zero residue over a HOME still on disk.
    """
    seen: list[str] = []
    # loaded, loaded, then gone
    prints = [_cp("state = running\n\tpid = 1\n"), _cp("state = waiting\n"), _ABSENT]

    def fake(*args, **kwargs):
        verb = args[0] if args else ""
        seen.append(verb)
        if verb == "bootout":
            return _cp(returncode=0)
        return prints.pop(0) if prints else _cp(returncode=1)

    monkeypatch.setattr(launchd, "launchctl", fake)
    monkeypatch.setattr(launchd.time, "sleep", lambda _s: None)
    launchd.write_plist(cfg, "smoke")
    launchd.stop(cfg, "smoke")
    assert seen[0] == "bootout"
    # It kept polling `print` until the label disappeared.
    assert seen.count("print") >= 3


def test_stop_removes_the_per_pod_plist_once_unloaded(cfg, monkeypatch):
    """A launchd plist is per-pod, unlike systemd's machine-wide template."""
    # explicit absent-service result -> unload confirmed immediately
    monkeypatch.setattr(launchd, "launchctl", lambda *a, **k: _ABSENT)
    dst = launchd.write_plist(cfg, "smoke")
    assert dst.exists()
    cp = launchd.stop(cfg, "smoke")
    assert cp.returncode == 0
    assert not dst.exists()


def test_stop_does_not_treat_a_generic_print_failure_as_unloaded(cfg, monkeypatch):
    """An OPERATIONAL print failure (rc!=0 without the absent-service message)
    proves nothing about the label. Confirming the unload on it would let
    teardown proceed against a possibly-live pod."""
    monkeypatch.setattr(
        launchd, "launchctl", lambda *a, **k: _cp(returncode=5, stderr="Input/output error")
    )
    monkeypatch.setattr(launchd.time, "sleep", lambda _s: None)
    dst = launchd.write_plist(cfg, "smoke")
    cp = launchd.stop(cfg, "smoke", timeout=0.5)
    assert cp.returncode != 0
    assert dst.exists()


def test_stop_preserves_everything_when_the_unload_cannot_be_confirmed(cfg, monkeypatch):
    """A failed/hung unload must NOT tear anything down.

    If the label is still loaded when the wait expires, the gateway may be
    alive — deleting its plist (or letting the caller delete its HOME) while
    returning success would destroy live state.
    """
    monkeypatch.setattr(launchd, "launchctl", lambda *a, **k: _cp("state = running\n\tpid = 4\n"))
    monkeypatch.setattr(launchd.time, "sleep", lambda _s: None)
    dst = launchd.write_plist(cfg, "smoke")
    cp = launchd.stop(cfg, "smoke", timeout=0.5)
    assert cp.returncode != 0
    assert "preserved" in cp.stderr
    assert dst.exists()


def test_stop_pod_does_not_reap_the_home_on_a_failed_unload(cfg, monkeypatch):
    """runtime.stop_pod must honour launchd.stop's authoritative failure."""
    monkeypatch.setattr(rt, "IS_MACOS", True)
    monkeypatch.setattr(rt.launchd, "stop", lambda c, n: _cp(returncode=1, stderr="preserved"))
    reaped: list[str] = []
    monkeypatch.setattr(rt, "cleanup_home", lambda c, n: reaped.append(n))
    cp = rt.stop_pod(cfg, "smoke")
    assert cp.returncode != 0
    assert reaped == []


def test_stop_pod_reports_a_surviving_home_instead_of_claiming_zero_residue(cfg, monkeypatch):
    """cleanup_home deletes without ever raising, so its failure is SILENT.

    On systemd, ExecStopPost owns teardown and a failure shows up as a unit
    failure. Here nothing would notice, so stop_pod must verify rather than trust
    — otherwise `pod down` prints "zero residue" over a HOME that is still there.
    """
    monkeypatch.setattr(rt, "IS_MACOS", True)
    monkeypatch.setattr(rt.launchd, "stop", lambda c, n: _cp(returncode=0))
    monkeypatch.setattr(rt, "cleanup_home", lambda c, n: 0)  # pretend it silently failed
    monkeypatch.setattr(rt.time, "sleep", lambda _s: None)  # collapse the grace window
    home = rt.pod_home(cfg, "smoke")
    home.mkdir(parents=True, exist_ok=True)
    cp = rt.stop_pod(cfg, "smoke")
    assert cp.returncode != 0
    assert "reappearing" in cp.stderr
    assert str(home) in cp.stderr


def test_stop_pod_succeeds_when_the_home_is_gone(cfg, monkeypatch):
    """A confirmed unload with the HOME already gone is a clean success."""
    monkeypatch.setattr(rt, "IS_MACOS", True)
    monkeypatch.setattr(rt.launchd, "stop", lambda c, n: _cp(returncode=0))
    monkeypatch.setattr(rt, "cleanup_home", lambda c, n: 0)
    cp = rt.stop_pod(cfg, "smoke")
    assert cp.returncode == 0


def test_reap_sweep_aborts_when_a_new_pod_claims_the_name(cfg, monkeypatch):
    """Down and up are independent endpoints with no per-name lock, so the grace
    sweep must stand down the moment a NEW pod claims the name — otherwise its
    live HOME lands under our rmtree."""
    monkeypatch.setattr(rt, "IS_MACOS", True)
    monkeypatch.setattr(rt.launchd, "stop", lambda c, n: _cp(returncode=0))
    monkeypatch.setattr(rt.time, "sleep", lambda _s: None)
    # the new pod writes its plist during our sweep
    launchd.write_plist(cfg, "smoke")
    reaped: list[str] = []
    monkeypatch.setattr(rt, "cleanup_home", lambda c, n: reaped.append(n))
    cp = rt.stop_pod(cfg, "smoke")
    assert cp.returncode == 0
    assert rt.RECLAIMED_MARKER in cp.stdout  # callers must know not to delete per-name state
    assert reaped == []  # never touched the reclaimed name


def test_down_preserves_the_new_pods_checkout_pin_when_reclaimed(cfg, monkeypatch, capsys):
    """After a reclaimed teardown, `down` must NOT delete the per-pod env file —
    it pins the NEW pod's checkout."""
    import argparse

    from kiro_crew.pod import cli as pod_cli

    monkeypatch.setattr(rt, "validate_name", lambda n: n)
    monkeypatch.setattr(rt, "is_active", lambda c, n: True)
    monkeypatch.setattr(rt, "stop_pod", lambda c, n: _cp(returncode=0, stdout=rt.RECLAIMED_MARKER))
    monkeypatch.setattr(pod_cli, "_audit", lambda *a, **k: None)
    env = cfg.env_file("smoke")
    env.parent.mkdir(parents=True, exist_ok=True)
    env.write_text("CHECKOUT=/the/new/pods/checkout\n")
    pod_cli._down(cfg, argparse.Namespace(name="smoke"))
    assert env.exists(), "the reclaimed name's env file belongs to the NEW pod"
    assert "reclaimed" in capsys.readouterr().out


def test_install_backend_writes_nothing_on_macos(cfg, monkeypatch):
    """No template units on launchd — saying so beats writing an inert file."""
    monkeypatch.setattr(rt, "IS_MACOS", True)
    monkeypatch.setattr(rt, "require_backend", lambda: None)
    msg, reload_cp = rt.install_backend(cfg)
    assert reload_cp is None
    assert "nothing to install on macOS" in msg


def test_active_names_refuses_to_guess_on_an_operational_error(cfg, monkeypatch):
    """An empty set on a failed domain print would tell pod ls / Dev Fleet that
    live pods are absent."""
    monkeypatch.setattr(launchd, "launchctl", lambda *a, **k: _cp(returncode=1, stderr="boom"))
    with pytest.raises(launchd.LaunchdError):
        launchd.active_names(cfg)


def test_start_and_stop_hold_the_per_name_mutex(cfg, monkeypatch):
    """Start (plist write + bootstrap) and the whole stop (bootout + sweep) must
    serialize per name, or a down/up race deletes the replacement pod's plist
    and HOME."""
    import contextlib as _ctx

    held: list[str] = []

    @_ctx.contextmanager
    def _fake_mutex(c, n):
        held.append(f"enter:{n}")
        yield
        held.append(f"exit:{n}")

    monkeypatch.setattr(rt, "pod_name_mutex", _fake_mutex)
    monkeypatch.setattr(rt, "IS_MACOS", True)
    monkeypatch.setattr(rt.launchd, "write_plist", lambda c, n: None)
    monkeypatch.setattr(rt.launchd, "start", lambda c, n: _cp(returncode=0))
    rt.start_pod(cfg, "smoke")
    assert held == ["enter:smoke", "exit:smoke"]

    held.clear()
    monkeypatch.setattr(rt.launchd, "stop", lambda c, n: _cp(returncode=0))
    monkeypatch.setattr(rt, "cleanup_home", lambda c, n: None)
    monkeypatch.setattr(rt.time, "sleep", lambda _s: None)
    rt.stop_pod(cfg, "smoke")
    assert held == ["enter:smoke", "exit:smoke"], "the sweep must run INSIDE the mutex"


def test_runtime_probes_surface_launchd_errors_as_pod_errors(cfg, monkeypatch):
    """The CLI's contract is PodError -> `pod: <msg>` + exit 1; a raw
    LaunchdError from a probe would crash with a traceback instead."""
    monkeypatch.setattr(rt, "IS_MACOS", True)
    monkeypatch.setattr(launchd, "launchctl", lambda *a, **k: _cp(returncode=5, stderr="EIO"))
    with pytest.raises(rt.PodError):
        rt.is_active(cfg, "smoke")
    with pytest.raises(rt.PodError):
        rt.active_names(cfg)


def test_pod_mutex_is_reentrant_within_a_thread(cfg):
    """The CLI holds the mutex across a transaction while start_pod/stop_pod
    re-acquire it inside; flock is per open-file-description, so without
    reentrancy that inner acquisition would deadlock against our own lock."""
    key = f"{cfg.unit_prefix}@smoke"
    with rt.pod_name_mutex(cfg, "smoke"):
        with rt.pod_name_mutex(cfg, "smoke"):  # must not block
            assert rt._MUTEX_STATE.held[key] == 2
        # The inner exit must leave the outer hold counted, or a third entry would
        # take the OS lock again and deadlock.
        assert rt._MUTEX_STATE.held[key] == 1
    assert rt._MUTEX_STATE.held[key] == 0


def test_down_fails_on_macos_when_stop_cannot_confirm_even_if_not_active(cfg, monkeypatch):
    """A loaded-but-dead agent has no pid (was_up False) but its unload still
    needs confirming — a swallowed nonzero stop would delete the checkout pin
    while leaving service, plist and HOME behind."""
    import argparse

    from kiro_crew.pod import cli as pod_cli

    monkeypatch.setattr(rt, "IS_MACOS", True)
    monkeypatch.setattr(rt, "validate_name", lambda n: n)
    monkeypatch.setattr(rt, "is_active", lambda c, n: False)  # loaded-but-dead
    monkeypatch.setattr(
        rt, "stop_pod", lambda c, n: _cp(returncode=1, stderr="unload not confirmed")
    )
    monkeypatch.setattr(pod_cli, "_audit", lambda *a, **k: None)
    env = cfg.env_file("smoke")
    env.parent.mkdir(parents=True, exist_ok=True)
    env.write_text("CHECKOUT=/live/checkout\n")
    with pytest.raises(SystemExit):
        pod_cli._down(cfg, argparse.Namespace(name="smoke"))
    assert env.exists(), "metadata must survive an unconfirmed unload"


def test_up_pins_the_checkout_inside_the_name_mutex(cfg, monkeypatch, tmp_path):
    """The pin must move atomically with the start — pinned outside the lock, a
    concurrent down's sweep would delete the fresh pin."""
    import argparse
    import contextlib as _ctx

    from kiro_crew.pod import cli as pod_cli

    events: list[str] = []

    @_ctx.contextmanager
    def _tracked_mutex(c, n):
        # Record only the OUTERMOST hold, because the real mutex is reentrant and
        # this assertion is about the transaction's outer boundary. Inner
        # re-acquisitions are legitimate and now routine: `write_env_file` takes it,
        # and the plane lock borrows it under a reserved name. Counting those would
        # make the first "unlock" below an inner one and the ordering meaningless.
        depth[0] += 1
        if depth[0] == 1:
            events.append("lock")
        try:
            yield
        finally:
            if depth[0] == 1:
                events.append("unlock")
            depth[0] -= 1

    depth = [0]

    checkout = tmp_path / "wt"
    (checkout / "website" / "static" / "dist").mkdir(parents=True)
    monkeypatch.setattr(rt, "pod_name_mutex", _tracked_mutex)
    monkeypatch.setattr(rt, "validate_name", lambda n: n)
    monkeypatch.setattr(pod_cli, "_resolve_or_die", lambda c, n: checkout)
    monkeypatch.setattr(pod_cli.prov, "has_venv", lambda co: True)
    monkeypatch.setattr(pod_cli.prov, "has_dist", lambda co: True)
    monkeypatch.setattr(rt, "derive_port", lambda c, n: 7999)
    monkeypatch.setattr(rt, "pin_checkout", lambda c, n, co: events.append("pin"))
    monkeypatch.setattr(rt, "is_active", lambda c, n: False)
    monkeypatch.setattr(rt, "start_pod", lambda c, n: (events.append("start"), _cp())[1])
    monkeypatch.setattr(rt, "mint_token", lambda c, n, ttl: "t")
    monkeypatch.setattr(
        pod_cli, "_wait_healthy", lambda c, n, p, tries=0, **_kw: (events.append("wait"), 200)[1]
    )
    monkeypatch.setattr(pod_cli, "_audit", lambda *a, **k: None)
    args = argparse.Namespace(
        name="smoke", seed=None, json=True, provision=False, checkout=None, ttl="2h"
    )
    try:
        pod_cli._up(cfg, args)
    except SystemExit:
        pass
    assert "pin" in events and "start" in events and "wait" in events
    assert (
        events.index("lock")
        < events.index("pin")
        < events.index("start")
        < events.index("wait")
        < events.index("unlock")
    ), f"pin, start and the health wait must all happen inside the mutex: {events}"


def test_up_failure_cleanup_stops_the_pod_inside_the_mutex(cfg, monkeypatch, tmp_path):
    """Verifier-found High: with the lock released before the health wait, a
    down + replacement up could interleave and the failure cleanup's stop_pod
    unloaded and erased the REPLACEMENT pod."""
    import argparse
    import contextlib as _ctx

    from kiro_crew.pod import cli as pod_cli

    events: list[str] = []

    @_ctx.contextmanager
    def _tracked_mutex(c, n):
        # See the sibling test: record only the OUTERMOST hold, since the real mutex
        # is reentrant and inner re-acquisitions (`write_env_file`, the borrowed
        # plane lock) would otherwise supply the first "unlock".
        depth[0] += 1
        if depth[0] == 1:
            events.append("lock")
        try:
            yield
        finally:
            if depth[0] == 1:
                events.append("unlock")
            depth[0] -= 1

    depth = [0]

    checkout = tmp_path / "wt"
    (checkout / "website" / "static" / "dist").mkdir(parents=True)
    monkeypatch.setattr(rt, "pod_name_mutex", _tracked_mutex)
    monkeypatch.setattr(rt, "validate_name", lambda n: n)
    monkeypatch.setattr(pod_cli, "_resolve_or_die", lambda c, n: checkout)
    monkeypatch.setattr(pod_cli.prov, "has_venv", lambda co: True)
    monkeypatch.setattr(pod_cli.prov, "has_dist", lambda co: True)
    monkeypatch.setattr(rt, "derive_port", lambda c, n: 7999)
    monkeypatch.setattr(rt, "pin_checkout", lambda c, n, co: None)
    monkeypatch.setattr(rt, "is_active", lambda c, n: False)
    monkeypatch.setattr(rt, "start_pod", lambda c, n: _cp())
    monkeypatch.setattr(rt, "recent_journal", lambda c, n, lines, **_kw: "")
    monkeypatch.setattr(rt, "stop_pod", lambda c, n: (events.append("stop"), _cp())[1])
    monkeypatch.setattr(pod_cli, "_wait_healthy", lambda c, n, p, tries=0, **_kw: -1)  # boot failed
    monkeypatch.setattr(pod_cli, "_audit", lambda *a, **k: None)
    args = argparse.Namespace(
        name="smoke", seed=None, json=True, provision=False, checkout=None, ttl="2h"
    )
    with pytest.raises(SystemExit):
        pod_cli._up(cfg, args)
    assert "stop" in events, "the failed boot must be stopped"
    assert (
        events.index("lock") < events.index("stop") < events.index("unlock")
    ), f"the failure cleanup must stop the pod INSIDE the mutex: {events}"


def test_ls_translates_orphan_probe_failures_to_the_documented_error(cfg, monkeypatch):
    """A LaunchdError in pod ls must print the documented one-line
    `pod: <msg>` refusal, not a traceback."""
    import argparse

    from kiro_crew.pod import cli as pod_cli

    monkeypatch.setattr(rt, "IS_MACOS", True)
    monkeypatch.setattr(launchd, "launchctl", lambda *a, **k: _cp(returncode=5, stderr="EIO"))
    with pytest.raises(rt.PodError):
        pod_cli._ls(cfg, argparse.Namespace(json=False))


def test_launchctl_never_runs_a_path_launchctl(tmp_path, monkeypatch):
    impostor_dir = tmp_path / "bin"
    impostor_dir.mkdir()
    marker = tmp_path / "impostor-ran"
    impostor = impostor_dir / "launchctl"
    impostor.write_text(f'#!/bin/sh\necho ran > "{marker}"\n', encoding="utf-8")
    impostor.chmod(0o755)
    monkeypatch.setenv("PATH", str(impostor_dir))
    monkeypatch.setattr(platform_compat, "trusted_system_bin", lambda _name: None)

    raised: launchd.LaunchdError | None = None
    try:
        launchd.launchctl("print", "gui/1/x")
    except launchd.LaunchdError as exc:
        raised = exc

    assert not marker.exists(), "a launchctl found on PATH was run"
    assert raised is not None and "trusted system directories" in str(raised)
