"""``POST /api/agents`` and ``GET /api/agents/resolved-model``, with the effort and memory-store field rules and the session-defaults refresh the crew writers share."""

from __future__ import annotations

import asyncio
import uuid
from typing import TYPE_CHECKING, cast

from aiohttp import web

if TYPE_CHECKING:
    from kiro_crew.dashboard.handlers.agents import (
        AUTO_WORKSPACE,
        DEFAULT_MEMORY_STORE,
        EFFORT_LEVELS,
        EFFORT_VALUES,
        TEMPLATE_NAME_RE,
        KiroCrewAgentConfig,
        KiroCrewConfig,
        MemberAlreadyExists,
        MemberNameError,
        MemberWorkspaceUnavailable,
        UnknownMemoryStore,
        _drained_to_thread,
        _foreign_private_copy_owner,
        _get_config_lock,
        _is_ghost_shaped,
        _lineage_unverifiable_error,
        _model_pin_rejected,
        _name_would_be_masked,
        _pin_entitlement_backend,
        _require_owner,
        _revalidate_crew_pin,
        _safe_avatar,
        _safe_color,
        _sel,
        _UnverifiableLineage,
        discovery_executor,
        key_new_crew,
        list_agents,
        logger,
        memory_store_binding_defect,
        normalize_agent_model,
        persist_member_config,
        provision_member_memory,
        provision_member_workspace,
        resolve_agent_identity,
        resolve_effective_model,
        retire_unpublished_allocation,
        retire_unpublished_workspace,
        teams_mod,
        validate_member_name,
    )


async def _eager_copy_mate_config(name: str) -> str:
    """Write crewmate *name*'s own custom-agent file and repoint its binding at it.

    The eager copy of ``rfc-mate-owned-agent-config`` §5.4. Reads whatever the
    crewmate's ``kiro_agent`` resolves to right now (its template, after the
    mate-tools grant has run), copies it into ``~/.kiro/mates/agents/<name>.json``
    with the prompt inlined as literal text, then repoints ``kiro_agent`` to
    *name* so resolution finds the owned file and the picker never offers it.

    Never raises; returns a short outcome code for the log. The create route
    writes the own file and publishes the binding on it first, so there this
    answers ``already_owned`` and no failure can leave the binding on the
    template.

    Runs with :mod:`kiro_crew.dashboard.handlers.agents`'s injected namespace, so
    ``KiroCrewConfig``, ``persist_member_config``, ``_get_config_lock`` and
    ``_drained_to_thread`` resolve there -- this helper is ALSO re-exported into
    that module (the namespace-injection contract), or it NameErrors live.
    """
    from kiro_crew.mate_config import MateConfigError, adopt_own_file

    try:
        async with _get_config_lock():
            # The one copy-and-repoint every creation path shares, which also
            # publishes the file so the crewmate's first chat is on the conductor.
            return await _drained_to_thread(adopt_own_file, name)
    except MateConfigError:
        logger.warning("Bot %s: Bot config copy failed; kept source pointer", name)
        return "copy_failed"
    except Exception:
        logger.warning("Bot %s: Bot config copy errored; kept source pointer", name)
        return "errored"


async def api_kirocrew_agent_resolved_model(request: web.Request) -> web.Response:
    """GET /api/agents/resolved-model?agent=NAME[&app=APP][&kind=KIND] — the model a new session uses.

    Serves the one backend resolver so the dashboard's model chip does not have
    to re-derive the precedence client-side (and drift from it). ``agent`` is a
    Kiro Crew agent name; omitted falls back to the configured default agent.
    ``app`` names the app that owns the session, so the answer includes that
    app's own model setting the way the session start does; a value that is not
    an app name is ignored. ``kind`` is the namespace a chat was stamped in
    (``member`` or ``template``), so a template chat named like a Bot is answered
    for the template its turns run; any other value is ignored, which resolves
    a ``config.agents`` key as the Bot. ``model`` is "" when every tier defers to
    the backend's own choice.
    """
    agent_name = request.query.get("agent", "").strip()
    app_name = request.query.get("app", "").strip()
    kind = request.query.get("kind", "")
    selection_kind = kind if kind in ("member", "template") else ""
    # The manifest's own name grammar, read where the answer is built: this module
    # takes its names from the agents facade, which carries no app vocabulary.
    from kiro_crew.apps.manifest import KEBAB_RE
    from kiro_crew.config.loader import resolve_agent_tier_model

    app_kw = {"app_name": app_name} if KEBAB_RE.fullmatch(app_name) else {}
    cfg = await asyncio.to_thread(KiroCrewConfig.load)
    # Globs ~/.kiro/agents and may read the installed agent file — keep the
    # filesystem work off the event loop.
    model = await asyncio.to_thread(
        resolve_effective_model,
        cfg,
        agent_name or None,
        selection_kind=selection_kind,
        **app_kw,
    )
    agent_model = await asyncio.to_thread(
        resolve_agent_tier_model, cfg, agent_name or None, selection_kind=selection_kind
    )
    alias, kiro_agent, model_pin = await asyncio.to_thread(
        resolve_agent_identity, cfg, agent_name or None, selection_kind=selection_kind
    )
    # Effort resolves through its own chain, served from the SAME resolver the
    # provider factory calls so the pane cannot disagree with what a session will
    # actually run at -- including the role-aware default, which a crew bound to a
    # background worker agent takes instead of the chat default. Keyed on what the
    # bindings resolved, which is what makes an omitted `agent` answer for the
    # configured default crew rather than for no crew at all.
    crew_effort = cfg.crew_pinned_effort(None, alias)
    session_effort = cfg.resolve_session_effort(kiro_agent, alias)
    body: dict[str, object] = {
        "model": model,
        "agent": agent_name,
        "kiro_agent": kiro_agent,
        # Whether the agent itself pins the model, vs inheriting it.
        "pinned": bool(model_pin),
        # Whether `model` is the agent's own (its crew pin, its template setting or
        # its template file's `model`), not an app setting or the Default Model.
        "agent_model": bool(agent_model),
        # The effort a new session on this crew starts at, and whether the
        # crew pinned it or inherited a default. "" means no tier pins one
        # and the model's own default applies.
        "reasoning_effort": session_effort,
        "effort_pinned": bool(crew_effort),
    }

    from kiro_crew.acp_backends import ACP_BACKENDS_MODEL_EFFORT_PAIR_IDS
    from kiro_crew.agent_sdk.drivers.acp import resolve_pin_spelling_on
    from kiro_crew.crewmate_harness import CrewmateHarnessUnavailable
    from kiro_crew.dashboard.handlers.agents_harness_effort import (
        harness_effort,
        own_models_backend,
    )
    from kiro_crew.dashboard.handlers.source_providers import is_owner_dashboard_request

    try:
        owner = is_owner_dashboard_request(request)
    except (KeyError, AttributeError):
        # No dashboard state to name an owner by: not an owner request.
        owner = False
    try:
        # A crewmate's harness pin names the harness that judges its pins first. Only the
        # owner reads the pin, so any other caller gets the member route's answer.
        pin_backend: str | None = _pin_entitlement_backend(cfg, alias if owner else "")
    except CrewmateHarnessUnavailable:
        # The pinned harness cannot start: the harness readout below reports it.
        pin_backend = None
    if pin_backend is not None:
        own = own_models_backend(pin_backend, cfg.agent.acp_backend)
        # Only a pair-id harness (codex) answers for its build, which holds for any pick the
        # editor makes; every other answer would be one model's, so the editor judges the pick.
        effort = (
            harness_effort(request.app.get("state"), pin_backend, None, alias, model_answers=False)
            if pin_backend in ACP_BACKENDS_MODEL_EFFORT_PAIR_IDS
            else {}
        )
        if "effort_levels" in effort:
            # A pin saves through _crew_effort_rejected, which takes the shared vocabulary only.
            effort["effort_levels"] = [
                lvl for lvl in effort["effort_levels"] if lvl in EFFORT_VALUES
            ]
        # circular import: see _model_pin_rejected.
        from kiro_crew.dashboard.handlers.core import _active_advertised_ids

        advertised = (
            _active_advertised_ids(request, backend=pin_backend)
            if model_pin not in ("", "auto")
            else None
        )
        # The backend whose list the editor offers, when the pin is judged by another
        # harness's catalog than the configured one.
        if own is not None:
            body["models_backend"] = own
        # The id that harness serves the crew's pin as ("" for none), off a live session's
        # advertised list; absent while no session has advertised one.
        if advertised is not None:
            body["pin_served_as"] = resolve_pin_spelling_on(
                model_pin, advertised, backend=pin_backend
            )
        # Whether and at which levels a pair-id harness's build takes an effort pin; null
        # until a live session on it answers. Otherwise the editor judges the model.
        body.update(effort)

    # The crewmate's harness pin is served only to the owner: here and in the
    # crewmate_harness block of GET /api/acp-backends (GET /api/agents and
    # GET /api/members leave it out).
    def _crew_harness_readout(cfg: KiroCrewConfig, crew: str, app_kw: dict) -> dict[str, object]:
        """The harness half of the resolved-model readout for crew *crew*. Blocking.

        ``acp_backend`` is the stored pin (``""`` inherits); ``harness`` is what the
        crewmate's chat runs on, in the same spelling, or ``""`` with ``harness_error``
        when the pin cannot start; ``inherited_harness`` is what clearing the pin
        would run; ``model`` is re-resolved for that harness, so an
        inherited model reads as the one the pinned harness will get.
        ``harness_model`` is the model resolved on the harness a crew with a
        ``member_id`` starts its DM sessions on, pinned or not, so an Inherited
        crewmate on a member route of another harness is judged by the model its
        own sessions start with. It is absent for every other crew, whose readers
        fall back to ``model``. An enrolled crew that is also the default agent is
        judged by its DM, the member route.
        """
        from kiro_crew import members as members_mod
        from kiro_crew.acp_backends import backend_to_stored, resolve_selected_backend
        from kiro_crew.crewmate_harness import (
            CrewmateHarnessUnavailable,
            crewmate_backend_pin,
            crewmate_harnesses,
            crewmate_inherited_source,
            crewmate_pin_for,
            kas_pin_harnesses,
            kas_pin_landing,
            pinned_backend,
            worker_harnesses,
        )

        pin = crewmate_pin_for(cfg, crew)
        inherited = crewmate_inherited_source(cfg, crew)
        out: dict[str, object] = {
            "acp_backend": pin.display_stored if pin is not None else "",
            # What Inherited gives, pinned or not, so the picker can always say it.
            "inherited_harness": inherited.harness,
            # Where Inherited comes from: the legacy agent.member_acp_backend, the
            # Settings harness, KAS because Crew bots cannot run on that one (where a
            # policy denies KAS, the harness a Bot pin lands on, or the gate's own
            # landing when no selectable harness carries a Bot), or KAS because it
            # cannot apply this Crew bot's worker tool limits.
            "inherited_source": inherited.source,
            "settings_harness": inherited.settings_harness,
            # The picker's choices: what a save accepts, bar a harness this host's
            # sandbox refuses.
            "harnesses": crewmate_harnesses(cfg),
            # Known limit shown beside a choice: where workers run at all.
            "worker_harnesses": worker_harnesses(cfg),
            # A pin to one of these runs the Bot on KAS, so its models are KAS's.
            "kas_pin_harnesses": kas_pin_harnesses(),
            # Where such a pin lands: KAS, or a harness that carries a Bot when a
            # policy denies KAS ("" when none here does, and the pin refuses).
            "kas_pin_landing": kas_pin_landing(),
        }
        key: str | None = None
        if getattr(cfg.agents[crew], "member_id", ""):
            try:
                key = members_mod.member_thread_session_alias(members_mod.member_slug(crew, cfg))
            except ValueError:
                key = None
        try:
            runtime = pinned_backend(
                cfg, crew, resolve_selected_backend(cfg.agent.member_acp_backend)
            )
            # The backend session start picks for the crewmate's DM key, through the same gate.
            session_backend = (
                members_mod.select_provider_backend(
                    key,
                    cfg.agent.member_acp_backend,
                    cfg.agent.acp_backend,
                    crew_backend=crewmate_backend_pin(cfg, key),
                    required_pick=None,
                )
                if key is not None
                else None
            )
        except CrewmateHarnessUnavailable as exc:
            out.update({"harness": "", "harness_error": str(exc)})
            return out
        out["harness"] = backend_to_stored(runtime)
        if pin is not None:
            out["model"] = resolve_effective_model(cfg, crew, backend=runtime, **app_kw)
            out["agent_model"] = bool(resolve_agent_tier_model(cfg, crew, backend=runtime))
        if session_backend is not None:
            out["harness_model"] = resolve_effective_model(
                cfg, crew, backend=session_backend, **app_kw
            )
        return out

    if alias and alias in cfg.agents and owner:
        body.update(await asyncio.to_thread(_crew_harness_readout, cfg, alias, app_kw))
    return web.json_response(body)


async def _refresh_session_defaults(request: web.Request, crew: str) -> None:
    """Rebuild the provider factory so a crew's new effort pin reaches new sessions.

    The factory resolves the pin from the config it captured when it was built, so
    a write alone stays invisible until a restart. That is the same staleness
    ``api_kirocrew_config_patch`` already handles for ``agent.reasoning_effort``
    and ``agent.role_efforts.*``, and for the same reason it uses
    ``refresh_defaults()`` rather than ``reload_provider_factory()``: the factory
    is rebuilt and the warm pool drained WITHOUT touching live sessions, so an
    in-flight turn is not killed because a default changed. The pool must drain
    either way -- a pre-warmed child carries the old effort overlay, and the claim
    path never re-pushes effort.

    Best-effort: the write is already durable, so a crew save must not fail
    because the refresh did. A failure costs one gateway lifetime of staleness.
    """
    state = request.app.get("state")
    sessions = getattr(state, "sessions", None)
    if sessions is None:
        return
    try:
        await sessions.refresh_defaults()
    except Exception:
        logger.warning(
            "Could not refresh session defaults after saving crew %r; the pin "
            "applies from the next gateway start",
            crew,
            exc_info=True,
        )


def _crew_effort_rejected(raw: object) -> str | None:
    """Reason a crew's reasoning-effort pin is unusable, or ``None`` to allow it.

    Rejects rather than coercing, which is the opposite of the config-file load
    path (:func:`coerce_effort`). The difference is who is watching: a typo in a
    hand-edited file must not stop the gateway from booting, but a typo sent by
    the crew form has an author on the other end, and silently storing ``""``
    would read back as "inherits" and look like the save was lost.

    ``""`` is the inherit sentinel and always allowed -- it is how a pin is
    cleared.
    """
    if not isinstance(raw, str):
        return "reasoning_effort must be a string"
    val = raw.strip()
    if val in EFFORT_VALUES:
        return None
    return "reasoning_effort must be one of: " + ", ".join(("(empty)", *EFFORT_LEVELS))


def _crew_memory_store_rejected(raw: object) -> str | None:
    """Reason a crew's memory-store binding is unusable, or ``None`` to allow it.

    The rules themselves are ``memory_stores``' and are never restated here: a
    second copy of the shape rule is how the write boundary comes to accept a name
    the resolvers refuse to compose a path for, and that refusal would then surface
    at the crew's first memory write rather than on the form that authored it.

    Rejects rather than degrading, for the same reason as
    :func:`_crew_effort_rejected`: the value has an author on the other end, and a
    name quietly degraded onto another crew's silo reads back as a save that was
    lost while the crew files its memory somewhere it was never bound.

    This helper checks only shape. The create and update handlers separately
    enforce automatic allocation and immutable private ownership.
    """
    defect = memory_store_binding_defect(raw)
    if defect is None:
        return None
    return (
        f"memory_store {raw!r} is not a usable store name ({defect}); use lowercase "
        "letters, digits and hyphens, or '' for automatic provisioning on creation"
    )


async def _mark_first_greeting_owed(name: str, cfg: object) -> None:
    """Record that the crewmate just created opens its chat with its goal question.

    Best-effort: the crewmate exists either way, and a failed record only means
    its chat opens empty, so :func:`kiro_crew.members.mark_welcome_owed` logs it
    rather than failing the create. The record lands in the directory of the
    member's immutable ``member_id`` slug, the one its thread uses.
    """
    from kiro_crew.members import WELCOME_KIND_GOAL, mark_welcome_owed

    await asyncio.to_thread(mark_welcome_owed, name, config=cfg, kind=WELCOME_KIND_GOAL)


async def api_kirocrew_agents_create(request: web.Request) -> web.Response:
    """POST /api/agents — create a new Kiro Crew agent.

    Wrapped in the UI-guide commit hook: when the owner's tab names a guide
    waiting on its ``crewmate.create`` step (``X-Guide-*`` headers), the guide is
    credited only from THIS handler's own success response and its immutable
    ``member_id``. Without the headers it is exactly the handler below.
    """
    from kiro_crew.dashboard.handlers.guide import run_guided_crewmate_create

    # The hook returns the inner handler's own response object unchanged.
    return cast(
        web.Response, await run_guided_crewmate_create(request, _api_kirocrew_agents_create)
    )


async def _api_kirocrew_agents_create(request: web.Request) -> web.Response:
    """The create itself — see :func:`api_kirocrew_agents_create`."""
    denied = await _require_owner(request, "agent.create")
    if denied is not None:
        return denied
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"error": "invalid JSON", "code": "invalid_json"}, status=400)
    if not isinstance(body, dict):
        return web.json_response(
            {"error": "body must be an object", "code": "body_not_object"}, status=400
        )
    name = body.get("name", "")
    if not isinstance(name, str):
        return web.json_response(
            {"error": "Agent name must be text", "code": "invalid_member_name"}, status=400
        )
    if not name:
        return web.json_response({"error": "Agent name is required"}, status=400)
    # Keep the credential-specific response before the shared validator so the
    # rejected value is never echoed through the generic error path.
    if _name_would_be_masked(name):
        return web.json_response(
            {
                "error": (
                    "Agent name looks like a credential or a URL carrying one. "
                    "Pick a name that identifies the crew instead."
                ),
                "code": "credential_shaped_name",
            },
            status=400,
        )
    # The crew name is a display name: it must satisfy the same rule
    # ``GET /api/members`` applies when it lists the roster
    # (``members.validate_member_name``). Persisting a name that fails it -- a
    # tab, a line break, edge whitespace, a hidden character -- would create a
    # crew no roster surface can show or open; refused here, once, for every
    # client of this route. Same BOUNDARY as the credential rule above: names
    # already stored are not renamed.
    try:
        validate_member_name(name)
    except MemberNameError as exc:
        return web.json_response(
            {"error": f"Invalid Bot name: {exc}", "code": "invalid_member_name"},
            status=400,
        )
    # The template pointer must be EXPLICIT. Defaulting it to "kirocrew" would
    # make every crew created without naming a template an alias for the DEFAULT
    # agent: dispatch flattens an alias to its `kiro_agent`
    # (config.loader.resolve_agent_bindings), so the crew is offered in the chat
    # picker and then the default answers. "kirocrew" is a perfectly valid CHOICE
    # here (a crew booting the built-in agent against its own workspace/memory
    # store is the common case); only the silent default is refused.
    kiro_agent = str(body.get("kiro_agent") or "").strip()
    if not kiro_agent:
        return web.json_response(
            {
                "error": "kiro_agent is required — name the agent this crew boots "
                "from (pass 'kirocrew' for the built-in agent)",
                "code": "kiro_agent_required",
            },
            status=400,
        )
    # Validate the template identifier before storing or resolving it. This grammar
    # permits published dotted names but still rejects paths, spaces, and punctuation
    # at either edge.
    if not TEMPLATE_NAME_RE.fullmatch(kiro_agent):
        return web.json_response(
            {"error": "invalid kiro_agent name", "code": "invalid_kiro_agent_name"},
            status=400,
        )
    # Existence is resolved through `list_agents()`, which reads every spec via the
    # hardened reader: it resolves symlinks, refuses a spec whose REAL target is
    # sensitive, and goes through the same gate as every other dashboard file read.
    # A direct filename probe here called `Path.read_text()` itself, so a namespaced
    # agent file symlinked at a credentials path would have been read outside that
    # gate. `list_agents()` is also the broader and more accurate notion of
    # existence: it includes edition-provided rows that are ACP-resolvable with no
    # on-disk file, which is what "will this actually dispatch" means.
    # Off the loop: it scans and parses the agent directories.
    known_agents = await asyncio.get_running_loop().run_in_executor(
        discovery_executor(), lambda: {a.name for a in list_agents()}
    )
    template_missing = kiro_agent not in known_agents
    # Unknown-but-accepted: an edition may resolve a row this listing cannot see,
    # so refusing here would break a legitimate crew. WARN instead — the same
    # posture, and for the same reason, as the sync path's EXECUTABLE INVARIANT
    # check — so a crew that will fail at spawn leaves a trace rather than
    # failing silently later.
    if template_missing:
        logger.warning(
            "creating crew %r against template %r, which is not in the installed "
            "agent listing — if it is not ACP-resolvable the crew will fail at spawn",
            name,
            kiro_agent,
        )
    # Passed RAW, not str()-coerced: normalize_agent_model is total and maps a
    # non-string to "" (inherit). Wrapping in str() first would turn
    # {"model": 123} into the literal "123", which normalizes to a string the
    # backend then rejects as an unknown model id.
    model = normalize_agent_model(body.get("model"))
    _raw_color = body.get("session_color", "")
    session_color = _safe_color(_raw_color)
    if _raw_color not in ("", None) and not session_color:
        return web.json_response(
            {"error": "session_color must be #rrggbb or empty", "code": "invalid_color_hex"},
            status=400,
        )
    _raw_effort = body.get("reasoning_effort", "")
    effort_reason = _crew_effort_rejected(_raw_effort)
    if effort_reason:
        return web.json_response(
            {"error": effort_reason, "code": "invalid_reasoning_effort"}, status=400
        )
    reasoning_effort = _raw_effort.strip()
    # Absent leaves the mode unset, which a thread opens in
    # MEMBER_APPROVAL_MODE_UNSET_EFFECTIVE. A caller that must never leave the new
    # crewmate in that mode, even before a follow-up PUT, pins it in this write.
    # Local: same reason as crew_update's import of the tuple.
    from kiro_crew.config.sections import MEMBER_APPROVAL_MODES

    if "approval_mode" in body and body["approval_mode"] not in MEMBER_APPROVAL_MODES:
        return web.json_response(
            {
                "error": "approval_mode must be one of " + ", ".join(MEMBER_APPROVAL_MODES),
                "code": "invalid_approval_mode",
            },
            status=400,
        )
    if "approval_mode" in body and body["approval_mode"]:
        from kiro_crew.approval_mode_policy import session_mode_permitted

        if not session_mode_permitted(body["approval_mode"]):
            return web.json_response(
                {
                    "error": f"approval mode {body['approval_mode']!r} is disabled by your "
                    "organization's policy",
                    "code": "mode_disabled_by_policy",
                    "mode": body["approval_mode"],
                },
                status=403,
            )
    approval_mode = body.get("approval_mode", "")
    # Same placement rule as the other pre-lock validations: refused before any
    # state is touched. Presentation only, but strictly a string — every roster
    # surface renders it verbatim in place of the name.
    _raw_display = body.get("display_name", "")
    if not isinstance(_raw_display, str):
        return web.json_response(
            {"error": "display_name must be a string", "code": "invalid_display_name"},
            status=400,
        )
    display_name = _raw_display.strip()
    # Same convention as session_color: a non-empty raw value that the coercer
    # collapses to "no override" is a caller mistake worth a 400, not a silent
    # fallback to the name-derived face. The one exception is a well-formed
    # ghost override whose traits all coerce to absent: that collapse is the
    # validator's own all-empty→reset rule, not caller junk, so it stores as
    # the canonical reset rather than being refused.
    _raw_avatar = body.get("avatar")
    avatar = _safe_avatar(_raw_avatar)
    if _raw_avatar not in (None, {}) and not avatar and not _is_ghost_shaped(_raw_avatar):
        return web.json_response(
            {
                "error": "avatar must be {'kind': 'ghost', 'traits'/'motions'/'sounds': {...}}, {'kind': 'image'}, {'kind': 'pack', 'id': ...}, or empty",
                "code": "invalid_avatar",
            },
            status=400,
        )
    if avatar.get("kind") == "image":
        # A crew that does not exist yet cannot have staged a picture (the
        # upload endpoint 404s for unknown names), so an image override on
        # create can never have a file to commit.
        return web.json_response(
            {
                "error": "upload the picture after creating the crew",
                "code": "avatar_file_missing",
            },
            status=400,
        )
    # Provenance of a crewmate imported from a .crewmate file (rfc-crewmate-share.md
    # §5.4 step 5). The caller names what it read; the instant is the gateway's.
    imported: dict = {}
    if "imported" in body:
        from datetime import datetime, timezone

        from kiro_crew.config.sections import safe_imported

        raw_imported = body["imported"]
        stamp = {
            **(raw_imported if isinstance(raw_imported, dict) else {}),
            "imported_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        }
        imported = safe_imported(stamp) if isinstance(raw_imported, dict) else {}
        if not imported or "imported_at" in raw_imported:
            return web.json_response(
                {
                    "error": "imported must be {format_version, sender_label, sha256}",
                    "code": "invalid_imported",
                },
                status=400,
            )
    # Old clients still send default/empty on create. They now mean automatic
    # private allocation; no caller can choose or reuse another member's store.
    memory_store = body.get("memory_store", DEFAULT_MEMORY_STORE)
    memory_store_reason = _crew_memory_store_rejected(memory_store)
    if memory_store_reason:
        return web.json_response(
            {"error": memory_store_reason, "code": "invalid_memory_store"}, status=400
        )
    if memory_store not in ("", DEFAULT_MEMORY_STORE):
        return web.json_response(
            {
                "error": "A new bot gets its own empty memory automatically",
                "code": "member_memory_required",
            },
            status=400,
        )
    # Start from a kept memory store instead of a fresh one: the store a deleted
    # crewmate left behind, named explicitly (member_memory_adopt). Absent or
    # empty keeps the fresh allocation; a name is checked against the store's
    # recorded identity under the namespace lock, never matched by crew name.
    adopt_store = body.get("adopt_memory_store", "")
    if not isinstance(adopt_store, str) or (
        adopt_store and memory_store_binding_defect(adopt_store) is not None
    ):
        return web.json_response(
            {
                "error": "adopt_memory_store must name a kept memory store",
                "code": "invalid_adopt_memory_store",
            },
            status=400,
        )
    # Absent or empty means a workspace of the crew's own, allocated with the
    # record (member_workspace.provision_member_workspace); a name is the explicit
    # opt-in to share one, stored as given like every other create always did.
    _raw_workspace = body.get("workspace", AUTO_WORKSPACE)
    if not isinstance(_raw_workspace, str):
        return web.json_response(
            {"error": "workspace must be a string", "code": "invalid_workspace"}, status=400
        )
    workspace = _raw_workspace.strip()
    # Same rule as the update route: the loader reads these as strings, but
    # only on the next load, so a wrong type is refused before it is stored.
    for _text_field in ("description", "triggers", "source"):
        if _text_field in body and not isinstance(body[_text_field], str):
            return web.json_response(
                {"error": f"{_text_field} must be a string", "code": f"invalid_{_text_field}"},
                status=400,
            )
    # A UUID the caller mints for this create, so a repeat of it after a lost
    # answer gets the member it made (see the `keyed.taken` branch below).
    raw_request_id = body.get("request_id")
    request_id = ""
    if raw_request_id is not None:
        try:
            request_id = str(uuid.UUID(raw_request_id if isinstance(raw_request_id, str) else ""))
        except ValueError:
            return web.json_response(
                {"error": "request_id must be a UUID", "code": "invalid_request_id"}, status=400
            )
    pending_reason = await _revalidate_crew_pin(model, request)
    if pending_reason:
        return web.json_response({"error": pending_reason, "code": "invalid_model"}, status=400)
    # Local: this owner runs on the agents facade's globals.
    from kiro_crew.config.paths import data_home
    from kiro_crew.data_home_owner import (
        DATA_HOME_NOT_OWNED,
        DATA_HOME_READ_ONLY,
        check_data_home,
    )

    access = await asyncio.to_thread(check_data_home, data_home())
    if not access.ok:
        # Files another account owns fail this create part way through with a
        # bare permission error; say the cause, the owner and where the docs
        # explain giving them back instead.
        found = access.to_json()
        return web.json_response(
            {
                "error": access.explain(),
                "code": DATA_HOME_READ_ONLY if access.read_only_disk else DATA_HOME_NOT_OWNED,
                "home": found["home"],
                "owner": found["owner"],
                "help_url": found["help_url"],
            },
            status=409,
        )
    if adopt_store:
        # The adopted thread key is the deleted Bot's: a slot still live there is
        # closed before anything is published, or nothing is.
        from kiro_crew.dashboard.handlers.members import retire_stale_member_slot

        snapshot = await asyncio.to_thread(KiroCrewConfig.load)
        if not await retire_stale_member_slot(request.app.get("state"), snapshot, adopt_store):
            return web.json_response(
                {
                    "error": "The deleted bot's chat is still open and could not be closed; "
                    "nothing was created",
                    "code": "member_thread_busy",
                },
                status=409,
            )
    async with _get_config_lock():
        cfg = KiroCrewConfig.load()
        # The config key is an id and the name the user typed is its label
        # (`members.key_new_crew`, shared with `kirocrew agent create`).
        keyed = key_new_crew(name, display_name, cfg.agents)
        if keyed.taken:
            from kiro_crew.members import created_by_request, crew_showing

            # The crew holding the key, else the one showing the taken name.
            existing = (
                keyed.key if keyed.key in cfg.agents else crew_showing(keyed.taken, cfg.agents)
            )
            replayed = request_id != "" and await asyncio.to_thread(
                created_by_request, existing, request_id, config=cfg
            )
            if replayed:
                return _created_response(cfg, existing)
            return web.json_response(
                {"error": f"Agent '{keyed.taken}' already exists", "code": "agent_exists"},
                status=409,
            )
        name, display_name = keyed.key, keyed.display_name
        # Judged against the key, not the typed name: the key is what
        # adopt_own_file compares the template with.
        from kiro_crew.mate_config import start_template_refusal

        template_refusal = start_template_refusal(kiro_agent, name)
        if template_refusal:
            return web.json_response(
                {"error": template_refusal, "code": "mate_template_unsupported"}, status=400
            )
        # No avatar supplied -> the name-seeded default ICON the UI posts for the
        # same name, rather than the trait ghost a missing override renders as.
        # Seeded from the name the crew SHOWS (`display_name or name`), which is
        # what the roster draws and what the UI preview seeds from. An explicitly
        # supplied avatar is never overridden -- including an explicit ghost
        # reset (`{"kind": "ghost"}` or all-empty traits), which `_safe_avatar`
        # collapses to `{}` but `_is_ghost_shaped` marks as a deliberate choice of
        # the name-derived ghost, so the icon default must not replace it.
        if not avatar and not _is_ghost_shaped(_raw_avatar):
            from kiro_crew.crew_avatar_seed import default_icon_avatar

            avatar = default_icon_avatar(display_name or name)
        model_reason = _model_pin_rejected(
            model, request, cfg.agent.provider, backend=_pin_entitlement_backend(cfg)
        )
        if model_reason:
            return web.json_response({"error": model_reason, "code": "invalid_model"}, status=400)
        # Checked INSIDE the config lock, immediately before the binding is
        # added: a fork recording lineage after a pre-lock validation must not
        # slip another crew's private copy into this new binding (same shape
        # as the locked rebind's in-mutate check).
        try:
            owner = await asyncio.to_thread(_foreign_private_copy_owner, name, kiro_agent)
        except _UnverifiableLineage as exc:
            return web.json_response(
                {
                    "error": _lineage_unverifiable_error(kiro_agent, exc),
                    "code": "lineage_unverifiable",
                },
                status=409,
            )
        if owner:
            return web.json_response(
                {
                    "error": f"Template '{kiro_agent}' is crew '{owner}'s private copy; "
                    "it cannot be bound to another crew.",
                    "code": "foreign_private_copy",
                },
                status=409,
            )
        from kiro_crew.mate_config import user_agent_named

        if kiro_agent == name or await asyncio.to_thread(user_agent_named, name):
            # The crewmate's own file is resolved under its name, and a template
            # of the same name would read as that file already being there (or,
            # at the user level, win over it): the crewmate would run that
            # template instead of its own copy.
            return web.json_response(
                {
                    "error": f"A template is already named '{name}'; give this crew "
                    "another name.",
                    "code": "template_name_in_use",
                },
                status=409,
            )
        # A crew that carried this name before may still be listed on a team
        # (every removal path drops it best-effort). persist_member_config
        # purges that INSIDE the registry's locked mutation, right before the
        # record is published, on every create path: the in-process config
        # lock keeps this process's team writes out, and the cross-process
        # sidecar lock keeps `kirocrew agent create` out, so no writer can
        # create and team the same name between the purge and the registration.
        # A purge that cannot be made refuses the create (409 below).
        new_agent = KiroCrewAgentConfig(
            kiro_agent=kiro_agent,
            workspace=workspace,
            memory_store=memory_store,
            model=model,
            reasoning_effort=reasoning_effort,
            approval_mode=approval_mode,
            display_name=display_name,
            description=body.get("description", ""),
            triggers=body.get("triggers", ""),
            source=body.get("source", "kirocrew"),
            session_color=session_color,
            avatar=avatar,
            imported=imported,
        )
        # Provision against this snapshot; publish the agent, its owned store and
        # its own workspace together through persist_member_config's flocked delta
        # and create guard. A fresh allocation that never reached config.json is
        # removed on the way out (retire_unpublished_allocation re-reads the disk
        # under the config lock first, so a publication that did land is kept; the
        # workspace retire is in-memory, its directory is only ever made inside
        # the locked write).
        cfg.agents[name] = new_agent
        previous_store = new_agent.memory_store
        previous_member_id = new_agent.member_id
        previous_workspace = new_agent.workspace
        new_workspace = ""
        # Local: this owner runs on the agents facade's globals, which bind
        # neither name. Both, because the driver may be pysqlite3 or the stdlib.
        from sqlite3 import Error as StdlibSQLiteError

        from kiro_crew._sqlite_compat import sqlite3
        from kiro_crew.dashboard.handlers.undo_identity_guard import REQ_CREWMATE_BEFORE_WRITE

        # Only the store's own refusal tells the dialog to drop the pick; a host
        # or storage failure leaves it, since the store is still there to take.
        adopt_refused = False
        name_clash = False
        from kiro_crew import member_goals_default as member_goals_mod
        from kiro_crew.mate_config import (
            MateConfigError,
            capture_mate_config,
            restore_mate_config,
            user_agent_named,
            write_mate_config,
        )

        # What the Bot's file, owner entry and snapshot entry were before the
        # write; any failure after this puts all three back (restore_mate_config).
        prior: dict[str, object] | None = None
        try:
            try:
                # The Bot's own file is written BEFORE the binding is published,
                # and the binding names it from the start. A user-level agent of
                # the same name (one that appeared since the check above) or a
                # write that fails refuses the create, so no Bot is ever
                # published running its template or another agent.
                if await _drained_to_thread(user_agent_named, name):
                    name_clash = True
                    raise MateConfigError(f"a user-level agent is already named {name!r}")
                prior = await _drained_to_thread(capture_mate_config, name)
                await _drained_to_thread(lambda: write_mate_config(name, unbound=True))
                new_agent.kiro_agent = name
                if adopt_store:
                    from kiro_crew.member_memory_adopt import adopt_member_memory

                    try:
                        await _drained_to_thread(adopt_member_memory, cfg, name, adopt_store)
                    except UnknownMemoryStore:
                        adopt_refused = True
                        raise
                    # The deleted Bot's unused first-goal default is not this Bot's.
                    await _drained_to_thread(
                        lambda: member_goals_mod.owe_heartbeat_default_for(cfg, name, adopted=True)
                    )
                else:
                    await _drained_to_thread(provision_member_memory, cfg, name)
                    # Before the binding is published, so no goal save reaches the Bot
                    # unstamped: its first goal turns its Heartbeat on (member_goals).
                    await _drained_to_thread(member_goals_mod.owe_heartbeat_default_for, cfg, name)
                new_workspace = await _drained_to_thread(provision_member_workspace, cfg, name)
                await _drained_to_thread(
                    lambda: persist_member_config(
                        cfg,
                        name,
                        create=True,
                        new_workspace=new_workspace,
                        before_write=request.get(REQ_CREWMATE_BEFORE_WRITE),
                    )
                )
            except BaseException:
                if prior is not None:
                    # A no-op when the binding landed after all (or another create's did).
                    await _drained_to_thread(restore_mate_config, name, prior)
                retire_unpublished_workspace(
                    cfg, name, new_workspace, previous_workspace=previous_workspace
                )
                allocated = cfg.agents[name].memory_store
                # An adopted store was never allocated here: it stays as it was.
                if allocated != previous_store and not adopt_store:
                    await _drained_to_thread(
                        lambda: retire_unpublished_allocation(
                            cfg,
                            name,
                            allocated,
                            previous_store=previous_store,
                            previous_member_id=previous_member_id,
                        )
                    )
                raise
        except MemberWorkspaceUnavailable as exc:
            # A name or directory collision under the lock, or a directory the
            # host refused: a retry or another choice resolves it, like the
            # memory-store refusals below.
            return web.json_response({"error": str(exc), "code": exc.code}, status=409)
        except MemberAlreadyExists:
            return web.json_response(
                {"error": f"Agent '{name}' already exists", "code": "agent_exists"}, status=409
            )
        except MateConfigError as exc:
            if name_clash:
                return web.json_response(
                    {
                        "error": f"A template is already named '{name}'; give this crew "
                        "another name.",
                        "code": "template_name_in_use",
                    },
                    status=409,
                )
            return web.json_response(
                {"error": str(exc), "code": "bot_config_unwritable"}, status=409
            )
        except teams_mod.TeamsUnavailable as exc:
            return web.json_response(
                {
                    "error": f"A previous crew named '{name}' may still be on a team and "
                    f"the crew-teams store is unavailable ({exc}); retry once it is "
                    "readable and writable.",
                    "code": "teams_unavailable",
                },
                status=409,
            )
        except (OSError, UnknownMemoryStore, sqlite3.Error, StdlibSQLiteError) as exc:
            # A memory database the host could not create (locked, read-only,
            # a disk I/O error) is the same refusal as a directory it could not
            # make: said with its code instead of escaping as a bare 500.
            code = "adopt_memory_unavailable" if adopt_refused else "member_memory_unavailable"
            return web.json_response({"error": str(exc), "code": code}, status=409)
    # Eager copy (``rfc-mate-owned-agent-config`` §5.4), FIRST. The crewmate owns
    # a custom-agent file in ``~/.kiro/mates/agents/<name>.json``, copied from
    # whatever ``kiro_agent`` resolves to right now (its chosen template), with
    # its prompt inlined so no ``file://`` link back to the source survives, and
    # the binding's ``kiro_agent`` is repointed to the crewmate id. This runs
    # BEFORE the mate-tools grant so the grant has an owned file to edit directly
    # (the severed-copy model): if the eager copy ran second it would re-copy the
    # source AFTER the grant and the grant's additions would be lost, and if the
    # grant ran first via the capability editor it would mint a ``crew-`` draft
    # and repoint the binding to it, clobbering the mate id (the create-ordering
    # bug the live pod surfaced).
    #
    # The own file was written and the binding published on it above, so here
    # this answers ``already_owned``; it stays as the one shared adopt step.
    mate_copy = await _eager_copy_mate_config(name)
    logger.info("new Bot %s: bot-owned config %s", name, mate_copy)
    # A template without the crewmate's own tools gets them on the member's OWNED
    # config file (member_mate_tools edits ``mates/agents/<name>.json`` in place --
    # no fork, no enroll, no ``crew-`` draft); the create stands whatever the
    # outcome.
    from kiro_crew.member_mate_tools import grant_mate_tools_to_new_member

    async with _get_config_lock():
        mate_tools = await _drained_to_thread(grant_mate_tools_to_new_member, name)
    if mate_tools != "template_has_it":
        logger.info("new Bot %s: Bot tools %s", name, mate_tools)
    # A crew APPEARING changes what the effort chain resolves even with no pin of
    # its own: the factory's captured config does not know the crew, so it cannot
    # read the binding the role default keys on, and a scheduled or messaging
    # session naming that crew would take the chat default instead. Creation is
    # therefore always a change by `_effort_inputs` (None -> a tuple).
    await _refresh_session_defaults(request, name)
    if adopt_store:
        from kiro_crew import member_goals
        from kiro_crew.member_memory_adopt import turn_off_kept_check_ins

        try:
            await asyncio.to_thread(turn_off_kept_check_ins, cfg.agents[name].member_id, name)
        except (member_goals.GoalError, member_goals.GoalsUnreadable, OSError):
            logger.warning("new Bot %s: could not turn off the kept check-ins", name, exc_info=True)
    if body.get("first_greeting") is True:
        await _mark_first_greeting_owed(name, cfg)
    if request_id:
        from kiro_crew.members import mark_create_request

        # Last, so a repeat is answered only once the create has finished.
        await asyncio.to_thread(mark_create_request, name, request_id, config=cfg)
    _sel().log_api_access(
        caller=request.get("user", "dashboard"),
        operation="agent.create",
        outcome="success",
        source="dashboard",
        resources=f"{name} memory_store={adopt_store}" if adopt_store else name,
    )
    return _created_response(cfg, name)


def _created_response(cfg: KiroCrewConfig, name: str) -> web.Response:
    """The answer to the create that made crew *name*, and to a repeat of it.

    ``member_id`` is the crew's IMMUTABLE identity (allocated with its member
    memory; ``member_config_for_id`` resolves it and never a name or slug), so a
    client that must bind something to the crew it just made -- the Meet
    CrewMates flow's schedule -- can do so without going back through the
    mutable display name. A stored workspace that is not configured adds the
    ``warnings`` line the update route answers.
    """
    from kiro_crew.member_workspace import DEFAULT_WORKSPACE

    agent = cfg.agents[name]
    result: dict[str, object] = {
        "ok": True,
        "name": name,
        "memory_store": agent.memory_store,
        "member_id": agent.member_id,
    }
    # Read from the stored record, not the request, so a repeat of the same
    # request_id is answered with the same warning as the create.
    ws = agent.workspace
    if ws and ws not in cfg.workspaces and ws not in (DEFAULT_WORKSPACE, cfg.default_workspace):
        logger.warning("crew %r bound to unconfigured workspace %r", name, ws)
        result["warnings"] = [
            f"workspace '{ws}' is not configured; the crew shares a fallback workspace directory"
        ]
    return web.json_response(result)
