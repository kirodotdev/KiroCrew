"""An asyncio child watcher for macOS and BSD whose cost does not grow with the tracked children.

``asyncio.SafeChildWatcher`` calls ``os.waitpid`` for every tracked child on every SIGCHLD,
on the event loop. Each call releases the GIL, so with busy threads one exit can cost the
loop one wait for the GIL per tracked child. This watcher asks one kqueue which children
exited and calls ``os.waitpid`` for those alone, on its own worker thread.

``cli_gateway_boot._install_child_watcher`` installs it. CPython 3.14 removed the
child-watcher API, so nothing uses this class there.
"""

from __future__ import annotations

import asyncio
import functools
import logging
import os
import select
import threading
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from kiro_crew.enqueue_only_pool import EnqueueOnlyThreadPoolExecutor
from kiro_crew.platform_compat_offloop_spawn import sigchld_ignored, spawn_executor

logger = logging.getLogger(__name__)

#: Exits read per kqueue call. The fd stays readable while more are queued.
_MAX_EVENTS = 256
#: Wait before asking again about a child ``waitpid`` does not report yet. It doubles
#: up to the cap: an exiting child is normally reported within the first wait.
_RETRY_FIRST_SECS = 0.01
_RETRY_CAP_SECS = 1.0

# ``set_child_watcher`` accepts only a subclass of the class 3.14 removed.
_WATCHER_BASE: Any = getattr(asyncio, "AbstractChildWatcher", object)
# ``select``'s kqueue names exist only on macOS and BSD, and mypy checks for Linux.
_select: Any = select

#: The watcher last attached to a loop, until it is closed.
_attached: KqueueChildWatcher | None = None


def tracks(pid: int) -> bool:
    """Whether the attached watcher has a child under *pid*, which it alone should reap."""
    watcher = _attached
    return watcher is not None and pid in watcher._children


def _ask_waitpid(pid: int) -> int | None:
    """*pid*'s return code, or ``None`` while ``waitpid`` does not report its exit."""
    try:
        reaped, status = os.waitpid(pid, os.WNOHANG)
    except ChildProcessError:
        # Something else reaped it. SafeChildWatcher reports the same code.
        logger.warning("Child %d was already reaped; reporting returncode 255", pid)
        return 255
    return os.waitstatus_to_exitcode(status) if reaped else None


@dataclass(eq=False)
class _Child:
    """One registration. ``waitpid`` frees the pid, so a later child can have the same one."""

    pid: int
    callback: Callable[..., object]
    args: tuple[Any, ...]
    #: Set once ``waitpid`` gave it: it outlives a loop that closes before delivery.
    returncode: int | None = None


class KqueueChildWatcher(_WATCHER_BASE):  # type: ignore[misc]
    """Reap each tracked child when its own exit event arrives on one kqueue."""

    def __init__(self) -> None:
        if sigchld_ignored():  # SafeChildWatcher's own handler replaces the ignore
            raise RuntimeError("SIGCHLD is ignored, so the kernel discards exit codes")
        self._kqueue = _select.kqueue()
        # Its own worker, so slow spawns cannot hold up a reap. The first child starts it,
        # off the loop; until it runs, the spawn pool asks.
        self._pool: EnqueueOnlyThreadPoolExecutor | None = None
        self._worker_lock = threading.Lock()
        self._closed = False
        self._loop: asyncio.AbstractEventLoop | None = None
        self._children: dict[int, _Child] = {}
        #: Children no further kqueue event will come for, until their exit is delivered.
        self._exited: set[_Child] = set()

    def __enter__(self) -> KqueueChildWatcher:
        return self

    def __exit__(self, *_exc: object) -> None:
        """Do nothing: a child outlives the ``with`` block that spawned it."""

    def is_active(self) -> bool:
        return self._loop is not None and self._loop.is_running()

    def close(self) -> None:
        global _attached
        if _attached is self:
            _attached = None
        self.attach_loop(None)
        self._kqueue.close()
        self._closed = True  # before the pool is read: a start still running reads it after
        if self._pool is not None:
            self._pool.shutdown(wait=False)

    def attach_loop(self, loop: asyncio.AbstractEventLoop | None) -> None:
        global _attached
        if self._loop is not None:
            self._loop.remove_reader(self._kqueue.fileno())
        self._loop = loop
        if loop is None:
            return
        _attached = self
        # Exits queued while no loop was attached keep the fd readable.
        loop.add_reader(self._kqueue.fileno(), self._read_exits, loop)
        for child in self._exited:
            loop.call_soon(self._reap, loop, child)

    def add_child_handler(self, pid: int, callback: Callable[..., object], *args: Any) -> None:
        loop = self._loop
        if loop is None:
            raise RuntimeError("cannot add a child handler: no event loop is attached")
        if self._pool is None:
            spawn_executor().submit(self._start_worker)
        old = self._children.get(pid)
        # A pid comes back only after its child was reaped, by the worker or elsewhere. If the
        # worker may still be saving that status, _answered delivers it: do not wait here.
        if old is not None and (old.returncode is not None or old not in self._exited):
            self._exited.discard(old)
            old.callback(pid, 255 if old.returncode is None else old.returncode, *old.args)
        child = self._children[pid] = _Child(pid, callback, args)
        event = _select.kevent(
            pid,
            filter=_select.KQ_FILTER_PROC,
            flags=_select.KQ_EV_ADD | _select.KQ_EV_ONESHOT,
            fflags=_select.KQ_NOTE_EXIT,
        )
        try:
            self._kqueue.control([event], 0)
        except OSError as exc:
            # ProcessLookupError: the child is exiting or has exited, possibly before
            # waitpid reports it. No event will come for a pid that was not registered,
            # whatever the reason, so ask waitpid until it answers.
            if not isinstance(exc, ProcessLookupError):
                logger.warning("Could not watch child %d; polling it", pid, exc_info=True)
            self._exited.add(child)
            loop.call_soon_threadsafe(self._reap, loop, child)

    def remove_child_handler(self, pid: int) -> bool:
        child = self._children.pop(pid, None)
        if child is None:
            return False
        self._exited.discard(child)
        return True

    def _read_exits(self, loop: asyncio.AbstractEventLoop) -> None:
        for event in self._kqueue.control(None, _MAX_EVENTS, 0):
            # A late event of an earlier child with this pid only asks too early: waitpid
            # reports nothing while the present child runs, and is asked until it exits.
            child = self._children.get(event.ident)
            if child is not None:
                self._exited.add(child)
                self._reap(loop, child)

    def _start_worker(self) -> None:
        """Off the loop: it waits for threads to start. The next child retries a refusal."""
        with self._worker_lock:
            if self._pool is None and not self._closed:
                self._pool = EnqueueOnlyThreadPoolExecutor(1, "mc-child-reaper")
                if self._closed:
                    self._pool.shutdown(wait=False)

    def _ask(self, child: _Child) -> None:
        """Under a lock, so a child asked about twice is reaped once."""
        with self._worker_lock:
            # A pid used again is another child's: its status is not this one's to take.
            current = self._children.get(child.pid) is child
            if current and child.returncode is None and child in self._exited:
                child.returncode = _ask_waitpid(child.pid)

    def _reap(
        self, loop: asyncio.AbstractEventLoop, child: _Child, retry_secs: float = _RETRY_FIRST_SECS
    ) -> None:
        if child in self._exited and loop is self._loop:
            asked = loop.run_in_executor(self._pool or spawn_executor(), self._ask, child)
            asked.add_done_callback(functools.partial(self._answered, loop, child, retry_secs))

    def _answered(
        self, loop: asyncio.AbstractEventLoop, child: _Child, retry_secs: float, asked: Any
    ) -> None:
        asked.result()
        if child not in self._exited or loop is not self._loop:
            return  # delivered already, or the loop attached since asks for itself
        current = self._children.get(child.pid) is child
        if child.returncode is None and current:
            next_secs = min(retry_secs * 2, _RETRY_CAP_SECS)
            loop.call_later(retry_secs, self._reap, loop, child, next_secs)
            return
        self._exited.remove(child)
        if current:
            del self._children[child.pid]
        code = 255 if child.returncode is None else child.returncode
        child.callback(child.pid, code, *child.args)
