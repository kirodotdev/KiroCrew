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

import json
import logging
import multiprocessing
import os
import sys
import threading
import time
from typing import Any

logger = logging.getLogger(__name__)

#: How long the parent waits for one body. The largest body the store keeps masks in
#: well under a minute on an idle host; a wait this long is a stuck child.
CHILD_TIMEOUT_SECS = 600.0
_TERMINATE_GRACE_SECS = 5.0
#: A file changed this close before the gateway started counts as changed after it:
#: the start time is read at clock-tick precision.
_START_MARGIN_SECS = 1.0


class ChildMaskFailed(RuntimeError):
    """The child gave no masked text. The message never holds any of the body."""


class ChildMaskTimedOut(ChildMaskFailed):
    """The child ran out of time. The same scan is not started again in the gateway."""


def _version() -> str:
    from kiro_crew import __version__

    return __version__


def _loaded_sources() -> list[str]:
    """The source file of every ``kiro_crew`` module this process has loaded.

    A module a packed build loaded from its archive has no file of its own and is
    left out: for it the version check alone stands.
    """
    paths = []
    for name, module in list(sys.modules.items()):
        if name != "kiro_crew" and not name.startswith("kiro_crew."):
            continue
        if getattr(getattr(module, "__loader__", None), "archive", None) is not None:
            continue
        path = getattr(module, "__file__", None)
        if path:
            paths.append(path)
    return paths


#: The modules whose rules the child runs: its answer must name each one's source file.
_MASKING_MODULES = (
    "kiro_crew.artifact_mask_child",
    "kiro_crew.security.exfil",
    "kiro_crew.security.redaction",
)

#: This process's own start time, read once: one entry, or none yet.
_STARTED: list[float | None] = []


def _gateway_started() -> float | None:
    """When the OS started this process, as a Unix time, or ``None`` when unknown.

    Read on the first answer and kept: nothing here runs at import.
    """
    if not _STARTED:
        from kiro_crew.session_pid_tracking import _pid_age_seconds

        age = _pid_age_seconds(os.getpid())
        _STARTED.append(None if age is None else time.time() - age)
    return _STARTED[0]


def _record_package() -> tuple[str, tuple[int, int], frozenset[str]] | None:
    """The package folder this process loaded, its ``(st_dev, st_ino)``, and the masking
    modules' source files in it (none when this build is packed), or ``None``.

    One folder, fixed cost, no walk, no file read, no thread: it runs once, at import.
    """
    try:
        root = os.path.realpath(os.path.dirname(os.path.abspath(__file__)))
        st = os.stat(root)
        packed = getattr(globals().get("__loader__"), "archive", None) is not None
        names = () if packed else _MASKING_MODULES
        files = frozenset(
            os.path.realpath(os.path.join(root, *name.split(".")[1:]) + ".py") for name in names
        )
        return root, (st.st_dev, st.st_ino), files
    except Exception:  # noqa: BLE001 - never stop an import over this; None refuses later
        return None


_LOADED_PACKAGE = _record_package()


def _package_root() -> str:
    return _LOADED_PACKAGE[0] if _LOADED_PACKAGE else ""


def _masking_sources() -> frozenset[str]:
    return _LOADED_PACKAGE[2] if _LOADED_PACKAGE else frozenset()


def _current_root() -> str:
    import kiro_crew

    return os.path.realpath(os.path.dirname(kiro_crew.__file__ or ""))


def _package_moved() -> bool:
    """Whether the package folder now differs from the one this process loaded."""
    if _LOADED_PACKAGE is None:
        return True
    root, identity, _ = _LOADED_PACKAGE
    try:
        now = _current_root()
        st = os.stat(root)
    except (OSError, ValueError):
        return True
    return now != root or (st.st_dev, st.st_ino) != identity


def _code_changed_since_start(paths: list[str]) -> str | None:
    """Why the child's code may not be the code the gateway loaded, or ``None``.

    Each file the child loaded must sit in the gateway's own package folder and be
    older than the gateway process: the later of its mtime and its ctime comes
    before the gateway's start. A checkout or an edit sets the ctime, and no user
    can set it back. On Windows ``st_ctime`` is the creation time, so the mtime
    alone carries it there.
    """
    started = _gateway_started()
    if started is None:
        return "the gateway's start time is unknown"
    if _package_moved():
        return "the package folder is not the one the gateway loaded"
    root = _package_root()
    since = started - _START_MARGIN_SECS
    reals = [os.path.realpath(path) for path in paths]
    if not _masking_sources() <= set(reals):
        return "the child did not name the masking code it loaded"
    for real in reals:
        try:
            if os.path.commonpath([root, real]) != root:
                return "the child loaded a file outside the gateway's package"
            st = os.stat(real)
        except (OSError, ValueError):
            return "a file the child loaded is missing"
        changed = st.st_mtime if sys.platform == "win32" else max(st.st_mtime, st.st_ctime)
        if changed >= since:
            return "the masking code changed on disk after the gateway started"
    return None


def mask(text: str, token_param_prefixes: tuple[str, ...]) -> str:
    """The URL pass, then the credential pass: what ``_serialize`` runs on a body."""
    from kiro_crew.security.exfil import redact_exfiltration_urls
    from kiro_crew.security.redaction import redact_credentials

    out, _ = redact_exfiltration_urls(text, token_param_prefixes=token_param_prefixes)
    out, _ = redact_credentials(out, token_param_prefixes=token_param_prefixes)
    return out


def _encode(reply: dict[str, Any]) -> bytes:
    return json.dumps(reply, ensure_ascii=False).encode("utf-8", "surrogatepass")


def _decode(raw: bytes) -> tuple[str, str, str, list[str]]:
    """The child's answer as ``(status, value, version, sources)``, or :class:`ChildMaskFailed`.

    The answer is JSON, never a pickle, and every field is checked for its type.
    """
    try:
        reply = json.loads(raw.decode("utf-8", "surrogatepass"))
        status, value = reply["status"], reply["value"]
        version, sources = reply["version"], reply["sources"]
    except (ValueError, TypeError, KeyError):
        raise ChildMaskFailed("the child's answer is not well formed") from None
    if (
        status not in ("ok", "error")
        or not isinstance(value, str)
        or not isinstance(version, str)
        or not isinstance(sources, list)
        or not all(isinstance(path, str) for path in sources)
    ):
        raise ChildMaskFailed("the child's answer is not well formed")
    return status, value, version, sources


def run_child(conn: Any) -> None:
    """Spawn target: read ``(text, prefixes)`` from *conn*, send back the answer.

    The answer is JSON: a ``status`` of ``"ok"`` with the masked text as ``value``, or
    ``"error"`` with the exception's class name, never its message, which could quote
    the text; plus the ``kiro_crew`` ``version`` and the ``sources`` the child loaded.
    """
    try:
        text, prefixes = conn.recv()
        try:
            status, value = "ok", mask(text, tuple(prefixes))
        except Exception as exc:  # noqa: BLE001 - the parent decides what a failure means
            status, value = "error", type(exc).__name__
        reply: dict[str, Any] = {"status": status, "value": value, "version": _version()}
        reply["sources"] = _loaded_sources()
        conn.send_bytes(_encode(reply))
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
    reply: bytes | None = None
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
            reply = parent.recv_bytes()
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
    status, value, version, sources = _decode(reply)
    if version != _version():
        # An install changed under the running gateway: the child runs other rules.
        raise ChildMaskFailed("the child loaded another kiro_crew version than the gateway")
    changed = _code_changed_since_start(sources)
    if changed is not None:
        raise ChildMaskFailed(changed)
    if status != "ok":
        raise ChildMaskFailed(f"child raised {value}")
    logger.info(
        "masked an artifact body of %d characters in a child in %.1fs",
        len(text),
        time.monotonic() - started,
    )
    return value
