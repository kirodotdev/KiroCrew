"""Off-host readings for ``resource_status(needs=[...])``: one read-only check per need.

``resource_status`` reports this host's memory, CPU and temp space. A dispatch
wave also depends on a work tree's disk, and a caller names the ones its work
needs. Each need runs ONE read-only check with a bound and answers ONE line.
The check uses no credential and does not leave this host.

Three answers, never blurred:

* a reading (free space);
* ``unreadable (<why>)`` when the check itself could not answer: it timed out
  or it raised. That is neither enough nor short;
* ``refused (<why>)`` when the need's argument failed validation, or the need
  is not one this module knows, in which case no measurement ran.

The arguments are a trust boundary: a model chose them, possibly from text it
read. Spelling is checked before starting, and a line prints only what this
module measured, a fixed phrase, or a validated argument.
"""

from __future__ import annotations

import logging
import os
import re
import threading
import time
from collections.abc import Callable, Sequence
from concurrent.futures import Future
from concurrent.futures import TimeoutError as FutureTimeout
from pathlib import Path

from kiro_crew.platform_compat import IS_WINDOWS

logger = logging.getLogger(__name__)

#: Bound for the disk check, in seconds: it has no timeout of its own and can
#: stall on a stale mount. Checks run side by side, so a call answers within
#: about this bound whatever it asks for.
DISK_CHECK_TIMEOUT_SECS = 10
#: Slack on top of the check bound before a still-running one reads as timed out.
_WALL_SLACK_SECS = 2

# A timed-out reply does not stop a check stuck in kernel I/O, so a pool caps
# how many stalled checks can pile up.
#: Disk checks that may run at once, per tool-server process.
POOL_SIZE = 16
_CHECK_SLOTS = {"disk": threading.BoundedSemaphore(POOL_SIZE)}

#: Longest unknown need name an answer line echoes back.
_ECHO_MAX = 20
_PLAIN_WORD_RE = re.compile(rf"[a-z][a-z0-9_-]{{0,{_ECHO_MAX - 1}}}")

KNOWN_NEEDS = "disk:<path>"

_DISK_REFUSAL = "not a directory under agent.subagent_cwd_allowed_roots"

#: Resolve only configured roots here; caller paths go through ``validate_cwd``.
_realpath = os.path.realpath


def _is_reparse_point(path: str) -> bool:
    """:func:`kiro_crew.pinned_fs.is_reparse_point`, behind this module's own seam."""
    from kiro_crew.pinned_fs import is_reparse_point

    return is_reparse_point(path)


class _Unreadable(Exception):
    """The check could not answer; the message is the fixed reason shown."""


def _echo(need: str) -> str:
    """The name of a need this module does not know, only when it is a plain word.

    Anything else is shown as ``?``: caller text can carry a secret, and a plain
    lower-case word of at most :data:`_ECHO_MAX` characters cannot be one.
    """
    kind = need.partition(":")[0]
    return repr(kind) if _PLAIN_WORD_RE.fullmatch(kind) else "?"


def _allowed_roots() -> list[str]:
    from kiro_crew.config.loader import KiroCrewConfig

    return list(KiroCrewConfig.load().agent.subagent_cwd_allowed_roots)


def _validate_cwd(cwd: str, allowed_roots: list[str]) -> tuple[str, str]:
    """``spawn_run``'s own cwd guard, behind this module's seam.

    Imported through its ``kiro_crew.subagent`` facade, which supplies the names
    ``agent_policy.validate_cwd`` reads; the owner module alone does not.
    """
    from kiro_crew.subagent import validate_cwd

    return validate_cwd(cwd, allowed_roots)


def _check_disk(raw: str) -> str:
    """Measure only directories accepted by spawn's cwd guard and the disk pre-check."""
    from kiro_crew.platform_compat import strip_extended_length_prefix
    from kiro_crew.resource_status import temp_headroom
    from kiro_crew.sandbox_plan import path_within

    refused = f"refused ({_DISK_REFUSAL})"
    try:
        allowed_roots = _allowed_roots()
        # Resolve only owner-configured roots before checking the caller's path
        # lexically. Keep both spellings for a configured root that is a link.
        expanded = [os.path.expanduser(root) for root in allowed_roots]
        roots = [
            os.path.normpath(strip_extended_length_prefix(root))
            for root in [*expanded, *(_realpath(root) for root in expanded)]
        ]
        normalized = os.path.normpath(strip_extended_length_prefix(raw))
        matching_roots = [root for root in roots if path_within(normalized, root)]
        if not matching_roots:
            return refused
        if IS_WINDOWS:
            # Screen from the shallowest matching root before descending.
            root_parts = min((Path(root).parts for root in matching_roots), key=len)
            current = Path(*root_parts)
            for part in Path(normalized).parts[len(root_parts) :]:
                current /= part
                if _is_reparse_point(str(current)):
                    return refused
            # shortcut: a name can change after the screen; use a pinned walk if
            # this probe must defend against concurrent filesystem writers.
        resolved, error = _validate_cwd(raw, allowed_roots)
    except Exception:
        return refused
    # The guard may resolve a link to a name that would split the output line.
    if error or not resolved.isprintable():
        return refused
    reading = temp_headroom(resolved)
    if reading is None:
        raise _Unreadable("cannot be measured")
    return f"{resolved}, {reading.text()}"


def _plan(need: str) -> tuple[str, str, Callable[[], str] | None, str]:
    """``(kind, label, check, refusal)`` for one need; *check* is None when refused.

    Spelling checks only: nothing here touches the filesystem or the network, so
    the caller's thread never waits on a need.
    """
    kind, _sep, arg = need.partition(":")
    if kind == "disk":
        if (
            arg[:2].replace("\\", "/") == "//"
            or not os.path.isabs(arg)
            or not arg.isprintable()
            or ".." in Path(arg).parts
        ):
            return (kind, "Disk", None, _DISK_REFUSAL)
        return (kind, "Disk", lambda: _check_disk(arg), "")
    return (kind, f"Need {_echo(need)}", None, f"not recognized; known: {KNOWN_NEEDS}")


def _guarded(check: Callable[[], str]) -> str:
    try:
        return check()
    except _Unreadable as exc:
        return f"unreadable ({exc})"
    except Exception as exc:
        # The type only: an exception's text can carry what a command printed.
        logger.debug("resource_status need check failed: %s", type(exc).__name__)
        return f"unreadable ({type(exc).__name__})"


def _finish_check(
    fut: Future[str], check: Callable[[], str], slots: threading.BoundedSemaphore
) -> None:
    try:
        answer = _guarded(check)
    finally:
        slots.release()
    fut.set_result(answer)


class NeedsRun:
    """The checks for one call's needs, started at once and read when settled.

    Starting returns at once, so the tool server's single dispatch worker is
    never held for a check: the handler hands a :class:`NeedsRun` to a deferred
    step that polls :meth:`settled`. A check still running at the deadline (the
    disk check's bound plus a little slack) reads as timed out.
    """

    HEADER = "Task needs (read from this host now; advisory, not a reservation):"

    def __init__(self, distinct: list[str]) -> None:
        self._plans = [_plan(n) for n in distinct]
        self._futures: dict[int, Future[str]] = {}
        for i, (kind, _label, check, _why) in enumerate(self._plans):
            if check is None:
                continue
            fut: Future[str] = Future()
            self._futures[i] = fut
            slots = _CHECK_SLOTS[kind]
            if not slots.acquire(blocking=False):
                fut.set_result("unreadable (too many earlier checks still running)")
                continue
            # A daemon thread, not an executor worker: an executor joins its
            # workers at exit, and a check stuck in the kernel (a stale mount
            # under ``realpath``) would then hold the server's shutdown.
            try:
                threading.Thread(
                    target=_finish_check,
                    args=(fut, check, slots),
                    name="resource-need",
                    daemon=True,
                ).start()
            except RuntimeError:
                slots.release()
                fut.set_result("unreadable (cannot start check thread)")
        self.deadline = time.monotonic() + DISK_CHECK_TIMEOUT_SECS + _WALL_SLACK_SECS

    def settled(self) -> bool:
        return time.monotonic() >= self.deadline or all(f.done() for f in self._futures.values())

    def wait(self) -> None:
        """Block until :meth:`settled`; for a caller with a thread of its own."""
        for fut in self._futures.values():
            try:
                fut.result(timeout=max(0.0, self.deadline - time.monotonic()))
            except FutureTimeout:
                pass

    def lines(self) -> list[str]:
        out = [self.HEADER]
        for i, (_kind, label, _check, why) in enumerate(self._plans):
            fut = self._futures.get(i)
            if fut is None:
                answer = f"refused ({why})"
            elif fut.done():
                answer = fut.result()
            else:
                answer = "unreadable (timed out)"
            out.append(f"  {label}: {answer}")
        return out


def start(needs: Sequence[str]) -> NeedsRun | None:
    """Start the checks for *needs*; ``None`` when no need is left after trimming,
    so a call without them prints exactly what it did before.
    """
    distinct = list(dict.fromkeys(n.strip() for n in needs if n.strip()))
    return NeedsRun(distinct) if distinct else None


def need_lines(needs: Sequence[str]) -> list[str]:
    """The ``Task needs`` block for *needs*, blocking until it settles; ``[]`` for none."""
    run = start(needs)
    if run is None:
        return []
    run.wait()
    return run.lines()
