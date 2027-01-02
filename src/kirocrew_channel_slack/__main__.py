"""``python -m kirocrew_channel_slack``: serve on loopback until stopped.

A platform wheel carries the Rust build of this server at ``bin/kirocrew-channel-slack``
beside this file (``scripts/kas_platform_wheel.py``). When an entry's ``env`` sets
``SLACK_RUST_SERVER=1`` and the binary is there, this process becomes it: the same
environment, tools, queue and state files, in a few MB instead of about 70. Otherwise
(the default, the pure wheel, Windows, a source checkout) the Python server below runs.
"""

from __future__ import annotations

import contextlib
import os
import sys
from collections.abc import Mapping
from pathlib import Path

from kirocrew_channel_kit.owner import (
    close_proof_fd,
    exit_with_parent,
    hold_state_dir,
    host_secret,
)

#: Where a platform wheel puts the Rust build, relative to this package.
BUNDLED_BINARY = Path(__file__).resolve().parent / "bin" / "kirocrew-channel-slack"


def bundled_binary(env: Mapping[str, str] | None = None) -> Path | None:
    """The Rust build to run in place of this server, or None to run Python.

    *env* is the environment this process starts with (``os.environ`` by default);
    the channel host asks it of the environment it starts the server with."""
    # shortcut: opt-in until the bundled build has run against real Slack on each
    # platform wheel (macOS and manylinux); make it the default once it has.
    env = os.environ if env is None else env
    if os.name != "posix" or env.get("SLACK_RUST_SERVER") != "1":
        return None
    if env.get("CHANNEL_LISTEN"):
        # The Rust build reads the sender lists only, which a bot under listening
        # rules keeps empty: it would hear nobody.
        return None
    if BUNDLED_BINARY.is_file() and os.access(BUNDLED_BINARY, os.X_OK):
        return BUNDLED_BINARY
    return None


def main() -> None:
    binary = bundled_binary()
    if binary is not None:
        # shortcut: the Rust build writes no status.json, so its row reads Connected
        # whatever Slack does; give slack-rs the file before it leaves opt-in. Until then
        # the file a Python run left is deleted here, since no file is no word for Slack
        # (POSIX only, where a delete works while the Bots page reads the file).
        if os.environ.get("CHANNEL_STATE_DIR"):
            from kirocrew_channel_slack.status import STATUS_FILE

            state_dir = Path(os.environ["CHANNEL_STATE_DIR"])
            # Only while no server holds the folder: a running one keeps its own word.
            with hold_state_dir(state_dir), contextlib.suppress(FileNotFoundError):
                (state_dir / STATUS_FILE).unlink()
        # shortcut: the Rust build hands the host no secret, so no message it
        # brings is the owner's; give it the hand-over to change that.
        close_proof_fd()
        sys.stdout.flush()
        sys.stderr.flush()
        os.execv(binary, [str(binary)])  # never returns on success

    # First, before the imports below take their time: the host waits for it.
    secret = host_secret()
    from kirocrew_channel_slack.server import create_server, quiet_sdk_log

    quiet_sdk_log()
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
    # The token now lives in the API client only; nothing this process starts inherits it.
    os.environ.pop("SLACK_BOT_TOKEN", None)
    os.environ.pop("SLACK_APP_TOKEN", None)
    try:
        server.run("streamable-http", host="127.0.0.1", port=port)
    finally:
        if lock is not None:
            lock.close()


if __name__ == "__main__":
    main()
