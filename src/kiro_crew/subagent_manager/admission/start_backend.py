"""The backend a spawn starts on and main's sub-agent cap for a start on it: two plain
readings, taking no ``self``, that ``admission.fairness`` and ``run_lifecycle`` import. Not a
``_GateMixin`` owner: nothing here is bound on the gate facade. Each function imports every
name it uses inside its body.
"""

from __future__ import annotations

from typing import Any


def spawn_backend(execution: Any, backend: str | None) -> str | None:
    """The backend a spawn starts on (``mate_worker.subagent_start_backend``), for the
    lifts it is judged by (``limits_off.arriving``). *execution* is its record or a
    queued row's stored form; ``None`` when unreadable, which keeps main's limits."""
    from kiro_crew.config import live
    from kiro_crew.execution_context import execution_from_record
    from kiro_crew.mate_worker import subagent_start_backend

    try:
        record = isinstance(execution, dict)
        stored = {"execution_context": execution}  # a queued row's ``to_record`` payload
        execution = execution_from_record(stored, required=False) if record else execution
        return subagent_start_backend(live.adopted(), execution, backend)
    except Exception:  # noqa: BLE001 - an unknown backend keeps main's limits
        return None


def main_cap(start_backend: str | None) -> int | None:
    """Main's sub-agent cap for a start on *start_backend* (:func:`spawn_backend`): the cap
    judged under its arrival, so a start off a sharing backend meets main's 32 where the
    gateway's raised one is 64. ``None`` where only the gateway's own cap holds, as before:
    a start on the sharing backend (KAS), a count the operator lifted
    (``KIROCREW_NO_LIMITS``), the owner's own number (main's too), or an unreadable one."""
    from kiro_crew import limits_off
    from kiro_crew.agent_sdk.chat_runtime_sharing import SHARING_ON_BY_DEFAULT
    from kiro_crew.config import live
    from kiro_crew.subagent import _auto_ceiling, _configured_max_subagents

    if start_backend in SHARING_ON_BY_DEFAULT or limits_off.lifted(limits_off.SUBAGENT_QUEUE):
        return None
    try:
        if _configured_max_subagents(cfg := live.adopted()) > 0:
            return None  # the owner's own number is main's too; the gate holds it
        with limits_off.arriving(start_backend):  # no memory read: the gate's is off-loop
            return int(_auto_ceiling(cfg))
    except Exception:  # noqa: BLE001 - the gateway's own cap still holds
        return None
