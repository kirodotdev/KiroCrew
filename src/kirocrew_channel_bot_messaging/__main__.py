"""``python -m kirocrew_channel_bot_messaging``: serve on loopback until stopped."""

from __future__ import annotations

import os
import sys
import threading
import time

from kirocrew_channel_bot_messaging.server import create_server

#: How often the parent is looked for.
PARENT_CHECK_S = 2.0


def exit_with_parent(expected: int | None) -> None:
    """Exit once the channel host that started this process is gone.

    *expected* is ``CHANNEL_HOST_PID``: a server whose parent is already someone
    else (the host died while it started) exits at once.
    """
    # shortcut: POSIX only (Windows keeps the old parent id after the parent dies);
    # the Slack server's owner.exit_with_parent shows the Windows handle wait.
    if sys.platform == "win32":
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


def close_to_same_user() -> None:
    """Make this process non-dumpable on Linux, or refuse to serve.

    Its environment holds every Bot's keys and the UI key, and a sandboxed chat
    shares the process table: a dumpable same-user process's ``/proc/<pid>/environ``
    is readable to it, a non-dumpable one's is not. The kernel's answer is read back
    (``PR_GET_DUMPABLE``) before anything is served, as the Slack server's
    ``owner.host_secret`` does. Elsewhere the OS sandbox is the boundary.
    """
    if sys.platform != "linux":
        return
    import ctypes

    try:
        prctl = ctypes.CDLL(None, use_errno=True).prctl
        # PR_SET_DUMPABLE (4) off, then PR_GET_DUMPABLE (3): both must answer 0.
        closed = prctl(4, 0, 0, 0, 0) == 0 and prctl(3, 0, 0, 0, 0) == 0
    except (OSError, AttributeError):
        closed = False
    if not closed:
        raise SystemExit("could not make the bot messaging server non-dumpable; not serving")


def main() -> None:
    port = int(os.environ.get("CHANNEL_PORT", "0"))
    if port <= 0:
        raise SystemExit("CHANNEL_PORT is not set")
    close_to_same_user()
    # Its database, keys and logs live in the owner's data home: this process is
    # its own, so a private umask makes everything it creates owner-only.
    os.umask(0o077)
    host_pid = os.environ.get("CHANNEL_HOST_PID", "")
    exit_with_parent(int(host_pid) if host_pid.isascii() and host_pid.isdigit() else None)
    server = create_server(dict(os.environ))
    server.run("streamable-http", host="127.0.0.1", port=port)


if __name__ == "__main__":
    main()
