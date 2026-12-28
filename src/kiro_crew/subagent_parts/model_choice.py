"""Which model and reasoning effort a sub-agent run uses, and the notes that tell the
parent whether an effort was applied.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from kiro_crew.subagent import (
        DEFAULT_MODEL,
        Any,
        SubagentInfo,
        asyncio,
        effort_settings_key,
        logger,
        model_supports_effort,
    )


def _resolved_model_of(client: object) -> str:
    """The model id *client*'s live session actually resolved to serve, or ``""``.

    Reads the provider's PUBLIC ``served_model`` accessor (never private
    ``_client`` internals, which are free to move) — the same contract the
    poisoned-conversation canary and ``AcpProvider.served_model`` use. Both
    provider shapes are covered: ``AcpSessionProvider.served_model`` prefers the
    explicit ``set_model`` and falls back to the ``session/new|load`` response's
    ``currentModelId`` (so a session on the backend-selected DEFAULT is still
    readable at spawn), while the raw ``AcpClient`` reports ``_resolved_model_id``
    once the backend has answered (known after the first turn on the CC path).

    The ``DEFAULT_MODEL`` (``"auto"``) sentinel — "let the backend pick", not yet
    resolved — is filtered to ``""`` (unknown/inconclusive) so a caller never
    renders it as if it were a real model, and callers must treat ``""`` as
    "don't show", never as a wildcard. Never raises — an unreadable or
    duck-typed client (test doubles) yields ``""``.
    """
    try:
        model = str(getattr(client, "served_model", "") or "").strip()
    except Exception:
        return ""
    return "" if model == DEFAULT_MODEL else model


def _refused_spawn_pin(info: SubagentInfo, client: object) -> str:
    """The model this spawn named when its session refused to serve it, else ``""``.

    A session withholds a startup pin the account is not served and stays on the
    backend default without raising (``model_pin_refused``). For a run the caller
    pinned that default would answer as if it were the named model, so a review
    "on model X" would really be a second review by the default. Only the spawn's
    own pin (``info.model``) counts: a configured role pin or a routed tier is
    the operator's default choice, and a session that stays on the backend
    default in its place keeps working as before. A refusal of another model
    (the default a foreign pin fell back to) is not this pin's either.

    A pin another harness's model list owns is reported too: a start that scoped
    it out before the session listed its models records it in
    ``model_pin_scoped_out`` (the factory's selection on the shared cache, a
    shared runtime's selection, a Strands launch), and one judged against the
    session's own list is asked again here (:func:`_spawn_pin_out_of_scope`).
    Never raises.
    """
    pinned = str(info.model or "").strip()
    if not pinned or pinned == DEFAULT_MODEL:
        return ""
    for record in ("model_pin_refused", "model_pin_scoped_out"):
        try:
            dropped = getattr(client, record, "")
        except Exception:
            return ""
        if isinstance(dropped, str) and _names_one_model(dropped, pinned):
            return dropped
    return pinned if _spawn_pin_out_of_scope(pinned, client) else ""


def _spawn_pin_out_of_scope(pinned: str, client: object) -> bool:
    """Whether the harness *client* runs on scopes *pinned* out as another harness's model.

    The same judgement every start path makes before it drops a pin to the harness
    default: the dedicated client's startup model, the shared runtime's configured
    model and the warm-pool claim all ask :func:`model_scope.pin_applies` with the
    session's advertised list, and none of them records the drop in
    ``model_pin_refused``, because for a configured pin inheriting is the intended
    outcome. A harness that takes the model as a launch argument (Strands) advertises
    no model list, so ``pin_applies`` has no evidence against its pin here; its
    launch records a pin it leaves off in ``model_pin_scoped_out`` instead.
    An unreadable backend is no evidence. Never raises.
    """
    from kiro_crew import model_scope
    from kiro_crew.agent_sdk.capabilities import capabilities_for
    from kiro_crew.agent_sdk.drivers.acp import advertised_model_ids

    try:
        backend = getattr(getattr(client, "client", client), "backend", "")
    except Exception:
        return False
    if not isinstance(backend, str) or not backend:
        return False
    try:
        advertised = advertised_model_ids(getattr(client, "available_models")())
    except Exception:
        advertised = []
    namespace = capabilities_for(backend).model_id_namespace
    return not model_scope.pin_applies(pinned, namespace, advertised=advertised)


def _names_one_model(a: str, b: str) -> bool:
    """Whether *a* and *b* spell one model: equal past case and a ``<namespace>::``
    qualifier, or one registered model in two harnesses' spellings."""
    from kiro_crew import model_registry

    left, right = (x.strip().lower().rpartition("::")[2] for x in (a, b))
    if not left or not right:
        return False
    if left == right:
        return True
    key = model_registry.registered_model_key(left)
    return key is not None and key == model_registry.registered_model_key(right)


def _subagent_default_model(cfg: Any = None) -> str:
    """Explicit sub-agent model pin (``agent.role_models['subagent']``), or ``""``.

    Returns ``""`` when the sub-agent role is unpinned so the caller OMITS the
    model kwarg and keeps deferring to the provider's configured default —
    rather than forcing the chat default on as an explicit override (which also
    breaks callers/mocks that don't expect the kwarg). Only a deliberate pin
    overrides. Never raises. *cfg* is a config the caller already loaded, so a
    caller holding one does not load it again here.
    """
    try:
        from kiro_crew.config import load_memo
        from kiro_crew.config.loader import KiroCrewConfig, normalize_agent_model

        cfg = (
            cfg
            if cfg is not None
            else load_memo.memoized("context.config", KiroCrewConfig.load, lambda c: c)
        )
        model = normalize_agent_model(cfg.agent.role_models.get("subagent", ""))
        return model if isinstance(model, str) else ""
    except Exception:
        return ""


def _subagent_default_effort(cfg: Any = None) -> str:
    """Explicit sub-agent effort pin (``agent.role_efforts['subagent']``), or ``""``.

    Returns ``""`` when unpinned so the caller omits ``reasoning_effort_override``
    and the factory's default effort applies. Only a deliberate pin overrides.
    Never raises. *cfg* as for :func:`_subagent_default_model`.
    """
    try:
        from kiro_crew.config import load_memo
        from kiro_crew.config.loader import KiroCrewConfig

        cfg = (
            cfg
            if cfg is not None
            else load_memo.memoized("context.config", KiroCrewConfig.load, lambda c: c)
        )
        val = cfg.agent.role_efforts.get("subagent", "")
        return val if isinstance(val, str) else ""
    except Exception:
        return ""


def _kind_role_pins(cfg: Any, task_kind: str | None, backend: str | None = None) -> tuple[str, str]:
    """The owner's pins for the kind of work a spawn names: ``(model, effort)``.

    A spawn that names a kind (``spawn_run`` ``task_kind``) takes that kind's role,
    ``subagent_<kind>`` in ``agent.role_models`` / ``agent.role_efforts``, the way a
    ``light`` spawn takes ``subagent_light``. It is the narrower role, so each field
    it pins displaces the plain ``subagent`` pin for that field, and each reaches the
    provider factory the way that pin does. A model the start's backend (*backend*,
    ``None`` for the configured one) does not serve reads as unset, so the plain
    role pin keeps its place. ``("", "")`` for no kind or an unpinned one. Never
    raises: a config it cannot read pins nothing.
    """
    from kiro_crew.config.sections import task_kind_role

    role = task_kind_role(task_kind)
    if not role:
        return "", ""
    try:
        from kiro_crew.config.loader import _model_scope_filter, normalize_agent_model

        agent_cfg = cfg.agent
        model = normalize_agent_model(agent_cfg.role_models.get(role, ""))
        model = _model_scope_filter(cfg, backend)(model) if isinstance(model, str) else ""
        effort = agent_cfg.role_efforts.get(role, "")
        return model or "", effort if isinstance(effort, str) else ""
    except Exception:
        return "", ""


def _pinned_model_shares(sessions: Any, info: "SubagentInfo", cfg: Any = None) -> bool:
    """Whether a run started on a model of its own can take a session on its parent's runtime.

    True only when both hold. Anything else, an answer that cannot be read
    included, is the dedicated process, where the provider factory applies the
    model as it always has:

    - the parent's backend runs each session of one process on its own model
      (``SessionCapabilities.takes_model_per_session``, asked of the parent's
      live provider and never inferred from which harness it is);
    - the start takes no reasoning effort from config (``resolve_session_effort``,
      the level the factory gives a start that names none): a level is applied
      when a process starts and never to a session that joins one, so a model
      that is to run at a configured level needs the process started with it.

    Never raises. *cfg* as for :func:`_subagent_default_model`.
    """
    try:
        from kiro_crew.agent_sdk.capabilities import capabilities_of
        from kiro_crew.config.loader import KiroCrewConfig

        parent = sessions.get_provider(info.parent_session_key)
        if not capabilities_of(parent).takes_model_per_session:
            return False
        cfg = cfg if cfg is not None else KiroCrewConfig.load()
        template = info.agent or getattr(info.execution_context, "template_id", "")
        return cfg.resolve_session_effort(template or None, "") == ""
    except Exception:
        return False


async def _apply_shared_start_model(info: "SubagentInfo", handle: Any, runtime: Any) -> None:
    """Put a run's session on its parent's runtime on the model the run started on.

    ``info.requested_model`` is that model: the per-call model, else the role
    model for the kind of work the spawn names, else the sub-agent role model,
    else a routed tier, the same value a dedicated start hands the provider
    factory. It goes through the factory's own selection
    (``acp_model_selection``: pin scope, then the id spelling of the backend
    *runtime* serves) and then through the one function that applies a start's
    model (``apply_configured_model``), so a pin is judged the same on either
    arm. A pin the selection scopes out is recorded on *handle*
    (``model_pin_scoped_out``), as the factory records it on a dedicated start.
    An unpinned run sends nothing and keeps the model the harness picked.

    Never raises: the session is live and owned by now, so a model that cannot
    be resolved or sent leaves it on the model it has, as a failed write does on
    a dedicated start.
    """
    pin = info.requested_model
    if not pin or pin == DEFAULT_MODEL:
        return

    def _resolve() -> tuple[str, str]:
        from kiro_crew.agent_sdk.capabilities import capabilities_for
        from kiro_crew.config.loader import KiroCrewConfig

        template = info.agent or getattr(info.execution_context, "template_id", "")
        return KiroCrewConfig.load().acp_model_selection(
            template or None,
            pin,
            namespace=capabilities_for(runtime.acp_backend).model_id_namespace,
        )

    from kiro_crew.agent_sdk.drivers.acp import apply_configured_model

    try:
        # Off the loop: the selection reads the named agent's file.
        model, handle.model_pin_scoped_out = await asyncio.to_thread(_resolve)
        await apply_configured_model(handle, model, backend=runtime.acp_backend)
    except Exception:
        logger.warning(
            "Subagent %s: could not apply model %s to its shared session",
            info.id,
            pin,
            exc_info=True,
        )


def _task_kind_pins_model(task_kind: str) -> bool:
    """Whether the owner pins a model for *task_kind*'s role (``subagent_<kind>``)."""
    try:
        from kiro_crew.config.loader import KiroCrewConfig

        return bool(_kind_role_pins(KiroCrewConfig.load(), task_kind)[0])
    except Exception:
        return False


async def _route_unpinned_start(info: "SubagentInfo", kind: str, sessions: Any) -> None:
    """Route an UNPINNED start through ``model.route``'s derived tiers. Never raises.

    A start is unpinned when it carries no model of its own (``info.model``), no
    role pin (``agent.role_models['subagent']``), no named agent, crew or backend,
    and is not a continued conversation: each of those already chose its model,
    and a chosen model is never routed. ``model_route`` answers only while
    ``decisions.model_route_derive`` is on, so with it off this sends, writes and
    changes nothing.

    The task is classified by the question a chat turn gets, under the PARENT's
    session key, and priced against the model the parent runs with routing off
    (:func:`~kiro_crew.decisions.points.model_route.inherited_baseline`) -- not its
    live model, which is the tier its last routed turn landed on. A parent with
    no live provider, or a substitute serving it with nothing named to go back
    to, routes nothing. Asked ONCE per run: a recovery respawn of a start already
    routed keeps that routing, because a dead process or an orphaned session says
    nothing about whether the tier was right. Sets ``info.routed_model`` /
    ``info.routed_tier``; ``routed_model`` stays ``""`` when the tier keeps the
    inherited model.
    """
    if (
        info.routed_tier
        or info.model
        or info.agent
        or info.crew
        or info.backend is not None
        or info.conversation_key
        or kind != "template"
        or not info.parent_session_key
    ):
        return
    try:
        from kiro_crew.decisions.points import model_route
        from kiro_crew.llm_helpers import provider_advertised_ids

        if not model_route.derive_enabled():
            return
        if await asyncio.to_thread(_subagent_default_model):
            return
        if bool(info.task_kind) and await asyncio.to_thread(_task_kind_pins_model, info.task_kind):
            # A kind's role pin is a chosen model, like the plain role pin above:
            # it is never routed. A kind left unpinned decides nothing.
            return
        provider = sessions.get_provider(info.parent_session_key)
        if provider is None:
            return
        baseline = model_route.inherited_baseline(provider)
        if baseline is None:
            return
        advertised = provider_advertised_ids(provider)
        chosen, tier = await model_route.routed_spawn_model(
            info.task,
            session_key=info.parent_session_key,
            current_model=baseline,
            advertised=advertised,
            run_id=info.id,
            rate_of=model_route.rate_lookup(provider),
        )
    except asyncio.CancelledError:
        raise
    except Exception:
        logger.debug(
            "model.route: leaving sub-agent %s on its inherited model", info.id, exc_info=True
        )
        return
    if tier:
        info.routed_tier = tier
        info.routed_model = chosen


def _spawn_effective_model(
    model: str,
    agent: str,
    *,
    crew_agent: str | None = None,
    backend: str | None = None,
    task_kind: str | None = None,
) -> str | None:
    """Resolve the factory's model; ``""`` means auto, ``None`` means unavailable.

    Not a re-encoding of the factory's precedence — the selection itself is
    :meth:`KiroCrewConfig.acp_effective_model`, the same function the factory
    calls, so this verdict cannot drift from the gate it reports on. What this
    wrapper reproduces is only the CALLER side of the chain, exactly as the
    spawn path drives ``get_or_create``: the kwarg the spawn passes (explicit
    per-spawn *model*, else the role pin of the named *task_kind*
    (:func:`_kind_role_pins`), else the subagent role pin — see ``_run_inner``,
    which forwards raw ``info.model`` including an explicit ``"auto"``), and, when
    no kwarg is passed, ``session._session_model`` for *agent* (the session's own
    ladder: crew pin, template pin, global, installed agent file).
    An explicit empty ``crew_agent`` retains the template namespace; a member
    claim retains that member's pin and bound template. Omitted claims keep the
    helper's crew-name inference. Reporting never prepares a capability runtime.
    """
    try:
        # circular imports (config.loader / session import sibling modules at
        # load time, matching the lazy-import convention of _subagent_default_*)
        from kiro_crew.config.loader import KiroCrewConfig, resolve_crew_identity
        from kiro_crew.session import _session_model

        # The kwarg the spawn path actually passes (see _run_inner): raw
        # info.model — an explicit "auto" flows through VERBATIM and the
        # factory treats it as a truthy override — else the kind's role pin,
        # else the plain role pin.
        cfg = KiroCrewConfig.load()
        kind_model, _kind_effort = _kind_role_pins(cfg, task_kind, backend)
        override: str | None = model or kind_model or _subagent_default_model() or None
        claim = resolve_crew_identity(cfg, agent or None, crew_agent)
        if claim:
            member = cfg.agents.get(claim)
            if member is None or not isinstance(member.kiro_agent, str):
                return None
            # The factory receives the bound provider template, never the alias.
            # This matters when the member defers to the template's own model.
            agent = member.kiro_agent
        if override is None:
            # No kwarg: get_or_create resolves the session chain and passes
            # its result (possibly None) as model_override.
            override = _session_model(
                cfg, agent or None, crew_agent=claim, backend_override=backend
            )
        # A per-spawn backend is translated into ITS namespace, as the factory
        # does once the override wins the selection gate.
        namespace = None
        if backend is not None:
            from kiro_crew.agent_sdk.capabilities import capabilities_for

            namespace = capabilities_for(backend).model_id_namespace
        return cfg.acp_effective_model(agent or None, override, namespace=namespace) or ""
    except Exception:
        return None


def _effort_channel(backend: str | None) -> str | None:
    """How *backend* receives a reasoning-effort level, or ``None`` if it takes none.

    ``"cli_json"`` for a harness that reads the level from its workspace
    ``cli.json`` at spawn (kiro-cli), ``"config_option"`` for a harness that takes
    it as a live ``set_config_option`` push (KAS among them). Both answers are
    opt-in MEMBERSHIP in the sets the provider itself gates on, never "not one of
    the others": a harness in neither set receives no level on the wire. A harness
    that takes the level as a launch argument (Strands) is the receipts' own check
    (:func:`_launch_effort_note`), asked before this one. ``None`` (no per-spawn
    backend) is the gateway default, which the verdict has always described as the
    Kiro family.
    """
    from kiro_crew.acp_backends import (
        ACP_BACKENDS_EFFORT_OVERLAY,
        ACP_BACKENDS_EFFORT_VIA_CONFIG_OPTION,
    )

    if backend is None or backend in ACP_BACKENDS_EFFORT_OVERLAY:
        return "cli_json"
    if backend in ACP_BACKENDS_EFFORT_VIA_CONFIG_OPTION:
        return "config_option"
    return None


def _launch_effort_note(backend: str | None, reasoning_effort: str) -> str:
    """The launch argument a per-spawn *backend* carries *reasoning_effort* as, or ``""``.

    Non-empty where the harness's CLI takes the level on its argv whatever model
    runs: the provider factory carries such a level by this same check
    (``launch_effort_supported``) and the launch passes it, so the receipt says it
    is applied rather than judging the model.
    """
    if not backend:
        return ""
    from kiro_crew.agent_sdk.backends import launch_effort_supported

    if not launch_effort_supported(backend, reasoning_effort):
        return ""
    # shortcut: the flag ``strands_effort_args`` passes, as Strands is the one
    # launch-effort harness; a second one with another flag names its own here.
    return f"{backend} → --effort {reasoning_effort}"


def _effort_judged_at_session_start(backend: str | None, model: str = "") -> bool:
    """Whether *backend* advertises its own effort levels, so no verdict is possible here.

    Such a harness reports its model ids and effort levels with ``session/new``,
    and the provider validates the level then (``AcpProvider._resolve_effort``);
    the registry the verdict reads has none of them. So does a
    ``ACP_BACKENDS_DEFAULT_PSEUDO_MODEL`` harness for a resolved *model* nothing in
    Crew knows (``model_effort_known``). Only a per-spawn backend is asked: without
    one the verdict keeps describing the default, as before.
    """
    if backend is None:
        return False
    from kiro_crew.acp_backends import (
        ACP_BACKENDS_DEFAULT_PSEUDO_MODEL,
        ACP_BACKENDS_EFFORT_FROM_ADVERTISED_OPTION,
    )
    from kiro_crew.effort import model_effort_known

    if backend in ACP_BACKENDS_EFFORT_FROM_ADVERTISED_OPTION:
        return True
    return (
        bool(model)
        and backend in ACP_BACKENDS_DEFAULT_PSEUDO_MODEL
        and model_effort_known(model) is None
    )


def effort_drop_reason(
    model: str,
    reasoning_effort: str,
    agent: str = "",
    *,
    crew_agent: str | None = None,
    backend: str | None = None,
    task_kind: str | None = None,
) -> str:
    """Why a requested per-spawn effort will not take effect, or ``""``.

    Mirrors the model resolution the provider factory's effort gate actually
    sees (explicit per-spawn model, else the subagent role pin, else the selected
    member's pin, template pin and global fallback). Returns a human-readable
    reason when *reasoning_effort* is set but the resolved model is not
    effort-capable; ``""`` means the effort will be delivered, none was
    requested, its outcome is decided at session start
    (:func:`effort_pending_note`), or the selection could not be resolved.
    Never raises or refuses a spawn; it decides only whether a run whose level
    would be dropped may share its parent's runtime
    (:func:`_dedicated_start_drops_effort`). ``crew_agent`` has the same
    namespace semantics as allocation.
    """
    if _launch_effort_note(backend, reasoning_effort):
        return ""
    if not reasoning_effort or _effort_judged_at_session_start(backend):
        return ""
    if _effort_channel(backend) is None:
        return f"backend '{backend}' takes no reasoning-effort level, so it is not applied"
    resolved = _spawn_effective_model(
        model, agent, crew_agent=crew_agent, backend=backend, task_kind=task_kind
    )
    if not resolved or _effort_judged_at_session_start(backend, resolved):
        return ""
    if not model_supports_effort(resolved):
        return f"model '{resolved}' does not support effort configuration"
    return ""


def _dedicated_start_drops_effort(
    info: "SubagentInfo", plan: Any, start_backend: str | None
) -> str:
    """Why *plan*'s effort would not be applied on a process of the run's own, or ``""``.

    :func:`effort_drop_reason` for the model and effort *plan* carries, judged on
    *start_backend*, the backend that process would start on
    (``mate_worker.subagent_start_backend``, as the plan got it). ``None`` (not
    resolved) gets no verdict, and neither does a required run, whose backend is
    picked at its cold start. Reads config and agent files: never on the event
    loop. Never raises.
    """
    try:
        if not plan.eff_effort or info.require or start_backend is None:
            return ""
        template = info.agent or getattr(info.execution_context, "template_id", "")
        return effort_drop_reason(
            plan.eff_model,
            plan.eff_effort,
            template,
            crew_agent="",
            backend=start_backend,
        )
    except Exception:
        return ""


#: Receipt text for a run whose sharing plan carries a model or effort (a
#: per-call value, a ``subagent`` role pin, or a routed model) where the run
#: would otherwise share its parent's runtime: the pin forces a runtime of its
#: own. The size is the measured cost of one kiro-cli
#: process plus its three managed MCP servers on macOS; it is a guide for the
#: reader, not a limit anything enforces.
PINNED_RUNTIME_NOTE = (
    "a set model or effort (per call, a Subagent Model/Effort setting, or "
    "routing) starts it in its own runtime (its own agent process and MCP "
    "servers, about 0.55 GB of memory each); without one it would share the "
    "parent chat's runtime"
)


def effort_applied_note(
    model: str,
    reasoning_effort: str,
    agent: str = "",
    *,
    crew_agent: str | None = None,
    backend: str | None = None,
    task_kind: str | None = None,
) -> str:
    """The delivery mirror of :func:`effort_drop_reason`, or ``""``.

    Names the resolved model and the family-specific cli.json settings key the
    level is delivered under (``reasoning`` for GPT and Ergo, ``output_config`` for
    Claude) when a requested per-spawn effort WILL take effect. The key matters
    because kiro-cli silently ignores a level written under the wrong family
    key, so a bare "applied" would leave that failure mode unobservable.
    For a requested effort whose selection resolves, exactly one of this note,
    the drop reason and :func:`effort_pending_note` is non-empty. An unavailable
    selection leaves all three empty, and so does a per-spawn *backend* that
    advertises its own effort levels. A *backend* that takes the level at launch
    names the launch argument whether or not the selection resolves
    (:func:`_launch_effort_note`).
    Reporting-only, same totality contract.
    """
    launch = _launch_effort_note(backend, reasoning_effort)
    if launch:
        return launch
    if not reasoning_effort or _effort_judged_at_session_start(backend):
        return ""
    resolved = _spawn_effective_model(
        model, agent, crew_agent=crew_agent, backend=backend, task_kind=task_kind
    )
    if (
        not resolved
        or _effort_judged_at_session_start(backend, resolved)
        or not model_supports_effort(resolved)
    ):
        return ""
    channel = _effort_channel(backend)
    if channel == "config_option":
        from kiro_crew.acp_backends import effort_config_option_id

        return f"{resolved} → config option {effort_config_option_id(str(backend))}"
    if channel != "cli_json":
        return ""
    return f"{resolved} → {effort_settings_key(resolved)}.effort"


def effort_pending_note(
    model: str,
    reasoning_effort: str,
    agent: str = "",
    *,
    crew_agent: str | None = None,
    backend: str | None = None,
    task_kind: str | None = None,
) -> str:
    """Why a requested per-spawn effort can only be judged at session start, or ``""``.

    With no model pinned there is no model to judge the level against yet. The
    factory carries the level unkeyed and the provider binds it at start to the
    model the backend reports serving (``AcpProvider._bind_unbound_effort``),
    which is not known here on any backend: an unpinned kiro-cli serves its own
    ``chat.defaultModel`` when one is set, and ``auto``, which takes no level,
    when none is. The provider decides there and logs a level it does not
    apply, so this reports neither a drop nor a delivery. Third outcome beside
    :func:`effort_drop_reason` and :func:`effort_applied_note`, same totality
    contract.
    """
    if _launch_effort_note(backend, reasoning_effort):
        return ""
    if not reasoning_effort or _effort_judged_at_session_start(backend):
        return ""
    if _effort_channel(backend) is None:
        return ""
    resolved = _spawn_effective_model(
        model, agent, crew_agent=crew_agent, backend=backend, task_kind=task_kind
    )
    if resolved != "":
        return ""
    return (
        "no model is pinned, so it is bound at start to the model the backend "
        "serves: applied if that model takes effort, otherwise not applied "
        "(logged by the gateway); pass an effort-capable model= to know now"
    )
