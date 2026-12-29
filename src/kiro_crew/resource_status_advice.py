"""What the host's memory reading advises, decided once and worded once.

The model's ``[RESOURCES]`` line, the ``resource_status`` tool's guidance and the bell
notes (``notifications/resource_pressure``) advise lighter work at one level: the one the
dashboard's memory pill shows (:func:`~kiro_crew.resource_status_memory_pill.memory_pill`).
On macOS that is the kernel's own pressure level, because available memory reads low on a
small Mac that is not short of it, and at CRITICAL the room swap has left to grow. Where no
kernel level is read it is the posture.

Advice only: every gate reads :class:`~kiro_crew.resource_status.ResourceStatus` itself.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from kiro_crew.platform_compat import memory_pressure_name
from kiro_crew.resource_status_memory_pill import memory_pill
from kiro_crew.subagent_wait_reasons import MEMORY_PRESSURE_PHRASE

if TYPE_CHECKING:
    from kiro_crew.resource_status import ResourceStatus

#: What a kernel memory-pressure reading means for the user, said the same way
#: on every surface that reports it. "May": the hold's other conditions are in
#: subagent.md (*macOS: the kernel memory-pressure hold*).
PRESSURE_QUEUE_NOTE = (
    "new subagents may queue until it eases or this gateway's dedicated subagents finish"
)

TIGHT_ADVICE = (
    "Before heavy work, prefer the lighter path: run targeted tests instead of the full "
    "suite, avoid large parallel sub-agent waves, and serialize or defer memory-heavy "
    "builds/test runs. Call the resource_status tool to re-check before a heavy step."
)
CRITICAL_ADVICE = (
    "Do NOT start heavy work now (full test suites, large builds, big parallel sub-agent "
    "waves) — it may fail or destabilize other sessions on this host. Run only the lightest "
    "necessary steps, or wait for memory to free. Call the resource_status tool to re-check."
)


def advised_level(status: ResourceStatus) -> str | None:
    """``"tight"``, ``"critical"``, or None when memory is no reason for lighter work.

    ``agent.resource_critical_gb = 0`` turns the critical tier off, so the red pill a Mac
    can still draw then advises as tight.
    """
    pill = memory_pill(status)
    if pill is None:
        return None
    return pill["level"] if status.critical_gb > 0 else "tight"


def kernel_pressure_sentence(status: ResourceStatus) -> str:
    """The macOS level and what it does to new subagents; empty below WARN."""
    if not status.memory_pressure_held:
        return ""
    name = memory_pressure_name(status.memory_pressure_level)
    return f"{MEMORY_PRESSURE_PHRASE} ({name}): {PRESSURE_QUEUE_NOTE}."


def kernel_pressure_line(status: ResourceStatus) -> str:
    """The ``[RESOURCES]`` line where the macOS level decides; empty below WARN.

    WARN states the queueing alone, because a start can wait there while memory is no
    reason for lighter work. No free-memory figure: the level was not judged on one.
    """
    sentence = kernel_pressure_sentence(status)
    if not sentence:
        return ""
    level = advised_level(status)
    if level is None:
        return f"[RESOURCES] {sentence}"
    return f"[RESOURCES] {sentence} {CRITICAL_ADVICE if level == 'critical' else TIGHT_ADVICE}"


def bell_posture(status: ResourceStatus) -> str:
    """The posture the bell notes follow: the advised level where macOS reports its own.

    A tier whose GB line is 0 stays off there too, as it does for the figure.
    """
    if status.memory_pressure_level is None:
        return status.decision_posture
    level = advised_level(status)
    if level == "critical":
        return level
    return "tight" if level and status.pressure_gb > 0 else "ample"
