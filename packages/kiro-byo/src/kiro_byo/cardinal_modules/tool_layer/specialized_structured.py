"""Crew-gated, request-scoped structured extraction using existing chat codecs.

Only explicitly declared structured-capable *chat* models are auto-eligible.
This is a separate paid model call, not an ACP agent, a new protocol family,
or a certification of extraction accuracy. It never persists supplied content.
"""
from __future__ import annotations

import json
import re
from collections.abc import Callable

from ...resource_contracts import ModelSpec, ProviderSpec
from ...config import KiroByoConfig
from ...cardinal.cardinal_capability import iter_chat_specialists
from ...providers.base import ProviderInterrupted
from ...providers.structured_output import StructuredOutputError, validate_schema
from ...specialist_router import choose_specialist

_MAX_INPUT = 12000
_MAX_TOOL_RESULT = 32768
_NAME = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,63}\Z")


def structured_candidates(config: KiroByoConfig) -> list[tuple[ProviderSpec, ModelSpec]]:
    return list(iter_chat_specialists(config, 'structured'))


def structured_extract(config: KiroByoConfig, text: str, schema: dict, *,
                       model: str = "", name: str = "result", pack: str = "", policy: str = "",
                       should_interrupt: Callable[[], bool] | None = None) -> dict:
    """Produce a locally validated object via the installed Registry after Crew approval.

    No retries or implicit provider failover: a charged-but-unknown outcome is
    never retried. The result is a schema-valid JSON object, *not* proof the
    extracted facts are true. Credentials and original text are not returned.
    """
    if not isinstance(text, str) or not text.strip() or len(text) > _MAX_INPUT:
        raise StructuredOutputError("structured input must contain 1-12000 characters")
    if not isinstance(name, str) or not _NAME.fullmatch(name):
        raise StructuredOutputError("invalid structured result name")
    if not isinstance(model, str) or len(model) > 200:
        raise StructuredOutputError("invalid structured model pin")
    validate_schema(schema)
    options = structured_candidates(config)
    if not options:
        raise StructuredOutputError("no declared structured-output chat model with an installed encoder")
    try:
        provider, chosen, route = choose_specialist(config, options, model=model, pack=pack, policy=policy,
                                              preferred_task="information_extraction")
    except (ValueError, RuntimeError) as exc:
        raise StructuredOutputError("structured model selection unavailable or ineligible") from exc
    if should_interrupt is not None and should_interrupt():
        raise ProviderInterrupted("")
    from ...providers.registry import structured_completion_turn
    result = structured_completion_turn(
        provider, chosen, [{"role": "user", "content": text}], schema, name=name,
        should_interrupt=should_interrupt, tool_scope=True,
    )
    if should_interrupt is not None and should_interrupt():
        raise ProviderInterrupted("")
    payload = {
        "value": result.value,
        "model": config.public_model_id(chosen),
        "transport": result.transport,
        "status": "schema_validated_not_task_quality_verified",
        "source": "crew_authorized_separate_model_call",
        "selection_source": route["selection_source"],
    }
    size = 0
    for chunk in json.JSONEncoder(ensure_ascii=False, allow_nan=False).iterencode(payload):
        size += len(chunk.encode("utf-8"))
        if size > _MAX_TOOL_RESULT:
            raise StructuredOutputError("structured tool result exceeds output size limit")
    return payload
