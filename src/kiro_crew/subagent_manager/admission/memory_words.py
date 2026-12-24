"""What the spawn gate says about a start the memory floor holds.

A start that does not fit now waits, and :func:`floor_wait_words` words that wait. On a
runner, which may be small and has nothing else to close, one that needs more than the
whole runner has never fits: :func:`never_fits_error` words its refusal.

These are plain functions: ``admission/gate.py`` calls them and keeps every write.
"""

from __future__ import annotations

from typing import Any

#: The refusal code of a start that needs more memory than its runner has.
MEMORY_NEVER_FITS_CODE = "memory_never_fits"


def floor_wait_words(
    cause: str, *, avail_gb: float, min_gb: float
) -> tuple[str, str, dict[str, Any]]:
    """``(note, detail, label)`` for a start held at the bar *min_gb*.

    *note* says why nothing was measured, "" when *avail_gb* is a measurement;
    *detail* is the sentence the caller reads; *label* rides on ``subagent_queued``.
    """
    from kiro_crew.subagent import (
        MEMORY_CAUSE_CGROUP_USAGE_UNREADABLE,
        MEMORY_CAUSE_READ_UNANSWERED,
        QUEUED_REASON_LOW_MEMORY,
        SpawnAdmissionCoordinator,
    )

    lane_held = cause == SpawnAdmissionCoordinator.MEMORY_CAUSE_LANE_SHARE
    note = {
        MEMORY_CAUSE_CGROUP_USAGE_UNREADABLE: (
            "memory headroom unknown: a finite cgroup memory limit is set but its "
            "usage is unreadable; restore read access to memory.current / "
            "memory.usage_in_bytes"
        ),
        MEMORY_CAUSE_READ_UNANSWERED: (
            "memory headroom unknown: the host memory reading did not answer in time"
        ),
        SpawnAdmissionCoordinator.MEMORY_CAUSE_LANE_SHARE: (
            "waiting for memory: subagents of another chat are waiting for memory "
            "and this chat already runs its share"
        ),
    }.get(cause, "")
    if lane_held:
        detail = note
    elif note:
        detail = f"{note}; need {min_gb:.1f} GB"
    else:
        detail = (
            f"low memory: {avail_gb:.1f} GB free, needs {min_gb:.1f} GB; "
            "close other apps to free some"
        )
    headroom_unknown = cause in (
        MEMORY_CAUSE_CGROUP_USAGE_UNREADABLE,
        MEMORY_CAUSE_READ_UNANSWERED,
    )
    label = {
        "reason": QUEUED_REASON_LOW_MEMORY,
        # No figure when nothing was read: -1 is not an amount. An unreadable cgroup
        # usage file reads as 0, which is not an amount either. Both name their cause,
        # so the chip says free memory is unknown, or that the reading did not answer,
        # instead of naming a shortage nothing measured. A start the lane share holds
        # names no bar either: the bar is not what holds it, so the UI says "waiting
        # for memory" figure-less.
        **(
            {"available_gb": round(float(avail_gb), 2)}
            if avail_gb >= 0 and not headroom_unknown
            else {}
        ),
        **({} if lane_held else {"required_gb": round(float(min_gb), 2)}),
        **({"cause": cause} if headroom_unknown else {}),
    }
    return note, detail, label


def never_fits_error(total_gb: float, alone_gb: float) -> str:
    """Why a start that needs *alone_gb* free can never begin on this runner.

    "" when it can, and always outside a runner lease's own gateway: anywhere else the
    start waits, whatever the machine has.

    *alone_gb* is the bar with nothing else starting: the floor plus this start's own
    price. *total_gb* is all the memory agents here can have
    (``spawn_memory_total_gb``), negative when unknown, and an unknown total refuses
    nothing.
    """
    from kiro_crew.connected_servers.hosted_sessions import HOSTED

    # Only a gateway inside a runner's lease holds one.
    if not HOSTED or total_gb < 0 or alone_gb <= total_gb:
        return ""
    elsewhere = (
        " To run it in a cloud sandbox of its own, start a session with session_create "
        "and fork_sandbox: true."
        if any(hosted.copies for hosted in HOSTED.values())
        else ""
    )
    return (
        f"spawn refused: a sub-agent runs on this chat's runner, which has {total_gb:.1f} GB of "
        f"memory in all, and needs {alone_gb:.1f} GB free to start, so it can never "
        f"start here. Do the task in this session.{elsewhere}"
    )


__all__ = ["MEMORY_NEVER_FITS_CODE", "floor_wait_words", "never_fits_error"]
