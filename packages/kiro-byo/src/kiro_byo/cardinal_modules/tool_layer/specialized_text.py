"""One-shot consultation of declared non-Agent text models, via existing Chat wire."""
from __future__ import annotations

from typing import Callable

from ...cardinal.cardinal_capability import TEXT_CONSULT_TASKS, iter_chat_specialists
from ...resource_contracts import ModelSpec, ProviderSpec
from ...config import KiroByoConfig
from ...providers.base import ProviderError, ProviderInterrupted
from ...specialist_router import choose_specialist

def text_candidates(config: KiroByoConfig, task: str = "") -> list[tuple[ProviderSpec, ModelSpec]]:
    return list(iter_chat_specialists(config, 'text', task))


def consult_text(config: KiroByoConfig, prompt: str, *, task: str = "text_generation",
                 model: str = "", pack: str = "", policy: str = "",
                 should_interrupt: Callable[[], bool] | None = None) -> dict:
    """A paid, explicitly scoped text request, not an Agent or a retry loop."""
    if not isinstance(prompt, str) or not prompt.strip() or len(prompt) > 12000:
        raise ProviderError("invalid text consultation prompt", failover_allowed=False)
    if task not in TEXT_CONSULT_TASKS or not isinstance(model, str) or len(model) > 200:
        raise ProviderError("invalid text consultation task or model", failover_allowed=False)
    try:
        provider, chosen, selection = choose_specialist(
            config, text_candidates(config, task), model=model, pack=pack, policy=policy,
            preferred_task=task,
        )
    except (ValueError, RuntimeError) as exc:
        raise ProviderError("no eligible text specialist or routing policy", failover_allowed=False) from exc
    if should_interrupt is not None and should_interrupt():
        raise ProviderInterrupted("")
    from ...providers.registry import chat_completion_turn
    from ...cardinal.cardinal_reasoning import specialist_controls
    emitted = 0
    def bounded_text(delta: str) -> None:
        nonlocal emitted
        emitted += len(delta)
        if emitted > 16000:
            raise ProviderError("text specialist did not return bounded text", failover_allowed=False)
        if should_interrupt is not None and should_interrupt():
            raise ProviderInterrupted("")
    turn = chat_completion_turn(provider, chosen.model_id, [{"role": "user", "content": prompt}],
                                bounded_text, model_spec=chosen, tools=None, tool_free=True, tool_scope=True,
                                should_interrupt=should_interrupt, **specialist_controls(chosen))
    if (turn.tool_calls or not isinstance(turn.text, str) or not turn.text.strip()
            or len(turn.text) > 16000):
        raise ProviderError("text specialist did not return bounded text", failover_allowed=False)
    if should_interrupt is not None and should_interrupt():
        raise ProviderInterrupted("")
    return {"text": turn.text, "model": config.public_model_id(chosen),
            "source": "crew_authorized_separate_model_call", "status": "text_reported_not_accuracy_verified",
            "selection_source": selection["selection_source"]}
