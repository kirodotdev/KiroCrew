"""Tell macOS that somebody waits for what a thread does in an app.

A read asks an app hundreds of questions and sleeps until each answer. macOS takes that for light
work, with a slow core or a low clock. In a *work interval* a thread says by when it wants to be
done, and macOS speeds up one that is late. ``AudioWorkIntervalCreate`` is the one public function
that makes one; it plays no sound. What is missing or refused changes nothing. A thread that starts
one without joining it, or ends while joined, ends the process. Each thread has one of its own, which
goes back to macOS with it. Numbers: the computer-use spec.
"""

from __future__ import annotations

import atexit
import math
import platform
import threading
import time
import weakref
from contextlib import contextmanager, suppress
from ctypes import CDLL, PyDLL, c_char_p, c_int, c_uint32, c_uint64, c_void_p
from functools import cache
from typing import Any, Iterator

from kiro_crew import platform_compat

AUDIO_TOOLBOX = "/System/Library/Frameworks/AudioToolbox.framework/AudioToolbox"
INTERVAL_SECS = 0.002  # macOS learns from one that ended, so work is many short ones
DEADLINE_SECS = 0.0005  # before its end, so that macOS sees each time that it is late
EXIT_WAIT_SECS = 2.5  # for one answer of an app
TICK = time.get_clock_info("monotonic").resolution  # seconds, of the clock that macOS counts in
NEW = (b"computer use", 32, None)  # its name, OS_CLOCK_MACH_ABSOLUTE_TIME, no attributes


class _Group(c_void_p):
    """An interval, as macOS gives it."""


def _new(lib: Any) -> _Group:
    """One that macOS has back once nothing here holds it. An end of the process takes them all."""
    group = lib.make(*NEW)
    if group:
        weakref.finalize(group, lib.os_release, group.value).atexit = False
    return group


class _Mine(threading.local):
    inside = False  # a block
    group: Any = None  # the thread's own interval, made at its first use, gone with the thread
    token: Any = None
    lib: Any = None  # while the thread is joined
    ends = math.inf  # the monotonic time from which a question begins the next one


_mine = _Mine()
_joined: "set[int]" = set()  # the threads that are, or are about to be
_lib: Any = None  # the functions, once all are there
_over = False  # the process ends


@cache
def warm() -> None:
    """Load what an interval needs, once and on a thread of its own: it takes 35 ms."""
    if platform_compat.IS_MACOS and platform.machine() == "arm64":
        with suppress(RuntimeError):  # no thread can begin once the process ends
            threading.Thread(target=_load, name="work-interval", daemon=True).start()


def _load() -> None:
    global _lib
    lib: Any = PyDLL(None)  # holds the interpreter's lock: to get it back can take 5 ms each time
    with suppress(OSError, AttributeError):  # a part that this Mac does not have
        lib.make = CDLL(AUDIO_TOOLBOX).AudioWorkIntervalCreate
        for call, gives, *takes in (
            (lib.make, _Group, c_char_p, c_uint32, c_void_p),
            (lib.os_release, None, c_void_p),
            (lib.os_workgroup_join, c_int, c_void_p, c_void_p),
            (lib.os_workgroup_leave, None, c_void_p, c_void_p),
            (lib.os_workgroup_interval_start, c_int, c_void_p, c_uint64, c_uint64, c_void_p),
            (lib.os_workgroup_interval_finish, c_int, c_void_p, c_void_p),
        ):
            call.restype, call.argtypes = gives, takes
        if _new(lib):  # the first one takes nearly all of the 35 ms
            _lib = lib


@contextmanager
def working(waited_for: bool = True) -> Iterator[None]:
    """The block is work that somebody waits for, or not: then no block inside it is either."""
    outermost, _mine.inside = not _mine.inside, True
    try:
        if outermost and waited_for:
            _mine.ends = 0.0
            beat(time.monotonic())
        yield
    finally:
        if outermost:
            pause()
            _mine.inside, _mine.ends = False, math.inf


def beat(now: float) -> None:
    """Before a question to an app, at *now*: begin the next one when the last is over."""
    if now < _mine.ends:
        return
    _joined.add(threading.get_ident())  # before _over is read: _at_exit waits, or is seen here
    lib, _mine.ends = None if _over else _lib, math.inf
    if lib and not _mine.lib:
        _mine.group, _mine.token = _mine.group or _new(lib), (c_uint64 * 8)()
        if _mine.group and not lib.os_workgroup_join(_mine.group, _mine.token):
            _mine.lib = lib
    if not (lib and _mine.lib):
        pause()
        return warm()
    start, _mine.ends = int(now / TICK), now + INTERVAL_SECS
    lib.os_workgroup_interval_finish(_mine.group, None)
    lib.os_workgroup_interval_start(_mine.group, start, int((now + DEADLINE_SECS) / TICK), None)


def pause() -> None:
    """Before a wait: none runs until the next question."""
    lib, _mine.lib = _mine.lib, None
    if lib:
        _mine.ends = 0.0
        lib.os_workgroup_interval_finish(_mine.group, None)
        lib.os_workgroup_leave(_mine.group, _mine.token)
    _joined.discard(threading.get_ident())


@atexit.register
def _at_exit() -> None:
    """None begins any more, and each thread leaves before its next question."""
    global _over
    _over, ends = True, time.monotonic() + EXIT_WAIT_SECS
    _joined.discard(threading.get_ident())  # an interrupt can leave it there, and it asks no more
    while _joined and time.monotonic() < ends:
        time.sleep(0.005)
