"""The one place that takes a sub-agent run off a process it has left."""

from __future__ import annotations

from typing import Any


def forget_run_pid(info: Any) -> None:
    """Clear the pid of a process *info*'s run has left; its next start records its own."""
    info._pid = None
