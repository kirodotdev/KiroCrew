"""The model checks a warm-pool claim makes before it switches the claimed process.

``get_or_create`` imports these and stays the path callers and tests import them
from. None is a ``SessionAllocationService`` member.
"""

from __future__ import annotations

from typing import Any, cast

from kiro_crew import model_registry, model_scope
from kiro_crew.agent_sdk.backends import ACP_BACKENDS_MODEL_AT_LAUNCH
from kiro_crew.agent_sdk.capabilities import MODEL_NAMESPACE_CLAUDE_CODE
from kiro_crew.config.loader import template_model_pin
from kiro_crew.model_registry import SESSION_PICKED_ALIASES, resolve_wire_model_id


def _fold_bare_pins(
    switch_model: str, comparable_pool: str | None, namespace: str, advertised: list[str]
) -> tuple[str, str | None]:
    """The switch id and the pool's id, a bare ``opus`` / ``sonnet`` folded onto the session's list.

    With the list known, one bare side folds both sides.
    """
    fold_both = bool(advertised and {switch_model, comparable_pool} & SESSION_PICKED_ALIASES)
    raw_model, raw_pin = switch_model, comparable_pool or ""
    if fold_both or switch_model in SESSION_PICKED_ALIASES:
        switch_model = resolve_wire_model_id(switch_model, namespace, advertised=advertised)
    if comparable_pool and (fold_both or comparable_pool in SESSION_PICKED_ALIASES):
        comparable_pool = resolve_wire_model_id(comparable_pool, namespace, advertised=advertised)
        # Bare side folded, other as spelled; a warm cache may fold 200K to 1M.
        same_model = fold_both and model_registry.same_registered_model(
            switch_model if raw_model in SESSION_PICKED_ALIASES else raw_model,
            comparable_pool if raw_pin in SESSION_PICKED_ALIASES else raw_pin,
        )
        if same_model and model_registry.catalog_key(comparable_pool) == model_registry.catalog_key(
            switch_model
        ):
            comparable_pool = switch_model
    return switch_model, comparable_pool


async def _revalidated_pin(provider: Any, model: str, deps: Any) -> str:
    """*model* in the spelling a fresh backend answer serves it under, else ``""``.

    A bare ``opus`` / ``sonnet`` on Claude folds onto the fresh list first. A probe
    that fails or answers nothing is no evidence of entitlement, so it keeps the
    snapshot's verdict (``""``), as the cold-start withhold does.
    """
    try:
        rows = await cast(Any, provider).client.refresh_available_models()
        fresh = deps.advertised_model_ids(rows)
    except Exception:  # noqa: BLE001 - a failed probe keeps the snapshot verdict
        return ""
    if not fresh:
        return ""
    namespace = deps.provider_model_namespace(provider)
    if namespace == MODEL_NAMESPACE_CLAUDE_CODE and model in SESSION_PICKED_ALIASES:
        model = resolve_wire_model_id(model, namespace, advertised=fresh)
    if not deps.model_is_unusable(model, fresh):
        return model
    return deps.resolve_pin_spelling(model, fresh, provider)


def _forget_warm_pick(provider: Any) -> None:
    """Clear the warm process's pin refusal and pick: this claim decides the model."""
    client = cast(Any, provider).client
    client.model_pin_refused = ""
    client.picked_model = ""


def _pool_template_pick(cfg: Any, pool_agent: str, provider: Any, deps: Any) -> str:
    """The pool template's ``templates.<name>.model`` scoped to *provider*'s harness.

    ``""`` when the pool runs the built-in template, when no pick is set, and when
    the harness cannot claim the pick: the factory's fallback then launched the
    warm process on the spec pin.
    """
    if not pool_agent or pool_agent == "kirocrew":
        return ""
    pick = template_model_pin(cfg, pool_agent)
    if not pick:
        return ""
    namespace = deps.provider_model_namespace(provider)
    return model_scope.scoped_pin(pick, namespace, source=f"templates.{pool_agent}.model")


def _model_is_a_launch_argument(provider: Any) -> bool:
    """Whether *provider*'s harness reads its model at launch, so a switch relaunches it."""
    backend = getattr(getattr(provider, "client", None), "backend", None)
    return isinstance(backend, str) and backend in ACP_BACKENDS_MODEL_AT_LAUNCH
