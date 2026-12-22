"""What a sub-agent's parent is told when the engine the run shared with others stopped.

Fabric-only: the run loop imports it inside its switch-on branch.
"""

from __future__ import annotations

from typing import Any

from kiro_crew import runtime_death
from kiro_crew.agent_sdk.drivers.acp_vocab import is_runtime_death

SHARED_ENGINE_STOPPED_TEXT = (
    "The agent process this sub-agent shared with other chats stopped, and its run ended with it."
)


def name_shared_death(text: str, exc: BaseException, provider: Any, *, budget: int) -> str:
    """*text*, a failed run's error, naming the shared engine when its death is the cause.

    *provider* is the session the run was on. A run alone on its engine, and any other
    failure, keeps *text* as it is.
    """
    death = runtime_death.death_of(provider)
    if not is_runtime_death(exc) or death is None or not death.shared:
        return text
    return f"{SHARED_ENGINE_STOPPED_TEXT} {text}"[:budget]
