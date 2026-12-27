"""Whether each running gateway takes the registry's cross-process file lock.

``InstancesRegistry`` mutations hold an advisory lock on ``instances.json.lock``,
but only code that has that lock takes it. A gateway started before the lock
existed, and still running after the package was upgraded, writes the registry
with its thread lock alone, so a CLI write interleaved with its hint write is
lost. A gateway that does take the lock says so here: at boot it writes
``run/gateway-<port>.registry-lock`` naming its own pid and start identity
(:func:`write_record`). The CLI writes the registry only when every live gateway
of this data home carries such a record (:func:`gateways_without_lock`).

The record is bound to the process by the same start identity the pid sidecar
carries (``run_marker.pid_start_token``), so a record a crashed gateway left
behind never vouches for a later process on the same pid. It lives in the
owner-only ``run/`` directory beside the pid sidecar it is read against.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path

from kiro_crew.atomic_write import atomic_write, read_bytes_with_retry
from kiro_crew.config.paths import config_dir
from kiro_crew.instances import run_marker

logger = logging.getLogger(__name__)

_SUFFIX = ".registry-lock"
_PID_GLOB = run_marker.pid_file_name(0).replace("0", "*", 1)
_MAX_RECORD_BYTES = 256


def record_path(port: int) -> Path:
    """Where the gateway serving *port* says it takes the registry file lock."""
    return config_dir() / run_marker.RUN_DIR_NAME / f"gateway-{int(port)}{_SUFFIX}"


def _record_for(pid: int, token: str) -> str:
    return f"{pid} {token}\n"


def write_record(port: int) -> None:
    """Best-effort: record that this process takes the registry file lock.

    Called by the gateway at boot, beside its pid record. A failure only means
    the CLI refuses registry writes until the gateway restarts, so it is logged
    and never raised.
    """
    pid = os.getpid()
    token = run_marker.pid_start_token(pid)
    if not token:
        logger.info("No start identity for pid %s: not writing the registry-lock record", pid)
        return
    try:
        atomic_write(record_path(port), _record_for(pid, token), mode=0o600)
    except Exception as exc:  # best-effort, like the pid record beside it
        logger.warning("Could not write the registry-lock record for port %s: %s", port, exc)


def _read_record(port: int) -> str:
    try:
        blob = read_bytes_with_retry(record_path(port), max_bytes=_MAX_RECORD_BYTES)
    except (OSError, ValueError):
        return ""
    return blob.decode("ascii", errors="replace")


def gateways_without_lock() -> list[int]:
    """Pids of the live gateways of this data home that do not take the file lock.

    A gateway is live when its pid sidecar's start identity still matches the
    process holding that pid. A sidecar with no start identity cannot be proven
    live and is skipped, as every other reader of it does.
    """
    run_dir = config_dir() / run_marker.RUN_DIR_NAME
    try:
        pid_files = sorted(p for p in run_dir.glob(_PID_GLOB) if p.is_file())
    except OSError:
        return []
    stale: list[int] = []
    for path in pid_files:
        stem = path.name[: -len(path.suffix)] if path.suffix else path.name
        port_text = stem.rsplit("-", 1)[-1]
        if not port_text.isdigit():
            continue
        record = run_marker.read_pid_record_path(path)
        if record is None:
            continue
        pid, token = record
        if not token or run_marker.pid_start_token(pid) != token:
            continue
        if _read_record(int(port_text)) != _record_for(pid, token):
            stale.append(pid)
    return stale
