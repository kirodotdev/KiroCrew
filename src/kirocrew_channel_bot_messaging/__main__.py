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


def main() -> None:
    port = int(os.environ.get("CHANNEL_PORT", "0"))
    if port <= 0:
        raise SystemExit("CHANNEL_PORT is not set")
    host_pid = os.environ.get("CHANNEL_HOST_PID", "")
    exit_with_parent(int(host_pid) if host_pid.isascii() and host_pid.isdigit() else None)
    server = create_server(dict(os.environ))
    server.run("streamable-http", host="127.0.0.1", port=port)


if __name__ == "__main__":
    main()
