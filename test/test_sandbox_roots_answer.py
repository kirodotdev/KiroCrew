"""A spawn whose hooks folder or data home does not answer is refused within a bound.

Both launchers walk each Kiro home's hooks folder and the data home before they build
the plan. A share there that does not answer (a hung NFS or FUSE mount) must cost the
spawn the resolver's deadline and a clear refusal, never a wait with no end.
"""

from __future__ import annotations

import contextlib
import json
import os
import sys
import threading
from pathlib import Path

import pytest

from kiro_crew import agent, sandbox
from kiro_crew.config import config_path
from kiro_crew.security import paths as security_paths
from kiro_crew.subprocess_pool import SubprocessPoolTimeout

_POSIX_ONLY = pytest.mark.skipif(sys.platform == "win32", reason="POSIX launchers only")
# The resolver's own bound plus its grace, and room for a loaded runner.
_BOUND_SECS = 20.0
# The syscall a stub child reports wedged in, mapped as a filesystem wait (``hooks_home``).
_STAT_SYSCALL = 6


@pytest.fixture
def hooks_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A home with a data home and a ``~/.kiro``, read where the sandbox reads them."""
    home = tmp_path / "home"
    crew = home / ".kiro" / "crew"
    crew.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("KIRO_HOME", raising=False)
    monkeypatch.setattr(sandbox, "config_dir", lambda: crew)
    monkeypatch.setattr(sandbox, "kiro_agents_dir", lambda: home / ".kiro" / "agents")
    monkeypatch.setattr(agent, "_DEFAULT_KIRO_HOOKS_DIR", home / ".kiro" / "hooks")
    for state in ("_path_resolve_degraded", "_path_resolve_load_probes"):
        monkeypatch.setattr(security_paths, state, {})
    monkeypatch.setattr(security_paths, "_path_resolve_thread_waits", {})
    # A host where the resolver reads its child's syscall, whatever runs the test.
    monkeypatch.setattr(security_paths, "_FS_BLOCKING_SYSCALLS", frozenset({_STAT_SYSCALL}))
    with contextlib.suppress(ImportError):  # imported here, so a revert fails an assertion
        from kiro_crew import sandbox_roots_answer

        monkeypatch.setattr(sandbox_roots_answer, "_STALLED_PREFIXES", {})
    return home


class _PoolWedgedOn:
    """The real resolver pool, except that a lookup naming *folder* wedges in ``stat``
    until its deadline."""

    def __init__(self, folder: Path, syscall: bytes | None = str(_STAT_SYSCALL).encode()) -> None:
        from kiro_crew import executors

        self._real = executors.path_resolve_executor()
        self._folder = os.fsencode(str(folder))
        self._syscall = syscall
        self.wedged = 0

    def call_op(self, op: int, payload: bytes, timeout: float | None = None) -> bytes:
        if self._folder in payload:
            self.wedged += 1
            raise SubprocessPoolTimeout("stub child wedged", child_syscall=self._syscall)
        return self._real.call_op(op, payload, timeout)

    def note_filesystem_stall(self) -> None:
        """Kept off the real pool, whose last-child hold would outlive the test."""

    def __getattr__(self, name: str) -> object:
        return getattr(self._real, name)


def _hang_in_process_on(folder: Path, monkeypatch: pytest.MonkeyPatch) -> threading.Event:
    """Make every in-process ``realpath`` and ``lstat`` of *folder* block, as on a hung
    share; the returned event releases them."""
    release = threading.Event()
    prefix = str(folder)
    realpath, lstat = os.path.realpath, os.lstat

    def _blocks(path: object) -> bool:
        return isinstance(path, (str, os.PathLike)) and os.fspath(path).startswith(prefix)

    def hung_realpath(path, *args, **kwargs):  # type: ignore[no-untyped-def]
        if _blocks(path):
            if not release.wait(60):
                raise TimeoutError("the test never released the hung share")
        return realpath(path, *args, **kwargs)

    def hung_lstat(path, *args, **kwargs):  # type: ignore[no-untyped-def]
        if _blocks(path):
            if not release.wait(60):
                raise TimeoutError("the test never released the hung share")
        return lstat(path, *args, **kwargs)

    monkeypatch.setattr(os.path, "realpath", hung_realpath)
    monkeypatch.setattr(os, "lstat", hung_lstat)
    return release


@_POSIX_ONLY
@pytest.mark.parametrize("launcher", ["namespace", "seatbelt"])
def test_a_spawn_whose_hooks_folder_does_not_answer_is_refused_within_the_bound(
    hooks_home: Path, monkeypatch: pytest.MonkeyPatch, launcher: str
) -> None:
    hooks = hooks_home / ".kiro" / "hooks"
    pool = _PoolWedgedOn(hooks)
    monkeypatch.setattr(security_paths, "path_resolve_executor", lambda: pool)
    release = _hang_in_process_on(hooks, monkeypatch)
    outcome: list[BaseException | None] = []

    def spawn() -> None:
        try:
            if launcher == "namespace":
                sandbox.namespace_argv([sys.executable, "-c", "pass"], "standard")
            else:
                sandbox.sandbox_exec_argv([sys.executable, "-c", "pass"], "standard")
            outcome.append(None)
        except BaseException as exc:  # noqa: BLE001 -- the outcome is what is under test
            outcome.append(exc)

    worker = threading.Thread(target=spawn, daemon=True)
    try:
        worker.start()
        worker.join(_BOUND_SECS)
        stalled = worker.is_alive()
    finally:
        release.set()
        worker.join(60)
    assert not stalled, "the spawn waited on the hooks folder past the resolver's bound"
    assert pool.wedged
    assert isinstance(outcome[0], sandbox.SandboxCeilingUnsealable)
    assert str(hooks) in str(outcome[0])


@_POSIX_ONLY
def test_a_hung_hooks_folder_refuses_the_next_spawn_without_asking_it_again(
    hooks_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The first refusal opens the resolver's cooldown, so the next spawn is refused at
    once and the hung share is not asked again. Each refusal names the hooks folder, not
    the data home the next spawn asks first under the same prefix."""
    hooks = hooks_home / ".kiro" / "hooks"
    crew = hooks_home / ".kiro" / "crew"
    assert security_paths._stall_prefix(str(hooks)) == security_paths._stall_prefix(str(crew))
    pool = _PoolWedgedOn(hooks)
    monkeypatch.setattr(security_paths, "path_resolve_executor", lambda: pool)
    for _ in range(2):
        with pytest.raises(sandbox.SandboxCeilingUnsealable) as refused:
            sandbox.namespace_argv([sys.executable, "-c", "pass"], "standard")
        assert str(refused.value).startswith(str(hooks))
    assert pool.wedged == 1


@_POSIX_ONLY
def test_a_scratch_root_that_does_not_answer_fails_the_allocation_within_the_bound(
    hooks_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A scratch allocation is hygiene: a hung root fails it like a failed write, which its
    spawners already turn into running with the inherited temp folder."""
    from kiro_crew import agent_scratch

    root = hooks_home / "scratch-root"
    monkeypatch.setattr(agent_scratch, "scratch_root", lambda: root)
    pool = _PoolWedgedOn(root)
    monkeypatch.setattr(security_paths, "path_resolve_executor", lambda: pool)
    with pytest.raises(OSError):
        agent_scratch.allocate_scratch("probe")
    assert pool.wedged == 1
    assert not root.exists()


@_POSIX_ONLY
def test_a_busy_resolver_pool_does_not_refuse_the_spawn(
    hooks_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A pool with no free child says nothing about the share, so the spawn goes on."""
    from kiro_crew import sandbox_roots_answer

    class _Saturated:
        def call_op(self, op: int, payload: bytes, timeout: float | None = None) -> bytes:
            raise TimeoutError("every resolver child is leased")

        def __getattr__(self, name: str) -> object:
            from kiro_crew import executors

            return getattr(executors.path_resolve_executor(), name)

    monkeypatch.setattr(security_paths, "path_resolve_executor", lambda: _Saturated())
    sandbox_roots_answer.refuse_unless_paths_answer([str(hooks_home / ".kiro" / "hooks")])


@_POSIX_ONLY
def test_a_cooldown_another_path_opened_does_not_refuse_the_spawn(
    hooks_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A hung share elsewhere under the home opens the prefix's cooldown for the file
    gates; the hooks folder and data home were not seen to stall, so the spawn goes on."""
    from kiro_crew import sandbox_roots_answer

    elsewhere = hooks_home / "mnt" / "share"
    pool = _PoolWedgedOn(elsewhere)
    monkeypatch.setattr(security_paths, "path_resolve_executor", lambda: pool)
    with pytest.raises(security_paths.PathResolutionStalled):
        security_paths._candidate_forms(str(elsewhere / "notes.txt"))
    assert pool.wedged == 1
    prefix = security_paths._stall_prefix(str(hooks_home / ".kiro" / "hooks"))
    assert prefix == security_paths._stall_prefix(str(elsewhere))
    assert prefix in security_paths._path_resolve_degraded
    sandbox_roots_answer.refuse_unless_spawn_roots_answer(str(hooks_home / ".kiro" / "crew"))


@_POSIX_ONLY
@pytest.mark.parametrize("cause", ["LOAD_BUDGET_SPENT", "UNDER_LOAD", "POOL_SATURATED"])
def test_a_miss_that_says_nothing_about_the_share_does_not_refuse_the_spawn(
    hooks_home: Path, monkeypatch: pytest.MonkeyPatch, cause: str
) -> None:
    from kiro_crew import sandbox_roots_answer
    from kiro_crew.security import paths_resolver

    def missed(expanded: str, worker: object, **_kwargs: object) -> None:
        raise paths_resolver.PathResolutionStalled(
            expanded, expanded, cause=getattr(paths_resolver.StallCause, cause)
        )

    monkeypatch.setattr(security_paths, "_run_resolution_bounded", missed)
    sandbox_roots_answer.refuse_unless_spawn_roots_answer(str(hooks_home / ".kiro" / "crew"))


@_POSIX_ONLY
def test_a_configured_hooks_folder_that_does_not_answer_refuses_the_spawn(
    hooks_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew import sandbox_roots_answer

    configured = hooks_home / "share" / "hooks"
    path = config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"agent": {"kiro_hooks_dir": str(configured)}}), encoding="utf-8")
    pool = _PoolWedgedOn(configured)
    monkeypatch.setattr(security_paths, "path_resolve_executor", lambda: pool)
    with pytest.raises(sandbox.SandboxCeilingUnsealable, match="share"):
        sandbox_roots_answer.refuse_unless_spawn_roots_answer(str(hooks_home / ".kiro" / "crew"))
    assert pool.wedged == 1


@_POSIX_ONLY
def test_a_hung_data_home_refuses_the_scratch_allocation_and_the_launch(
    hooks_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A hung data home refuses the allocation instead of failing it like a write: the
    spawn reads the data home again next (a cron reads its published config files), so
    running without scratch would only move the hang there. The launch after it is refused
    from the cooldown, without asking the share again."""
    from kiro_crew import agent_scratch, cron_script_child_env

    crew = hooks_home / ".kiro" / "crew"
    monkeypatch.setattr(agent_scratch, "config_dir", lambda: crew)
    monkeypatch.setattr(agent_scratch, "scratch_root", lambda: crew / "scratch")
    pool = _PoolWedgedOn(crew)
    monkeypatch.setattr(security_paths, "path_resolve_executor", lambda: pool)
    refusals: list[object] = []
    for allocate in (
        lambda: agent_scratch.allocate_scratch("probe"),
        lambda: cron_script_child_env._allocate_cron_scratch("job"),
    ):
        try:
            refusals.append(allocate())
        except Exception as exc:  # noqa: BLE001 -- which exception is what is under test
            refusals.append(exc)
    assert [type(refusal) for refusal in refusals] == [sandbox.SandboxCeilingUnsealable] * 2
    with pytest.raises(sandbox.SandboxCeilingUnsealable):
        sandbox.namespace_argv([sys.executable, "-c", "pass"], "standard")
    assert pool.wedged == 1


@_POSIX_ONLY
def test_a_cooldown_another_path_extended_does_not_refuse_the_spawn(
    hooks_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A cooldown a hooks folder's stall opened and another path's stall then extended says
    nothing about the hooks folder, so the spawn goes on."""
    from kiro_crew import sandbox_roots_answer

    hooks = hooks_home / ".kiro" / "hooks"
    elsewhere = hooks_home / "mnt" / "share"
    monkeypatch.setattr(security_paths, "path_resolve_executor", lambda: _PoolWedgedOn(hooks))
    with pytest.raises(sandbox.SandboxCeilingUnsealable):
        sandbox_roots_answer.refuse_unless_paths_answer([str(hooks)])
    prefix = security_paths._stall_prefix(str(hooks))
    security_paths._mark_stalled(prefix, 1.0)  # another path's stall, as a file gate charges it
    assert prefix == security_paths._stall_prefix(str(elsewhere))
    sandbox_roots_answer.refuse_unless_paths_answer([str(hooks)])


@_POSIX_ONLY
def test_a_configured_hooks_folder_the_reader_rejects_is_not_probed(
    hooks_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew import sandbox_roots_answer

    configured = hooks_home / "share" / "x" / ".." / "hooks"
    path = config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"agent": {"kiro_hooks_dir": str(configured)}}), encoding="utf-8")
    pool = _PoolWedgedOn(hooks_home / "share")
    monkeypatch.setattr(security_paths, "path_resolve_executor", lambda: pool)
    sandbox_roots_answer.refuse_unless_spawn_roots_answer(str(hooks_home / ".kiro" / "crew"))
    assert pool.wedged == 0


@_POSIX_ONLY
def test_a_deferred_reprobe_of_a_hung_hooks_folder_still_refuses_the_spawn(
    hooks_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Once the cooldown lapses with the pool down to its last child, the resolver re-arms
    the cooldown instead of asking the share again. That is still the hooks folder's own
    stall, so the spawn is refused and the share is not asked."""
    hooks = hooks_home / ".kiro" / "hooks"
    pool = _PoolWedgedOn(hooks)
    monkeypatch.setattr(security_paths, "path_resolve_executor", lambda: pool)
    with pytest.raises(sandbox.SandboxCeilingUnsealable):
        sandbox.namespace_argv([sys.executable, "-c", "pass"], "standard")
    pool.serviceable_children = lambda: 1  # type: ignore[attr-defined]
    for lapse in (3600.0, 7200.0):
        monkeypatch.setattr(security_paths, "_path_resolve_clock", lambda at=lapse: at + 1e9)
        with pytest.raises(sandbox.SandboxCeilingUnsealable):
            sandbox.namespace_argv([sys.executable, "-c", "pass"], "standard")
    assert pool.wedged == 1


def test_an_answer_keeps_a_stall_another_spawn_recorded_meanwhile(
    hooks_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A path that answers clears only the record it outdates: a stall another spawn
    recorded under the same prefix while this path was asked still refuses."""
    from kiro_crew import sandbox_roots_answer

    answers = hooks_home / ".kiro" / "crew"
    prefix = security_paths._stall_prefix(str(answers))
    other_spawns_stall = (1e12, 1)
    real = _PoolWedgedOn(hooks_home / "nothing-wedges")
    # Windows asks the resolver only about a folder on a network volume.
    _drive_table(monkeypatch, answers)

    class _OtherSpawnStallsMeanwhile:
        def call_op(self, op: int, payload: bytes, timeout: float | None = None) -> bytes:
            sandbox_roots_answer._STALLED_PREFIXES[prefix] = other_spawns_stall
            return real.call_op(op, payload, timeout)

        def __getattr__(self, name: str) -> object:
            return getattr(real, name)

    monkeypatch.setattr(
        security_paths, "path_resolve_executor", lambda: _OtherSpawnStallsMeanwhile()
    )
    assert sandbox_roots_answer.refuse_unless_paths_answer([str(answers)]) == [str(answers)]
    assert sandbox_roots_answer._STALLED_PREFIXES[prefix] == other_spawns_stall


@_POSIX_ONLY
@pytest.mark.parametrize("unsampled", ["unmapped architecture", "no sample of the child"])
def test_a_stall_the_resolver_could_not_sample_does_not_refuse_the_spawn(
    hooks_home: Path, monkeypatch: pytest.MonkeyPatch, unsampled: str
) -> None:
    """When the resolver could not read its child's syscall at the deadline (macOS, an
    unmapped architecture, a child whose syscall file it could not read) it charges the
    miss as a stall anyway, and a slow child on a busy host looks the same as a hung share.
    The spawn goes on there, as before this check."""
    from kiro_crew import sandbox_roots_answer

    hooks = hooks_home / ".kiro" / "hooks"
    if unsampled == "unmapped architecture":
        monkeypatch.setattr(security_paths, "_FS_BLOCKING_SYSCALLS", frozenset())
        pool = _PoolWedgedOn(hooks)
    else:
        pool = _PoolWedgedOn(hooks, syscall=None)
    monkeypatch.setattr(security_paths, "path_resolve_executor", lambda: pool)
    refused = None
    try:
        sandbox_roots_answer.refuse_unless_spawn_roots_answer(str(hooks_home / ".kiro" / "crew"))
    except sandbox.SandboxCeilingUnsealable as exc:
        refused = exc
    assert pool.wedged == 1
    assert refused is None


@_POSIX_ONLY
def test_a_wrapped_spawn_is_refused_before_its_first_read_of_a_hung_data_home(
    hooks_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``wrap_argv`` reads the data home (the aliased-leaf warning) before it reaches either
    launcher, so the bounded check runs ahead of that read."""
    crew = hooks_home / ".kiro" / "crew"
    pool = _PoolWedgedOn(crew)
    monkeypatch.setattr(security_paths, "path_resolve_executor", lambda: pool)
    release = _hang_in_process_on(crew, monkeypatch)
    outcome: list[BaseException | None] = []

    def spawn() -> None:
        try:
            sandbox.wrap_argv([sys.executable, "-c", "pass"], "standard")
            outcome.append(None)
        except BaseException as exc:  # noqa: BLE001 -- the outcome is what is under test
            outcome.append(exc)

    worker = threading.Thread(target=spawn, daemon=True)
    try:
        worker.start()
        worker.join(_BOUND_SECS)
        stalled = worker.is_alive()
    finally:
        release.set()
        worker.join(60)
    assert not stalled, "the spawn read the data home before the bounded check"
    assert pool.wedged
    assert isinstance(outcome[0], sandbox.SandboxCeilingUnsealable)


@pytest.fixture
def windows_home(hooks_home: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """*hooks_home* on a Windows host, whatever runs the test: the home read where Windows
    reads it, and no sample of the resolver's child, as Windows gives none."""
    from kiro_crew import platform_compat, sandbox_windows

    monkeypatch.setenv("USERPROFILE", str(hooks_home))
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    monkeypatch.setattr(sandbox_windows, "config_dir", lambda: hooks_home / ".kiro" / "crew")
    return hooks_home


def _drive_table(monkeypatch: pytest.MonkeyPatch, network: Path | None) -> None:
    """Windows' drive table, faked: *network* and what sits under it on a network volume,
    every other folder on a local disk."""
    from kiro_crew import windows_acl

    def volume_is_remote(path: str) -> bool:
        return network is not None and os.path.normcase(os.fspath(path)).startswith(
            os.path.normcase(str(network))
        )

    monkeypatch.setattr(windows_acl, "volume_is_remote", volume_is_remote)


@pytest.mark.parametrize("volume", ["network", "local"])
def test_on_windows_only_a_network_volume_is_probed_and_can_refuse_the_spawn(
    windows_home: Path, monkeypatch: pytest.MonkeyPatch, volume: str
) -> None:
    """Windows gives no sample of the resolver's child, so only a network volume is
    probed. A network timeout refuses the spawn; a local folder cannot refuse and is
    skipped without charging the resolver cooldown."""
    from kiro_crew import sandbox_roots_answer

    hooks = windows_home / ".kiro" / "hooks"
    _drive_table(monkeypatch, hooks if volume == "network" else None)
    pool = _PoolWedgedOn(hooks, syscall=None)
    monkeypatch.setattr(security_paths, "path_resolve_executor", lambda: pool)
    refused = None
    try:
        sandbox_roots_answer.refuse_unless_spawn_roots_answer(str(windows_home / ".kiro" / "crew"))
    except sandbox.SandboxCeilingUnsealable as exc:
        refused = exc
    if volume == "network":
        assert pool.wedged == 1
        assert refused is not None
        assert str(hooks) in str(refused)
        assert security_paths._stall_prefix(str(hooks)) in security_paths._path_resolve_degraded
    else:
        assert pool.wedged == 0
        assert refused is None
        assert security_paths._path_resolve_degraded == {}


@pytest.mark.parametrize("hung", ["home", "data home"])
def test_the_windows_mask_is_refused_before_it_resolves_a_hung_share(
    windows_home: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, hung: str
) -> None:
    """``mask_argv`` resolves the home folder and the data home with no deadline, so the
    bounded check runs ahead of both, and a share there that stopped answering refuses
    the masked spawn within the resolver's bound, naming the folder."""
    from kiro_crew import sandbox_windows

    folder = windows_home if hung == "home" else windows_home / ".kiro" / "crew"
    _drive_table(monkeypatch, folder)
    pool = _PoolWedgedOn(folder, syscall=None)
    monkeypatch.setattr(security_paths, "path_resolve_executor", lambda: pool)
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    monkeypatch.setattr(sandbox_windows, "_ensure_run_dir", lambda: str(run_dir))
    release = _hang_in_process_on(folder, monkeypatch)
    outcome: list[BaseException | None] = []

    def spawn() -> None:
        try:
            sandbox_windows.mask_argv(
                ["codex"], mode="auto", hidden=[str(tmp_path / ".aws")], state=()
            )
            outcome.append(None)
        except BaseException as exc:  # noqa: BLE001 -- the outcome is what is under test
            outcome.append(exc)

    worker = threading.Thread(target=spawn, daemon=True)
    try:
        worker.start()
        worker.join(_BOUND_SECS)
        stalled = worker.is_alive()
    finally:
        release.set()
        worker.join(60)
    assert not stalled, f"the mask resolved the {hung} before the bounded check"
    assert pool.wedged
    assert isinstance(outcome[0], sandbox.SandboxCeilingUnsealable)
    assert str(folder) in str(outcome[0])
    if hung == "home":
        # The data home lies under the home, so only this tells the two checks apart.
        assert str(windows_home / ".kiro") not in str(outcome[0])
