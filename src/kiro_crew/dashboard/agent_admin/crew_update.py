"""``PUT /api/agents/{name}``: the crew record update, including its binding change and avatar promotion."""

from __future__ import annotations

import asyncio
import copy
from typing import TYPE_CHECKING

from aiohttp import web

if TYPE_CHECKING:
    from kiro_crew.dashboard.handlers.agents import (
        TEMPLATE_NAME_RE,
        Any,
        CapabilityError,
        KiroCrewAgentConfig,
        KiroCrewConfig,
        _avatar_stem,
        _carries_mask,
        _carry_motions_through_motionless_save,
        _commit_promoted_avatar,
        _crew_effort_rejected,
        _crew_memory_store_rejected,
        _discard_pending_avatar,
        _drained_to_thread,
        _foreign_private_copy_owner,
        _ForeignPrivateCopy,
        _get_config_lock,
        _is_ghost_shaped,
        _lineage_unverifiable_error,
        _live_avatar_file,
        _model_pin_rejected,
        _pin_entitlement_backend,
        _promote_pending_avatar,
        _rebind_crew_locked,
        _refresh_session_defaults,
        _remove_avatar_files,
        _require_owner,
        _revalidate_crew_pin,
        _rollback_promoted_avatar,
        _roster_mask,
        _safe_avatar,
        _safe_color,
        _sel,
        _StaleBinding,
        _UnverifiableLineage,
        coerce_effort,
        logger,
        normalize_agent_model,
        persist_member_config,
        require_unmanaged_template,
    )


def _effort_inputs(crew: KiroCrewAgentConfig | None) -> tuple[str, str] | None:
    """The crew fields `resolve_session_effort` reads, or ``None`` for no crew.

    Derived from the resolver's inputs rather than enumerated per call site. The
    chain reads two things off the record -- the pin itself, and the bound
    ``kiro_agent`` the role default keys on -- and the factory answers from the
    config it captured, so ANY change to either (including a crew appearing or
    disappearing) must invalidate that capture. Three rounds of review found the
    per-condition version incomplete one case at a time (an unpinned crew whose
    binding makes it a background worker; a re-bound `kiro_agent`); comparing this
    tuple before and after a write is the invariant those cases are instances of,
    and a future field the chain starts reading is added here once instead of at
    every handler.
    """
    if crew is None:
        return None
    return (crew.kiro_agent, coerce_effort(crew.reasoning_effort))


def _starters_masked(stored: object) -> bool:
    """Whether a raw stored starters value holds one the roster would mask.

    Judged on what the loader keeps (the config load's own cleaning), so the locked
    check agrees with the read: an entry the loader drops is neither shown nor
    protected.
    """
    from kiro_crew.member_starters import clean_starters

    kept = clean_starters(stored, check_credentials=False).kept
    return any(_roster_mask(s) != s for s in kept)


def _starters_masked_response() -> web.Response:
    return web.json_response(
        {
            "error": "the saved starters include one this API cannot show;"
            " a list sent here would delete it",
            "code": "starters_masked",
        },
        status=409,
    )


async def _apply_member_approval_to_live_thread(request: web.Request, name: str, mode: str) -> None:
    """Put crewmate ``name``'s live DM slot and live workers on ``mode`` (``/api/chat/mode``'s path)."""
    from kiro_crew import members as members_mod
    from kiro_crew.dashboard import pending_modes
    from kiro_crew.dashboard.chat_handlers import apply_approval_mode
    from kiro_crew.dashboard.crewmate_approval import (
        apply_to_live_sessions,
        note_taken,
        taken_by_save,
    )

    state = request.app.get("state")
    if state is None:
        return
    taken = await asyncio.to_thread(taken_by_save, name, mode)
    # First what its sessions that are not back kept: one that comes back from here on
    # takes nothing, and one that came back before is live now.
    await pending_modes.end_for_bot(state, name)
    # Its workers follow the Profile too; a worker not live now takes the record
    # at its next turn.
    await apply_to_live_sessions(state, name, mode)
    slot = next(
        (
            s
            for s in list(state._slots.values())
            if s.mode == members_mod.DM_SLOT_MODE and s.agent == name
        ),
        None,
    )
    if slot is None:
        # No live thread: the next thread open seeds from the record.
        return
    from kiro_crew.approval_mode_policy import clamp_session_mode, ensure_resolved
    from kiro_crew.config.sections import MEMBER_APPROVAL_MODE_UNSET_EFFECTIVE

    # A final policy answer first: a passing deny must not refuse the saved choice.
    await asyncio.to_thread(ensure_resolved)
    # The thread lands on what the policy allows, as its workers and the open-time
    # seed do (``clamp_session_mode``); a stored mode it now denies is not refused.
    resp = await apply_approval_mode(
        state,
        mode=clamp_session_mode(mode or MEMBER_APPROVAL_MODE_UNSET_EFFECTIVE),
        slot=slot,
        slot_key=slot.key,
        request_app="",
        cron_creator="",
        audit_caller=lambda label: "dashboard:member_profile",
    )
    # The thread now holds the record's choice; the open-time seed must not redo it.
    # A refused apply leaves it unseeded, so a later open or turn seeds it.
    if resp.status < 400:
        note_taken(slot, taken)


async def api_kirocrew_agent_update(request: web.Request) -> web.Response:
    """PUT /api/agents/{name} or PUT /api/agents — update a Kiro Crew agent.

    In the first form the crew name comes from the URL path segment.  In the
    second form (the proxy-safe alternative) it comes from a ``name`` field in
    the JSON body: a reverse proxy that normalises percent-encoded paths decodes
    ``%20`` to a literal space, which is the HTTP request-line delimiter and
    produces a 502; putting the name in the body avoids that path entirely.
    Both forms share the same handler; the route without ``{name}`` is
    registered first so aiohttp's literal-path preference resolves it without
    ambiguity.
    """

    denied = await _require_owner(request, "agent.update")
    if denied is not None:
        return denied
    url_name = request.match_info.get("name", "")
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"error": "invalid JSON", "code": "invalid_json"}, status=400)
    if not isinstance(body, dict):
        return web.json_response(
            {"error": "body must be an object", "code": "body_not_object"}, status=400
        )
    # Body-form route: extract the name from the body BEFORE the mask-removal
    # pass below so it is never treated as a crew-record field to persist.
    if url_name:
        name = url_name
    else:
        body_name = body.pop("name", None)
        # Use verbatim: stripping would mismatch a stored key that differs only by
        # edge whitespace. .strip() here checks only that the value is non-empty,
        # not the key itself.
        name = body_name if isinstance(body_name, str) and body_name.strip() else ""
    if not name:
        return web.json_response({"error": "name is required", "code": "name_required"}, status=400)
    # WRITE-SIDE HALF of the roster mask, and it runs FIRST -- immediately after
    # the body-object check, before any validation. `GET /api/agents` replaces a
    # value it cannot show verbatim with `_SENSITIVE_MASK` (`_roster_mask`), and
    # a client that echoes the record back -- the agents page sends every field
    # on every save, so that `""` can clear a pin -- would otherwise persist the
    # mask over the stored original. A field carrying the mask therefore means
    # "unchanged" and is dropped here, which is the remedy
    # `_masked_config_dict`'s docstring prescribes verbatim: "MUST treat
    # `_SENSITIVE_MASK` as 'unchanged' and keep the stored value".
    #
    # Ordering is load-bearing, not cosmetic: `model` and `reasoning_effort` are
    # validated below and would REJECT an echoed mask with a 400, failing an edit
    # to some unrelated field. Dropping the masked entries before those checks
    # means a mask can never be validated as if it were content.
    #
    # It can run this early only because the predicate matches a FIXED sentinel
    # and needs no access to the stored record -- a rule that recognised the view
    # by recomputing the redaction of `agent` would have to wait for the config
    # load inside the lock, and would therefore sit after these validations.
    body = {key: val for key, val in body.items() if not _carries_mask(val)}
    # Its open chats take a new harness and name from here, so every one of them must be
    # back. A new approval mode alone waits for less, below: it ends what the chats still
    # coming back would bring with them.
    from kiro_crew.dashboard.slot_ownership import hold_for_every_chat

    if set(body) - {"approval_mode", "expected_approval_mode"}:
        if (held := await hold_for_every_chat(request)) is not None:
            return held
    # Binding-only fast path (the template pane's saved-as-you-go switch). The
    # generic path below writes a full ``cfg.save()`` snapshot, which races
    # every other config writer (CLI, settings PUTs) and silently reverts
    # their concurrent changes — so a payload that moves ONLY the binding goes
    # through the locked binding-delta writer instead, stale-checked against
    # the caller's expected prior binding when it supplies one.
    if "kiro_agent" in body and set(body) <= {"kiro_agent", "expected_kiro_agent"}:
        new_target = body["kiro_agent"]
        expected_raw = body.get("expected_kiro_agent")
        if expected_raw is not None and not isinstance(expected_raw, str):
            return web.json_response(
                {
                    "error": "expected_kiro_agent must be a string",
                    "code": "invalid_expected_kiro_agent",
                },
                status=400,
            )
        current = await asyncio.to_thread(KiroCrewConfig.load)
        if name not in current.agents:
            return web.json_response(
                {"error": f"Agent '{name}' not found", "code": "agent_not_found"}, status=404
            )
        stored_target = current.agents[name].kiro_agent
        if new_target != stored_target and (
            not isinstance(new_target, str) or not TEMPLATE_NAME_RE.fullmatch(new_target)
        ):
            return web.json_response(
                {"error": "invalid kiro_agent name", "code": "invalid_kiro_agent_name"},
                status=400,
            )
        # The new target itself stays acceptable so a repeated switch to the
        # same template is idempotent rather than a spurious conflict.
        expected: tuple[str, ...] | None = (
            None if expected_raw is None else (expected_raw, new_target)
        )
        if expected is None and new_target == stored_target:
            expected = (stored_target,)
        # Under the handler-level config lock, like fork/publish/reset: the
        # cross-process advisory lock inside ``_rebind_crew_locked`` guards the
        # file write, but it cannot stop the generic path below from saving a
        # full snapshot it loaded BEFORE this rebind (it holds this lock across
        # its load->save span and awaits in between). Without taking the same
        # lock here, that stale snapshot lands after the delta and silently
        # reverts the switch while both requests report success.
        from kiro_crew.dashboard.handlers.undo_identity_guard import (
            REQ_CARD_UNDO_CREWMATE_EXPECT,
            UNDO_IDENTITY_CHANGED_CODE,
            UNDO_IDENTITY_CHANGED_MESSAGE,
        )
        from kiro_crew.dashboard.handlers.update_request_keys import (
            REQ_CAPTURE_CHANGES,
            REQ_CHANGES,
        )

        # The card Undo's recorded member_id is compared inside the rebind's
        # cross-process critical section, so a crew recreated under this name by
        # another process before that lock is refused rather than rebound.
        undo_expect = request.get(REQ_CARD_UNDO_CREWMATE_EXPECT)
        try:
            async with _get_config_lock():
                # The binding replaced, read under the rebind's own file lock.
                replaced = await asyncio.to_thread(
                    _rebind_crew_locked,
                    name,
                    expected,
                    new_target,
                    expect_member_id=undo_expect if isinstance(undo_expect, str) else None,
                )
                if request.get(REQ_CAPTURE_CHANGES):
                    request[REQ_CHANGES] = {"kiro_agent": (replaced, new_target)}
        except CapabilityError as exc:
            error = exc.code
            if exc.code == "capabilities_editor_required":
                error = (
                    f"Template '{stored_target}' is managed by this crew's Capabilities "
                    "editor, so it cannot be switched here; change it in the Capabilities panel."
                )
            return web.json_response({"error": error, "code": exc.code}, status=exc.status)
        except _StaleBinding as exc:
            if exc.args == ("identity_changed",):
                return web.json_response(
                    {"error": UNDO_IDENTITY_CHANGED_MESSAGE, "code": UNDO_IDENTITY_CHANGED_CODE},
                    status=409,
                )
            return web.json_response(
                {
                    "error": "The crew's template changed underneath this switch; reload and retry.",
                    "code": "stale_binding",
                },
                status=409,
            )
        except _ForeignPrivateCopy as exc:
            return web.json_response(
                {
                    "error": f"Template '{new_target}' is crew '{exc.owner}'s private copy; "
                    "it cannot be bound to another crew.",
                    "code": "foreign_private_copy",
                },
                status=409,
            )
        except _UnverifiableLineage as exc:
            return web.json_response(
                {
                    "error": _lineage_unverifiable_error(new_target, exc),
                    "code": "lineage_unverifiable",
                },
                status=409,
            )
        # A binding change moves what the effort chain resolves, same as the
        # generic path.
        await _refresh_session_defaults(request, name)
        _sel().log_api_access(
            caller=request.get("user", "dashboard"),
            operation="agent.update",
            outcome="success",
            source="dashboard",
            resources=name,
        )
        return web.json_response({"ok": True, "name": name})
    if "model" in body:
        pending_model = normalize_agent_model(body["model"])
    # Rejected before the config is even loaded: the check is pure, and every
    # validation must land before the first field assignment below so a bad value
    # cannot leave the in-memory record half-updated.
    if "reasoning_effort" in body:
        effort_reason = _crew_effort_rejected(body["reasoning_effort"])
        if effort_reason:
            return web.json_response(
                {"error": effort_reason, "code": "invalid_reasoning_effort"}, status=400
            )
    # The dispatched-worker pair takes the crew pin's own validators: the same
    # five levels, and the same model guard (which passes "auto" and "").
    if "worker_reasoning_effort" in body:
        effort_reason = _crew_effort_rejected(body["worker_reasoning_effort"])
        if effort_reason:
            return web.json_response(
                {
                    "error": effort_reason.replace("reasoning_effort", "worker_reasoning_effort"),
                    "code": "invalid_worker_reasoning_effort",
                },
                status=400,
            )
    if "worker_model" in body:
        if not isinstance(body["worker_model"], str):
            return web.json_response(
                {"error": "worker_model must be a string", "code": "invalid_worker_model"},
                status=400,
            )
        # Stripped, NOT normalized: "auto" stays a pin here (workers on the
        # backend default) where the crew's own `model` would fold it to "".
        pending_worker_model = body["worker_model"].strip()
    # Same placement rule as reasoning_effort: validated up here, before the
    # lock and before any field or avatar-file mutation. A body that pairs a
    # bad `starred` with an avatar promotion would otherwise move the staged
    # picture and then 400 without rolling it back. Strictly a bool: a string
    # "false" from a hand-typed request must not read as truthy and star the crew.
    # Local: ``compose`` rebinds this module's functions onto the agents
    # handler namespace, so a module-level import here is not in scope.
    from kiro_crew.config.sections import MEMBER_APPROVAL_MODES

    if "approval_mode" in body and body["approval_mode"] not in MEMBER_APPROVAL_MODES:
        return web.json_response(
            {
                "error": "approval_mode must be one of " + ", ".join(MEMBER_APPROVAL_MODES),
                "code": "invalid_approval_mode",
            },
            status=400,
        )
    if "expected_approval_mode" in body and not isinstance(body["expected_approval_mode"], str):
        return web.json_response(
            {
                "error": "expected_approval_mode must be a string",
                "code": "invalid_expected_approval_mode",
            },
            status=400,
        )
    if "approval_mode" in body:
        # The Bot's live thread takes the new mode below, so one still coming back after a
        # restart is waited for. One this start could not read holds no save: what it kept
        # is ended with the save (``pending_modes.end_for_bot``).
        from kiro_crew.dashboard import owed_tabs, pending_modes, tab_waits

        state = request.app.get("state")
        loading = await tab_waits.hold_for_bot(request, name=name)
        if loading is not None and not owed_tabs.over(state):
            return loading
        if not await pending_modes.until_read(state, owed_tabs.CHANGE_WAIT_SECONDS):
            return tab_waits.sessions_loading()
    if "starred" in body and not isinstance(body["starred"], bool):
        return web.json_response(
            {"error": "starred must be a boolean", "code": "invalid_starred"}, status=400
        )
    from kiro_crew.config.sections_session import STAR_ORDER_MAX

    if "star_order" in body and (
        isinstance(body["star_order"], bool)
        or not isinstance(body["star_order"], int)
        or not 0 <= body["star_order"] <= STAR_ORDER_MAX
    ):
        return web.json_response(
            {
                "error": f"star_order must be an integer from 0 to {STAR_ORDER_MAX}",
                "code": "invalid_star_order",
            },
            status=400,
        )
    from kiro_crew.config.sections_session import BOT_MAX_WORKERS_MAX, BOT_MAX_WORKERS_MIN

    if "max_workers" in body and (
        isinstance(body["max_workers"], bool)
        or not isinstance(body["max_workers"], int)
        or not BOT_MAX_WORKERS_MIN <= body["max_workers"] <= BOT_MAX_WORKERS_MAX
    ):
        return web.json_response(
            {
                "error": (
                    f"max_workers must be an integer from {BOT_MAX_WORKERS_MIN} "
                    f"to {BOT_MAX_WORKERS_MAX}"
                ),
                "code": "invalid_max_workers",
            },
            status=400,
        )
    # Strictly strings, like display_name: the loader reads each as a string and
    # turns any other type into the default, but only on the NEXT load, so a
    # stored int or list would sit in the live record until then.
    for _text_field in ("workspace", "description", "triggers", "source"):
        if _text_field in body and not isinstance(body[_text_field], str):
            return web.json_response(
                {"error": f"{_text_field} must be a string", "code": f"invalid_{_text_field}"},
                status=400,
            )
    for _bool_field in ("dashboard_card_send", "show_sessions_in_list", "worker_conducts"):
        if _bool_field in body and not isinstance(body[_bool_field], bool):
            return web.json_response(
                {"error": f"{_bool_field} must be a boolean", "code": f"invalid_{_bool_field}"},
                status=400,
            )
    # Imported here, not at module level: every global an owner function reads
    # must be bound on the agents facade, which has no line to spare.
    from kiro_crew.config.sections_limits import crew_autocompact_pct_refusal

    autocompact_reason = (
        crew_autocompact_pct_refusal(body["autocompact_pct"]) if "autocompact_pct" in body else None
    )
    if autocompact_reason is not None:
        return web.json_response(
            {"error": autocompact_reason, "code": "invalid_autocompact_pct"}, status=400
        )
    if "memory_store" in body:
        memory_store_reason = _crew_memory_store_rejected(body["memory_store"])
        if memory_store_reason:
            return web.json_response(
                {"error": memory_store_reason, "code": "invalid_memory_store"}, status=400
            )
    if "provision_memory" in body:
        return web.json_response(
            {
                "error": "A bot's memory is set up only when the bot is created. Restore missing memory from a backup.",
                "code": "member_memory_creation_only",
            },
            status=400,
        )
    # The crewmate's own harness pin: "" clears it, anything else must be a
    # harness this gateway can start now. The model pins below are judged
    # against the harness the record will hold after this save.
    pending_backend: str | None = None
    if "acp_backend" in body:
        from kiro_crew.crewmate_harness import harness_pin_rejected

        pin_config = await asyncio.to_thread(KiroCrewConfig.load)
        backend_reason = await asyncio.to_thread(
            harness_pin_rejected, body["acp_backend"], pin_config
        )
        if backend_reason:
            return web.json_response(
                {"error": backend_reason, "code": "invalid_acp_backend"}, status=400
            )
        pending_backend = body["acp_backend"].strip()
    from kiro_crew.crewmate_harness import judges_a_model_edit

    # A re-sent stored value is not judged unless the harness moves; the locked
    # check below repeats this against the record it writes.
    prior = None
    if "model" in body or "worker_model" in body or pending_backend is not None:
        prior = (await asyncio.to_thread(KiroCrewConfig.load)).agents.get(name)
    # The Bot's harness can depend on its files on disk; read that answer fresh,
    # off the loop, before any model below is judged on it.
    from kiro_crew.crewmate_harness import refresh_crew_verdict

    await refresh_crew_verdict(name)
    prior_moves = prior is None or (
        pending_backend is not None and pending_backend != (prior.acp_backend or "")
    )
    if "model" in body and judges_a_model_edit(
        pending_model, prior.model if prior else "", prior_moves
    ):
        pending_reason = await _revalidate_crew_pin(
            pending_model, request, crew=name, acp_backend=pending_backend
        )
        if pending_reason:
            return web.json_response({"error": pending_reason, "code": "invalid_model"}, status=400)
    if "worker_model" in body and judges_a_model_edit(
        pending_worker_model, prior.worker_model if prior else "", prior_moves
    ):
        pending_reason = await _revalidate_crew_pin(
            pending_worker_model,
            request,
            for_workers=True,
            crew=name,
            acp_backend=pending_backend,
        )
        if pending_reason:
            return web.json_response(
                {"error": pending_reason, "code": "invalid_worker_model"}, status=400
            )
    # The locked check judges the stored models on a harness move, so read their
    # evidence too. While it is being re-read a stored model is neither served nor
    # refused, so the save waits: a refusal would tell the caller to clear it.
    if prior is not None and pending_backend is not None and prior_moves:
        from kiro_crew.dashboard.handlers.core import _ROLE_PIN_REVALIDATING

        for field in ("model", "worker_model"):
            if field in body:
                continue
            stored_reason = await _revalidate_crew_pin(
                getattr(prior, field),
                request,
                for_workers=field == "worker_model",
                crew=name,
                acp_backend=pending_backend,
            )
            if stored_reason == _ROLE_PIN_REVALIDATING:
                return web.json_response(
                    {"error": stored_reason, "code": "model_list_revalidating"}, status=503
                )
    harness_changed = False
    harness_refreshed = False
    from kiro_crew.config.load_memo import own_copy
    from kiro_crew.dashboard.bot_chat_follow import (
        clear_tab_on_line,
        follow_bot_save,
        follow_mark,
        follow_reload,
    )

    # Before the write: the config watcher sees it too, and a follow it makes after
    # this mark means the chat is already on the saved value.
    follow_since = follow_mark()
    async with _get_config_lock():
        cfg = own_copy(KiroCrewConfig.load())
        if name not in cfg.agents:
            return web.json_response({"error": f"Agent '{name}' not found"}, status=404)
        from kiro_crew.crewmate_harness import CrewmateHarnessUnavailable

        # A harness change re-judges the STORED pins too: a model the record
        # keeps but the new harness cannot serve would refuse every session.
        harness_moves = pending_backend is not None and pending_backend != (
            cfg.agents[name].acp_backend or ""
        )
        try:
            # The editor sends `model` with every save. Without a harness move an
            # inherit value or the stored value judges nothing, so a stored pin that
            # has since become unstartable must not refuse an edit to an unrelated field.
            checked_model = pending_model if "model" in body else cfg.agents[name].model
            if judges_a_model_edit(checked_model, cfg.agents[name].model, harness_moves):
                # Validated before the write, reusing the config loaded just above
                # so this costs no extra read.
                model_reason = _model_pin_rejected(
                    checked_model,
                    request,
                    cfg.agent.provider,
                    backend=_pin_entitlement_backend(cfg, name, pending_backend),
                )
                if model_reason:
                    return web.json_response(
                        {"error": model_reason, "code": "invalid_model"}, status=400
                    )
            checked_worker = (
                pending_worker_model if "worker_model" in body else cfg.agents[name].worker_model
            )
            if judges_a_model_edit(checked_worker, cfg.agents[name].worker_model, harness_moves):
                # Judged against the WORKER's harness: a crewmate's worker runs on
                # its crewmate's backend (`mate_worker.crewmate_worker_backend`),
                # and `create_session` trusts this pin for exactly that harness
                # (`_inherited_pin_foreign_to_child`).
                model_reason = _model_pin_rejected(
                    checked_worker,
                    request,
                    cfg.agent.provider,
                    backend=_pin_entitlement_backend(cfg, name, pending_backend, for_workers=True),
                )
                if model_reason:
                    return web.json_response(
                        {"error": model_reason, "code": "invalid_worker_model"}, status=400
                    )
        except CrewmateHarnessUnavailable as exc:
            return web.json_response({"error": str(exc), "code": exc.code}, status=409)
        agent = cfg.agents[name]
        # A change card's Undo arms the crewmate its apply wrote to. A
        # same-name recreate in another process is caught by
        # ``persist_member_config``'s locked memory-store check below (a new
        # crewmate gets a new store). An ordinary update carries no key.
        from kiro_crew.dashboard.handlers.undo_identity_guard import (
            REQ_CARD_UNDO_CREWMATE_EXPECT,
            REQ_CREWMATE_BEFORE_WRITE,
            REQ_CREWMATE_EXPECT_SOURCE,
            UNDO_IDENTITY_CHANGED_CODE,
            UNDO_IDENTITY_CHANGED_MESSAGE,
            identity_mismatch,
        )

        undo_expect = request.get(REQ_CARD_UNDO_CREWMATE_EXPECT)
        # Compared here before any side effect, and by the write itself with the record
        # on disk under the cross-process lock.
        expected_source = request.get(REQ_CREWMATE_EXPECT_SOURCE)
        if (
            isinstance(undo_expect, str)
            and identity_mismatch(undo_expect or None, getattr(agent, "member_id", None) or None)
        ) or (expected_source is not None and agent.source != expected_source):
            return web.json_response(
                {"error": UNDO_IDENTITY_CHANGED_MESSAGE, "code": UNDO_IDENTITY_CHANGED_CODE},
                status=409,
            )
        from kiro_crew.dashboard.handlers.update_request_keys import (
            REQ_CAPTURE_CHANGES,
            REQ_CHANGES,
            REQ_REFUSE_MASKED_STARTERS,
        )

        # The Owner PATCH arms this: its read leaves a masked starter out, so a list
        # it sends would delete that starter. Refused here on the record loaded under
        # the gateway lock, before any side effect, and again by the write itself on
        # the record on disk under the cross-process lock (another process's save).
        refuse_masked_starters = "starters" in body and bool(
            request.get(REQ_REFUSE_MASKED_STARTERS)
        )
        if refuse_masked_starters and _starters_masked(agent.starters):
            return _starters_masked_response()
        if "kiro_agent" in body and body["kiro_agent"] != agent.kiro_agent:
            new_target = body["kiro_agent"]
            if not isinstance(new_target, str) or not TEMPLATE_NAME_RE.fullmatch(new_target):
                return web.json_response(
                    {"error": "invalid kiro_agent name", "code": "invalid_kiro_agent_name"},
                    status=400,
                )
            try:
                await asyncio.to_thread(require_unmanaged_template, agent.kiro_agent)
            except CapabilityError as exc:
                error = exc.code
                if exc.code == "capabilities_editor_required":
                    error = (
                        f"Template '{agent.kiro_agent}' is managed by this crew's Capabilities "
                        "editor, so it cannot be switched here; change it in the Capabilities panel."
                    )
                return web.json_response({"error": error, "code": exc.code}, status=exc.status)
        prior_memory_store = agent.memory_store
        # A binding is immutable in both directions: a private store is never
        # shared or rebound, and a live V1 binding is kept until the owner opts
        # in. Every changed value is refused, the global store included, and so
        # is a V1 binding whose name no resolver composes
        # (``unusable_legacy_binding``). The CLI's ``agent update`` refuses the
        # same way.
        if "memory_store" in body and body["memory_store"] != prior_memory_store:
            return web.json_response(
                {
                    "error": "A member's memory identity cannot be rebound",
                    "code": "member_memory_immutable",
                },
                status=409,
            )
        # Captured BEFORE any mutation: what the effort chain reads today.
        effort_inputs_before = _effort_inputs(agent)
        effort_before = agent.reasoning_effort
        conducts_before = agent.worker_conducts
        # The Owner PATCH audits each field it changed. The record as loaded under
        # this lock, before any edit below, is what the save replaces.
        audit_before = copy.deepcopy(agent) if request.get(REQ_CAPTURE_CHANGES) else None
        # Best-effort per-member event log: snapshot the config-derived roster
        # fields before mutation so member/config can report which changed.
        _ev_before = {
            "kiro_agent": agent.kiro_agent,
            "workspace": agent.workspace,
            "memory_store": agent.memory_store,
            "model": agent.model,
            "source": agent.source,
            "starred": bool(agent.starred),
            "avatar": agent.avatar,
            "display_name": agent.display_name,
        }
        changed: list[str] = []
        warnings: list[str] = []
        starters_answer: dict = {}
        if "kiro_agent" in body:
            try:
                owner = await asyncio.to_thread(
                    _foreign_private_copy_owner, name, body["kiro_agent"]
                )
            except _UnverifiableLineage as exc:
                return web.json_response(
                    {
                        "error": _lineage_unverifiable_error(body["kiro_agent"], exc),
                        "code": "lineage_unverifiable",
                    },
                    status=409,
                )
            if owner:
                return web.json_response(
                    {
                        "error": f"Template '{body['kiro_agent']}' is crew '{owner}'s "
                        "private copy; it cannot be bound to another crew.",
                        "code": "foreign_private_copy",
                    },
                    status=409,
                )
            agent.kiro_agent = body["kiro_agent"]
            changed.append("kiro_agent")
        # Empty or whitespace keeps the current binding: "" is the create-only
        # "a workspace of its own" sentinel and is never stored.
        if "workspace" in body and body["workspace"].strip():
            from kiro_crew.member_workspace import DEFAULT_WORKSPACE

            _ws = body["workspace"]
            # Saved as before, but a new name missing from ``workspaces`` falls
            # back to another workspace's directory (which one depends on the
            # reader), silently sharing it, so the caller is told. ``default``
            # always resolves.
            if (
                _ws != agent.workspace
                and _ws not in cfg.workspaces
                and _ws not in (DEFAULT_WORKSPACE, cfg.default_workspace)
            ):
                logger.warning("crew %r bound to unconfigured workspace %r", name, _ws)
                warnings.append(
                    f"workspace '{_ws}' is not configured; "
                    "the crew shares a fallback workspace directory"
                )
            agent.workspace = _ws
            changed.append("workspace")
        if "model" in body:
            # "auto"/"" both mean inherit; store the single "" spelling so the
            # agent keeps deferring to the kiro pin / global fallback. Raw, not
            # str()-coerced — see the create path for why.
            agent.model = normalize_agent_model(body["model"])
            changed.append("model")
        if "reasoning_effort" in body:
            # Already validated above; "" is the inherit sentinel and clears a pin.
            agent.reasoning_effort = body["reasoning_effort"].strip()
            changed.append("reasoning_effort")
        if "worker_model" in body:
            # Validated above. "" = workers run the crewmate's own model;
            # "auto" is kept verbatim as a real pin (see the field's doc).
            agent.worker_model = pending_worker_model
            changed.append("worker_model")
        if "worker_reasoning_effort" in body:
            agent.worker_reasoning_effort = body["worker_reasoning_effort"].strip()
            changed.append("worker_reasoning_effort")
        if "max_workers" in body:
            # Validated above. Only this owner route writes it: no Bot tool does.
            agent.max_workers = body["max_workers"]
            changed.append("max_workers")
        if pending_backend is not None:
            # Validated above. "" clears the pin: the crewmate inherits again.
            harness_changed = pending_backend != (agent.acp_backend or "")
            agent.acp_backend = pending_backend
            changed.append("acp_backend")
        if "autocompact_pct" in body:
            # Validated above. 0 inherits; the crew's sessions read it live
            # (``crew_autocompact_pct``), a session's own override still wins.
            agent.autocompact_pct = float(body["autocompact_pct"])
            changed.append("autocompact_pct")
        if "worker_conducts" in body:
            # Validated above as a strict bool. Only this owner route writes it:
            # no Bot tool does, as for ``max_workers``. Read at each worker's
            # session start (``members.conducting_worker_session``); a change
            # reloads the Bot's workers after the save, below.
            agent.worker_conducts = body["worker_conducts"]
            changed.append("worker_conducts")
        if "approval_mode" in body:
            # Compare-and-set: the profile sends the value it last read, and a
            # write made from a stale read is refused with the current value,
            # so the server, not the browser, decides which pick wins. Checked
            # under the config lock against the record loaded inside it.
            expected_mode = body.get("expected_approval_mode")
            if expected_mode is not None and expected_mode != agent.approval_mode:
                return web.json_response(
                    {
                        "error": "the permission changed since it was read",
                        "code": "approval_mode_conflict",
                        "approval_mode": agent.approval_mode,
                    },
                    status=409,
                )
            from kiro_crew.approval_mode_policy import session_mode_permitted

            # A NEW mode the ``permission_mode`` policy denies is refused; resending
            # the stored one saves, and its live grant is clamped where it is seeded.
            if body["approval_mode"] != agent.approval_mode and not session_mode_permitted(
                body["approval_mode"]
            ):
                return web.json_response(
                    {
                        "error": f"approval mode {body['approval_mode']!r} is disabled by "
                        "your organization's policy",
                        "code": "mode_disabled_by_policy",
                        "mode": body["approval_mode"],
                    },
                    status=403,
                )
            # Validated above. Only ever a real choice: the profile never sends
            # "" back, so a pinned mode cannot fall back to the trust default.
            agent.approval_mode = body["approval_mode"]
            changed.append("approval_mode")
        if "description" in body:
            agent.description = body["description"]
            changed.append("description")
        if "starters" in body:
            # The owner's button text, never a refusal: what passes is saved and each
            # value left out, or kept without some characters, is named in ``warnings``;
            # a non-list keeps the saved ones. The answer carries what was kept and the
            # place and reason of each such value, with the characters taken out, so the
            # editor shows the saved list and says why each line went or changed.
            from kiro_crew.member_starters import clean_starters

            if isinstance(body["starters"], list):
                cleaned = clean_starters(body["starters"])
                agent.starters = cleaned.kept
                changed.append("starters")
                warnings.extend(cleaned.warnings)
                starters_answer = {
                    "starters": list(cleaned.kept),
                    "starters_left_out": [item._asdict() for item in cleaned.left_out],
                }
            else:
                warnings.append("starters must be a list of text; the saved starters were kept")
        if "display_name" in body:
            # Presentation only, but strictly a string: a non-string here would
            # be stored verbatim and then rendered by every roster surface.
            # "" is a real value — it clears the label back to the name.
            if not isinstance(body["display_name"], str):
                return web.json_response(
                    {"error": "display_name must be a string", "code": "invalid_display_name"},
                    status=400,
                )
            agent.display_name = body["display_name"].strip()
            changed.append("display_name")
        if "triggers" in body:
            agent.triggers = body["triggers"]
            changed.append("triggers")
        if "session_color" in body:
            _sc = body["session_color"]
            _norm = _safe_color(_sc)
            if _sc not in ("", None) and not _norm:
                return web.json_response(
                    {
                        "error": "session_color must be #rrggbb or empty",
                        "code": "invalid_color_hex",
                    },
                    status=400,
                )
            agent.session_color = _norm
            changed.append("session_color")
        _avatar_promoted = False
        _avatar_pin = ""
        _prior_pin: object = None
        _remove_files_after_save = False
        if "avatar" in body:
            _raw_av = body["avatar"]
            _av = _safe_avatar(_raw_av)
            # Same 400 convention as session_color: junk that coerces to "no
            # override" is refused rather than silently clearing the face.
            # None/{} are the explicit "reset to name-derived" spellings, and
            # a well-formed ghost override that collapses all-empty is the
            # validator's own reset rule, not caller junk.
            if _raw_av not in (None, {}) and not _av and not _is_ghost_shaped(_raw_av):
                return web.json_response(
                    {
                        "error": "avatar must be {'kind': 'ghost', 'traits'/'motions'/'sounds': {...}}, {'kind': 'image'}, {'kind': 'pack', 'id': ...}, or empty",
                        "code": "invalid_avatar",
                    },
                    status=400,
                )
            _av = _carry_motions_through_motionless_save(agent.avatar, _raw_av, _av)
            if _av.get("kind") == "image":
                # THE commit point for pictures, under this same config lock.
                # `promote` is a wire-only directive (never persisted — the
                # validator drops it): the client sets it exactly when THIS
                # save staged a fresh upload. Without it, a leftover staging
                # from an earlier failed or abandoned save must NOT ride along
                # into an unrelated edit — it is discarded instead, and the
                # crew keeps wearing its current picture.
                _tok = _raw_av.get("token") if isinstance(_raw_av, dict) else None
                _wants_promote = isinstance(_raw_av, dict) and _raw_av.get("promote") is True
                _prior_pin = agent.avatar.get("file")
                if _wants_promote and not isinstance(_tok, str):
                    # `promote` without its staging token must not slide into
                    # the picture-keeping branch: that would discard the
                    # staged replacement and report success for a save that
                    # installed nothing.
                    return web.json_response(
                        {
                            "error": "promote requires the staging token from the upload",
                            "code": "avatar_file_missing",
                        },
                        status=400,
                    )
                if _wants_promote and isinstance(_tok, str):
                    _promoted = await _drained_to_thread(_promote_pending_avatar, name, _tok)
                    _avatar_promoted = _promoted is not None
                    if _promoted is None:
                        # The bytes THIS save staged are gone (a newer save
                        # re-staged the slot, or staging was cleaned up).
                        # Falling back to the current live picture would
                        # report success while silently dropping the user's
                        # selected replacement — fail the commit instead.
                        return web.json_response(
                            {
                                "error": "staged avatar no longer matches this save"
                                " — upload the picture again",
                                "code": "avatar_file_missing",
                            },
                            status=400,
                        )
                    stamp, _avatar_pin = _promoted
                else:
                    await _drained_to_thread(_discard_pending_avatar, name)
                    # A picture-keeping edit (no fresh upload): stamp from the
                    # file the config's pin already selects.
                    _live = await asyncio.to_thread(_live_avatar_file, name, _prior_pin)
                    stamp = None
                    if _live is not None:
                        _avatar_pin = _live.name[len(_avatar_stem(name)) + 1 :]
                        try:
                            stamp = int((await asyncio.to_thread(_live.stat)).st_mtime_ns)
                        except OSError:
                            stamp = None
                if stamp is None:
                    return web.json_response(
                        {
                            "error": "no uploaded avatar file to commit — POST the picture first",
                            "code": "avatar_file_missing",
                        },
                        status=400,
                    )
                # Rebuilt, not mutated, so the record carries exactly the
                # committed stamp and pin. The cue is validated INPUT rather than
                # commit output, so it has to be carried across explicitly --
                # otherwise saving a sound on a crew that wears a picture reports
                # success and stores nothing. `motions` is not carried: the
                # validator drops it on this tier, so there is never one here.
                _av = {
                    "kind": "image",
                    "v": stamp,
                    "file": _avatar_pin,
                    **{k: v for k, v in _av.items() if k in ("expressions", "sounds")},
                }
            elif agent.avatar.get("kind") == "image":
                # Leaving the picture tier: the stored file must not linger
                # as a silently-retrievable orphan — but only once the config
                # write that stops selecting it has actually succeeded.
                _remove_files_after_save = True
            agent.avatar = _av
            changed.append("avatar")
        if "source" in body:
            agent.source = body["source"]
            changed.append("source")
        if "starred" in body:
            # Already validated above, before any mutation.
            agent.starred = body["starred"]
            changed.append("starred")
        if "star_order" in body:
            agent.star_order = body["star_order"]
            changed.append("star_order")
        if not agent.starred and agent.star_order:
            # An unstarred crew holds no dock position, so starring it again
            # puts it at the bottom instead of back in its old slot.
            agent.star_order = 0
            if "star_order" not in changed:
                changed.append("star_order")
        if "dashboard_card_send" in body:
            # Already validated above, before any mutation.
            agent.dashboard_card_send = body["dashboard_card_send"]
            changed.append("dashboard_card_send")
        if "show_sessions_in_list" in body:
            agent.show_sessions_in_list = body["show_sessions_in_list"]
            changed.append("show_sessions_in_list")
        effort_inputs_after = _effort_inputs(agent)
        # Avatar rollback applies only to ordinary failure: cancellation may
        # arrive after the drained worker published the new avatar pin. Store
        # cleanup independently checks the current locked config, so a landed
        # memory binding survives even when the request was cancelled.
        from kiro_crew.memory_stores import (
            MemberApprovalConflict,
            MemberFieldConflict,
            MemberStartersMasked,
            check_member_approval_mode,
            check_member_starters,
        )

        expected_on_disk = body.get("expected_approval_mode") if "approval_mode" in body else None
        # The audited save takes its "before" from the values the write replaced on
        # disk, under the cross-process lock: a CLI write since audit_before was taken
        # is what it overwrote. The save itself stays last-write-wins.
        replaced_on_disk: dict[str, object] | None = {} if audit_before is not None else None

        async def _persist() -> None:
            await _drained_to_thread(
                lambda: persist_member_config(
                    cfg,
                    name,
                    expected_store=prior_memory_store,
                    changed_fields=set(changed),
                    expected_approval_mode=expected_on_disk,
                    expected_values=(
                        None if expected_source is None else {"source": expected_source}
                    ),
                    replaced=replaced_on_disk,
                    refuse_stored_starters=_starters_masked if refuse_masked_starters else None,
                    before_write=request.get(REQ_CREWMATE_BEFORE_WRITE),
                )
            )
            if harness_changed:
                from kiro_crew import members as members_mod

                state = request.app.get("state")
                log = getattr(state, "conversation_log", None)
                if log is not None:
                    slug = members_mod.member_slug(name, cfg)
                    binding = await asyncio.to_thread(members_mod.read_dm_binding, slug)
                    if (
                        binding is not None
                        and binding["member"] == name
                        and binding["slot_key"] not in getattr(state, "_slots", {})
                    ):
                        # A closed DM inherits the new harness without opening its tab.
                        # The guarded patch preserves history and cannot recreate it.
                        key = members_mod.member_thread_session_alias(
                            slug, binding.get("memory_store", "")
                        )
                        # A tab still open on it (a workflow result tab) holds the chat's picks.
                        await clear_tab_on_line(state, key, {"model", "reasoning_effort"}, agent)
                        await _drained_to_thread(
                            lambda: log.update_metadata_if(
                                key,
                                {"model": "", "reasoning_effort": ""},
                                lambda _meta: True,
                                require_existing=True,
                            )
                        )

        async def _save_onto_new_harness() -> tuple[web.Response | None, bool]:
            """Write the record (``_persist``) inside a reload of the crewmate's live DM chat.

            Lock order is config, then the slot locks, as member updates take them.
            ``_persist`` runs in each reload's ``after_reset_in_lock`` hook: the busy
            and sub-agent guards passed, the old process is gone, and the slot and
            session locks are held, so a turn that cold-starts meanwhile waits on the
            session lock and starts on the new harness, while a turn already running
            makes the reset decline before anything is written. The same hook
            refreshes the provider factory and clears the chat's own model and effort
            picks. The transcript and resume pointer stay.

            Returns ``(refusal, refreshed)``: a 409 ``crewmate_harness_busy`` with
            nothing written, or ``None`` once the record is written.
            """
            import json

            from kiro_crew import members as members_mod
            from kiro_crew.dashboard.chat_handlers import (
                _switch_target_busy,
                effective_session_key,
                reload_slot_session,
            )

            state = request.app.get("state")
            slots = [
                s
                for s in list(getattr(state, "_slots", {}).values())
                if s.mode == members_mod.DM_SLOT_MODE and s.agent == name
            ]
            if not slots:
                await _persist()
                return None, False
            # The name the roster shows, never a stored value it would mask.
            label = (agent.display_name or "").strip()
            shown = label if label and _roster_mask(label) == label else name
            # One reload per session: the session's switch lock is not reentrant.
            order = list({effective_session_key(s): s for s in reversed(slots)}.values())
            if len(order) > 1:
                # A second chat's refusal would land after the first was torn down.
                return (
                    web.json_response(
                        {
                            "error": (
                                f"{shown} has more than one chat open. Close the Bot's "
                                "other chat, then change the agent harness."
                            ),
                            "code": "crewmate_harness_busy",
                        },
                        status=409,
                    ),
                    False,
                )
            # The write's permission and starters checks, run before the teardown
            # they would follow.
            await _drained_to_thread(check_member_approval_mode, name, expected_on_disk)
            await _drained_to_thread(
                check_member_starters, name, _starters_masked if refuse_masked_starters else None
            )

            def _busy(slot: Any, session_key: str) -> bool:
                provider = state.sessions.get_provider(session_key)
                if provider is not None and provider.has_active_turn():
                    return True
                return bool(slot._queue) or _switch_target_busy(state, slot, session_key, provider)

            def _refusal(response: web.Response) -> web.Response:
                try:
                    code = json.loads(response.text or "{}").get("code", "")
                except (TypeError, ValueError, AttributeError):
                    code = ""
                if code == "slot_subagents_running":
                    message = (
                        f"{shown} has sub-agents running. Wait for them to finish, "
                        "or stop them, then change the agent harness."
                    )
                elif code == "turn_in_flight":
                    message = (
                        f"{shown} is in the middle of a reply. Wait for it to finish, "
                        "or stop it, then change the agent harness."
                    )
                else:
                    message = f"{shown}'s chat changed during this save. Try again."
                return web.json_response(
                    {"error": message, "code": "crewmate_harness_busy"}, status=409
                )

            async def _reload(index: int) -> web.Response | None:
                if index == len(order):
                    await _persist()
                    # The respawn starts on the saved model and effort: no follow restarts it.
                    follow_reload(state, name, agent)
                    await _refresh_session_defaults(request, name)
                    for s in slots:
                        # The chat's own picks were made for the old harness.
                        s.model = ""
                        s.jev_route = False
                        s._model_pick_gen += 1
                        s.reasoning_effort = ""
                        s._deferred_model_switch_key = ""
                        s._pending_model_pick = None
                        s._dirty = True
                    return None
                slot = order[index]
                inner: list[web.Response | None] = []

                async def _after_teardown(_session_key: str) -> None:
                    inner.append(await _reload(index + 1))

                response = await reload_slot_session(
                    state,
                    slot,
                    slot.key,
                    still_ours=lambda _after: state._slots.get(slot.key) is slot,
                    denied=lambda _session_key: None,
                    busy=lambda session_key: _busy(slot, session_key),
                    notice=(
                        "Session reloaded so this Bot runs on its new agent harness. "
                        "The conversation is kept."
                    ),
                    after_reset_in_lock=_after_teardown,
                )
                # Once the hook ran its answer stands: a guard after it refuses only
                # the respawn, and the record is written by then.
                return inner[0] if inner else _refusal(response)

            refusal = await _reload(0)
            return refusal, refusal is None

        harness_refusal: web.Response | None = None
        try:
            if harness_changed:
                harness_refusal, harness_refreshed = await _save_onto_new_harness()
            else:
                await _persist()
        except MemberApprovalConflict as conflict:
            # Lost to a write from another process: nothing was saved and the
            # live thread is not touched.
            if _avatar_promoted:
                await _drained_to_thread(_rollback_promoted_avatar, name, _avatar_pin, _prior_pin)
            return web.json_response(
                {
                    "error": "the permission changed since it was read",
                    "code": "approval_mode_conflict",
                    "approval_mode": conflict.current,
                },
                status=409,
            )
        except MemberStartersMasked:
            # Another process saved a starter this API would mask: nothing was saved.
            if _avatar_promoted:
                await _drained_to_thread(_rollback_promoted_avatar, name, _avatar_pin, _prior_pin)
            return _starters_masked_response()
        except MemberFieldConflict:
            # Another process changed the Bot's source: nothing was saved.
            if _avatar_promoted:
                await _drained_to_thread(_rollback_promoted_avatar, name, _avatar_pin, _prior_pin)
            return web.json_response(
                {"error": UNDO_IDENTITY_CHANGED_MESSAGE, "code": UNDO_IDENTITY_CHANGED_CODE},
                status=409,
            )
        except BaseException as exc:
            if isinstance(exc, Exception) and _avatar_promoted:
                await _drained_to_thread(_rollback_promoted_avatar, name, _avatar_pin, _prior_pin)
            raise
        if harness_refusal is not None:
            # A reply or sub-agents are running on the crewmate's chat: nothing
            # was saved and the live thread is untouched.
            if _avatar_promoted:
                await _drained_to_thread(_rollback_promoted_avatar, name, _avatar_pin, _prior_pin)
            return harness_refusal
        if audit_before is not None and replaced_on_disk is not None:
            # (replaced on disk, stored) per field; audit_before only for a field the
            # persist did not write.
            request[REQ_CHANGES] = {
                f: (
                    (
                        replaced_on_disk[f]
                        if f in replaced_on_disk
                        else getattr(audit_before, f, None)
                    ),
                    copy.deepcopy(getattr(agent, f, None)),
                )
                for f in dict.fromkeys(changed)
            }
        if _avatar_promoted:
            await _drained_to_thread(_commit_promoted_avatar, name, _avatar_pin)
        if _remove_files_after_save:
            await _drained_to_thread(_remove_avatar_files, name)
        if "approval_mode" in changed:
            # The server owns both writes: the crewmate's live DM thread takes
            # the saved permission here, under the same config lock as the
            # compare-and-set above, so no browser write can land out of order.
            await _apply_member_approval_to_live_thread(request, name, agent.approval_mode)
        if "display_name" in changed:
            # The mate's home folder carries its display name. Cleared back to
            # blank, it carries the label the rest of the dashboard falls back
            # to, so the first mate's folder reads "Bot" and not its key.
            from kiro_crew.agent_files import member_label
            from kiro_crew.dashboard.mate_folders import follow_display_name

            await follow_display_name(
                request.app.get("state"), name, agent.memory_store, member_label(name, agent)
            )
        if agent.worker_conducts is not conducts_before:
            # A running worker keeps what its session start gave it, the kit and the
            # parts read per call alike, until its next start. Reloading the Bot's
            # workers brings that start now (an idle one at once, a busy one at its
            # turn end, its conversation kept), as a worker-kit policy change does.
            # Each says the setting changed: the reload's default notice says
            # capabilities were added, which turning the switch off is not.
            from kiro_crew.dashboard.crewmate_worker_reload import schedule_reload_workers

            schedule_reload_workers(
                request.app.get("state"),
                name,
                notice=(
                    "Session reloaded so it picks up this Bot's changed worker setting. "
                    "The conversation is kept."
                ),
            )
        # Best-effort per-member event log: the save succeeded, so emit a
        # config snapshot with the list of fields that actually changed.
        try:
            from kiro_crew import eventlog_hooks
            from kiro_crew.dashboard.handlers.members import normalize_member_source
            from kiro_crew.eventlog.types import MEMBER_CONFIG
            from kiro_crew.members import member_slug

            _ev_after = {
                "kiro_agent": agent.kiro_agent,
                "workspace": agent.workspace,
                "memory_store": agent.memory_store,
                "model": agent.model,
                # Bounded to the roster vocabulary, matching the roster row and
                # ``_config_snapshot_for_agent`` — ``source`` is agent-writable
                # free text, so a credential- or URL-shaped value must not reach
                # the durable projection (which the drawer and WS ship) raw.
                "source": normalize_member_source(agent.source),
                "starred": bool(agent.starred),
                "avatar": agent.avatar,
                # Presentation label; ships raw here like its config peers —
                # the projection delivery path redacts every string before the
                # browser (`_redact_projection_value`), and the HTTP roster row
                # masks it independently (`_roster_mask`).
                "display_name": agent.display_name,
            }
            _ev_changed = [k for k, v in _ev_after.items() if v != _ev_before.get(k)]
            # A save that touched none of the roster fields is not a fact worth
            # recording: the projection would fold to the same value and emit
            # nothing, leaving only a no-op line in the log.
            if _ev_changed:
                # Off the event loop: ``emit`` opens the member log and does a
                # synchronous ``os.fsync`` append, which would otherwise stall
                # every gateway task on this async handler.
                await asyncio.to_thread(
                    eventlog_hooks.emit,
                    # member_slug, not the bare fold: a member may carry an explicit
                    # `member_id`, and the roster keys their log by it. Folding the
                    # name here would write this event to a DIFFERENT log than the
                    # roster reads, so the change would never appear. `cfg` is the
                    # config this handler already loaded, so the resolve costs no
                    # I/O on the loop -- member_slug would otherwise load it here.
                    member_slug(name, cfg),
                    name,
                    MEMBER_CONFIG,
                    {**_ev_after, "changed": _ev_changed},
                )
        except Exception:
            logger.debug("member/config event-log hook failed", exc_info=True)
    # Compared, not merely "the body carried the field": the crew form sends
    # reasoning_effort on every save (that is what makes clearing a pin possible)
    # and refresh_defaults drains the warm pool, so refreshing on presence would
    # cost a cold start on every unrelated crew edit. A re-bound kiro_agent counts
    # too -- the role default reads it. Outside the config lock, because the
    # refresh takes the session locks.
    # A harness pin is read by the provider factory from the config it was built
    # with, the same staleness the effort pin has, so it takes the same refresh,
    # unless the chat's reload already ran it after the write.
    # A changed Bot model takes the same refresh: a Bot that inherits a model
    # reaches the session through the manager's own config, which the refresh
    # replaces, so the chat's reset below does not restart on the old model.
    model_changed = "model" in changed and agent.model != _ev_before["model"]
    if (
        effort_inputs_after != effort_inputs_before or harness_changed or model_changed
    ) and not harness_refreshed:
        await _refresh_session_defaults(request, name)
    # Only a field whose value changed: a save that repeats the stored model or
    # effort (a rename in the editor, a card naming the current model) keeps the
    # chat's own pick. After the refresh, so a turn that consumes the chat's reset
    # restarts through a factory that already holds the saved effort.
    followed = [
        field
        for field, before in (
            # A hand-edited "auto" is stored back as "", the same inherit.
            ("model", normalize_agent_model(_ev_before["model"])),
            ("reasoning_effort", effort_before),
        )
        if field in changed and getattr(agent, field) != before
    ]
    if followed:
        await follow_bot_save(request.app.get("state"), name, cfg, followed, since=follow_since)
    _sel().log_api_access(
        caller=request.get("user", "dashboard"),
        operation="agent.update",
        outcome="success",
        source="dashboard",
        resources=f"{name} ({','.join(changed)})",
    )
    result: dict = {"ok": True, "name": name, "memory_store": agent.memory_store}
    result.update(starters_answer)
    if warnings:
        result["warnings"] = warnings
    return web.json_response(result)
