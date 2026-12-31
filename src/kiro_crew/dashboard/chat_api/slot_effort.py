"""Reasoning effort: the selection-capabilities read,
``POST /api/chat/slots/{slot}/reasoning-effort`` and the on/off switches beside it
(``POST /api/chat/slots/{slot}/ultracode``, ``POST /api/chat/slots/{slot}/fast``,
``POST /api/chat/slots/{slot}/auto-mode`` and
``POST /api/chat/slots/{slot}/approve-for-me``).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from typing import TYPE_CHECKING, Any

from aiohttp import web

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from kiro_crew.dashboard.chat_handlers import (
        _TEARDOWN_INCOMPLETE_WARNING,
        ACP_BACKENDS_APPROVE_FOR_ME,
        ACP_BACKENDS_MODEL_EFFORT_PAIR_IDS,
        APPROVE_FOR_ME_MODE,
        AcpProvider,
        DashboardState,
        KiroCrewConfig,
        LLMProvider,
        _app_cancel_denied,
        _append_session_switch_notice,
        _apply_inherited_postures,
        _ChatSlot,
        _deny_approval_mode,
        _remember_reasoning_effort_for_restore,
        _replay_gap_open,
        _reset_slot_session,
        _reset_slot_session_or_warn,
        _shared_crew_teammate,
        _slot_replaced_while_queued,
        _slot_switch_session_lock,
        _subagents_attached_response,
        _switch_target_busy,
        _take_turn_lease,
        apply_approval_mode,
        approve_for_me_engine_supported,
        approve_for_me_keys,
        approve_for_me_offered_on,
        approve_for_me_permitted,
        approve_for_me_picker_shows,
        approve_for_me_profile_binds,
        approve_for_me_refresh_engine_support,
        cap_effort_capability_levels,
        deny_app_slot_access,
        deny_session_approval_caller,
        effective_session_key,
        get_reasoning_effort_ordered,
        get_reasoning_effort_values,
        harness_effort,
        logger,
        model_registry,
        own_models_backend,
        read_bounded_json,
        relay_archive_refusal,
        resolve_agent_bindings,
        resolve_effective_model,
        resolve_session_agent_bindings,
        sel,
        set_effort_overlay_clear_mark,
        slot_not_found,
    )


async def _configured_backend_for_slot(
    slot: _ChatSlot, config: KiroCrewConfig | None = None
) -> str:
    """Resolve a cold slot through the same member-aware gate as the provider factory.

    *config* is the one to select from; without it, ``config.json`` is read.
    """
    if config is None:
        config = await asyncio.to_thread(KiroCrewConfig.load)
    return configured_backend_for_session(effective_session_key(slot), config)


def configured_backend_for_session(session_key: str | None, config: Any) -> str:
    """The backend a cold start on *session_key* selects under *config*.

    The session's own pick outranks a crewmate's harness pin, which outranks the
    member backend. A pin this gateway cannot start raises
    ``CrewmateHarnessUnavailable``.
    """
    from kiro_crew.crewmate_harness import crewmate_backend_pin
    from kiro_crew.members import select_provider_backend, session_backend_pick

    # A session created on a harness reads as that harness before it starts.
    pick = session_backend_pick(session_key)
    return select_provider_backend(
        session_key,
        config.agent.member_acp_backend,
        config.agent.acp_backend,
        backend_override=pick,
        crew_backend=crewmate_backend_pin(config, session_key) if pick is None else None,
        required_pick=None,
    )


async def _own_models_field(backend: str, config: Any = None) -> dict[str, str]:
    """``models_backend`` for a slot on *backend*, when its pickers need that backend's list.

    *config* is the caller's already-loaded one, so the cold path reads it once.
    """
    config = config if config is not None else await asyncio.to_thread(KiroCrewConfig.load)
    own = own_models_backend(backend, config.agent.acp_backend)
    return {} if own is None else {"models_backend": own}


def _effort_unapplied_fields(unapplied: object, inherited: bool = False) -> dict[str, str | bool]:
    """``effort_unapplied`` / ``effort_running`` for ``effort_left_unapplied``'s answer.

    Both values reach the composer chip, so each must be a level the dashboard
    knows (``""`` for the model's own); anything else reports nothing.
    ``effort_inherited`` marks a pair checked for the inherited level rather
    than the slot's own pick, so a chip with no pick trusts only such a pair.
    """
    if not (isinstance(unapplied, tuple) and len(unapplied) == 2):
        return {}
    stored, running = unapplied
    known = get_reasoning_effort_values()
    if not (isinstance(stored, str) and stored and stored in known):
        return {}
    if not (isinstance(running, str) and running in known):
        running = ""
    fields: dict[str, str | bool] = {"effort_unapplied": stored, "effort_running": running}
    if inherited:
        fields["effort_inherited"] = True
    return fields


def _inherited_effort(config: KiroCrewConfig, slot: _ChatSlot) -> str:
    """The level a session on *slot* inherits, or ``""`` when its selection does not resolve.

    The selection resolves as turn admission resolves it, and the level as
    the provider factory then resolves it: a template selection runs under
    no crew, so a crewmate that shares the template's name lends it no pin.
    Reads files, so callers run it off the event loop. A failure checks no
    level and leaves the response intact.
    """
    try:
        bindings = resolve_session_agent_bindings(
            resolve_agent_bindings,
            config,
            effective_session_key(slot),
            slot.agent or None,
            slot.project or None,
            agent_kind=slot.agent_kind,
        )
        crew = "" if bindings.selection_kind == "template" else bindings.resolved_alias
        return config.resolve_session_effort(bindings.kiro_agent or slot.agent or None, crew)
    except Exception:
        logger.debug(
            "selection capabilities: could not resolve slot %s's inherited effort",
            slot.key,
            exc_info=True,
        )
        return ""


def _pin_row_field(slot: _ChatSlot, backend: str, provider: Any = None) -> dict[str, Any]:
    """``pin_row``: ``{"pin", "row"}``, the list row the slot's own pick is a spelling of.

    Present only when the pick applies to this harness (``pin_applies``, the session
    factory's scope check) and the wire's fold (``resolve_pin_spelling``) finds a row in
    the live session's list, else in the list this harness last advertised.
    """
    pin = slot.model or ""
    if not pin.strip() or pin.strip().lower() == "auto":
        return {}
    from kiro_crew import model_scope
    from kiro_crew.agent_sdk.backends import model_registry_namespace
    from kiro_crew.agent_sdk.capabilities import capabilities_for
    from kiro_crew.agent_sdk.drivers.acp import advertised_model_ids, resolve_pin_spelling

    live: list[str] = []
    getter = getattr(provider, "available_models", None) if provider is not None else None
    if callable(getter):
        try:
            live = advertised_model_ids(getter())
        except Exception:  # noqa: BLE001 - a read for display; no row is the answer
            live = []
    if not model_scope.pin_applies(
        pin, capabilities_for(backend).model_id_namespace, advertised=live
    ):
        return {}
    row = resolve_pin_spelling(
        pin, live or model_registry.advertised_models(model_registry_namespace(backend))
    )
    return {"pin_row": {"pin": pin, "row": row}} if row else {}


async def api_chat_slot_selection_capabilities(request: web.Request) -> web.Response:
    """Report the live ACP session's model and effort selection capabilities.

    An absent session is unknown, not unsupported. The composer can preserve its
    cold-start behavior until the first ACP session has advertised its options.
    """
    state: DashboardState = request.app["state"]
    name = request.match_info["slot"]
    slot = state._slots.get(name)
    if slot is None:
        return slot_not_found()
    denied = deny_app_slot_access(request.get("app", ""), slot, name, "slot_selection_capabilities")
    if denied is not None:
        return denied
    provider = state.sessions.get_provider(effective_session_key(slot))
    if not isinstance(provider, AcpProvider):
        # The slot can exist before its ACP session. The configured harness
        # still knows whether model IDs encode effort, so the picker can render
        # the base rows while live effort options are pending.
        from kiro_crew.crewmate_harness import CrewmateHarnessUnavailable

        try:
            backend = await _configured_backend_for_slot(slot)
        except CrewmateHarnessUnavailable as exc:
            # The crewmate's pinned harness cannot start: say so, not a 500.
            return web.json_response({"error": str(exc), "code": exc.code}, status=409)
        config = await asyncio.to_thread(KiroCrewConfig.load)
        # An app-owned slot starts on that app's own model setting, as its session does.
        app_kw = {"app_name": slot._app} if slot._app else {}
        # Scoped to the harness this slot routes to, as the session factory scopes it.
        from kiro_crew import model_scope
        from kiro_crew.agent_sdk.capabilities import capabilities_for

        pin = slot.model and model_scope.scoped_pin(
            slot.model,
            capabilities_for(backend).model_id_namespace,
            source="slot",
            log_level=logging.DEBUG,
        )
        model = pin or await asyncio.to_thread(
            resolve_effective_model,
            config,
            slot.agent or None,
            selection_kind=slot.agent_kind,
            backend=backend,
            **app_kw,
        )
        return web.json_response(
            {
                "known": False,
                # The harness a new session would get: the Context panel names it.
                "backend": backend,
                "model_effort_pair_ids": backend in ACP_BACKENDS_MODEL_EFFORT_PAIR_IDS,
                **await _own_models_field(backend, config),
                **_approve_for_me_field(state, slot, backend),
                **_pin_row_field(slot, backend),
                **harness_effort(
                    state,
                    backend,
                    model,
                    # A template pick runs no crew, whatever crew shares its name.
                    "" if slot.agent_kind == "template" else slot.agent or "",
                    model_answers=backend not in ACP_BACKENDS_MODEL_EFFORT_PAIR_IDS,
                ),
            }
        )
    backend = provider.capabilities.backend
    supported = provider.supports_effort()
    levels = (
        cap_effort_capability_levels(
            (
                level
                for level in provider.get_valid_effort_levels()
                if isinstance(level, str) and level in get_reasoning_effort_values()
            ),
            source="local live",
        )
        if supported
        else []
    )
    if supported and not levels:
        # Some model-scoped harnesses (notably kiro-cli) accept effort but do
        # not advertise an ACP config option. Keep the existing fallback menu.
        levels = cap_effort_capability_levels(
            (
                level
                for level in get_reasoning_effort_ordered()
                if level in get_reasoning_effort_values()
            ),
            source="local fallback",
        )
    # The slot's level stays picked when this model does not offer it; the
    # composer chip names the level that runs instead. With no pick the chip
    # names the level a session on this slot inherits, from the crew its
    # selection resolves to (none for a template), so that level is checked
    # the same way.
    live_config: KiroCrewConfig | None = None
    stored_effort = slot.reasoning_effort
    if supported and not stored_effort:
        live_config = await asyncio.to_thread(KiroCrewConfig.load)
        stored_effort = await asyncio.to_thread(_inherited_effort, live_config, slot)
    unapplied = (
        provider.effort_left_unapplied(stored_effort) if supported and stored_effort else None
    )
    harness_default = provider.harness_default_effort() if supported else None
    ultracode = provider.ultracode_enabled()
    fast = provider.fast_mode_enabled()
    auto_mode = provider.auto_mode_enabled()
    # Asked only of a switch that reads off: the harness names no blocker for one on.
    fast_unavailable = provider.fast_mode_unavailable() if fast is False else None
    return web.json_response(
        {
            "known": True,
            "backend": backend,
            "effort_supported": supported and bool(levels),
            "effort_levels": levels,
            "model_effort_pair_ids": backend in ACP_BACKENDS_MODEL_EFFORT_PAIR_IDS,
            **await _own_models_field(backend, live_config),
            # Present only while the session runs another level than the slot's
            # (or the inherited one), because this model does not offer it: that
            # level and the one that runs (``""``: the model's own, no name).
            **_effort_unapplied_fields(unapplied, inherited=not slot.reasoning_effort),
            # The level Default runs when the harness chose it itself; absent when it
            # chose none, where the composer says the model decides.
            **({"effort_harness_default": harness_default} if harness_default in levels else {}),
            # Each present only while the session advertises that switch.
            **({} if ultracode is None else {"ultracode": ultracode}),
            **({} if fast is None else {"fast": fast}),
            # The harness's own words for why the Fast mode switch would not stay on.
            **({} if fast_unavailable is None else {"fast_unavailable": fast_unavailable}),
            # True while the session runs in its harness's auto mode, false once the user
            # turned it off in this session (until it restarts), absent otherwise.
            **({} if auto_mode is None else {"auto_mode": auto_mode}),
            # Present only on a harness that offers approve-for-me.
            **_approve_for_me_field(state, slot, backend),
            **_pin_row_field(slot, backend, provider),
        }
    )


async def _push_live_effort(
    state: DashboardState, session_key: str, provider: AcpProvider, effort: str, slot_name: str
) -> str:
    """Push *effort* to the live *provider*: the one live push both effort routes share.

    ``change_effort`` for a level, ``clear_effort(every_model=True)`` for ``""``
    (Default), so Default never pins the configured level. Used by
    ``api_chat_slot_reasoning_effort`` and the bulk model switch's
    :func:`_bulk_effort_only_switch`. The caller has checked that *provider*
    supports effort, offers the level and runs no turn, since a push during a
    turn would race the streaming prompt loop.

    The push holds *session_key*'s turn lease until its reply is in
    (:func:`_take_turn_lease`). ``"busy"`` means another holder has it or a replay
    gap holds the key, a turn in flight that ``has_active_turn`` cannot see, and
    nothing was sent.

    Otherwise returns ``"applied"`` (the session runs the level now), ``"not_applied"``
    (the session takes it only on a restart), ``"overlay_busy"`` (nothing
    changed: another writer holds the workspace effort overlay), ``"refused"``
    (the harness refused the level and kept its prior one) or ``"failed"`` (the
    push raised for another reason). The exception text of the last two stays
    in the log line: it can carry agent-authored words, a path or a host.
    """
    lease_key = await _take_turn_lease(state, session_key)
    if lease_key is None:
        return "busy"
    logger.info(
        "Slot %s pushing effort %r live under the turn lease it took on %s",
        slot_name,
        effort or "default",
        lease_key,
    )
    try:
        if effort:
            pushed: bool | None = await provider.change_effort(effort)
        else:
            pushed = await provider.clear_effort(every_model=True)
    except Exception as exc:
        # change_effort rolls back its own override and overlay before raising.
        if provider.switches_by_relaunch is True or (
            effort and getattr(exc, "command_refused", False) is True
        ):
            # The relaunch refused the level and put the prior one back, or
            # kiro-cli refused it and change_effort rolled back. Committing it,
            # or cold-starting on it, would only fail the same way on every
            # later message.
            logger.warning(
                "change_effort(%s) refused for slot %s: %s: %s",
                effort,
                slot_name,
                type(exc).__name__,
                exc,
            )
            return "refused"
        logger.warning(
            "change_effort(%s) failed for slot %s: %s: %s",
            effort,
            slot_name,
            type(exc).__name__,
            exc,
        )
        return "failed"
    finally:
        # Before the caller's reset fallback, which declines a held lease.
        state.sessions.release(lease_key, wake_queue=True)
    if pushed is None:
        # clear_effort changed nothing: neither the overlay nor the provider's map.
        return "overlay_busy"
    return "applied" if pushed else "not_applied"


async def api_chat_slot_reasoning_effort(request: web.Request) -> web.Response:
    """POST /api/chat/slots/{slot}/reasoning-effort — set reasoning effort.

    Body: {"reasoning_effort": "" | "low" | "medium" | "high" | "xhigh" | "max"}.
    "" = provider default (e.g. CC falls back to its opus heuristic, kiro to
    the model's default).

    Works for both ACP backends (claude-agent-acp and kiro-cli) via the
    provider's ``change_effort`` — which pushes the level live to the running
    session (claude: session/set_config_option, kiro: /effort + cli.json
    overlay). Effort is Opus/Sonnet-only; on a non-capable model this is a
    persisted no-op (no live apply, no session reset).
    """
    # circular import: session_control imports this package's modules at module level.
    from kiro_crew.dashboard.session_control import (
        effort_commit_needs_reset,
        legacy_effort_base,
    )

    state: DashboardState = request.app["state"]
    name = request.match_info["slot"]
    slot = state._slots.get(name)
    if not slot:
        return slot_not_found()
    denied = deny_app_slot_access(request.get("app", ""), slot, name, "slot_reasoning_effort")
    if denied is not None:
        return denied
    body, body_err = await read_bounded_json(request)
    if body_err is not None:
        return body_err
    assert body is not None  # read_bounded_json returns (dict, None) on success
    effort = body.get("reasoning_effort", "")
    valid_efforts = get_reasoning_effort_values()
    if not isinstance(effort, str) or effort not in valid_efforts:
        return web.json_response(
            {
                "error": f"reasoning_effort must be one of: {', '.join(sorted(valid_efforts - {''}))}"
            },
            status=400,
        )
    refusal = relay_archive_refusal(slot)
    if refusal is not None:
        return refusal
    # Same serialization + transactional ordering as the agent switch: the
    # awaits below yield the event loop, so the section runs under the slot's
    # lock, and the slot is mutated only AFTER the switch actually took
    # effect (live update, deferral, or reset) — a failed request provably
    # changed nothing.
    # Two locks, in the order documented at _slot_switch_session_lock:
    # slot._lock, then the session lock. An ExitStack because the session
    # lock's KEY is only known after the in-lock read below, and locking on
    # any earlier read could leave this holding the wrong session lock.
    async with contextlib.AsyncExitStack() as _stack:
        await _stack.enter_async_context(slot._lock)
        # Re-authorize after the await above (see _slot_replaced_while_queued):
        # ``name`` can be recreated for a different app while this request
        # queued, and every read of ``slot`` below would be of the stale one.
        if _slot_replaced_while_queued(state, slot, name, request, "chat.slot_reasoning_effort"):
            return slot_not_found()
        # The session the switch will probe and, on the fallback path, reset —
        # ``effective_session_key``, never ``_history_key_for`` (see
        # api_chat_slot_model): a channel- or cron-born slot runs its turns
        # under its linked key, and the dashboard-prefixed spelling names a
        # session that never existed — the live-effort probe would see
        # nothing and the reset would "succeed" against nothing while the
        # live process kept the old effort. Resolved INSIDE the lock: the
        # binding can land while this request waits on it.
        session_key = effective_session_key(slot)
        # Now serialize against every OTHER alias slot on this same session.
        # slot._lock is created per _ChatSlot and so is DISJOINT across
        # aliases. Keyed on the value resolved just above -- the same one the
        # probe and reset below use -- so the lock provably guards them even if
        # a binding landed while this request waited on slot._lock (see
        # _slot_switch_session_lock).
        await _stack.enter_async_context(_slot_switch_session_lock(session_key))
        # Second lock-acquisition await, second re-check: a same-name
        # recreate lands during this wait just as easily as during the first.
        if _slot_replaced_while_queued(state, slot, name, request, "chat.slot_reasoning_effort"):
            return slot_not_found()
        # App isolation on the SESSION, not just the slot (the cancel routes'
        # policy), BEFORE the same-value fast path so the denial is
        # indistinguishable from a missing slot for every request shape.
        denied = _app_cancel_denied(request, slot, "chat.slot_reasoning_effort", session_key)
        if denied is not None:
            return denied
        _live = state.sessions.get_provider(session_key)
        if effort and isinstance(_live, AcpProvider) and not _live.accepts_effort_level(effort):
            # A level the live session's own vocabulary hides: refused here, so
            # it neither persists nor falls through to a session reset.
            return web.json_response(
                {
                    "error": f"reasoning_effort {effort!r} is not offered by this session",
                    "code": "effort_level_not_offered",
                },
                status=400,
            )
        try:
            await asyncio.to_thread(_remember_reasoning_effort_for_restore, effort)
        except (OSError, ValueError) as exc:
            logger.warning("Cannot retain effort selection: %s", exc)
            return web.json_response(
                {
                    "error": "reasoning effort persistence unavailable",
                    "code": "effort_marker_unavailable",
                },
                status=503,
            )
        provider = state.sessions.get_provider(session_key)
        legacy_model = slot.model
        legacy_base = ""
        if model_registry.split_effort_suffix(legacy_model)[1]:
            # The backend is only worth resolving when the pin carries a suffix.
            from kiro_crew.crewmate_harness import CrewmateHarnessUnavailable

            try:
                backend = (
                    provider.capabilities.backend
                    if isinstance(provider, AcpProvider)
                    else await _configured_backend_for_slot(slot)
                )
            except CrewmateHarnessUnavailable as exc:
                return web.json_response({"error": str(exc), "code": exc.code}, status=409)
            legacy_base = legacy_effort_base(
                legacy_model, pair_id_backend=backend in ACP_BACKENDS_MODEL_EFFORT_PAIR_IDS
            )

        def normalize_legacy_model() -> dict[str, str]:
            if not legacy_base or slot.model != legacy_model:  # type: ignore[union-attr]
                return {}
            slot.model = legacy_base  # type: ignore[union-attr]
            slot._dirty = True  # type: ignore[union-attr]
            return {"model": legacy_base}

        if slot.reasoning_effort == effort:
            # Re-picking the level already shown is still an explicit user
            # choice: bump the effort generation so a pending session_set_model
            # effort yields to it, as the model route bumps its own generation
            # on a same-value pick. Bumped here rather than on the write below,
            # which the setter skips as a same-value write, so a codex pin still
            # carrying a legacy ``[level]`` suffix gets the bump too.
            slot._effort_pick_gen += 1
            if not legacy_base:
                return web.json_response({"ok": True, "reasoning_effort": effort})
        logger.info("Slot %s reasoning_effort switched to %r", name, effort or "default")

        _updated_live: bool | None = False
        # Whether ``clear_effort`` handled the workspace overlay for a Default.
        # A Default committed without it marks the slot for its next spawn.
        _live_cleared = False
        # What this request saw of the session's turn, named on each outcome line
        # below: the gateway's own record of why a level went live or waited.
        replay_gap = _replay_gap_open(state, session_key)
        lease_seen = (
            f"live_session={provider is not None} "
            f"lease_held={state.sessions.is_busy(session_key) is True} replay_gap={replay_gap}"
        )
        outcome = ""
        if isinstance(provider, AcpProvider) and provider.supports_effort():
            # Guard against racing the in-flight prompt read loop: a live
            # change_effort issues session/set_config_option and its response wait
            # would call stdout.readline() concurrently with the streaming
            # _prompt_loop → dropped/misrouted frame or a stuck turn. The override
            # is already persisted on the slot, so defer the live push to the next
            # turn instead of pushing now or resetting (effort is a cheap knob).
            # change_effort handles both backends and persists the per-model
            # override + overlay. "" clears the slot's level → fall back to the
            # model default (kiro: /effort with the workspace default; claude: the
            # adapter's ``default`` live). A push the session cannot take live,
            # or one that failed, leaves _updated_live False for the reset below.
            # The push also defers while another holder has the session's turn
            # lease ("busy"): a channel turn that holds it has no prompt in flight
            # yet, which has_active_turn cannot see.
            outcome = (
                "busy"
                if provider.has_active_turn()
                else await _push_live_effort(state, session_key, provider, effort, name)
            )
        elif provider is None and replay_gap:
            # A cron or channel turn popped the session to re-claim it. Nothing is
            # live to push to, and the reset fallback below would tear down nothing
            # while it advanced the generation of the key that turn is re-claiming.
            outcome = "busy"
        if outcome == "busy":
            logger.info(
                "Slot %s deferred live effort push: a turn holds the session (%s)",
                name,
                lease_seen,
            )
            forgot = False
            if not effort and isinstance(provider, AcpProvider):
                # Default does now what a respawn reads, with no RPC under the
                # turn: the stored levels and the model's workspace cli.json
                # entry go, so neither this provider's respawn nor a reset
                # successor brings the old level back.
                if not await provider.forget_effort():
                    return web.json_response(
                        {
                            "error": "the workspace effort overlay is locked by another writer",
                            "code": "effort_overlay_busy",
                        },
                        status=409,
                    )
                state.sessions.record_effort_override(session_key, "")
                forgot = True
            # This path's success point: the override is recorded on the slot now
            # and pushed to the live session next turn. A Default with no live
            # session to forget it, or a rebind during the await above, leaves it
            # to the next spawn.
            slot.reasoning_effort = effort
            set_effort_overlay_clear_mark(
                slot, not effort and (not forgot or effective_session_key(slot) != session_key)
            )
            normalized = normalize_legacy_model()
            state.push_slots_update()
            return web.json_response(
                {"ok": True, "reasoning_effort": effort, "deferred": True, **normalized}
            )
        if outcome:
            _live_cleared = not effort and outcome in ("applied", "not_applied")
            if outcome == "refused":
                # A fixed sentence: the exception text can carry agent-authored
                # words, a path or a host. The push's log line keeps the detail.
                return web.json_response(
                    {
                        "error": "The agent did not accept the reasoning effort change.",
                        "code": "effort_refused",
                    },
                    status=400,
                )
            if outcome == "applied":
                _updated_live = True
            elif outcome == "overlay_busy":
                _updated_live = None
        elif not effort_commit_needs_reset(provider):
            # Model does not support effort: persist the slot value for when the
            # user switches to a capable model, but do not touch the live session.
            _updated_live = True
            logger.info(
                "Slot %s effort persisted (model not effort-capable) (%s)", name, lease_seen
            )

        if _updated_live is None:
            # clear_effort's third outcome: NOTHING changed -- not the workspace
            # overlay, not the provider's map. A bool cannot carry that here,
            # because both of its values commit the new slot value below (the
            # reset branch at the `slot.reasoning_effort = effort` before its
            # teardown, and the success path at the one before the final 200),
            # so either would show "default" while the overlay still holds the
            # old level and a respawn re-applies it. Commit nothing, reset
            # nothing, and let the caller retry once the other writer is done.
            return web.json_response(
                {
                    "error": "the workspace effort overlay is locked by another writer",
                    "code": "effort_overlay_busy",
                },
                status=409,
            )
        if _updated_live:
            # The live pick replaces the allocation's recorded effort override, so
            # a restart or reset successor starts on the level this session runs.
            state.sessions.record_effort_override(session_key, effort)

        if effective_session_key(slot) != session_key and _updated_live:
            # The slot was bound to a different session while change_effort /
            # clear_effort awaited its provider RPC. The push landed on the
            # session the slot WAS bound to, and change_effort already
            # persisted the per-model override + overlay — that cannot be
            # unwound, so a 409 here would claim a rollback that did not
            # happen and leave the slot value contradicting the persisted
            # override. Commit the slot value (it is what the new binding's
            # next cold start reads) and report the rebind as a warning.
            slot.reasoning_effort = effort
            set_effort_overlay_clear_mark(slot, not effort)
            normalized = normalize_legacy_model()
            state.push_slots_update()
            return web.json_response(
                {
                    "ok": True,
                    "reasoning_effort": effort,
                    **normalized,
                    "warning": "slot session was rebound during the switch; "
                    "the new binding applies on its next cold start",
                }
            )

        if not _updated_live:
            logger.info(
                "Slot %s effort %r not pushed live; resetting the session for it (%s)",
                name,
                effort or "default",
                lease_seen,
            )
            if effective_session_key(slot) != session_key:
                # Rebound while a FAILED live push awaited: the reset fallback
                # below would tear down the wrong session, and nothing is
                # committed yet on this path, so there is genuinely nothing
                # to roll back — answer the same 409 the model/workspace
                # handlers use so the retry resolves the current binding.
                return web.json_response(
                    {
                        "error": "slot session was rebound during the switch",
                        "code": "session_rebound",
                    },
                    status=409,
                )
            # Never tear down an in-flight turn (the model handler's policy,
            # and the _cancel_target subtlety: a RUNNING turn owns a captured
            # identity, so the key resolved above may not be the turn's).
            # Children guard, shared with reload/model: the reset tears down
            # the runtime attached sub-agents run on. Nothing is committed
            # yet, so a refusal here changes nothing.
            children_409 = await _subagents_attached_response(
                state, slot, session_key, "slot_reasoning_effort"
            )
            if children_409 is not None:
                return children_409
            # Probed AFTER the change_effort and children awaits above, in
            # the NO-AWAIT window before the commit and reset below; the
            # signals and the sibling-alias window are on _switch_target_busy.
            # The effort-capable live provider's active turn never reaches
            # this — the defer branch above already returned for it. A 409 is
            # retryable once the turn completes; nothing is committed yet.
            recheck = state.sessions.get_provider(session_key)
            if _switch_target_busy(state, slot, session_key, recheck):
                return web.json_response(
                    {"error": "a turn is in flight", "code": "turn_in_flight"}, status=409
                )
            # No live session (or live update failed): reset so the next cold
            # start picks up the new effort via the provider factory/overlay.
            # The effort is committed BEFORE the reset: a message send landing
            # while the reset await is in flight cold-starts a session from
            # the slot's CURRENT value, so the new effort must already be
            # visible. A failing teardown does NOT undo the switch (the reset
            # pops the session first, so every replacement runs the new
            # value) and is reported as a success with a warning — a 500
            # would make the acting tab keep the OLD store value for a
            # switch that actually happened.
            prior_effort = slot.reasoning_effort
            prior_mark = slot._effort_overlay_clear
            # A rebind during the reset can adopt a peer's binding; roll back only into this one.
            binding = slot._binding
            slot.reasoning_effort = effort
            set_effort_overlay_clear_mark(slot, not effort and not _live_cleared)
            teardown_incomplete = False
            reset_ok = True
            try:
                # A POST-POP teardown raise does NOT undo the switch (the
                # reset pops the session first, so every replacement runs the
                # new value) and is answered as a success with a warning —
                # but only once the helper has verified the raise came AFTER
                # the session pop. A PRE-POP raise means the old session
                # survives on the old effort, so the helper propagates it and
                # this request restores the prior effort and answers 500.
                # The helper resets with skip_if_busy=True, which keeps this
                # handler's decline ladder below:
                # SessionManager.reset evaluates busyness atomically with the
                # session pop, so a turn that slipped into the residue (or
                # holds the semaphore before its prompt is in flight, which
                # has_active_turn cannot see) is declined here instead of torn
                # down mid-stream. The helper's None verdict marks the
                # degraded post-pop teardown; a bool verdict is the reset
                # outcome the ladder reads.
                reset_verdict = await _reset_slot_session_or_warn(
                    state, slot, session_key, switch_kind="reasoning_effort"
                )
            except Exception:
                # The identity probe proved the pop never happened: the old
                # session is still alive on the old effort, so the committed
                # value describes a switch that did not take and the acting
                # tab keeps its OLD store value on the 500. Restore the prior
                # effort (only if this request's write still stands) and
                # re-push so clients and persisted state land on the truth,
                # then let the raise escape as a 500.
                if slot._binding is binding and slot.reasoning_effort == effort:
                    slot.reasoning_effort = prior_effort
                    set_effort_overlay_clear_mark(slot, prior_mark)
                slot._dirty = True
                state.push_slots_update()
                raise
            if reset_verdict is None:
                teardown_incomplete = True
            else:
                reset_ok = reset_verdict
            if not reset_ok and not teardown_incomplete:
                # Disambiguate the decline FAIL-CLOSED (the workspace
                # handler's template): live provider mid-turn → roll back and
                # 409; live IDLE provider → retry once; no live provider →
                # nothing to tear down, the next message cold-starts under
                # the new effort.
                busy_provider = state.sessions.get_provider(session_key)
                if isinstance(busy_provider, LLMProvider):
                    if busy_provider.has_active_turn():
                        # Only this request's own write: a tab sharing the level may
                        # have written a newer one during the reset await.
                        if slot._binding is binding and slot.reasoning_effort == effort:
                            slot.reasoning_effort = prior_effort
                            set_effort_overlay_clear_mark(slot, prior_mark)
                        return web.json_response(
                            {"error": "a turn is in flight", "code": "turn_in_flight"},
                            status=409,
                        )
                    # Retry through the same probing helper: a pre-pop raise on
                    # the retry propagates (restore + 500) exactly as the first
                    # attempt, and a post-pop raise becomes the committed 200 +
                    # warning below.
                    try:
                        reset_verdict = await _reset_slot_session_or_warn(
                            state,
                            slot,
                            session_key,
                            switch_kind="reasoning_effort",
                        )
                    except Exception:
                        if slot._binding is binding and slot.reasoning_effort == effort:
                            slot.reasoning_effort = prior_effort
                            set_effort_overlay_clear_mark(slot, prior_mark)
                        slot._dirty = True
                        state.push_slots_update()
                        raise
                    if reset_verdict is None:
                        teardown_incomplete = True
                    else:
                        reset_ok = reset_verdict
                    if (
                        not reset_ok
                        and not teardown_incomplete
                        and state.sessions.get_provider(session_key) is not None
                    ):
                        if slot._binding is binding and slot.reasoning_effort == effort:
                            slot.reasoning_effort = prior_effort
                            set_effort_overlay_clear_mark(slot, prior_mark)
                        return web.json_response(
                            {"error": "a turn is in flight", "code": "turn_in_flight"},
                            status=409,
                        )
            if effective_session_key(slot) != session_key:
                # Same check after the reset await as after the live push:
                # the session torn down is not the slot's, so the
                # commit would advertise an effort a session that never saw
                # the switch does not run. The teardown itself was harmless
                # (that session was idle and already unbound); roll back and
                # let the retry resolve the current binding.
                if slot._binding is binding and slot.reasoning_effort == effort:
                    slot.reasoning_effort = prior_effort
                    set_effort_overlay_clear_mark(slot, prior_mark)
                return web.json_response(
                    {
                        "error": "slot session was rebound during the switch",
                        "code": "session_rebound",
                    },
                    status=409,
                )
            # The reset path is committed: mark the boundary in the
            # transcript, inside both locks. The live-push, deferral and
            # not-effort-capable paths reset nothing and append nothing, and so
            # does a same-level re-pick that only normalizes a legacy pin.
            if prior_effort != effort:
                await _append_session_switch_notice(slot, "reasoning_effort", effort or "default")
            if teardown_incomplete:
                normalized = normalize_legacy_model()
                state.push_slots_update()
                return web.json_response(
                    {
                        "ok": True,
                        "reasoning_effort": effort,
                        **normalized,
                        "warning": _TEARDOWN_INCOMPLETE_WARNING,
                    }
                )
        # Live-update and not-effort-capable paths commit here. The reset
        # path commits before its reset, and assigning again is a no-op.
        slot.reasoning_effort = effort
        if _updated_live:
            set_effort_overlay_clear_mark(slot, not effort and not _live_cleared)
        normalized = normalize_legacy_model()
    state.push_slots_update()
    return web.json_response({"ok": True, "reasoning_effort": effort, **normalized})


async def api_chat_slot_ultracode(request: web.Request) -> web.Response:
    """POST /api/chat/slots/{slot}/ultracode — turn the session's ultracode switch on or off.

    Body: ``{"enabled": true | false}``; answers ``{"ok": true, "ultracode": <read-back>}``.
    The refusals are :func:`_write_session_switch`'s, with the ``ultracode_`` codes.
    """
    return await _write_session_switch(
        request,
        "ultracode",
        "ultracode",
        read=lambda provider: provider.ultracode_enabled(),
        write=lambda provider, enabled: provider.set_ultracode(enabled),
    )


async def api_chat_slot_fast_mode(request: web.Request) -> web.Response:
    """POST /api/chat/slots/{slot}/fast — turn the session's Fast mode switch on or off.

    Body: ``{"enabled": true | false}``; answers ``{"ok": true, "fast": <read-back>}``.
    The refusals are :func:`_write_session_switch`'s, with the ``fast_`` codes.
    """
    return await _write_session_switch(
        request,
        "fast",
        "Fast mode",
        read=lambda provider: provider.fast_mode_enabled(),
        write=lambda provider, enabled: provider.set_fast_mode(enabled),
    )


async def api_chat_slot_auto_mode(request: web.Request) -> web.Response:
    """POST /api/chat/slots/{slot}/auto-mode — move the session out of its harness's auto mode.

    Body: ``{"enabled": false}``; answers ``{"ok": true, "auto_mode": false}`` once the
    session has left it, and the same, with nothing sent, for a session already off. Only off is written: ``{"enabled": true}`` is refused (400
    ``auto_mode_on_not_offered``) and nothing is sent, so the dashboard never puts a
    session into a mode that approves calls without asking Crew. The other refusals are
    :func:`_write_session_switch`'s, with the ``auto_mode_`` codes.
    """
    return await _write_session_switch(
        request,
        "auto_mode",
        "auto mode",
        read=lambda provider: provider.auto_mode_enabled(),
        write=lambda provider, _enabled: provider.leave_auto_mode(),
        off_only=True,
    )


def _approve_for_me_field(state: DashboardState, slot: _ChatSlot, backend: str) -> dict[str, bool]:
    """``{"approve_for_me": <on?>}`` for a slot on a harness that offers it, else ``{}``.

    Read from the dashboard's own record, not the session: the engine lists the
    option only after an opted-in restart, and the slot has no session in between.
    """
    if (
        backend not in ACP_BACKENDS_APPROVE_FOR_ME
        or not approve_for_me_offered_on(slot)
        or not approve_for_me_engine_supported()
    ):
        # An engine not known to send its verdict to Crew gets no row at all.
        return {}
    return {"approve_for_me": approve_for_me_picker_shows(state, effective_session_key(slot))}


async def _restart_for_approve_for_me(
    state: DashboardState, slot: _ChatSlot, session_key: str
) -> bool:
    """End the slot's idle session so its next start picks up the engine switch.

    False when a turn holds the session, or waits on a person (a permission card,
    a question): nothing is torn down and nothing pending is answered for them.
    The record is already changed, so the turn's next settle holds the option off,
    every verdict the engine sends meanwhile takes the card (the owner check now says
    no), and the restart waits for an idle session.

    With no session yet there is nothing to end, but the chat's background start may
    be on its way with the switch as it was: the count makes that start end itself
    (``eager_spawn._slot_binding``), so the next message starts an engine with this pick.
    """
    provider = state.sessions.get_provider(session_key)
    if provider is None:
        slot._approve_for_me_missed_restarts += 1
        return True
    if _switch_target_busy(state, slot, session_key, provider):
        return False
    return bool(await _reset_slot_session(state, slot, session_key, skip_if_busy=True))


async def end_approve_for_me(
    state: DashboardState, slots: list[_ChatSlot], caller: str = "dashboard:mode"
) -> None:
    """Drop the person's approve-for-me on *slots* after another mode was picked.

    The key leaves the record at once, before any await: a newer pick made during a
    restart below is never undone. Every inheriting worker below then takes what the chat
    still carries (a lower-only walk): its key goes, and so does a Reads or Trust a busy
    worker kept below the mode the chat held.
    An idle session is restarted, so its next start runs with the engine switch off. A
    busy one is held off by the turn's owner check: its next call KAS approves cancels
    the turn, and the next turn writes the option off.
    """
    keys = approve_for_me_keys(state)
    ended = [slot for slot in slots if effective_session_key(slot) in keys]
    for slot in ended:
        keys.discard(effective_session_key(slot))
    for slot in ended:
        try:
            _apply_inherited_postures(state, slot, may_raise=False, audit_caller=lambda _c: caller)
        except Exception:  # an inherited key whose creator lost the mode counts for nothing
            logger.warning("Could not lower the workers of slot %s", slot.key, exc_info=True)
    for slot in ended:
        try:
            await _restart_for_approve_for_me(state, slot, effective_session_key(slot))
        except Exception as exc:
            logger.warning(
                "approve-for-me restart failed for slot %s: %s: %s",
                slot.key,
                type(exc).__name__,
                exc,
            )


async def api_chat_slot_approve_for_me(request: web.Request) -> web.Response:
    """POST /api/chat/slots/{slot}/approve-for-me — let KAS approve calls on its own.

    Body: ``{"enabled": true | false}``; answers ``{"ok": true, "approve_for_me":
    <bool>}``. Dashboard owner only. Only a slot on a harness in
    ``ACP_BACKENDS_APPROVE_FOR_ME`` takes it (409 ``approve_for_me_not_offered``), and
    never one a person does not drive from the dashboard: app-owned, unattended,
    cron, or tied to a messaging channel (409 ``approve_for_me_not_owners``).
    Turning it on is checked against the ``approval_modes`` policy (403
    ``mode_disabled_by_policy``) and first puts the slot back to Normal. Either way
    the slot's idle session is restarted so the next message starts its engine with
    the switch set; a running turn refuses with 409 ``turn_in_flight`` and changes
    nothing. The workers the slot created that follow its mode follow the change
    (``approve_for_me_lineage``).
    """
    state: DashboardState = request.app["state"]
    name = request.match_info["slot"]
    slot = state._slots.get(name)
    if slot is None:
        return slot_not_found()
    denied = await deny_session_approval_caller(request, "slot_approve_for_me")
    if denied is not None:
        return denied
    if request.get("app") or request.get("internal_auth") is True:
        return web.json_response(
            {
                "error": "approve for me is set from the dashboard only",
                "code": "approve_for_me_owner_only",
            },
            status=403,
        )
    body, body_err = await read_bounded_json(request)
    if body_err is not None:
        return body_err
    assert body is not None  # read_bounded_json returns (dict, None) on success
    enabled = body.get("enabled")
    if not isinstance(enabled, bool):
        return web.json_response(
            {"error": "enabled must be true or false", "code": "invalid_value"}, status=400
        )
    mode = APPROVE_FOR_ME_MODE
    # A teammate's press is recorded under their own subject; the owner's keeps its label.
    subject = str(request.get("user") or "teammate") if _shared_crew_teammate(request) else ""

    def named(label: str) -> str:
        return ":".join((label, subject)) if subject else label

    async with contextlib.AsyncExitStack() as _stack:
        await _stack.enter_async_context(slot._lock)
        if _slot_replaced_while_queued(state, slot, name, request, "chat.slot_approve_for_me"):
            return slot_not_found()
        session_key = effective_session_key(slot)
        await _stack.enter_async_context(_slot_switch_session_lock(session_key))
        if _slot_replaced_while_queued(state, slot, name, request, "chat.slot_approve_for_me"):
            return slot_not_found()
        from kiro_crew.dashboard.deny_override import teammate_access_ended, teammate_still_acting

        if not teammate_still_acting(request):
            # Admitted before the two locks above: a revoke meanwhile ends it.
            return teammate_access_ended()
        provider = state.sessions.get_provider(session_key)
        if isinstance(provider, AcpProvider):
            backend = provider.capabilities.backend
        else:
            backend = await _configured_backend_for_slot(slot)
        if enabled and not approve_for_me_offered_on(slot):
            # Turns no person at the dashboard sent keep Crew's own checks.
            return web.json_response(
                {
                    "error": "approve for me is offered only on a chat you drive here",
                    "code": "approve_for_me_not_owners",
                },
                status=409,
            )
        if backend not in ACP_BACKENDS_APPROVE_FOR_ME or (
            enabled and not await asyncio.to_thread(approve_for_me_refresh_engine_support)
        ):
            # Only an engine known to send its verdict to Crew may hold it on.
            return web.json_response(
                {
                    "error": "this session offers no approve-for-me",
                    "code": "approve_for_me_not_offered",
                },
                status=409,
            )
        if enabled and (
            not approve_for_me_permitted()
            or approve_for_me_profile_binds(session_key, getattr(slot, "agent", "") or "")
        ):
            # The policy does not permit the mode, or a governance profile binds the
            # session and may narrow it: the owner check would hold it off anyway.
            return _deny_approval_mode(
                caller=named("dashboard:approve_for_me"),
                operation=f"mode_change:{mode}",
                mode=mode,
                resource=slot.key,
            )
        from kiro_crew.dashboard import chat_trust_restart, mode_scope
        from kiro_crew.dashboard.crewmate_approval import seed_before_pick

        if enabled and await mode_scope.overtaken(request, state, slot, mode):
            return mode_scope.superseded_response()
        # A teammate's admission, apart from the pick order: asked before the pick takes
        # its place and once more at the write.
        admitted = (lambda: teammate_still_acting(request)) if subject else None
        if admitted is not None and not admitted():
            return teammate_access_ended()
        # Before this pick's first write: an All chats press in flight yields to it.
        undo_pick = mode_scope.begin_pick(state, slot, own=enabled)
        await mode_scope.until_kept_is_read(state)
        if enabled:
            await seed_before_pick(state, [slot])
        keys = approve_for_me_keys(state)
        was_on = session_key in keys
        picked = slot.key

        def _audit_pick() -> None:
            try:
                sel().log_api_access(
                    caller=named("dashboard:approve_for_me"),
                    operation=f"mode_change:{mode}",
                    outcome="enabled" if enabled else "disabled",
                    resources=picked,
                )
            except Exception:
                logger.warning("SEL audit failed for approve-for-me change", exc_info=True)

        if was_on == enabled:
            # Already so: nothing changes, so a running turn is no reason to refuse.
            # A pick of it is still this chat's own (All chats then leaves it alone).
            if enabled:
                # A person's own pick: a worker that inherited it stops following, and
                # that change to its own mode is saved first, then audited.
                inherited = getattr(slot, "_posture_inherited", False) is True
                if inherited and not await mode_scope.save_widening(
                    state, [slot], mode, owner_set=True, pick=undo_pick, makes_own=True
                ):
                    undo_pick()
                    return mode_scope.not_saved_response()
                if admitted is not None and not admitted():
                    # A revoke during the waits above: the mode does not become its own.
                    undo_pick()
                    return teammate_access_ended()
                if session_key not in keys or not undo_pick.is_newest():
                    # Its creator's change, or a newer pick here, took the mode meanwhile.
                    undo_pick()
                    return web.json_response(
                        {"error": "a newer change decides", "code": "pick_superseded"},
                        status=409,
                    )

                owner = slot

                def _make_own() -> None:
                    _apply_inherited_postures(state, owner, may_raise=True, audit_caller=named)
                    if inherited:
                        _audit_pick()

                await mode_scope.after_pick(
                    state, slot, owner_set=True, pick=undo_pick, mode=mode, then=_make_own
                )
                state.push_slots_update()
            else:
                # The one it kept over a restart can still be on its way back to it.
                chat_trust_restart.note_mode_pick(state, slot, "normal")
                await mode_scope.record_or_notify(state)
            return web.json_response({"ok": True, "approve_for_me": enabled})
        if _switch_target_busy(state, slot, session_key, provider):
            undo_pick()
            return web.json_response(
                {"error": "a turn is in flight", "code": "turn_in_flight"}, status=409
            )
        # Saved before it takes effect, once every check above passed: a record the
        # disk refused turns nothing on.
        if enabled and not await mode_scope.save_widening(
            state, [slot], "approve_for_me", owner_set=True, pick=undo_pick
        ):
            undo_pick()
            return mode_scope.not_saved_response()

        def _undo_on_raise(exc_type: object, _exc: object, _tb: object) -> bool:
            # A raise below releases the saved entry, as each refusal below does.
            if exc_type is not None:
                undo_pick()
            return False

        _stack.push(_undo_on_raise)

        def _walk(*, may_raise: bool = True) -> None:
            # The workers this chat created that follow its mode take what it holds now.
            # Only a pick that took effect makes the chat's mode its own and raises.
            _apply_inherited_postures(state, slot, may_raise=may_raise, audit_caller=named)

        landed = False

        if enabled:
            answer = await apply_approval_mode(
                state,
                mode="normal",
                slot=slot,
                slot_key=slot.key,
                request_app="",
                cron_creator="",
                audit_caller=named,
                still_live=undo_pick.is_newest,
                admitted=admitted,
                cascade=False,
            )
            if answer.status != 200:
                undo_pick()
                return answer
            # A pick refused from here leaves the chat on Normal, still following its
            # creator: its workers are lowered to that and take nothing more.
            _stack.callback(lambda: None if landed else _walk(may_raise=False))
        if not undo_pick.is_newest():
            # A newer pick in this chat began while this one wrote: it decides.
            undo_pick()
            return web.json_response(
                {"error": "a newer pick decides", "code": "pick_superseded"}, status=409
            )
        if admitted is not None and not admitted():
            undo_pick()
            return teammate_access_ended()
        from kiro_crew.dashboard.approve_for_me import applies_now

        if enabled and not applies_now(slot):
            # A policy or a profile bound the chat during the awaits above.
            undo_pick()
            return _deny_approval_mode(
                caller=named("dashboard:approve_for_me"),
                operation=f"mode_change:{mode}",
                mode=mode,
                resource=slot.key,
            )
        if enabled:
            keys.add(session_key)
        else:
            keys.discard(session_key)

        def _put_back() -> None:
            if was_on:
                keys.add(session_key)
            else:
                keys.discard(session_key)
            undo_pick()

        try:
            restarted = await _restart_for_approve_for_me(state, slot, session_key)
        except BaseException:
            # Before the walk on the way out, so it reads the mode the chat ends on.
            _put_back()
            raise
        if not restarted:
            # A turn started after the busy check: put the record back.
            _put_back()
            return web.json_response(
                {"error": "a turn is in flight", "code": "turn_in_flight"}, status=409
            )
        if not enabled:
            chat_trust_restart.note_mode_pick(state, slot, "normal")
            _walk()
        landed = True
    _audit_pick()
    from kiro_crew.dashboard import mode_scope

    # A pick in this chat: its own, recorded for a restart, and it ends its own YOLO. One
    # walk, from the mode the chat ends on, once its YOLO ended: only an idle worker takes
    # the mode, and a busy one keeps what it holds below Trust.
    await mode_scope.after_pick(
        state,
        slot,
        owner_set=True,
        pick=undo_pick,
        mode=mode if enabled else "normal",
        then=_walk if enabled else None,
    )
    state.push_slots_update()
    logger.info("Slot %s approve_for_me switched to %s", name, enabled)
    return web.json_response({"ok": True, "approve_for_me": enabled})


async def _write_session_switch(
    request: web.Request,
    key: str,
    switch_name: str,
    *,
    read: Callable[[LLMProvider], bool | None],
    write: Callable[[LLMProvider, bool], Awaitable[bool | None]],
    off_only: bool = False,
) -> web.Response:
    """Write one of the session's on/off switches and answer the value it reads back.

    *key* is the switch's ``selection-capabilities`` key, the key of the answer and
    the prefix of its error codes; *switch_name* is how an error names it. *read*
    and *write* reach the provider's reader and writer. Only a live session that
    advertises the switch takes it (409 ``<key>_not_offered``), and never while a
    turn runs (409 ``turn_in_flight``): the write's response wait would read the
    harness's output beside the streaming turn, the hazard the effort route defers
    its live push for. A write the adapter rejects answers 502 ``<key>_refused``.
    Nothing is persisted here: the switch is the adapter's own per-session state.
    A switch that is *off_only* refuses ``enabled: true`` (400 ``<key>_on_not_offered``)
    before the session is read or anything is sent.
    """
    state: DashboardState = request.app["state"]
    name = request.match_info["slot"]
    slot = state._slots.get(name)
    if slot is None:
        return slot_not_found()
    denied = deny_app_slot_access(request.get("app", ""), slot, name, f"slot_{key}")
    if denied is not None:
        return denied
    body, body_err = await read_bounded_json(request)
    if body_err is not None:
        return body_err
    assert body is not None  # read_bounded_json returns (dict, None) on success
    enabled = body.get("enabled")
    if not isinstance(enabled, bool):
        return web.json_response(
            {"error": "enabled must be true or false", "code": "invalid_value"}, status=400
        )
    if off_only and enabled:
        return web.json_response(
            {
                "error": f"{switch_name} can only be turned off here",
                "code": f"{key}_on_not_offered",
            },
            status=400,
        )
    # The lock order and re-checks of the effort route: a model switch on the same
    # session must not run its own config write beside this one.
    async with contextlib.AsyncExitStack() as _stack:
        await _stack.enter_async_context(slot._lock)
        if _slot_replaced_while_queued(state, slot, name, request, f"chat.slot_{key}"):
            return slot_not_found()
        session_key = effective_session_key(slot)
        await _stack.enter_async_context(_slot_switch_session_lock(session_key))
        if _slot_replaced_while_queued(state, slot, name, request, f"chat.slot_{key}"):
            return slot_not_found()
        denied = _app_cancel_denied(request, slot, f"chat.slot_{key}", session_key)
        if denied is not None:
            return denied
        provider = state.sessions.get_provider(session_key)
        if not isinstance(provider, LLMProvider) or read(provider) is None:
            return web.json_response(
                {
                    "error": f"this session offers no {switch_name} switch",
                    "code": f"{key}_not_offered",
                },
                status=409,
            )
        # The write also holds the session's turn lease until its reply is in
        # (_take_turn_lease).
        if (
            _switch_target_busy(state, slot, session_key, provider)
            or (lease_key := await _take_turn_lease(state, session_key)) is None
        ):
            return web.json_response(
                {"error": "a turn is in flight", "code": "turn_in_flight"}, status=409
            )
        try:
            value = await write(provider, enabled)
        except Exception as exc:
            logger.warning(
                "%s write (%s) failed for slot %s: %s: %s",
                key,
                enabled,
                name,
                type(exc).__name__,
                exc,
            )
            # A fixed sentence: the exception text can carry agent-authored words,
            # a path or a host. The log line above keeps the detail for the owner.
            return web.json_response(
                {
                    "error": f"The agent did not accept the {switch_name} change.",
                    "code": f"{key}_refused",
                },
                status=502,
            )
        finally:
            state.sessions.release(lease_key, wake_queue=True)
    logger.info("Slot %s %s switched to %s", name, key, value)
    return web.json_response({"ok": True, key: value})
