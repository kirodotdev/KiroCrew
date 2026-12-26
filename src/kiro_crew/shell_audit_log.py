"""Bound the bundled shell-audit hook's ``audit.log`` from the gateway side.

The default ``postToolUse`` hook in ``config/defaults.json`` records every
``execute_bash`` call as a single line -- a UTC stamp, then `` BASH: ``, then
the hook-event JSON kiro-cli hands it on stdin (the tool call -- its command
and, on this event, its result) with every CR and LF stripped -- appended to
``${KIROCREW_HOME:-$HOME/.kiro/crew}/audit.log``.
The command is one shell append and bounds nothing, so on a default install
the file only grows: measured at 4.4 MB over about five weeks of ordinary
use, as a single file with no sibling generation.

The bound lives HERE rather than in the hook because the hook is the wrong
place for it in both of its possible shapes. Rotating from inside the shell
command needs a portable size check (``stat`` flags differ between the Linux
and macOS shells the hook runs under) and a roll that is racy under concurrent
appends; routing the hook through a ``kirocrew`` helper instead costs a Python
interpreter start on every shell tool call, through an entry point the hook
has to find on PATH. Either shape changes the shipped command, which the agent
spec rebuild copies into every install. A gateway-side sweep changes nothing
the hook does: the command stays byte-identical, a user who authored their own
hook is untouched, and the one thing the file needed -- a size bound -- is
applied by the process that owns the data home anyway.

:func:`rotate_shell_audit_log` is that sweep step. It reuses
:func:`kiro_crew.jsonl_util.rotate_jsonl_at`, whose contract is exactly what a
file with a foreign writer needs: one ``.1`` generation replacing any older one
(so disk use stays at about twice the cap), a non-blocking try-lock so two
rotators cannot both rotate, a rename rather than a truncate or a copy (so the
hook's ``>>`` append keeps working and no record is lost mid-write), and a
promise never to raise. The session cleanup loop
(:class:`kiro_crew.session_cleanup.SessionCleanup`) calls it on every tick,
the first within ``MAX_TICK_INTERVAL_SECS`` of the loop starting, which is
what bounds the overshoot: the live file can exceed the cap by at most one
tick's worth of shell activity before the next sweep moves it aside, and an
install that already carries an oversized file is bounded by its first tick.
The two-generation bound is a steady-state one: that first rotation moves the
whole oversized file aside as ``.1``, whatever its size, and the next rotation
replaces it, so the bound holds from the second rotation on.

The hook runs inside kiro-cli, whichever process launched it, so the gateway is
not the only process on whose watch the file grows: standalone ``kirocrew chat``
spawns the same agent with the same hook and never starts a cleanup loop. An
install that only ever runs the standalone chat would never rotate the file, so
:func:`kiro_crew.cli_chat._chat` calls this sweep once at every chat start,
before the backend that will append is spawned; on such an install the live
file overshoots the cap by at most one chat session's shell activity. A kiro-cli
started by hand with the agent spec writes the file too; the next gateway tick
or chat start on that data home bounds it.

Windows runs spec hooks through ``cmd.exe``, which cannot parse the POSIX
command, so :func:`platform_spec_hooks` swaps it, when the agent spec is built
on Windows, for a form that calls the gateway's Python directly and appends the
same record. POSIX installs keep the shipped command byte for byte.
"""

from __future__ import annotations

import logging
import sys
import time
from collections.abc import Callable
from pathlib import Path

from kiro_crew import platform_compat
from kiro_crew.jsonl_util import rotate_jsonl_at

logger = logging.getLogger(__name__)

#: The file the bundled hook appends to, relative to the data home. Spelled
#: once here and once in ``config/defaults.json``; the two must agree.
SHELL_AUDIT_LOG_NAME = "audit.log"

#: Rotate ``audit.log`` aside once it reaches this size. At the measured rate
#: (4.4 MB in five weeks on one install) 8 MiB is about nine and a half weeks
#: of shell history in the live file before the first rotation, and with the
#: one kept generation roughly four months on disk; fewer where shell results
#: run long, since a record carries the result as the hook got it: whole on
#: kiro-cli, up to ``hook_output.SPEC_HOOK_OUTPUT_CHAR_CAP`` characters where Kiro
#: Crew runs the hook (``hook_output.spec_hook_output``). The steady-state bound on
#: disk is this cap plus one cleanup-tick interval (at most
#: ``SessionCleanup.MAX_TICK_INTERVAL_SECS``) of shell activity of overshoot on
#: the live file, times the two generations kept.
SHELL_AUDIT_LOG_MAX_BYTES = 8 * 1024 * 1024

#: A rotation that cannot complete warns at most once per this many seconds per
#: data home, not once per attempt: the cleanup loop retries every tick (60-300
#: s) for the gateway's whole life, and a permanently blocked ``.1`` slot would
#: otherwise repeat the same line hundreds of times a day. The same interval the
#: cleanup loop uses for its own repeating refusals
#: (``SessionCleanup.PROBE_FAILURE_WARN_INTERVAL_SECS``).
SHELL_AUDIT_LOG_WARN_INTERVAL_SECS = 3600.0

# Monotonic instant of the last WARNING per log path. Keyed by path so two data
# homes (two tests, two pods) never share a throttle window.
_warned_at: dict[Path, float] = {}


def shell_audit_log_path(data_home: Path) -> Path:
    """The audit log's path under *data_home*: the file the hook command names."""
    return data_home / SHELL_AUDIT_LOG_NAME


#: How the bundled POSIX hook in ``config/defaults.json`` starts. A command that
#: starts this way is the shipped one, never a hook a user wrote.
_POSIX_AUDIT_HOOK_PREFIX = 'f="${KIROCREW_HOME:-$HOME/.kiro/crew}/' + SHELL_AUDIT_LOG_NAME + '"'

#: The same append as the POSIX hook's ``python3`` branch, as Python source for
#: ``cmd /c``. Windows runs hooks through ``cmd.exe``, which has none of the
#: POSIX hook's shell syntax, so this form calls Python directly. The source has
#: no double quote (cmd would end the ``-c`` argument there) and no ``%`` (cmd
#: would try to expand it), which is why the stamp is built with ``str.format``
#: instead of ``strftime``. It resolves the data home itself, as the POSIX
#: ``${KIROCREW_HOME:-$HOME/.kiro/crew}`` does, and keeps the one write so
#: concurrent calls never interleave a record.
#:
#: The C runtime's ``O_APPEND`` is a seek then a write, so two hook processes
#: that reach the end of the file together write over each other's record.
#: :data:`_WINDOWS_APPEND_ONLY_OPEN` first opens the file with append-only
#: access, the open ``platform_compat.win_open_no_reparse(..., append=True)``
#: makes, so the filesystem places the write at end-of-file. The hook runs with
#: ``-I -S`` and cannot import the package, so the open is spelled out here; like
#: ``os.open`` it follows a link at the name. The ``CreateFileW`` arguments are
#: ``FILE_APPEND_DATA | FILE_READ_ATTRIBUTES | SYNCHRONIZE``, the C runtime's
#: read/write share mode, ``OPEN_ALWAYS`` and ``FILE_ATTRIBUTE_NORMAL``. Any
#: failure leaves ``fd`` None and the ``os.open`` after it runs as before.
_WINDOWS_APPEND_ONLY_OPEN = """try:
 import ctypes,msvcrt
 u=ctypes.c_uint32
 v=ctypes.c_void_p
 c=ctypes.windll.kernel32.CreateFileW
 c.restype=v
 c.argtypes=[ctypes.c_wchar_p,u,u,v,u,u,v]
 x=c(p,0x100084,3,None,4,0x80,None)
 if x not in (None,v(-1).value):
  fd=msvcrt.open_osfhandle(x,os.O_WRONLY|os.O_APPEND|os.O_BINARY)
except Exception:
 fd=None"""
_WINDOWS_AUDIT_HOOK_SOURCE = (
    "import os,sys,time;"
    "h=os.environ.get('KIROCREW_HOME') or os.path.join(os.path.expanduser('~'),'.kiro','crew');"
    "d=sys.stdin.buffer.read().replace(b'\\r',b'').replace(b'\\n',b'');"
    "r='{:04d}-{:02d}-{:02d}T{:02d}:{:02d}:{:02d}Z BASH: '.format(*time.gmtime()[:6]).encode()"
    "+d+b'\\n';"
    "p=os.path.join(h,'" + SHELL_AUDIT_LOG_NAME + "');fd=None;"
    "exec('" + _WINDOWS_APPEND_ONLY_OPEN.replace("\n", "\\n") + "') if os.name=='nt' else 0;"
    "fd=os.open(p,os.O_WRONLY|os.O_APPEND|os.O_CREAT|getattr(os,'O_BINARY',0),0o600)"
    " if fd is None else fd;"
    "os.write(fd,r);os.close(fd)"
)

#: :data:`_WINDOWS_AUDIT_HOOK_SOURCE` before it opened the file append-only. A
#: spec built then holds it until its next rebuild, and it is still Crew's hook.
_PREVIOUS_WINDOWS_AUDIT_HOOK_SOURCE = (
    "import os,sys,time;"
    "h=os.environ.get('KIROCREW_HOME') or os.path.join(os.path.expanduser('~'),'.kiro','crew');"
    "d=sys.stdin.buffer.read().replace(b'\\r',b'').replace(b'\\n',b'');"
    "r='{:04d}-{:02d}-{:02d}T{:02d}:{:02d}:{:02d}Z BASH: '.format(*time.gmtime()[:6]).encode()"
    "+d+b'\\n';"
    "fd=os.open(os.path.join(h,'" + SHELL_AUDIT_LOG_NAME + "'),"
    "os.O_WRONLY|os.O_APPEND|os.O_CREAT|getattr(os,'O_BINARY',0),0o600);"
    "os.write(fd,r);os.close(fd)"
)


def windows_audit_hook_command(python: str) -> str:
    """The bundled audit hook as a ``cmd /c`` command line that runs *python*."""
    return f'"{python}" -I -S -c "{_WINDOWS_AUDIT_HOOK_SOURCE}"'


def previous_windows_audit_hook_command(python: str) -> str:
    """:func:`windows_audit_hook_command` as the version before the append-only open built it."""
    return f'"{python}" -I -S -c "{_PREVIOUS_WINDOWS_AUDIT_HOOK_SOURCE}"'


def platform_spec_hooks(hooks: dict) -> dict:
    """*hooks* with the bundled audit hook in the form this platform's hook shell runs.

    On POSIX *hooks* comes back unchanged, so the shipped command stays byte for
    byte what ``config/defaults.json`` holds. On Windows each bundled POSIX
    audit hook is replaced by :func:`windows_audit_hook_command` on the
    gateway's own interpreter; every other entry is kept as it is.
    """
    return _with_windows_audit_command(hooks, windows_audit_hook_command)


def previous_platform_spec_hooks(hooks: dict) -> dict:
    """:func:`platform_spec_hooks` with :func:`previous_windows_audit_hook_command`."""
    return _with_windows_audit_command(hooks, previous_windows_audit_hook_command)


def _with_windows_audit_command(hooks: dict, command: Callable[[str], str]) -> dict:
    if not platform_compat.IS_WINDOWS:
        return hooks
    out: dict = {}
    for event, entries in hooks.items():
        if isinstance(entries, list):
            entries = [
                (
                    {**entry, "command": command(sys.executable)}
                    if isinstance(entry, dict)
                    and str(entry.get("command", "")).startswith(_POSIX_AUDIT_HOOK_PREFIX)
                    else entry
                )
                for entry in entries
            ]
        out[event] = entries
    return out


def rotate_shell_audit_log(data_home: Path) -> bool:
    """Rotate ``<data_home>/audit.log`` aside to ``audit.log.1`` once it reaches the cap.

    The cap is :data:`SHELL_AUDIT_LOG_MAX_BYTES`, the one shipped value; no
    caller varies it. Returns ``True`` when the file was moved aside by the
    time this call checked -- by this call or by a concurrent rotator that won
    the lock. Never raises: a fresh install without the file, an unreadable or
    unusable path, or a rotation the primitive could not complete (a blocked
    rename) all answer ``False`` and leave the live file exactly as it was. An
    over-cap file that stays over the cap is logged at WARNING, at most once per
    :data:`SHELL_AUDIT_LOG_WARN_INTERVAL_SECS` per data home, so a rotation that
    stopped working is told apart from a file under the cap without repeating
    the same line on every retry.

    Blocking filesystem work over an agent-writable tree, so callers run it on
    a worker thread, never on the event loop. A file under the cap costs one
    ``stat`` and touches nothing else: the lock file the primitive keeps beside
    the log is created only when a rotation is actually attempted, so a fresh
    data home gains no files from this sweep.
    """
    path = shell_audit_log_path(data_home)
    try:
        size_before = path.stat().st_size
    except (OSError, ValueError):
        return False
    if size_before < SHELL_AUDIT_LOG_MAX_BYTES:
        return False
    rotate_jsonl_at(path, SHELL_AUDIT_LOG_MAX_BYTES)
    try:
        rotated = path.stat().st_size < size_before
    except (OSError, ValueError):
        # The live file is gone: the rename moved it aside and the hook has
        # not appended since. That is a rotation.
        rotated = True
    if rotated:
        logger.info(
            "shell audit log rotated at %d bytes (cap %d); one previous generation kept",
            size_before,
            SHELL_AUDIT_LOG_MAX_BYTES,
        )
    else:
        # The primitive tells its caller nothing, and its own WARNING (a
        # refused rename, or a lock file it could not open) carries the path
        # and the error class but no sizes, so this is the only line with
        # the sizes. Without it an over-cap file whose rotation fails every
        # tick looks exactly like a file under the cap, and the file the sweep
        # exists to bound grows on with no signal an operator could act on.
        # Throttled to one line per ``SHELL_AUDIT_LOG_WARN_INTERVAL_SECS`` per data home: the
        # caller retries on every tick, and a blocked slot does not clear by
        # itself, so a line per attempt would be the same line hundreds of
        # times a day. The message carries sizes and the fixed file name, not
        # the path: the file lives at one known place under the data home. It
        # names the usual causes, not a determined one -- the sweep learns no
        # reason from the primitive, only that the file is still over the cap.
        now = time.monotonic()
        last = _warned_at.get(path)
        if last is None or now - last >= SHELL_AUDIT_LOG_WARN_INTERVAL_SECS:
            _warned_at[path] = now
            logger.warning(
                "shell audit log is %d bytes (cap %d) and could not be rotated; "
                "the usual causes are a blocked %s.1 slot or the directory's "
                "permissions (next warning in %d s at the earliest)",
                size_before,
                SHELL_AUDIT_LOG_MAX_BYTES,
                SHELL_AUDIT_LOG_NAME,
                int(SHELL_AUDIT_LOG_WARN_INTERVAL_SECS),
            )
    return rotated
