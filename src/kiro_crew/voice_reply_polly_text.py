"""How the Polly ``--text`` value reaches the ``aws`` CLI.

On Windows, ``CreateProcess`` runs a ``.cmd`` or ``.bat`` launcher (AWS CLI v1
installs ``aws.cmd``) through ``cmd.exe``, which re-parses the command line: a
double quote, ``|``, ``^`` or ``%`` inside the SSML is read as syntax, not text.
For such a launcher the SSML goes into a temp file and the CLI loads it through
``file://``, so no model-derived text is on the line ``cmd.exe`` parses. Every
other Windows launcher keeps the text in the argv: AWS CLI v2's ``aws.exe``
decodes a ``file://`` parameter in the ANSI code page by default, not UTF-8.

On POSIX other local accounts can read a child's argv, so there too the text
can go into an owner-only temp file. :func:`polly_text_args` keeps it in the
argv in the cases its code names. One of them, on POSIX: the CLI opens the file
by name, so the file is used only when :func:`_name_to_hand_over` returns a
name for it.
"""

from __future__ import annotations

import asyncio
import codecs
import os
import stat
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
    A failed write raises on Windows and keeps the argv on POSIX. On POSIX,
    when :func:`_name_to_hand_over` returns ``None``, no byte is written
    through the descriptor, ``os.unlink`` is called on the path ``mkstemp``
    gave, and what is returned is the argv pair. When it returns a name, a
    file pair that is returned holds that name, in the ``--text`` value and as
    the path.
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
            try:
                name = _name_to_hand_over(fd, path)
            except BaseException:  # not an ``Exception``: the check catches those
                try:
                    os.close(fd)
                except OSError:
                    pass
                raise
            # Through the descriptor ``mkstemp`` returned: a path opened again
            # could by then name another account's file in a shared temp folder.
            # ``b""`` when there is no name to hand over: no byte of the text is written.
            _write_and_close(fd, data if name else b"")
            if not name:
                os.unlink(path)
                return unchanged
            path = name
    except BaseException as exc:
        try:
            os.unlink(path)
        except OSError:
            pass
        if isinstance(exc, OSError) and not IS_WINDOWS:
            return unchanged
        raise
    return ["--text", f"file://{path}"], path


def _name_to_hand_over(fd: int, path: str) -> str | None:
    """Return the name to give the CLI for the file behind ``fd``, or ``None``.

    The CLI opens the text file by a name, and the kernel walks every folder
    of that name again. Where ``os`` has no ``geteuid`` (Windows, for one)
    nothing is read and ``path`` is returned. Elsewhere the name returned is
    ``os.path.realpath(path)``, and it is returned only when each read below
    gives what this asks for; ``None`` is returned otherwise, also when a read
    raises an ``Exception``:

    - the name holds no ``$``; ``os.lstat`` of it and ``os.fstat(fd)`` give the
      same device and inode, and ``os.lstat`` gives an owner that is this
      process's effective uid or uid 0;
    - for each folder of the name, from the file's up to the root, ``os.lstat``
      gives a folder with such an owner, whose mode has the sticky bit or has
      no write bit for the group and none for others.

    With those owners and bits, on a file system that holds accounts to them,
    removing or renaming an entry of the name, or changing the bits, takes
    this account, uid 0 or a privilege over the bits. Among what this does not
    decide: an access list on a folder, whether the file system holds accounts
    to the bits (a network one may not), a change of owner or mode by this
    account or uid 0 after a read, and what uid 0 or a privileged account does.
    """
    geteuid = getattr(os, "geteuid", None)
    if geteuid is None:
        return path
    try:
        ours = (0, geteuid())
        handed = name = os.path.realpath(path)
        entry = os.lstat(name)
        made = os.fstat(fd)
        if "$" in name or (entry.st_dev, entry.st_ino) != (made.st_dev, made.st_ino):
            return None
        if entry.st_uid not in ours:
            return None
        while True:
            folder = os.path.dirname(name)
            if folder == name:  # the root: no folder above it
                return handed
            above = os.lstat(folder)
            if not stat.S_ISDIR(above.st_mode) or above.st_uid not in ours:
                return None
            if not above.st_mode & stat.S_ISVTX and above.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
                return None
            name = folder
    except Exception:
        return None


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
    what the worker made. The lock orders two steps, the worker's hand-over
    and this call ending without a result, and the later step is the one that
    deals with the file. The worker, when it is later, calls :func:`_remove`
    on its own thread. This call, when it ends by a ``CancelledError`` and
    finds a path in the slot, gives the path to :func:`_remove_off_the_loop`,
    whose docstring says which thread unlinks then and in which arm none
    does, and re-raises. At another end without a result it calls
    :func:`_remove` where it stands. A path this call has returned is the
    caller's to remove: this function does not choose the thread of that.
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
    """Try to hand the unlink of ``path`` to another thread; do not wait for it.

    Nothing is awaited between the claim of the path and the cancellation
    going on to the caller, so no second cancel and no deadline can land in
    between. This function does not call :func:`_remove` itself: it passes it
    to a new thread, else to the running loop's default executor, else to
    nobody.

    The new thread is made with ``daemon=False``; a hard exit of the process
    while it runs can still leave the file. When the first ``try`` raises an
    ``Exception``, its ``except`` runs
    ``asyncio.get_running_loop().run_in_executor(None, _remove, path)`` and
    keeps no future. The worker that made the file ran on a thread of the
    loop's default executor: the hop is called with no executor of its own.
    """
    try:
        threading.Thread(
            target=_remove, args=(path,), name="polly-text-remove", daemon=False
        ).start()
    except Exception:  # the thread did not start; none to be had is one cause
        try:
            asyncio.get_running_loop().run_in_executor(None, _remove, path)
        except RuntimeError:
            # One case that ends here: CPython 3.12's ``ThreadPoolExecutor``
            # queues a job before it tries to start a thread, so when only
            # that start fails the job is already in the pool's queue.
            # shortcut: once ``shutdown_default_executor()`` has begun, that
            # CPython's ``run_in_executor(None, ...)`` raises this error too,
            # and then this module does not unlink the file: it stays.
            # Upgrade if a call is found that can be cancelled that late with
            # no thread to be had.
            pass


def _remove(path: str | None) -> None:
    """Unlink ``path``; an error here must not replace the cancellation in flight."""
    if path:
        try:
            os.unlink(path)
        except Exception:
            pass
