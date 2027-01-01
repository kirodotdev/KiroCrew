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

import hashlib
import logging
import multiprocessing
import os
import sys
import threading
import time
from typing import TYPE_CHECKING, Any

logger = logging.getLogger(__name__)

#: How long the parent waits for one body. The largest body the store keeps masks in
#: well under a minute on an idle host; a wait this long is a stuck child.
CHILD_TIMEOUT_SECS = 600.0
_TERMINATE_GRACE_SECS = 5.0


class ChildMaskFailed(RuntimeError):
    """The child gave no masked text. The message never holds any of the body."""


if TYPE_CHECKING:
    _Identity = tuple[str, ...] | None

#: A module whose file cannot be read: never equal to what the other process loaded.
_UNREADABLE = ("unreadable",)


def _identity(module: Any) -> _Identity:
    """What a loaded module's code is: its source's content, not its file's times.

    A module a packed build loaded from its archive is named by the source length and
    CRC-32 the archive's index holds for it (``packed_modules.PackedLoader.row``). Any
    other is named by a digest of the file it was loaded from. Times are not used: a
    hard link, a staged tree switched in later, or a server clock that runs ahead each
    make them say "changed" or "same" wrongly.
    shortcut: a ``.pyc`` trusted without its source (an unchecked hash) is named by
    its source all the same.
    """
    loader = getattr(module, "__loader__", None)
    row = getattr(loader, "row", None)
    if getattr(loader, "archive", None) is not None and isinstance(row, tuple) and len(row) == 6:
        return ("packed", str(row[2]), str(row[5]))
    path = getattr(module, "__file__", None)
    if not path:
        return None
    try:
        with open(path, "rb") as stream:
            return ("file", hashlib.blake2b(stream.read(), digest_size=16).hexdigest())
    except OSError:
        return _UNREADABLE


def _file_state(path: str) -> tuple[int, int, int] | None:
    """Size, mtime and inode of *path*. None of these change when a hard link is added;
    each changes when the file is rewritten or another takes its place."""
    try:
        st = os.stat(path)
    except OSError:
        return None
    return (st.st_size, st.st_mtime_ns, st.st_ino)


def _source_files() -> dict[str, tuple[int, int, int] | None]:
    """:func:`_file_state` of every ``.py`` file under the ``kiro_crew`` package folders.

    shortcut: a symlinked sub-folder, a folder added to ``kiro_crew.__path__`` after
    this runs, or a ``.pyc``-only install is not walked, so its modules read as changed
    and every large body is masked in the gateway; none exists today.
    """
    import kiro_crew

    found: dict[str, tuple[int, int, int] | None] = {}
    for root in list(getattr(kiro_crew, "__path__", ())):
        for folder, dirs, files in os.walk(root):
            dirs[:] = [d for d in dirs if d not in ("__pycache__", "node_modules")]
            for name in files:
                if name.endswith(".py"):
                    path = os.path.normcase(os.path.abspath(os.path.join(folder, name)))
                    found[path] = _file_state(path)
    return found


def _loaded() -> list[tuple[str, Any]]:
    return [
        (name, module)
        for name, module in list(sys.modules.items())
        if name == "kiro_crew" or name.startswith("kiro_crew.")
    ]


def code_view() -> dict[str, _Identity]:
    """:func:`_identity` of every ``kiro_crew`` module this process has loaded.

    The child reports it after masking, so it covers every module the passes pulled in
    (the rules, their helpers, anything a companion edition registered), not a fixed list.
    """
    return {name: _identity(module) for name, module in _loaded()}


#: The state of every source file the gateway could load, taken once when this module
#: loads in the gateway (about 6,000 files, under a tenth of a second), so a module the
#: gateway imports later is still held to the file it found at start. A spawned child
#: (this module is its entry point) skips it. A packed module needs none: its loader's
#: row is what the gateway read from the archive it opened.
_START_FILES = (  # process-cache-ok: this process's own code
    _source_files() if multiprocessing.parent_process() is None else {}
)
#: :func:`_identity` of each gateway module a child's answer has named so far.
_GATEWAY_CODE: dict[str, _Identity] = {}  # process-cache-ok: this process's own code
_CHANGED = ("changed since the gateway started",)


def _gateway_identity(name: str, module: Any) -> _Identity:
    """The gateway's :func:`_identity` of *module*, as it was when the gateway started.

    A module whose file changed since :data:`_START_FILES`, or was not there then, is
    named as changed.
    """
    if name not in _GATEWAY_CODE:
        identity = _identity(module)
        path = getattr(module, "__file__", None)
        if identity is not None and identity[0] == "file" and path:
            path = os.path.normcase(os.path.abspath(path))
            start = _START_FILES.get(path)
            if start is None or _file_state(path) != start:
                identity = _CHANGED
        _GATEWAY_CODE[name] = identity
    return _GATEWAY_CODE[name]


def _runs_other_code(child: dict[str, _Identity]) -> bool:
    """Whether the child ran code the gateway would not: a module both loaded differs.

    A module only the child loaded is one the gateway, masking this body itself, would
    load from the same disk now, so it cannot differ from what the gateway would run.
    """
    for name, seen in child.items():
        module = sys.modules.get(name)
        if module is None:
            continue
        mine = _gateway_identity(name, module)
        if mine != seen or seen == _UNREADABLE:
            return True
    return False


def mask(text: str, token_param_prefixes: tuple[str, ...]) -> str:
    """The URL pass, then the credential pass: what ``_serialize`` runs on a body."""
    from kiro_crew.security.exfil import redact_exfiltration_urls
    from kiro_crew.security.redaction import redact_credentials

    out, _ = redact_exfiltration_urls(text, token_param_prefixes=token_param_prefixes)
    out, _ = redact_credentials(out, token_param_prefixes=token_param_prefixes)
    return out


def run_child(conn: Any) -> None:
    """Spawn target: read ``(text, prefixes)`` from *conn*, send back the answer.

    The answer is ``("ok", masked, view)`` or ``("error", <exception class name>, view)``,
    where *view* is :func:`code_view`: never an exception's message, which could quote
    the text.
    """
    try:
        text, prefixes = conn.recv()
        try:
            result: tuple[str, str, dict[str, _Identity]] = (
                "ok",
                mask(text, tuple(prefixes)),
                code_view(),
            )
        except Exception as exc:  # noqa: BLE001 - the parent decides what a failure means
            result = ("error", type(exc).__name__, code_view())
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
    text: str, token_param_prefixes: tuple[str, ...], *, timeout: float = CHILD_TIMEOUT_SECS
) -> str:
    """:func:`mask` of *text* in a spawned child; raises :class:`ChildMaskFailed` otherwise.

    The calling thread waits in the OS (``poll``), not in Python, so it holds no GIL
    while the child works. One timer covers the whole exchange: at *timeout* it stops
    the child, which ends a send or a read that waits on it.
    """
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
        reason = f"timed out after {timeout:.0f}s" if timed_out.is_set() else type(exc).__name__
        raise ChildMaskFailed(f"no answer ({reason})") from None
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
        raise ChildMaskFailed(f"timed out after {timeout:.0f}s")
    status, value, view = reply
    if _runs_other_code(view):
        raise ChildMaskFailed("the masking code on disk changed since the gateway started")
    if status != "ok":
        raise ChildMaskFailed(f"child raised {value}")
    logger.info(
        "masked an artifact body of %d characters in a child in %.1fs",
        len(text),
        time.monotonic() - started,
    )
    return value
