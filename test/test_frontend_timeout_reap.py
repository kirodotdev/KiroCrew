"""How a timed-out frontend build's process tree is ended, on each platform.

``build_and_stage`` lists the build's descendants before it kills the root tree,
then ends each listed one. On Windows a listed number may name an unrelated
process by then (the root kill has just ended most of the tree, and Windows
reuses process ids quickly), so each descendant is ended only through a handle
pinned to the creation time read with its parentage. The root is drained through
its own creation identity, which also reaches the survivors of a root that has
already exited; only the root, the build's own unreaped child, may fall back to
a kill by number. POSIX ends the root's group and each listed pid.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from kiro_crew import frontend, platform_compat

_ROOT_PID = 424242
_ROOT_START = "900"


class _PlatformAs:
    """``platform_compat`` as ``frontend`` reads it, with ``IS_WINDOWS`` fixed.

    Only ``frontend``'s own reads see the fixed value; every other name is the
    real module's, so the staging lock and the rest run as they do on this host.
    """

    def __init__(self, *, windows: bool) -> None:
        self.IS_WINDOWS = windows

    def __getattr__(self, name):
        return getattr(platform_compat, name)


def _time_the_build_out(tmp_path: Path, monkeypatch, platform: _PlatformAs) -> None:
    """Run ``build_and_stage`` with a build whose budgeted wait, the first, times out."""
    (tmp_path / "src" / "kiro_crew" / "static").mkdir(parents=True)
    (tmp_path / "website").mkdir()
    waits: list[object] = []

    class _HangingProc:
        pid = _ROOT_PID
        returncode = None

        def wait(self, timeout=None):
            waits.append(timeout)
            if len(waits) == 1:
                raise subprocess.TimeoutExpired(cmd="npm", timeout=timeout)
            return -9

    monkeypatch.setattr(frontend.subprocess, "Popen", lambda *a, **kw: _HangingProc())
    monkeypatch.setattr(frontend, "platform_compat", platform)
    assert frontend.build_and_stage(tmp_path, npm="/usr/bin/true") is False


def test_build_timeout_reaps_a_descendant_that_escaped_the_group(tmp_path, monkeypatch):
    """A descendant in its OWN session is outside the group a killpg reaches.

    Such an escapee keeps rewriting website/dist after this holder releases the
    staging lock, so the reap must enumerate descendants and kill them too --
    and enumerate BEFORE killing, because the kill reparents survivors to init
    and erases the PPID links that identify them.
    """
    events: list[str] = []

    def _descendants(pid):
        events.append("enumerate")
        return [515151, 616161]

    def _kill(pid, sig):
        events.append(f"kill{pid}")
        return True

    def _pinned(pid, start_time, sig):
        events.append(f"pinned{pid}")
        return True

    def _start_id(pid):
        events.append(f"start{pid}")
        return _ROOT_START

    posix = _PlatformAs(windows=False)
    posix.process_descendants = _descendants
    posix.get_process_start_id = _start_id
    posix.kill_process_tree = _kill
    posix.kill_process_tree_pinned = _pinned
    _time_the_build_out(tmp_path, monkeypatch, posix)

    assert "kill515151" in events, "the escaped descendant was left writing website/dist"
    assert events[0] == "enumerate", f"enumeration must precede any kill: {events}"
    assert events == ["enumerate", "kill424242", "kill515151", "kill616161"], events


def test_windows_build_that_ends_in_time_reads_no_identity(tmp_path, monkeypatch):
    """Only a timed-out build reads the root's identity.

    A build that ends within its budget is never killed, so it needs no
    identity, and a stand-in process with no pid must still run through.
    """
    (tmp_path / "src" / "kiro_crew" / "static").mkdir(parents=True)
    (tmp_path / "website").mkdir()

    class _Failed:
        returncode = 1

        def wait(self, timeout=None):
            return self.returncode

    def _no_read(*_args):
        raise AssertionError("a build that ended in time read a process identity")

    windows = _PlatformAs(windows=True)
    windows.get_process_start_id = _no_read
    windows.process_descendant_identities = _no_read
    monkeypatch.setattr(frontend.subprocess, "Popen", lambda *a, **kw: _Failed())
    monkeypatch.setattr(frontend, "platform_compat", windows)

    assert frontend.build_and_stage(tmp_path, npm="/usr/bin/true") is False


def _identity(pid: int, start_time: str) -> platform_compat.ProcessDescendantIdentity:
    return platform_compat.ProcessDescendantIdentity(pid, _ROOT_PID, start_time)


def _windows_reap(
    tmp_path, monkeypatch, identities, pinned_kill, *, root_start: str | None = _ROOT_START
) -> list[tuple]:
    """Time a build out on Windows' path; return the calls in order."""
    events: list[tuple] = []

    def _start_id(pid):
        events.append(("start", pid))
        return root_start if pid == _ROOT_PID else None

    def _identities(pid):
        events.append(("list", pid))
        return identities

    def _bare_listing(pid):
        raise AssertionError("Windows listed descendants without their creation time")

    def _bare_kill(pid, sig):
        events.append(("tree", pid, sig))
        return True

    def _pinned(pid, start_time, sig):
        events.append(("pinned", pid, start_time, sig))
        return pinned_kill(pid)

    windows = _PlatformAs(windows=True)
    windows.get_process_start_id = _start_id
    windows.process_descendant_identities = _identities
    windows.process_descendants = _bare_listing
    windows.kill_process_tree = _bare_kill
    windows.kill_process_tree_pinned = _pinned
    _time_the_build_out(tmp_path, monkeypatch, windows)
    return events


def test_windows_drains_the_root_and_each_descendant_by_identity(tmp_path, monkeypatch):
    """The root is drained through its own creation identity, each descendant through its own.

    No kill goes by number, and the order stays: list, root tree, then the descendants.
    """
    sig = platform_compat.SIGKILL
    events = _windows_reap(
        tmp_path,
        monkeypatch,
        [_identity(515151, "1001"), _identity(616161, "1002")],
        lambda _pid: True,
    )

    assert events == [
        ("start", _ROOT_PID),
        ("list", _ROOT_PID),
        ("pinned", _ROOT_PID, _ROOT_START, sig),
        ("pinned", 515151, "1001", sig),
        ("pinned", 616161, "1002", sig),
    ], events


def test_windows_drains_the_tree_of_a_root_missing_from_the_listing(tmp_path, monkeypatch):
    """A launcher that exited before the listing still has its survivors ended.

    Toolhelp omits an exited root, so the listing proves no descendant.
    The pinned drain opens the root's own process object, which the unreaped
    child keeps alive, and ends the descendants it still anchors, Vite included.
    """
    events = _windows_reap(tmp_path, monkeypatch, None, lambda _pid: True)

    assert events == [
        ("start", _ROOT_PID),
        ("list", _ROOT_PID),
        ("pinned", _ROOT_PID, _ROOT_START, platform_compat.SIGKILL),
    ], events


@pytest.mark.parametrize(
    ("root_start", "refusal"),
    [
        pytest.param(None, True, id="no-root-identity"),
        pytest.param(_ROOT_START, False, id="identity-not-pinned"),
        pytest.param(
            _ROOT_START,
            platform_compat.WindowsCleanupCapacityError("cleanup bound reached"),
            id="cleanup-bound",
        ),
        pytest.param(_ROOT_START, OSError("drain incomplete"), id="drain-incomplete"),
    ],
)
def test_windows_root_falls_back_to_a_kill_by_number(tmp_path, monkeypatch, root_start, refusal):
    """Only the root, the build's own unreaped child, is ever killed by number.

    Its number cannot have been reused while the child is unreaped, so a root the
    pinned drain did not end is still ended, and the descendants keep their pinned
    kill after it.
    """
    sig = platform_compat.SIGKILL

    def _pinned(pid):
        if pid != _ROOT_PID:
            return True
        if isinstance(refusal, BaseException):
            raise refusal
        return refusal

    events = _windows_reap(
        tmp_path, monkeypatch, [_identity(515151, "1001")], _pinned, root_start=root_start
    )

    root_kill = [] if root_start is None else [("pinned", _ROOT_PID, _ROOT_START, sig)]
    assert events == [
        ("start", _ROOT_PID),
        ("list", _ROOT_PID),
        *root_kill,
        ("tree", _ROOT_PID, sig),
        ("pinned", 515151, "1001", sig),
    ], events


@pytest.mark.parametrize(
    "refusal",
    [
        pytest.param(False, id="exited-or-reused"),
        pytest.param(
            platform_compat.WindowsCleanupCapacityError("cleanup bound reached"),
            id="cleanup-bound",
        ),
        pytest.param(OSError("access denied"), id="os-error"),
    ],
)
def test_windows_never_kills_a_descendant_by_number(tmp_path, monkeypatch, refusal):
    """A descendant the pinned kill refuses is left alone, and the loop goes on.

    ``kill_process_tree_pinned`` answers False for a number whose process exited
    or was created at another time; a raised refusal is swallowed the same way.
    Neither makes the loop kill that number bare, nor stops it before the next
    descendant.
    """
    sig = platform_compat.SIGKILL

    def _pinned(pid):
        if pid != 515151:
            return True
        if isinstance(refusal, BaseException):
            raise refusal
        return refusal

    events = _windows_reap(
        tmp_path,
        monkeypatch,
        [_identity(515151, "1001"), _identity(616161, "1002")],
        _pinned,
    )

    assert not [e for e in events if e[0] == "tree"], f"a kill went by number: {events}"
    assert events[-1] == ("pinned", 616161, "1002", sig), events
