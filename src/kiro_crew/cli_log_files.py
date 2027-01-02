"""Owner-only log file handlers shared by the CLI and the slim ``mcp-*`` entry.

Lives outside :mod:`kiro_crew.cli` so :mod:`kiro_crew.mcp_entry` can attach the
same ``gateway.log`` handler without importing the whole CLI. ``cli`` re-exports
every name here, so existing references keep working.
"""

from __future__ import annotations

import logging
import os
import re
import time
from logging.handlers import RotatingFileHandler
from pathlib import Path

from kiro_crew.owner_only_files import owner_only_opener

#: The record layout of every ``gateway.log`` writer.
GATEWAY_LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s [PID %(process)d]: %(message)s"
#: What follows each line break inside a ``gateway.log`` message. Blanks only: the
#: support bundle's name rules (``diagnostics_bundle_names``) read a break plus blanks
#: as the gap inside a record, so any other character would split a credential's
#: name from its value there.
GATEWAY_LOG_CONTINUATION = "    "
#: Every break ``str.splitlines`` counts, ``\r\n`` as one.
_LINE_BREAK = re.compile("\r\n|[\n\r\v\f\x1c\x1d\x1e\x85\u2028\u2029]")


class GatewayLogFormatter(logging.Formatter):
    """Marks every line of a record after its first with ``GATEWAY_LOG_CONTINUATION``.

    A logged value (a provider body, an ACP tool title, an exception's message or
    note) can hold a line break, and the line after it must not read as a record
    Kiro Crew wrote: a physical line that starts with a time stamp is always one.
    The traceback and stack lines are marked too, since an exception's text can
    hold the same break. A record without a break is written as it always was, and
    only the returned text changes: ``record.exc_text``, which every handler
    shares, is the one ``logging.Formatter`` caches. Redaction ran at record
    creation, so it saw the value before this.
    """

    def format(self, record: logging.LogRecord) -> str:
        return _LINE_BREAK.sub(r"\g<0>" + GATEWAY_LOG_CONTINUATION, super().format(record))


#: Older gateway boots kept behind ``gateway.log.prev``, in ``boot_log_dir``.
BOOT_LOG_GENERATIONS = 3
#: Most bytes ``gateway.log.prev`` and its older boots hold together. Each boot's
#: log is capped near 2 MiB by its size rollover, so this keeps every generation
#: in the normal case and bounds the disk an oversized one can take.
BOOT_LOG_GENERATIONS_MAX_BYTES = 16 * 1024 * 1024


def boot_log_dir(log_file: Path) -> Path:
    """``<data home>/logs/gateway-boots``: the older boots, and nothing else."""
    return log_file.parent / "logs" / "gateway-boots"


def boot_log_dir_is_linked(log_file: Path) -> bool:
    """True when ``logs`` or ``logs/gateway-boots`` is a symlink or junction.

    Such a directory points off the data home, so nothing is read from it or
    renamed into it. Imported here, not at module top, so the slim ``mcp-*``
    entry that imports this module does not load the Windows link helpers.
    """
    from kiro_crew.platform_compat_links import is_link_or_junction

    archive = boot_log_dir(log_file)
    return is_link_or_junction(archive.parent) or is_link_or_junction(archive)


def older_boot_logs(log_file: Path, *, strict: bool = False) -> list[tuple[int, Path]]:
    """The kept older boots as ``(sequence, path)``, newest first.

    Each is ``boot_log_dir/gateway.log.<n>``, where *n* is one more than the
    largest kept *n* when it was archived, so order never depends on the clock.
    Only that directory is listed, which holds at most a few files. Any other
    name is not a kept boot.

    A missing directory has no boots. With *strict* (the rotation), any other
    listing error is raised: an unreadable directory may still hold boots, and
    guessing ``[]`` would pick a number one of them already has.
    """
    if boot_log_dir_is_linked(log_file):
        return []
    prefix = log_file.name + "."
    found: list[tuple[int, Path]] = []
    try:
        with os.scandir(boot_log_dir(log_file)) as entries:
            for entry in entries:
                seq = entry.name[len(prefix) :]
                if entry.name.startswith(prefix) and seq.isascii() and seq.isdigit():
                    found.append((int(seq), Path(entry.path)))
    except FileNotFoundError:
        return []
    except OSError:
        if strict:
            raise
        return []
    return sorted(found, reverse=True)


def boot_log_paths(log_file: Path) -> list[Path]:
    """``gateway.log.prev`` then the kept older boots, newest first."""
    return [log_file.with_name(log_file.name + ".prev"), *(p for _, p in older_boot_logs(log_file))]


def _open_owner_only(handler: logging.FileHandler):  # type: ignore[no-untyped-def]
    """Open *handler*'s log file the way ``FileHandler._open`` does, but ``0600``.

    The stdlib opens the log with the builtin ``open``, so ``gateway.log`` -- and
    the fresh file every rollover creates -- would come out at the umask default
    (``0644``), readable by any local account that can reach the data home. The
    log carries prompts, tool calls and paths, so it follows the data home's
    owner-only policy. Only the creation mode changes; an existing file keeps its
    mode (the startup sweep tightens one an older version created).

    On Windows an append opens through :func:`open_append_only` first, because
    several processes append to ``gateway.log`` at once and the C runtime's own
    append can write one record over another. That handle shares delete, so a
    record being written meanwhile never makes the gateway's rename fail.
    """
    # The stdlib's own handle on ``open`` (it survives interpreter teardown),
    # read through getattr because typeshed does not declare it.
    open_func = getattr(handler, "_builtin_open", open)
    if "a" in handler.mode:
        from kiro_crew.owner_only_files import open_append_only

        stream = open_append_only(
            handler.baseFilename,
            handler.mode,
            open_func=open_func,
            share_delete=True,
            encoding=handler.encoding,
            errors=handler.errors,
        )
        if stream is not None:
            return stream
    return open_func(
        handler.baseFilename,
        handler.mode,
        encoding=handler.encoding,
        errors=handler.errors,
        opener=owner_only_opener,
    )


#: Seconds a failed rollover waits before the next one is tried. Meanwhile records
#: keep landing in the live file past ``maxBytes``.
_ROLLOVER_RETRY_SECS = 60.0


class _OwnerOnlyRotatingFileHandler(RotatingFileHandler):
    """RotatingFileHandler whose log files are created ``0600`` (see
    :func:`_open_owner_only`), and which keeps logging when a rollover fails.

    CPython's ``doRollover`` closes the stream before it renames the files. When a
    rename raises -- on Windows, ``WinError 32`` while any other process holds the
    file open -- the stream stays closed, the record is dropped, and every later
    record reopens the still-oversized file, retries the same rename and is
    dropped too, each with a ``--- Logging error ---`` traceback. Here a failed
    rollover reopens the live file in append mode, writes ONE line saying so into
    it, and waits :data:`_ROLLOVER_RETRY_SECS` before trying again, so records are
    kept (past the size cap) instead of lost.
    """

    _rollover_retry_at = 0.0
    _rollover_failure_reported = False

    def _open(self):  # type: ignore[no-untyped-def]
        return _open_owner_only(self)

    def shouldRollover(self, record: logging.LogRecord) -> bool:  # noqa: N802 - stdlib name
        if self._rollover_retry_at and time.monotonic() < self._rollover_retry_at:
            return False
        return bool(super().shouldRollover(record))

    def doRollover(self) -> None:  # noqa: N802 - stdlib name
        try:
            super().doRollover()
        except OSError as exc:
            if self.stream is None:
                # Raises when the live file cannot be reopened either; the caller's
                # ``handleError`` then reports this record as before.
                self.stream = self._open()
            self._rollover_retry_at = time.monotonic() + _ROLLOVER_RETRY_SECS
            if not self._rollover_failure_reported:
                self._rollover_failure_reported = True
                self._note_rollover_failure(exc)
            return
        self._rollover_retry_at = 0.0
        self._rollover_failure_reported = False

    def _note_rollover_failure(self, exc: OSError) -> None:
        """Write one line into the live file naming the failed rollover."""
        line = (
            f"{time.strftime('%Y-%m-%d %H:%M:%S')} WARNING {__name__}: log rollover of "
            f"{self.baseFilename} failed ({exc!r}); writing past the {self.maxBytes}-byte "
            f"cap and retrying every {int(_ROLLOVER_RETRY_SECS)}s\n"
        )
        try:
            self.stream.write(line)
            self.stream.flush()
        except (AttributeError, OSError, ValueError):
            pass  # the records themselves still go through emit's own error path


class _AppendOnlyLogFileHandler(logging.FileHandler):
    """Appends each record to ``gateway.log`` and closes the file again.

    Every process that is not the gateway (the ``mcp-*`` stdio servers,
    ``kirocrew chat``, short CLI verbs) writes through this handler. It never
    rotates and holds no open handle between records. Windows refuses to rename
    a file while any other process has it open, so a child that kept its own
    handle on ``gateway.log`` for its whole lifetime made every one of the
    gateway's size rollovers fail, and the gateway's file log then dropped
    every later record until restart. The gateway is the only rotator. The
    append-only handle :func:`_open_owner_only` gives on Windows also shares
    delete, so not even the write of one record blocks a rename; only the
    fallback open, the C runtime's own, still does for that one write.

    The constructor opens the file once and closes it, so a log path the
    process may not write (a sandbox deny) still raises at setup, where
    ``_setup_cli_logging`` falls back to console-only logging.
    """

    def __init__(self, filename: Path, encoding: str = "utf-8") -> None:
        super().__init__(filename, mode="a", encoding=encoding)
        self._close_stream()

    def _open(self):  # type: ignore[no-untyped-def]
        return _open_owner_only(self)

    def _close_stream(self) -> None:
        stream, self.stream = self.stream, None  # type: ignore[assignment]
        if stream is not None:
            try:
                stream.close()
            except OSError:
                pass  # the record was already written or reported

    def emit(self, record: logging.LogRecord) -> None:
        # ``Handler.handle`` holds the handler lock around emit, so the
        # open/write/close below is atomic with respect to this handler.
        # ``FileHandler.emit`` opens the file outside its own error handling,
        # so a failed open is routed to ``handleError`` here instead of
        # raising into the code that logged.
        try:
            super().emit(record)
        except RecursionError:
            raise
        except Exception:
            self.handleError(record)
        finally:
            self._close_stream()
