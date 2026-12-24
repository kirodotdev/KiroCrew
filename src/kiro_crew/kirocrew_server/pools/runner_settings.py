"""What an admin sets on one runner, and what the server reads from it: pure.

A runner reports what it CAN do (``info.agent.isolations``, its facts); an admin
decides what it is OFFERED for (``runners.settings_json``) and how many leases it
holds at once (``runners.capacity``, its slots). Placement reads only the
functions here, so the rule lives in one place:

* :func:`supported_isolations`: what the runner's agent says it can run.
* :func:`offered_isolations`: the admin's choice, narrowed to what is supported;
  with no choice, the agent's primary isolation alone.
* :func:`effective_capacity`: the runner's slots.
* :func:`recommended_capacity`: a starting number from the machine's CPU and
  memory, which the portal shows beside the field and the agent registers with
  when ``--capacity`` is not given.

The isolation types a lease's commands run in, tightest first:

``container``
    A fresh container of the runner's ``--lease-image`` per command, only the
    lease's folder mounted, every capability dropped, ``no-new-privileges``.
``container_nested``
    The same container, able to run containers itself (``docker build``,
    ``docker compose``, test containers): the runner gives it a nested engine,
    Docker under Sysbox where the host has it, else rootless Podman with a
    Docker-compatible socket, or, only where the runner's operator passed
    ``--nested privileged``, Docker in a privileged container. The engine's
    storage lives in the lease's folder, so images survive between commands.
``process``
    The runner's own operating system user with a scrubbed environment: it can
    read what that user can, so the agent offers it only when it keeps no token
    on disk (``--ephemeral``) or the operator passed ``--unisolated-leases``.
"""

from __future__ import annotations

import math
from typing import Any, Mapping, Optional

ISOLATION_CONTAINER = "container"
ISOLATION_NESTED = "container_nested"
ISOLATION_PROCESS = "process"
#: Every isolation type, in the order a picker shows them.
ISOLATIONS = (ISOLATION_CONTAINER, ISOLATION_NESTED, ISOLATION_PROCESS)
CONTAINER_ISOLATIONS = frozenset({ISOLATION_CONTAINER, ISOLATION_NESTED})

#: How a container runner gives a Crew a nested engine, most contained first.
NESTED_SYSBOX = "sysbox"
NESTED_PODMAN = "podman"
NESTED_PRIVILEGED = "privileged"
NESTED_STRATEGIES = (NESTED_SYSBOX, NESTED_PODMAN, NESTED_PRIVILEGED)

#: The settings key holding the admin's offered isolations.
SETTING_ISOLATIONS = "isolations"

#: What one lease of each isolation is sized at for a recommendation: vCPUs and GB.
#: An agent's commands, a build or two; a nested lease also runs an engine and the
#: containers it starts.
LEASE_FOOTPRINT: Mapping[str, tuple[float, float]] = {
    ISOLATION_CONTAINER: (1.0, 2.0),
    ISOLATION_NESTED: (2.0, 4.0),
    ISOLATION_PROCESS: (1.0, 2.0),
}
#: Kept back for the runner host itself (its engine, the agent, the OS).
HOST_RESERVE = (1.0, 2.0)
#: The most slots a recommendation names; the server accepts up to MAX_CAPACITY.
RECOMMENDED_MAX = 64
MAX_CAPACITY = 256


def agent_info(runner_info: Mapping[str, Any]) -> Mapping[str, Any]:
    agent = runner_info.get("agent")
    return agent if isinstance(agent, Mapping) else {}


def primary_isolation(runner_info: Mapping[str, Any]) -> Optional[str]:
    """The isolation the agent was started for, the first it reports; None when unknown."""
    listed = agent_info(runner_info).get("isolations")
    if not isinstance(listed, list):
        return None
    return next((x for x in listed if x in ISOLATIONS), None)


def supported_isolations(runner_info: Mapping[str, Any]) -> Optional[tuple[str, ...]]:
    """What the runner's agent can run, in :data:`ISOLATIONS` order; None when unknown."""
    raw = agent_info(runner_info).get("isolations")
    if not isinstance(raw, list):
        return None
    named = {x for x in raw if x in ISOLATIONS}
    return tuple(i for i in ISOLATIONS if i in named)


def nested_strategy(runner_info: Mapping[str, Any]) -> str:
    """How the runner nests an engine for ``container_nested``; ``""`` when it cannot."""
    value = agent_info(runner_info).get("nested")
    return value if value in NESTED_STRATEGIES else ""


def chosen_isolations(settings: Mapping[str, Any]) -> Optional[tuple[str, ...]]:
    raw = settings.get(SETTING_ISOLATIONS)
    if not isinstance(raw, list):
        return None
    named = {x for x in raw if x in ISOLATIONS}
    return tuple(i for i in ISOLATIONS if i in named)


def offered_isolations(
    runner_info: Mapping[str, Any], settings: Mapping[str, Any]
) -> tuple[str, ...]:
    """The isolations placement may put on this runner.

    The admin's choice, narrowed to what the agent supports; with no choice,
    the agent's primary isolation. A runner whose agent has not said what it
    supports takes the admin's choice, or any isolation.
    """
    supported = supported_isolations(runner_info)
    chosen = chosen_isolations(settings)
    if chosen is None:
        primary = primary_isolation(runner_info)
        if primary:
            return (primary,)
        return supported if supported is not None else ISOLATIONS
    if supported is None:
        return chosen
    return tuple(i for i in chosen if i in supported)


def effective_capacity(capacity: int, offered: tuple[str, ...]) -> int:
    """Leases the runner holds at once (``offered`` kept for a future per-isolation cap)."""
    del offered
    return max(1, int(capacity))


def _number(value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0.0
    return float(value) if math.isfinite(value) else 0.0


def recommended_capacity(facts: Mapping[str, Any], isolations: tuple[str, ...]) -> Optional[int]:
    """Slots for a machine with these facts, offered for these isolations.

    The machine less :data:`HOST_RESERVE`, divided by the largest
    :data:`LEASE_FOOTPRINT` among the isolations offered, the smaller of the CPU
    and the memory answer; at least 1. None when the facts name no CPU or memory.
    """
    cpu = _number(facts.get("cpu"))
    memory = _number(facts.get("memory_gb"))
    if cpu <= 0 or memory <= 0:
        return None
    kinds = [i for i in isolations if i in LEASE_FOOTPRINT] or [ISOLATION_CONTAINER]
    per_cpu = max(LEASE_FOOTPRINT[i][0] for i in kinds)
    per_memory = max(LEASE_FOOTPRINT[i][1] for i in kinds)
    by_cpu = math.floor(max(0.0, cpu - HOST_RESERVE[0]) / per_cpu)
    by_memory = math.floor(max(0.0, memory - HOST_RESERVE[1]) / per_memory)
    return max(1, min(by_cpu, by_memory, RECOMMENDED_MAX))


class RunnerSettingsError(Exception):
    """A runner setting an admin may not save; ``field`` names it."""

    def __init__(self, field: str, message: str) -> None:
        super().__init__(message)
        self.field = field


def check_isolations(raw: object, runner_info: Mapping[str, Any]) -> tuple[str, ...]:
    """The admin's isolation list, checked against what the runner supports."""
    if not isinstance(raw, list) or not raw:
        raise RunnerSettingsError("isolations", "name at least one isolation type")
    unknown = [x for x in raw if x not in ISOLATIONS]
    if unknown:
        raise RunnerSettingsError("isolations", f"must be among {', '.join(ISOLATIONS)}")
    supported = supported_isolations(runner_info)
    if supported is not None:
        missing = [x for x in raw if x not in supported]
        if missing:
            raise RunnerSettingsError(
                "isolations",
                f"this runner cannot run {', '.join(sorted(set(missing)))}; it supports "
                + (", ".join(supported) or "nothing"),
            )
    named = set(raw)
    return tuple(i for i in ISOLATIONS if i in named)
