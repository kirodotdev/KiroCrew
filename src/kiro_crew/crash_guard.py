"""Crash breadcrumb — ensures a dying gateway leaves a readable traceback.

Three layers of defense:

1. ``atexit`` handler — fires on any Python exit (but NOT on os._exit or SIGKILL).
   Writes to crash.log only when there is an active exception (sys.exc_info).
2. ``sys.excepthook`` — catches unhandled exceptions before Python prints to
   stderr and exits.  Appends to crash.log so the traceback survives even when
   stderr goes to /dev/null or a truncated pipe.
3. ``asyncio`` loop exception handler — catches "Task exception was never
   retrieved" and task-internal exceptions that asyncio would otherwise swallow
   at DEBUG level. Writes real failures to crash.log and the normal logger at
   ERROR; known connection-teardown noise is warning-only. A record names the
   task asyncio passed and, for a bare ``aclose()``/``asend()`` task, the async
   generator behind it, and says when the exception carries no traceback.

A record's header and traceback text are masked before they are written, by
the same filter that masks a gateway.log line (``_mask``). So is the
traceback the excepthook prints to stderr, and the one ``threading.excepthook``
prints for a thread (``_thread_excepthook``). When masking itself fails, the
message is withheld and the exception's type and frames are kept.

Call ``install(loop)`` once at gateway startup.  Safe to call multiple times
(idempotent via module-level flag).
"""

from __future__ import annotations

import atexit
import faulthandler
import gc
import logging
import os
import sys
import threading
import traceback
from datetime import datetime, timezone
from pathlib import Path

from kiro_crew import install_liveness, platform_compat

logger = logging.getLogger(__name__)

_INSTALLED = False
_CRASH_LOG: Path | None = None
_PROACTOR_CONNECTION_LOST_CALLBACK = "_ProactorBasePipeTransport._call_connection_lost"
_TASK_REPR_CAP = 500
# The awaitables an async generator's ``aclose()``/``athrow()`` and ``asend()``
# return. Their repr names no generator, so the generator is found by referent.
_ASYNC_GEN_AWAITABLE_TYPES = frozenset({"async_generator_athrow", "async_generator_asend"})
_NO_TRACEBACK_LINE = "(no traceback: the exception carries no Python frames)"
# Stands where text would be that could not be masked. The text is not written.
_WITHHELD = "(details withheld: masking failed)"


def _crash_log_path() -> Path:
    """Resolve the crash log path — always under ``<config_dir>/logs/``."""
    from kiro_crew.config.paths import config_dir
    from kiro_crew.owner_only_files import mkdirs_owner_only

    logs_dir = config_dir() / "logs"
    mkdirs_owner_only(logs_dir)
    return logs_dir / "crash.log"


def _mask(text: str) -> str | None:
    """Mask credentials in *text* the way a gateway.log line is masked.

    The text goes through the log record factory, as a log line does, so
    whatever redaction this process installed masks it, with the owner's
    redaction setting and the literal secret values that filter knows, wherever
    it sits in the factory chain. Nothing is emitted. A filter with no literal
    values then covers a process that installed none. ``None`` when masking
    failed, by raising or by failing closed: the caller then writes
    :data:`_WITHHELD` or :func:`_reduced_record`, never *text*.
    """
    try:
        from kiro_crew.log_redaction import SecretRedactionFilter

        record = logging.getLogRecordFactory()(
            __name__, logging.ERROR, __file__, 0, text, (), None, None, None
        )
        masked = SecretRedactionFilter([]).redact(record.getMessage())
        # The credential pass fails closed without raising: it answers with one
        # tag for the whole text. That is a failed mask too. Read off
        # ``sys.modules``: the tag can only come from that module once loaded.
        redaction = sys.modules.get("kiro_crew.security.redaction")
        if masked == getattr(redaction, "REDACTION_UNAVAILABLE_TAG", None):
            return None
        return masked
    except Exception:
        return None


def _reduced_traceback(exc_type, exc, tb) -> str:
    """Type names and frames of *exc* and the exceptions it chains to.

    A frame is its file, line number and function name. No message, no source
    line, no local: none of those can be shown when masking failed.
    """
    lines: list[str] = []
    seen: set[int] = set()
    label = ""
    while True:
        lines.append(f"{label}{exc_type.__name__}: {_WITHHELD}")
        for frame, lineno in traceback.walk_tb(tb):
            code = frame.f_code
            lines.append(f'  File "{code.co_filename}", line {lineno}, in {code.co_name}')
        if exc is None:
            break
        seen.add(id(exc))
        if exc.__cause__ is not None:
            label, exc = "direct cause: ", exc.__cause__
        elif exc.__context__ is not None and not exc.__suppress_context__:
            label, exc = "during handling of: ", exc.__context__
        else:
            break
        if id(exc) in seen:
            break
        exc_type, tb = type(exc), exc.__traceback__
    return "\n".join(lines) + "\n"


def _reduced_record(exc_type, exc, tb) -> str:
    """What stands in for a traceback that could not be masked.

    :func:`_reduced_traceback`, or one line naming the exception type when even
    that cannot be built.
    """
    try:
        return _reduced_traceback(exc_type, exc, tb)
    except Exception:
        return f"{getattr(exc_type, '__name__', 'exception')}: {_WITHHELD}\n"


def _masked_traceback(exc_type, exc, tb) -> str:
    """The traceback as Python renders it, masked; else :func:`_reduced_record`."""
    try:
        # Rendered whole, then masked: print_exception would write the
        # exception's message to the file as it is.
        masked = _mask("".join(traceback.format_exception(exc_type, exc, tb)))
    except Exception:
        masked = None
    return _reduced_record(exc_type, exc, tb) if masked is None else masked


def _write_crash(header: str, exc_info: tuple | None = None) -> None:
    """Append a crash record to crash.log (best-effort, never raises).

    The header and the traceback text are masked by :func:`_mask` first; the
    lines this module writes itself (time, pid, build) are not passed through it.
    When masking fails the record keeps those lines, the exception's type and
    its frames, and :data:`_WITHHELD` stands where the message would be.
    """
    try:
        path = _CRASH_LOG or _crash_log_path()
        # utf-8 explicitly, never the host locale: on a cp1252 Windows console
        # host any non-ASCII byte -- in the exception message, or in a source
        # line echoed by traceback.print_exception -- raises UnicodeEncodeError
        # mid-record, and the except below swallows it, so the record is lost or
        # truncated exactly where the cause would be named. backslashreplace
        # keeps even an unencodable surrogate from ending the last-resort writer.
        from kiro_crew.owner_only_files import owner_only_opener

        with open(
            path, "a", encoding="utf-8", errors="backslashreplace", opener=owner_only_opener
        ) as f:
            f.write(f"\n{'=' * 72}\n")
            masked_header = _mask(header)
            if masked_header is None:
                masked_header = _WITHHELD
                if exc_info and exc_info[0] is not None:
                    masked_header = f"{getattr(exc_info[0], '__name__', 'exception')}: {_WITHHELD}"
            f.write(f"{masked_header}\n")
            f.write(f"Time: {datetime.now(timezone.utc).isoformat()}\n")
            f.write(f"PID:  {os.getpid()}\n")
            # Read at import, not here: the build that wrote this record, which
            # after an update may not be the one the frame paths now point at.
            version, install = install_liveness.BUILD_IDENTITY
            f.write(f"Version: {version}\n")
            f.write(f"Install: {install}\n")
            f.write(f"{'-' * 72}\n")
            if exc_info and exc_info[0] is not None:
                f.write(_masked_traceback(*exc_info))
            else:
                f.write("(no exception info available)\n")
                # Dump current stack frames as fallback context
                f.write("\nThread stacks at exit:\n")
                faulthandler.dump_traceback(file=f)
            f.write(f"{'=' * 72}\n\n")
    except Exception:
        pass  # Never let crash logging itself crash the exit path


def _atexit_handler() -> None:
    """Fires on normal Python exit.  Writes breadcrumb only if dying with an exception."""
    exc_info = sys.exc_info()
    if exc_info[0] is not None:
        _write_crash("ATEXIT: process exiting with active exception", exc_info)


def _print_masked_traceback(exc_type, exc_value, exc_tb) -> None:
    """Print the traceback to stderr as the default hook renders it, masked.

    A detached gateway's stderr is gateway.log, so the default hook would put
    the exception's message there as it is. It is not called: the same text is
    rendered here and only the masked text reaches the stream, or
    :func:`_reduced_record` when masking failed. ``sys.stderr`` stays in place,
    so no other thread's write is held or lost. A stream that refuses the text
    gets it once more with non-ASCII characters escaped, and nothing else.
    """
    stream = sys.stderr
    if stream is None:
        return  # the default hook prints nothing either
    # shortcut: no colour on a Python 3.13+ terminal, where the default hook
    # colours its traceback; pass ``colorize`` when a public check for it exists.
    text = _masked_traceback(exc_type, exc_value, exc_tb)
    try:
        try:
            stream.write(text)
        except UnicodeError:
            stream.write(text.encode("ascii", "backslashreplace").decode("ascii"))
        stream.flush()
    except Exception:
        pass  # crash.log holds the record


def _excepthook(exc_type, exc_value, exc_tb) -> None:
    """Catches unhandled exceptions before Python's default stderr dump."""
    _write_crash(
        f"UNHANDLED EXCEPTION: {exc_type.__name__}: {exc_value}",
        (exc_type, exc_value, exc_tb),
    )
    # stderr still gets the traceback too, masked like the record above.
    _print_masked_traceback(exc_type, exc_value, exc_tb)


def _thread_excepthook(args) -> None:
    """Print a thread's uncaught exception as the default hook does, masked.

    The default ``threading.excepthook`` prints the thread's name and traceback
    to stderr, gateway.log for a detached gateway, with the message as it is.
    Here that text is rendered and masked first. When the mask changes nothing,
    the default hook prints it, so such a record is the one it always was.
    Otherwise only the masked text reaches the stream, or :func:`_reduced_record`
    when masking failed, and the default hook is not called. Like it, this
    prints nothing for ``SystemExit``, writes no crash.log record, and with no
    ``sys.stderr`` uses the stream the thread was created under.
    """
    if args.exc_type is SystemExit:
        return  # the default hook prints nothing either
    exc_info = (args.exc_type, args.exc_value, args.exc_traceback)
    thread = args.thread
    text = masked = None
    try:
        name = thread.name if thread is not None else threading.get_ident()
        text = f"Exception in thread {name}:\n" + "".join(traceback.format_exception(*exc_info))
        masked = _mask(text)
    except Exception:
        pass  # not rendered: the reduced record below
    if masked is not None and masked == text:
        threading.__excepthook__(args)  # type: ignore[attr-defined]  # not in typeshed
        return
    if masked is None:
        masked = f"Exception in thread {_WITHHELD}:\n" + _reduced_record(*exc_info)
    stream = sys.stderr if sys.stderr is not None else getattr(thread, "_stderr", None)
    if stream is None:
        return
    # shortcut: no colour on a Python 3.13+ terminal for a record that held a
    # masked value; pass ``colorize`` when a public check for it exists.
    try:
        try:
            stream.write(masked)
        except UnicodeError:
            stream.write(masked.encode("ascii", "backslashreplace").decode("ascii"))
        stream.flush()
    except Exception:
        pass  # never the default hook: it would write the unmasked text


def _is_transport_shutdown_noise(context: dict) -> bool:
    """Return whether asyncio reported the expected Windows pipe-close race.

    A Proactor transport can learn that its peer reset the connection, schedule
    ``connection_lost``, and then receive the same reset again from ``shutdown``.
    The connection is already gone at that point; the callback error does not
    represent a failed task or a dying gateway.
    """
    exception = context.get("exception")
    message = str(context.get("message", ""))
    return (
        isinstance(exception, ConnectionResetError)
        and _PROACTOR_CONNECTION_LOST_CALLBACK in message
    )


def _task_lines(context: dict) -> list[str]:
    """Return the ``Task:`` and ``Async generator:`` lines for an asyncio context.

    Best effort: the handler is the last-resort sink, so a failure here yields
    no extra lines instead of losing the record.
    """
    try:
        task = context.get("future") or context.get("task")
        if task is None:
            return []
        # Masked before the cut: a credential cut short at the cap has lost the
        # shape a mask looks for, so its first characters would stay.
        task_repr = _mask(repr(task))
        if task_repr is None:
            task_repr = _WITHHELD
        lines = [f"Task: {task_repr[:_TASK_REPR_CAP]}"]
        get_coro = getattr(task, "get_coro", None)
        coro = get_coro() if get_coro is not None else None
        if type(coro).__name__ in _ASYNC_GEN_AWAITABLE_TYPES:
            for referent in gc.get_referents(coro):
                code = getattr(referent, "ag_code", None)
                if code is not None:
                    lines.append(
                        f"Async generator: {referent.__qualname__} "
                        f"({code.co_filename}:{code.co_firstlineno})"
                    )
                    break
        return lines
    except Exception:
        return []


def _asyncio_exception_handler(loop, context) -> None:  # noqa: no-blocking-call-on-event-loop
    """Catches exceptions swallowed by asyncio (task-never-retrieved, etc.).

    Writes to crash.log synchronously.  This is intentional: the handler fires
    during shutdown and fatal conditions where an executor Future would be
    silently dropped.  A single file-append is sub-millisecond on local disk
    and reliability of crash capture outweighs event-loop latency here.
    """
    exception = context.get("exception")
    message = context.get("message", "Unhandled asyncio exception")

    if _is_transport_shutdown_noise(context):
        logger.warning(
            "asyncio unhandled (noise): %s — %s: %s",
            message,
            type(exception).__name__,
            exception,
        )
        return

    task_lines = _task_lines(context)
    task_suffix = "".join(f"\n{line}" for line in task_lines)
    # Log to the normal logger at ERROR (default asyncio only logs at DEBUG)
    if exception:
        header = f"ASYNCIO UNHANDLED: {message}{task_suffix}"
        if exception.__traceback__ is None:
            header += f"\n{_NO_TRACEBACK_LINE}"
        exc_tuple = (type(exception), exception, exception.__traceback__)
        # The record first: a log call raises when the log filter itself does.
        _write_crash(header, exc_tuple)
        logger.error(
            "asyncio unhandled: %s — %s: %s%s",
            message,
            type(exception).__name__,
            exception,
            task_suffix,
            exc_info=exception,
        )
    else:
        if message.startswith("Unclosed"):
            # GC noise from aiohttp sessions dropped without close() — harmless,
            # not worth a crash.log entry.
            logger.warning("asyncio unhandled (noise): %s", message)
        else:
            _write_crash(f"ASYNCIO UNHANDLED (no exc): {message}{task_suffix}")
            logger.error("asyncio unhandled: %s (no exception object)%s", message, task_suffix)


def enable_faulthandler() -> None:
    """Turn on faulthandler's fatal-error dump to stderr, current thread only on Windows.

    On Windows faulthandler's handler is a vectored exception handler, so it runs
    for an exception with the error bit set (all but the C++ and .NET codes it
    skips), including one that an OS call raises and handles itself before it
    returns. A UI Automation hit test on a WinForms window raises one on every
    call (0x8001010D, ``RPC_E_CANTCALLOUT_ININPUTSYNCCALL``), and the handler
    dumps for it. An all-thread dump reads the other threads' frames without the
    GIL, so a thread running Python at that moment can change a frame under the
    dump and the dump can fault; ctypes reports that fault as the ``OSError`` of
    the call, and after it the fatal-error handler prints no stack again in this
    process. The calling thread is blocked in the call, so its own frames hold
    still and the current-thread dump is safe. Each such exception still writes
    a ``Windows fatal exception: code 0x8001010d`` header and that thread's
    stack to stderr, which is harmless. Elsewhere the handler runs only on a
    fatal signal and the dump keeps every thread.

    ``faulthandler.is_enabled()`` is true either way, and that is what arms the
    dashboard's loop-stall watchdog.
    """
    if platform_compat.IS_WINDOWS:
        faulthandler.enable(all_threads=False)
    else:
        faulthandler.enable()


def install(loop=None) -> None:
    """Install all crash-guard layers.  Idempotent.

    Args:
        loop: asyncio event loop.  If None, only atexit + excepthook are installed;
              the loop handler must be installed later via ``install_loop_handler(loop)``.
    """
    global _INSTALLED, _CRASH_LOG

    if _INSTALLED:
        return
    _INSTALLED = True

    _CRASH_LOG = _crash_log_path()

    # Layer 1: atexit
    atexit.register(_atexit_handler)

    # Layer 2: sys.excepthook, and threading.excepthook for a thread's exception
    sys.excepthook = _excepthook
    threading.excepthook = _thread_excepthook

    # Layer 3: faulthandler (C-level crashes → stderr → systemd journal)
    enable_faulthandler()

    # Layer 4: asyncio loop exception handler (if loop provided)
    if loop is not None:
        install_loop_handler(loop)

    logger.debug("crash_guard installed (crash_log=%s)", _CRASH_LOG)


def install_loop_handler(loop) -> None:
    """Install the asyncio exception handler on the given loop.

    Also pins ``_CRASH_LOG`` to the *current* config dir. asyncio reports
    unretrieved task exceptions at GC time — potentially long after the owning
    process/test has torn its environment down — so resolving the path lazily
    inside ``_write_crash`` can send a record to whichever ``KIROCREW_HOME`` is
    in effect at GC time rather than the one that was running. Pinning here
    keeps every record with the instance that produced it.
    """
    global _CRASH_LOG

    try:
        _CRASH_LOG = _crash_log_path()
    except Exception:  # pragma: no cover - path resolution is best-effort
        logger.debug("crash log path resolution failed", exc_info=True)
    loop.set_exception_handler(_asyncio_exception_handler)
