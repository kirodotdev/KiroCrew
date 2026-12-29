"""``python -m kirocrew_channel_bot_messaging``: serve on loopback until stopped."""

from __future__ import annotations

import os
import sys

from kirocrew_channel_bot_messaging.server import create_server

# The Slack server's watch: on Windows it waits on a handle to the host, so a
# gateway that dies there leaves no second server on bot_messaging.db either.
from kirocrew_channel_kit.owner import exit_with_parent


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
    # 0 asks the OS for a free port, which the "Uvicorn running on" line then
    # names: a caller that reads it has no window between picking and binding.
    port = int(os.environ.get("CHANNEL_PORT") or "-1")
    if port < 0:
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
