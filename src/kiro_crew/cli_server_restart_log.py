"""``kirocrew restart``: the ``gateway.log`` lines relayed when the replacement dies.

Split out of ``kiro_crew.cli_server``, which stays the import path and the patch target: every
name here is reached as ``kiro_crew.cli_server.<name>``, and a patch through that facade
reaches this module (``kiro_crew._facade_mirror``). Nothing here imports the facade.
"""

from __future__ import annotations

import os
from pathlib import Path

from kiro_crew.config.loader import config_dir

#: How much of a dead replacement's gateway.log a restart relays to the terminal.
#: A boot refusal (persistence preflight, signing-key preflight or its deadline, no
#: worker thread, a truncated key) writes its reason and repair steps in a handful of
#: lines just before the exit, so the tail is what carries the diagnosis.
_RESTART_LOG_RELAY_LINES = 20


_RESTART_LOG_RELAY_BYTES = 16 * 1024


_RESTART_LOG_RELAY_LINE_CHARS = 400


#: Where gateway.log stood before a spawn: ``(st_dev, st_ino, size)``, with
#: ``st_dev``/``st_ino`` ``None`` when there was no file yet.
_GatewayLogMark = tuple[int | None, int | None, int]


def _gateway_log_mark() -> _GatewayLogMark | None:
    """Record which file gateway.log is and how long it is, before a replacement spawns.

    The replacement rotates a non-empty gateway.log to gateway.log.prev once it holds
    the gateway lock (``cli_logging._start_gateway_log_after_lock``) and writes
    everything after that into a fresh file, so
    a size alone cannot say where its output starts: the identity says whether the file
    read later is still the one measured here. ``None`` when gateway.log cannot be
    stat'ed, which makes the relay print nothing rather than an older gateway's lines
    passed off as the replacement's.
    """
    try:
        st = (config_dir() / "gateway.log").stat()
    except FileNotFoundError:
        return (None, None, 0)
    except OSError:
        return None
    return (st.st_dev, st.st_ino, st.st_size)


def _read_log_tail(path: Path, start: int) -> tuple[bytes, bool]:
    """Return *path*'s bytes from *start*, at most the final relay cap, and whether cut."""
    with open(path, "rb") as fh:
        end = fh.seek(0, os.SEEK_END)
        if end <= start:
            return b"", False
        begin = max(start, end - _RESTART_LOG_RELAY_BYTES)
        fh.seek(begin)
        return fh.read(end - begin), begin > start


def _gateway_log_lines_since(mark: _GatewayLogMark | None) -> list[str]:
    """Return the last lines a dead replacement wrote to gateway.log after *mark*.

    When gateway.log is still the file *mark* measured, only the bytes past its size
    are read. When the replacement rotated it, its output is whatever it wrote to the
    old file before the rotation (now gateway.log.prev, read past the mark's size when
    that file is the one measured) followed by the whole fresh gateway.log. Nothing from
    an earlier gateway is shown. At most the final ``_RESTART_LOG_RELAY_BYTES`` are kept
    and the final ``_RESTART_LOG_RELAY_LINES`` non-blank lines returned. Each line is
    reduced to printable characters and capped, because log text can quote values
    another process chose and must not drive the operator's terminal. Any read error
    yields an empty list: the caller already points at ``kirocrew logs -f``.
    """
    if mark is None:
        return []
    dev, ino, size = mark
    log_file = config_dir() / "gateway.log"
    prev_log = log_file.with_suffix(".log.prev")

    def _same(path: Path) -> bool:
        if ino is None:
            return False
        try:
            st = path.stat()
        except OSError:
            return False
        return (st.st_dev, st.st_ino) == (dev, ino)

    segments: list[tuple[Path, int]]
    if _same(log_file):
        segments = [(log_file, size)]
    else:
        segments = [(prev_log, size)] if _same(prev_log) else []
        segments.append((log_file, 0))
    data = b""
    cut = False
    try:
        for path, start in segments:
            try:
                chunk, chunk_cut = _read_log_tail(path, start)
            except FileNotFoundError:
                continue
            if chunk_cut:
                data, cut = chunk, True
            else:
                data += chunk
    except OSError:
        return []
    if len(data) > _RESTART_LOG_RELAY_BYTES:
        data, cut = data[-_RESTART_LOG_RELAY_BYTES:], True
    lines = data.decode("utf-8", errors="replace").splitlines()
    if cut and lines:
        lines = lines[1:]  # the first line was cut mid-way by the byte cap
    safe = [
        "".join(ch for ch in line if ch.isprintable())[:_RESTART_LOG_RELAY_LINE_CHARS]
        for line in lines
    ]
    return [line for line in safe if line.strip()][-_RESTART_LOG_RELAY_LINES:]
