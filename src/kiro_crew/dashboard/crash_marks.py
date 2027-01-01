"""Markers beside a gateway's crash dump that tell the next start how this one ended.

Kept out of :mod:`kiro_crew.dashboard.crash_dump_store`, which the MCP helpers load at
start: only the gateway's own exit and restore paths read or write these.
"""

from __future__ import annotations

import contextlib
import logging
import os
import threading
import time
from collections.abc import Callable
from pathlib import Path

from kiro_crew.dashboard import crash_dump_store
from kiro_crew.dashboard.crash_dump_store import (
    PLANNED_EXIT_SUFFIX,
    RESTORED_SUFFIX,
    USED_SUFFIX,
)
from kiro_crew.platform_compat import pid_exists

logger = logging.getLogger(__name__)


def may_exist(path: Path) -> bool:
    """Whether *path* cannot be ruled out: only a lookup that finds nothing says it is gone."""
    try:
        os.lstat(path)
    except (FileNotFoundError, NotADirectoryError):
        return False
    except OSError:
        pass
    return True


def _marked(dump_path: Path, suffix: str) -> bool:
    """Whether *dump_path* has the marker *suffix*; one that cannot be read counts."""
    return may_exist(dump_path.with_name(dump_path.name + suffix))


def record_marker(suffix: str, dump_path: Path | None = None) -> bool:
    """Create *suffix* beside *dump_path* or this process's dump; whether it did. Never raises."""
    dump = dump_path or (
        crash_dump_store._active_dump_file.path
        if crash_dump_store._active_dump_file is not None
        else None
    )
    if dump is None:
        return False
    marker = dump.with_name(dump.name + suffix)
    try:
        os.close(os.open(marker, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
    except OSError:  # already there, or a missing one: the next start acts on less
        logger.debug("could not record marker %s", marker, exc_info=True)
        return False
    return True


async def mark_planned_exit() -> None:
    """:func:`record_marker` of a planned exit, off the loop and bounded at 1 s."""
    await crash_dump_store._off_loop_bounded(record_marker, PLANNED_EXIT_SUFFIX)


def current_boot_id() -> str:
    """The name of this start's dump: what a run started here records as its boot."""
    dump = crash_dump_store._active_dump_file
    return dump.path.name if dump is not None else ""


#: The steps of a start's restore; :data:`RESTORED_SUFFIX` goes down once each ended.
_RESTORE_STEPS = frozenset({"chats", "sub-agents", "wakes"})
_restore_ended: set[str] = set()
_restore_lock = threading.Lock()


def restore_step_ended(step: str) -> None:
    """Note that *step* of this start's restore ended; the last one leaves the marker off-thread."""
    with _restore_lock:
        _restore_ended.add(step)
        if _restore_ended != _RESTORE_STEPS:
            return
    with contextlib.suppress(RuntimeError):  # no thread can start: the next start acts on none
        threading.Thread(target=record_marker, args=(RESTORED_SUFFIX,), daemon=True).start()


def unclean_exit_proven(
    dumps_dir: Path | None = None,
    *,
    now: float | None = None,
    is_pid_alive: Callable[[int], bool] = pid_exists,
) -> str:
    """The boot id of the gateway that ran last, when it crashed after its restore; else "".

    Only the newest dump not this process's own decides: no `.clean` or `.stopping` (an
    unreadable one counts), its owner confirmed dead, ``alarm-due=`` at most
    ``restart_resume._INTENT_MAX_AGE_SECS`` old, and :data:`RESTORED_SUFFIX` (a start that
    crashed before it may hold the last stop's records half acted on). Never raises.
    """
    try:
        from kiro_crew.dashboard.restart_resume import _INTENT_MAX_AGE_SECS

        current = time.time() if now is None else now
        own = (
            crash_dump_store._active_dump_file.path
            if crash_dump_store._active_dump_file is not None
            else None
        )
        for path in reversed([p for p in crash_dump_store._list_dumps(dumps_dir) if p != own]):
            if crash_dump_store._exited_cleanly(path) or _marked(path, PLANNED_EXIT_SUFFIX):
                return ""
            if crash_dump_store._owner_alive(path, is_pid_alive) is not False:
                return ""
            due = crash_dump_store._alarm_due(path)
            fresh = due is not None and current - due <= _INTENT_MAX_AGE_SECS
            later = crash_dump_store.later_boot_reached_healthy(
                path, dumps_dir
            ) and not crash_dump_store.dump_owner_reached_healthy(path, dumps_dir)
            restored = os.path.lexists(f"{path}{RESTORED_SUFFIX}")  # unreadable = absent
            return path.name if fresh and restored and not later else ""
    except Exception:
        logger.warning("Could not tell how the last gateway ended", exc_info=True)
    return ""


#: :func:`unclean_exit_proven` for this start, read once by :func:`crashed_boot_id`.
_boot_unclean_exit: str | None = None
_boot_unclean_exit_lock = threading.Lock()


def crashed_boot_id() -> str:
    """The crashed start whose runs this start continues, or "". BLOCKING on the first call.

    Read once per process, first by the watchdog setup before its dump sweep. One crash
    proves once: only the start that creates its :data:`USED_SUFFIX` marker takes it, so
    a marker already there or one that cannot be written answers "". Never raises.
    """
    global _boot_unclean_exit  # noqa: PLW0603
    with _boot_unclean_exit_lock:
        if _boot_unclean_exit is None:
            boot = unclean_exit_proven()
            used = bool(boot) and record_marker(
                USED_SUFFIX, crash_dump_store.get_dumps_dir() / boot
            )
            _boot_unclean_exit = boot if used else ""
        return _boot_unclean_exit
