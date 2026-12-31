"""How the Polly ``--text`` value reaches the ``aws`` CLI.

On Windows, ``CreateProcess`` runs a ``.cmd`` or ``.bat`` launcher (AWS CLI v1
installs ``aws.cmd``) through ``cmd.exe``, which re-parses the command line: a
double quote, ``|``, ``^`` or ``%`` inside the SSML is read as syntax, not text.
For such a launcher the SSML goes into a temp file and the CLI loads it through
``file://``, so no model-derived text is on the line ``cmd.exe`` parses. Every
other Windows launcher keeps the text in the argv: AWS CLI v2's ``aws.exe``
decodes a ``file://`` parameter in the ANSI code page by default, not UTF-8.

On POSIX other local accounts can read a child's argv, so the text goes into an
owner-only temp file there too, unless the CLI may not read it back as UTF-8.
"""

from __future__ import annotations

import asyncio
import codecs
import os
import tempfile
import threading

from kiro_crew.platform_compat import IS_WINDOWS
from kiro_crew.sandbox import shielded_prepare_off_loop

_REPARSED_LAUNCHER_SUFFIXES = (".cmd", ".bat")
# AWS CLI v1 opens a ``file://`` path through ``os.path.expandvars``, which on
# Windows expands ``$NAME``, ``${NAME}`` and ``%NAME%``.
_EXPANDED_PATH_CHARACTERS = ("$", "%")


def _posix_cli_reads_utf8() -> bool:
    """Whether AWS CLI v1 and v2 decode a ``file://`` text parameter as UTF-8 here.

    v1: ``locale.getpreferredencoding()``. v2: ``AWS_CLI_FILE_ENCODING``, else UTF-8
    under ``C``/``POSIX`` (a Python child is in UTF-8 mode there), else the locale.
    """
    try:
        own = os.environ.get("AWS_CLI_FILE_ENCODING")
        # ``codecs.lookup`` drops a non-ASCII character; the child may not.
        if own is not None and not (own.isascii() and codecs.lookup(own).name == "utf-8"):
            return False
        name = os.environ.get("LC_ALL") or os.environ.get("LC_CTYPE") or os.environ.get("LANG")
        if not name or name in ("C", "POSIX"):
            return True
        # ``en_US.UTF-8@euro`` -> ``UTF-8``; macOS also has a bare ``UTF-8``.
        return codecs.lookup(name.split("@")[0].rpartition(".")[2]).name == "utf-8"
    except LookupError:
        return False


def polly_text_args(aws_bin: str, text: str) -> tuple[list[str], str | None]:
    """Return the ``--text`` argv pair, and the temp file the caller must delete.

    The file is UTF-8 without a BOM. AWS CLI v1 decodes a ``file://`` parameter
    with ``locale.getpreferredencoding()``, which answers UTF-8 because the child
    inherits the ``PYTHONUTF8=1`` every entrypoint publishes
    (``platform_compat.ensure_utf8_console``). Plain text (not ``<speak``) stays
    in the argv. That is Windows; on POSIX the file holds ``os.fsencode(text)``,
    the bytes the argv would carry, and a lone surrogate raises as it did there.
    A failed write raises on Windows and keeps the argv on POSIX.
    """
    unchanged: tuple[list[str], str | None] = (["--text", text], None)
    if IS_WINDOWS:
        batch = aws_bin.lower().endswith(_REPARSED_LAUNCHER_SUFFIXES)
        if not batch or not text.startswith("<speak"):
            return unchanged
        # A lone surrogate has no UTF-8 form; it is spoken as "?" instead.
        data = text.encode("utf-8", "replace")
    elif _posix_cli_reads_utf8():
        data = os.fsencode(text)
        # Bytes the CLI cannot read back as this text (a lone surrogate the argv
        # escapes, a parent that is not UTF-8) stay on main's argv.
        if data.decode("utf-8", "replace") != text:
            return unchanged
    else:
        return unchanged
    # A temp folder whose path the CLI would expand keeps main's argv. POSIX
    # ``expandvars`` (v1 and v2 both call it) expands ``$`` only.
    expanded = _EXPANDED_PATH_CHARACTERS if IS_WINDOWS else ("$",)
    if any(ch in tempfile.gettempdir() for ch in expanded):
        return unchanged
    try:
        fd, path = tempfile.mkstemp(suffix=".ssml")
    except OSError:
        if IS_WINDOWS:
            raise
        return unchanged
    if IS_WINDOWS:
        os.close(fd)
    try:
        if IS_WINDOWS:
            with open(path, "wb") as f:
                f.write(data)
        else:
            # Through the descriptor ``mkstemp`` returned: a path opened again
            # could by then name another account's file in a shared temp folder.
            _write_and_close(fd, data)
    except BaseException as exc:
        try:
            os.unlink(path)
        except OSError:
            pass
        if isinstance(exc, OSError) and not IS_WINDOWS:
            return unchanged
        raise
    return ["--text", f"file://{path}"], path


def _write_and_close(fd: int, data: bytes) -> None:
    """Write ``data`` through ``fd`` and close it once, also when the write fails."""
    try:
        with open(fd, "wb", closefd=False) as f:
            f.write(data)
    except BaseException:
        try:
            os.close(fd)
        except OSError:
            pass
        raise
    os.close(fd)


async def polly_text_args_async(aws_bin: str, text: str) -> tuple[list[str], str | None]:
    """:func:`polly_text_args` with the temp-file work off the event loop.

    The hop is shielded: when the caller is cancelled while the worker is still
    writing, the file it creates does not stay behind.

    The file is owned here, not by the shared hop. When the hop's own task is
    cancelled together with the caller (``asyncio.run`` cancels every task as
    its loop ends) nobody receives the worker's result, so the hop cannot remove
    what the worker made. Whichever comes last, the worker returning or this
    call ending without a result, removes the file. A cancelled call hands the
    removal to a thread of its own (:func:`_remove_off_the_loop`): the unlink
    is not on the loop's thread, and the file is gone once that thread ends.
    """
    lock = threading.Lock()
    made: list[str | None] = [None]  # the worker's file, until the caller has it
    ended = False  # this call ended with no result for its caller

    def prepare() -> tuple[list[str], dict[str, str], str | None]:
        args, path = polly_text_args(aws_bin, text)
        # The hand-over stores into a slot that already exists, so no fault
        # can strike between the worker's return and the file having an owner.
        with lock:
            if ended:
                _remove(path)
            else:
                made[0] = path
        return args, {}, None  # no path for the hop: one owner, one unlink

    try:
        args, _unused_env, _unused_cleanup = await shielded_prepare_off_loop(prepare)
    except BaseException as exc:
        with lock:
            ended = True
            orphan = made[0]
        if orphan and isinstance(exc, asyncio.CancelledError):
            _remove_off_the_loop(orphan)
        else:
            # Closed where it stands (``GeneratorExit``): on the spot.
            _remove(orphan)
        raise
    return args, made[0]


def _remove_off_the_loop(path: str) -> None:
    """Start a thread that unlinks ``path``; do not wait for it.

    Nothing is awaited between the claim of the path and the cancellation
    going on to the caller, so no second cancel and no deadline can land in
    between. Not a pool job: one still queued in a busy pool is dropped when
    every task is cancelled, and a pool being shut down refuses it. Not a
    daemon: the interpreter does not end before the file is gone.
    """
    thread = threading.Thread(target=_remove, args=(path,), name="polly-text-remove", daemon=False)
    try:
        thread.start()
    except Exception:  # no thread to be had: removed here, on the loop's thread
        _remove(path)


def _remove(path: str | None) -> None:
    """Unlink ``path``; an error here must not replace the cancellation in flight."""
    if path:
        try:
            os.unlink(path)
        except Exception:
            pass
