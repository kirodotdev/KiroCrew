"""``python -m kirocrew_channel_wecom``: serve on loopback until stopped."""

from __future__ import annotations

import os
from pathlib import Path

from kirocrew_channel_kit.owner import exit_with_parent, hold_state_dir, host_secret


def main() -> None:
    # First, before the imports below take their time: the host waits for it.
    secret = host_secret()
    from kirocrew_channel_wecom.server import client_log, create_server

    client_log()

    port = int(os.environ.get("CHANNEL_PORT", "0"))
    if port <= 0:
        raise SystemExit("CHANNEL_PORT is not set")
    host_pid = os.environ.get("CHANNEL_HOST_PID", "")
    exit_with_parent(int(host_pid) if host_pid.isdigit() else None)
    lock = (
        hold_state_dir(Path(os.environ["CHANNEL_STATE_DIR"]))
        if os.environ.get("CHANNEL_STATE_DIR")
        else None
    )
    server = create_server(dict(os.environ), secret)
    # The secret now lives in the client only; nothing this process starts inherits it.
    os.environ.pop("WECOM_BOT_SECRET", None)
    try:
        server.run("streamable-http", host="127.0.0.1", port=port)
    finally:
        if lock is not None:
            lock.close()


if __name__ == "__main__":
    main()
