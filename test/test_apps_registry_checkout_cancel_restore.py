"""A cancel after a registry checkout is moved aside still puts it back.

``_git_clone_or_pull`` renames the user's checkout aside before a re-clone and
restores it in a ``finally`` when the clone fails. Moving the destination probes
off the event loop adds await points, and a cancel landing on one between the
move-aside and that ``try``, or on the ``finally``'s own probe, would strand the
checkout as an unlogged ``.stale-*`` sibling. These tests pin both windows.

Ported from kirodotdev/KiroCrew#40470 by lazarus-boop.
"""

from __future__ import annotations

import asyncio
import os
import sys
import threading
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from apps_registry_helpers import CommunicatedProc

import kiro_crew.apps.registry as registry
from kiro_crew.apps.registry_pipeline import checkout, recovery
from kiro_crew.testing.ids import UNALLOCATABLE_PID

_URL = "https://example.com/o/testapp.git"
_STALE_URL = "https://old.example.com/o/testapp.git"
_COMMIT = "a" * 40
_BLOCK_TIMEOUT = 10.0
_OWN_FILES = {
    os.path.realpath(checkout.__file__),
    os.path.realpath(recovery.__file__),
}


class _Recorder:
    """Records each ``Path.is_dir``/``Path.exists`` the code under test makes.

    A call counts only when its immediate caller is a checkout.py or recovery.py
    frame, so the fakes' own ``mkdir(exist_ok=True)`` and the test's asserts are
    never recorded. One call can be made to block (off the loop thread only) or to
    raise.
    """

    def __init__(self, loop_ident: int) -> None:
        self.loop_ident = loop_ident
        self.records: list[tuple[str, int, str, str]] = []
        self._lock = threading.Lock()
        self._seen: dict[str, int] = {}
        self._block_key: tuple[str, int] | None = None
        self._raise_key: tuple[str, int] | None = None
        self.release = threading.Event()
        self.entered: asyncio.Event | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self.timed_out = False

    def block(self, caller: str, nth: int = 1, *, then_raise: bool = False) -> None:
        self._block_key = (caller, nth)
        if then_raise:
            self._raise_key = (caller, nth)
        self._loop = asyncio.get_running_loop()
        self.entered = asyncio.Event()

    def fail(self, caller: str, nth: int = 1) -> None:
        self._raise_key = (caller, nth)

    def observe(self, path: Path, method: str, frame) -> None:
        if os.path.realpath(frame.f_code.co_filename) not in _OWN_FILES:
            return
        caller = frame.f_code.co_name
        ident = threading.get_ident()
        with self._lock:
            self.records.append((os.path.realpath(path), ident, caller, method))
            self._seen[caller] = self._seen.get(caller, 0) + 1
            key = (caller, self._seen[caller])
        if key == self._block_key and ident != self.loop_ident:
            assert self._loop is not None and self.entered is not None
            self._loop.call_soon_threadsafe(self.entered.set)
            if not self.release.wait(
                timeout=_BLOCK_TIMEOUT
            ):  # flake-ok: bounded worker-side wait the test releases
                self.timed_out = True
        if key == self._raise_key:
            raise PermissionError(13, "probe refused", str(path))

    def calls(self, caller: str) -> list[tuple[str, int, str, str]]:
        return [r for r in self.records if r[2] == caller]


@pytest.fixture
def recorder(monkeypatch):
    rec = _Recorder(threading.get_ident())
    real_is_dir, real_exists = Path.is_dir, Path.exists

    def is_dir(self, *args, **kwargs):
        rec.observe(self, "is_dir", sys._getframe(1))
        return real_is_dir(self, *args, **kwargs)

    def exists(self, *args, **kwargs):
        rec.observe(self, "exists", sys._getframe(1))
        return real_exists(self, *args, **kwargs)

    monkeypatch.setattr(Path, "is_dir", is_dir)
    monkeypatch.setattr(Path, "exists", exists)
    try:
        yield rec
    finally:
        rec.release.set()


class _Proc(CommunicatedProc):
    def __init__(self, returncode: int, output: bytes = b"") -> None:
        self.returncode = returncode
        self.pid = UNALLOCATABLE_PID
        self._output = output

    async def communicate(self, *_args, **_kwargs):
        return self._output, b""

    async def wait(self):
        return self.returncode


class _Git:
    """A fake git: ``clone``/``init`` make the tree, ``fetch`` and ``clone`` may fail."""

    def __init__(self, dest: Path, *, fail: str = "") -> None:
        self.dest = dest
        self.fail = fail
        self.spawned: list[list[str]] = []

    async def spawn(self, *argv, **_kwargs):
        argv = [str(a) for a in argv]
        self.spawned.append(argv)
        if "clone" in argv:
            self.dest.mkdir(parents=True, exist_ok=True)
            if self.fail == "clone":
                (self.dest / "partial.pack").write_text("half", encoding="utf-8")
                return _Proc(128, b"fatal: early EOF")
            (self.dest / ".git").mkdir(exist_ok=True)
            (self.dest / "fresh.txt").write_text("new clone", encoding="utf-8")
        elif "init" in argv:
            (self.dest / ".git").mkdir(parents=True, exist_ok=True)
        elif "fetch" in argv and self.fail == "fetch":
            return _Proc(128, b"fatal: unable to access")
        return _Proc(0)


def _install_git(monkeypatch, dest: Path, **kwargs) -> _Git:
    git = _Git(dest, **kwargs)
    monkeypatch.setattr(registry, "is_clone_host_trusted", lambda _url: True)
    monkeypatch.setattr(registry, "wrap_argv", lambda cmd, mode="", **_kw: (list(cmd), None))
    monkeypatch.setattr(registry, "cgroup_scope_argv", lambda cmd: cmd)
    monkeypatch.setattr(registry, "create_subprocess_limited", git.spawn)
    monkeypatch.setattr(registry, "_resolved_clone_commit", lambda _root: _COMMIT)
    return git


def _dest(tmp_path: Path) -> Path:
    root = tmp_path / "app-sources"
    root.mkdir()
    return root / "testapp"


def _existing_checkout(dest: Path) -> None:
    (dest / ".git").mkdir(parents=True)
    (dest / ".git" / "marker").write_text("old repo", encoding="utf-8")
    (dest / "my-local-work.txt").write_text("important", encoding="utf-8")


def _siblings(dest: Path, kind: str) -> list[Path]:
    return sorted(dest.parent.glob(f"{dest.name}.{kind}-*"))


def _origin(monkeypatch, url: str, branch: str = "main") -> None:
    monkeypatch.setattr(registry, "_clone_origin_url", AsyncMock(return_value=url))
    monkeypatch.setattr(registry, "_read_clone_branch", lambda _dest: branch)


async def _clone(dest: Path, *, commit: str = "") -> dict | None:
    return await registry._git_clone_or_pull(_URL, "main", dest, [], commit=commit)


async def _wait(awaitable, timeout: float = _BLOCK_TIMEOUT):
    return await asyncio.wait_for(awaitable, timeout)


class TestACancelRightAfterAMoveAsideRestores:
    """T4: no await runs between a move-aside and the ``try`` that restores it."""

    def _cancel_on_return(self, monkeypatch, *, await_in_window: bool = False):
        real = checkout._move_checkout_aside

        async def wrapper(dest, log_lines):
            aside = await real(dest, log_lines)
            if aside is not None:
                asyncio.current_task().cancel()
                if await_in_window:
                    await asyncio.sleep(0)
            return aside

        monkeypatch.setattr(registry, "_move_checkout_aside", wrapper)

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("origin", "branch", "commit"),
        [(_STALE_URL, "main", ""), (_URL, "other", ""), (_URL, "main", _COMMIT)],
        ids=["s4-origin-mismatch", "s5-branch-drift", "s6-pinned"],
    )
    async def test_the_checkout_is_back(self, tmp_path, monkeypatch, origin, branch, commit):
        dest = _dest(tmp_path)
        _existing_checkout(dest)
        _install_git(monkeypatch, dest)
        _origin(monkeypatch, origin, branch)
        self._cancel_on_return(monkeypatch)

        with pytest.raises(asyncio.CancelledError):
            await _wait(_clone(dest, commit=commit))

        assert (dest / ".git" / "marker").read_text(encoding="utf-8") == "old repo"
        assert (dest / "my-local-work.txt").read_text(encoding="utf-8") == "important"
        assert not _siblings(dest, "stale")

    @pytest.mark.asyncio
    async def test_an_await_in_the_window_would_strand_it(self, tmp_path, monkeypatch):
        """Self-check: the same cancel with one await before the ``try`` strands the tree."""
        dest = _dest(tmp_path)
        _existing_checkout(dest)
        _install_git(monkeypatch, dest)
        _origin(monkeypatch, _STALE_URL)
        self._cancel_on_return(monkeypatch, await_in_window=True)

        with pytest.raises(asyncio.CancelledError):
            await _wait(_clone(dest))

        assert not dest.exists()
        assert len(_siblings(dest, "stale")) == 1


class TestTheFinallyProbeHoldsACancel:
    """T5 and T6: the probe after a failed clone, under a cancel and an error."""

    def _failing_clone_after_move_aside(self, tmp_path, monkeypatch) -> Path:
        dest = _dest(tmp_path)
        _existing_checkout(dest)
        _install_git(monkeypatch, dest, fail="clone")
        _origin(monkeypatch, _STALE_URL)

        async def leave_in_place(_path):
            return None

        monkeypatch.setattr(registry, "_rmtree_force_settled", leave_in_place)
        return dest

    @pytest.mark.asyncio
    async def test_a_cancel_waits_for_the_restore(self, tmp_path, monkeypatch, recorder):
        dest = self._failing_clone_after_move_aside(tmp_path, monkeypatch)
        recorder.block("_exists_sync", 1)
        task = asyncio.create_task(_clone(dest))
        try:
            await _wait(recorder.entered.wait())
            task.cancel()
            await asyncio.sleep(0)
            task.cancel()
            await asyncio.sleep(0)
            assert not task.done()
        finally:
            recorder.release.set()

        with pytest.raises(asyncio.CancelledError):
            await _wait(task)

        assert (dest / "my-local-work.txt").read_text(encoding="utf-8") == "important"
        partials = _siblings(dest, "partial")
        assert len(partials) == 1 and (partials[0] / "partial.pack").exists()
        assert not _siblings(dest, "stale")

    @pytest.mark.asyncio
    async def test_a_cancel_of_every_task_still_restores(self, tmp_path, monkeypatch, recorder):
        """A teardown sweep cancels every task, so the probe's worker must not be one."""
        dest = self._failing_clone_after_move_aside(tmp_path, monkeypatch)
        recorder.block("_exists_sync", 1)
        task = asyncio.create_task(_clone(dest))
        me = asyncio.current_task()
        try:
            await _wait(recorder.entered.wait())
            for other in asyncio.all_tasks():
                if other is not me:
                    other.cancel()
            await asyncio.sleep(0)
        finally:
            recorder.release.set()

        with pytest.raises(asyncio.CancelledError):
            await _wait(task)

        assert (dest / "my-local-work.txt").read_text(encoding="utf-8") == "important"
        assert not _siblings(dest, "stale")

    @pytest.mark.asyncio
    async def test_a_probe_error_propagates(self, tmp_path, monkeypatch, recorder):
        dest = self._failing_clone_after_move_aside(tmp_path, monkeypatch)
        recorder.fail("_exists_sync", 1)

        with pytest.raises(PermissionError):
            await _wait(_clone(dest))

    @pytest.mark.asyncio
    async def test_a_probe_error_under_a_cancel_stays_a_cancel(
        self, tmp_path, monkeypatch, recorder
    ):
        dest = self._failing_clone_after_move_aside(tmp_path, monkeypatch)
        recorder.block("_exists_sync", 1, then_raise=True)
        task = asyncio.create_task(_clone(dest))
        try:
            await _wait(recorder.entered.wait())
            task.cancel()
        finally:
            recorder.release.set()

        with pytest.raises(asyncio.CancelledError) as caught:
            await _wait(task)
        assert isinstance(caught.value.__cause__, PermissionError)
