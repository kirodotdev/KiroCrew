"""The model-pin checks for a session ``session_create`` opens.

Split from :mod:`.session_create` (the file-line cap); that module re-exports
the names, so it stays the import path callers use.
"""

from __future__ import annotations

from kiro_crew import model_registry, model_scope
from kiro_crew.agent_sdk.capabilities import MODEL_NAMESPACE_ACP, capabilities_for
from kiro_crew.agent_sdk.provider_identity import is_claude_code
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.config.sections import (
    DEFAULT_MODEL,
    KiroCrewAgentConfig,
    coerce_effort,
    worker_session_defaults,
)
from kiro_crew.dashboard.session_control_parts.model_switch import _unserved_model_reason
from kiro_crew.security import redact, refuses
from kiro_crew.validation import _MODEL_NAME_RE, MAX_SHORT_STRING


def _model_pin_refusal(model_name: str, backend: str) -> str | None:
    """Why ``model_name`` may not be pinned on a new session, or ``None`` to allow it.

    The same guard the dashboard's model picker runs (``_model_rejected_reason``),
    against *backend*, the harness the child runs on, so an id the picker would
    refuse is refused here too. Length and charset are bounded
    HERE, not left to the MCP schema: ``SESSION_CREATE_SCHEMA`` runs only in
    ``mcp_dashboard``, and the HTTP route forwards the body's model string as-is,
    so without this bound an internal-secret caller could persist, broadcast and
    audit-log an arbitrarily long or arbitrarily shaped value. A credential-shaped
    id is refused without being echoed: the reason is stored and broadcast.
    """
    if len(model_name) > MAX_SHORT_STRING or not _MODEL_NAME_RE.fullmatch(model_name):
        return "model id is too long or contains characters outside the model-id charset"
    # Never persist or broadcast a value the security scrubber classifies.
    if refuses(model_name, redact):
        return "model id looks like a credential and was refused"
    # circular import: chat_handlers imports session_control lazily, and this
    # module is imported by the dashboard package before chat_handlers loads.
    from kiro_crew.dashboard.chat_handlers import _model_rejected_reason

    return _model_rejected_reason(model_name, backend or "")


def _child_model_pin(model_name: str, backend: str) -> tuple[str, str | None]:
    """The pin a new session on *backend* stores for ``model_name``, and why it may not.

    Judged as ``session_set_model`` judges a pick, so the reply and the stored pin
    name a model the child's first turn runs: :func:`_model_pin_refusal` first, then
    a kiro-cli alias is spelled as the harness's own id, then an id the harness's
    cached model list does not hold is refused (``_unserved_model_reason``; no list
    cached, or an id the registry knows, passes). A Claude Code harness takes
    names and aliases as written and gets the first check only. The reason is
    ``None`` when the pin may be stored; an empty ``model_name`` is no pin.
    """
    if not model_name:
        return model_name, None
    reason = _model_pin_refusal(model_name, backend)
    if reason is not None or is_claude_code(capabilities_for(backend).provider_seam):
        return model_name, reason
    if capabilities_for(backend).model_id_namespace == MODEL_NAMESPACE_ACP:
        model_name = model_registry.acp_id_correction(model_name) or model_name
    return model_name, _unserved_model_reason(model_name, backend) or None


def _inherited_pin_foreign_to_child(
    model_name: str,
    cfg: KiroCrewConfig,
    child_backend: str,
    *,
    validated_for_worker: bool,
    crew: str = "",
) -> str | None:
    """Why a crewmate's model pin cannot follow its worker onto the child's harness, or ``None``.

    A crewmate's own thread runs on its harness pin when *crew* has one, else
    on ``agent.member_acp_backend``, and its own ``model`` was validated against
    THAT harness's catalog (``_pin_entitlement_backend``). A child that inherits is never a crewmate
    itself: it runs on *child_backend* -- the crewmate's own backend for its
    worker, ``agent.acp_backend`` for any other child, as
    ``select_provider_backend`` picks them -- and an id one harness serves is
    refused on the wire by the other. Two reads, both keyed on
    the child's backend: the two harnesses disagree on model-id namespace (a
    claude or codex member pin cannot ride a kiro worker, and vice versa), or the
    child's namespace has advertised a list the pin is not on while another
    harness claims it (:func:`model_scope.pin_applies`). ``"auto"`` is every
    harness's own word and always passes.

    ``validated_for_worker`` names the profile's explicit ``worker_model``,
    which ``PUT /api/agents/{name}`` validates against the WORKER's harness
    (``mate_worker.crewmate_worker_backend``), so the namespace read does not apply to it -- the
    person pinned it for exactly this harness -- and only the advertised-list
    read remains. Only consulted for an INHERITED pin: an explicit model on the
    call is the caller's own choice and keeps today's guard alone.
    """
    if model_name == DEFAULT_MODEL:
        return None
    from kiro_crew.crewmate_harness import (
        CrewmateHarnessUnavailable,
        crewmate_pin_for,
        pinned_backend,
    )

    child_namespace = capabilities_for(child_backend).model_id_namespace
    try:
        own_backend = pinned_backend(cfg, crew, cfg.agent.member_acp_backend)
    except CrewmateHarnessUnavailable:
        # The crewmate's own harness stopped being startable (a policy narrowed
        # it): the model it chose there is stale, dropped like any stale pin.
        return "the Bot's model pin was chosen for a harness this gateway cannot start"
    member_namespace = capabilities_for(own_backend).model_id_namespace
    if not validated_for_worker and child_namespace != member_namespace:
        pin = crewmate_pin_for(cfg, crew)
        setting = (
            pin.display_stored if pin is not None else (cfg.agent.member_acp_backend or "default")
        )
        return (
            f"the Bot's model pin was chosen for its own harness ({setting}), "
            f"and the worker runs on {child_backend or 'the default backend'}"
        )
    if not model_scope.pin_applies(model_name, child_namespace):
        return "the Bot's model pin is not served by the harness the worker runs on"
    return None


def worker_start_pair(
    crewmate: KiroCrewAgentConfig, cfg: KiroCrewConfig, crew: str, backend: str
) -> tuple[str, str]:
    """``(model, effort)`` a hand-off to *crew*'s worker on *backend* starts on.

    The pair is ``worker_session_defaults``, judged as ``session_create`` judges an
    inherited pin: a model :func:`_child_model_pin` or
    :func:`_inherited_pin_foreign_to_child` refuses is dropped, never fatal, and the
    Bot's own effort, carried only for its own model, goes with it; an explicit
    ``worker_reasoning_effort`` stays. An empty half is the default.
    """
    from kiro_crew.dashboard.chat_utils import _normalize_model

    model, effort = worker_session_defaults(crewmate)
    model, reason = _child_model_pin(_normalize_model(model), backend)
    if reason is None and model:
        reason = _inherited_pin_foreign_to_child(
            model,
            cfg,
            backend,
            validated_for_worker=bool(crewmate.worker_model.strip()),
            crew=crew,
        )
    if reason is None:
        return model, effort
    explicit_effort = coerce_effort(crewmate.worker_reasoning_effort)
    return "", effort if effort == explicit_effort else ""
