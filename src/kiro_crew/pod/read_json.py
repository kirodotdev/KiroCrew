"""The JSON documents ``kirocrew pod``'s read verbs print with ``--json``.

One document per call, so a caller that drives the CLI, such as an app that manages
pods through it, parses a fixed shape instead of reading the pod runtime's internals.
Each builder only names or reads what its verb already shows; none starts, stops or
mints anything. ``ls``, ``status``, ``prune`` and ``scenarios`` already printed JSON,
and their shapes are unchanged but for the fields :func:`identity` adds to
``status``.
"""

from __future__ import annotations

from typing import Any

from kiro_crew.pod import runtime as rt
from kiro_crew.pod.config import PodConfig


def identity(cfg: PodConfig, name: str) -> dict[str, str]:
    """Where pod *name* lives: names only, no probe.

    ``unit`` is the service manager's name for the pod (the systemd unit on Linux, the
    launchd label on macOS, the scheduled task on Windows) and ``home`` its isolated
    home, so a caller reads the pod's resources and disk use without spelling either.
    """
    if rt.IS_MACOS:
        unit = rt.launchd.pod_label(cfg, name)
    elif rt.IS_WINDOWS:
        unit = rt.win_backend.task_name(cfg, name)
    else:
        unit = rt.pod_unit(cfg, name)
    return {"unit": unit, "home": str(rt.pod_home(cfg, name))}


def url(name: str, port: int) -> dict[str, Any]:
    """``pod url --json``: the base URL with the parts it is built from."""
    return {"name": name, "port": port, "base_url": f"http://127.0.0.1:{port}"}


def logs(cfg: PodConfig, name: str, lines: int) -> dict[str, Any]:
    """``pod logs --json``: the pod's last *lines* log lines as one string.

    Read whole on every backend, as ``pod up`` reads the tail of a failed boot, rather
    than streamed as the text form streams the journal.
    """
    return {"name": name, "lines": lines, "log": rt.recent_journal(cfg, name, lines)}
