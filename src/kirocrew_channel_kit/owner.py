"""One server per state directory, and none outliving the gateway that started it.

Two servers on one state directory would each journal and ack Slack events the
other never sees, and overwrite each other's inbox. So a server holds an exclusive
lock on ``<state dir>/server.lock`` for its whole life and refuses to start while
another holds it; the host retries with back-off. And a server whose parent (the
gateway's channel host) is gone exits, so a gateway killed without its children
leaves none behind to hold that lock.
"""

from __future__ import annotations

import os
import secrets
import sys
import threading
import time
from pathlib import Path
from typing import IO

#: How often the parent is looked for.
PARENT_CHECK_S = 2.0


def open_state(path: Path, flags: int, mode: str) -> IO[bytes]:
    """A state file opened without following a link at *path* (owner-only if created).

    The server runs outside the agents' sandbox, and an agent can write in the data
    home: a link it plants at a state path must not turn a read, a write or a
    truncate onto a file it picked.
    """
    # shortcut: Windows has no O_NOFOLLOW; there the open follows a link.
    flags |= getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    return os.fdopen(os.open(path, flags, 0o600), mode)


def read_state(path: Path) -> bytes:
    """A state file's bytes, refusing a link at *path* (``OSError``, as when missing)."""
    with open_state(path, os.O_RDONLY, "rb") as fh:
        return fh.read()


def hold_state_dir(state_dir: Path) -> IO[bytes]:
    """Take the state directory's lock, or exit when another server holds it.

    The returned file must stay open: closing it (or exiting) releases the lock.
    """
    state_dir.mkdir(parents=True, exist_ok=True)
    # Held for the process life.
    fh = open_state(state_dir / "server.lock", os.O_RDWR | os.O_CREAT | os.O_APPEND, "a+b")
    try:
        if sys.platform == "win32":
            import msvcrt

            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        fh.close()
        raise SystemExit(f"another channel server holds {state_dir}; not starting a second")
    return fh


#: The environment name of the descriptor the host passed for the secret (on Windows a
#: handle).
PROOF_FD_ENV = "CHANNEL_PROOF_FD"
#: The secret's length, as the host reads it (``channel_host.shim.SECRET_BYTES``).
#: Spelled here too so this module, which runs first, imports nothing of the host's.
SECRET_BYTES = 32


def _proof_fd() -> int | None:
    """The host's descriptor, forgotten by the environment; None when it passed none."""
    raw = os.environ.pop(PROOF_FD_ENV, "")
    if not raw.isdigit():
        return None
    if sys.platform != "win32":
        return int(raw)
    import msvcrt

    try:
        # Nothing this process starts inherits it, not even before it is closed.
        os.set_handle_inheritable(int(raw), False)
        return msvcrt.open_osfhandle(int(raw), os.O_WRONLY)
    except OSError:
        return None


def close_proof_fd() -> None:
    """Close the host's descriptor unused: this process hands over no secret."""
    fd = _proof_fd()
    if fd is not None:
        try:
            os.close(fd)
        except OSError:
            pass


def host_secret() -> bytes:
    """Make this process's secret and hand it to the host; empty when it may hold none.

    The host passes one end of a private channel (``CHANNEL_PROOF_FD``,
    ``kiro_crew.channel_host.proof_channel``). On Linux this process first closes its
    memory and descriptors to other processes of its own user (a sandboxed chat shares
    the process table), and makes a secret only when the kernel confirms that. macOS and
    Windows give a process no such switch, so there a program that reads this process's
    memory is not kept out (``docs/system-specs/modules/channel-host.md`` says what each
    system's proof covers). The secret is written once and the descriptor closed, so
    nothing this process starts later inherits it. The secret stays
    in memory: never logged, saved or put in an answer. Under it the server
    vouches for each events answer the host asks it to (``kirocrew_channel_kit.events``).
    """
    fd = _proof_fd()
    if fd is None:
        return b""
    try:
        if sys.platform == "linux":
            import ctypes

            prctl = ctypes.CDLL(None, use_errno=True).prctl
            # PR_SET_DUMPABLE off, then PR_GET_DUMPABLE read back: both must answer 0.
            if prctl(4, 0, 0, 0, 0) != 0 or prctl(3, 0, 0, 0, 0) != 0:
                return b""
        secret = secrets.token_bytes(SECRET_BYTES)
        if os.write(fd, secret) != SECRET_BYTES:
            return b""
        return secret
    except (OSError, AttributeError):
        return b""
    finally:
        try:
            os.close(fd)
        except OSError:
            pass


def exit_with_parent(expected: int | None = None) -> None:
    """Exit once the process that started this one is gone.

    POSIX notices the re-parenting; Windows waits on a handle to the parent.

    *expected* is the host's pid (``CHANNEL_HOST_PID``): a server whose parent is
    already someone else (the host died while it started) exits at once, before it
    takes the state-directory lock.
    """
    if sys.platform == "win32":
        # Windows keeps the old parent id after the parent dies, so the watch waits
        # on a handle to the parent itself, taken now while the id still names it.
        _exit_with_windows_parent(expected if expected is not None else os.getppid())
        return
    parent = os.getppid()
    if expected is not None and parent != expected:
        os._exit(0)

    def watch() -> None:
        while True:
            time.sleep(PARENT_CHECK_S)
            if os.getppid() != parent:
                os._exit(0)

    threading.Thread(target=watch, name="parent-watch", daemon=True).start()


def _exit_with_windows_parent(parent: int) -> None:
    import ctypes
    from ctypes import wintypes

    from kiro_crew.windows_parent_identity import (
        PROCESS_QUERY_LIMITED_INFORMATION,
        started_this_process,
    )

    synchronize, infinite = 0x00100000, 0xFFFFFFFF
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel32.CloseHandle.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    kernel32.WaitForSingleObject.restype = wintypes.DWORD
    kernel32.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)

    # Opened before it is checked, so the id cannot pass to another process between.
    handle = kernel32.OpenProcess(synchronize | PROCESS_QUERY_LIMITED_INFORMATION, False, parent)
    if not handle:
        os._exit(0)  # the parent is already gone
        return
    # The host started this process, or the venv launcher running it (its parent).
    if not started_this_process(kernel32, handle, os.getppid()):
        kernel32.CloseHandle(handle)
        os._exit(0)  # the host is gone and its id names another process
        return

    def watch() -> None:
        kernel32.WaitForSingleObject(handle, infinite)
        os._exit(0)

    threading.Thread(target=watch, name="parent-watch", daemon=True).start()
