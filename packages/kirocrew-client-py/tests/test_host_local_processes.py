"""``host_local.kill_and_reap``, ``kill_process_tree`` and ``process_descendants``.

Ported from the host's cases for these names (``test_update_provider.py``,
``test_embedding_rebuild_process.py``, ``test_platform_compat_process_tree.py``), plus
the subtleties the brief names that no host test pins in one place: the broadcast guard,
no group signal for a reaped child or one in this process's own group, a cancellation
re-delivered and never replaced by the kill's own error, ``taskkill`` from the fixed
folder with POSIX-shaped errors, and descendants read BEFORE the kill.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import select
import subprocess
import sys
import types
from pathlib import Path
from typing import Any

import pytest
from kirocrew_client.host_local import (
    kill_and_reap,
    kill_process_tree,
    process_descendants,
    processes,
    run_killing_tree_on_timeout,
)

from .host_local_modules import own_view
from .host_local_waits import default_timeout, finished, wait_until

posix_only = pytest.mark.skipif(sys.platform == "win32", reason="POSIX process groups")


def _gone(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    except PermissionError:
        return False
    # A zombie still answers; read its state.
    if sys.platform.startswith("linux"):
        try:
            with open(f"/proc/{pid}/stat", "rb") as fh:
                return fh.read().rsplit(b")", 1)[1].split()[0] in (b"Z", b"X")
        except (FileNotFoundError, ProcessLookupError):
            return True  # its /proc entry went with it (ENOENT, or ESRCH mid-read): reaped
    # No /proc (macOS): ps reads the state. A state it cannot read is never proof of exit.
    done = subprocess.run(
        ["/bin/ps", "-o", "stat=", "-p", str(pid)],
        capture_output=True,
        timeout=default_timeout(),
        check=False,
    )
    state = done.stdout.strip()
    if done.returncode != 0 and not state:
        return True  # ps lists no such pid
    return state.startswith(b"Z")


# ── the broadcast guard ──


@pytest.mark.parametrize("pid", [0, 1, -1, True, "12"])
def test_a_reserved_or_non_int_pid_is_refused(pid: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(processes, "IS_POSIX", True)
    monkeypatch.setattr(
        own_view(monkeypatch, processes, "os"),
        "killpg",
        lambda *a: pytest.fail("signalled a group"),
        raising=False,
    )
    with pytest.raises(ValueError):
        kill_process_tree(pid)


@pytest.mark.parametrize("pgid", [1, "own"])
def test_a_broadcast_or_own_group_degrades_to_a_pid_kill(
    pgid: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(processes, "IS_POSIX", True)
    group = 777 if pgid == "own" else pgid
    # POSIX-only attributes, installed even where they are absent (a Windows run).
    monkeypatch.setattr(processes, "own_pgid", lambda: 777)
    monkeypatch.setattr(
        own_view(monkeypatch, processes, "os"), "getpgid", lambda pid: group, raising=False
    )
    monkeypatch.setattr(
        own_view(monkeypatch, processes, "os"),
        "killpg",
        lambda *a: pytest.fail("signalled a group"),
        raising=False,
    )
    killed: list[tuple[int, int]] = []
    monkeypatch.setattr(
        own_view(monkeypatch, processes, "os"), "kill", lambda pid, sig: killed.append((pid, sig))
    )
    assert kill_process_tree(4242, 15) is True
    assert killed == [(4242, 15)]


def test_the_own_group_is_read_when_the_guard_runs(monkeypatch: pytest.MonkeyPatch) -> None:
    """An app that starts a new session after importing these helpers shares its new group
    with the children it spawns then: every guard compares against the group it is in now."""
    monkeypatch.setattr(processes, "IS_POSIX", True)
    own = [500]
    monkeypatch.setattr(processes, "own_pgid", lambda: own[0])
    monkeypatch.setattr(
        own_view(monkeypatch, processes, "os"), "getpgid", lambda pid: 777, raising=False
    )
    groups: list[tuple[int, int]] = []
    monkeypatch.setattr(
        own_view(monkeypatch, processes, "os"),
        "killpg",
        lambda pgid, sig: groups.append((pgid, sig)),
        raising=False,
    )
    killed: list[tuple[int, int]] = []
    monkeypatch.setattr(
        own_view(monkeypatch, processes, "os"), "kill", lambda pid, sig: killed.append((pid, sig))
    )

    class Child:
        pid = 777
        returncode = None

        def kill(self) -> None:
            killed.append((self.pid, 9))

    assert kill_process_tree(4242, 15) is True
    assert processes._shares_own_process_group(4242) is False
    processes.kill_popen_tree(Child())  # type: ignore[arg-type]
    assert groups == [(777, 15), (777, processes.SIGKILL)]
    own[0] = 777  # setsid: the child's group is now this process's own
    groups.clear()
    killed.clear()
    assert kill_process_tree(4242, 15) is True
    assert processes._shares_own_process_group(4242) is True
    processes.kill_popen_tree(Child())  # type: ignore[arg-type]
    assert groups == []
    assert killed == [(4242, 15), (777, 9)]


# ── Windows: taskkill from the fixed folder ──


@pytest.mark.parametrize(
    ("rc", "error"), [(128, ProcessLookupError), (5, PermissionError), (1, PermissionError)]
)
def test_windows_taskkill_errors_have_the_posix_shape(
    rc: int, error: type[Exception], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(processes, "IS_POSIX", False)
    monkeypatch.setattr(
        processes, "trusted_system_bin", lambda name: rf"C:\Windows\System32\{name}.exe"
    )
    monkeypatch.setattr(
        own_view(monkeypatch, processes, "os"), "kill", lambda *a: pytest.fail("os.kill on Windows")
    )
    seen: list[list[str]] = []

    def fake_run(argv: list[str], **kw: Any) -> Any:
        seen.append(argv)
        return types.SimpleNamespace(returncode=rc, stderr=b"no", stdout=b"")

    monkeypatch.setattr(own_view(monkeypatch, processes, "subprocess"), "run", fake_run)
    with pytest.raises(error) as raised:
        kill_process_tree(4242)
    assert raised.value.taskkill_exit == rc  # type: ignore[attr-defined]
    assert seen == [[r"C:\Windows\System32\taskkill.exe", "/T", "/F", "/PID", "4242"]]


def test_windows_without_a_trusted_taskkill_refuses(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(processes, "IS_POSIX", False)
    monkeypatch.setattr(processes, "trusted_system_bin", lambda name: None)
    monkeypatch.setattr(
        own_view(monkeypatch, processes, "subprocess"),
        "run",
        lambda *a, **k: pytest.fail("ran taskkill"),
    )
    with pytest.raises(OSError, match="trusted system directories"):
        kill_process_tree(4242)


# ── kill_and_reap ──


@posix_only
@pytest.mark.asyncio
async def test_kill_and_reap_ends_the_whole_group() -> None:
    proc = await asyncio.create_subprocess_exec(
        "/bin/sh",
        "-c",
        "sleep 60 & echo $!; wait",
        stdout=asyncio.subprocess.PIPE,
        start_new_session=True,
    )
    assert proc.stdout is not None
    try:
        grandchild = int((await finished(proc.stdout.readline(), "the pid line")).strip())
    except BaseException:
        # No pid line (a readiness deadline, a bad line): end the group the test
        # started, so neither the shell nor its sleeper outlives the test.
        with contextlib.suppress(ProcessLookupError):
            os.killpg(proc.pid, processes.SIGKILL)
        await finished(proc.wait(), "the cleanup reap")
        raise
    await finished(kill_and_reap(proc, timeout=default_timeout()), "the kill")
    assert proc.returncode is not None
    wait_until(lambda: _gone(grandchild), describe=lambda: f"grandchild {grandchild} survived")


@pytest.mark.asyncio
async def test_a_reaped_child_is_never_group_signalled(monkeypatch: pytest.MonkeyPatch) -> None:
    async def tree(*a: Any) -> bool:
        pytest.fail("group-signalled a reaped child")

    monkeypatch.setattr(processes, "kill_process_tree_async", tree)
    killed: list[str] = []

    class Done:
        pid = 4242
        returncode = 0

        def kill(self) -> None:
            killed.append("kill")

        async def communicate(self) -> tuple[bytes, bytes]:
            return b"", b""

    await kill_and_reap(Done())  # type: ignore[arg-type]
    assert killed == ["kill"]


@pytest.mark.asyncio
async def test_a_child_in_our_own_group_gets_only_a_pid_kill(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(processes, "_shares_own_process_group", lambda pid: True)

    async def tree(*a: Any) -> bool:
        pytest.fail("group-signalled our own group")

    monkeypatch.setattr(processes, "kill_process_tree_async", tree)
    killed: list[str] = []

    class Live:
        pid = 4242
        returncode = None

        def kill(self) -> None:
            killed.append("kill")

        async def communicate(self) -> tuple[bytes, bytes]:
            return b"", b""

    await kill_and_reap(Live())  # type: ignore[arg-type]
    assert killed == ["kill"]


@pytest.mark.asyncio
async def test_a_successful_tree_kill_skips_the_pid_kill(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(processes, "_shares_own_process_group", lambda pid: False)
    signalled: list[tuple[int, int]] = []

    async def tree(pid: int, sig: int) -> bool:
        signalled.append((pid, sig))
        return True

    monkeypatch.setattr(processes, "kill_process_tree_async", tree)

    class Live:
        pid = 4242
        returncode = None

        def kill(self) -> None:
            pytest.fail("pid kill after a successful tree kill")

        async def communicate(self) -> tuple[bytes, bytes]:
            return b"", b""

    await kill_and_reap(Live())  # type: ignore[arg-type]
    assert signalled == [(4242, processes.SIGKILL)]


@pytest.mark.asyncio
async def test_a_cancellation_is_redelivered_and_never_replaced_by_the_kills_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The caller is cancelled while the reap waits; the tree kill and the pid kill both
    raise ``ProcessLookupError`` (the child is already gone). The cleanup still runs to
    its end, and the caller sees ``CancelledError``, not the lookup error."""
    monkeypatch.setattr(processes, "_shares_own_process_group", lambda pid: False)

    async def tree(*a: Any) -> bool:
        raise ProcessLookupError("gone")

    monkeypatch.setattr(processes, "kill_process_tree_async", tree)
    reaping = asyncio.Event()
    release = asyncio.Event()
    reaped: list[bool] = []

    class Gone:
        pid = 4242
        returncode = None

        def kill(self) -> None:
            raise ProcessLookupError("gone")

        async def communicate(self) -> tuple[bytes, bytes]:
            reaping.set()
            await release.wait()
            reaped.append(True)
            return b"", b""

    task = asyncio.ensure_future(kill_and_reap(Gone(), timeout=default_timeout()))  # type: ignore[arg-type]
    await finished(reaping.wait(), "the reap")
    task.cancel()
    await asyncio.sleep(0)
    task.cancel()  # a repeated cancellation is absorbed too
    await asyncio.sleep(0)
    assert not task.done()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await finished(task, "the cleanup")
    assert reaped == [True]


@pytest.mark.asyncio
async def test_the_reap_is_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(processes, "_shares_own_process_group", lambda pid: True)

    class Stuck:
        pid = 4242
        returncode = None

        def kill(self) -> None:
            pass

        async def communicate(self) -> tuple[bytes, bytes]:
            await asyncio.Event().wait()
            return b"", b""

    await finished(kill_and_reap(Stuck(), timeout=0.05), "the bounded reap")  # type: ignore[arg-type]


# ── descendants ──


@pytest.mark.parametrize("pid", [0, 1, -5, True, 2.0])
def test_descendants_of_a_reserved_or_non_int_pid_are_empty(
    pid: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(processes, "_posix_process_parent_map", lambda: pytest.fail("snapshot"))
    assert process_descendants(pid) == []


def test_descendants_walk_the_snapshot_breadth_first(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(processes, "IS_WINDOWS", False)
    monkeypatch.setattr(
        processes, "_posix_process_parent_map", lambda: {20: 10, 11: 10, 30: 20, 12: 11, 99: 1}
    )
    assert process_descendants(10) == [11, 20, 12, 30]


def test_an_unreadable_table_answers_no_descendants(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(processes, "IS_WINDOWS", True)

    def boom() -> dict[int, int]:
        raise OSError("snapshot failed")

    monkeypatch.setattr(processes, "_windows_process_parent_map", boom)
    assert process_descendants(4242) == []


def test_ps_is_read_from_the_fixed_folder_and_bad_rows_are_skipped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(processes, "IS_WINDOWS", False)
    monkeypatch.setattr(processes, "trusted_system_bin", lambda name: f"/fixed/{name}")
    seen: list[list[str]] = []

    def fake_output(argv: list[str], **kw: Any) -> bytes:
        seen.append(argv)
        return b"  10     1\n  11    10\ngarbage\n  -3 10\n  12   x\n"

    monkeypatch.setattr(own_view(monkeypatch, processes, "subprocess"), "check_output", fake_output)
    assert processes._posix_process_parent_map() == {10: 1, 11: 10}
    assert seen[0][0] == "/fixed/ps"


@posix_only
def test_real_descendants_are_found_before_the_kill() -> None:
    proc = subprocess.Popen(
        ["/bin/sh", "-c", "sleep 60 & echo $!; wait"],
        stdout=subprocess.PIPE,
        start_new_session=True,
    )
    try:
        assert proc.stdout is not None
        # A deadline on the pid line, so a child that never writes it fails the test
        # instead of hanging the worker; the finally still ends and reaps the group.
        ready, _, _ = select.select([proc.stdout], [], [], default_timeout())
        assert ready, "the child never wrote its grandchild's pid"
        grandchild = int(proc.stdout.readline().strip())
        assert grandchild in process_descendants(proc.pid)
    finally:
        kill_process_tree(proc.pid, processes.SIGKILL)
        proc.wait(default_timeout())


# ── the tree-killing run ──


@posix_only
def test_a_timed_out_run_in_its_own_session_kills_its_group(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The deadline passes only once the child has started its grandchild: the run's
    # first timed wait waits for the child's ready file, then times out. No wall-clock
    # deadline decides whether the grandchild exists yet.
    ready = tmp_path / "grandchild.pid"

    class ReadyThenTimedOut(subprocess.Popen):  # type: ignore[type-arg]
        timed_waits = 0

        def communicate(self, input: Any = None, timeout: float | None = None) -> Any:
            if timeout is not None and ReadyThenTimedOut.timed_waits == 0:
                ReadyThenTimedOut.timed_waits += 1
                wait_until(ready.exists, describe=lambda: "the child never started")
                raise subprocess.TimeoutExpired(self.args, timeout)
            return super().communicate(input, timeout)

    monkeypatch.setattr(own_view(monkeypatch, processes, "subprocess"), "Popen", ReadyThenTimedOut)
    with pytest.raises(subprocess.TimeoutExpired):
        run_killing_tree_on_timeout(
            ["/bin/sh", "-c", 'sleep 60 & echo $! > "$0.tmp" && mv "$0.tmp" "$0"; wait', ready],
            capture_output=True,
            timeout=default_timeout(),
            start_new_session=True,
        )
    grandchild = int(ready.read_text().strip())
    wait_until(lambda: _gone(grandchild), describe=lambda: f"grandchild {grandchild} survived")


@posix_only
def test_a_timeout_that_cuts_a_character_in_half_is_still_a_timeout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Text mode: the drain after the kill decodes what was written, half a euro sign.
    ready = tmp_path / "ready"

    class ReadyThenTimedOut(subprocess.Popen):  # type: ignore[type-arg]
        timed_waits = 0

        def communicate(self, input: Any = None, timeout: float | None = None) -> Any:
            if timeout is not None and ReadyThenTimedOut.timed_waits == 0:
                ReadyThenTimedOut.timed_waits += 1
                wait_until(ready.exists, describe=lambda: "the child never wrote")
                raise subprocess.TimeoutExpired(self.args, timeout)
            return super().communicate(input, timeout)

    monkeypatch.setattr(own_view(monkeypatch, processes, "subprocess"), "Popen", ReadyThenTimedOut)
    with pytest.raises(subprocess.TimeoutExpired):
        run_killing_tree_on_timeout(
            ["/bin/sh", "-c", 'printf "\\342\\202"; : > "$0"; exec sleep 60', ready],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=default_timeout(),
            start_new_session=True,
        )


@posix_only
def test_an_interrupted_run_reaps_the_child_it_killed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ready = tmp_path / "ready"
    spawned: list[subprocess.Popen[bytes]] = []

    class InterruptedOnceReady(subprocess.Popen):  # type: ignore[type-arg]
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, **kwargs)
            spawned.append(self)

        def communicate(self, input: Any = None, timeout: float | None = None) -> Any:
            wait_until(ready.exists, describe=lambda: "the child never started")
            raise KeyboardInterrupt

    monkeypatch.setattr(
        own_view(monkeypatch, processes, "subprocess"), "Popen", InterruptedOnceReady
    )
    with pytest.raises(KeyboardInterrupt):
        run_killing_tree_on_timeout(
            ["/bin/sh", "-c", ': > "$0"; exec sleep 60', ready],
            capture_output=True,
            timeout=default_timeout(),
            start_new_session=True,
        )
    assert spawned and spawned[0].returncode is not None, "the killed child was not reaped"


def test_without_a_tree_arm_it_is_the_stdlib_run() -> None:
    done = run_killing_tree_on_timeout([sys.executable, "-c", "print(1)"], capture_output=True)
    assert done.returncode == 0 and done.stdout.strip() == b"1"
