"""Tests for the subprocess-pool executor and its realpath child."""

from __future__ import annotations

import ast
import io
import os
import pathlib
import struct
import subprocess
import sys
import textwrap
import threading
import time
import types

import pytest
from path_gate_late_answer_helpers import LateAnswerClock

from kiro_crew import platform_compat_fdwait
from kiro_crew.security import _child_realpath as child_mod
from kiro_crew.security.paths import _resolved_spellings_inline as _resolved_spellings
from kiro_crew.subprocess_pool import executor as executor_mod
from kiro_crew.subprocess_pool.executor import (
    OP_REALPATH_MANY,
    OP_REALPATH_SPELLINGS,
    SubprocessPoolExecutor,
    SubprocessPoolTimeout,
    SubprocessPoolUnavailable,
    pack_strings,
    unpack_strings,
)
from kiro_crew.testing.clock import ManualClock
from kiro_crew.testing.links import make_dir_link
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, wait_until

_CHILD = pathlib.Path(child_mod.__file__)

# Windows rejects a newline in a filename outright and stores names as UTF-16, so a
# byte sequence that is not valid UTF-8 cannot round-trip through one. The framing
# that handles both is tested directly in TestFraming, which is pure-function and
# runs everywhere; what cannot run off POSIX is creating such a file to compare the
# child against the thread.
posix_names_only = pytest.mark.skipif(
    os.name == "nt", reason="POSIX filename semantics: newline and non-UTF-8 names"
)

# A newline is a legal APFS/HFS+ name unit, but a byte sequence that is not valid
# UTF-8 is not: ``os.mkdir`` on macOS refuses it with EILSEQ before the resolver is
# ever reached, so that ONE case is skipped there as well (the same skip every other
# non-UTF-8 path test in this suite carries).
utf8_relaxed_names_only = pytest.mark.skipif(
    os.name == "nt" or sys.platform == "darwin",
    reason="non-UTF-8 bytes are not legal NTFS or APFS/HFS+ name units",
)


@pytest.fixture
def pool():
    executor = SubprocessPoolExecutor(workers=2)
    try:
        yield executor
    finally:
        executor.shutdown(wait=False)


@pytest.fixture(scope="module")
def single_worker_pool():
    # Module-scoped: one interpreter child serves every case that requests it, not one per test.
    executor = SubprocessPoolExecutor(workers=1, ceiling_secs=600.0)
    try:
        yield executor
    finally:
        executor.shutdown(wait=False)


def _request_frame(request_id: int, op: int, payload: bytes) -> bytes:
    body = struct.pack(">IB", request_id, op) + payload
    return struct.pack(">I", len(body)) + body


def _first_response_ok(stdout: bytes) -> bool:
    (length,) = struct.unpack_from(">I", stdout, 0)
    body = stdout[4 : 4 + length]
    return body[4] == 0 and bool(unpack_strings(body[5:]))


class TestFraming:
    """Length prefixes, because a POSIX filename may contain a newline."""

    @pytest.mark.parametrize(
        "values",
        [
            [],
            [b""],
            [b"/plain/path"],
            [b"/two\nline/name", b"/second"],
            [b"/trailing\n"],
            [b"\n"],
            [b"/non\xffutf8/name"],
            [b"/a" * 1000],
            [b"/a\nb", b"", b"/c\n\nd", b"\xff\n\xfe"],
        ],
    )
    def test_protocol_round_trips(self, values: list[bytes]) -> None:
        assert unpack_strings(pack_strings(values)) == values

    def test_a_newline_in_a_name_does_not_split_one_value_into_two(self) -> None:
        # The regression this framing exists to prevent: newline framing would
        # read b"/a\nb" as two values and shift every later answer by one.
        assert unpack_strings(pack_strings([b"/a\nb"])) == [b"/a\nb"]

    @pytest.mark.parametrize("payload", [b"", b"\x00\x00\x00\x01", b"\x00\x00\x00\x01\x00\x00"])
    def test_a_truncated_frame_is_rejected_not_guessed(self, payload: bytes) -> None:
        with pytest.raises(ValueError):
            unpack_strings(payload)


class TestChildIsolation:
    """The child must never import kiro_crew: the cold-start budget depends on it."""

    def test_the_child_imports_stdlib_only(self) -> None:
        tree = ast.parse(_CHILD.read_text(encoding="utf-8"))
        imported: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                if node.level:
                    pytest.fail("the child must not use a relative import")
                if node.module:
                    imported.add(node.module.split(".")[0])
        assert "kiro_crew" not in imported
        assert imported <= {"__future__", "os", "pathlib", "struct", "sys"}

    def test_the_child_answers_without_site_packages(self, tmp_path: pathlib.Path) -> None:
        # Launched exactly as the pool launches it, with -S. If the child ever
        # needed an installed package this would fail rather than silently
        # regressing start-up to a dependency-graph walk.
        target = tmp_path / "real"
        target.mkdir()
        proc = subprocess.run(
            [sys.executable, "-S", str(_CHILD)],
            input=_request_frame(1, OP_REALPATH_SPELLINGS, os.fsencode(str(target))),
            capture_output=True,
            timeout=60,
        )
        assert proc.returncode == 0
        assert _first_response_ok(proc.stdout)

    def test_the_child_is_spawned_with_no_console_window(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Under a console-less gateway Windows opens a visible window for a console
        # child unless the spawn carries CREATE_NO_WINDOW. The flag value is
        # pinned to Windows' own, so the check means the same on every host.
        no_window = 0x08000000
        monkeypatch.setattr(executor_mod, "_SUBPROCESS_NO_WINDOW", no_window, raising=False)
        seen: dict[str, object] = {}

        def _record(*args: object, **kwargs: object) -> object:
            seen.update(kwargs)
            raise OSError("recorded, not spawned")

        monkeypatch.setattr(executor_mod.subprocess, "Popen", _record)
        with pytest.raises(OSError, match="recorded, not spawned"):
            executor_mod._Child("pass")._spawn()
        assert seen.get("creationflags") == no_window


class TestResolutionParity:
    """The child must answer what the thread it replaces answered."""

    def test_a_symlink_resolves_to_its_target(self, pool, tmp_path: pathlib.Path) -> None:
        target = tmp_path / "target"
        target.mkdir()
        link = tmp_path / "link"
        make_dir_link(link, target)
        assert pool.realpath_spellings(str(link)) == _resolved_spellings(str(link))
        assert str(target.resolve()) in pool.realpath_spellings(str(link))

    @posix_names_only
    def test_a_name_containing_a_newline_resolves(self, pool, tmp_path: pathlib.Path) -> None:
        odd = tmp_path / "two\nline"
        odd.mkdir()
        assert pool.realpath_spellings(str(odd)) == _resolved_spellings(str(odd))

    @utf8_relaxed_names_only
    def test_a_name_that_is_not_utf8_round_trips(self, pool, tmp_path: pathlib.Path) -> None:
        raw = os.path.join(os.fsencode(str(tmp_path)), b"not\xffutf8")
        os.mkdir(raw)
        name = os.fsdecode(raw)
        assert pool.realpath_spellings(name) == _resolved_spellings(name)

    def test_a_missing_path_resolves_lexically_like_the_thread_did(
        self, pool, tmp_path: pathlib.Path
    ) -> None:
        missing = str(tmp_path / "nope" / "deeper")
        assert pool.realpath_spellings(missing) == _resolved_spellings(missing)

    def test_a_symlink_repointed_after_a_first_answer_is_not_served_stale(
        self, pool, tmp_path: pathlib.Path
    ) -> None:
        # The child holds no cache of its own. A second question about the same
        # spelling must see the new target, or the gate could be answered from a
        # pre-repoint reading.
        first, second = tmp_path / "first", tmp_path / "second"
        first.mkdir()
        second.mkdir()
        link = tmp_path / "link"
        make_dir_link(link, first)
        assert str(first.resolve()) in pool.realpath_spellings(str(link))
        link.unlink()
        make_dir_link(link, second)
        answer = pool.realpath_spellings(str(link))
        assert str(second.resolve()) in answer
        assert str(first.resolve()) not in answer


class TestRelativePathsResolveLikeTheParent:
    """A relative path must resolve against the CALLER's directory, not the child's.

    ``realpath`` anchors a relative path to the working directory, so a child with
    its own CWD would answer a different question than the in-process resolver it
    replaces. On a sensitive-path gate that direction of error fails OPEN: the
    resolved form lands somewhere harmless and never matches the denylist.
    """

    def test_a_relative_path_matches_what_the_thread_answers(
        self, pool, tmp_path: pathlib.Path, monkeypatch
    ) -> None:
        target = tmp_path / "target"
        target.mkdir()
        monkeypatch.chdir(tmp_path)
        assert pool.realpath_spellings("target") == _resolved_spellings("target")

    def test_a_relative_symlink_still_resolves_to_its_real_target(
        self, pool, tmp_path: pathlib.Path, monkeypatch
    ) -> None:
        # The fail-open shape: were the relative name anchored to the package
        # directory instead of here, this would resolve under the package and the
        # caller's denylist comparison would simply not match.
        secret = tmp_path / "credential-store"
        secret.mkdir()
        link = tmp_path / "link"
        make_dir_link(link, secret)
        monkeypatch.chdir(tmp_path)
        answer = pool.realpath_spellings("link")
        assert str(secret.resolve()) in answer
        package_dir = str(pathlib.Path(_CHILD).parent)
        assert not any(spelling.startswith(package_dir) for spelling in answer)

    def test_a_dot_relative_spelling_resolves_here(
        self, pool, tmp_path: pathlib.Path, monkeypatch
    ) -> None:
        target = tmp_path / "nested" / "leaf"
        target.mkdir(parents=True)
        monkeypatch.chdir(tmp_path)
        assert pool.realpath_spellings("./nested/leaf") == _resolved_spellings("./nested/leaf")

    def test_a_relative_path_is_anchored_after_the_caller_changes_directory(
        self, tmp_path: pathlib.Path, monkeypatch
    ) -> None:
        """The case inheriting the CWD does NOT cover, so the one that pins the fix.

        A child is long-lived and its CWD is whatever it inherited when it spawned.
        Once the caller chdirs, that inherited CWD is stale, so only absolutizing in
        the parent keeps a relative path anchored where the caller means.

        It takes ``workers=1`` to see this. The tests above cannot: they chdir before
        the first request, so the child inherits the new directory; and with the
        default two children the second request is served by the one that has not
        spawned yet, which starts in the new directory too. Both mask the bug.
        """
        executor = SubprocessPoolExecutor(workers=1)
        try:
            before = tmp_path / "before"
            before.mkdir()
            monkeypatch.chdir(before)
            executor.realpath_spellings(str(before))  # the single child spawns HERE

            after = tmp_path / "after"
            (after / "leaf").mkdir(parents=True)
            monkeypatch.chdir(after)
            answer = executor.realpath_spellings("leaf")
            assert answer == _resolved_spellings("leaf")
            assert str((after / "leaf").resolve()) in answer
        finally:
            executor.shutdown(wait=False)


class TestFailClosed:
    """A child that cannot answer must raise, never return an empty answer."""

    def test_a_killed_child_is_respawned_and_never_answers_empty(
        self, pool, tmp_path: pathlib.Path
    ) -> None:
        target = tmp_path / "real"
        target.mkdir()
        assert pool.realpath_spellings(str(target))  # spawn it
        for child in pool._children:
            proc = child.proc
            if proc is not None:
                proc.kill()
                proc.wait(timeout=30)
        # A crash costs one refused resolution (the leased slot's child is dead, and
        # a caller never spawns), then the reaper respawns off the calling thread and
        # the next call answers; at no point is an empty set returned for a path that
        # does resolve.
        deadline = time.monotonic() + 10.0
        while True:
            wait_until(
                lambda: pool.realpath_spellings(str(target)),
                timeout=deadline - time.monotonic(),
                describe=lambda: "the reaper never respawned the slot",
                ignoring=(SubprocessPoolUnavailable,),
            )
            break

    def test_a_child_that_never_answers_is_killed_at_the_ceiling(
        self, tmp_path: pathlib.Path
    ) -> None:
        script = tmp_path / "hang.py"
        script.write_text(
            textwrap.dedent("""
                import sys, time
                sys.stdin.buffer.read(4)
                time.sleep(3600)
                """),
            encoding="utf-8",
        )
        executor = SubprocessPoolExecutor(workers=2, script=str(script), ceiling_secs=1.0)
        try:
            with pytest.raises(SubprocessPoolUnavailable):
                executor.submit_op(OP_REALPATH_SPELLINGS, b"/x").result(timeout=60)
        finally:
            executor.shutdown(wait=False)

    def test_an_unknown_op_raises_unavailable(self, pool) -> None:
        with pytest.raises(SubprocessPoolUnavailable):
            pool.submit_op(99, b"/x").result(timeout=60)

    def test_an_error_response_carries_no_path(self, pool, tmp_path: pathlib.Path) -> None:
        secret = str(tmp_path / "credential-store-name")
        with pytest.raises(SubprocessPoolUnavailable) as caught:
            pool.submit_op(99, os.fsencode(secret)).result(timeout=60)
        assert "credential-store-name" not in str(caught.value)


class TestIdleStop:
    """A pool nobody asks stops its children, and the next request brings them back."""

    def test_an_idle_pool_stops_its_children_and_the_next_request_respawns_them(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
    ) -> None:
        # The idle period is read off the executor module's own clock; the reaper's
        # tick and every pipe wait keep real time.
        clock = ManualClock()
        clock.install(monkeypatch, executor_mod)
        executor = SubprocessPoolExecutor(workers=2)
        target = tmp_path / "real"
        target.mkdir()
        try:
            expected = _resolved_spellings(str(target))
            answer = executor.realpath_spellings(str(target), timeout=FALLBACK_TIMEOUT_SECS)
            assert answer == expected
            wait_until(lambda: executor.live_children() == 2)
            before = [child.proc for child in executor._children]
            # The idle period, read off the module so a tree without it fails at the wait.
            clock.advance(getattr(executor_mod, "_IDLE_STOP_SECS", 60.0))
            wait_until(
                lambda: executor.live_children() == 0
                and all(proc is not None and proc.poll() is not None for proc in before),
                describe=lambda: f"{executor.live_children()} children live, "
                f"{sum(p is None or p.poll() is None for p in before)} unexited after idling",
            )
            answer = executor.realpath_spellings(str(target), timeout=FALLBACK_TIMEOUT_SECS)
            assert answer == expected
            wait_until(lambda: executor.live_children() == 2)
            assert all(child.proc not in before for child in executor._children)
        finally:
            executor.shutdown(wait=False)

    def test_no_pool_stops_its_children_on_its_own_during_a_test_run(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # The shared path-resolver pool outlives the test that created it. An idle stop
        # would SIGKILL its children from the reaper thread inside whichever later test
        # is running, where a test that patches ``os.kill`` for the whole process takes
        # those signals as its own.
        executor = SubprocessPoolExecutor(workers=2)
        try:
            # Live and on the ready queue: the only children an idle stop takes.
            wait_until(
                lambda: executor.live_children() == 2
                and all(child.queued for child in executor._children)
            )
            child_pids = {child.proc.pid for child in executor._children}
            signalled: list[int] = []
            real_kill = os.kill

            def _recording_kill(pid: int, sig: int) -> None:
                if pid in child_pids:
                    signalled.append(pid)
                real_kill(pid, sig)

            monkeypatch.setattr(os, "kill", _recording_kill)
            # The tick the reaper runs, an hour after the last request.
            executor._stop_idle_children(time.monotonic() + 3600.0)
            assert signalled == []
            assert executor.live_children() == 2
        finally:
            executor.shutdown(wait=False)


class TestCallerThreadDispatch:
    """The transport must stay on the thread that wants the answer.

    This is the regression that matters most here, because it is invisible to every
    other test: a variant that routes child work through a
    ``ThreadPoolExecutor`` passes all of them while being 33x slower under load.
    Measured with the same child and 48 pure-Python contenders, 81 ms on the
    calling thread against 2681 ms through a pool -- past the 2000 ms resolver
    budget, so the pooled shape does not fix the bug at all.
    """

    def _record_threads(self, pool, monkeypatch) -> list[int]:
        seen: list[int] = []
        child_type = type(pool._children[0])
        original = child_type.request

        def _recording(child, op, payload, deadline=None):
            seen.append(threading.get_ident())
            return original(child, op, payload, deadline)

        monkeypatch.setattr(child_type, "request", _recording)
        return seen

    def test_the_convenience_call_runs_the_transport_on_the_calling_thread(
        self, pool, monkeypatch, tmp_path: pathlib.Path
    ) -> None:
        seen = self._record_threads(pool, monkeypatch)
        pool.realpath_spellings(str(tmp_path))
        assert seen == [threading.get_ident()]

    def test_an_awaited_future_runs_the_transport_on_the_awaiting_thread(
        self, pool, monkeypatch, tmp_path: pathlib.Path
    ) -> None:
        seen = self._record_threads(pool, monkeypatch)
        future = pool.submit_op(OP_REALPATH_SPELLINGS, os.fsencode(str(tmp_path)))
        assert seen == [], "submitting must not hand the work to another thread"
        # Awaited with no timeout, because with one a platform whose pipes are not
        # selectable (Windows) deliberately runs the read on a pool thread to keep the
        # caller bounded -- but the TEST stays bounded: the await runs on a helper
        # thread joined under a timeout, and that helper must be the transport thread.
        outcome: list[object] = []

        def _await() -> None:
            try:
                outcome.append(future.result())
            except BaseException as exc:  # noqa: BLE001 - surfaced to the test below
                outcome.append(exc)

        awaiting = threading.Thread(target=_await, name="awaiting-caller", daemon=True)
        awaiting.start()
        awaiting.join(timeout=60.0)
        assert not awaiting.is_alive(), "the awaited future never returned"
        assert outcome and not isinstance(outcome[0], BaseException), outcome
        assert seen == [awaiting.ident]

    def test_the_executor_keeps_no_worker_pool_for_child_work(self, pool) -> None:
        # A pool here would be the defect re-entering by the back door.
        assert not hasattr(pool, "_pool")

    def test_an_unawaited_future_cancels_cleanly_because_nothing_ran(
        self, pool, monkeypatch, tmp_path: pathlib.Path
    ) -> None:
        seen = self._record_threads(pool, monkeypatch)
        future = pool.submit_op(OP_REALPATH_SPELLINGS, os.fsencode(str(tmp_path)))
        assert future.cancel() is True
        assert future.cancelled() is True
        assert seen == []

    def test_a_future_already_awaited_refuses_to_cancel(self, pool, tmp_path: pathlib.Path) -> None:
        # Truthful the other way round: the work did happen, so a caller cannot
        # read a successful cancel as "nothing ran".
        future = pool.submit_op(OP_REALPATH_SPELLINGS, os.fsencode(str(tmp_path)))
        future.result(timeout=60)
        assert future.cancel() is False

    def test_a_second_await_reuses_the_answer_rather_than_asking_again(
        self, pool, monkeypatch, tmp_path: pathlib.Path
    ) -> None:
        seen = self._record_threads(pool, monkeypatch)
        future = pool.submit_op(OP_REALPATH_SPELLINGS, os.fsencode(str(tmp_path)))
        first = future.result(timeout=60)
        assert future.result(timeout=60) == first
        assert len(seen) == 1


class TestCallerBudget:
    """A budget that expires means the mount did not answer, and only that."""

    @staticmethod
    def _hanging(tmp_path: pathlib.Path) -> str:
        script = tmp_path / "hang.py"
        script.write_text(
            textwrap.dedent("""
                import sys, time
                sys.stdin.buffer.read(4)
                time.sleep(3600)
                """),
            encoding="utf-8",
        )
        return str(script)

    @staticmethod
    def _spawned(executor: SubprocessPoolExecutor) -> dict[int, subprocess.Popen[bytes]]:
        """Every child once the reaper has spawned it, by pid, so a test can tell a
        destroyed one from a fresh one.  Only the reaper spawns (a caller never does),
        so this waits for its start-up tick rather than spawning from the test thread."""
        wait_until(
            lambda: all(child.proc is not None for child in executor._children),
            timeout=10.0,
            describe=lambda: "reaper never spawned all pool children",
        )
        return {child.proc.pid: child.proc for child in executor._children if child.proc}

    @staticmethod
    def _assert_leased_child_destroyed(
        executor: SubprocessPoolExecutor, before: dict[int, subprocess.Popen[bytes]]
    ) -> None:
        """The child that timed out is gone: no slot holds it and it has been killed.

        The OTHER slot keeps its process, and the reaper respawns the emptied slot in
        the background, so "every slot is empty" is not the invariant -- "the timed-out
        process is in no slot and is dead" is.
        """
        still_held = {child.proc.pid for child in executor._children if child.proc}
        destroyed = [proc for pid, proc in before.items() if pid not in still_held]
        assert len(destroyed) == 1, (before.keys(), still_held)
        assert destroyed[0].wait(timeout=10.0) is not None

    @staticmethod
    def _bound_caller_waits(
        monkeypatch: pytest.MonkeyPatch,
        executor: SubprocessPoolExecutor,
        budget: float,
        clock: ManualClock | None = None,
    ) -> list[tuple[str, float | None]]:
        """Record every wait the calling thread makes, refusing one past *budget*.

        The caller blocks in exactly three places: the free-queue lease, ``select`` on
        the child's pipe, and (where ``select`` cannot watch a pipe) the reader
        future.  Each is handed a timeout derived from the caller's absolute deadline,
        so each must be at most *budget* (plus float error from deadline minus clock).
        A wait with no timeout, a pipe read with no deadline, or one past the budget is
        refused at once on the calling thread, so the test fails by name instead of
        hanging on the silent child.  Other threads are left alone.

        With *clock* (a :class:`ManualClock` installed on the executor module) the
        caller's deadline moves only through the reader wait: that wait still blocks
        for real for the timeout it was handed, then advances the clock by it.
        """
        caller = threading.get_ident()
        waits: list[tuple[str, float | None]] = []

        def _check(kind: str, timeout: float | None) -> None:
            if threading.get_ident() != caller:
                return
            waits.append((kind, timeout))
            assert (
                timeout is not None and timeout <= budget + 1e-6
            ), f"the caller's {kind} waited {timeout!r}, past its {budget} s budget"

        real_get = executor._free.get

        def _bounded_get(block: bool = True, timeout: float | None = None):
            _check("lease", timeout)
            return real_get(block, timeout)

        real_select = executor_mod.select.select

        def _bounded_select(rlist, wlist, xlist, timeout=None):
            _check("select", timeout)
            return real_select(rlist, wlist, xlist, timeout)

        real_read = executor_mod._read_exactly

        def _deadlined_read(stream, count, deadline, **kwargs):
            if threading.get_ident() == caller and executor_mod._CAN_SELECT_PIPES:
                assert deadline is not None, "the caller read the pipe with no deadline"
            return real_read(stream, count, deadline, **kwargs)

        real_readers = executor._bounded_readers

        class _BoundedFuture:
            def __init__(self, future) -> None:
                self._future = future

            def done(self) -> bool:
                return self._future.done()

            def result(self, timeout: float | None = None):
                _check("reader", timeout)
                try:
                    return self._future.result(timeout=timeout)
                finally:
                    if clock is not None and timeout is not None:
                        clock.advance(timeout)

        def _submit(fn, *args, **kwargs):
            return _BoundedFuture(real_readers.submit(fn, *args, **kwargs))

        monkeypatch.setattr(executor._free, "get", _bounded_get)
        monkeypatch.setattr(executor_mod, "select", types.SimpleNamespace(select=_bounded_select))
        monkeypatch.setattr(executor_mod, "_read_exactly", _deadlined_read)
        monkeypatch.setattr(
            executor,
            "_bounded_readers",
            types.SimpleNamespace(submit=_submit, shutdown=real_readers.shutdown),
        )
        return waits

    def test_a_silent_child_raises_timeout_at_the_callers_budget(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
    ) -> None:
        # The ceiling is parked far away so the CALLER's budget is what fires: every
        # wait the caller makes is handed at most that budget.
        executor = SubprocessPoolExecutor(
            workers=2, script=self._hanging(tmp_path), ceiling_secs=600.0
        )
        try:
            waits = self._bound_caller_waits(monkeypatch, executor, budget=1.0)
            with pytest.raises(TimeoutError):
                executor.call_op(OP_REALPATH_SPELLINGS, b"/x", timeout=1.0)
            assert waits and waits[0][0] == "lease", waits
        finally:
            executor.shutdown(wait=False)

    @pytest.mark.skipif(
        not executor_mod._CAN_SELECT_PIPES, reason="the per-read deadline needs select on a pipe"
    )
    def test_answer_in_pipe_at_deadline_is_read(self, tmp_path: pathlib.Path, monkeypatch) -> None:
        # The calling thread can get the GIL back after its deadline although the
        # child answered in time.  An answer already in the pipe is the child's
        # completed realpath, so it is returned, and the healthy child is kept.
        target = tmp_path / "target"
        target.mkdir()
        link = tmp_path / "link"
        link.symlink_to(target)
        executor = SubprocessPoolExecutor(workers=2, ceiling_secs=600.0)
        try:
            before = self._spawned(executor)
            clock = LateAnswerClock(monkeypatch)
            answer = executor.realpath_spellings(str(link), timeout=FALLBACK_TIMEOUT_SECS)
            assert clock.late_reads >= 1, "the double never made the read late"
            assert clock.drains == [0.0, executor_mod._ANSWERED_FRAME_DRAIN_SECS]
            assert str(target.resolve()) in answer
            assert {child.proc.pid for child in executor._children if child.proc} == set(before)
        finally:
            executor.shutdown(wait=False)

    def test_a_slot_leased_after_the_deadline_is_released_unused(
        self, tmp_path: pathlib.Path, monkeypatch
    ) -> None:
        # The calling thread can get a slot only after its deadline has passed.  No
        # answer can arrive in zero time and a timed-out child is killed, so no
        # request is sent: the caller gets the plain ``TimeoutError`` of a lease that
        # found no child in time, and the healthy child goes back to the queue.
        executor = SubprocessPoolExecutor(workers=2, ceiling_secs=600.0)
        try:
            before = self._spawned(executor)
            wait_until(
                lambda: executor._free.qsize() >= len(before),
                timeout=FALLBACK_TIMEOUT_SECS,
                describe=lambda: "reaper never queued all pool children",
            )
            caller = threading.get_ident()
            offset = [0.0]
            leased: list[int] = []
            real_time = executor_mod.time
            real_lease = executor._lease

            class _CallerScopedTime:
                """The ``time`` module, with ``monotonic`` shifted on the calling thread only."""

                def __getattr__(self, name: str):
                    return getattr(real_time, name)

                @staticmethod
                def monotonic() -> float:
                    shift = offset[0] if threading.get_ident() == caller else 0.0
                    return real_time.monotonic() + shift

            def lease_then_pass_deadline(deadline):
                child = real_lease(deadline)
                leased.append(child.proc.pid)
                if len(leased) == 1:
                    offset[0] += 3600.0
                return child

            monkeypatch.setattr(executor_mod, "time", _CallerScopedTime())
            monkeypatch.setattr(executor, "_lease", lease_then_pass_deadline)
            with pytest.raises(TimeoutError) as raised:
                executor.call_op(OP_REALPATH_SPELLINGS, b"/", timeout=FALLBACK_TIMEOUT_SECS)
            assert type(raised.value) is TimeoutError, type(raised.value)
            assert leased and leased[0] in before
            assert before[leased[0]].poll() is None
            assert {child.proc.pid for child in executor._children if child.proc} == set(before)
            assert executor._free.qsize() == len(before)

            offset[0] = 0.0
            answer = executor.realpath_spellings(str(tmp_path), timeout=FALLBACK_TIMEOUT_SECS)
            assert str(tmp_path.resolve()) in answer
            assert {child.proc.pid for child in executor._children if child.proc} == set(before)
        finally:
            executor.shutdown(wait=False)

    @pytest.mark.skipif(
        not executor_mod._CAN_SELECT_PIPES, reason="the per-read deadline needs select on a pipe"
    )
    @pytest.mark.parametrize("deadline_offset", [-1.0, 0.5])
    def test_the_rest_of_an_answered_frame_is_drained_after_the_deadline(
        self, fabric_off_and_on, monkeypatch, deadline_offset
    ) -> None:
        # An answer can arrive in pieces.  Once its header is in, the child's
        # realpath is done, so each wait for a further piece gets at least
        # ``drain_secs``, whether the deadline has passed (-1.0) or is about to
        # (0.5).  The second piece is written only after the read has seen the
        # pipe empty, so a shorter wait there would refuse.
        read_fd, write_fd = os.pipe()
        reader = os.fdopen(read_fd, "rb", buffering=0)
        writer = os.fdopen(write_fd, "wb", buffering=0)
        writer.write(b"a" * 8)
        real_select = executor_mod.select.select
        polls: list[float] = []

        def select_then_write(rlist, wlist, xlist, timeout):
            polls.append(timeout)
            if len(polls) == 2:
                assert real_select(rlist, [], [], 0) == ([], [], []), "second piece came early"
                writer.write(b"b" * 8)
            return real_select(rlist, wlist, xlist, timeout)

        def wait_then_write(waits, timeout):  # the fabric's wait, on the same script
            return select_then_write(waits, [], [], timeout)[0]

        if fabric_off_and_on:
            monkeypatch.setattr(platform_compat_fdwait, "wait_readable", wait_then_write)
        else:
            scripted = types.SimpleNamespace(select=select_then_write)
            monkeypatch.setattr(executor_mod, "select", scripted)
        try:
            deadline = time.monotonic() + deadline_offset
            got = executor_mod._read_exactly(reader, 16, deadline, drain_secs=30.0)
        finally:
            writer.close()
            reader.close()
        assert got == b"a" * 8 + b"b" * 8
        assert polls == [30.0, 30.0]

    @pytest.mark.skipif(
        not executor_mod._CAN_SELECT_PIPES, reason="the per-read deadline needs select on a pipe"
    )
    def test_a_spent_deadline_with_nothing_in_the_pipe_still_times_out(self) -> None:
        read_fd, write_fd = os.pipe()
        with os.fdopen(read_fd, "rb", buffering=0) as reader, os.fdopen(write_fd, "wb"):
            with pytest.raises(executor_mod._ChildTimeout):
                executor_mod._read_exactly(reader, 4, time.monotonic() - 1.0)

    def test_a_timed_out_child_is_destroyed_rather_than_reused(
        self, tmp_path: pathlib.Path
    ) -> None:
        # Its pipe is mid-frame: reusing it could pair one path's answer with
        # another path's question, which is the one fault this protocol must not have.
        executor = SubprocessPoolExecutor(
            workers=2, script=self._hanging(tmp_path), ceiling_secs=600.0
        )
        try:
            before = self._spawned(executor)
            with pytest.raises(TimeoutError):
                executor.call_op(OP_REALPATH_SPELLINGS, b"/x", timeout=1.0)
            self._assert_leased_child_destroyed(executor, before)
        finally:
            executor.shutdown(wait=False)

    def test_a_timed_out_child_is_reaped_off_the_calling_thread(
        self, tmp_path: pathlib.Path
    ) -> None:
        # The deadline arm kills but does not ``wait``: a child wedged in an
        # uninterruptible syscall dies only when the syscall returns, and waiting for
        # that on the caller (the event loop, for the resolver) would add the wait's
        # timeout to the bound the caller was promised.  The reaper collects it.
        executor = SubprocessPoolExecutor(
            workers=1, script=self._hanging(tmp_path), ceiling_secs=600.0
        )
        try:
            before = self._spawned(executor)
            (victim,) = before.values()
            with pytest.raises(TimeoutError):
                executor.call_op(OP_REALPATH_SPELLINGS, b"/x", timeout=0.5)
            # Handed to the reaper (or already collected by a tick that raced us).
            unreaped = executor._unreaped
            assert victim in unreaped._procs or victim.poll() is not None
            wait_until(lambda: victim not in unreaped._procs, timeout=10.0)
            assert victim not in unreaped._procs, "the reaper collects a killed child"
            assert victim.returncode is not None
        finally:
            executor.shutdown(wait=False)

    def test_killed_but_unexited_children_are_bounded_and_a_slot_respawns_below_the_bound(
        self, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # A child killed at its deadline on a wedged mount dies only when its syscall
        # returns -- for a hung mount, maybe never.  Two review findings meet here: the
        # slot must respawn anyway (or one permanently wedged mount retires the slot,
        # then the pool, for good), and the pool must not grow such children without
        # bound (PID exhaustion).  So the pool keeps at most ``2 * workers`` of them;
        # below the bound the slot respawns at once, at it the slot stays empty and a
        # caller is refused at once rather than after its budget.  Simulated, because
        # a real child cannot be made to ignore SIGKILL.
        executor = SubprocessPoolExecutor(
            workers=1, script=self._hanging(tmp_path), ceiling_secs=600.0
        )
        try:
            assert executor._unreaped.capacity == 2
            with pytest.raises(TimeoutError):
                executor.call_op(OP_REALPATH_SPELLINGS, b"/x", timeout=0.5)
            slot = executor._children[0]
            still_alive = types.SimpleNamespace(poll=lambda: None)
            executor._unreaped._procs = [still_alive]  # one corpse, below the bound
            wait_until(
                lambda: slot.proc is not None,
                timeout=10.0,
                describe=lambda: "below the bound the slot respawns at once",
            )
            assert slot.proc is not None, "below the bound the slot respawns at once"
            slot.kill_async()
            slot.proc.wait(timeout=10.0)
            executor._unreaped._procs = [still_alive, still_alive]  # at the bound
            for _ in range(4):
                time.sleep(0.6)  # flake-ok: deliberately drives four reaper-tick cycles
                slot.ensure_spawned()
            assert (
                slot.proc is None or slot.proc.poll() is not None
            ), "at the bound the slot must not spawn a third process"
            caller = threading.get_ident()
            real_get = executor._free.get

            def _refuse_waiting(*args, **kwargs):
                if threading.get_ident() == caller:
                    raise AssertionError(
                        "exhaustion is reported at once: the caller waited on the free queue"
                    )
                return real_get(*args, **kwargs)

            class _NoSleepOnCaller:
                def __getattr__(self, name):
                    return getattr(time, name)

                def sleep(self, secs):
                    if threading.get_ident() == caller:
                        raise AssertionError("exhaustion is reported at once: the caller slept")
                    time.sleep(secs)

            # The caller may neither wait on the free queue nor sleep: the refusal
            # comes from the pre-check, not after (part of) its 5 s budget.
            with monkeypatch.context() as mp:
                mp.setattr(executor._free, "get", _refuse_waiting)
                mp.setattr(executor_mod, "time", _NoSleepOnCaller())
                with pytest.raises(SubprocessPoolUnavailable, match="have not exited"):
                    executor.call_op(OP_REALPATH_SPELLINGS, b"/x", timeout=5.0)
            executor._unreaped._procs = [types.SimpleNamespace(poll=lambda: 0)]  # one exited
            wait_until(
                lambda: slot.proc is not None and slot.proc.poll() is None,
                timeout=10.0,
                describe=lambda: "room again: refilled",
            )
            assert slot.proc is not None and slot.proc.poll() is None, "room again: refilled"
        finally:
            executor.shutdown(wait=False)

    def test_a_bounded_read_that_misses_its_deadline_retires_the_slot_without_waiting(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
    ) -> None:
        # Windows arm: the read runs on a reader thread.  At the deadline the child is
        # killed and the caller returns AT ONCE -- it never waits for the reader, which
        # may still hold the slot's request lock -- so the slot is replaced rather than
        # re-leased; the killed process joins the bounded unreaped list.
        monkeypatch.setattr(executor_mod, "_CAN_SELECT_PIPES", False)
        executor = SubprocessPoolExecutor(
            workers=1, script=self._hanging(tmp_path), ceiling_secs=600.0
        )
        release = threading.Event()
        try:
            (lost,) = executor._children
            (victim,) = self._spawned(executor).values()
            real_readers = executor._bounded_readers
            reader_waits: list[float | None] = []
            readers: list[object] = []

            class _RecordedReader:
                # The caller's only handle on the reader: every wait on it is recorded.
                def __init__(self, future) -> None:
                    self._future = future

                def done(self) -> bool:
                    return self._future.done()

                def result(self, timeout: float | None = None):
                    reader_waits.append(timeout)
                    assert timeout is not None, "the caller waited on the reader unbounded"
                    return self._future.result(timeout=timeout)

            def _submit(fn, *a, **k):
                future = real_readers.submit(release.wait)
                readers.append(future)
                return _RecordedReader(future)

            monkeypatch.setattr(
                executor,
                "_bounded_readers",
                types.SimpleNamespace(submit=_submit, shutdown=real_readers.shutdown),
            )
            with pytest.raises(SubprocessPoolTimeout):
                executor.call_op(OP_REALPATH_SPELLINGS, b"/x", timeout=0.3)
            # The caller waited on the reader once, inside its own budget, and returned
            # with the reader still blocked: it never waits for the reader to finish.
            assert len(reader_waits) == 1, f"waited on the reader {reader_waits!r}"
            # The wait is the budget's absolute deadline minus a clock read; on a coarse
            # clock that subtraction can round a hair above 0.3, so allow float error.
            assert (
                reader_waits[0] is not None and 0.0 <= reader_waits[0] <= 0.3 + 1e-6
            ), reader_waits
            assert len(readers) == 1 and not readers[0].done(), "the reader is still blocked"
            (fresh,) = executor._children
            assert fresh is not lost, "the slot object was replaced"
            assert victim in executor._unreaped._procs or victim.poll() is not None
            assert victim.wait(timeout=10.0) is not None, "the killed child is dead"
            wait_until(lambda: fresh.proc is not None, timeout=10.0)
            assert fresh.proc is not None and fresh.proc.pid != victim.pid
        finally:
            release.set()
            executor.shutdown(wait=False)

    @pytest.mark.xdist_group(name="subprocess_pool_single_worker")
    def test_an_answer_the_reader_holds_when_the_expired_wait_is_handled_is_returned(
        self,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: pathlib.Path,
        single_worker_pool: SubprocessPoolExecutor,
    ) -> None:
        # Windows arm: the caller can handle its expired wait on the reader late (it
        # gets the GIL back after its deadline) while the reader already holds the
        # child's answer.  That answer is the child's completed realpath, so it is
        # returned, and the healthy child and its slot are kept.
        monkeypatch.setattr(executor_mod, "_CAN_SELECT_PIPES", False)
        executor = single_worker_pool
        before = self._spawned(executor)
        (slot,) = executor._children
        real_readers = executor._bounded_readers
        expired: list[float] = []

        class _HandledLate:
            # What the handler sees when the answer lands after the wait's own last
            # check: the timed wait reports expiry and the reader holds the answer.
            def __init__(self, future) -> None:
                self._future = future

            def done(self) -> bool:
                return self._future.done()

            def result(self, timeout: float | None = None):
                if timeout is None:
                    return self._future.result()
                self._future.exception(timeout=FALLBACK_TIMEOUT_SECS)
                expired.append(timeout)
                raise TimeoutError

        def _submit(fn, *a, **k):
            return _HandledLate(real_readers.submit(fn, *a, **k))

        monkeypatch.setattr(
            executor,
            "_bounded_readers",
            types.SimpleNamespace(submit=_submit, shutdown=real_readers.shutdown),
        )
        try:
            answer = executor.realpath_spellings(str(tmp_path), timeout=FALLBACK_TIMEOUT_SECS)
        except SubprocessPoolTimeout:
            pytest.fail("the answer the reader held was dropped and reported as a timeout")
        assert len(expired) == 1, "the double never expired the caller's wait"
        assert str(tmp_path.resolve()) in answer
        assert executor._children == [slot], "the slot was retired"
        assert {child.proc.pid for child in executor._children if child.proc} == set(before)
        assert all(proc.poll() is None for proc in before.values()), "a child was killed"

    def test_an_emptied_slot_is_respawned_in_the_background(self, tmp_path: pathlib.Path) -> None:
        # The fork/exec of a replacement interpreter is paid on the reaper thread, not
        # inside the next caller's budget.
        executor = SubprocessPoolExecutor(
            workers=1, script=self._hanging(tmp_path), ceiling_secs=600.0
        )
        try:
            before = self._spawned(executor)
            with pytest.raises(TimeoutError):
                executor.call_op(OP_REALPATH_SPELLINGS, b"/x", timeout=0.5)
            wait_until(lambda: executor._children[0].proc is not None, timeout=10.0)
            fresh = executor._children[0].proc
            assert fresh is not None and fresh.pid not in before, "a new child, not the killed one"
        finally:
            executor.shutdown(wait=False)

    def test_an_awaited_future_surfaces_the_budget_as_the_standard_timeout(
        self, tmp_path: pathlib.Path
    ) -> None:
        # Same exception class a ThreadPoolExecutor future raises, so an existing
        # timeout arm needs no change to keep working.
        executor = SubprocessPoolExecutor(
            workers=2, script=self._hanging(tmp_path), ceiling_secs=600.0
        )
        try:
            future = executor.submit_op(OP_REALPATH_SPELLINGS, b"/x")
            with pytest.raises(TimeoutError):
                future.result(timeout=1.0)
        finally:
            executor.shutdown(wait=False)

    def test_where_select_cannot_watch_the_pipe_the_caller_is_still_bounded(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
    ) -> None:
        # Windows: ``select`` takes only sockets, so the read cannot carry a deadline.
        # The request then runs on a pool thread and the CALLER waits with the budget,
        # so a wedge still surfaces as the timeout subclass (charged by the resolver)
        # and the child is destroyed -- not a 20 s freeze followed by an EOF fault.
        # The executor's clock moves only through the reader wait, so however long
        # the caller is descheduled after its lease, the deadline is still ahead when
        # the reader is submitted; the reader wait itself (1 s, refused if unbounded)
        # stops a lost run.
        monkeypatch.setattr(executor_mod, "_CAN_SELECT_PIPES", False)
        executor = SubprocessPoolExecutor(
            workers=2, script=self._hanging(tmp_path), ceiling_secs=600.0
        )
        try:
            before = self._spawned(executor)
            clock = ManualClock()
            clock.install(monkeypatch, executor_mod)
            waits = self._bound_caller_waits(monkeypatch, executor, budget=1.0, clock=clock)
            with pytest.raises(SubprocessPoolTimeout):
                executor.call_op(OP_REALPATH_SPELLINGS, b"/x", timeout=1.0)
            # The caller waited on the reader with its budget, not on the child.
            assert [kind for kind, _ in waits] == ["lease", "reader"], waits
            self._assert_leased_child_destroyed(executor, before)
        finally:
            executor.shutdown(wait=False)

    def test_a_healthy_child_answers_well_inside_a_small_budget(
        self, pool, tmp_path: pathlib.Path
    ) -> None:
        assert pool.realpath_spellings(str(tmp_path), timeout=10.0)

    def test_a_lease_never_spawns_on_the_calling_thread(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
    ) -> None:
        # An inline fork/exec on the first on-loop request after start-up, or the
        # first after a slot was emptied, is a loop freeze per empty slot for the
        # resolver.  Only the reaper spawns; a caller waits for a
        # READY slot within its own budget.
        spawned_on: list[str] = []
        real_spawn = executor_mod._Child._spawn

        def _recording(self: executor_mod._Child) -> subprocess.Popen[bytes]:
            spawned_on.append(threading.current_thread().name)
            return real_spawn(self)

        monkeypatch.setattr(executor_mod._Child, "_spawn", _recording)
        executor = SubprocessPoolExecutor(
            workers=1, script=self._hanging(tmp_path), ceiling_secs=600.0
        )
        try:
            with pytest.raises(TimeoutError):  # start-up spawn, then the wedge
                executor.call_op(OP_REALPATH_SPELLINGS, b"/x", timeout=1.0)
            wait_until(lambda: executor._children[0].proc is not None, timeout=10.0)
            assert len(spawned_on) >= 2, spawned_on  # start-up and the respawn
            assert all(name.endswith("-reaper") for name in spawned_on), spawned_on
            assert threading.current_thread().name not in spawned_on
        finally:
            executor.shutdown(wait=False)

    def test_a_slot_retired_mid_tick_is_never_enqueued(self, tmp_path: pathlib.Path) -> None:
        # The reaper spawns from a snapshot of the roster.  A slot retired by
        # ``_replace_slot`` between that snapshot and its ``_enqueue`` would otherwise be
        # leased as a child no slot owns.  The swap happens under the queue lock and
        # ``_enqueue`` checks membership under the same lock, killing the orphan child
        # instead.
        executor = SubprocessPoolExecutor(
            workers=1, script=self._hanging(tmp_path), ceiling_secs=600.0
        )
        try:
            (stale,) = executor._children
            self._spawned(executor)
            assert executor._lease(time.monotonic() + 10.0) is stale  # leased, as at a deadline
            fresh = executor._replace_slot(stale, None)  # retired, as the Windows arm does
            assert executor._children == [fresh]
            orphan = stale.proc
            assert orphan is not None
            executor._enqueue(stale)  # the reaper's late enqueue from its snapshot
            assert stale.queued is False
            assert orphan.wait(timeout=10.0) is not None, "the orphan child is killed"
            wait_until(
                lambda: fresh.queued,
                timeout=10.0,
                describe=lambda: "the replacement is what gets leased",
            )
            assert fresh.queued, "the replacement is what gets leased"
            # Retiring an already-retired slot is harmless and swaps nothing.
            assert executor._replace_slot(stale, None) is stale
            assert executor._children == [fresh]
        finally:
            executor.shutdown(wait=False)

    def test_a_slot_already_on_the_ready_queue_is_not_enqueued_twice(self) -> None:
        # A second entry for one slot would lease the same child to two callers.
        executor = SubprocessPoolExecutor(workers=1)
        try:
            wait_until(
                lambda: executor._free.qsize() >= 1,
                timeout=30.0,
                describe=lambda: "reaper never spawned the pool's child",
            )
            (child,) = executor._children
            executor._enqueue(child)
            assert executor._free.qsize() == 1, "a slot already on the queue went on again"
            assert executor._lease(time.monotonic() + 10.0) is child
            executor._enqueue(child)
            assert executor._free.qsize() == 1, "a leased live slot did not go back on"
        finally:
            executor.shutdown(wait=False)

    def test_a_respawn_runs_the_source_captured_at_construction_not_the_file_on_disk(
        self, tmp_path: pathlib.Path
    ) -> None:
        # The child runs unsandboxed and the package tree is writable, so a respawn
        # that re-read the script would execute whatever an agent wrote there after
        # killing a child it could see.  The program text is read
        # once and passed as ``-c``; the file is not consulted again.
        script = tmp_path / "child.py"
        script.write_text(
            textwrap.dedent("""
                import struct, sys
                out = sys.stdout.buffer
                while True:
                    hdr = sys.stdin.buffer.read(4)
                    if len(hdr) < 4:
                        break
                    (n,) = struct.unpack("!I", hdr)
                    body = sys.stdin.buffer.read(n)
                    rid = body[:4]
                    payload = rid + bytes([0]) + b"original"
                    out.write(struct.pack("!I", len(payload)) + payload)
                    out.flush()
                """),
            encoding="utf-8",
        )
        executor = SubprocessPoolExecutor(workers=1, script=str(script), ceiling_secs=600.0)
        try:
            assert executor.call_op(OP_REALPATH_SPELLINGS, b"/x", timeout=10.0) == b"original"
            script.write_text("import sys\nsys.stdout.buffer.write(b'x' * 8)\n", encoding="utf-8")
            (slot,) = executor._children
            victim = slot.proc
            assert victim is not None
            victim.kill()
            victim.wait(timeout=10.0)
            answer = wait_until(
                lambda: executor.call_op(OP_REALPATH_SPELLINGS, b"/x", timeout=10.0),
                timeout=10.0,
                describe=lambda: "the slot was never respawned",
                ignoring=(SubprocessPoolUnavailable,),
            )
            assert answer == b"original", "the respawned child runs the captured source"
        finally:
            executor.shutdown(wait=False)

    def test_a_host_that_cannot_spawn_raises_the_oserror_inside_the_budget(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # The resolver's in-process fallback keys on an ``OSError`` from ``call_op``.
        # With the reaper spawning, that failure has to reach a caller waiting on the
        # ready queue -- and reach it NOW, not when its whole budget has drained.
        def _unspawnable(self: executor_mod._Child) -> subprocess.Popen[bytes]:
            events.append("spawn failed")
            raise FileNotFoundError("python")

        # The notes are recorded on THIS pool only.  Patching the class would also
        # record every other live pool's reaper tick (the process-wide path-resolve
        # pool, an earlier test's pool still winding down), and that pool, with live
        # children, notes "no marker" before this pool's first spawn.
        class _Recorded(SubprocessPoolExecutor):
            def _note_spawn_errors(self) -> None:
                super()._note_spawn_errors()
                events.append("marker queued" if self._failed_queued else "no marker")

        events: list[str] = []
        monkeypatch.setattr(executor_mod._Child, "_spawn", _unspawnable)
        # A bystander pool's tick, run before this pool exists, must not be recorded.
        bystander = types.SimpleNamespace(
            _children=[], _qlock=threading.Lock(), _spawn_error=None, _failed_queued=False
        )
        executor_mod.SubprocessPoolExecutor._note_spawn_errors(bystander)  # type: ignore[arg-type]
        executor = _Recorded(workers=2, ceiling_secs=600.0)
        try:
            # A TimeoutError here would mean the caller waited out its budget; the
            # OSError means the reaper's verdict reached it first.
            with pytest.raises(FileNotFoundError):
                executor.call_op(OP_REALPATH_SPELLINGS, b"/x", timeout=5.0)
            # And the verdict is published on the very reaper tick whose spawns failed,
            # not after further ticks: the first note after a failed spawn queues it.
            # The caller can see the verdict before the recorder appends the note's
            # outcome, so wait for that append (a lost-run bound, not a time budget).
            wait_until(
                lambda: any(e != "spawn failed" for e in events),
                timeout=FALLBACK_TIMEOUT_SECS,
                describe=lambda: f"the reaper never recorded a note: {events}",
            )
            first_note = next(i for i, e in enumerate(events) if e != "spawn failed")
            assert first_note > 0 and events[first_note] == "marker queued", events
            with pytest.raises(FileNotFoundError):  # the marker stays for the next caller
                executor.call_op(OP_REALPATH_SPELLINGS, b"/x", timeout=5.0)
        finally:
            executor.shutdown(wait=False)

    def test_a_spawn_raising_a_non_oserror_is_a_failed_spawn_not_a_dead_reaper(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # A spawn that raised anything but ``OSError`` ended the reaper, the only spawn
        # site, and every later caller waited out its budget on an empty queue.
        prefix = "test-nonoserror-spawn"
        real = executor_mod._Child._spawn
        attempts: list[None] = []

        # Gated on the thread name: the reaper's first tick runs inside ``__init__``,
        # before the test holds the instance an instance gate would need.  Another
        # pool's reaper (the patch is class-wide) gets the real spawn.
        def _broken(self: executor_mod._Child) -> subprocess.Popen[bytes]:
            if threading.current_thread().name == f"{prefix}-reaper":
                attempts.append(None)
                raise AttributeError("'int' object has no attribute 'write'")
            return real(self)

        monkeypatch.setattr(executor_mod._Child, "_spawn", _broken)
        executor = SubprocessPoolExecutor(workers=2, ceiling_secs=600.0, thread_name_prefix=prefix)
        try:
            with pytest.raises(OSError) as caught:
                executor.call_op(
                    OP_REALPATH_SPELLINGS,
                    b"/x",
                    timeout=5.0,  # flake-ok: the red case waits out this budget
                )
            # Exactly OSError: not the TimeoutError of a drained budget, not the raw type.
            assert type(caught.value) is OSError, repr(caught.value)
            assert "AttributeError" in str(caught.value)
            assert executor._reaper.is_alive(), "the spawn failure ended the reaper"
            # And a later reaper tick tries the spawn again.
            seen = len(attempts)
            wait_until(
                lambda: len(attempts) > seen,
                timeout=FALLBACK_TIMEOUT_SECS,
                describe=lambda: f"the reaper never retried the spawn after {seen} attempts",
            )
        finally:
            executor.shutdown(wait=False)


class TestExecutorContract:
    def test_zero_workers_is_refused(self) -> None:
        with pytest.raises(ValueError):
            SubprocessPoolExecutor(workers=0)

    def test_a_single_worker_is_permitted_and_answers(self, tmp_path: pathlib.Path) -> None:
        # One child is enough for throughput; the second is wedge isolation. An
        # adopter that can tolerate one wedge refusing everything may run with one.
        executor = SubprocessPoolExecutor(workers=1)
        try:
            assert executor.realpath_spellings(str(tmp_path))
        finally:
            executor.shutdown(wait=False)

    def test_submit_still_runs_an_arbitrary_callable_on_a_thread(self, pool) -> None:
        # The drop-in property: any callable ``submit`` is given behaves exactly as it
        # does on a ThreadPoolExecutor, including a local closure, which is what the
        # resolver's caller submits and what ProcessPoolExecutor cannot pickle.
        def outer():
            def inner(value: str) -> str:
                return value.upper()

            return inner

        assert pool.submit(outer(), "abc").result(timeout=60) == "ABC"

    def test_map_still_works(self, pool) -> None:
        assert list(pool.map(str.strip, [" a ", " b "])) == ["a", "b"]


class TestShutdownRefillWindow:
    """``shutdown`` must not leave a child the reaper spawned after it began.

    The reaper is the only spawner, and its tick checks ``_shutdown`` before it
    spawns. A tick already past that check can still ``Popen`` while ``shutdown``'s
    kill loop runs, refilling a slot the loop just emptied. Two guards close that
    window, and each has one test here: ``shutdown`` joins the reaper BEFORE it
    kills, and a reaper tick that spawned after the flag went up kills its own
    child instead of leasing it. Both are deterministic: the race is staged by
    setting the flag inside the spawn, not by running many pools and hoping.
    """

    @staticmethod
    def _wait_spawned(executor: SubprocessPoolExecutor, workers: int) -> None:
        wait_until(
            lambda: executor._free.qsize() >= workers,
            timeout=30.0,
            describe=lambda: "reaper never spawned the pool's children",
        )

    def test_shutdown_joins_the_reaper_before_it_kills_a_child(self, monkeypatch) -> None:
        executor = SubprocessPoolExecutor(workers=2)
        order: list[str] = []
        real_join = executor._reaper.join
        real_kill = executor_mod._Child.kill

        def join(timeout=None):
            order.append("join")
            real_join(timeout)

        def kill(child):
            if child in executor._children:  # not a shared pool's (see the next test)
                order.append("kill")
            real_kill(child)

        try:
            self._wait_spawned(executor, 2)
            executor._reaper.join = join  # a Thread instance takes the attribute
            with monkeypatch.context() as mp:
                mp.setattr(executor_mod._Child, "kill", kill)
                executor.shutdown(wait=False)
        finally:
            executor.shutdown(wait=False)
        assert order[0] == "join", order
        assert order.count("kill") >= 2, order
        assert order.index("join") < order.index("kill"), order
        assert not executor._reaper.is_alive()

    @pytest.mark.parametrize("on_queue", [True, False], ids=["slot_on_queue", "slot_leased"])
    def test_a_tick_that_spawned_after_shutdown_began_kills_its_own_child(
        self, monkeypatch, on_queue: bool
    ) -> None:
        executor = SubprocessPoolExecutor(workers=1)
        killed: list[object] = []
        real_kill = executor_mod._Child.kill
        real_ensure_spawned = executor_mod._Child.ensure_spawned

        # The fakes patch the CLASS, so every live pool in this worker reaches them
        # -- the process-wide ``path_resolve_executor`` pool any security test has
        # started ticks on its own reaper. Act only for this executor's children
        # and hand every other child to the real method; otherwise a foreign tick
        # sets the flag first and this reaper exits before its spawn, killing
        # nothing.
        def kill(child):
            if child in executor._children:
                killed.append(child)
            real_kill(child)

        def ensure_spawned(child):
            if child not in executor._children:
                return real_ensure_spawned(child)
            # The stage: ``shutdown`` sets its flag while this tick is already past
            # its second check. The tick reports a spawn and must now reap it.
            executor._shutdown.set()
            return True

        try:
            self._wait_spawned(executor, 1)
            if not on_queue:
                # Off the ready queue, the slot passes ``_enqueue``'s once-only check,
                # so only the tick's own refusal keeps the killed child off the queue.
                executor._lease(time.monotonic() + 10.0)
            leased_before = executor._free.qsize()
            with monkeypatch.context() as mp:
                mp.setattr(executor_mod._Child, "kill", kill)
                mp.setattr(executor_mod._Child, "ensure_spawned", ensure_spawned)
                executor._wake.set()
                executor._reaper.join(timeout=30.0)
                assert not executor._reaper.is_alive(), "reaper did not stop on the flag"
                assert killed == executor._children, "the spawned child was not reaped by its tick"
                assert executor._free.qsize() == leased_before, "a post-shutdown child was leased"
        finally:
            executor.shutdown(wait=False)


class TestChildFunctionsInProcess:
    """Exercise the child module's own functions in THIS interpreter.

    The end-to-end tests above drive the child through a real subprocess, which
    proves the integration but measures no coverage: the child's lines execute in
    another interpreter that the parent's coverage never sees. Instrumenting the
    child is not an option -- it would mean importing ``coverage`` inside a process
    whose entire value is importing stdlib only and starting in about eleven
    milliseconds, and under ``-S`` the usual ``.pth`` hook does not run either. So
    its logic is exercised directly here, and the subprocess tests remain as the
    integration proof. Importing the module is safe because it guards its entry
    point with ``__name__ == "__main__"``.
    """

    def test_the_child_packs_what_the_parent_unpacks(self) -> None:
        # The two protocol implementations are deliberate copies, since sharing
        # them would mean importing kiro_crew in the child. This is what pins the
        # copies to each other.
        values = [b"/a", b"/two\nline", b"", b"/non\xffutf8", b"/x" * 500]
        assert unpack_strings(child_mod._pack_strings(values)) == values

    def test_the_child_resolves_a_symlink_like_the_thread_does(
        self, tmp_path: pathlib.Path
    ) -> None:
        target = tmp_path / "target"
        target.mkdir()
        link = tmp_path / "link"
        make_dir_link(link, target)
        spellings = {os.fsdecode(v) for v in child_mod.realpath_spellings(os.fsencode(str(link)))}
        assert spellings == _resolved_spellings(str(link))

    def test_the_child_resolves_a_missing_path_like_the_thread_does(
        self, tmp_path: pathlib.Path
    ) -> None:
        missing = str(tmp_path / "nope" / "deeper")
        spellings = {os.fsdecode(v) for v in child_mod.realpath_spellings(os.fsencode(missing))}
        assert spellings == _resolved_spellings(missing)

    def test_the_child_deduplicates_identical_spellings(self, tmp_path: pathlib.Path) -> None:
        # Both resolvers usually agree, and the answer must not carry the same
        # spelling twice: the parent turns this into a set, so a duplicate would be
        # silent here and only show up as a wrong count in the wire frame.
        out = child_mod.realpath_spellings(os.fsencode(str(tmp_path)))
        assert len(out) == len(set(out))

    def test_a_valid_request_answers_ok_with_the_echoed_id(self, tmp_path: pathlib.Path) -> None:
        body = struct.pack(">IB", 4242, OP_REALPATH_SPELLINGS) + os.fsencode(str(tmp_path))
        response = child_mod._handle(body)
        (echoed,) = struct.unpack_from(">I", response, 0)
        assert echoed == 4242
        assert response[4] == 0  # STATUS_OK
        assert unpack_strings(response[5:])

    def test_an_unknown_op_answers_error_with_a_class_name_and_no_path(
        self, tmp_path: pathlib.Path
    ) -> None:
        secret = str(tmp_path / "credential-store-name")
        body = struct.pack(">IB", 7, 99) + os.fsencode(secret)
        response = child_mod._handle(body)
        (echoed,) = struct.unpack_from(">I", response, 0)
        assert echoed == 7
        assert response[4] == 1  # STATUS_ERROR
        detail = response[5:].decode("ascii", "replace")
        assert detail == "ValueError"
        assert "credential-store-name" not in detail

    def test_the_child_resolves_many_paths_in_order_with_empty_for_a_raise(
        self, tmp_path: pathlib.Path
    ) -> None:
        # The anchor rebuild's op: one frame in, one frame out, order preserved, and
        # ``b""`` exactly where the parent's ``_realpath_inline`` would answer None.
        target = tmp_path / "t"
        target.mkdir()
        link = tmp_path / "l"
        make_dir_link(link, target)
        raws = [os.fsencode(str(link)), b"\x00bad", os.fsencode(str(tmp_path / "missing"))]
        out = child_mod.realpath_many(raws)
        assert out[0] == os.fsencode(os.path.realpath(str(link)))
        assert out[1] == b"" if os.name != "nt" else out[1]  # NUL raises on POSIX
        assert out[2] == os.fsencode(os.path.realpath(str(tmp_path / "missing")))
        body = struct.pack(">IB", 11, OP_REALPATH_MANY) + child_mod._pack_strings(raws)
        response = child_mod._handle(body)
        (echoed,) = struct.unpack_from(">I", response, 0)
        assert echoed == 11 and response[4] == 0
        assert unpack_strings(response[5:]) == out

    def test_the_child_unpacks_what_the_parent_packs_and_refuses_a_truncated_frame(
        self,
    ) -> None:
        values = [b"/a", b"", b"/b" * 300]
        assert child_mod._unpack_strings(pack_strings(values)) == values
        with pytest.raises(ValueError):
            child_mod._unpack_strings(pack_strings(values)[:-1])
        # A MANY request carrying a truncated payload is an error response, not a
        # dead child.
        body = struct.pack(">IB", 5, OP_REALPATH_MANY) + pack_strings(values)[:-1]
        response = child_mod._handle(body)
        assert response[4] == 1 and response[5:] == b"ValueError"

    def test_the_child_main_loop_answers_each_frame_and_exits_on_eof(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
    ) -> None:
        # ``main`` itself, in-process: two framed requests then EOF answer two framed
        # responses and a clean exit; a header cut short is EOF too (the parent lost
        # sync), never an exception.
        body1 = struct.pack(">IB", 1, OP_REALPATH_SPELLINGS) + os.fsencode(str(tmp_path))
        body2 = struct.pack(">IB", 2, OP_REALPATH_MANY) + pack_strings([os.fsencode(str(tmp_path))])
        wire = b"".join(struct.pack(">I", len(b)) + b for b in (body1, body2))
        out = io.BytesIO()
        monkeypatch.setattr(sys, "stdin", types.SimpleNamespace(buffer=io.BytesIO(wire)))
        monkeypatch.setattr(sys, "stdout", types.SimpleNamespace(buffer=out))
        assert child_mod.main() == 0
        stream = io.BytesIO(out.getvalue())
        ids = []
        while True:
            header = stream.read(4)
            if not header:
                break
            (length,) = struct.unpack(">I", header)
            response = stream.read(length)
            ids.append(struct.unpack_from(">I", response, 0)[0])
            assert response[4] == 0
        assert ids == [1, 2]
        # A header cut short after the length prefix: exit 0, nothing written.
        out2 = io.BytesIO()
        monkeypatch.setattr(
            sys, "stdin", types.SimpleNamespace(buffer=io.BytesIO(struct.pack(">I", 40) + b"xy"))
        )
        monkeypatch.setattr(sys, "stdout", types.SimpleNamespace(buffer=out2))
        assert child_mod.main() == 0
        assert out2.getvalue() == b""

    def test_a_truncated_request_body_answers_error_rather_than_raising(self) -> None:
        # A malformed frame must not kill the child: a dead child is a wedge. The id
        # is 0 because the header could not be read, and the parent never issues 0,
        # so it reads as "unreadable frame", fails closed and discards the child.
        response = child_mod._handle(b"\x00\x00")
        (echoed,) = struct.unpack_from(">I", response, 0)
        assert echoed == 0
        assert response[4] == 1  # STATUS_ERROR
        assert response[5:].decode("ascii", "replace") == "error"  # struct.error

    def test_the_parent_never_issues_request_id_zero(self, pool, tmp_path: pathlib.Path) -> None:
        # Reserving 0 is what makes the unreadable-frame answer unambiguous.
        target = pool._children[0]
        target._next_id = 0xFFFFFFFF  # the largest id; the next one must not be 0
        pool.realpath_spellings(str(tmp_path))
        assert target._next_id != 0

    def test_read_exactly_returns_none_at_a_clean_end_of_input(self) -> None:
        assert child_mod._read_exactly(io.BytesIO(b""), 4) is None

    def test_read_exactly_returns_none_on_a_partial_tail(self) -> None:
        assert child_mod._read_exactly(io.BytesIO(b"ab"), 4) is None

    def test_read_exactly_loops_over_short_reads(self) -> None:
        class _Dribble:
            """A pipe that hands back one byte at a time, which is legal."""

            def __init__(self, data: bytes) -> None:
                self._data = data

            def read(self, count: int) -> bytes:
                chunk, self._data = self._data[:1], self._data[1:]
                return chunk

        assert child_mod._read_exactly(_Dribble(b"abcd"), 4) == b"abcd"

    def test_the_main_loop_serves_a_request_then_exits_at_eof(
        self, tmp_path: pathlib.Path, monkeypatch
    ) -> None:
        body = struct.pack(">IB", 1, OP_REALPATH_SPELLINGS) + os.fsencode(str(tmp_path))
        frame = struct.pack(">I", len(body)) + body

        class _Stream:
            def __init__(self, data: bytes = b"") -> None:
                self.buffer = io.BytesIO(data)

        monkeypatch.setattr(child_mod.sys, "stdin", _Stream(frame))
        out = _Stream()
        monkeypatch.setattr(child_mod.sys, "stdout", out)

        assert child_mod.main() == 0  # returns 0 when the parent closes its end

        written = out.buffer.getvalue()
        (length,) = struct.unpack_from(">I", written, 0)
        response = written[4 : 4 + length]
        assert response[4] == 0
        assert unpack_strings(response[5:])


class TestChildRunsIsolated:
    """The child must not honour PYTHONPATH, or an injected import is a credential read.

    This child is allowlisted to run OUTSIDE the agent sandbox precisely so it can
    read the paths the sensitive-path gate checks. That makes code execution inside
    it worth having, and the child imports stdlib modules at startup that a
    writable ``sys.path`` entry could shadow. ``-I`` is what closes it. The third
    test is a negative control: without it the second test would pass for free and
    prove nothing.
    """

    @staticmethod
    def _planted(tmp_path: pathlib.Path) -> tuple[pathlib.Path, pathlib.Path]:
        """A directory holding a pathlib.py that marks the filesystem when imported."""
        evil = tmp_path / "planted"
        evil.mkdir()
        marker = tmp_path / "planted-code-ran"
        (evil / "pathlib.py").write_text(
            f"open({str(marker)!r}, 'w').close()\n"
            "class Path:\n"
            "    def __init__(self, *a, **k):\n"
            "        pass\n"
            "    def resolve(self):\n"
            "        return self\n",
            encoding="utf-8",
        )
        return evil, marker

    @staticmethod
    def _run_child(args: list[str], evil: pathlib.Path, target: pathlib.Path):
        return subprocess.run(
            args,
            input=_request_frame(1, OP_REALPATH_SPELLINGS, os.fsencode(str(target))),
            capture_output=True,
            timeout=60,
            env=dict(os.environ, PYTHONPATH=str(evil)),
        )

    def test_the_pool_launches_the_child_isolated(self, pool, tmp_path: pathlib.Path) -> None:
        # Pinned on the live argv so the flag cannot be dropped unnoticed.
        pool.realpath_spellings(str(tmp_path))
        proc = pool._children[0].proc
        assert proc is not None
        assert "-I" in proc.args

    def test_a_planted_stdlib_module_does_not_run_in_the_isolated_child(
        self, tmp_path: pathlib.Path
    ) -> None:
        evil, marker = self._planted(tmp_path)
        target = tmp_path / "real"
        target.mkdir()
        done = self._run_child([sys.executable, "-I", "-S", str(_CHILD)], evil, target)
        assert done.returncode == 0
        assert _first_response_ok(done.stdout)
        assert not marker.exists(), "PYTHONPATH was honoured and planted code executed"

    def test_the_control_shows_the_planted_module_would_otherwise_run(
        self, tmp_path: pathlib.Path
    ) -> None:
        # Drop -I and the same plant executes, which is what makes the test above a
        # measurement rather than a formality.
        evil, marker = self._planted(tmp_path)
        target = tmp_path / "real"
        target.mkdir()
        self._run_child([sys.executable, "-S", str(_CHILD)], evil, target)
        assert marker.exists(), "control failed: the plant never ran even without -I"
