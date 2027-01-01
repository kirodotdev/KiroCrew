"""Mask a large artifact body in a child process.

The credential pass over a body of many megabytes is pure Python and takes seconds
of CPU per megabyte-reading. Run in the gateway process it shares the GIL with the
event loop and every other thread, and some of its steps hold the GIL for a large
part of a second each, so the whole gateway stops answering while it runs. A child
process has its own GIL. The shape follows :mod:`kiro_crew.memory_reconcile_child`.

The body goes to the child through the pipe only: never a file, an argument, the
environment or a log line. This module is the spawn target, so it imports nothing
heavy at module level.
"""

from __future__ import annotations

import logging
import multiprocessing
import threading
import time
from typing import Any

logger = logging.getLogger(__name__)

#: How long the parent waits for one body. The largest body the store keeps masks in
#: well under a minute on an idle host; a wait this long is a stuck child.
CHILD_TIMEOUT_SECS = 600.0
_TERMINATE_GRACE_SECS = 5.0


class ChildMaskFailed(RuntimeError):
    """The child gave no masked text. The message never holds any of the body."""


class ChildMaskTimedOut(ChildMaskFailed):
    """The child ran out of time. The same scan is not started again in the gateway."""


def _version() -> str:
    from kiro_crew import __version__

    return __version__


def mask(text: str, token_param_prefixes: tuple[str, ...]) -> str:
    """The URL pass, then the credential pass: what ``_serialize`` runs on a body."""
    from kiro_crew.security.exfil import redact_exfiltration_urls
    from kiro_crew.security.redaction import redact_credentials

    out, _ = redact_exfiltration_urls(text, token_param_prefixes=token_param_prefixes)
    out, _ = redact_credentials(out, token_param_prefixes=token_param_prefixes)
    return out


def run_child(conn: Any) -> None:
    """Spawn target: read ``(text, prefixes)`` from *conn*, send back the answer.

    The answer is ``("ok", masked, version)`` or ``("error", <exception class name>,
    version)``, where *version* is the ``kiro_crew`` version the child loaded: never an
    exception's message, which could quote the text.
    """
    try:
        text, prefixes = conn.recv()
        try:
            result: tuple[str, str, str] = ("ok", mask(text, tuple(prefixes)), _version())
        except Exception as exc:  # noqa: BLE001 - the parent decides what a failure means
            result = ("error", type(exc).__name__, _version())
        conn.send(result)
    finally:
        conn.close()


def _stop(proc: Any) -> None:
    """End a child that will not finish: terminate, then kill, and join either way."""
    if proc.pid is None:  # never started
        return
    proc.terminate()
    proc.join(_TERMINATE_GRACE_SECS)
    if proc.is_alive():
        proc.kill()
        proc.join()


def mask_in_child(
    text: str, token_param_prefixes: tuple[str, ...], *, timeout: float | None = None
) -> str:
    """:func:`mask` of *text* in a spawned child; raises :class:`ChildMaskFailed` otherwise.

    *timeout* defaults to :data:`CHILD_TIMEOUT_SECS`; a child that runs past it raises
    :class:`ChildMaskTimedOut`.

    The calling thread waits in the OS (``poll``), not in Python, so it holds no GIL
    while the child works. One timer covers the whole exchange: at *timeout* it stops
    the child, which ends a send or a read that waits on it.
    """
    if timeout is None:
        timeout = CHILD_TIMEOUT_SECS
    started = time.monotonic()
    timed_out = threading.Event()
    reply: Any = None
    proc: Any = None
    timer: threading.Timer | None = None
    parent = None
    try:
        ctx = multiprocessing.get_context("spawn")
        parent, child = ctx.Pipe(duplex=True)
        proc = ctx.Process(
            target=run_child, args=(child,), name="kirocrew-artifact-mask", daemon=True
        )

        def expire() -> None:
            timed_out.set()
            _stop(proc)

        timer = threading.Timer(timeout, expire)
        timer.daemon = True
        timer.start()
        proc.start()
        child.close()
        parent.send((text, tuple(token_param_prefixes)))
        # poll() wakes on a message or on the child's death (EOF).
        if parent.poll(max(0.0, timeout - (time.monotonic() - started))):
            reply = parent.recv()
    except Exception as exc:  # noqa: BLE001 - every failure to get an answer is one kind
        if timed_out.is_set():
            raise ChildMaskTimedOut(f"no answer (timed out after {timeout:.0f}s)") from None
        raise ChildMaskFailed(f"no answer ({type(exc).__name__})") from None
    finally:
        if timer is not None:
            timer.cancel()
        if parent is not None:
            parent.close()
        if proc is not None and proc.pid is not None:
            proc.join(_TERMINATE_GRACE_SECS)
            if proc.is_alive():
                _stop(proc)
    if reply is None:
        raise ChildMaskTimedOut(f"timed out after {timeout:.0f}s")
    status, value, version = reply
    if version != _version():
        # An install changed under the running gateway: the child runs other rules.
        raise ChildMaskFailed("the child loaded another kiro_crew version than the gateway")
    if status != "ok":
        raise ChildMaskFailed(f"child raised {value}")
    logger.info(
        "masked an artifact body of %d characters in a child in %.1fs",
        len(text),
        time.monotonic() - started,
    )
    return value
