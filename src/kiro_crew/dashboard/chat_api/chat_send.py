"""The send path: ``POST /api/chat`` and the steer-or-queue decision a busy slot's
human send asks for.
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

from aiohttp import web

from kiro_crew import chat_names, turn_timing

if TYPE_CHECKING:
    from kiro_crew.dashboard.chat_handlers import (
        _CREATABLE_MODES,
        _CREW_PERSON_STEER,
        CHAT_BANNER_META_KEY,
        HUMAN_TURN_META_KEY,
        PASTES_META_KEY,
        RESERVED_ROW_META_KEYS,
        STEER_REQUEUED,
        STEER_STEERED,
        TEXT_INJECTED_META_KEY,
        TURN_ACTOR_META_KEY,
        TURN_END_WIRE_CLS,
        DashboardState,
        KiroCrewConfig,
        _app_acquisition_conflict,
        _app_hides_own_mode,
        _app_send_refused,
        _app_slot_acquisition_denial,
        _app_slot_acquisition_recheck,
        _arm_pending_reset_retry,
        _build_stream_chunk,
        _channel_pin_refusal,
        _ChatSlot,
        _committed_if_accepted,
        _composer_locked_answer,
        _deny_app_session_settings,
        _emit_agent_assignment,
        _forwards_harness_command,
        _history_key_for,
        _loading_refusal,
        _maybe_auto_title,
        _normalize_slot_key,
        _person_crew_worker_root,
        _record_explicit_agent_selection,
        _redact_meta,
        _run_chat,
        _send_binds_agent,
        _send_id_of,
        _send_writes_persona,
        _settle_send_race,
        _start_next_queued_turn,
        _sweep_stale_permissions,
        _wait_over_refusal,
        _wake_pending_reset_retry,
        app_slot_is_local_user_session,
        attachment_meta,
        audit_app_slot_denial,
        chat_message_frame,
        crew_steer_discarded,
        cron_creator_admission,
        cron_creator_stamp,
        cron_slot_creator,
        decided_message_handling,
        deny_app_session_control,
        drained_to_thread,
        effective_session_key,
        fork_title_pending,
        hold_crew_steer,
        is_claude_code,
        is_registered_agent_name,
        knowledge_meta,
        late_wait_over_refusal,
        load_window_off_loop,
        logger,
        mark_crew_steer,
        maybe_auto_link_slack,
        maybe_auto_tag,
        member_thread_grant,
        members_mod,
        message_required_error,
        normalize_send_id,
        normalize_theme_consent_sha,
        paste_meta,
        pin_private_agent_store,
        queue_for_next_turn,
        queued_text_for_display,
        quote_meta,
        read_bounded_json,
        record_crew_steer_later,
        relay_archive_refusal,
        request_slot_origin,
        resolve_agent_bindings,
        resolve_session_agent_bindings,
        restore_agent_selection,
        retire_answered_card,
        row_mid,
        schedule_fork_title,
        sel,
        slot_is_live,
        slot_not_found,
        spawn_guarded_turn,
        start_queue_persist,
        steer_into_running_turn,
        steer_is_auto,
        steered_answer,
        string_field_error,
        subagents_hold_user_messages,
        teardown_hold_active,
        warm_project_agent_names,
        warn_if_not_durable,
        write_sse_or_abort,
    )


async def _send_harness_command(message: str, state: DashboardState, slot: _ChatSlot) -> str:
    """The harness slash command *message* opens with, or ``""`` for plain text.

    The same predicate the runner forwards on (``_forwards_harness_command``), so
    what this refuses is exactly what would reach the harness as a command. The
    config is read only for a first word that starts with ``/``.
    """
    first_word = message.split()[0] if message.strip() else ""
    if not first_word.startswith("/"):
        return ""
    cfg = await asyncio.to_thread(KiroCrewConfig.load)
    cc_provider = is_claude_code(cfg.agent.provider)
    forwarded = await _forwards_harness_command(
        state, effective_session_key(slot), first_word, cc_provider=cc_provider, message=message
    )
    return first_word if forwarded else ""


async def api_chat(request: web.Request) -> web.StreamResponse:
    """POST /api/chat — send message to a slot, stream response via SSE.

    A send the person types into a Crew Mode worker's own composer is a steer, the
    same as the side panel's steer route: once it was accepted, the one person-steer
    transaction (``crew_workers.person_steer``) writes its ``steer`` event on the
    ledger that holds the worker's item. The JSON receipt answers once the message
    is delivered or queued, with ``ledger_pending``: the record is written in the
    background (``record_crew_steer_later``), and a failed one reaches the composer
    over the socket, so it never shows a recorded steer that was only delivered.
    """
    resp = await _api_chat_send(request)
    pending = request.get(_CREW_PERSON_STEER)
    # Only an accepted send is a steer; its receipt is always a plain 200.
    if not pending or resp.status != 200:
        return resp
    root, worker, message = pending

    receipt: Any = None
    if isinstance(resp, web.Response) and resp.content_type == "application/json":
        try:
            receipt = json.loads(resp.text or "{}")
        except ValueError:
            receipt = None
    if isinstance(receipt, dict) and receipt.get("stopped"):
        # Stop landed while the send was held: nothing reached the crew member.
        return resp
    if isinstance(receipt, dict) and receipt.get("steered") is True:
        # Written into the running turn, not read yet: recorded when the turn reads
        # it (``crew_steer_consumed``), never if the person takes it back first.
        receipt.update(ledger_event=None, ledger_error=None, ledger_pending=True)
        return web.json_response(receipt)
    state = request.app["state"]
    queue_id = receipt.get("queue_id") if isinstance(receipt, dict) else None
    if isinstance(receipt, dict) and receipt.get("queued") is True and not queue_id:
        # The turn's teardown requeued the steer while it was being written. The
        # hold set before the write already moved onto its entry
        # (``crew_steer_requeued``), and the drain may have delivered and recorded
        # it by now: record nothing here, and never look the entry up by its text.
        receipt.update(ledger_event=None, ledger_error=None, ledger_pending=True)
        return web.json_response(receipt)
    if isinstance(queue_id, str) and queue_id:
        # Queued, not delivered: the steer is recorded when the drain hands the
        # entry to the worker (with its text as edited then), and never when the
        # person cancels it first (edge review R2 F5).
        slot = (getattr(state, "_slots", None) or {}).get(worker)
        entry = next(
            (e for e in (getattr(slot, "_queue", None) or []) if e.get("id") == queue_id),
            None,
        )
        if entry is not None:
            mark_crew_steer(entry, root, worker)
            receipt.update(ledger_event=None, ledger_error=None, ledger_pending=True)
            return web.json_response(receipt)
    # Delivered now. The record waits on the board lock and the crew-log writer,
    # which a busy writer holds past the client's send timeout, so it runs in the
    # background in send order; a failure reaches the composer over the socket.
    record_crew_steer_later(state, root, worker, message)
    if isinstance(receipt, dict):
        receipt.update(ledger_event=None, ledger_error=None, ledger_pending=True)
        return web.json_response(receipt)
    return resp


async def _api_chat_send(request: web.Request) -> web.StreamResponse:
    """The send itself; :func:`api_chat` adds the Crew Mode worker steer record."""
    # Imported here: this module's bodies run in the chat_handlers namespace.
    from kiro_crew.dashboard import card_send, channel_prompt, draft_hold, redaction_audience
    from kiro_crew.dashboard.crew_api_chat_send import named_chat_gone, sent_meta

    _timing_t0 = turn_timing.now()
    state: DashboardState = request.app["state"]
    body, body_err = await read_bounded_json(request, max_bytes=None)
    if body_err is not None:
        return body_err
    assert body is not None  # read_bounded_json returns (dict, None) on success
    # A launch whose text the person did not type says so (`launch_origin:
    # "software"`), and its turn then goes out as injected context on every arm
    # below, so a picture the text names stays a path. The field can only take
    # authorship away, never grant it, so the body is trusted for it; any other
    # value is refused before anything is written.
    launch_origin = body.get("launch_origin")
    if launch_origin is not None and launch_origin != "software":
        return web.json_response(
            {"error": 'launch_origin must be "software"', "code": "invalid_launch_origin"},
            status=400,
        )
    _text_injected = launch_origin == "software"
    # Whether a PERSON typed this send: not an app token, nor a hub conductor's send
    # marked agent-origin (`agent_origin`, the `crew` actor's turn), nor a script
    # cron's `send_to_session`, whose `cron:` key the transport attests. Every
    # person-only grant below reads `_person_send`; app-scope checks read `request_app`.
    from kiro_crew.dashboard import outside_text
    from kiro_crew.dashboard import sandboxed_internal_caller as _sandboxed
    from kiro_crew.dashboard.agent_origin import note_person_send, send_is_agent_origin
    from kiro_crew.dashboard.headless_marker import apply as _headless

    _agent_origin = send_is_agent_origin(body)
    _sender_outside = False
    _sandboxed_sender = ""
    cron_creator = await cron_slot_creator(request)
    if not cron_creator and await _sandboxed.is_sandboxed_internal_caller(request):
        # The secret alone does not make a sandboxed process the person.
        refused = await _sandboxed.chat_send_refusal(request)
        if refused is not None:
            return refused
        _agent_origin = True
        # What it sends is no more the owner's crew's than the turn it runs in.
        _sender = await _sandboxed.attested_session(request)
        _sender_outside = outside_text.sender_is_outside(state, _sender)
        _sandboxed_sender = _sender
    _person_send = not request.get("app", "") and not _agent_origin and not cron_creator
    note_person_send(state, _person_send, request)
    from kiro_crew.embeddings_shared import warm_embedder_for_person_soon as _warm  # no focus frame

    if _person_send:  # a person's send: the model loads before this build asks for a vector
        _warm()
    message = body.get("message", "")
    not_string = string_field_error("message", message)
    if not_string is not None:
        return not_string
    message = message.strip()
    if _agent_origin and isinstance(message, str):
        # Not the session's own human's words, so the same redaction the queue drain
        # gives a non-user entry (`queue_drain`, `deliver_as_typed`): the `user` row is
        # served unredacted, and this text is that row and the turn's input, as queued.
        from kiro_crew.security import redact_credentials, redact_exfiltration_urls

        message, _ = redact_exfiltration_urls(message)
        message, _ = redact_credentials(message)
    message = _headless(request, body, message)  # owner headless opener; defangs typed copies
    agent = body.get("agent", "")
    slot_name = body.get("slot")
    color_theme = body.get("color_theme", "")
    user_meta = body.get("meta")  # knowledge/files/pastes metadata from frontend
    if not isinstance(user_meta, dict):
        user_meta = None
    else:
        # The row's decision receipt is SERVER-minted and must never be one a
        # caller can write. `meta` rides verbatim onto the persisted user row
        # (`_redact_meta` redacts string values; it is not an allowlist) and onto
        # the queue entry, and the transcript renders `meta.decisions_strip` as a
        # Jev decision with a verdict control whose POST names the turn id in it.
        # So an app token or any other caller could otherwise stamp a decision
        # nobody made and file feedback against it. Dropped HERE, where the field
        # enters, so every downstream user of `user_meta` -- the dispatch row, the
        # busy-slot queue entry, the sub-agent hold -- is covered by one gate
        # rather than each remembering.
        # The message author is the server's to name (see the stamp below).
        from kiro_crew.shared_crew.contracts import MESSAGE_AUTHOR_META_KEY

        user_meta = {
            k: v
            for k, v in user_meta.items()
            if k not in RESERVED_ROW_META_KEYS and k != MESSAGE_AUTHOR_META_KEY
        }
        user_meta = sent_meta(request, user_meta)
        # The whole-message quote is bounded HERE, once, for every path below:
        # the immediate row persists `user_meta` verbatim, so a bound applied
        # only where the queue paths read it would leave that row unbounded.
        # A record the bound refuses is dropped whole; the text beside it still
        # carries the blockquote.
        if "quote" in user_meta:
            # Bounded once here; redacted here too when the sender is not the
            # session's own human (an app token), so every later read of
            # `user_meta` -- immediate row, queue entry, hold entry, frames --
            # carries the same form its text gets.
            bounded_quote = quote_meta(user_meta, user_origin=_person_send)
            user_meta.pop("quote")
            user_meta.update(bounded_quote)
        if not user_meta:
            user_meta = None
    # A short display label for the transcript row; the row's content and the
    # turn's input stay the full message. Same validator as a monitor loop's
    # banner, so the cap and the credential redaction are shared.
    from kiro_crew.autonudge_authz import normalize_banner

    banner, banner_err = normalize_banner(body.get("banner"), absent_ok=True)
    if banner_err is not None:
        return web.json_response({"error": banner_err, "code": "invalid_banner"}, status=400)
    if (hold_err := draft_hold.field_error(body)) is not None:  # before any slot is made
        return hold_err
    if banner:
        user_meta = {**(user_meta or {}), CHAT_BANNER_META_KEY: banner}
    theme_consent = body.get("theme_consent") is True
    # Content-bound persona consent: the sha256 hex the user
    # granted in the consent modal. Injection is gated on this matching the
    # persona text read from disk server-side; the legacy boolean above is
    # still parsed (backward-compatible bodies + logging) but does not grant
    # injection by itself. Normalize + full-match to 64 lowercase hex here so a
    # malformed value (non-ASCII "é", wrong length, non-str) becomes None
    # (absent) rather than reaching hmac.compare_digest and crashing the turn
    # with a TypeError.
    theme_consent_sha = normalize_theme_consent_sha(body.get("theme_consent_sha"))
    if not isinstance(color_theme, str) or not (
        color_theme == "" or color_theme.startswith("custom-")
    ):
        color_theme = ""
    if not isinstance(slot_name, str) and slot_name is not None:
        slot_name = None  # coerce non-string slot to auto-generate
    # A card claim is judged on its caller before anything below names, loads or
    # reads the thread, so a refused caller learns nothing about that thread's state.
    card_origin = card_send.claims_card_origin(body)
    if card_origin and (card_caller_refused := card_send.card_caller_refusal(request)):
        return card_caller_refused
    if slot_name:
        slot_name = await chat_names.usable(state, slot_name, request.get("app", ""))
        if not slot_name:
            return chat_names.refuse("chat_send", request.get("app", ""))
    _requested_key = _normalize_slot_key(slot_name) if slot_name else ""
    # Judged on the key the send lands in, the fold ``chat_names.usable`` made.
    _admitted_slot = None
    if _sandboxed_sender and _requested_key:
        if refused := await _sandboxed.chat_target_refusal(
            request, _requested_key, _sandboxed_sender
        ):
            return refused
        _admitted_slot = request.get(_sandboxed.OBSERVED_KEY)
    # Which of the owner's tabs is talking in this slot, so a live guide
    # observation asks that tab and no other (``guide_observe``), and which
    # language that tab's dashboard shows (``X-UI-Lang``), so ``find_ui`` quotes
    # labels as that screen spells them. Only the owner's own send, only the
    # tab id and a shipped-catalog tag, only in memory.
    _guide_tab = request.headers.get("X-Guide-Tab")
    _ui_lang = request.headers.get("X-UI-Lang")
    # Whether the OWNER typed this send, not merely a person: ``_person_send``
    # is true of every dashboard token, including one minted for a channel user
    # (``/kirocrew dashboard``), and false for an agent-origin send. The turn
    # this send opens, steers or queues inherits it as ``_directive_owner_origin``
    # (on its ``_run_chat`` call or its queue entry) -- the one mark a crew-scoped
    # session read accepts. Decided once, here, so the three delivery paths below cannot
    # disagree about it. The turn's mark is the machine owner's: a teammate passes the gate.
    from kiro_crew.dashboard.handlers import source_providers as _sp

    _owner_sent = _person_send and _sp.is_owner_dashboard_request(request)
    _host_owner_sent = _person_send and _sp.is_host_owner_dashboard_request(request)
    if _requested_key and (_guide_tab or _ui_lang) and _owner_sent:
        from kiro_crew.dashboard.guide_observe import note_chat_sender

        note_chat_sender(state, _requested_key, _guide_tab, _ui_lang)
    # Ownership BEFORE get_or_create_slot below, whose memory-mode and
    # under-construction 409s would otherwise answer an app about a session it
    # may not see. Member, cron and workflow keys are refused here too. The
    # post-create check further down stays authoritative.
    acquisition_judged: Any = None
    request_app = request.get("app", "")
    if request_app and slot_name:
        denied, acquisition_judged = await _app_slot_acquisition_denial(
            request,
            state,
            request_app,
            slot_name,
            "chat_send",
            session_grant_route=True,
        )
        if denied is not None:
            return denied
    if _requested_key and (_refused := await _loading_refusal(request, state, _requested_key)):
        return _refused
    # A tab restored as a sidebar row loads its window here, with the transcript
    # read off the loop, before anything below reads its rows. The live slot is
    # read again after the await, so a close or a replacement during the load is
    # what the rest of this handler sees.
    if _requested_key and (_pending := state._slots.get(_requested_key)) is not None:
        await load_window_off_loop(_pending)
    existing = state._slots.get(_requested_key) if _requested_key else None
    # A dashboard card's reply (see card_send): decided BEFORE the slot is created,
    # so a refused one leaves no trace, and then reduced to the text and the
    # thread. Whatever else the body carries (agent, theme, steer, meta, files) is
    # dropped: a card is words from a page, nothing more.
    if card_origin:
        card_refusal = await card_send.card_send_refusal(request, state, existing, message)
        if card_refusal is not None:
            return card_refusal
        body = {"message": message, "slot": slot_name, "origin": card_send.CARD_ORIGIN}
        agent = ""
        color_theme = ""
        theme_consent = False
        theme_consent_sha = None
        # Only the client's correlation id survives. With it the user row is echoed
        # to the tab over the socket, which is the one place a card's row appears,
        # because a card has no optimistic bubble of its own.
        _card_sid = normalize_send_id(user_meta.get("sendId")) if user_meta else None
        user_meta = {"sendId": _card_sid} if _card_sid else None
    # An app's send keeps to its own transcripts and its own agents.
    if await _app_send_refused(state, request_app, agent, existing, _requested_key):
        return slot_not_found()
    if (
        existing is not None
        and existing.mode == members_mod.DM_SLOT_MODE
        and not members_mod.is_dispatchable_member_name(existing.agent)
    ):
        sel().log_api_access(
            caller=request.remote or "",
            operation="chat_send",
            outcome="denied",
            source="member_pin",
            resources=f"slot={existing.key}",
            error="stored member pin is not dispatchable",
        )
        return web.json_response(
            {
                "error": "this thread's crew name cannot be dispatched",
                "code": "member_pin_mismatch",
            },
            status=409,
        )
    member_pin_match = members_mod.member_pin_matches(
        getattr(existing, "mode", None), getattr(existing, "agent", None), agent
    )
    if not isinstance(agent, str) or not (
        agent == ""
        or is_registered_agent_name(agent)
        or member_pin_match
        # A free-form display name is admitted only as the configured member it
        # names (config read off-loop, on this miss path alone); a non-member
        # string that fails the grammar is not a template and stays refused.
        or await asyncio.to_thread(members_mod.is_configured_dispatchable_member, agent)
    ):
        _emit_agent_assignment(str(slot_name or ""), str(agent), outcome="denied_invalid")
        return web.json_response({"error": "invalid agent name"}, status=400)

    # Honor memory_mode from the body when auto-creating a slot (e.g. AgentRock
    # skill dispatch defaults to "temporary"). Only validated values are passed
    # through; anything else is dropped so get_or_create_slot uses its default.
    # If the slot already exists, get_or_create_slot raises on a memory_mode
    # mismatch, matching POST /api/chat/slots semantics.
    requested_memory_mode = body.get("memory_mode")
    if requested_memory_mode not in ("persistent", "incognito", "temporary"):
        requested_memory_mode = None

    # Honor mode from the body when auto-creating a slot, mirroring memory_mode
    # above: an app whose worker slot lives only in gateway memory repeats mode
    # on send(), so a slot recreated here after a gateway restart keeps its
    # non-"" surface and stays out of the chat sidebar's surface allowlist.
    # Only a mode POST /api/chat/slots would accept from this same request passes:
    # a creation-allowlisted one, or the creating app's own id while that app may
    # hide its chats (the create route's own check). Anything else is dropped so
    # get_or_create_slot uses its default. Unlike memory_mode there is no
    # mismatch error: get_or_create_slot ignores mode for an already-existing
    # slot, so the app check is asked only when this send would create one.
    raw_mode = body.get("mode")
    requested_mode = raw_mode if isinstance(raw_mode, str) else ""
    if requested_mode not in _CREATABLE_MODES:
        creates = not _requested_key or _requested_key not in state._slots
        if not (creates and await _app_hides_own_mode(request, body, requested_mode)):
            requested_mode = ""

    # member-* keys are RESERVED for member DM threads, which are born only
    # through POST /api/members/{slug}/thread. Auto-creating one here (e.g. a
    # send racing a gateway restart that dropped the live slot, or an app
    # token naming the key) would mint an ordinary unpinned slot on the
    # member key — every pin guard is conditioned on mode=="member", so the
    # squatter bypasses all of them AND 409s the real thread opener forever.
    # Refused, not dropped: the caller must re-open through the member route.
    if _requested_key:
        if _requested_key.casefold().startswith(members_mod.DM_SLOT_KEY_PREFIX):
            if _requested_key not in state._slots:
                return web.json_response(
                    {
                        "error": "member thread slots are created only via the member thread endpoint",
                        "code": "member_slot_reserved",
                    },
                    status=409,
                )

    # `relay=1` was the retired turn relay: an older owner gateway asking this
    # peer to run a turn in one of its slots. Refused whole, before slot
    # creation, so such a send can never auto-create a blank session here.
    if request.query.get("relay") == "1":
        return web.json_response(
            {"error": "the remote turn relay is retired", "code": "remote_relay_retired"},
            status=410,
        )
    if cron_creator:
        refusal, _, _ = await cron_creator_admission(request, state, slot_name, cron_creator)
        if refusal is not None:
            return refusal

    if request_app and _requested_key:
        denied = await _app_slot_acquisition_recheck(
            state,
            request_app,
            _requested_key,
            acquisition_judged,
            "chat_send",
            session_grant_route=True,
        )
        if denied is not None:
            return denied
    # A Crew API send reaches the listed chat it named or none: the chat can close or be
    # replaced during the awaits above. No await sits between this and the slot read below.
    if named_chat_gone(request):
        return slot_not_found()
    created_in_send = slot_name is None or _normalize_slot_key(slot_name) not in state._slots
    if created_in_send and slot_name and slot_name.reuse_only:  # its chat closed meanwhile
        return chat_names.refuse("chat_send", request_app)
    if created_in_send and not message:
        # Refused before the mint, so an empty send leaves no new chat behind.
        return message_required_error()
    # Text, or the gate refuses it. A chat that closed waits for nothing, and an answer to
    # it opens no new one.
    _answers: Any = body.get("answers")
    if created_in_send and (_wait_over := _wait_over_refusal(None, _answers)) is not None:
        return _wait_over
    # A History delete in flight on this key (a row delete, an untouched session's
    # discard) unlinks the transcript a slot minted now would write; refuse
    # retryably, as resume does.
    log = state.conversation_log
    if created_in_send and _requested_key and log is not None:
        if log.delete_in_flight(_history_key_for(_requested_key)):
            return web.json_response(
                {"error": "this session is being deleted; try again", "code": "delete_in_flight"},
                status=409,
            )
    if _sandboxed_sender and _requested_key:
        # Synchronously before the mint: a slot opened or replaced under this key
        # during the awaits above is not the one judged.
        if changed := _sandboxed.chat_target_changed(
            request, state, _requested_key, _sandboxed_sender, _admitted_slot
        ):
            return changed
    try:
        slot = state.get_or_create_slot(
            slot_name,
            app=request.get("app", ""),
            origin=request_slot_origin(request.get("app", ""), cron_creator=cron_creator),
            mode=requested_mode,
            memory_mode=requested_memory_mode,
            # Human request-layer path: a person sending a chat message. The
            # origin conjunct in state_parts/slot_directory.py still excludes app-token callers. A
            # slot an attested cron opens is not a person's and is not counted.
            count_user_session=_person_send,
        )
    except ValueError as exc:
        sel().log_api_access(
            caller=request.get("app", ""),
            operation="chat_send",
            outcome="denied",
            source="memory_mode_mismatch",
            resources=f"slot={slot_name}",
            error=str(exc),
        )
        if request_app:
            return _app_acquisition_conflict(
                state, request_app, _requested_key, acquisition_judged, exc
            )
        return web.json_response({"error": str(exc)}, status=409)
    if cron_creator and created_in_send:
        # Attribute the slot to the cron that opened it, inside the synchronous
        # window after the mint, as session_control.create_session does for an
        # agent cron's child. Never re-stamped on an existing slot a cron names.
        slot._created_by = cron_creator_stamp(state, cron_creator)
    elif _sandboxed_sender and created_in_send:
        # A sandboxed agent's new chat is one it opened, so its next send reaches it;
        # its session is pinned now, before any await, for the delivery rechecks.
        if _bound := _sandboxed.minted_channel_refusal(request, slot, _sandboxed_sender):
            return _bound
        slot._created_by = _sandboxed.creator_key(state, _sandboxed_sender)
        _sandboxed.note_opened(state, slot, _sandboxed_sender)
        request[_sandboxed.ADMITTED_KEY] = effective_session_key(slot)

    # App ownership (App Kit §5.2): deny-by-default for app tokens, which keep their own slots; the
    # sessionApproval grant (verdict already read) sends one turn, a response option click too, into
    # a user-owned slot, never another app's. A chat a resumed create still owns takes no send.
    from kiro_crew.dashboard import app_chat_launch_resume

    denied = await deny_app_session_control(request, request_app, slot, slot.key, "chat_send")
    denied = denied if denied is not None else app_chat_launch_resume.send_refusal(state, slot)
    if denied is not None:
        return denied
    # The dashboard user and the slot's owning app may change the slot's settings
    # through this route; the sessionApproval grant reaches a user's session to
    # send a turn and nothing else.
    may_configure = not request_app or bool(getattr(slot, "_app", ""))
    # A sandboxed agent's send another session admitted as a peer (session_send's
    # rule): words only, no settings, no steer, and a stream of its own turn.
    peer_send = request.get(_sandboxed.PEER_SEND_KEY) is not None
    if peer_send:
        if _send_binds_agent(agent, slot) or _send_writes_persona(body):
            await _sandboxed.audit(
                request, _sandboxed_sender, "a peer send may not change settings"
            )
            return web.json_response(
                {"error": "a peer send carries words only", "code": "peer_send_settings"},
                status=403,
            )
        if await _send_harness_command(message, state, slot):
            await _sandboxed.audit(request, _sandboxed_sender, "a peer send may not run a command")
            return web.json_response(
                {"error": "a peer send carries words only", "code": "peer_send_settings"},
                status=403,
            )
        if body.get("answers") is not None:
            # Answering a question is the chat's own person's or agent's to do.
            await _sandboxed.audit(request, _sandboxed_sender, "a peer send may not answer")
            return web.json_response(
                {"error": "a peer send carries words only", "code": "peer_send_settings"},
                status=403,
            )
        # The gateway mints the row id for a turn sent onto another's session.
        if user_meta is not None and "mid" in user_meta:
            user_meta = {k: v for k, v in user_meta.items() if k != "mid"} or None
    steer = body.get("steer") if may_configure and not peer_send else None
    # Send now, after losing a send race, is a new submission that waits its turn
    # like any send: it never steers a running turn.
    if body.get("send_now") is True:
        steer = None
    if not may_configure:
        # The dedicated agent route refuses an app on a slot it does not own, and
        # persona consent is the user's own grant from the consent modal. Refused
        # rather than dropped, like the agent mismatch below: running the turn on
        # an agent other than the one named would be a silent substitution. A
        # harness slash command is refused here, above the busy branch, so a
        # queued copy cannot run it later.
        command = await _send_harness_command(message, state, slot)
        # The slot may have closed, or a cron or channel binder may have
        # re-linked it, during the permission and config reads; the grant
        # reaches only a local user session, a member thread among them only
        # with the scope this request's grant read recorded.
        if (
            state._slots.get(slot.key) is not slot
            or slot.is_closing
            or not app_slot_is_local_user_session(slot, member_threads=member_thread_grant(request))
        ):
            audit_app_slot_denial(
                request_app,
                "chat_send",
                slot.key,
                "slot closed or re-linked during the permission read",
            )
            return slot_not_found()
        # No await sits between this check and a slot write for a slot this
        # grant reaches: the agent and persona writes are refused for the app
        # right here, the member awaits below only refuse or fall through and
        # are followed by a fresh judgement, and the mismatch branch's awaits
        # run only on a slot that already has an agent. The persona condition
        # reads only the request body.
        if command:
            return _deny_app_session_settings(request_app, slot.key, f"command={command[:64]}")
        if _send_binds_agent(agent, slot):
            return _deny_app_session_settings(request_app, slot.key, f"agent={agent}")
        if _send_writes_persona(body):
            return _deny_app_session_settings(request_app, slot.key, "field=color_theme")
        sel().log_api_access(
            caller=request_app,
            operation="chat_send",
            outcome="allowed",
            source="app_isolation",
            resources=(
                "permissions.sessionApproval"
                + ("+memberThreads" if slot.mode == members_mod.DM_SLOT_MODE else "")
                + f"|slot={slot.key}"
            ),
        )
        # The gateway mints the row id for a turn sent onto another's session.
        if user_meta is not None and "mid" in user_meta:
            user_meta = {k: v for k, v in user_meta.items() if k != "mid"} or None
    # The member-pin refusal sits AFTER the app-ownership 404s (a 409 here
    # for an app would be an existence oracle for slots it may not see) and
    # BEFORE the _human_seen attendance mark, so a denied request leaves the
    # slot exactly as it found it.
    if slot.mode == "member" and agent and agent != slot.agent:
        # Member DM threads are pinned to their crew. The generic mismatch
        # branch below would also refuse this, but the pin deserves its own
        # machine-readable refusal — and it must hold even for a member slot
        # whose agent is somehow empty (the elif below would otherwise adopt
        # the request's agent onto the pinned thread).
        _emit_agent_assignment(slot.key, agent, outcome="denied_member_pin")
        return web.json_response(
            {"error": "member thread agent is pinned", "code": "member_thread_agent_pinned"},
            status=409,
        )
    if slot.mode == "member":
        _member_cfg = await asyncio.to_thread(KiroCrewConfig.load)
        if slot.agent not in _member_cfg.agents:
            sel().log_api_access(
                caller=request.remote or "",
                operation="chat_send",
                outcome="denied",
                source="member_pin",
                resources=f"slot={slot.key}",
                error=f"registry no longer names {slot.agent}",
            )
            return web.json_response(
                {
                    "error": "this thread's crew no longer exists",
                    "code": "member_pin_mismatch",
                },
                status=409,
            )
        if slot.key.startswith(members_mod.DM_SLOT_KEY_PREFIX):
            _send_binding = await asyncio.to_thread(members_mod.read_dm_binding_for_slot, slot.key)
            if _send_binding is None or _send_binding.get("member", "") != slot.agent:
                sel().log_api_access(
                    caller=request.remote or "",
                    operation="chat_send",
                    outcome="denied",
                    source="member_pin",
                    resources=f"slot={slot.key}",
                    error="member binding missing or mismatched",
                )
                return web.json_response(
                    {
                        "error": "this thread's binding is missing or no longer matches",
                        "code": "member_binding_missing",
                    },
                    status=409,
                )
        if not may_configure:
            # The member reads above await after the app's last liveness check,
            # so the owner may have closed or replaced the thread, or revoked
            # the grant, while they ran. Judge again on a fresh grant read
            # (which also checks the slot is still the one under its key), then
            # the closing state, with no await between that and the code below.
            denied = await deny_app_session_control(
                request, request_app, slot, slot.key, "chat_send", fresh=True
            )
            if denied is not None:
                return denied
            if state._slots.get(slot.key) is not slot or slot.is_closing:
                audit_app_slot_denial(
                    request_app,
                    "chat_send",
                    slot.key,
                    "slot closed or re-linked during the member reads",
                )
                return slot_not_found()
    # A card send is not a person typing (the words are a page's), so it never
    # proves human attendance either.
    if _person_send and not card_origin:
        # A dashboard user (no app token) typed into this slot, so a human
        # demonstrably has it open. That restores the full 2h approval
        # window even on an app-owned tab — the deny-fast window is for slots
        # nobody is watching. Only a caller with an EMPTY request_app reaches
        # here, so an app cannot forge attendance for its own worker, and an
        # agent-origin send proves no attendance either.
        slot._human_seen = True
    if (_draft_held := draft_hold.hold_answer(state, slot.key, body, _person_send)) is not None:
        return _draft_held  # waits on a person's draft; before any agent is bound

    if slot.agent not in (None, ""):
        # Slot already has an agent — only reject explicit mismatches (non-empty different agent).
        # Empty agent in request means "use existing" (e.g. follow-up messages from frontend).
        # A tab this send minted holds an agent only by joining a live conversation, whose
        # agent it keeps: the request's agent neither switches it nor is refused.
        if agent and slot.agent != agent and not created_in_send:
            # Different NAMES can still be the same BINDING: slots record the
            # resolved default ALIAS at creation, while a client may send the
            # underlying kiro agent name (the E2E smoke tests do exactly this).
            # 409 only when the two names resolve to different dispatch targets.
            # Identity is EVERY dispatch-relevant binding field — kiro agent,
            # workspace, memory store, and model — because aliases configure
            # memory stores and model pins independently of workspace, and a
            # request landing in another alias's memory store is the exact
            # cross-scoping this guard exists to prevent. An unknown requested
            # name (requested_resolved=False) still 409s — the resolver would
            # silently fall back to the default, which is the same lie.
            # Resolution failure falls back to the strict name comparison
            # (fail closed), reported as its own outcome so a config-load
            # blip is not triaged as an agent-naming problem.
            same_binding = False
            resolution_failed = False
            compared_binding = (
                slot.agent,
                slot.project,
                slot.memory_store,
                effective_session_key(slot),
                slot.workspace,
                slot._app,
                slot.agent_kind,
            )
            try:
                # Config load is file IO (stat + read + jsonschema validate on a
                # cache miss), so it rides a thread like the member-slot load
                # above — never the event loop.
                _cfg = await asyncio.to_thread(KiroCrewConfig.load)
                # Resolve within the slot's PROJECT scope, exactly as dispatch
                # does (see the agent-switch path below): a project-scoped agent
                # exists only inside slot.project, so resolving without it would
                # fall back to default bindings and falsely equate a
                # project-agent slot with a request naming the default alias.
                # Keep both lookups on one captured selection and off-loop:
                # private store validation reads ownership files even on cache hits.
                await warm_project_agent_names(
                    compared_binding[1] or None, operation="api_chat", source="dashboard"
                )

                def _compare_bindings():
                    return (
                        resolve_session_agent_bindings(
                            resolve_agent_bindings,
                            _cfg,
                            compared_binding[3],
                            compared_binding[0],
                            compared_binding[1] or None,
                            agent_kind=compared_binding[6],
                        ),
                        resolve_agent_bindings(_cfg, agent, compared_binding[1] or None),
                    )

                _stored, _requested = await asyncio.to_thread(_compare_bindings)
                # Identity itself lives on ResolvedBindings, next to the field
                # set, so a new dispatch-relevant field cannot silently widen
                # this bypass. requested_resolved stays a separate caller-side
                # check: an unknown name would resolve to the default and MATCH
                # a default-bound slot, which is the lie this guard prevents.
                same_binding = _requested.requested_resolved and _stored.same_dispatch_binding(
                    _requested
                )
            except Exception:
                resolution_failed = True
                logger.warning(
                    "agent-conflict binding resolution failed; using strict name comparison",
                    exc_info=True,
                )
            if state._slots.get(slot.key) is not slot or compared_binding != (
                slot.agent,
                slot.project,
                slot.memory_store,
                effective_session_key(slot),
                slot.workspace,
                slot._app,
                slot.agent_kind,
            ):
                return web.json_response(
                    {"error": "slot changed during agent resolution", "code": "session_rebound"},
                    status=409,
                )
            if not same_binding:
                _emit_agent_assignment(
                    slot.key,
                    agent or "",
                    outcome=(
                        "denied_resolution_failed" if resolution_failed else "denied_mismatch"
                    ),
                )
                return web.json_response({"error": "slot agent mismatch"}, status=409)
            # The one outcome of this guard that overrides a 409 boundary must be
            # auditable alongside the denials and adoptions it sits between.
            _emit_agent_assignment(slot.key, agent, outcome="allowed_same_binding")
            logger.debug(
                "agent names differ but resolve to the same binding: slot=%s stored=%s requested=%s",
                slot.key,
                slot.agent,
                agent,
            )
        else:
            logger.debug("agent match for slot=%s agent=%s", slot.key, agent)
    elif message and _send_binds_agent(agent, slot):
        # Slot has no agent — set it if not running; an empty send binds nothing.
        if slot.running:
            _emit_agent_assignment(slot.key, agent, outcome="denied_running")
            return web.json_response(
                {"error": "cannot set agent on running slot"},
                status=409,
            )
        # A slot linked to a pinned Slack channel's thread adopts only that
        # channel's agent, the same rule the switch route holds.
        pinned = _channel_pin_refusal(slot, agent, getattr(slot, "agent_kind", "") or "")
        if pinned is not None:
            return pinned
        if _changed := _sandboxed.peer_send_recheck(request, state, slot, _sandboxed_sender):
            return _changed
        slot.agent = agent
        _emit_agent_assignment(slot.key, agent)
    else:
        # No agent on slot, no agent in request — nothing to enforce.
        pass

    if not message:
        # One guard, above every dispatch branch. An empty wire text reaches
        # here only from programmatic callers (app tokens, curl, integrations)
        # — the dashboard composer always inlines staged files into the
        # message text. Such a send may still carry attachments in `meta`:
        # nothing downstream queues or broadcasts it, so any success receipt
        # would report work that was silently dropped. Refusing here keeps
        # every branch below (steer/queue, crew, subagent-hold, new turn)
        # unable to bypass the check. A guard placed below the busy branch is
        # bypassable, and that is exactly how a false `queued: true` receipt
        # happens. `message_required` is the backend-owned code already used
        # for this refusal (handlers/messaging.py).
        return message_required_error()

    # The person typing into a Crew Mode worker steers it: the same length limit as
    # the side panel's steer route, refused before anything is queued or shown, and
    # the steer recorded on the worker's item once the send is accepted.
    _crew_root = _person_crew_worker_root(request, state, slot, request_app)
    if _crew_root:
        from kiro_crew.dashboard.session_control_parts.session_messaging import (
            MAX_SEND_MESSAGE_CHARS,
        )

        if len(message) > MAX_SEND_MESSAGE_CHARS:
            return web.json_response(
                {
                    "error": f"message exceeds {MAX_SEND_MESSAGE_CHARS} characters",
                    "code": "message_too_long",
                },
                status=400,
            )
        if _crew_root not in state._slots:
            # The worker's conductor is closed: the same admission the side
            # panel's steer route makes (a live root), checked before anything is
            # queued or delivered, so no worker turn starts behind the "reopen
            # it" notice. The person reopens the conductor to keep working.
            return web.json_response(
                {
                    "error": "this Bot's conductor is closed; reopen it to keep working",
                    "code": "crew_root_closed",
                    "root": _crew_root,
                },
                status=409,
            )
        request[_CREW_PERSON_STEER] = (_crew_root, slot.key, message)

    # The typing lease (Shared Crew): while another collaborator is typing in
    # this session, a send from anyone else is refused with the typist named,
    # and the sender keeps the draft. Steering a running turn is never refused.
    _locked = _composer_locked_answer(request, state, slot, steer)
    if _locked is not None:
        return _locked

    # First submit wins (Shared Crew): settle this send against the session's
    # send revision before any branch can queue, steer or start it. A loser is
    # refused here with the winner named (none past the settle wait), and its
    # tab keeps the draft.
    from kiro_crew.shared_crew import send_race as _send_race

    _race_answer = await _settle_send_race(request, state, slot, body, message)
    if _race_answer is not None:
        return _race_answer

    if (_wait_over := _wait_over_refusal(slot, _answers)) is not None:
        return _wait_over

    if _send_writes_persona(body):
        # A sandboxed sender's own chat is judged again first: a slot rebound in
        # place during the awaits above is not the chat whose settings it may set.
        if _changed := _sandboxed.peer_send_recheck(request, state, slot, _sandboxed_sender):
            return _changed
        slot.color_theme = color_theme
        slot.theme_consent = theme_consent
        slot.theme_consent_sha = theme_consent_sha

    # A card's reply is redacted like any non-human text and gains its
    # ``[Dashboard card]`` tag before it is stored or run (see card_send).
    if card_origin:
        message = card_send.card_turn_text(message)

    from kiro_crew import crew_pause
    from kiro_crew.dashboard import responsive_chat

    # Conductor mode "Pause all" holds this session: a send is queued, not started,
    # and waits for Resume all (or the session's own Continue).
    _crew_paused = crew_pause.holds_slot(slot)
    _responsive_eligible = False
    # The responsive path records its send as the person's own
    # (`directive_user_origin=True`), so only a person's send may take it.
    if _person_send and not _crew_paused and (body.get("responsive") is True or steer):
        _responsive_eligible = responsive_chat.eligible(
            request,
            slot,
            _member_cfg if slot.mode == members_mod.DM_SLOT_MODE else None,
            (
                _send_binding
                if slot.key.startswith(members_mod.DM_SLOT_KEY_PREFIX)
                and slot.mode == members_mod.DM_SLOT_MODE
                else None
            ),
        )
        if _responsive_eligible and (not steer or not slot.turn_running):
            return _committed_if_accepted(
                request,
                await responsive_chat.accept(
                    request,
                    slot,
                    message,
                    user_meta,
                    text_injected=_text_injected,
                    answers=_answers,
                ),
                user_meta,
                answered=(state, slot, _answers),
            )

    # Shared Crew: a retry under a key already accepted answers its recorded work
    # and writes nothing (no row, no queue entry, no turn), whichever way the
    # first send went, so a retry can never run a prompt twice.
    from kiro_crew.dashboard.chat_runner import _drain_parked_queues
    from kiro_crew.shared_crew import admission_entry as _sc_entry

    _replay = await _sc_entry.chat_replay(
        request, session_key=effective_session_key(slot), slot_key=slot.key, message=message
    )
    if _replay is not None:
        return _sc_entry.chat_replay_response(_replay, slot_key=slot.key)

    # The session's own human typing into the dashboard, recognised by the
    # POSITIVE dashboard-user mark token_auth sets only for a validated
    # dashboard token with no app claim. A loopback internal-secret caller (an
    # MCP tool, a cron script) never carries it, nor does an app, and a hub
    # conductor's agent-origin send is not the person either. Only such a
    # send skips the sub-agent hold below; every other sender keeps waiting for
    # the wave, including a future caller nobody taught this rule.
    _from_composer = (
        request.get("is_dashboard_user") is True and not _agent_origin and not cron_creator
    )

    # Asked again after the replay await: a Pause all may have landed during it.
    _crew_paused = _crew_paused or crew_pause.holds_slot(slot)
    if card_origin and (slot.turn_running or slot._turn_admission_reserved or _crew_paused):
        # Idle when the gate looked; a turn started since, or a Pause all landed. A
        # card never queues or steers, so it is refused rather than parked behind the
        # new turn or the pause -- a queued card would drain later as an unmarked,
        # trusted owner turn, losing every card-send restriction.
        return card_send.busy_refusal(request, slot)
    if card_origin:
        # The awaits since the gate can span a typed turn that ended in a question.
        # The row appended below would retire it as if the card answered it.
        _late_refusal = card_send.pending_decision_refusal(request, state, slot)
        if _late_refusal is not None:
            return _late_refusal
    # Asked again after the replay await, and once more after each admission below.
    if (_wait_over := _wait_over_refusal(slot, _answers)) is not None:
        return _wait_over
    if slot.turn_running or slot._turn_admission_reserved or _crew_paused:
        # Mid-turn steer: inject into the RUNNING turn instead of queueing for
        # the next turn. Gated on an explicit `steer` flag + a live, steer-capable
        # inner AcpClient that _run_chat published on the slot. App-authenticated
        # sends cannot steer because doing so would inherit the live turn's human
        # provenance; they fall through to the fail-closed queue below.
        # Fire-and-forget —
        # the inline steer card materializes when kiro-cli echoes steering_consumed
        # (EVENT_STEER_CONSUMED). If steer is requested but unavailable (no live
        # client / unsupported backend / RPC error), fall through to the queue
        # path so the user's text is NEVER silently dropped.
        #
        # `steer: "auto"` is the composer's third mode: the sender asked Jev which
        # of the two shipped paths this message takes. Decided HERE, above both
        # branches, because the answer chooses between them -- and only here, where
        # a turn IS running (this branch's own condition) and the send is the
        # session's own human, are the point's preconditions already established.
        #
        # Resolved before the steer `if` rather than inside it, so the steer block
        # below keeps its exact shape: the only thing `auto` changes about it is one
        # more conjunct on its condition and the receipt it stamps.
        _auto_strip: dict | None = None
        _auto_queues = False
        if steer_is_auto(steer) and _person_send and not _responsive_eligible:
            # The turn the question is ABOUT, captured before the await. The
            # decision is a provider round-trip, so the turn it describes can end
            # while it is in flight -- and an answer about a turn that is gone is
            # not an answer about this send: "interrupt what it is doing" names
            # work that finished, and a successor turn is a different subject.
            # On a change the send takes the manual steer path (this branch's own
            # default) and carries NO receipt, because the decision that was made
            # is not about the turn the message now reaches. The row is still in
            # the log, where it belongs -- the receipt is what would misattribute
            # it.
            _turn_before = slot.task
            _auto_queues, _auto_strip = await decided_message_handling(slot, message)
            if slot.task is not _turn_before:
                _auto_queues = False
                _auto_strip = None
            # Another answer may have taken the card while the decision was made.
            if (_wait_over := _wait_over_refusal(slot, _answers)) is not None:
                return _wait_over
        # Only a person's send steers. A steer narrows the slot's
        # `_turn_user_sent` but not the running turn's own `_directive_user_origin`,
        # which its directives read, so an app's or an agent-origin send queues
        # as a turn of its own instead.
        # A turn still waiting for fair admission has not started: steering it would
        # deliver this text outside admission, so the send queues instead.
        from kiro_crew.shared_crew.admission_entry import admission_pending

        _admission_pending = admission_pending(slot.key)
        if (
            steer
            and _person_send
            and not _auto_queues
            and not _admission_pending
            and not (_crew_paused and not slot.turn_running)
        ):
            # Client-minted send correlation id (the same `meta.sendId`
            # convention the plain send path persists): thread it through the
            # steer so the persisted row and the steer_push echo can be matched
            # back to the optimistic bubble by id rather than by text.
            # Raw client input — the sink (`normalize_send_id` at the top of
            # `steer_into_running_turn`) type-checks and length-bounds it,
            # treating anything unusable as absent (the old-client shape).
            # circular import: session_control imports this package's modules at module level.
            from kiro_crew.dashboard.session_control import containment_meta as _containment_meta

            _responsive_steer_kwargs: dict[str, Any] = (
                {"responsive": True} if _responsive_eligible else {}
            )
            _crew_held = request.get(_CREW_PERSON_STEER)
            # Held from before the write: the turn can read it before the RPC returns.
            _crew_owns_hold = False
            if _crew_held:
                _crew_owns_hold = hold_crew_steer(slot.key, message, _crew_held[0], _crew_held[1])
            from kiro_crew.shared_crew.attribution import author_meta as _steer_author_meta
            from kiro_crew.shared_crew.identity import actor_of as _steer_actor_of

            steering = steer_into_running_turn(
                state,
                slot,
                message,
                send_id=user_meta.get("sendId") if user_meta else None,
                # This branch IS the composer: the text was typed into this
                # session's own surface by its authenticated human, which is what
                # earns a requeued entry the exemption from the drain's LINKED drop.
                # Stated rather than defaulted, because the default fails closed.
                user_origin=_person_send,
                owner_origin=_host_owner_sent,
                # Captured HERE, before the RPC suspends, for the same reason the peer
                # path captures it: the requeue runs in the turn's teardown and a slot
                # read there folds a mirror linked during the suspension into the
                # entry's own admission baseline. The LINKED exemption does not cover
                # that -- a new outbound mirror is never exempt, because the author
                # does not control mirror links -- so the composer needs the stamp too.
                admission=_containment_meta(state, slot),
                # The receipt for an `auto` send that was decided; absent for a
                # manual steer, which is what keeps that row byte-identical.
                decision_strip=_auto_strip,
                attachments=user_meta,
                banner=banner,
                author=_steer_author_meta(_steer_actor_of(request)) if _person_send else None,
                # A steer the turn ends before taking is requeued as a turn of its
                # own, which keeps the launch's text as context.
                text_injected=_text_injected,
                **_responsive_steer_kwargs,
            )
            outcome = await steered_answer(slot, _answers, steering)
            if _crew_owns_hold and outcome not in (STEER_STEERED, STEER_REQUEUED):
                # Refused outright: drop it. A requeued steer keeps its hold, which
                # the teardown's requeue moves onto the entry (or the turn's read
                # records, or a Stop drops); the RPC can return before either ran.
                crew_steer_discarded(slot, message)
            if outcome in (STEER_STEERED, STEER_REQUEUED):
                # A person's text reached the session: end the loop's approval hold.
                responsive_chat.note_person_steer(request, slot, person=_person_send)
                retire_answered_card(state, slot, _answers)
            if outcome == STEER_STEERED:
                _send_race.commit_request(request, message_id=_send_id_of(user_meta))
                return web.json_response({"ok": True, "steered": True})
            if outcome == STEER_REQUEUED:
                # The turn's teardown moved it into the queue while the steer RPC
                # was suspended — queueing again would deliver the same text twice.
                _send_race.commit_request(request, message_id=_send_id_of(user_meta))
                return web.json_response({"ok": True, "queued": True})
            if _responsive_eligible:
                return _committed_if_accepted(
                    request,
                    await responsive_chat.accept(
                        request,
                        slot,
                        message,
                        user_meta,
                        steer_first=False,
                        text_injected=_text_injected,
                        answers=_answers,
                    ),
                    user_meta,
                    answered=(state, slot, _answers),
                )
            # steer requested but unavailable -> fall through to queue below.
        # Queue the message - return JSON immediately (no SSE needed).
        # The existing SSE reader will pick up queued messages as _run_chat
        # processes the queue in its finally block. The message is non-empty
        # here (hoisted guard above the busy branch), so `queued: true`
        # always reports a real enqueue. `queue_id` lets the sender bind its
        # pre-send composer state to THIS entry (the dashboard's cancel-queued
        # restore), which no content-based key can do: serialization is not
        # injective and other tabs can queue colliding content.
        #
        # The client's `meta.sendId` rides on the entry too (same gate as the
        # steer path above: `normalize_send_id` treats anything unusable as
        # absent). The drain unions entry meta onto the row it writes, so the
        # queued send's row ends up carrying the same id a dispatched send's row
        # gets from `slot.append(..., meta=user_meta)` below -- the only way a
        # sender can prove ITS message landed without matching by text.
        # The attachment lists (`meta.files` / `meta.dirs`) ride the same way:
        # the renderer resolves `[attached_file N]` markers against them, and a
        # drained row without them truncates a spaced path at its first space.
        # The server-derived author rides the entry to the drain, which writes
        # it on the row and charges the drained turn to that person.
        from kiro_crew.shared_crew.attribution import author_meta as _author_meta
        from kiro_crew.shared_crew.identity import actor_of as _queued_actor_of

        # Fair admission bounds the queued message like any other: the sender's
        # and the Crew's queue depth and the request size, charged to the sender.
        _queued_admission = await _sc_entry.admit_queued_send(
            request, session_key=effective_session_key(slot), slot_key=slot.key, message=message
        )
        if _queued_admission.rejected:
            return _queued_admission.refusal_response()
        if _queued_admission.replayed:
            return _sc_entry.chat_replay_response(_queued_admission, slot_key=slot.key)
        if (
            _closed := await _sc_entry.refuse_if_slot_closed(state, slot, _queued_admission)
        ) is not None:
            return _closed
        if (
            _wait_over := await late_wait_over_refusal(slot, _answers, _queued_admission)
        ) is not None:
            return _wait_over
        if _peer_changed := _sandboxed.peer_send_recheck(request, state, slot, _sandboxed_sender):
            await _sc_entry.cancel_parked(_queued_admission)
            return _peer_changed
        qid = queue_for_next_turn(
            state,
            slot,
            message,
            directive_user_origin=_person_send,
            directive_owner_origin=_host_owner_sent,
            # A queued turn reaches the runner through the DRAIN, so the dispatch
            # keyword this handler passes for an IMMEDIATE send cannot carry the
            # actor here. It rides the entry's meta instead, which is what
            # `_actor_for_queue_items` reads; unstamped, the drain falls back to
            # `user` and files an app's send as a person's. A script cron's
            # `send_to_session` is attested the same way (`cron_creator`).
            turn_actor=(
                "app"
                if request_app
                else ("cron" if cron_creator else ("crew" if _agent_origin else ""))
            ),
            send_id=normalize_send_id(user_meta.get("sendId")) if user_meta else None,
            attachments=attachment_meta(user_meta),
            quote=quote_meta(user_meta).get("quote"),
            banner=banner,
            knowledge=knowledge_meta(user_meta),
            pastes=paste_meta(user_meta, message),
            # The receipt travels whichever way the send went, including the one
            # case where the two disagree: `auto` answered steer and the steer was
            # UNAVAILABLE, so this path runs with a record saying steer. That is the
            # truth of the decision, and the row's own `steerState` is what says how
            # the delivery ended -- a receipt withheld there would lose the only
            # record that a decision was made at all.
            decision_strip=_auto_strip,
            # The composer's own human, whichever way the send went (Queue, a
            # steer that fell through, or `auto` choosing to queue): Queue means
            # after THIS turn, so the sub-agent hold releases it when the turn
            # ends instead of parking it behind background children.
            composer_send=_from_composer,
            author=_author_meta(_queued_actor_of(request)) if _person_send else None,
            queued_work=_queued_admission,
            text_injected=_text_injected,
        )
        retire_answered_card(state, slot, _answers)
        channel_prompt.stamp_queued(slot, qid, body)
        if _sender_outside:
            outside_text.note_queued(slot, qid)
        _send_race.commit_request(request, message_id=qid)
        # The admission await (a config refresh included, even when admission
        # turns out off) may have outlived the running turn's handoff: the
        # guarded drain starts the entry if the slot went idle meanwhile.
        await _drain_parked_queues(state, [slot.key])
        return web.json_response(
            {"ok": True, "queued": True, "queue_id": qid},
            headers=_sc_entry.admission_headers(_queued_admission),
        )

    # Hold a message sent while background sub-agents are still running for this
    # slot. The slot.running queue path above covers the mid-turn case; this
    # covers the idle case (spawn_run is fire-and-forget, so the main slot goes
    # idle while children run). Held, the message waits in the slot queue and the
    # drain releases it after the last sub-agent finishes (see chat_runner
    # _hold_users), so it cannot interleave with [Subagent completion event]
    # injections. Only an automated send (an app, an MCP tool, a cron script) is
    # held: the session's own human is never kept waiting on background work,
    # whatever the composer's busy-send mode -- a completion that lands during
    # their turn queues behind it as usual. An agent-origin send (a hub
    # conductor's) is not the session's human: it waits like any queued turn.
    # The steer opt-out and the composer exemption cover the SUB-AGENT hold only.
    # They are choices about waiting, not about which conversation answers, so
    # neither can waive a deferred discard: the composer on an idle slot with
    # children running is exactly the state that defers one, and answering there
    # would use the conversation the person asked to drop. `_turn_admit` consumes
    # without ``allow_discard``, so nothing later in the turn drops it either.
    _teardown_hold = bool(not slot.running and teardown_hold_active(state, slot))
    _sub_key = effective_session_key(slot)
    _children_hold = subagents_hold_user_messages(state, _sub_key)
    _held = not _from_composer and _children_hold
    # Messages parked while a child was live stay parked once it is flagged
    # stalled (nothing starts a drain then). A send behind them joins the queue
    # and drains it, so it is answered after them rather than ahead of them.
    _behind_parked = bool(
        not _children_hold
        and slot._queue
        and state.subagents is not None
        and state.subagents.running_agents_for(_sub_key)
    )
    # A queued card's open editor holds the queue: a send joins it behind the
    # held entries, steer or not, rather than being answered first.
    from kiro_crew.dashboard.chat_utils_injected_rows import signout_gate
    from kiro_crew.dashboard.queue_edit_hold import edit_hold_blocks_user_turn

    _edit_held = edit_hold_blocks_user_turn(slot)
    _so_held = signout_gate(slot, message)
    _signout_queued = _so_held and not slot.running
    # A card never queues or steers: any state that would queue this send instead of
    # running it now -- a hold, a behind-parked slot, a teardown hold (a pending
    # conversation discard deferred by a lingering child) or a queued card's edit
    # hold -- refuses it so the host falls back to the composer. A queued card entry
    # carries no cardOrigin marker, so it would drain later as a trusted owner turn
    # with the person's directive authority, losing every card-send restriction.
    if card_origin and (_held or _behind_parked or _teardown_hold or _edit_held or _so_held):
        return card_send.busy_refusal(request, slot)
    if (not (steer and not _agent_origin) and (_held or _behind_parked)) or (
        _teardown_hold or _edit_held or _signout_queued
    ):
        # circular import: session_control imports this package's modules at module level.
        from kiro_crew.dashboard.session_control import containment_meta

        # Same fair-admission bound as the busy-slot queue above.
        _held_admission = await _sc_entry.admit_queued_send(
            request, session_key=effective_session_key(slot), slot_key=slot.key, message=message
        )
        if _held_admission.rejected:
            return _held_admission.refusal_response()
        if _held_admission.replayed:
            return _sc_entry.chat_replay_response(_held_admission, slot_key=slot.key)
        if (
            _closed := await _sc_entry.refuse_if_slot_closed(state, slot, _held_admission)
        ) is not None:
            return _closed
        if (
            _wait_over := await late_wait_over_refusal(slot, _answers, _held_admission)
        ) is not None:
            return _wait_over

        # Same entry-meta contract as the busy-slot branch: the client's `sendId`
        # and attachment lists ride on the queue entry so the drained row
        # carries them.
        _hold_meta: dict = {**containment_meta(state, slot), **channel_prompt.entry_meta(body)}
        _hold_sid = normalize_send_id(user_meta.get("sendId")) if user_meta else None
        if _hold_sid:
            _hold_meta["sendId"] = _hold_sid
        _hold_attachments = attachment_meta(user_meta)
        _hold_meta.update(_hold_attachments)
        _hold_meta.update(quote_meta(user_meta))
        _hold_knowledge = knowledge_meta(user_meta)
        _hold_meta.update(_hold_knowledge)
        if _hold_pastes := paste_meta(user_meta, message):
            _hold_meta[PASTES_META_KEY] = _hold_pastes
        if banner:
            _hold_meta[CHAT_BANNER_META_KEY] = banner
        if _text_injected:
            _hold_meta[TEXT_INJECTED_META_KEY] = True
        if request_app or cron_creator or _agent_origin:
            # Same reason as the busy-slot queue above: this entry is drained
            # later, so only its meta can name the actor. One stamp for all,
            # the app winning as on the other two arms: a script cron's send is
            # `cron`, an app's is `app` whatever else the request carries.
            _hold_meta[TURN_ACTOR_META_KEY] = (
                "app" if request_app else ("cron" if cron_creator else "crew")
            )
        else:
            # The server-derived author rides the entry like the busy-slot
            # branch's: the drain writes it on the row and charges the turn.
            from kiro_crew.shared_crew.attribution import author_meta as _hold_author_meta
            from kiro_crew.shared_crew.contracts import MESSAGE_AUTHOR_META_KEY
            from kiro_crew.shared_crew.identity import actor_of as _hold_actor_of

            _hold_meta[MESSAGE_AUTHOR_META_KEY] = _hold_author_meta(_hold_actor_of(request))
        if _from_composer:
            # Every composer send carries the mark, whichever hold queued it: the
            # mark answers the sub-agent hold only. Behind parked messages, the
            # drain runs the parked message first and a stalled child that streams
            # again (or a child that turn spawns) reinstates the hold at its end; an
            # editor or deferred-discard hold ends while children may still run.
            # Either way the mark is what releases the person's send then. Those
            # two holds, and a crew pause, are enforced by the drain itself
            # (system injections only, or no drain), so the mark cannot pass them.
            from kiro_crew.dashboard.chat_utils import COMPOSER_SEND_META

            _hold_meta[COMPOSER_SEND_META] = True
        if _peer_changed := _sandboxed.peer_send_recheck(request, state, slot, _sandboxed_sender):
            await _sc_entry.cancel_parked(_held_admission)
            return _peer_changed
        qid = slot.queue_append(
            message,
            meta=_hold_meta,
            directive_user_origin=_person_send,
            directive_owner_origin=_host_owner_sent,
        )
        retire_answered_card(state, slot, _answers)
        if _sender_outside:
            outside_text.note_queued(slot, qid)
        _sc_entry.stamp_queued_work(slot, qid, _held_admission)
        _send_race.commit_request(request, message_id=qid)
        _redacted = queued_text_for_display(message, user_origin=_person_send)
        _hold_durable = warn_if_not_durable(slot.durable_source(), qid, slot.key)
        # Start the durable write here too, not only in the busy-slot branch.
        # This branch holds an IDLE slot, so no drain is coming to write the
        # prompt's transcript row and no turn-end flush is scheduled: the queue
        # is the only record of the user's words until the last sub-agent
        # finishes, which is unbounded. Waiting for the periodic flush would
        # leave a window as wide as its interval, so the accept and the write
        # start from the same place. Same single-flight and same self-limiting
        # skip as the other caller.
        start_queue_persist(state, slot)
        _hold_push: dict[str, Any] = {
            "slot": slot.key,
            "content": _redacted,
            "ts": datetime.now(timezone.utc).isoformat(),
            "queue_id": qid,
        }
        if _hold_attachments:
            # Same as the busy-slot frame: the card is a cancel's restore source.
            _hold_push["meta"] = _hold_attachments
        if _hold_sid:
            _hold_push.setdefault("meta", {})["sendId"] = _hold_sid
        if _hold_meta.get("quote"):
            _hold_push.setdefault("meta", {})["quote"] = _hold_meta["quote"]
        if banner:
            _hold_push.setdefault("meta", {})[CHAT_BANNER_META_KEY] = banner
        if not _hold_durable:
            # The card's "won't survive a restart" marker, as on the busy-slot frame.
            _hold_push.setdefault("meta", {})["durable"] = False
        if _hold_knowledge:
            _hold_push.setdefault("meta", {}).update(_hold_knowledge)
        from kiro_crew.dashboard.chat_delivery import queue_author_meta

        if _hold_author := queue_author_meta(_hold_meta):
            _hold_push.setdefault("meta", {}).update(_hold_author)
        from kiro_crew.dashboard import responsive_chat as _rc

        _rc.mark_written_on_push(slot, qid, _hold_push)
        state.broadcast_ws("queue_push", _hold_push)
        if _teardown_hold:
            # Deduped, so this only matters when no decline armed one: the retry
            # is what lands the discard and drains the queue this send joined.
            _arm_pending_reset_retry(state, slot)
            _wake_pending_reset_retry(state, slot)
        _signout_drain = _signout_queued and _from_composer and not (_edit_held or _teardown_hold)
        if _signout_drain:
            await _drain_parked_queues(state, [slot.key], signout_drain=True)
        elif _behind_parked:
            await _start_next_queued_turn(state, slot)
        elif not subagents_hold_user_messages(state, _sub_key):
            # The admission await (a config refresh included, even when admission
            # turns out off) outlived the sub-agent hold: nothing else will drain
            # the entry, so start it now. A hold still in force keeps it parked.
            await _drain_parked_queues(state, [slot.key])
        # Same receipt contract as the busy-slot queue branch: `queue_id` binds
        # the sender's pre-send composer state to this exact entry. An entry the
        # durable bounds refuse is reported in the log and on the frame above.
        return web.json_response({"ok": True, "queued": True, "queue_id": qid})

    # WS mode: return JSON immediately, chunks delivered via WebSocket
    ws_mode = request.query.get("ws") == "1"

    # Only block the global broadcast for an HTTP SSE reader that IS the slot's
    # own client. An app streaming a turn on a user's session is not the user's
    # dashboard, which keeps receiving its rows.
    if _peer_changed := _sandboxed.peer_send_recheck(request, state, slot, _sandboxed_sender):
        return _peer_changed
    slot._has_reader = not ws_mode and may_configure and not peer_send
    # That app's stream ends with its own turn (`TURN_END_WIRE_CLS`), so the
    # user's queued follow-ups never reach it; a peer send's stream likewise.
    turn_scoped_stream = not may_configure or peer_send
    slot._file_changes = []  # Reset file-change accumulator for the new turn
    # ── Sweep orphaned permissions from prior turns ──
    _sweep_stale_permissions(slot)

    # Refuse a relay archive BEFORE the send is recorded: a refusal that appended
    # first would leave a user row in local history for a turn that never ran.
    # Every turn-refusing validation above (app ownership, member reserve,
    # busy/steer/queue) has already run, so their answers still win.
    refusal = relay_archive_refusal(slot)
    if refusal is not None:
        return refusal

    # The user row's meta is settled before the admission, which records it with
    # the accepted work: a crash before the row is saved then rebuilds the row
    # with every mark the live one would have carried (see host_hooks._deliver).
    _user_row_meta = _redact_meta(user_meta) if user_meta else {}
    if user_meta and _person_send and not card_origin and isinstance(user_meta.get("quote"), dict):
        # The human's own quote record stays as typed, like the row's content
        # it must byte-match (`_redact_meta_for_role` keeps the same rule on
        # every later persist and emit); an app's was redacted at the bound.
        _user_row_meta["quote"] = user_meta["quote"]
    if _person_send and not card_origin:
        # A PERSON typed this. Marked explicitly rather than inferred, because the
        # row's role and presentation class cannot tell it apart from a turn the
        # gateway drives on its own (see history.HUMAN_TURN_META_KEY). An app
        # token reaches this same handler, so the marker rides the same
        # app-origin signal as `user_origin` and `turn_actor` above: an app's
        # send is not a human turn and must not advance the ranking stamp.
        _user_row_meta[HUMAN_TURN_META_KEY] = True
    elif not card_origin:
        # The queued path stamps the same actor on its entry, which the drain
        # unions onto the row; the title counter reads it off either row.
        _user_row_meta[TURN_ACTOR_META_KEY] = (
            "app" if request_app else ("cron" if cron_creator else "crew")
        )
    if card_origin:
        # NOT a human turn: the words are a page's, and a page can arm its own
        # send (RFC section 4.1), so the row must not advance the stamp for
        # when the person last spoke or name the session. This marks which
        # kind it is instead (a reserved key a caller's meta cannot write).
        _user_row_meta[card_send.CARD_ORIGIN_META_KEY] = True
        # The page's text is context, not the person's words, on a Regenerate too.
        _user_row_meta[TEXT_INJECTED_META_KEY] = True
    if _text_injected:
        # The row keeps the mark, so a regenerate of its answer is context too.
        _user_row_meta[TEXT_INJECTED_META_KEY] = True

    # Fair admission (Shared Crew), charged to the initiator and decided before the
    # user row is recorded, so a refusal leaves nothing behind. The reservation
    # holds the slot across the await: a concurrent send queues behind this one.
    from kiro_crew.shared_crew import admission_entry

    _prior_reserved = slot._turn_admission_reserved
    slot._turn_admission_reserved = True
    try:
        from kiro_crew.apps.manifest import app_name_error
        from kiro_crew.history_schema import EMBED_APP_META_KEY
        from kiro_crew.shared_crew.host_hooks import ensure_slot_recorded

        # A person's send from an app page's chat embed names that app. Only the line
        # written for a conversation this send begins (no row yet, so the retry of a
        # refused first send still begins it) records it, so uninstalling the app
        # drops that conversation's resume pointer. It grants the app nothing.
        embed_app = body.get("embed_app") if _person_send and not slot.messages else None
        named = isinstance(embed_app, str) and not app_name_error(embed_app)
        embed_line = {EMBED_APP_META_KEY: embed_app} if named else {}
        if admission_entry.admission_enforced():
            # The session is on disk before its work is: a crash right after the
            # accept cannot leave a work record for a session that is gone.
            if not await ensure_slot_recorded(state, slot, extra=embed_line):
                from kiro_crew.shared_crew.admission_gate import Admission

                slot._has_reader = False
                return Admission(None, "rejected", store_unavailable=True).refusal_response()
        elif embed_line and not await ensure_slot_recorded(state, slot, extra=embed_line):
            # No later save can add the app, so the send is refused, not run without it.
            slot._has_reader = False
            return web.json_response(
                {
                    "error": "Could not save this conversation. Try again.",
                    "code": "history_unavailable",
                },
                status=503,
            )
        turn_admission = await admission_entry.admit_chat_turn(
            request,
            session_key=effective_session_key(slot),
            slot_key=slot.key,
            message=message,
            send_id=_send_id_of(user_meta),
            # Rides the accepted-work payload so a crash-recovery that rebuilds the
            # user row stamps the card marker back on it, keeping a later Continue
            # untrusted (see host_hooks._deliver).
            card_origin=card_origin,
            row_meta=_user_row_meta,
        )
    finally:
        slot._turn_admission_reserved = _prior_reserved
        if not _prior_reserved:
            # The slot list reads a reservation as running
            # (``slot_projection.turn_in_flight``), so a frame pushed across the
            # awaits above said so. A refusal returns from here with nothing
            # else published: the idle slot goes out now (coalesced).
            state.push_slots_update()
    if turn_admission.rejected:
        slot._has_reader = False
        return turn_admission.refusal_response()
    if turn_admission.replayed:
        # A concurrent send under the same key was accepted first.
        slot._has_reader = False
        return admission_entry.chat_replay_response(turn_admission, slot_key=slot.key)

    # No per-message browse marker: browsing is a capability, not a per-turn
    # gate. The agent drives a browser through the `browser` tool, which checks
    # the capability itself on every call. The
    # agent itself decides whether to operate a browser or read with web_fetch
    # (the system prompt and the kirocrew-commands / web-browse skills tell it
    # how), so the backend injects nothing here.

    # Until the runner is spawned, every exit still owes the accepted work a settlement.
    turn_dispatched = False
    _user_row: dict[str, Any] | None = None
    _reserve_turn_admission = _person_send
    try:
        # A slot created by this send binds to its member's private store BEFORE
        # the user row is appended: a store failure then returns with nothing
        # persisted, and the assignment snapshot (agent, project, workspace,
        # session, message count, namespace) proves no other request rebound the
        # slot while the store was being resolved.
        if created_in_send:
            from kiro_crew.dashboard.handlers.source_providers import is_owner_dashboard_request

            if is_owner_dashboard_request(request):
                async with slot._lock:
                    assignment = (
                        slot.agent,
                        slot.project,
                        slot.workspace,
                        effective_session_key(slot),
                        len(slot.messages),
                        # The namespace of a live conversation this tab joined, which a
                        # name-only pick would not keep; "" for a tab whose agent the send named.
                        slot.agent_kind,
                    )
                    selection_change = None
                    try:
                        cfg = await asyncio.to_thread(KiroCrewConfig.load)
                        assigned_store = (
                            ""
                            if assignment[5] == "template"
                            else await pin_private_agent_store(
                                state,
                                assignment[3],
                                assignment[0],
                                cfg,
                                memory_mode=slot.memory_mode,
                                created_at=slot.created_at_for_new_record,
                            )
                        )
                        chosen = await asyncio.to_thread(
                            resolve_agent_bindings,
                            cfg,
                            assignment[0],
                            assignment[1] or None,
                            validate_memory_files=False,
                            selection_kind=assignment[5],
                        )
                        selection_change = await _record_explicit_agent_selection(
                            assignment[3],
                            assignment[0],
                            chosen,
                            config=cfg,
                            memory_mode=slot.memory_mode,
                            app=slot._app or "",
                            created_at=slot.created_at_for_new_record,
                        )
                    except Exception as exc:
                        from kiro_crew.dashboard.handlers.memory import _store_unavailable_response

                        return _store_unavailable_response(slot.memory_store, exc)
                    if (
                        state._slots.get(slot.key) is not slot
                        or slot.running
                        or assignment
                        != (
                            slot.agent,
                            slot.project,
                            slot.workspace,
                            effective_session_key(slot),
                            len(slot.messages),
                            slot.agent_kind,
                        )
                    ):
                        await drained_to_thread(
                            restore_agent_selection, assignment[3], selection_change
                        )
                        return web.json_response(
                            {
                                "error": "Could not save the member assignment. Try again.",
                                "code": "session_rebound",
                            },
                            status=409,
                        )
                    if assigned_store:
                        slot.memory_store = assigned_store

        # A Pause all that landed during the admission awaits holds this session.
        # Nothing is recorded yet, so the send is refused whole and the sender
        # can send it again after Resume all.
        if crew_pause.holds_slot(slot):
            slot._has_reader = False
            await turn_admission.abandon()
            from kiro_crew.bot_pause import paused_text

            return web.json_response(
                {"error": paused_text(slot, "send"), "code": "crew_paused"}, status=409
            )

        # The admission awaits may outlive the wait too: it is refused as above.
        if (_wait_over := _wait_over_refusal(slot, _answers)) is not None:
            slot._has_reader = False
            await turn_admission.abandon()
            return _wait_over
        # A peer send is judged again after the admission awaits; no await follows
        # before the user row is appended.
        if _peer_changed := _sandboxed.peer_send_recheck(request, state, slot, _sandboxed_sender):
            slot._has_reader = False
            await turn_admission.abandon()
            return _peer_changed

        # A dashboard's busy snapshot can suppress its optimistic user bubble even
        # when this send starts a turn. Echo correlated sends BEFORE starting the
        # reply so every pane sees the user row in order, independently of when the
        # HTTP receipt arrives. sendId/mid reconcile an existing optimistic bubble;
        # callers without a correlation id keep their existing delivery contract.
        # Shared Crew attribution: the server names the author from the actor the
        # auth middleware published, never from the body, and the first accepted
        # message of a never-stamped slot records its creator. Function-local
        # because this module's functions run on the chat_handlers facade globals.
        from kiro_crew.shared_crew.attribution import stamp_creator_if_fresh, stamp_message_author
        from kiro_crew.shared_crew.audit import schedule_action_audit
        from kiro_crew.shared_crew.contracts import ActionOutcome, ActionType
        from kiro_crew.shared_crew.identity import actor_of

        _actor = actor_of(request)
        stamp_message_author(_user_row_meta, _actor)
        stamp_creator_if_fresh(
            slot,
            _actor,
            prior_user_turns=sum(1 for m in slot.messages if m.get("role") == "user"),
        )
        from kiro_crew.dashboard import slot_buffers

        # A hold a restart restored into this idle slot is owed to this turn.
        # Its rows reach an SSE reader through `_pending`, which the stale-frame
        # drain below empties, so drain first and keep the flush's own frames.
        _restored_frames: list[dict[str, Any]] = []
        if slot._deferred_notes:
            slot.drain()
            slot_buffers.flush_restored_hold(slot, logger=logger)
            _restored_frames = slot.drain()
        _user_row = slot.append(
            "user", message, "msg msg-u", meta=_user_row_meta, retires_questions=not peer_send
        )
        _send_race.commit_request(
            request, message_id=str(_user_row.get("meta", {}).get("mid") or _send_id_of(user_meta))
        )
        schedule_action_audit(
            ActionType.MESSAGE,
            session_key=slot.key,
            initiator=_actor,
            outcome=ActionOutcome.ACCEPTED,
            target=str(_user_row.get("meta", {}).get("mid") or ""),
        )
        _user_mid = _user_row.get("meta", {}).get("mid")
        if not may_configure or not ws_mode or (user_meta and user_meta.get("sendId")):
            # Raw user content belongs on the per-client slot-authorized WS path.
            # The global SSE queues have no slot gate. The one send left out is a
            # `?ws=1` send with no `sendId`: a composer may have drawn that row and
            # could not match an echo to it. No dashboard composer sends on the
            # bare SSE endpoint, so no open tab drew a row sent there, and its
            # stream to the caller is unchanged: the echo goes to WS clients only.
            # An app's turn on a user's session always reaches the user's open tabs,
            # whose composer never drew it.
            state.broadcast_ws(
                "chat_message",
                chat_message_frame({**_user_row, "slot": slot.key}, include_metadata=True),
            )

        # Note: untitled slots display as "New Session…" via _ChatSlot.display_title
        # (serialization layer), so there's no bare chat-N flash to patch here. The
        # LLM titling is kicked off once the turn is dispatched.

        # ── AutoNudge: user input cancels any pending nudge timer (user wins). ──
        responsive_chat.notify_user_input(
            request, slot, person=_person_send, card_origin=card_origin
        )

        # Drain what earlier turns left pending, BEFORE _run_chat so the new
        # turn's output stays; a still-attached reader keeps its turn's end.
        _stream_epoch = slot_buffers.drain_stale_pending(slot)
        # Only the slot's own reader gets them back: an app's turn-scoped stream
        # may send on this session but not read the note, which reached the
        # user's tabs through the flush's own broadcast.
        if _restored_frames and not turn_scoped_stream:
            slot._pending[:0] = _restored_frames
            slot.event.set()

        if _reserve_turn_admission:
            slot._turn_admission_reserved = True
        # Optional Slack thread for a NEW session (slack.auto_link_sessions), made
        # here rather than in the turn: the runner's echo below reads the link at
        # turn start, so the link has to exist before dispatch or the first message
        # never reaches the thread. Awaited, not fire-and-forget, for the same
        # reason; bounded inside. A link that lands after the hold still links,
        # and the thread receives the turns that start after it: this turn is
        # not replayed into it. Only a person's own send qualifies: an app-token
        # send is an injection into the slot, not the person opening it, and the
        # eligibility test rules out every non-dashboard origin besides.
        if _reserve_turn_admission:
            # Counts Stop presses; read before the await so one that lands inside it
            # is seen even though it found no task to cancel and settled at once.
            _stop_gen_before_hold = slot._stop_generation
            await maybe_auto_link_slack(state, slot)
            # The await above is the one suspension between accepting the row and
            # dispatching the turn; a close that lands inside it must not have its
            # turn run on the detached slot.
            if not slot_is_live(state, slot):
                return web.json_response(
                    {"error": "session closed", "code": "slot_closed"}, status=409
                )
            # A Stop pressed during the hold was aimed at this turn: it does not
            # start, and the row stays as a message that was stopped unanswered.
            # A send queued behind it during the hold starts now, as it would at
            # the end of a stopped turn.
            # A Pause all during the hold is answered the same way: the turn does
            # not start, and the row stays a message that was stopped unanswered.
            # The paused prompt is owed to Resume all (as at the dispatch gate);
            # a pause lifted before that is recorded lets the turn start.
            held = crew_pause.holds_slot(slot)
            if held and slot._stop_generation == _stop_gen_before_hold:
                try:
                    held = await asyncio.to_thread(crew_pause.owe_turn, slot.key)
                except Exception:
                    # As at the dispatch gate: end it, as the hold says.
                    logger.warning("crew pause: could not record the turn owed to %s", slot.key)
                held = held or crew_pause.holds_slot(slot)
            if slot._stop_generation != _stop_gen_before_hold or held:
                # Release capacity before the drain tries to admit its next turn.
                await turn_admission.abandon()
                # The reservation stays up across the drain's awaits (the
                # `finally` below drops it), so a send arriving meanwhile queues
                # instead of dispatching a second turn beside the drained one.
                if slot._queue:
                    await _start_next_queued_turn(state, slot)
                return web.json_response({"ok": True, "slot": slot.key, "stopped": True})

        # Edition message observer (CPP seam). Fire-and-forget, fail-safe: a
        # companion uses this to auto-ingest doc links pasted into chat. The public
        # Default is a no-op. Guarded so an observer error never blocks the turn;
        # deferred context read via the sel.py pattern (no platform import at load).
        if not _agent_origin:
            responsive_chat.observe_user_message(request, message)

        # An unattended app-owned turn runs under the background concurrency
        # cap; run_background_turn passes an attended slot straight through, so the
        # interactive path is unchanged (no semaphore is even created).
        # The attachment ids this handler just accepted, so the ledger names the file
        # instead of leaving the turn's input unexplained. Passed only when there ARE
        # some.
        _accepted_attachment_meta = attachment_meta(user_meta)
        _accepted_attachments = [
            path for paths in _accepted_attachment_meta.values() for path in paths
        ]
        # ``request_app`` is stamped by the app-token auth middleware, not read from
        # the request body, so it is a fact about the caller a person cannot write --
        # which is what lets the turn's actor come from it. Passing it is what keeps
        # an app-authored send out of the ledger's ``user`` bucket: the actor
        # resolver's fallback is ``user``, so a site that observes an app and stays
        # silent records a person who never typed anything.
        _turn_kwargs: dict = {"_directive_user_origin": _person_send}
        # ``_current_message`` is the row this send wrote, so the turn answers it
        # even when another person's row lands before the turn starts (the walk
        # back to the newest input row would take theirs, or none).
        _turn_kwargs["_current_message"] = _user_row
        _turn_kwargs.update(channel_prompt.turn_kwargs(body))
        # The owner mark rides this dispatch's own call, so a turn that never
        # starts takes it with it (``turn_entry``). Without it a person's turn takes
        # no chat mode (``deny_override.opener_is_outside``).
        _turn_kwargs["_directive_owner_origin"] = _host_owner_sent
        if _sender_outside:
            _turn_kwargs["_outside_text"] = True
        if card_origin:
            # A card's words come from a page, not from the person's keyboard, so they
            # do not carry the authority a typed turn has over session directives,
            # nor the owner's directive authority a typed owner send carries.
            _turn_kwargs["_directive_user_origin"] = False
            _turn_kwargs["_directive_owner_origin"] = False
            # Nor do they inherit an auto-approval: the turn's tool calls prompt
            # as untrusted even in a thread that trusts (RFC section 3.6).
            _turn_kwargs["_card_origin"] = True
            # And they go out as context, so a picture the page's text names stays a path.
            _turn_kwargs["_text_injected"] = True
        if _text_injected:
            _turn_kwargs["_text_injected"] = True
        if _from_composer:
            _turn_kwargs["_from_composer"] = True
        if request_app:
            _turn_kwargs["_turn_actor"] = "app"
        elif cron_creator:
            # A script cron's `ctx.send_to_session`, attested by the transport:
            # the cron's turn, not a person's, so it is neither filed under
            # `user` nor quoted into a linked thread as if someone typed it.
            _turn_kwargs["_turn_actor"] = "cron"
        elif _agent_origin:
            # A hub conductor's send (rfc-conductor-remote-dispatch): a crew's
            # turn, not a person's, so it is not filed under `user` either.
            _turn_kwargs["_turn_actor"] = "crew"
        if _accepted_attachments:
            _turn_kwargs["_attachments"] = _accepted_attachments
            # Typed form for the refusal replay: keeps ``dirs`` entries as folders.
            _turn_kwargs["_attachment_meta"] = _accepted_attachment_meta
        # The turn task inherits its sender as initiator, so a turn running
        # outside admitted work is still found and stopped when the owner
        # removes that person (``access_set.stop_work``).
        from kiro_crew.shared_crew import turn_gate as _turn_gate
        from kiro_crew.shared_crew.admission_gate import actor_budget as _turn_actor_budget

        def _admission_ended() -> None:
            # Expired or refused before it ran: end the cycle and hand off the queue.
            _turn_gate.note_admission_ended(slot, turn_admission)
            state.push_slots_update()

        # Opened here so the turn task's copied context carries the record.
        turn_timing.begin(slot.key, "ws" if ws_mode else "sse", _timing_t0)
        turn_timing.mark("dispatched")
        with _turn_gate.initiated_by("" if request_app else _turn_actor_budget(request)):
            task = spawn_guarded_turn(
                state,
                slot,
                admission_entry.admitted_or_direct(
                    slot.key,
                    turn_admission,
                    state.run_background_turn(
                        slot, _run_chat(state, slot, message, **_turn_kwargs)
                    ),
                    still_live=lambda: slot_is_live(state, slot),
                    on_ended=_admission_ended,
                    stop_count=_turn_gate.session_stop_count(state, slot),
                ),
            )
        turn_dispatched = True
        slot.task = task
    finally:
        try:
            if not turn_dispatched:
                slot._has_reader = False
                await turn_admission.abandon()
            if _user_row is not None:
                # LLM titling from the first user message, so the title lands
                # *during* the first turn, and auto-tagging. Started only here, with
                # the turn's task published (or known not to come): both wait for
                # that turn's prompt handoff before they use the background kiro-cli
                # session. No-ops once titled / in-flight; the instant 60-char
                # provisional stays as the fallback if the LLM SKIPs or errors, or
                # if the opener is only a greeting and its turn reached the
                # engine (``on_send``: that turn's chat_done names it). Not from an
                # app's text on a user's session: the user's turns name it.
                if (
                    may_configure
                    and not peer_send
                    and not slot._titled
                    and not slot._title_in_flight
                ):
                    _tt = asyncio.create_task(
                        _maybe_auto_title(state, slot, on_send=turn_dispatched)
                    )
                    # The handle lets chat_done's chained title→refresh pass wait
                    # for this attempt to settle (see title_then_refresh).
                    slot._title_task = _tt
                    state._background_tasks.add(_tt)
                    _tt.add_done_callback(state._background_tasks.discard)
                elif _user_row_meta.get(HUMAN_TURN_META_KEY) is True and fork_title_pending(slot):
                    # A fork child keeps its "Fork of <parent>" name until the
                    # person sends it a message; this one names it.
                    schedule_fork_title(state, slot)
                # The project directory's tag (no LLM), then optional topic tags.
                if not getattr(slot, "_auto_tagged", False):
                    _at = asyncio.create_task(maybe_auto_tag(state, slot))
                    state._background_tasks.add(_at)
                    _at.add_done_callback(state._background_tasks.discard)
        finally:
            if _reserve_turn_admission:
                slot._turn_admission_reserved = False
            # Every exit publishes the slot the clear above leaves: the row read
            # as running across the hold, and a Stop or a close that ended the
            # turn inside it returns from the `try` with no task to publish it.
            state.push_slots_update()

    if ws_mode:
        # Carry the server-minted user-row `mid` back (see the append above). A
        # confirmed dashboard send reconciles it onto the optimistic bubble so
        # the message-pin control lights up immediately instead of only after
        # the chat_done refresh. Omitted when absent so the receipt shape is
        # unchanged for callers that never minted one.
        _receipt: dict[str, Any] = {"ok": True, "slot": slot.key}
        if _user_mid:
            _receipt["mid"] = _user_mid
        _admission_receipt = admission_entry.admission_receipt(turn_admission)
        if _admission_receipt is not None:
            _receipt["admission"] = _admission_receipt
            if turn_admission.queued:
                return web.json_response(_receipt, status=202)
        return web.json_response(_receipt)

    sse_events = redaction_audience.SseEvents(request)  # in full for a non-owner while off
    resp = web.StreamResponse()
    resp.headers.update(admission_entry.admission_headers(turn_admission))
    resp.content_type = "text/event-stream"
    resp.headers["Cache-Control"] = "no-cache"
    resp.headers["X-Accel-Buffering"] = "no"
    # Declare this reader as the owner of `slot._pending` for as long as it is
    # draining, from before the first await after dispatch. A turn-end chunk
    # release must not run while an SSE reader still has undelivered tokens
    # queued, and `_has_reader` alone cannot carry that: the `done` branch below
    # clears it before this scope ends, and a turn-scoped reader never sets it.
    with slot_buffers.stream_reader(slot, _stream_epoch):
        try:
            await resp.prepare(request)
        except BaseException:
            # Release the broadcast this reader suppressed; the dispatched turn
            # keeps running, exactly as it does when the reader disconnects
            # mid-stream.
            slot._has_reader = False
            raise
        try:
            while True:
                pending = slot_buffers.stream_frames(slot, _stream_epoch)
                for msg in pending:
                    # Fail closed even if a dispatch path misses turn_end: only
                    # this request's gateway-minted user row belongs to its SSE.
                    foreign_user_row = msg.get("role") == "user" and (
                        not _user_mid or row_mid(msg) != _user_mid
                    )
                    if msg["cls"] == "done" or (
                        turn_scoped_stream and (msg["cls"] == TURN_END_WIRE_CLS or foreign_user_row)
                    ):
                        await write_sse_or_abort(request, resp, sse_events.done())
                        slot._has_reader = False
                        return resp
                    if msg["cls"] == TURN_END_WIRE_CLS:
                        # A boundary for turn-scoped readers, not a row.
                        continue
                    if turn_scoped_stream and msg.get("role") == "queued":
                        # A placeholder for a later turn (a cron notification or
                        # an MCP-App message queued meanwhile), never this one.
                        continue
                    for event in sse_events.events(_build_stream_chunk(msg)):
                        await write_sse_or_abort(request, resp, f"data: {event}\n\n".encode())
                    turn_timing.sse_first_frame(slot.key)
                try:
                    await asyncio.wait_for(slot_buffers.stream_wait(slot, _stream_epoch), 30)
                except asyncio.TimeoutError:
                    await write_sse_or_abort(request, resp, b": keepalive\n\n")
        except (ConnectionResetError, asyncio.CancelledError):
            pass
        finally:
            slot._has_reader = False
    return resp
