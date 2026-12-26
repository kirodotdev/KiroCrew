"""The stdout drain of a cloud port-forward child.

:func:`kiro_crew.cloud.ssm.open_port_forward` pipes the child's stdout only when
the caller asks to capture it, and this drain then reads it for the child's whole
life: the plugin logs a line per connection, and a pipe nobody reads blocks the
writer once the OS buffer fills. A caller reads two things back: the most recent
output, where the plugin's close notice lands, and whether the plugin reported
that it opened the forward's local port.

session-manager-plugin opens its local listener only after its session handshake,
then prints ``Port <port> opened for sessionId <id>.``. Until that line, a listener
answering the port may belong to another process, so the dashboard tunnel and the
sign-in callback tunnel count a forward as ready only after it.
"""

from __future__ import annotations

import contextlib
import subprocess
import threading
from typing import Optional

#: Bound on the captured port-forward stdout. Only a short close notice is ever
#: read back; the cap keeps a chatty plugin from growing the buffer without bound
#: over a long-lived tunnel.
MAX_FORWARD_STDOUT = 8192
#: Most bytes one drain read takes. A read returns what the pipe holds now, so a
#: line the plugin wrote is seen at once, not when a whole chunk has piled up.
FORWARD_STDOUT_READ_CHUNK = 4096


def start_stdout_drain(proc: subprocess.Popen, local_port: int) -> None:
    """Drain *proc*'s piped stdout for its whole life into a bounded buffer.

    Attaches a ``stdout_buf`` attribute (``list[str]`` holding at most one entry,
    the most recent ``MAX_FORWARD_STDOUT`` characters) that a close-reason reader
    can inspect after the child exits, and a ``stdout_drain`` attribute holding
    the daemon thread so a reader can join it once the child has exited (the pipe
    reaches EOF and the drain returns) rather than guess at a wait. A daemon
    thread reads so the OS pipe buffer never fills — the deadlock the DEVNULL
    default avoids — and because it is a daemon it never keeps the interpreter
    alive. Decoding is lossy-by-design (``"replace"``): a split multi-byte
    sequence must not raise in a thread whose failure nobody observes.

    It also attaches ``port_opened``, an event set once a whole line of output
    starts with ``Port <local_port> opened for sessionId ``, the line the plugin
    prints after binding *local_port*. The line may arrive split across reads.
    The event stays set when the buffer rolls the line out, and a line naming
    another port (``55990`` for ``5599``) does not set it.
    """
    stdout = proc.stdout
    if stdout is None:  # pragma: no cover - PIPE was requested
        return
    buf: list[str] = [""]
    opened = threading.Event()
    report = f"Port {local_port} opened for sessionId "
    # Expose the shared buffer on the process so a later reader (see
    # cloud.connect._port_forward_error) can pull the captured notice out.
    proc.stdout_buf = buf  # type: ignore[attr-defined]
    proc.port_opened = opened  # type: ignore[attr-defined]

    def _drain() -> None:
        line = ""  # the start of the unfinished line, never longer than the report
        try:
            while True:
                # read1, not read: read waits for a whole chunk or EOF.
                chunk = stdout.read1(FORWARD_STDOUT_READ_CHUNK)  # type: ignore[attr-defined]
                if not chunk:
                    return
                text = chunk.decode("utf-8", "replace")
                buf[0] = (buf[0] + text)[-MAX_FORWARD_STDOUT:]
                *done, line = (line + text).split("\n")
                if any(d.startswith(report) for d in done):
                    opened.set()
                line = line[: len(report)]
        except Exception:  # noqa: BLE001 - a background drain must never raise
            return
        finally:
            with contextlib.suppress(Exception):
                stdout.close()

    thread = threading.Thread(target=_drain, name="ssm-forward-stdout-drain", daemon=True)
    # Expose the thread so a reader can join it once the child has exited (EOF on
    # the pipe ends the drain), rather than guessing at how long it needs.
    proc.stdout_drain = thread  # type: ignore[attr-defined]
    thread.start()


def port_opened(proc: Optional[subprocess.Popen]) -> threading.Event:
    """The event the drain sets once *proc*'s plugin reported opening its port.

    A forward with no drain gets an event that is never set, so a caller that
    waits for it refuses the forward instead of trusting whoever answers the port.
    """
    event = getattr(proc, "port_opened", None)
    return event if isinstance(event, threading.Event) else threading.Event()
