"""Who still runs an installed KAS engine, for the refusal of ``kirocrew kas remove``.

With the runtime fabric on, one engine process serves up to 64 chats, so "stop that
session" does not free the engine's files. Closing the process to new chats frees nothing
either: the gateway's next engine starts from the same version. Fabric-only.
"""

from __future__ import annotations

from pathlib import Path

from kiro_crew import platform_compat
from kiro_crew.session_pid_orphan_scan import tracked_session_roots
from kiro_crew.session_pid_sig import read_session_pid_mapping


def sessions_on(home: Path) -> int:
    """How many sessions this data home's gateways have on engines under *home*.

    Counted over the runtimes the gateways recorded whose program file is under *home*.
    Only Windows refuses to rename a running engine's folder, and only there is that file
    read; 0 elsewhere, when nothing can be read, and when one of them has no count.
    """
    root = str(home.resolve()).lower()
    count = 0
    for pid in tracked_session_roots() or {}:
        start = platform_compat.get_process_start_id(pid)
        image = platform_compat.windows_process_image_path(pid, start) if start else None
        if image and root in (str(parent).lower() for parent in Path(image).parents):
            tenants = read_session_pid_mapping(pid).tenant_count
            if not tenants:
                return 0  # starting, or not recorded: no total can be named
            count += tenants
    return count


def in_use_hint(home: Path) -> str:
    """What to do about an engine folder that cannot be moved, as the end of the refusal."""
    try:
        count = sessions_on(home)
    except Exception:  # noqa: BLE001 - the advice stands without the number
        count = 0
    stop = "stop Kiro Crew (`kirocrew stop`) and retry"
    if count:
        return (
            f"{count} open chat(s) or background session(s) share a running engine of this "
            f"version; {stop}"
        )
    return f"if chats share a running engine of this version, {stop}"
