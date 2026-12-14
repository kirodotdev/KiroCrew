"""The runtime fabric's help for the settings of ``config/service_sections.py`` whose behaviour
it changes. Imported only with the fabric on; with it off each key shows main's help."""

from __future__ import annotations

#: Settings key -> its help with the runtime fabric on.
HELP: dict[str, str] = {
    "taskrunner.max_parallel_steps": (
        "Maximum task steps to run in parallel. 0 = auto: a host-safe cap sized "
        "from available memory and agent.subagent_cost_gb, between 3 and "
        "agent.subagent_auto_max (3 when memory cannot be read). A positive value"
        " only *lowers* concurrency — it is capped at the auto maximum and can "
        "never exceed the host-safe limit. With the runtime_fabric feature "
        "preview on where this gateway's chats share engines or are refused them "
        "for a structural reason, there is no auto cap: 0 sets none, a positive "
        "value is the cap, and the agent budget admits each step."
    ),
}
