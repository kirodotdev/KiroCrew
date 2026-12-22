"""Lean ``/proc`` readers and the off-loop tree pass (row 4.84, Runtime Fabric only).

``runtime_process_tree`` calls into this module only with the switch on: the lean
Linux readers (one unbuffered bytes read, no ``Path`` per file), start-id reads moved
into the walk's executor call, and a snapshot of the recorded map. Off, main's readers
and main's ``guarded_tree_pass`` run, and this module is never loaded.
"""

from __future__ import annotations

import asyncio
import functools
import os as _kernel_os
import pathlib as _pathlib
from collections.abc import Callable, Mapping
from concurrent.futures import Executor
from types import FunctionType, ModuleType

from kiro_crew import platform_compat_identity as _identity
from kiro_crew import platform_compat_proctable as _proctable
from kiro_crew.acp import runtime_process_tree as _rpt
from kiro_crew.acp.runtime_process_tree import (
    ChildRecord,
    TreePass,
    TreeProbes,
    _read_task_children,
    _recorded_start,
)

# Lean Linux readers: the stock answers from ``os`` and one bytes read, no ``Path`` per file.

#: The process table the lean readers read; a test substitutes a fixture table.
_PROC_ROOT = "/proc"


def _proc_bytes(path: str) -> bytes:
    """One unbuffered bytes read of a ``/proc`` file."""
    with open(path, "rb", buffering=0) as proc_file:
        return proc_file.read()


def _lean_task_children(pid: int) -> list[int]:
    """``_direct_children`` on ``/proc``; a file that is not ASCII is read the stock way."""
    tasks = f"{_PROC_ROOT}/{pid}/task"

    def read(tid: str) -> str:
        raw = _proc_bytes(f"{tasks}/{tid}/children")
        if raw.isascii():
            return raw.decode("ascii")
        return _pathlib.Path(tasks, tid, "children").read_text()

    return _read_task_children(lambda: _kernel_os.listdir(tasks), read)


def _lean_basename(pid: int) -> bytes | None:
    """``_read_basename`` on Linux: a missing, unreadable or empty cmdline is None."""
    try:
        cmdline = _proc_bytes(f"{_PROC_ROOT}/{pid}/cmdline")
    except Exception:
        return None
    return cmdline.split(b"\x00", 1)[0].rsplit(b"/", 1)[-1] if cmdline else None


def _defined_as(home: ModuleType, name: str, value: object) -> bool:
    """Whether *value* is the function *home*'s own source defines as *name*.

    Read off the function itself, never off a copy kept from this module's import: that
    import is lazy, so whatever a binding holds at that moment may be a replacement.
    """
    return (
        isinstance(value, FunctionType)
        and value.__globals__ is vars(home)
        and value.__qualname__ == name
    )


def _stock_linux_start_id(start_id: object) -> bool:
    """Whether *start_id* is the stock reader, reading the real ``/proc`` on Linux."""
    return (
        _identity.sys.platform == "linux"
        and _proctable.IS_LINUX
        and _proctable.Path is _pathlib.Path
        and _defined_as(_identity, "get_process_start_id", start_id)
        and _defined_as(
            _identity, "get_process_start_identity", _identity.get_process_start_identity
        )
        and _defined_as(_proctable, "read_proc_stat", _identity.read_proc_stat)
    )


def _lean_start_id(pid: int) -> str | None:
    """``get_process_start_id`` on Linux: None unless the ppid and start ticks both parse."""
    if pid <= 0:
        return None
    try:
        tokens = _proctable._stat_tokens(_proc_bytes(f"{_PROC_ROOT}/{pid}/stat"))
    except OSError:
        return None
    start = _proctable._stat_token_int(tokens, 19)
    return None if start is None or _proctable._stat_token_int(tokens, 1) is None else str(start)


def capture_child_records_on(
    pids: list[int], start_id: Callable[[int], str | None]
) -> dict[int, ChildRecord]:
    """``_capture_child_records`` with the lean start id on the real Linux ``/proc``.

    *start_id* is the facade's ``platform_compat.get_process_start_id``, read by the
    caller so a facade rebinding reaches it there.
    """
    if _stock_linux_start_id(start_id):
        start_id = _lean_start_id
    return {p: (start_id(p), _rpt._read_basename(p)) for p in pids}


async def guarded_tree_pass_on(
    pid: int,
    recorded: Mapping[int, ChildRecord],
    *,
    probes: TreeProbes,
    executor: Executor,
    root_holds: Callable[[], bool],
    replace: bool,
    keep_unwalked: Callable[[int, ChildRecord], bool] | None = None,
    still_owner: Callable[[], bool] | None = None,
) -> TreePass:
    """:func:`~kiro_crew.acp.runtime_process_tree.guarded_tree_pass` with each start-id
    read inside its walk's executor call, and one snapshot of *recorded* (row 4.84).
    """
    loop = asyncio.get_running_loop()
    if not root_holds():
        return TreePass("refused")
    # One snapshot, on the loop before the first await: the executor calls and the
    # targets filter read it, never the caller's live mapping, which the loop may
    # change while a call runs (AcpClient updates its record in place).
    recorded_then = dict(recorded)

    def first_walk() -> "tuple[list[int], dict[int, str | None]]":
        # Add-only mode compares each recorded child's start id with what reads back
        # now; the reads ride the walk's own executor call, after the walk, so a pass
        # makes no per-child /proc read on the event loop.
        found = probes.walk(pid)
        if replace or not found:
            return found, {}
        return found, {p: probes.start_id(p) for p in found if p in recorded_then}

    descendants, read_back = await loop.run_in_executor(executor, first_walk)
    if not descendants:
        return TreePass("empty")
    if replace:
        targets = list(descendants)
    else:
        # A number the root's tree reused belongs to a new child, and a stale
        # record would make it fail every ownership check, so it is captured again.
        targets = [
            p
            for p in descendants
            if p not in recorded_then or _recorded_start(recorded_then[p]) != read_back[p]
        ]
        if not targets:
            return TreePass("unchanged")
    captured = await loop.run_in_executor(executor, probes.capture, targets)

    def second_walk_then_confirm() -> "tuple[dict[int, ChildRecord], dict[int, ChildRecord]]":
        # The confirm read comes after the second walk, in the same executor call:
        # a child is kept only when that walk still finds it AND its start id still
        # reads back as the one captured. A recorded child outside the walk is
        # vouched for here too (``keep_unwalked`` reads its start id), so no
        # per-child /proc read runs on the event loop.
        found = set(probes.walk(pid))
        confirmed_here = {
            p: rec
            for p, rec in captured.items()
            if p in found and rec[0] is not None and probes.start_id(p) == rec[0]
        }
        if not replace:
            return confirmed_here, {}
        vouch = keep_unwalked or (lambda _p, _r: False)
        return confirmed_here, {
            p: rec for p, rec in recorded_then.items() if p not in confirmed_here and vouch(p, rec)
        }

    confirmed, kept = await loop.run_in_executor(executor, second_walk_then_confirm)
    if replace:
        record = {**kept, **confirmed}
        gone = tuple(p for p in recorded if p not in record)
        if record == dict(recorded):
            return TreePass("unchanged")
        write = functools.partial(probes.write, record, parent_pid=pid, drop=gone)
    else:
        if not confirmed:
            return TreePass("unchanged")
        record = {**recorded, **confirmed}
        write = functools.partial(probes.write, confirmed, parent_pid=pid)
    if not root_holds():
        return TreePass("refused")
    if not await loop.run_in_executor(executor, write):
        return TreePass("write_failed", confirmed=confirmed, kept=kept)
    if still_owner is not None and not still_owner():
        return TreePass("superseded")
    return TreePass("written", record=record, confirmed=confirmed, kept=kept)
