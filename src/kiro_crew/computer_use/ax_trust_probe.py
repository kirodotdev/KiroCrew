"""A fresh reading of the Accessibility grant, taken in a child process.

    python -m kiro_crew.computer_use.ax_trust_probe

Prints one token, ``granted`` or ``missing`` (``unknown`` when the read fails), and
exits 0. The send gate (:func:`kiro_crew.computer_use.macos_ffi_ax.accessibility_trusted`)
asks for it, through :func:`fresh_reading`, only when ``AXIsProcessTrusted()`` reads
false in the process that would send.

That false cannot be taken as the answer. HIServices keeps the first answer
``AXIsProcessTrusted()`` gives, false included, for the life of the process, and drops
it only when the ``com.apple.accessibility.api`` distributed notification arrives.
Such a notification reaches a process only through its main run loop, and the gateway
never runs one (its main thread runs asyncio). So a gateway that read the grant before
the person turned it on would read false until it restarts, while macOS honours its
requests. A new process reads the grant anew. A true reading is taken as it is: the
only way it goes stale is a revoke while the gateway runs, and macOS then refuses the
gateway's requests.

The child is spawned the way the permission probe child is: the same interpreter, with
``-P``, no sandbox, so macOS holds the same app responsible for it as for the process
that asks. It runs only ``AXIsProcessTrusted()``, which never prompts: as the child's
first trust check it shows nothing and lists the app in System Settings >
Accessibility, switched off. A ctypes fault there ends the child, not the gateway.

A child's ``granted`` is kept for the life of the process, as an in-process true is:
after a grant the child runs once, then never again. Any other answer is kept for
:data:`CHILD_ANSWER_TTL_SECS`, and one child runs at a time; callers that arrive
meanwhile wait on that one read, for at most :data:`_WAIT_SECS`. Every failure (a spawn
error, a child that outlives :data:`CHILD_TIMEOUT_SECS`, output that is not a token)
reads as granted, so the gate sends as it did before it existed, and is read again
once its answer ages out.
"""

from __future__ import annotations

import logging
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field

from kiro_crew import platform_compat

logger = logging.getLogger(__name__)

#: The module the child runs.
AX_TRUST_PROBE_MODULE = "kiro_crew.computer_use.ax_trust_probe"

TOKEN_GRANTED = "granted"
TOKEN_MISSING = "missing"
TOKEN_UNKNOWN = "unknown"

#: How long a child's ``missing``, or a read that failed, stands. A grant made while the
#: gateway runs counts within about this long of the next root element; without the
#: grant, at most one child runs per this long.
CHILD_ANSWER_TTL_SECS = 2.0

#: How long the child may take. The read itself takes well under a second.
CHILD_TIMEOUT_SECS = 3.0

#: How long a caller waits on a read another caller started; past it the caller reads
#: granted, as when the read fails.
_WAIT_SECS = CHILD_TIMEOUT_SECS + 1.0

#: The clock the answer's age is read on; a test installs its own here.
_monotonic = time.monotonic


@dataclass
class _ChildReading:
    """The last child's answer, when it was read, and the read in flight, if any.

    *for_life* is set when the child read ``granted``: that answer is never read again.
    """

    lock: threading.Lock = field(default_factory=threading.Lock)
    answer: "bool | None" = None
    read_at: float = 0.0
    for_life: bool = False
    in_flight: "threading.Event | None" = None


_reading = _ChildReading()


def reset() -> None:
    """Forget the last answer, a ``granted`` too: the next :func:`fresh_reading` asks a child."""
    with _reading.lock:
        _reading.answer = None
        _reading.read_at = 0.0
        _reading.for_life = False


def fresh_reading() -> bool:
    """Does a new process read the grant? ``True`` when it cannot tell. Never raises.

    Answers from the last child when it read ``granted``, or while its answer is under
    :data:`CHILD_ANSWER_TTL_SECS` old; otherwise runs one child, or waits on the one
    another caller started.
    """
    with _reading.lock:
        if _reading.for_life:
            return True
        if _reading.answer is not None and _monotonic() - _reading.read_at < CHILD_ANSWER_TTL_SECS:
            return _reading.answer
        other = _reading.in_flight
        mine = None
        if other is None:
            mine = _reading.in_flight = threading.Event()
    if mine is None:
        return _wait_on(other)
    return _read_and_publish(mine)


def _wait_on(started: "threading.Event | None") -> bool:
    """The answer of the read another caller started, or ``True`` past :data:`_WAIT_SECS`."""
    if started is None or not started.wait(_WAIT_SECS):
        return True
    with _reading.lock:
        return True if _reading.answer is None else _reading.answer


def _read_and_publish(done: threading.Event) -> bool:
    """Run the one child, keep its answer, and wake every caller waiting on it."""
    token = TOKEN_UNKNOWN
    try:
        token = _read_in_child()
    finally:
        with _reading.lock:
            _reading.answer, _reading.read_at = token != TOKEN_MISSING, _monotonic()
            _reading.for_life = token == TOKEN_GRANTED
            _reading.in_flight = None
        done.set()
    return token != TOKEN_MISSING


def _read_in_child() -> str:
    """Spawn the child and read its token: ``unknown`` for anything but the two answers."""
    try:
        argv = platform_compat.isolated_python_argv("-P", "-m", AX_TRUST_PROBE_MODULE)
        out = _spawn(argv)
    except Exception:
        logger.debug("accessibility child read failed; counting the grant held", exc_info=True)
        return TOKEN_UNKNOWN
    token = out.decode("utf-8", "replace").strip()
    if token in (TOKEN_GRANTED, TOKEN_MISSING):
        return token
    logger.debug("accessibility child answered %r; counting the grant held", token[:40])
    return TOKEN_UNKNOWN


def _spawn(argv: "list[str]") -> bytes:
    """Run the child to its end, within :data:`CHILD_TIMEOUT_SECS`, and return its stdout."""
    completed = subprocess.run(  # noqa: S603 - this interpreter and a fixed module name
        argv,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        timeout=CHILD_TIMEOUT_SECS,
        check=False,
    )
    return completed.stdout


def child_token() -> str:
    """This process's own ``AXIsProcessTrusted()`` as a token. Never raises."""
    try:
        from kiro_crew.computer_use import macos_ffi

        return TOKEN_GRANTED if macos_ffi.ax_is_process_trusted() else TOKEN_MISSING
    except Exception:
        return TOKEN_UNKNOWN


def main() -> int:
    """Print the token. Exits 0 whatever it reads."""
    print(child_token())
    return 0


if __name__ == "__main__":  # pragma: no cover - process entry point
    sys.exit(main())
