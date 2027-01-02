"""Model selection: ``POST /api/chat/slots/{slot}/model``, the bulk
``POST /api/chat/slots/model``, and the live switch the per-slot route tries before
it relaunches the session.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from typing import TYPE_CHECKING, Any

from aiohttp import web

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable

    from kiro_crew.dashboard.chat_handlers import (
        _TEARDOWN_INCOMPLETE_WARNING,
        JEV_ROUTE_MODEL,
        MODEL_NAMESPACE_ACP,
        AcpModelUnavailable,
        AcpProvider,
        DashboardState,
        KiroCrewConfig,
        LLMProvider,
        SlotAgentSwitchCaller,
        _app_cancel_denied,
        _append_session_switch_notice,
        _ChatSlot,
        _CommitToken,
        _context_usage_payload,
        _normalize_model,
        _owner_denial_response,
        _push_live_effort,
        _remember_reasoning_effort_for_restore,
        _reset_slot_session,
        _reset_slot_session_or_warn,
        _slot_replaced_while_queued,
        _slot_switch_session_lock,
        _subagents_attached_response,
        _switch_target_busy,
        _sync_served_model,
        _take_turn_lease,
        app_owns_slot_session,
        capabilities_of,
        config_options_refuse_auto,
        deny_app_slot_access,
        effective_session_key,
        get_reasoning_effort_values,
        is_relay_archive,
        logger,
        model_registry,
        pick_epoch_host,
        provider_model_pin_refused,
        provider_raw_model,
        read_bounded_json,
        relay_archive_refusal,
        sel,
        slot_not_found,
        subagents_attached_async,
    )


def _model_rejected_reason(
    model_name: str,
    backend: str | None = None,
    *,
    session_keys: Iterable[str | None] | None = None,
) -> str | None:
    """Reason to reject ``model_name`` for the harness that will run it, or None.

    The dashboard model dropdown falls back to canonical registry keys (e.g.
    ``fable-5-1m``) when /api/models is unavailable (gateway restart / kiro-cli
    cold-start timeout). On a harness whose model-id namespace has no id for
    such a key it is a DISPLAY identifier (kiro-cli answers -32603 "model not
    available"), and persisting one into ``slot.model`` breaks the next turn.
    This guard is defense-in-depth behind the frontend's auto-only fallback: a
    stale client, a direct API call, or the openai-compat path can never persist
    one. ``auto`` and ``""`` (provider default) always pass.

    Whether a canonical key is display-only is a property of the backend's
    MODEL-ID NAMESPACE (``capabilities_for(backend).model_id_namespace``), the
    same field :func:`_wire_model_id` reads to translate it: on a provider
    namespace whose registry row carries an id (``claude_code`` maps
    ``fable-5-1m`` to its Bedrock id) the key is translated there, so it passes
    here. ``agent.provider`` cannot answer this -- its only value is ``acp`` for
    every harness.

    *backend* lets a caller that already resolved the harness supply it, so this
    adds no config read of its own: ``KiroCrewConfig.load()`` deep-copies the
    validated dict even on a cache hit, and on a miss it reads and validates
    files. Omit it and the harness is resolved from config -- only for a
    canonical key, the one value whose answer depends on it. *session_keys*
    then names the sessions the pick lands on, each routed through the same
    member-aware gate the provider factory uses; the key must pass on every one
    of them. With neither, the configured default harness decides.
    """
    if not model_name or model_name == "auto":
        return None
    if not model_registry.is_canonical_key(model_name):
        return None
    if backend is not None:
        backends: list[str] = [backend]
    else:
        from kiro_crew.crewmate_harness import CrewmateHarnessUnavailable, crewmate_backend_pin
        from kiro_crew.members import select_provider_backend, session_backend_pick

        cfg = None
        try:
            cfg = KiroCrewConfig.load()
            default_backend = cfg.agent.acp_backend or ""
            member_backend = cfg.agent.member_acp_backend or ""
        except Exception:  # pragma: no cover - config load is resilient
            default_backend, member_backend = "", ""
        keys = list(session_keys or ())

        def _backend_of(k: str | None) -> str:
            if cfg is None:  # pragma: no cover - config load is resilient
                return default_backend
            # A session created on a harness is judged on that harness.
            pick = session_backend_pick(k)
            return select_provider_backend(
                k,
                member_backend,
                default_backend,
                backend_override=pick,
                crew_backend=crewmate_backend_pin(cfg, k) if pick is None else None,
                required_pick=None,
            )

        try:
            backends = [_backend_of(k) for k in keys] if keys else [default_backend]
        except CrewmateHarnessUnavailable as exc:
            # A crewmate whose pinned harness cannot start takes no model at all.
            return str(exc)
    from kiro_crew.agent_sdk.capabilities import capabilities_for
    from kiro_crew.crewmate_harness import harness_label

    entry = model_registry.get_entry(model_name) or {}
    for name in dict.fromkeys(backends):
        namespace = capabilities_for(name).model_id_namespace
        if namespace != MODEL_NAMESPACE_ACP and entry.get("providers", {}).get(namespace):
            continue
        # The harness by the name the dashboard shows it under, never the raw id.
        return (
            f"{model_name!r} is a display-only model identifier the "
            f"{harness_label(name or 'kiro')} harness does not accept; "
            f"select a listed model or 'auto'."
        )
    return None


def _is_jev_route_pick(raw: object) -> bool:
    """Whether a request body's ``model`` is the "Auto (decision model)" sentinel.

    Exact identity on a stripped string. A near-miss spelling is NOT this entry
    and falls through to the ordinary model path, where the guard refuses it --
    resolving it loosely would turn a typo into paid third-party egress.
    """
    return isinstance(raw, str) and raw.strip() == JEV_ROUTE_MODEL


def _wire_model_id(provider: AcpProvider, model_name: str) -> str:
    """Translate a canonical model key into the id THIS backend accepts.

    ``slot.model`` holds a canonical/wire value while ``session/set_model`` only
    accepts the backend's own ids — two namespaces. Mirrors the normalisation the
    warm-pool post-claim switch does in ``SessionManager``: a backend on the
    native ``acp`` namespace wants the bare dotted id via ``to_acp_id`` (which
    translates canonical keys and passes kiro's own ids through unchanged), while
    one on its own provider namespace wants that namespace's id (for
    claude-agent-acp, ``global.anthropic.*``).

    Which namespace is asked as a CAPABILITY, not read off the harness's name:
    ``SessionCapabilities.model_id_namespace``. The same field also answers
    whether "provider default" is expressible, because that is a property of the
    namespace — the native one carries the real id ``auto`` and a provider
    namespace has no id meaning "choose for me".

    Returns "" when the change cannot be expressed as a ``set_model`` on this
    backend, which tells the caller to fall back to a session reset.
    """
    # "" (Inherited, or no pick) and the literal "auto" both mean "provider
    # default", except on KAS below, where only "auto" is an Auto pick.
    is_default = model_name in ("", "auto")
    namespace = capabilities_of(provider).model_id_namespace
    if namespace != MODEL_NAMESPACE_ACP:
        # No id on this namespace means "let the server choose", so returning to
        # default needs a reset.
        return "" if is_default else model_registry.to_provider_id(model_name, namespace)
    if is_default:
        if model_name == "auto" and capabilities_of(provider).model_auto_switches_in_place:
            # KAS advertises no list, and a reset would reload the session on the
            # model it runs; ``auto`` is what a new KAS session runs. Only a known
            # select that leaves it out keeps the reset. ``""`` (Inherited) is no
            # Auto pick here: it keeps the reset, whose cold start runs the
            # inherited model.
            options = getattr(provider.client, "acp_config_options", None)
            return "" if config_options_refuse_auto(options) else "auto"
        # kiro DOES express Auto as a real model id — but only switch to it when
        # this session's backend actually advertised it.
        advertised = {m.get("modelId", "") for m in provider.available_models()}
        return "auto" if "auto" in advertised else ""
    return model_registry.to_acp_id(model_name)


def _auto_repick_moves_session(provider: LLMProvider | None, model_name: str) -> bool:
    """Whether an Auto pick on a slot that already holds ``auto`` must still go live.

    On KAS a slot can hold ``auto`` while its live session runs a concrete model:
    a reopened chat comes back on the model it ran, and a start inherits kiro-cli's
    ``chat.defaultModel``. Picking Auto again there is a request to move the
    session, so the same-value shortcut must not answer it; the live switch below
    judges and sends it as it does any Auto pick. Every other harness, a KAS
    session already on ``auto`` or on a model not yet known, and one whose known
    select leaves ``auto`` out (``_wire_model_id`` keeps the reset there) keep the
    shortcut.
    """
    if model_name != "auto" or not isinstance(provider, AcpProvider):
        return False
    if not capabilities_of(provider).model_auto_switches_in_place:
        return False
    running = provider_raw_model(provider.client)
    return bool(running) and running != "auto" and _wire_model_id(provider, "auto") == "auto"


async def _reapply_effort_after_live_switch(
    name: str, slot: _ChatSlot, provider: AcpProvider
) -> bool:
    """Re-apply the slot's reasoning effort to the model we just switched to.

    The kiro effort overlay is written before every (re)spawn, so a cold start
    picks the level up for free. An in-place switch never respawns, so without
    this the new model would run at its own default while the UI still reports
    the slot's level. Pushes it live through the same provider calls
    ``api_chat_slot_reasoning_effort`` uses.

    Returns False to ask the caller for a reset, which re-applies effort through
    the provider factory instead.
    """
    try:
        # Through the class: the shared body the provider's own set_model runs.
        return await AcpProvider.reapply_live_effort(provider, slot.reasoning_effort)
    except Exception as exc:
        if getattr(exc, "command_refused", False) is True:
            # kiro-cli refused the level for this model and nothing changed; a
            # reset would cold-start on the same level and lose the live session.
            logger.warning(
                "Effort re-apply after live model switch refused for slot %s: %s", name, exc
            )
            return True
        logger.warning(
            "Effort re-apply after live model switch failed for slot %s: %s: %s"
            " — falling back to reset",
            name,
            type(exc).__name__,
            exc,
        )
        return False


async def _try_live_model_switch(
    name: str, slot: _ChatSlot, provider: LLMProvider | None, model_name: str
) -> bool:
    """Apply a model change to the LIVE session instead of tearing it down.

    ``session/set_model`` switches the model on a running kiro-cli session.
    Verified against kiro-cli 2.15.1: acked synchronously, carries the existing
    conversation across the switch (including across vendors), sticks over
    subsequent turns, and switches back. That makes a session reset
    unnecessary for an idle slot — and the reset is expensive twice over, since
    it kills the whole process tree now AND forces the next message to
    cold-start and replay a compressed transcript.

    Returns True when the live session owns *model_name*. False means the caller
    must fall back to a reset — including when there is no live session at all,
    where the reset is an O(1) no-op teardown but still routes through
    ``_reset_slot_session``'s pending-wait cleanup.
    """
    if not isinstance(provider, AcpProvider):
        return False
    if provider.has_active_turn():
        # Same hazard api_chat_slot_reasoning_effort documents: awaiting a
        # response mid-turn races the streaming prompt loop on stdout for the
        # non-multiplexed client. Every caller holds the session's turn lease
        # across this call, so no turn can start under it, and a caller whose
        # lease is held elsewhere defers the pick instead; this is defense in
        # depth for any future caller — decline the live switch rather than
        # race the stream.
        return False
    wire = _wire_model_id(provider, model_name)
    if not wire:
        return False
    try:
        await provider.client.set_model(wire)
    except AcpModelUnavailable:
        # NOT a "the call didn't land" failure, so the reset fallback below is
        # the wrong recovery: it would tear down the live conversation and then
        # cold-start on a DIFFERENT model while the caller reported success.
        # Propagate so the handler answers 4xx and the slot keeps its old model.
        raise
    except Exception as exc:
        if provider.switches_by_relaunch is True:
            # A relaunch that failed put the prior model back on the same chat; a
            # reset would cold-start on the refused model and fail the same way.
            raise
        logger.warning(
            "Live set_model(%s) failed for slot %s: %s: %s — falling back to reset",
            wire,
            name,
            type(exc).__name__,
            exc,
        )
        return False
    refused = provider.model_pin_refused if provider_model_pin_refused(provider) else ""
    if refused:
        # The shared-runtime handle applies a model through its config-option
        # ladder NON-strictly: an adapter that refuses every spelling leaves the
        # session on its default and records the refused id instead of raising
        # (the dedicated AcpClient raised above). The user named this exact
        # model, so answer it the way the dedicated runtime does: same error,
        # same 4xx, slot keeps its old model. The handle resets the record at
        # the start of every call, so this is THIS pick's verdict, not a stale
        # one. On a pair-id harness the advertised list is the entitlement, so
        # a bare id the pairs serve being refused is the adapter contradicting
        # its own list, which selects the adapter-mismatch wording.
        raise AcpModelUnavailable.for_recorded_refusal(
            refused, provider.available_models(), backend=provider.client.backend
        )
    # Client-scoped explicit-pick epoch. The pick GENERATION above is
    # slot-local, but two slots can drive one wire session (a channel-born
    # slot and its dashboard alias share `effective_session_key`), and the
    # refusal-fallback restore guard on another slot cannot see this slot's
    # generation. The shared CLIENT is the one object every alias holds, so
    # an explicit pick that lands on the live session stamps it here and the
    # restore compares against its swap-time snapshot. pick_epoch_host
    # resolves the SAME innermost object on both ends — this handler holds
    # the AcpProvider wrapper while the runner can hold the wrapped client.
    # Stamped IMMEDIATELY after set_model lands and BEFORE the effort
    # reapply: the wire session serves the picked model from this point, so
    # a sibling slot's refusal restore can already observe the pick live. If
    # the reapply below fails (reset fallback), a missing stamp would let
    # that restore treat the landed pick as its own swap and overwrite it.
    try:
        _host = pick_epoch_host(provider)
        _host._explicit_pick_epoch = getattr(_host, "_explicit_pick_epoch", 0) + 1
    except Exception:  # pragma: no cover - a frozen/slotted stub client
        pass
    if not await _reapply_effort_after_live_switch(name, slot, provider):
        return False
    logger.info("Slot %s model switched live to %r (session preserved)", name, wire)
    return True


def _broadcast_context_reset(state: "DashboardState", slot_key: str, provider: Any) -> None:
    """Push one ``context_usage`` event so the meter updates on a model switch.

    Without this the frontend keeps the previous model's stored ``{used,
    window}`` until the next turn emits an event. ``reset: true`` tells the
    ``sseContextUsage`` reducer it may REPLACE or DELETE the stored token entry
    (a frame WITHOUT ``reset`` never deletes, so the backend sets ``reset``
    whenever it has no real counts to send). With a live provider the payload
    carries the freshly rebased stats from ``set_model``; without one (the
    cold-reset path) it carries no tokens, so the reducer keeps the stored
    ``used`` and the UI derives the percentage against the new model's window.
    Best-effort: a broadcast failure must not fail the switch.

    When the new model's window is unknown, the frame carries ``used_tokens``
    (if the live rebase knows it) but neither ``pct`` nor ``window_tokens``.
    ``used`` is roughly model-independent and the transcript is unchanged across
    a switch, so the meter derives ``used / new-window`` against its own
    model-derived window — a correct reading, not the old model's percentage
    pinned beside a window that does not describe it. A rebase that DID
    resolve the new window ships the full ``pct``/``used``/``window`` triple and
    is not a reset. When ``used`` is genuinely unknown (a percentage-only
    backend) nothing is carried, and the reducer clears the reading rather than
    derive a wrong number.
    """
    try:
        if provider is not None:
            payload = _context_usage_payload(slot_key, provider)
        else:
            # No provider on the cold-reset path: no measurement to send, so the
            # reducer keeps its stored ``used`` and derives against the new
            # window.
            payload = {"slot": slot_key}
        payload["reset"] = True
        if not payload.get("window_tokens"):
            # New window unknown: a pct computed against the OLD window must not
            # pair with the NEW model's window downstream, so drop both the pct
            # and the (zero) window. Keep ``used_tokens`` when the provider has
            # it — the meter derives the percentage from it against the new
            # window. ``_context_usage_payload`` only sets ``used_tokens``
            # alongside ``window_tokens``, so surface it here from the provider.
            payload.pop("pct", None)
            payload.pop("window_tokens", None)
            payload.pop("used_tokens", None)
            used = 0
            if provider is not None and hasattr(provider, "context_used_tokens"):
                try:
                    used = int(provider.context_used_tokens() or 0)
                except Exception:
                    used = 0
            if used > 0:
                payload["used_tokens"] = used
        state.broadcast_context_usage(slot_key, payload)
    except Exception:
        logger.exception("Failed to broadcast context_usage reset for slot %s", slot_key)


def _read_model_field(body: dict) -> tuple[str, str, web.Response | None]:
    """The body's ``model`` as text, a warning to return, or the 400 refusing it.

    ``null`` is read as the default (``""``), with a warning. Any other non-string
    is refused: saved to the slot, it breaks every later read of ``slot.model``.
    """
    raw = body.get("model", "")
    if raw is None:
        return "", "model was null; read as the default model", None
    if not isinstance(raw, str):
        return (
            "",
            "",
            web.json_response(
                {"error": "model must be a string", "code": "invalid_model"}, status=400
            ),
        )
    return raw, "", None


def _with_warning(resp: web.Response, warning: str) -> web.Response:
    """*resp* with *warning* added to its JSON body, when it is a success."""
    if not warning or not 200 <= resp.status < 300 or resp.body is None:
        return resp
    payload = json.loads(resp.body)  # type: ignore[arg-type]
    prior = payload.get("warning")
    payload["warning"] = f"{prior} {warning}" if prior else warning
    resp.text = json.dumps(payload)
    return resp


async def api_chat_slot_model(request: web.Request) -> web.Response:
    """POST /api/chat/slots/{slot}/model — set model for a chat slot.

    Prefers an in-place ``session/set_model`` on the running session and only
    resets when that is impossible (no ACP provider, an unrepresentable
    target, or the live call failing). A turn in flight takes neither path
    now: the pick is committed and answered ``deferred: true``, and the
    boundary of that turn applies it (``apply_deferred_model_switch``) — the
    reset fallback would otherwise tear down the streaming turn mid-stream.
    """
    state: DashboardState = request.app["state"]
    name = request.match_info["slot"]
    slot = state._slots.get(name)
    if not slot:
        return slot_not_found()
    denied = deny_app_slot_access(request.get("app", ""), slot, name, "slot_model")
    if denied is not None:
        return denied
    body, body_err = await read_bounded_json(request)
    if body_err is not None:
        return body_err
    assert body is not None  # read_bounded_json returns (dict, None) on success
    raw_model, warning, refusal = _read_model_field(body)
    if refusal is not None:
        return refusal
    resp = await switch_slot_model(
        state, slot, name, raw_model, SlotAgentSwitchCaller.for_request(request)
    )
    return _with_warning(resp, warning)


async def switch_slot_model(
    state: DashboardState,
    slot: _ChatSlot,
    name: str,
    raw_model: Any,
    caller: SlotAgentSwitchCaller,
) -> web.Response:
    """The model picker's transaction, for the HTTP route and the in-turn ``/model <id>``.

    *caller* says who asked (see :class:`SlotAgentSwitchCaller`): the route passes
    its request, the chat runner's command passes ``for_turn``, so the busy rules,
    the deferral and the owner gate are the same for both. A turn caller is never
    the owner, so it cannot arm "Auto (decision model)".
    """
    # The "Auto (decision model)" entry is resolved HERE and nowhere else: every reader below
    # -- the guard, the live switch, the reset, the session allocation, the
    # composer chip -- takes the id it produces, which is the plain ``auto`` the
    # session actually runs on until a tier is answered. The choice itself
    # survives as ``slot.jev_route`` alone.
    jev_route = _is_jev_route_pick(raw_model)
    if jev_route and not caller.owner:
        # Arming routing is an OWNER action: it hands the per-turn model choice to
        # the oracle, and a dear tier spends the owner's credential on a model the
        # caller never named. The cross-app gate above cannot carry that decision --
        # it admits an allow-listed non-owner whose ``app`` claim is empty -- so the
        # arm is gated on the same predicate the decision seam's consent route uses.
        # Only the arm is refused: a plain pick stays open to the same caller.
        sel().log_api_access(
            caller="non-owner",
            operation="chat_slot_model_jev_route",
            outcome="denied",
            source="owner_only",
            resources=f"slot={name}",
            error="non-owner identity rejected",
        )
        if caller.request is not None:
            return _owner_denial_response(caller.request, "arming Jev routing is owner-only")
        return web.json_response(
            {"error": "arming Jev routing is owner-only", "code": "owner_only"}, status=403
        )
    model_name = "auto" if jev_route else _normalize_model(raw_model)
    # Judged on THIS slot's harness: a member DM runs on agent.member_acp_backend.
    reason = _model_rejected_reason(model_name, session_keys=(effective_session_key(slot),))
    if reason:
        logger.warning("Slot %s model rejected: %s", name, reason)
        return web.json_response({"error": reason}, status=400)
    refusal = relay_archive_refusal(slot)
    if refusal is not None:
        return refusal
    # Three locks, always in this order (slot._lock, then the session lock,
    # then _model_pick_lock -- see _slot_switch_session_lock; the bulk handler
    # nests them the same way and nothing takes them in the opposite order).
    # An ExitStack because the session lock's KEY is only known after the
    # in-lock read below:
    # the session lock — two switches arriving through DIFFERENT alias slots
    # resolve onto ONE session but take DISJOINT per-slot locks, so without
    # it neither waits for the other and both reset this same session.
    #
    # slot._lock — same serialization as the agent, effort and workspace
    # switch handlers: the awaits below yield the event loop, and an
    # interleaved second switch could otherwise observe (or write)
    # intermediate state — two racing switches would each commit and reset
    # against the other's half-applied session. Holding it across the
    # provider RPC mirrors the effort handler holding it across change_effort.
    #
    # slot._model_pick_lock — one pick transaction at a time against the
    # model-fallback machinery: the fallback
    # swap and restore probe in chat_runner hold it across their own
    # set_model awaits, and a pick landing inside that window could be
    # overwritten by the swap (or roll back the swap's state). Serialising
    # the whole check → mutate → switch → rollback span makes each pick
    # atomic; the CAS rollback below stays as a backstop against any writer
    # outside both locks.
    #
    # There is deliberately NO unlocked no-op fast path: a serialized switch
    # holding the locks commits slot.model before its RPC and rolls it back
    # on AcpModelUnavailable, so an unlocked equality read could match that
    # transient value and report "already on X" for a model that is then
    # rolled back.
    async with contextlib.AsyncExitStack() as _stack:
        await _stack.enter_async_context(slot._lock)
        # Re-authorize after the await above (see _slot_replaced_while_queued):
        # ``name`` can be recreated for a different app while this request
        # queued, and every read of ``slot`` below would be of the stale one.
        if _slot_replaced_while_queued(state, slot, name, caller.scope, "chat.slot_model"):
            return slot_not_found()
        # The session the switch will probe and, on the reset path, tear
        # down. ``effective_session_key``, never ``_history_key_for`` (the
        # reload handler's rule): a channel- or cron-born slot runs its turns
        # under its linked key, and the dashboard-prefixed spelling names a
        # session that never existed — the busy probe would see nothing and
        # the reset would "succeed" against nothing while the live process
        # kept the old model. Resolved INSIDE the lock, not before it: the
        # binding can land while this request waits on the lock (a cron or
        # workflow slot is linked when its first result is injected), and a
        # key read before the wait would then name the wrong session.
        session_key = effective_session_key(slot)
        # Now serialize against every OTHER alias slot on this same session.
        # slot._lock is created per _ChatSlot and so is DISJOINT across
        # aliases. Keyed on the value resolved just above -- the same one the
        # probe and reset below use -- so the lock provably guards them even if
        # a binding landed while this request waited on slot._lock (see
        # _slot_switch_session_lock).
        await _stack.enter_async_context(_slot_switch_session_lock(session_key))
        await _stack.enter_async_context(slot._model_pick_lock)
        # Two more lock-acquisition awaits, one re-check: nothing reads
        # ``slot`` between them, so a check after the last one covers both.
        if _slot_replaced_while_queued(state, slot, name, caller.scope, "chat.slot_model"):
            return slot_not_found()
        # App isolation on the SESSION, not just the slot (the cancel
        # routes' policy): slot ownership does not imply ownership of a
        # linked channel session, so an app caller may not switch the model
        # a channel thread runs on. Denied as an indistinguishable 404.
        denied = _app_cancel_denied(caller.scope, slot, "chat.slot_model", session_key)
        if denied is not None:
            return denied
        # The caller's own gates, as the agent switch checks them at its commit: the
        # Crew API passes whether the chat is still the one asked for.
        if caller.still_permitted is not None and not caller.still_permitted():
            return web.json_response(
                {"error": "the caller is no longer permitted", "code": "caller_not_permitted"},
                status=403,
            )
        # The routing flag is committed on each SUCCESS path and nowhere else -- see
        # the two writes below. Nothing is written here, because the busy check
        # between this line and the transaction answers 409 without a rollback: a
        # pick that was refused must not change what the next turn runs on.
        #
        # Checked INSIDE the locks only: a serialized predecessor targeting the
        # same model may have committed while this request waited, and acting
        # again would tear down the session that predecessor just set up.
        from kiro_crew.dashboard.transcript_binding import fallback_serves_binding

        if (
            slot.model == model_name
            and not fallback_serves_binding(state, slot)
            and not _auto_repick_moves_session(state.sessions.get_provider(session_key), model_name)
        ):
            # Same-value pick: nothing to switch, but the user's EXPLICIT
            # affirmation of this model must still be recorded — the fallback
            # restore probe reads the pick generation, and without the bump a user
            # who deliberately picks the very model the session fell back to (or
            # that the backfill wrote) would have their choice silently overridden
            # by the next restore probe.
            #
            # NOT taken while a fallback is actively serving the session: the pin
            # may equal the displayed primary while the wire model is the
            # fallback, so "nothing to switch" is false — the normal live-switch
            # path below must run so the pick actually moves the session (an
            # early return here strands the session on the fallback while usage
            # is attributed to the primary). The
            # pick-the-fallback-itself case also flows through the live path,
            # where the switch is a harmless same-model set and the pick-gen bump
            # still protects the choice from the restore probe.
            # The slot-local bump alone is invisible ACROSS aliases: two slots
            # can drive one wire session, and the other slot's refusal-fallback
            # restore compares the shared CLIENT's epoch, not this slot's
            # generation. A same-value pick is still an explicit pick, so stamp
            # the shared epoch exactly as the live-switch success path does —
            # otherwise an alias pinned to the fallback candidate re-picks it,
            # takes this shortcut, and the originating slot's restore silently
            # undoes the choice.
            _provider = state.sessions.get_provider(session_key)
            try:
                _host = pick_epoch_host(_provider)
                _host._explicit_pick_epoch = getattr(_host, "_explicit_pick_epoch", 0) + 1
            except Exception:  # pragma: no cover - a frozen/slotted stub client
                pass
            slot._model_pick_gen += 1
            # The one place the flag is recorded on this path, and the reason it is
            # not written before the branch: an unpinned slot picking "Auto (decision model)"
            # resolves to the ``auto`` it already holds and lands HERE, so a write
            # placed only in the transaction below would never run for the
            # commonest case. This shortcut is a success, so committing is correct.
            slot.jev_route = jev_route
            state.push_slots_update()
            return web.json_response({"ok": True, "model": model_name, "jev_route": jev_route})
        provider = state.sessions.get_provider(session_key)
        _busy = _switch_target_busy(state, slot, session_key, provider, own_turn=caller.own_turn)
        # The live switch below holds the session's turn lease until its reply is
        # in, and a lease another holder has reads as a turn in flight
        # (_take_turn_lease). Taken here so that turn defers the pick like any
        # other; nothing between here and the live switch awaits or raises, and
        # the switch's ``finally`` releases it.
        lease_key: str | None = None
        if not _busy and isinstance(provider, AcpProvider):
            lease_key = await _take_turn_lease(state, session_key)
            _busy = lease_key is None
        if _busy:
            # Never tear down an in-flight turn: _try_live_model_switch
            # declines a mid-turn live switch (awaiting the backend's answer
            # would race the streaming turn's read loop on the same stdout),
            # so falling through would take the reset fallback and kill the
            # streaming turn. The pick is committed NOW and applied at the
            # turn boundary instead — the project chip's contract, and what
            # every backend's own mid-turn pick does (KAS accepts a mid-turn
            # model option, keeps the running turn on its model, and runs the
            # pick from the next turn). The turn in flight finishes on the
            # model it started on; ``apply_deferred_model_switch`` moves the
            # session when that turn ends (live where the harness allows, by
            # the deferred reset otherwise), and the next turn's admission is
            # its backstop. This holds for EVERY provider class with an active
            # turn, not only the ACP one that could go live: the boundary
            # decides the mechanism, so there is nothing a 409 would protect.
            # A pick that can only land through a session RESET -- the live
            # switch cannot express it (a non-ACP provider, or an id this
            # backend has no set_model value for, e.g. Auto on a
            # provider-namespace backend) -- cannot be deferred while a
            # sub-agent is attached. The boundary helper will not arm a reset
            # under attached children (it would tear down the runtime they run
            # on), so such a pick would never land: the turn would keep running
            # on the old model while the user was told it applies next. Refuse
            # it exactly as the idle path does below, committing nothing, rather
            # than report a deferral that cannot happen. A pick the live switch
            # CAN express is not blocked -- the boundary lands it live, with no
            # reset, so attached children do not stand in its way.
            _reset_only = not isinstance(provider, AcpProvider) or not _wire_model_id(
                provider, model_name
            )
            # A session whose turns a channel (Slack/Discord/Telegram/Teams) can
            # drive lands a deferred pick at a channel turn's end too, but only
            # LIVE (``land_model_pick_after_channel_turn``): a channel turn
            # cold-starts on the default model ladder, not on ``slot.model``, so
            # the reset fallback cannot land the pick there. A reset-only pick on
            # such a session keeps the pre-existing 409, the answer the
            # session_set_model pick gives a busy channel target, rather than
            # report a deferral the channel could keep serving the old model past.
            # Which sessions count is ``channel_drives_session``.
            # circular import: session_control imports dashboard modules at module level.
            from kiro_crew.dashboard.session_control import channel_drives_session

            if _reset_only and channel_drives_session(state, slot, session_key):
                return web.json_response(
                    {"error": "a turn is in flight", "code": "turn_in_flight"}, status=409
                )
            if _reset_only:
                children_409 = await _subagents_attached_response(
                    state, slot, session_key, "slot_model"
                )
                if children_409 is not None:
                    return children_409
            # Same commit as the idle transaction below (pin, routing flag,
            # pick generation), minus the live/reset step; the committed pin
            # is persisted by the next slot save, so a restart cold-starts on
            # it. The effort dropdown's defer-not-reset branch is the sibling.
            slot.model = model_name
            slot.jev_route = jev_route
            slot._model_pick_gen += 1
            # Stamp the shared client's explicit-pick epoch, as the same-value
            # shortcut and the live-switch success path do: the per-slot
            # generation above is invisible to a sibling alias, whose
            # refusal-fallback restore compares this epoch on the shared client.
            # Without it, before the boundary applies the pick, that restore
            # could treat the session as un-picked and move it off the pin.
            try:
                _host = pick_epoch_host(provider)
                _host._explicit_pick_epoch = getattr(_host, "_explicit_pick_epoch", 0) + 1
            except Exception:  # pragma: no cover - a frozen/slotted stub client
                pass
            slot._deferred_model_switch_key = session_key
            logger.info(
                "Slot %s model pick %r deferred: a turn is in flight on %s",
                name,
                model_name or "auto",
                session_key,
            )
            state.push_slots_update()
            return web.json_response(
                {"ok": True, "model": model_name, "jev_route": jev_route, "deferred": True}
            )
        prior_model = slot.model
        prior_pick_gen = slot._model_pick_gen
        prior_jev_route = slot.jev_route
        binding = slot._binding
        slot.model = model_name
        # Set on every pick, not only the Jev one: picking a concrete model is the
        # owner answering the very question the point asks, so it clears the flag
        # rather than leaving a routing that the next turn would apply over the
        # model they just chose. Inside the transaction, so ``_rollback_pick``
        # covers it.
        slot.jev_route = jev_route
        # Explicit user pick: bump the pick generation so the model-fallback
        # restore probe never overrides this choice (automatic backfill does NOT
        # bump it).
        slot._model_pick_gen += 1

        def _rollback_pick() -> None:
            """Undo this request's commit — model AND pick generation together.

            A refused or declined pick changed nothing, and leaving the bump in
            place would make the fallback restore probe read it as an explicit
            choice and silently abandon restoring the primary — the session
            would stay on the fallback with no card and no probe.

            COMPARE-AND-SWAP, not unconditional: both locks make an
            interleaved pick impossible, so this is a backstop against any
            writer outside them. Only restore when
            the state is still exactly ours (our binding, our bump, our model); the check
            and both writes are synchronous, so they are atomic on the event
            loop.
            """
            if (
                slot._binding is binding
                and slot._model_pick_gen == prior_pick_gen + 1
                and slot.model == model_name
            ):
                slot.model = prior_model  # type: ignore[union-attr]
                slot._model_pick_gen = prior_pick_gen  # type: ignore[union-attr]
                # The routing choice is part of the same commit: a refused pick
                # changed nothing, and leaving the flag would route the next turn
                # for a request the caller was told had failed.
                slot.jev_route = prior_jev_route  # type: ignore[union-attr]

        def _live_serves_target(candidate: object) -> bool:
            """True when the live session's BACKEND-RESOLVED model already
            equals the requested wire id — the truth-based success exception.

            Not identity guessing: dispatch captures slot.model at its call
            site and registers the session only after provider.start(), so
            neither identity nor registration time proves anything; the
            served model does. A True here means slot.model is consistent
            with what actually runs — the partially-applied live switch
            (set_model landed, then the effort reapply failed) — so rollback
            would publish the OLD model over a live session running the NEW
            one, and a teardown would kill it. Defined once and consumed by
            BOTH the pre-reset busy re-check and the post-decline
            disambiguation, so the two spellings cannot diverge.
            """
            if not isinstance(candidate, AcpProvider):
                return False
            wire = _wire_model_id(candidate, model_name)
            if not wire:
                return False
            if candidate.served_model == wire:
                return True
            if wire == "auto":
                # AcpProvider.served_model collapses the "auto" sentinel to ""
                # on purpose (the fallback canary must never probe a model the
                # backend did not resolve), so a landed switch TO Auto is
                # invisible through it. The session client keeps the raw id —
                # after set_model("auto") lands the handle prefers that
                # explicit assignment — so read it unfiltered for this one
                # value (the same literal _wire_model_id hands out for Auto).
                # Any other non-match stays False (fail-closed).
                raw = getattr(candidate.client, "served_model", "")
                return str(raw or "").strip() == wire
            return False

        # Set on the reset path when the old session's teardown RAISED after
        # the pop: the switch is committed, the response carries an advisory
        # warning (agent-handler precedent via _reset_slot_session_or_warn).
        teardown_incomplete = False
        # The traced session a live switch would land on, read before its RPCs.
        from kiro_crew.dashboard.trace_binding import registry_key
        from kiro_crew.tracing import sessions as trace_sessions

        traced_key = registry_key(state.sessions, session_key)
        live_generation = trace_sessions.current(traced_key)
        try:
            went_live = await _try_live_model_switch(name, slot, provider, model_name)
        except AcpModelUnavailable as exc:
            # The live session refused the pick as unavailable to this account.
            # Roll the slot back so the picker keeps showing what is actually
            # running, and answer 4xx — deliberately NOT the reset fallback
            # below, which would destroy the conversation and cold-start on a
            # DIFFERENT model while reporting success. Only the session that
            # owns the advertised list gets to make this call, so there is no
            # pre-emptive gate here to go stale. The rollback runs under the
            # locks, so no serialized successor can observe the transient value.
            _rollback_pick()
            logger.warning("Slot %s model rejected: %s", name, exc)
            return web.json_response({"error": str(exc), "code": "model_unavailable"}, status=400)
        except Exception as exc:
            if provider is None or provider.switches_by_relaunch is not True:
                raise
            # A relaunching harness refused the pick and kept its model, so the
            # slot keeps it too (same answer as an unavailable model).
            _rollback_pick()
            logger.warning("Slot %s model switch refused: %s", name, exc)
            # A fixed sentence: the exception text can carry agent-authored words,
            # a path or a host. The log line above keeps the detail.
            return web.json_response(
                {
                    "error": "The agent did not accept the model change.",
                    "code": "model_switch_refused",
                },
                status=400,
            )
        finally:
            # Before the reset fallback below, which declines a held lease.
            if lease_key is not None:
                state.sessions.release(lease_key, wake_queue=True)
        if effective_session_key(slot) != session_key:
            # The slot was bound to a different session while the live switch
            # awaited its provider RPCs (a cron/workflow slot gets linked when
            # its first result is injected). Whatever set_model did landed on
            # a session the slot has stopped running on, and resetting the key this
            # request resolved would tear down (or "succeed" against) the
            # wrong session — either way committing would advertise the new
            # model over a session this handler never touched. Roll back and
            # answer 409; the retry resolves the current binding.
            _rollback_pick()
            return web.json_response(
                {"error": "slot session was rebound during the switch", "code": "session_rebound"},
                status=409,
            )
        if went_live:
            # The live session runs the pick; refresh the slot's served-model
            # cache from it so an inheriting chip ("auto") does not keep naming
            # the model the session was spawned with.
            trace_sessions.switched(traced_key, "model", generation=live_generation)
            _sync_served_model(slot, provider)
            _broadcast_context_reset(state, slot.key, provider)
        else:
            # LAST-INSTANT busy re-check — the invariant this handler rests on:
            # no destructive step may run while a turn can be live, so idleness
            # must be established within a NO-AWAIT window immediately before
            # the teardown, and the atomic skip_if_busy decline covers only that
            # microsecond residue. The
            # pre-check above is separated from this point by
            # _try_live_model_switch's provider RPCs (seconds on a slow
            # backend), so a send may have started — and even posted an
            # ask_question card — since it ran; _reset_slot_session clears
            # pending waits BEFORE its atomic decline (its docstring's safety
            # argument assumes a caller-side busy check microseconds old), so
            # entering it busy would falsely reject that turn's cards even
            # though the reset itself declines. Busy here → roll back and
            # answer the same 409 the pre-check gives.
            # Children guard, shared with reload/continue: the reset tears
            # down the runtime attached sub-agents run on, so a parent that is
            # idle but still has children (running, queued, or with a
            # completion event in flight) must refuse rather than discard
            # their work. Same probe block as api_chat_slot_reload; only the
            # rollback is added here because this handler committed first.
            children_409 = await _subagents_attached_response(
                state, slot, session_key, "slot_model"
            )
            if children_409 is not None:
                _rollback_pick()
                return children_409
            # Probed AFTER the children await, so this is the NO-AWAIT window
            # the reset needs; same predicate as the pre-check
            # (_switch_target_busy), so a sibling alias that began
            # cold-starting during either await is refused here too.
            recheck = state.sessions.get_provider(session_key)
            if _switch_target_busy(state, slot, session_key, recheck, own_turn=caller.own_turn):
                if _live_serves_target(recheck):
                    # The turn that slipped in runs on a session that already
                    # serves the target (set_model landed before the effort
                    # reapply failed): slot.model is truthful, so report
                    # success without teardown — rolling back would publish
                    # the old model while the live turn streams under the new
                    # one.
                    logger.warning(
                        "Slot %s model switch: live session already serves the "
                        "target; skipping the reset under its in-flight turn",
                        name,
                    )
                    _sync_served_model(slot, recheck)
                    _broadcast_context_reset(state, slot.key, recheck)
                    state.push_slots_update()
                    return web.json_response(
                        {"ok": True, "model": model_name, "jev_route": jev_route}
                    )
                _rollback_pick()
                return web.json_response(
                    {"error": "a turn is in flight", "code": "turn_in_flight"}, status=409
                )
            logger.info(
                "Slot %s model switched to %r, resetting session", name, model_name or "auto"
            )
            # skip_if_busy: the has_active_turn() 409 above is a best-effort
            # fast path — message dispatch does not take slot._lock, so a turn
            # can start between that check and this reset. SessionManager.reset
            # evaluates busyness atomically with the session pop (the same
            # authoritative-backstop split api_chat_slot_reload documents), so
            # a turn that slipped into the window is declined here instead of
            # torn down mid-stream.
            reset_ok = await _reset_slot_session_or_warn(
                state, slot, session_key, switch_kind="model"
            )
            if reset_ok is None:
                # Teardown raised after the session pop: the switch is
                # COMMITTED (see _reset_slot_session_or_warn), so the answer
                # is the committed state with an advisory warning — never a
                # 500 that strands clients on the old value. Deliberately no
                # _rollback_pick(): rollback is only for the decline/409
                # paths, where nothing was torn down. NOT an early return:
                # the rebind guard below must still run, so a slot rebound
                # during the raising await answers the same rollback + 409 as
                # any other rebind.
                teardown_incomplete = True
            elif not reset_ok:
                # Disambiguate the decline FAIL-CLOSED — with one truth-based
                # exception checked first. Provider identity or registration
                # time cannot prove which model a live session runs: dispatch
                # captures slot.model at its call site but registers the
                # session only after a multi-second provider.start(), so a
                # session registered after the commit may still carry the old
                # model. A false 409 is retryable and costs nothing; a false
                # success strands a live session on the old model under the
                # new slot.model.
                busy_provider = state.sessions.get_provider(session_key)
                live_serves_target = _live_serves_target(busy_provider)
                if live_serves_target:
                    went_live = True
                    # See _live_serves_target: slot.model is consistent with
                    # what actually runs, so success without teardown is the
                    # truthful answer; the un-pushed effort override is
                    # already persisted on the slot and applies on the next
                    # cold start (same degradation the effort handler's defer
                    # branch accepts).
                    logger.warning(
                        "Slot %s model switch: live session already serves the "
                        "target; declined reset left it in place (effort "
                        "override, if any, applies on the next cold start)",
                        name,
                    )
                if not live_serves_target and isinstance(busy_provider, LLMProvider):
                    if busy_provider.has_active_turn():
                        # A turn slipped in: roll back the commit and answer
                        # the same 409 the fast path gives, leaving the turn
                        # running whichever model it captured.
                        _rollback_pick()
                        return web.json_response(
                            {"error": "a turn is in flight", "code": "turn_in_flight"},
                            status=409,
                        )
                    # A live IDLE session declined the reset (its turn ended
                    # before this re-read). Reporting success would leave that
                    # process alive on whatever model it captured. Tearing
                    # down an idle session is always safe — history lives on
                    # the slot, not in the process — so retry once
                    # (api_chat_slot_reload's template for this exact race); a
                    # second decline means another turn is genuinely racing,
                    # which is the turn-in-flight case again.
                    reset_ok = await _reset_slot_session_or_warn(
                        state, slot, session_key, switch_kind="model"
                    )
                    if reset_ok is None:
                        # Retry teardown raised: same committed-switch answer
                        # as the first attempt, and same fall-through to the
                        # rebind guard below.
                        teardown_incomplete = True
                    elif not reset_ok:
                        _rollback_pick()
                        return web.json_response(
                            {"error": "a turn is in flight", "code": "turn_in_flight"},
                            status=409,
                        )
                # No live provider: there was no registered session to tear
                # down — the next message cold-starts under the new model,
                # which is exactly what the reset would have arranged.
            if effective_session_key(slot) != session_key:
                # Same check after the reset await(s) as after the live
                # switch: the session this request tore down is not
                # the slot's, so the commit would advertise the new model
                # over a session that never saw the switch. The teardown
                # itself was harmless (that session was idle and already
                # unbound); roll back the commit and let the retry resolve the
                # current binding.
                _rollback_pick()
                return web.json_response(
                    {
                        "error": "slot session was rebound during the switch",
                        "code": "session_rebound",
                    },
                    status=409,
                )
            _broadcast_context_reset(state, slot.key, None)
            # The reset path is committed: mark the boundary in the transcript,
            # inside the locks the same-value check above ran under. A live
            # in-place switch resets nothing and appends nothing.
            if not went_live:
                await _append_session_switch_notice(slot, "model", model_name or "auto")
    state.push_slots_update()
    model_resp: dict = {"ok": True, "model": model_name, "jev_route": jev_route}
    if teardown_incomplete:
        # Advisory only — the switch itself succeeded and the response
        # carries the committed state (agent-handler precedent).
        model_resp["warning"] = _TEARDOWN_INCOMPLETE_WARNING
    return web.json_response(model_resp)


async def _bulk_effort_only_switch(
    state: DashboardState,
    slot: _ChatSlot,
    session_key: str,
    effort: str,
    *,
    skip_running: bool,
) -> str:
    """Apply *effort* to a slot already on the picked model, never by a reset.

    The bulk switch resets a session only for a MODEL change. An effort-only
    difference takes the effort dropdown's live push instead,
    :func:`_push_live_effort`, the step ``api_chat_slot_reasoning_effort``
    pushes through. Where that route falls back to a reset, this one records
    the level on the slot, so the session's next start runs it, and keeps the
    conversation.

    Returns ``"applied"`` (the live session runs *effort*, or no session is
    live, or its model takes no effort), ``"deferred"`` (the slot records
    *effort* but the live session keeps its current level until it next
    starts: a running turn the caller chose not to skip, or a push the session
    could not take live), ``"skipped"`` (nothing changed; a retry can land it)
    or ``"failed"`` (the push raised or the session does not offer the level;
    nothing changed). The caller commits the slot value for the first two.

    A running turn defers only a level the live session offers. A level the
    live session's own vocabulary hides fails, since its next start discards
    it. Must run inside the switch locks with *session_key* resolved there.
    """
    from kiro_crew.dashboard.session_control import effort_commit_needs_reset

    live = state.sessions.get_provider(session_key)
    busy = _switch_target_busy(state, slot, session_key, live)
    if busy and skip_running:
        return "skipped"
    if (
        isinstance(live, AcpProvider)
        and live.supports_effort()
        and not live.accepts_effort_level(effort)
    ):
        return "failed"
    if busy:
        # The effort dropdown defers a mid-turn pick the same way: a push now
        # would race the streaming turn, and no turn is torn down for effort.
        return "deferred"
    if live is None:
        # The next cold start reads the slot value as its override.
        return "applied"
    if not isinstance(live, AcpProvider) or not live.supports_effort():
        return "deferred" if effort_commit_needs_reset(live) else "applied"
    outcome = await _push_live_effort(state, session_key, live, effort, slot.key)
    if outcome == "busy":
        # Another holder has the turn lease: a turn the busy probe above misses.
        return "skipped" if skip_running else "deferred"
    # A refused or failed push changed nothing, and the push already logged why.
    return {"applied": "applied", "not_applied": "deferred"}.get(outcome, "failed")


async def api_chat_slots_model(request: web.Request) -> web.Response:
    """POST /api/chat/slots/model — set the model for ALL chat slots (bulk).

    Body: {"model": "<name>" | "", "skip_running": bool (default True),
    "reasoning_effort": "<level>" (optional)}.
    "" selects the provider/auto default. Applies the model to every slot
    whose model differs, resetting each affected slot's session. Mid-turn
    policy deliberately differs from ``api_chat_slot_model``: the single-slot
    handler prefers a live in-place switch and answers 409 for a slot
    mid-turn, while this bulk endpoint resets and skips mid-turn slots
    when ``skip_running`` is true (the default) — passing ``skip_running:
    false`` is an explicit opt-in that still tears down in-flight turns.
    An idle slot whose background job runs, or whose job's result nobody read yet,
    is never reset: its session takes the model in place, or once the result was
    read where it cannot (``apply_deferred_model_switch``). That comes after the
    other slots: such a slot is skipped when its name belongs to another slot by
    then, or when an app caller does not own its session.
    ``reasoning_effort``, when present, is the level applied with the model;
    absent or null leaves every slot's effort as it is. "" is refused: a
    session goes back to its model's default from its own effort dropdown.
    A slot whose model already matches but whose effort differs is never
    reset while no fallback serves it: see :func:`_bulk_effort_only_switch`.
    Returns the slot keys that were switched / skipped / unchanged /
    failed; a per-slot reset failure is isolated (that slot is reported in
    ``failed`` and keeps its old model) rather than aborting the whole switch.
    ``effort_deferred`` names the switched slots that record the requested
    effort while their live session keeps its current level until it next
    starts.
    """
    from functools import partial

    from kiro_crew.dashboard.background_tasks import jobs_keep_session
    from kiro_crew.dashboard.ready_worker import unlisted
    from kiro_crew.dashboard.session_control import apply_deferred_model_switch
    from kiro_crew.dashboard.transcript_binding import fallback_serves_binding

    state: DashboardState = request.app["state"]
    body, body_err = await read_bounded_json(request)
    if body_err is not None:
        return body_err
    assert body is not None  # read_bounded_json returns (dict, None) on success
    raw_model, warning, refusal = _read_model_field(body)
    if refusal is not None:
        return refusal
    model_name = _normalize_model(raw_model)
    # One pick lands on every slot, so it must pass on every slot's harness. One that no
    # list shows is none of the chats the person switches.
    kept = unlisted(state)
    slots = [(name, slot) for name, slot in list(state._slots.items()) if name not in kept]
    reason = _model_rejected_reason(
        model_name, session_keys=[effective_session_key(s) for _, s in slots]
    )
    if reason:
        return web.json_response({"error": reason}, status=400)
    skip_running = body.get("skip_running", True)
    if not isinstance(skip_running, bool):
        return web.json_response({"error": "skip_running must be a boolean"}, status=400)
    # None leaves each slot's effort alone; a string is the level to apply.
    # "" (back to the model default) is refused, as set_model_target refuses
    # it: on kiro-cli the default only takes once the workspace effort overlay
    # is cleared, which only the effort dropdown route's live clear_effort
    # does. Committed here, a cold start would recover the old level from the
    # overlay while every surface said Default.
    effort = body.get("reasoning_effort")
    levels_offered = get_reasoning_effort_values() - {""}
    if effort is not None and (not isinstance(effort, str) or effort not in levels_offered):
        levels = ", ".join(sorted(levels_offered))
        return web.json_response(
            {
                "error": f"reasoning_effort must be one of: {levels}. A session goes back"
                " to its model's default from its own effort dropdown.",
                "code": "invalid_reasoning_effort",
            },
            status=400,
        )
    # Deny-by-default (security-controls): the auth middleware always sets
    # request["app"] on every authenticated path (empty string for dashboard
    # users, app name for app tokens). An ABSENT key means the middleware did
    # not run -- refuse rather than fall through to all-slot access.
    if "app" not in request:
        return web.json_response({"error": "unauthorized"}, status=403)
    request_app = request["app"]
    # Dashboard users are identified by the middleware's EXPLICIT "" assignment.
    # Compare with == "" (not truthiness) so an unexpected falsy value (None, 0)
    # fails closed into the per-slot ownership check instead of bypassing it.
    is_dashboard_user = request_app == ""
    if effort is not None:
        # The restore allowlist marker the effort route writes, once for every
        # slot and before any slot records the level (see
        # api_chat_slot_reasoning_effort).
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

    switched: list[str] = []
    skipped_running: list[str] = []
    unchanged: list[str] = []
    # Whether any slot's per-turn routing flag was cleared without its model
    # changing -- the one bulk outcome that is invisible in the three lists below.
    routing_cleared = False
    failed: list[str] = []
    # Switched slots that record the requested effort while their live session
    # keeps its current level until it next starts.
    effort_deferred: list[str] = []
    # Slots whose session a background job holds, whether their effort changed, and the
    # call that takes their pick back.
    kept_for_jobs: list[tuple[str, _ChatSlot, bool, Callable[[], None]]] = []

    def _jobs_keep(session_key: str) -> bool:
        return jobs_keep_session(state.sessions.get_provider(session_key))

    def _keep_for_job(
        name: str, slot: _ChatSlot, session_key: str, effort_changes: bool, effort_picked: bool
    ) -> None:
        """Commit the pick as one taken mid-turn is: a reset would end the job or lose its result.

        It lands after the loop, once the slot's locks are free.
        """
        was = slot.model, slot.jev_route, slot._deferred_model_switch_key
        gen, level_was = slot._model_pick_gen, slot.reasoning_effort
        picked, level = _CommitToken(model_name), _CommitToken(effort or "")
        slot.model = picked
        slot._model_pick_gen += 1
        if effort_changes:
            slot.reasoning_effort = level
        elif effort_picked:
            slot._effort_pick_gen += 1
        slot.jev_route = False
        slot._deferred_model_switch_key = session_key
        slot._dirty = True
        level_gen = slot._effort_pick_gen

        def take_back() -> None:
            """Undo a pick that may not land, or the chat's next turn lands it.

            What was picked since stands, and so does the model of a tab on the session that
            the chat moved to, which the chat shares now.
            """
            if slot.model is picked and slot._model_pick_gen == gen + 1:
                slot.model, slot.jev_route, slot._deferred_model_switch_key = was
                slot._model_pick_gen = gen
            if slot.reasoning_effort is level and slot._effort_pick_gen == level_gen:
                slot.reasoning_effort = level_was
            slot._dirty = True

        kept_for_jobs.append((name, slot, effort_changes, take_back))

    def _may_land(name: str, slot: _ChatSlot) -> bool:
        """Whether a kept slot is still the one under its name, on a session its caller owns.

        Asked several times for one slot. The first refusal lists it as skipped and
        stands, so it is audited once.
        """
        if name not in skipped_running and (
            _slot_replaced_while_queued(state, slot, name, request, "chat.slots_model")
            or not (is_dashboard_user or app_owns_slot_session(request_app, slot))
        ):
            skipped_running.append(name)
        return name not in skipped_running

    # Over the snapshot taken up front: sessions.reset awaits, so iterating the
    # live dict directly would risk a concurrent-modification surprise.
    for name, slot in slots:
        # App Kit ownership isolation: app callers can only switch their own
        # slots (mirrors api_chat_slots_cleanup). Only an explicit dashboard
        # user bypasses the ownership check.
        if not is_dashboard_user and slot._app != request_app:
            continue
        # Same three locks, same order, as the single-slot pick (slot._lock
        # outer, _model_pick_lock inner). ALL classification happens inside
        # them, equality FIRST: a serialized switch commits slot.model before
        # its provider RPC and rolls it back on failure, so an unlocked
        # equality read could match that transient value and report a slot
        # "unchanged" for a model that is then rolled back — and an
        # unlocked running-check ahead of the equality
        # check would classify a running slot that already uses the requested
        # model as skipped_running instead of unchanged. Queuing on the locks
        # is cheap: turns do not hold slot._lock, so a running slot's lock
        # only contends with another switch handler.
        #
        # The session lock is entered AFTER slot._lock, once the key below is
        # known (see _slot_switch_session_lock): per-slot locks are disjoint
        # across aliases, so without it a single-slot switch through another
        # alias could reset this same session concurrently.
        async with contextlib.AsyncExitStack() as _stack:
            await _stack.enter_async_context(slot._lock)
            # Re-authorize after the await above (see
            # _slot_replaced_while_queued): the ownership check ran on the
            # snapshot's object, and ``name`` may now register a different
            # slot -- another app's, or a reconnect. Reported like the
            # rebound case below: skipped, so the caller retries against
            # whatever the name resolves to now, never switched or failed.
            if _slot_replaced_while_queued(state, slot, name, request, "chat.slots_model"):
                skipped_running.append(name)
                continue
            # The session this slot's turns run on — effective_session_key,
            # never _history_key_for (see api_chat_slot_model), resolved
            # INSIDE the lock so a binding that lands while this iteration
            # waits on it is what the reset addresses.
            session_key = effective_session_key(slot)
            # Now serialize against every OTHER alias slot on this session,
            # keyed on the value resolved just above (see
            # _slot_switch_session_lock): per-slot locks are disjoint across
            # aliases. Entered per iteration and released with the stack, so
            # two alias slots in ONE bulk request queue in turn rather than
            # re-entering the same lock.
            await _stack.enter_async_context(_slot_switch_session_lock(session_key))
            await _stack.enter_async_context(slot._model_pick_lock)
            # Two more lock-acquisition awaits, one re-check: nothing reads
            # ``slot`` between them, so a check after the last one covers both.
            if _slot_replaced_while_queued(state, slot, name, request, "chat.slots_model"):
                skipped_running.append(name)
                continue
            if not is_dashboard_user and not app_owns_slot_session(request_app, slot):
                # Slot ownership does not imply ownership of the session the
                # slot runs on or the transcript it writes: the per-slot
                # checkpoint's rule, re-read inside the locks so a binding that
                # landed while this iteration queued is the one judged. Skipped
                # silently, like every other slot the app does not own.
                continue
            # A relay archive is read-only: the effort route refuses it, so the
            # bulk switch leaves its effort alone.
            effort_picked = effort is not None and not is_relay_archive(slot)
            effort_changes = effort_picked and slot.reasoning_effort != effort
            if slot.model == model_name and not effort_changes:
                if effort_picked:
                    # Re-picking the level the slot already has is still an
                    # explicit choice: a pending session_set_model effort yields
                    # to it, as on the effort route's same-level fast path.
                    slot._effort_pick_gen += 1
                if not fallback_serves_binding(state, slot):
                    # Re-picking the model the slot already has is an explicit
                    # choice too, as on the single-slot same-value shortcut: a
                    # pending session_set_model model yields to it. Not while a
                    # fallback serves the slot, whose restore reads the bump.
                    slot._model_pick_gen += 1
                # The MODEL is unchanged; the routing choice may not be. A slot
                # already on this model but routed per turn is a slot whose turns
                # would still be moved off it, so the flag is cleared here as well
                # -- otherwise the one case where the bulk switch reports "nothing
                # to do" is the one case where it silently did nothing at all.
                # Tracked so the push below fires for a slot whose only change is
                # this: the picker reads the flag, so without a broadcast the chip
                # keeps naming a routing this request has just stopped.
                if slot.jev_route:
                    slot.jev_route = False
                    routing_cleared = True
                unchanged.append(name)
                continue
            # Not while a fallback serves the slot, as on the single-slot route:
            # the pin can equal the pick while the wire model is the fallback, so
            # a live push would land the level on the fallback; the reset below
            # commits the model and its level together.
            if slot.model == model_name and not fallback_serves_binding(state, slot):
                # Effort-only: the model already serves this transcript, so the
                # children guard and the reset below protect a teardown that does
                # not happen here.
                assert effort is not None  # effort_changes implies a requested level
                outcome = await _bulk_effort_only_switch(
                    state, slot, session_key, effort, skip_running=skip_running
                )
                if outcome == "skipped":
                    skipped_running.append(name)
                    continue
                if outcome == "failed":
                    failed.append(name)
                    continue
                slot.reasoning_effort = effort
                # The level a restart or reset successor of this session starts on.
                state.sessions.record_effort_override(session_key, effort)
                if outcome == "deferred":
                    effort_deferred.append(name)
                # An explicit model pick supersedes a pending session_set_model
                # model pick, as the model-changing path below does.
                slot.jev_route = False
                slot._model_pick_gen += 1
                slot._dirty = True
                switched.append(name)
                continue
            # Past the two branches above, a matching model means a fallback
            # serves the slot and only its effort changes. The panel cannot see
            # fallback state and counts this as effort-only, which never stops a
            # reply, so a busy one is skipped even when skip_running is false.
            skip_busy = skip_running or slot.model == model_name
            # Children guard (api_chat_slot_reload's): the reset tears down the
            # runtime attached sub-agents run on, so a parent with children
            # running, queued, or mid-delivery is skipped rather than have
            # their work discarded — regardless of skip_running, which speaks
            # to the parent's own turn, not to its children.
            if await subagents_attached_async(state, slot, session_key, "slots_model"):
                skipped_running.append(name)
                continue
            # Busy check on the EFFECTIVE session, same predicate as the
            # single-slot handler (_switch_target_busy): slot.running only
            # sees turns dispatched through this slot's task; a
            # channel-linked slot's turn runs under its linked key without
            # setting it, and a sibling alias cold-starting on the shared
            # session has set neither. Probed AFTER the children await: the
            # reset below is the next thing this iteration does, so this is
            # the no-await window. _reset_slot_session clears pending waits
            # BEFORE its atomic decline (its docstring's safety argument
            # assumes a caller-side busy check microseconds old), so entering
            # it against a live linked turn would reject that turn's cards
            # even though the reset itself declines. Gated on skip_busy like
            # the atomic decline below: a caller that asked to switch running
            # slots gets the reset regardless, unless only the effort changes.
            live_now = state.sessions.get_provider(session_key)
            turn_runs = _switch_target_busy(state, slot, session_key, live_now)
            if skip_busy and turn_runs:
                skipped_running.append(name)
                continue
            if not turn_runs and _jobs_keep(session_key):
                _keep_for_job(name, slot, session_key, effort_changes, effort_picked)
                continue
            # Reset before flipping the model and isolate per-slot failures: if
            # the reset raises, leave slot.model untouched so the slot is never
            # left on the new model with stale history (the model/history
            # inconsistency), and a single failure doesn't abort the whole bulk
            # switch. skip_if_busy mirrors skip_busy: when the caller asked
            # to skip running slots, a turn that started AFTER the checks above
            # (message dispatch does not take slot._lock) is declined at the
            # authoritative point — SessionManager.reset evaluates busyness
            # atomically with the session pop — instead of being torn down;
            # skip_running=false keeps its documented force semantics.
            keeps_job = partial(_jobs_keep, session_key) if skip_busy else None
            try:
                reset_ok = await _reset_slot_session(
                    state, slot, session_key, skip_if_busy=skip_busy, refuse_if=keeps_job
                )
                if skip_busy and not reset_ok:
                    if slot.running:
                        # A first send slipped into the reset await and is still
                        # inside its multi-second provider.start(): visible to
                        # slot.running (set at dispatch) but not yet to
                        # get_provider, so the provider ladder below would read
                        # "no live provider" and commit over a session that
                        # captured the OLD model (this handler commits AFTER the
                        # reset). Classify it as the in-lock pre-check would have.
                        skipped_running.append(name)
                        continue
                    busy_provider = state.sessions.get_provider(session_key)
                    if isinstance(busy_provider, LLMProvider):
                        if busy_provider.has_active_turn():
                            # A turn slipped into the check window: classify it
                            # the same as the pre-check would have, leaving the
                            # turn (and the slot's model) untouched.
                            skipped_running.append(name)
                            continue
                        if effective_session_key(slot) == session_key and _jobs_keep(session_key):
                            # The job's news came during the reset, and a retry
                            # would decline for it again.
                            _keep_for_job(name, slot, session_key, effort_changes, effort_picked)
                            continue
                        # A live IDLE session declined the reset: the
                        # slipped-in turn already finished before the re-read.
                        # This handler commits AFTER the reset, so that session
                        # is still on the old model — committing over it would
                        # create the exact model/history inconsistency the
                        # ordering exists to prevent. Retry once
                        # (api_chat_slot_reload's template); a second decline
                        # means another turn is genuinely racing. The retry
                        # runs INSIDE this try so a teardown that raises keeps
                        # the per-slot failure isolation: the slot lands in
                        # failed with its model untouched instead of aborting
                        # the whole bulk switch with a 500.
                        reset_ok = await _reset_slot_session(
                            state, slot, session_key, skip_if_busy=True, refuse_if=keeps_job
                        )
                        if not reset_ok:
                            skipped_running.append(name)
                            continue
                    # No live provider: no session to tear down — the next
                    # message cold-starts under the new model.
            except Exception:
                logger.error("Bulk model switch: session reset failed for %s", name, exc_info=True)
                failed.append(name)
                continue
            if effective_session_key(slot) != session_key:
                # The slot was bound to a different session during the reset
                # await: the session torn down is not the slot's, so
                # committing would advertise the new model over one that
                # never saw the switch. Nothing to roll back (bulk commits
                # after the reset); report it as skipped so the caller retries.
                skipped_running.append(name)
                continue
            slot.model = model_name
            # Explicit pick (bulk): same generation bump as the single-slot pick.
            slot._model_pick_gen += 1
            if effort_changes:
                # Committed with the model, after the reset: the next cold start
                # reads the slot value as its override.
                assert effort is not None
                slot.reasoning_effort = effort
                slot._dirty = True
            elif effort_picked:
                # Same level picked: the setter skips a same-value write, so
                # advance the generation here, as in the unchanged branch.
                slot._effort_pick_gen += 1
            # And the same clearing of the routing choice. This surface takes no
            # "Auto (decision model)" target -- it switches many sessions to one model, which
            # is the opposite of a per-turn tier -- but it is an explicit pick, so
            # leaving the flag set would route the next turn away from the model
            # the owner just chose for this slot.
            slot.jev_route = False
            _broadcast_context_reset(state, slot.key, None)
            # Same boundary row as the single-slot reset, per switched slot and
            # inside its locks; unchanged and skipped slots append nothing.
            await _append_session_switch_notice(slot, "model", model_name or "auto")
            switched.append(name)
    for name, slot, effort_changes, take_back in kept_for_jobs:
        may_land = partial(_may_land, name, slot)
        await apply_deferred_model_switch(state, slot, allowed=may_land)
        if not may_land():
            take_back()
            continue
        switched.append(name)
        if effort_changes:
            # The level a restart or reset successor of this session starts on.
            session_key = effective_session_key(slot)
            state.sessions.record_effort_override(session_key, slot.reasoning_effort)
            # The model may wait and its level not: ask the live session what it runs.
            runs = getattr(state.sessions.get_provider(session_key), "reported_effort", None)
            if slot._deferred_model_switch_key and runs != effort:
                effort_deferred.append(name)

    if switched:
        logger.info(
            "Bulk model switch to %r: %d switched, %d skipped-running, %d unchanged, %d failed",
            model_name or "auto",
            len(switched),
            len(skipped_running),
            len(unchanged),
            len(failed),
        )
        # Guard the push on real progress so partial switches still broadcast
        # even when a later slot's reset failed.
        state.push_slots_update()
    elif routing_cleared:
        # No model moved, but a routing flag did, and the picker renders that.
        state.push_slots_update()
    return web.json_response(
        {
            "ok": True,
            "model": model_name,
            "switched": switched,
            "skipped_running": skipped_running,
            "unchanged": unchanged,
            "failed": failed,
            "effort_deferred": effort_deferred,
            **({"warning": warning} if warning else {}),
        }
    )
