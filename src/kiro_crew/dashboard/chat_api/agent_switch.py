"""The agent switch: ``POST /api/chat/slots/{slot}/agent``, its request-free core
``switch_slot_agent``, and the model-binding reset a switch runs.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from collections.abc import Callable, Iterable, Mapping
from typing import TYPE_CHECKING, Any, NamedTuple

from aiohttp import web

if TYPE_CHECKING:
    from kiro_crew.dashboard.chat_handlers import (
        _TEARDOWN_INCOMPLETE_WARNING,
        SESSION_SWITCH_KIND,
        DashboardState,
        KiroCrewConfig,
        LLMProvider,
        _app_cancel_denied,
        _background_jobs_response,
        _ChatSlot,
        _CommitToken,
        _default_template_stamp,
        _emit_agent_assignment,
        _has_conversation,
        _history_key_for,
        _record_explicit_agent_selection,
        _reset_slot_session_or_warn,
        _slot_replaced_while_queued,
        _slot_switch_session_lock,
        _subagents_attached_response,
        _switch_target_busy,
        _workspace_name_for_dir,
        app_agent_refusal,
        audit_app_slot_denial,
        cached_project_agent_names,
        default_project_dir,
        default_template,
        deny_app_slot_access,
        drained_to_thread,
        effective_session_key,
        is_registered_agent_name,
        load_window_off_loop,
        logger,
        members_mod,
        person_priority,
        pin_private_agent_store,
        read_bounded_json,
        relay_archive_refusal,
        release_prewarmed_session,
        resolve_agent_bindings,
        resolve_folder_project_dir_off_loop,
        restore_agent_selection,
        schedule_eager_spawn,
        sel,
        session_agent_selection_name,
        session_switch_notice,
        slot_history_key,
        slot_not_found,
        switch_announcement,
        warm_project_agent_names,
    )
    from kiro_crew.history import ConversationLog


async def _append_session_switch_notice(slot: _ChatSlot, switch: str, value: str) -> None:
    """Leave the boundary row a committed, session-resetting switch owes the transcript.

    Called by the agent, model, bulk-model, reasoning-effort and workspace
    switches at their commit point, still inside the slot and session locks,
    so a same-value pick (answered earlier under the same locks) and a refused
    or rolled-back switch append nothing. Only a conversation that has started
    gets the row (:func:`_has_conversation`): a pick made on an empty chat
    before its first message is no boundary, and a notice there would be the
    chat's first row. ``append`` broadcasts the row itself.

    A restored row that was never opened still has its window on disk, and the
    bulk route is not a per-slot route that loads it first, so the window is
    loaded off the loop here before ``messages`` is read. A failed load leaves
    the window pending and omits the notice, without failing the committed switch.
    """
    try:
        await load_window_off_loop(slot)
    except Exception:
        logger.warning(
            "Skipping session-switch notice for %s: transcript window could not be loaded",
            slot.key,
            exc_info=True,
        )
        return
    if not _has_conversation(slot):
        return
    # Truncation can remove the syntax that makes a credential recognizable.
    from kiro_crew.security import redact

    value = redact(value)
    text = session_switch_notice(switch, value)
    from kiro_crew.security import redact

    text = redact(text)
    slot.append("assistant", text, "msg msg-a", meta={"kind": SESSION_SWITCH_KIND})


def clear_slot_model_binding(slot: Any) -> None:
    """Reset the fallback walk; the pin itself is kept.

    The walk belongs to the old agent's provider and cannot resume on its
    replacement. The stored pin is scoped on read and stays unchanged.

    Use a fresh identity token so rollback restores the prior walk only while
    this reset still owns it; a later reset must remain distinguishable.
    """
    slot._fallback_candidate_idx = 0
    slot._fallback_walked = []
    slot._active_fallback_model = _CommitToken("")
    slot._fallback_primary_model = ""
    slot._fallback_slot_model = ""
    slot._fallback_pick_gen = 0


class _MemberMemoryRequiresNewConversation(ValueError):
    """A member pick that would rebind an existing conversation's memory.

    Subclasses ValueError so every existing catch still treats it as the
    selection failure it is; named so the handler can answer it as the
    conversation-boundary refusal it means, instead of wrapping it in the
    store-unavailable 503 the generic except produces.
    """


class SlotAgentSwitchCaller(NamedTuple):
    """Who asked :func:`switch_slot_agent` to switch: an HTTP request, or a turn.

    The HTTP route passes its request (:meth:`for_request`); the chat runner's
    in-turn ``/agent <name>`` command passes :meth:`for_turn`. Everything the
    switch reads about its caller is here, so the two doors run ONE
    transaction instead of two copies that drift.
    """

    #: The app the caller acts for ("" = the dashboard).
    app: str
    #: Peer address, for the audit trail.
    remote: str
    #: Whether the dashboard owner asked. A turn's command never claims it: its
    #: text can come from any allowed channel user, so it gets the permitted-user
    #: rules (templates and V1 stores, never a V2 member store).
    owner: bool
    #: The HTTP request, when there is one.
    request: web.Request | None = None
    #: The switch runs inside the slot's own turn (see ``_switch_target_busy``).
    own_turn: bool = False
    #: Append the session-switch boundary row on commit. Off for a caller that
    #: writes its own ``/agent`` announcement line, so the switch is marked once.
    notice: bool = True
    #: The Crew Mode migration (``dashboard/crew_mode_migration.py``) moving a Crew
    #: Mode root onto the configured conductor. Its move turns nothing on, so it is
    #: not counted as Crew Mode turning on.
    crew_mode_migration: bool = False
    #: The caller's own admission, re-checked at the commit (synchronous, in the
    #: no-await section before the selection is published). A channel caller
    #: whose gates can close during the awaits above (an operator turning the
    #: channel off, archiving it, removing the user) passes it, so a closed gate
    #: refuses the switch instead of committing it. None for the dashboard's
    #: own doors, whose per-request checks already ran.
    still_permitted: Callable[[], bool] | None = None

    @classmethod
    def for_request(cls, request: web.Request) -> SlotAgentSwitchCaller:
        from kiro_crew.dashboard.handlers.source_providers import is_owner_dashboard_request

        return cls(
            app=str(request.get("app", "") or ""),
            remote=request.remote or "",
            owner=is_owner_dashboard_request(request),
            request=request,
        )

    @classmethod
    def for_turn(cls, slot: _ChatSlot) -> SlotAgentSwitchCaller:
        # The slot's own app scope: an app's turn is held to what that app's
        # own request could do, never widened to the dashboard's.
        # The in-turn command appends its own announcement line, so no notice.
        return cls(app=slot._app or "", remote="", owner=False, own_turn=True, notice=False)

    @classmethod
    def for_crew_mode_migration(cls) -> SlotAgentSwitchCaller:
        # The gateway itself, applying the owner's own ``agent.crew_mode_agent``:
        # owner authority (the config is the owner's), no app scope, and the
        # boundary row so the transcript shows where the conductor changed.
        return cls(app="", remote="crew_mode_migration", owner=True, crew_mode_migration=True)

    @property
    def scope(self) -> web.Request | Mapping[str, Any]:
        """What the app-isolation helpers read (they take ``request.get("app")``)."""
        return self.request if self.request is not None else {"app": self.app}

    async def require_owner(self, operation: str) -> web.Response | None:
        if self.request is not None:
            from kiro_crew.dashboard.handlers._shared import require_owner_dashboard_request

            return await require_owner_dashboard_request(self.request, operation)
        if self.owner:
            return None
        sel().log_api_access(
            caller=self.app or "turn",
            operation=operation,
            outcome="denied",
            source="dashboard",
            resources="non_owner_block",
        )
        return web.json_response(
            {"error": "owner authorization required", "code": "owner_only"}, status=403
        )


async def api_chat_slot_agent(request: web.Request) -> web.Response:
    """POST /api/chat/slots/{slot}/agent — set agent for a chat slot."""
    state: DashboardState = request.app["state"]
    name = request.match_info["slot"]
    slot = state._slots.get(name)
    if not slot:
        return slot_not_found()
    denied = deny_app_slot_access(request.get("app", ""), slot, name, "slot_agent")
    if denied is not None:
        return denied
    body, body_err = await read_bounded_json(request)
    if body_err is not None:
        return body_err
    assert body is not None  # read_bounded_json returns (dict, None) on success
    # `announce`: the composer's `/agent <name>` asks for the transcript line
    # the in-turn command appends; the picker sends no flag and appends none.
    announce = body.get("announce", False)
    if not isinstance(announce, bool):
        return web.json_response(
            {"error": "announce must be a boolean", "code": "invalid_announce"}, status=400
        )
    resp = await switch_slot_agent(
        state,
        slot,
        name,
        body.get("agent", ""),
        body.get("agent_kind", ""),
        # The announce line below marks the switch itself; the picker gets the
        # boundary notice instead.
        SlotAgentSwitchCaller.for_request(request)._replace(notice=not announce),
    )
    if announce:
        ok, outcome = agent_switch_outcome(resp)
        if ok:
            text = switch_announcement(
                str(outcome.get("agent") or slot.agent), str(outcome.get("warning") or "")
            )
            from kiro_crew.security import redact

            text = redact(text)
            # The line marks the switch the way the picker's boundary row does, so
            # the last-real-reply scans skip it: no user row asked for it.
            # ``announced`` tells the transcript's live region the reader's own
            # command asked for it, so it is spoken there as a status.
            slot.append(
                "assistant",
                text,
                "msg msg-a",
                meta={"kind": SESSION_SWITCH_KIND, "announced": True},
            )
            state.push_slots_update()
    return resp


def agent_switch_outcome(resp: web.Response) -> tuple[bool, dict[str, Any]]:
    """Whether a :func:`switch_slot_agent` response committed, and its JSON body.

    The body is ``{}`` when it is not a JSON object, so a caller reads
    ``error`` / ``agent`` / ``warning`` from it without its own guards.
    """
    try:
        body = json.loads(resp.text or "{}")
    except (TypeError, ValueError):
        body = {}
    if not isinstance(body, dict):
        body = {}
    return resp.status == 200 and bool(body.get("ok")), body


#: The refusal code for a switch that would take a Crew Mode root off Crew Mode.
CREW_MODE_LOCKED = "crew_mode_locked"


def _has_user_message(slot: _ChatSlot) -> bool:
    """Whether *slot*'s transcript has a user message: in its window, or trimmed to disk."""
    if getattr(slot, "_disk_older_count", 0):
        return True
    return any(isinstance(row, dict) and row.get("role") == "user" for row in slot.messages)


def _transcript_has_user_message(log: ConversationLog, key: str) -> bool:
    """Whether *key*'s chained transcript has a user row, its size-rotated archive included.

    Blocking, so run off the loop. The live files are read first and the archive
    only when they hold none: a rotation archives its rows before it rewrites the
    live head, so one landing between the two reads is still seen. Also True when
    archived rows are gone, cut or unreadable and the chat has rotated (a live file
    whose ``rotation_generation`` is past 0) or still has archive segments: one of
    them may be that row. And True for a file whose live transcript is missing while
    its archive segments remain: those rows are not read without the live file. A
    record of archived rows alone never locks a chat that has not rotated: the trash
    leaves a chat's record behind, and a new chat that reuses the key reads it.
    """
    from kiro_crew.history_archive_tail import has_archive, newest_first

    def has_user(rows: Iterable[dict]) -> bool:
        return any(row.get("role") == "user" for row in rows)

    if log.read_oldest_first(key, has_user, chained=True):
        return True
    found, whole = newest_first(log, key, has_user, chained=True, all_recorded=True)
    if found:
        return True
    members = log._read_projection._chain_keys(key)
    if not whole and any(
        has_archive(log, member) or (log.has_log(member) and log.rotation_generation(member) > 0)
        for member in members
    ):
        return True
    return any(not log.has_log(member) and has_archive(log, member) for member in members)


def _crew_mode_lock_refusal(
    slot: _ChatSlot,
    agent_name: str,
    agent_kind: Any,
    caller: SlotAgentSwitchCaller,
    transcript_has_user: bool = False,
) -> web.Response | None:
    """409 ``crew_mode_locked`` when *slot* is a Crew Mode root and this switch moves it.

    Until the chat's first user message, Crew Mode can be turned off again: a
    switch onto a template that is not a conductor passes. From the first message
    on it is locked: a Crew Mode root never moves to another agent, whoever asks
    (the picker, the in-turn ``/agent`` command, a session-control send of
    ``/agent``). A re-pick of the agent it is on is a session reset and passes.
    The one other move allowed is onto the configured conductor
    (``agent.crew_mode_agent``) in the template namespace, whoever asks: the Crew
    Mode migration, or a person moving a root the migration never visited. Read under
    the slot lock, so a switch that turned Crew Mode on just before this one is seen.
    *transcript_has_user* is the conversation's transcript, size-rotated archive
    included, read off the loop: a tab can hold none of its rows (the result tab of
    a closed chat).
    """
    from kiro_crew import crew_mode

    if not crew_mode.slot_is_crew_mode_root(slot):
        return None
    # A re-pick of the agent the root is on, in the namespace it is on: a session
    # reset. The namespace must be spelled: a name-only pick resolves to a crewmate
    # of the same name first, which would be Crew Mode off.
    same = (
        agent_name == slot.agent
        and agent_kind != ""
        and agent_kind in ("template", slot.agent_kind)
    )
    if same:
        return None
    if (
        agent_kind in ("", "template")
        and not crew_mode.stamp_for_switch(agent_name, "template")
        and not transcript_has_user
        and not _has_user_message(slot)
    ):
        return None
    if agent_name == crew_mode.crew_mode_agent() and agent_kind == "template":
        # Onto the configured conductor, in the template namespace: still Crew Mode,
        # on the conductor the config names. The migration's move, and a person's
        # own move of a root the migration never visited (reopened after it finished,
        # or stamped with a conductor an update retired). The namespace must be
        # spelled: a name-only pick resolves to a crewmate of the same name first,
        # which would be Crew Mode off.
        return None
    sel().log_api_access(
        caller=caller.remote or caller.app or "dashboard",
        operation="chat.slot_agent",
        outcome="denied",
        source=CREW_MODE_LOCKED,
        resources=f"slot={slot.key}",
        error="a conductor mode chat stays on its own agent",
    )
    return web.json_response(
        {
            "error": "this chat is in conductor mode, which stays on its own agent",
            "code": CREW_MODE_LOCKED,
        },
        status=409,
    )


def _channel_pin_refusal(slot: _ChatSlot, agent_name: Any, agent_kind: Any) -> web.Response | None:
    """409 when *slot* is linked to a thread of a Slack channel that names its own
    agent and *agent_name* in *agent_kind* is not that agent, else ``None``.

    Switching it away would hand the thread's replies, queued ones included, to
    another agent. Unlinking the thread lifts it. No awaits, so a caller can
    place it in a no-await commit window.
    """
    if not getattr(slot, "_slack_linked", False):
        return None
    linked_channel = getattr(slot, "_slack_channel", "") or ""
    if not linked_channel:
        return None
    from kiro_crew.slack.handler import channel_agent_mismatch

    required = channel_agent_mismatch(linked_channel, str(agent_name or ""), str(agent_kind or ""))
    if required is None:
        return None
    _emit_agent_assignment(slot.key, str(agent_name or ""), outcome="denied_channel_agent")
    named = f"the {required} agent" if required != "<unknown>" else "its own agent"
    return web.json_response(
        {
            "error": f"this session is linked to a Slack channel served by {named};"
            " unlink it to switch agents",
            "code": "channel_agent_pinned",
        },
        status=409,
    )


async def switch_slot_agent(
    state: DashboardState,
    slot: _ChatSlot,
    name: str,
    agent_name: Any,
    agent_kind: Any,
    caller: SlotAgentSwitchCaller,
) -> web.Response:
    """Switch *slot* (registered as *name*) to *agent_name*: resolve, reset, commit.

    The transaction behind ``POST /api/chat/slots/{slot}/agent`` and the
    in-turn ``/agent <name>`` command. Answers the route's own responses, so a
    non-HTTP caller reads ``status`` and the JSON ``error``/``code`` body.
    """
    from kiro_crew import crew_mode
    from kiro_crew.dashboard.session_control_parts.caller_access import code_channel_binding_of
    from kiro_crew.slack import conductor_thread

    bound = code_channel_binding_of(state, slot)
    if getattr(bound, "thread", False) is True and agent_name not in crew_mode.conductor_agents():
        # A Conductor thread's session keeps a conductor for good: the dispatch
        # exemption keys on the thread's binding, so a non-conductor would inherit
        # it. Moving to another conductor (the Crew Mode migration after
        # ``agent.crew_mode_agent`` changes) keeps the thread what it is.
        sel().log_api_access(
            caller=caller.remote,
            operation="chat.slot_agent",
            outcome="denied",
            source="conductor_thread",
            resources=f"slot={slot.key}",
            error="conductor thread agent is locked",
        )
        return web.json_response(
            {"error": conductor_thread.LOCKED_TEXT, "code": "conductor_thread_agent_locked"},
            status=409,
        )
    if slot.mode == members_mod.DM_SLOT_MODE and not members_mod.is_dispatchable_member_name(
        slot.agent
    ):
        sel().log_api_access(
            caller=caller.remote,
            operation="chat.slot_agent",
            outcome="denied",
            source="member_pin",
            resources=f"slot={slot.key}",
            error="stored member pin is not dispatchable",
        )
        return web.json_response(
            {
                "error": "this thread's crew name cannot be dispatched",
                "code": "member_pin_mismatch",
            },
            status=409,
        )
    member_pin_match = members_mod.member_pin_matches(slot.mode, slot.agent, agent_name)
    if not isinstance(agent_name, str) or (
        agent_name
        and not is_registered_agent_name(agent_name)
        and not member_pin_match
        # Same widening as the send guard: a configured free-form member (the
        # catalog lists it, the agent cycle sends its bare name) is admissible on
        # an ordinary slot; anything else off-grammar is refused.
        and not await asyncio.to_thread(members_mod.is_configured_dispatchable_member, agent_name)
    ):
        return web.json_response({"error": "invalid agent name"}, status=400)
    # Same contract as the create route: an optional namespace for the name.
    if agent_kind not in ("", "member", "template"):
        return web.json_response(
            {"error": "invalid agent kind", "code": "invalid_agent_kind"}, status=400
        )
    stamped_default = not agent_name
    if stamped_default:
        # "Use the default" is the default TEMPLATE, stamped in its namespace
        # exactly as the create route stamps an agent-less slot -- so
        # the switch records a selection, and the slot never reads as the
        # `default` crewmate.
        try:
            agent_name = await asyncio.to_thread(
                lambda: _default_template_stamp(KiroCrewConfig.load())
            )
        except Exception:
            logger.warning("Failed to load config for the default template", exc_info=True)
            agent_name = default_template(KiroCrewConfig())
        agent_kind = "template"
    if slot.mode == "member" and (agent_name != slot.agent or agent_kind == "template"):
        # Member DM threads are pinned to their crew: refuse the switch before
        # any state is touched. A same-name "switch" stays allowed — it is a
        # session reset, not a re-bind — but only in the MEMBER namespace: the
        # same name picked as a template would run the shared template and
        # detach the thread from the member's memory, which is a re-bind by
        # another spelling. Audited like every other pin denial
        # (the send path's guard emits the same event), so a probe against the
        # pin is visible in the SEL trail.
        _emit_agent_assignment(slot.key, agent_name, outcome="denied_member_pin")
        return web.json_response(
            {"error": "member thread agent is pinned", "code": "member_thread_agent_pinned"},
            status=409,
        )
    # A session linked to a thread of a Slack channel that names its own agent
    # is served only by that agent; checked again in the commit window below.
    pinned = _channel_pin_refusal(slot, agent_name, agent_kind)
    if pinned is not None:
        return pinned
    refusal = relay_archive_refusal(slot)
    if refusal is not None:
        return refusal

    # The whole resolve -> reset -> commit section runs under the slot's
    # lock: the awaits yield the event loop, and an interleaved second switch
    # could otherwise observe (or write) intermediate state. TRANSACTIONAL
    # ordering: the new values are computed into locals, the session reset
    # runs FIRST, and the slot is mutated only after the reset succeeds — a
    # failed request provably changed nothing, the invariant the frontend's
    # slotSwitch failure-recovery relies on, with no rollback machinery to
    # race against concurrent writers (e.g. the in-turn set_project directive,
    # which does not take this lock).
    # Two locks, in the order documented at _slot_switch_session_lock:
    # slot._lock, then the session lock. An ExitStack because the session
    # lock's KEY is only known after the in-lock read below, and locking on
    # any earlier read could leave this holding the wrong session lock.
    crew_turned_on = False
    async with contextlib.AsyncExitStack() as _stack:
        await _stack.enter_async_context(slot._lock)
        # Re-authorize after the await above (see _slot_replaced_while_queued):
        # ``name`` can be recreated for a different app while this request
        # queued, and every read of ``slot`` below would be of the stale one.
        if _slot_replaced_while_queued(state, slot, name, caller.scope, "chat.slot_agent"):
            return slot_not_found()
        # The session the switch resets — ``effective_session_key``, never
        # ``_history_key_for`` (see api_chat_slot_model): a channel- or
        # cron-born slot runs its turns under its linked key, and the
        # dashboard-prefixed spelling names a session that never existed —
        # the reset would "succeed" against nothing while the live process
        # kept the old agent. Resolved INSIDE the lock: the binding can land
        # while this request waits on it.
        session_key = effective_session_key(slot)
        # The transcript the agent metadata is written to. A channel-born slot's
        # conversation lives in the channel transcript (``slot_history_key``),
        # which the restore scan and the Slack thread hydration both read; the
        # ``dashboard:`` spelling names a file neither reads. Every other slot
        # keeps its own ``dashboard:`` transcript, linked cron/workflow tabs
        # included. Resolved once, so a rollback restores the file it wrote.
        transcript_key = slot_history_key(slot) if slot.channel_origin else _history_key_for(name)

        def _forget_slack_thread_agent() -> None:
            """After a refusal restored the channel transcript, have Slack re-read it.

            Slack hydration reads ``transcript_key`` too: a thread message landing
            between this switch's metadata write and its restore cached the refused
            agent. Called once the restore write has returned.
            """
            if slot.channel_origin and session_key.startswith("slack:"):
                from kiro_crew.slack.handler import adopt_dashboard_thread_agent

                adopt_dashboard_thread_agent(session_key, None)

        # Now serialize against every OTHER alias slot on this same session.
        # slot._lock is created per _ChatSlot and so is DISJOINT across
        # aliases. Keyed on the value resolved just above -- the same one the
        # probe and reset below use -- so the lock provably guards them even if
        # a binding landed while this request waited on slot._lock (see
        # _slot_switch_session_lock).
        await _stack.enter_async_context(_slot_switch_session_lock(session_key))
        # Second lock-acquisition await, second re-check: a same-name
        # recreate lands during this wait just as easily as during the first.
        if _slot_replaced_while_queued(state, slot, name, caller.scope, "chat.slot_agent"):
            return slot_not_found()
        # App isolation on the SESSION, not just the slot (the cancel routes'
        # policy): slot ownership does not imply ownership of a linked
        # channel session, so an app caller may not switch the agent a
        # channel thread runs on. Denied as an indistinguishable 404.
        denied = _app_cancel_denied(caller.scope, slot, "chat.slot_agent", session_key)
        if denied is not None:
            return denied
        # The lock reads the transcript for a user message; a restored row that was
        # never opened still has its window on disk, so load it off the loop first.
        # A failed load leaves the window pending, and the lock's read would then
        # load it inline on the loop, so the switch is refused (retryable) instead.
        try:
            await load_window_off_loop(slot)
        except Exception:
            logger.warning(
                "agent switch: transcript window of %s could not be loaded off the loop",
                slot.key,
                exc_info=True,
            )
            return web.json_response(
                {
                    "error": "Could not read the chat's transcript. Try again.",
                    "code": "history_unavailable",
                },
                status=503,
            )
        # A root's window may hold none of its conversation's rows (the result tab
        # of a closed chat), so the transcript itself is read too, its size-rotated
        # archive included. Unread, the lock answers from the window alone.
        transcript_has_user = False
        if crew_mode.slot_is_crew_mode_root(slot) and not _has_user_message(slot):
            try:
                log = state.conversation_log
                transcript_has_user = log is not None and await asyncio.to_thread(
                    _transcript_has_user_message, log, slot_history_key(slot)
                )
            except Exception:
                logger.warning(
                    "agent switch: transcript of %s unread, so the lock reads its window alone",
                    slot.key,
                    exc_info=True,
                )
        locked = _crew_mode_lock_refusal(slot, agent_name, agent_kind, caller, transcript_has_user)
        if locked is not None:
            return locked
        owner_request = caller.owner
        if not owner_request:
            # Permitted chat users keep template and legacy V1 choices, but
            # cannot change a member assignment through aggregate controls. Refuse a V2 choice
            # before any slot, provider or history mutation.
            try:
                choice_cfg = await asyncio.to_thread(KiroCrewConfig.load)
                # The switch decides Crew Mode by this config's conductor, so the
                # remembered name is refreshed from the same read.
                from kiro_crew import crew_mode as _crew_mode

                _crew_mode.remember(choice_cfg)
                await warm_project_agent_names(
                    slot.project or None, operation="api_chat_slot_agent", source="dashboard"
                )
                choice = await asyncio.to_thread(
                    resolve_agent_bindings,
                    choice_cfg,
                    agent_name,
                    slot.project or None,
                    validate_memory_files=False,
                    selection_kind=agent_kind,
                )
            except Exception as exc:
                from kiro_crew.dashboard.handlers.memory import _store_unavailable_response

                return _store_unavailable_response(slot.memory_store, exc)
            named = not stamped_default  # the stamped default comes from defaults
            if caller.app and (bot_reason := app_agent_refusal(choice_cfg, choice, named=named)):
                # Owning a session is not being given a Bot (``app_names_bot``): an
                # app's session switches among the app's own agents.
                audit_app_slot_denial(caller.app, "chat.slot_agent", slot.key, bot_reason)
                return slot_not_found()
            choice_store = choice_cfg.memory_stores.get(choice.memory_store_name)
            if choice_store is not None and choice_store.memory_version == 2:
                denied = await caller.require_owner("chat.slot_agent")
                if denied is not None:
                    return denied
        # A name change, or the stamped default landing on the slot's own name:
        # the default template may carry a private member's name, and "use the
        # default" on that member's conversation is a namespace change that
        # would rebind it to Global memory, so the durable pin is checked
        # before anything is touched. An explicit same-name template pick is
        # the owner's stated choice and keeps its existing path.
        if agent_name != slot.agent or stamped_default:
            from kiro_crew.execution_context import read_session_execution

            try:
                prior_execution = await asyncio.to_thread(read_session_execution, session_key)
            except (OSError, ValueError):
                return web.json_response(
                    {
                        "error": "This conversation's memory binding could not be read. "
                        "Start a new conversation to choose a different member.",
                        "code": "member_binding_unavailable",
                    },
                    status=503,
                )
            if prior_execution is not None and prior_execution.member_id is not None:
                # Resetting the provider keeps this conversation's member identity.
                # Refuse before changing the agent, its derived fields or history.
                return web.json_response(
                    {
                        "error": "This conversation belongs to its original member. "
                        "Start a new conversation to choose a different member.",
                        "code": "member_session_pinned",
                    },
                    status=409,
                )
        try:
            prior_selection = await asyncio.to_thread(session_agent_selection_name, session_key)
        except Exception as exc:
            from kiro_crew.dashboard.handlers.memory import _store_unavailable_response

            return _store_unavailable_response(slot.memory_store, exc)
        # Never reset under an in-flight turn (the model handler's policy,
        # and the _cancel_target subtlety): a RUNNING turn owns a captured
        # identity because ``linked_session_key`` is mutable, so the key
        # resolved above may not be the turn's — tearing it down would kill
        # the wrong session (or the streaming turn itself). The three signals
        # and why each is needed live on _switch_target_busy. A 409 is
        # retryable once the turn completes. Checked BEFORE the commit below,
        # so nothing needs rolling back.
        busy_provider = state.sessions.get_provider(session_key)
        if _switch_target_busy(state, slot, session_key, busy_provider, own_turn=caller.own_turn):
            return web.json_response(
                {"error": "a turn is in flight", "code": "turn_in_flight"}, status=409
            )
        # A background job runs between turns, so the turn probe above reads idle,
        # and the reset would stop it. The reset re-reads it in its lock hold.
        jobs_409 = _background_jobs_response(busy_provider)
        if jobs_409 is not None:
            return jobs_409
        # Rollback baseline for the session_rebound path below. The commit is
        # otherwise deliberately not rolled back on a failing reset (see the
        # teardown_incomplete comment), so this is the ONE case that unwinds.
        prior_agent = slot.agent
        prior_agent_kind = slot.agent_kind
        # Stored verbatim — never rewritten to whatever currently answers. See
        # the same reasoning in api_chat_slot_create.
        new_workspace = slot.workspace
        new_project = slot.project
        new_memory_store = slot.memory_store
        # Compare-and-set baseline, captured BEFORE the first await in this
        # section: the resolution warm-up and the session reset both yield
        # the event loop, and the project/workspace endpoints do not take
        # this lock — a user's explicit pick landing anywhere in that window
        # must win over this switch's DERIVED values (the reverse would
        # silently erase an action that happened after the agent pick).
        pre_await_workspace = slot.workspace
        pre_await_project = slot.project
        pre_await_memory_store = slot.memory_store

        # Resolve workspace from agent bindings.
        assignment_resolved = False
        new_agent_kind = ""
        committed_agent: str | None = None
        committed_agent_kind: str | None = None
        try:
            cfg = KiroCrewConfig.load()
            from kiro_crew import crew_mode as _crew_mode

            _crew_mode.remember(cfg)
            # Resolve by the name being STORED, which is exactly the name dispatch
            # will resolve later (`chat_runner` -> resolve_agent_bindings(
            # slot.agent)). Looking it up as an alias first and taking THAT
            # alias's workspace disagrees with dispatch whenever the two differ:
            # a name that is merely some alias's `kiro_agent` target, or a
            # materialized app agent, dispatches with the DEFAULT bindings while
            # the slot records the alias's workspace. A materialized agent
            # matches no alias at all, which leaves the slot on the PREVIOUS
            # agent's project.
            # Resolve WITH the captured project scope (warmed off-loop first) so a
            # project agent counts as resolved rather than falling back.
            await warm_project_agent_names(
                pre_await_project or None, operation="api_chat_slot_agent", source="dashboard"
            )
            if owner_request:
                bindings = await asyncio.to_thread(
                    resolve_agent_bindings,
                    cfg,
                    agent_name,
                    pre_await_project or None,
                    validate_memory_files=False,
                    selection_kind=agent_kind,
                )
            else:
                bindings = await asyncio.to_thread(
                    resolve_agent_bindings,
                    cfg,
                    agent_name,
                    pre_await_project or None,
                    selection_kind=choice.selection_kind,
                    validate_memory_files=False,
                )
            from kiro_crew.config.loader_snapshots import rescan_before_refusal

            if (
                agent_kind != "member"
                and not bindings.requested_resolved
                and await rescan_before_refusal()
            ):
                # The snapshot may lack a template whose file is on disk (a
                # member comes from the config just loaded). The rebind and
                # compare-and-set checks below cover the extra await.
                bindings = await asyncio.to_thread(
                    resolve_agent_bindings,
                    cfg,
                    agent_name,
                    pre_await_project or None,
                    validate_memory_files=False,
                    selection_kind=agent_kind,
                )
            if not owner_request:
                selected_store = cfg.memory_stores.get(bindings.memory_store_name)
                if selected_store is not None and selected_store.memory_version == 2:
                    # The member may have moved to V2 during resolution. No
                    # derived fields, reset or history write has committed yet.
                    denied = await caller.require_owner("chat.slot_agent")
                    if denied is not None:
                        return denied
            assignment_resolved = bindings.requested_resolved
            new_agent_kind = bindings.selection_kind if assignment_resolved else ""
            ws_name = _workspace_name_for_dir(cfg, bindings.workspace_dir)
            new_workspace = ws_name
            new_memory_store = bindings.memory_store_name
            # A project-scope agent exists only inside slot.project: kiro-cli
            # resolves --agent against $PWD/.kiro/agents, so resetting the
            # project here would make the very agent just selected unresolvable
            # on the next turn (slot advertises it, default answers — the
            # silent substitution this resolution exists to remove). Aliases keep the
            # reset: their project comes from their own workspace bindings.
            is_project_agent = agent_name not in cfg.agents and agent_name in (
                cached_project_agent_names(slot.project or None) or frozenset()
            )
            if not is_project_agent:
                # A slot filed into a project-linked folder keeps that
                # folder's directory rather than the new agent's workspace
                # default: the link is an explicit choice about where this
                # chat's tools run, and `api_chat_slot_create` already
                # prefers it over the workspace default — an agent pick must
                # not silently undo it. Resolved through the SAME helper as
                # the create path, which walks the parent_id chain (so a
                # project inherited from an ancestor folder counts too) and
                # RE-VALIDATES the stored path instead of trusting
                # folders.json: a directory recorded there can since have
                # been moved, or become sensitive, and this value becomes
                # the agent subprocess's cwd. Off the loop, as the helper's
                # docstring requires (realpath/isdir priming).
                folder_project = ""
                if slot.folder_id:
                    try:
                        # REVALIDATED against the id the snapshot was taken
                        # for. `read_folders` and the off-loop resolve are two
                        # awaits, and a concurrent assignment can file this
                        # slot into a folder CREATED after the snapshot -- whose
                        # id is then absent from it, resolving to nothing and
                        # committing the workspace default as this chat's
                        # directory. One retry is enough for an assignment that
                        # has already landed; a slot being reassigned faster
                        # than that has no stable answer to commit, so it keeps
                        # the documented fall-through.
                        folder_error: str | None = ""
                        for _ in range(2):
                            folder_id_at_read = slot.folder_id
                            if not folder_id_at_read:
                                break
                            folder_snapshot = await state.read_folders(
                                lambda folders: [dict(folder) for folder in folders]
                            )
                            folder_project, folder_error = (
                                await resolve_folder_project_dir_off_loop(
                                    folder_snapshot, folder_id_at_read
                                )
                            )
                            if slot.folder_id == folder_id_at_read:
                                break
                            # Reassigned mid-resolve: what came back describes a
                            # folder other than the one this slot now holds, so
                            # it is discarded rather than committed.
                            folder_project, folder_error = "", ""
                        if folder_error:
                            # Deliberately NOT the create path's 400: that
                            # validator also rejects a directory that no
                            # longer exists, so failing the request here
                            # would make the agent permanently unswitchable
                            # for any folder whose project was moved or
                            # deleted. Fall through to the workspace default.
                            logger.warning(
                                "Slot %s folder project unusable (%s); "
                                "falling back to the workspace default",
                                name,
                                folder_error,
                            )
                            folder_project = ""
                    except Exception:
                        # Same fall-through for an unreadable or corrupt
                        # folder store: letting it reach the outer handler
                        # would leave the workspace advanced with the
                        # project stale — a half-applied switch.
                        logger.warning(
                            "Failed to resolve folder project for slot %s", name, exc_info=True
                        )
                        folder_project = ""
                if folder_project:
                    new_project = folder_project
                elif ws_name not in ("default", cfg.default_workspace):
                    # Only a workspace the agent RESOLVED TO DELIBERATELY may
                    # retarget the project. Two names fail that test and both
                    # have to be excluded:
                    #
                    # * the literal "default" — `_workspace_name_for_dir`
                    #   answers it both for an agent bound to no workspace and
                    #   for one naming a workspace absent from the config;
                    # * `cfg.default_workspace` — on an install that renames
                    #   its default, the resolver falls back to that NAME, so
                    #   the same "no deliberate choice" case arrives spelled
                    #   differently and a literal-only gate lets it through.
                    #
                    # Either way the agent expressed no workspace preference,
                    # and retargeting on a fallback discards the directory the
                    # user chose and runs the next turn's tools elsewhere.
                    new_project = default_project_dir(ws_name)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.warning("Failed to resolve agent bindings for %r", agent_name, exc_info=True)

        if agent_kind and not assignment_resolved:
            # A stated namespace never falls back to whoever answers by default.
            return web.json_response(
                {
                    "error": "the selected agent choice is not available",
                    "code": "agent_choice_unavailable",
                },
                status=409,
            )

        if not assignment_resolved and prior_selection is not None:
            # A failed lookup cannot commit a name while retaining a different
            # protected selection. Leave the established conversation usable.
            from kiro_crew.dashboard.handlers.memory import _store_unavailable_response
            from kiro_crew.memory_stores import UnknownMemoryStore

            return _store_unavailable_response(
                slot.memory_store, UnknownMemoryStore("Conversation agent selection is unavailable")
            )

        # Publish the selected name and its resolved namespace together in one
        # no-await section. Resolution may yield while discovering project
        # agents, so publishing the name before it finishes lets a sender see a
        # new name beside the previous namespace. A sender during resolution
        # instead keeps using the complete old selection; the busy re-probe and
        # reset below either refuse that overlap or retire its old session.
        #
        # The two tokens also form one rollback ownership claim. Any concurrent
        # writer replaces at least the field it owns, including a same-value
        # write, so rollback never erases that later selection.
        #
        # Compare-and-set against the pre-resolution baseline BEFORE the commit,
        # the same guard the derived fields below apply to their pre_await_*
        # snapshots. The resolution awaits above yield the event loop, and the
        # unlocked `/v1/chat` openai_compat path (and the in-turn directive
        # writers) can set `slot.agent`/`slot.agent_kind` and dispatch a turn in
        # that window. Committing the tokens here would overwrite that accepted
        # selection, and because no await separates the commit from the
        # `slot.agent is not committed_agent` rebind check below, that check can
        # never see the overwrite — the busy re-probe would then roll back to
        # `prior_agent`, erasing a binding a running turn already chose. Refuse
        # instead, leaving the concurrent selection in place (the pre-move
        # behaviour, which committed before resolving and so returned 409 here).
        if slot.agent is not prior_agent or slot.agent_kind is not prior_agent_kind:
            return web.json_response(
                {"error": "slot changed during agent resolution", "code": "session_rebound"},
                status=409,
            )
        # The Crew Mode lock, read again in this same no-await window: the check
        # above ran before agent resolution, and a send that lands while resolution
        # awaits (a slash command completes without either switch lock) gives an
        # empty root its first user message, which is what locks it.
        locked = _crew_mode_lock_refusal(slot, agent_name, agent_kind, caller, transcript_has_user)
        if locked is not None:
            return locked
        # The channel pin, read again in this no-await window with the resolved
        # namespace: a link made while resolution awaited must hold too.
        pinned = _channel_pin_refusal(slot, agent_name, new_agent_kind)
        if pinned is not None:
            return pinned
        # The caller's own gates, at the commit: nothing above re-checks them.
        if caller.still_permitted is not None and not caller.still_permitted():
            return web.json_response(
                {"error": "the caller is no longer permitted", "code": "caller_not_permitted"},
                status=403,
            )
        slot.agent = _CommitToken(agent_name)
        slot.agent_kind = _CommitToken(new_agent_kind)
        committed_agent = slot.agent
        committed_agent_kind = slot.agent_kind
        # Crew Mode turning on stamps the agent it turned on with, so the chat stays
        # in Crew Mode on that conductor after ``agent.crew_mode_agent`` changes. A
        # re-pick of the stamped agent keeps it; any other pick clears it.
        from kiro_crew import crew_mode

        prior_crew_stamp = getattr(slot, crew_mode.STAMP_FIELD, "") or ""
        new_crew_stamp = crew_mode.stamp_for_switch(agent_name, new_agent_kind) or (
            prior_crew_stamp if agent_name == prior_crew_stamp else ""
        )
        if caller.crew_mode_migration and not prior_crew_stamp:
            # The migration moves a conductor chat from before Crew Mode had a
            # switch; it turns nothing on, so the chat keeps its folders and its
            # History the way it had them. A stamped root's stamp follows the move.
            new_crew_stamp = ""
        slot.crew_mode_agent = new_crew_stamp
        # Counted below, once the switch has committed: Crew Mode turning on is a
        # move from an agent that is not a conductor onto one.
        # The migration moving a root between conductors turns nothing on, even when
        # the conductor it leaves is absent from the config.
        crew_turned_on = (
            bool(new_crew_stamp)
            and not caller.crew_mode_migration
            and prior_agent not in crew_mode.conductor_agents()
            and str(prior_agent or "") != prior_crew_stamp
        )
        # The metadata line carries the stamp only when this switch moves one, so a
        # chat that never turned Crew Mode on keeps the line it had.
        crew_stamp_moves = bool(new_crew_stamp or prior_crew_stamp)
        # The resolved namespace decides, not the request's spelling alone: a
        # name-only pick can still change member/template (the member lookup
        # answered by the shared template, or the reverse), which is a rebind
        # even though the name stood still. Both commits see the resolved kind,
        # so both the decision and the rollback below are made here.
        agent_changed = agent_name != prior_agent or (
            new_agent_kind != "" and prior_agent_kind != "" and new_agent_kind != prior_agent_kind
        )
        prior_fallback_candidate_idx = slot._fallback_candidate_idx
        prior_fallback_walked = slot._fallback_walked
        prior_active_fallback_model = slot._active_fallback_model
        prior_fallback_primary_model = slot._fallback_primary_model
        prior_fallback_slot_model = slot._fallback_slot_model
        prior_fallback_pick_gen = slot._fallback_pick_gen
        committed_active_fallback_model: str | None = None
        if agent_changed:
            # Fallback recovery is tied to the provider that serves this agent,
            # so a stale walk must not resume on the replacement session. The
            # pin is deliberately kept (see clear_slot_model_binding).
            clear_slot_model_binding(slot)
            committed_active_fallback_model = slot._active_fallback_model

        # Derived fields commit BEFORE the reset too, compare-and-set against
        # the pre-await baseline: a send landing during the reset teardown
        # cold-starts the replacement session from the slot's CURRENT
        # bindings, so the full new binding TRIPLE must already be visible or
        # the new agent's session starts in the OLD project and its tools run
        # in the wrong repository. The write-side CAS still protects a
        # concurrent explicit pick that landed during the resolution awaits
        # above; the committed values are identity tokens so the ROLLBACK can
        # prove ownership — a value compare there would erase a concurrent
        # same-value write (the in-turn set_project directive can write the
        # very project this handler derived).
        committed_workspace: str | None = None
        committed_project: str | None = None
        committed_memory_store: str | None = None
        if slot.workspace == pre_await_workspace:
            slot.workspace = _CommitToken(new_workspace)
            committed_workspace = slot.workspace
        if slot.project == pre_await_project:
            slot.project = _CommitToken(new_project)
            committed_project = slot.project
        # The store is the THIRD field of that binding, and leaving it behind
        # splits the slot in half: the turn resolves its store fresh from the new
        # agent's bindings while the consolidator writes to the store recorded at
        # birth, so a switched slot READS the new agent's memory and WRITES the old
        # agent's. No error on either side. Same commit-token CAS as the two
        # above, so the rollback below unwinds the store with the binding it
        # belongs to rather than leaving the slot half-switched.
        if slot.memory_store == pre_await_memory_store:
            slot.memory_store = _CommitToken(new_memory_store)
            committed_memory_store = slot.memory_store

        # Reset session so the next message uses the new agent.
        logger.info(
            "Slot %s agent switched to %r, resetting session", name, agent_name or "kirocrew"
        )

        def _rollback_switch() -> None:
            """Unwind this request's commit — only the values still OURS.

            EVERY field is unwound on IDENTITY of its commit token, never
            value equality: unlocked writers (the in-turn /agent and
            set_project directives in chat_runner, members, openai_compat)
            can write the SAME text during this handler's awaits — the
            in-turn set_project directive can legitimately write the very
            project this handler derived — and a value compare-and-set would
            erase that successful concurrent write. Any write replaces the
            token object, so an identity match proves the field is still
            this commit's; a field this request never committed (the
            write-side CAS lost) has a None token and is never touched.

            ``slot.model`` is NOT part of the commit at all: the pin is kept by
            design, so a rollback leaves it alone either way. The fallback walk
            the commit reset is unwound here instead, on the same ownership
            test — a refused switch that keeps the reset has changed something
            while reporting failure.
            """
            if slot.agent is committed_agent and slot.agent_kind is committed_agent_kind:
                slot.agent = prior_agent
                slot.agent_kind = prior_agent_kind
                slot.crew_mode_agent = prior_crew_stamp
                if (
                    committed_active_fallback_model is not None
                    and slot._active_fallback_model is committed_active_fallback_model
                ):
                    slot._fallback_candidate_idx = prior_fallback_candidate_idx
                    slot._fallback_walked = prior_fallback_walked
                    slot._active_fallback_model = prior_active_fallback_model
                    slot._fallback_primary_model = prior_fallback_primary_model
                    slot._fallback_slot_model = prior_fallback_slot_model
                    slot._fallback_pick_gen = prior_fallback_pick_gen
            if committed_workspace is not None and slot.workspace is committed_workspace:
                slot.workspace = pre_await_workspace
            if committed_project is not None:
                from kiro_crew.dashboard.transcript_binding import rollback_project

                rollback_project(slot, committed_project, pre_await_project)
            if committed_memory_store is not None and slot.memory_store is committed_memory_store:
                slot.memory_store = pre_await_memory_store
            # Re-mark unconditionally: the periodic flush writes a slot's
            # metadata line only while _dirty is set, so without this a
            # rollback that follows a persisted provisional binding leaves
            # the rejected values on disk across a restart.
            slot._dirty = True

        if (
            state._slots.get(slot.key) is not slot
            or effective_session_key(slot) != session_key
            or slot.agent is not committed_agent
        ):
            _rollback_switch()
            return web.json_response(
                {"error": "slot changed during agent resolution", "code": "session_rebound"},
                status=409,
            )

        # Children guard, shared with reload/model: the reset tears down the
        # runtime attached sub-agents run on, so a parent that is idle but
        # still has children must refuse rather than discard their work.
        # A cancel (the migration's task, a dropped request) landing in any await
        # between the commit and the metadata write unwinds the commit, so a slot is
        # never left on the new agent with nothing reset and nothing persisted.
        try:
            children_409 = await _subagents_attached_response(
                state, slot, session_key, "slot_agent"
            )
        except asyncio.CancelledError:
            _rollback_switch()
            raise
        if children_409 is not None:
            _rollback_switch()
            return children_409
        # Last-instant re-probe in a NO-AWAIT window before the teardown (the
        # model template's rule at its own reset site): the pre-commit check
        # above is separated from this point by the resolution warm-up and
        # the children probe awaits, so a turn — a channel message on the
        # linked session, or a sibling alias cold-starting on it — may have
        # started since it ran. Same predicate as the pre-commit check
        # (_switch_target_busy), so the sibling window it closes there is
        # closed here too. Message dispatch does not take slot._lock, so this
        # fast path plus the atomic skip_if_busy decline below are what keep
        # the teardown off a streaming turn.
        recheck = state.sessions.get_provider(session_key)
        if _switch_target_busy(state, slot, session_key, recheck, own_turn=caller.own_turn):
            _rollback_switch()
            return web.json_response(
                {"error": "a turn is in flight", "code": "turn_in_flight"}, status=409
            )
        teardown_incomplete = False
        from kiro_crew.agent_sdk.background_tasks import provider_running_jobs

        def _runs_jobs() -> bool:
            # Read in the reset's pop lock hold: a job recorded after every check
            # above, while the reset waited for that lock, still declines it.
            return provider_running_jobs(state.sessions.get_provider(session_key)) > 0

        reset_ok = True
        # The switch is COMMITTED already (slot.agent above), so a POST-POP
        # teardown raise is answered as a success with a degraded-teardown
        # warning — but only once the helper has verified the raise came
        # AFTER the session pop. A PRE-POP raise means the old session
        # survives on the old binding, so the helper propagates it and this
        # request rolls the commit back and answers 500 instead of a false
        # success. The helper resets with skip_if_busy=True, which keeps this
        # handler's decline ladder
        # below: SessionManager.reset evaluates busyness atomically with the
        # session pop, so a turn that slipped into the microsecond residue
        # after the re-check above is declined (reset_ok False) instead of
        # torn down mid-stream. The helper's None verdict marks the degraded
        # post-pop teardown; a bool verdict is the reset outcome the ladder
        # reads.
        # The Crew Mode migration's switch moves a root onto a new conductor.
        switch_kind = "conductor" if caller.crew_mode_migration else "agent"
        # Read before the reset, so the switch span recorded at the commit point
        # below names the session this reset tears down, not a successor's.
        from kiro_crew.dashboard.trace_binding import registry_key
        from kiro_crew.tracing import sessions as trace_sessions

        traced_key = registry_key(state.sessions, session_key)
        torn_down = trace_sessions.current(traced_key)
        try:
            reset_verdict = await _reset_slot_session_or_warn(
                state,
                slot,
                session_key,
                switch_kind=switch_kind,
                refuse_if=_runs_jobs,
                record_switch=False,
            )
        except BaseException:
            # The identity probe proved the pop never happened: the old
            # session is still alive on the old binding, so the committed
            # values describe a switch that did not take — and the acting tab
            # keeps its OLD store value on the 500, so leaving them would
            # split server state from every client. Roll back the commit
            # (identity-scoped, so a concurrent explicit pick that landed
            # during the raising await keeps its win) and re-push so clients
            # and persisted state land on the rolled-back truth, then let the
            # raise escape as a 500.
            _rollback_switch()
            state.push_slots_update()
            raise
        if reset_verdict is None:
            teardown_incomplete = True
        else:
            reset_ok = reset_verdict
        if not reset_ok and not teardown_incomplete:
            # Disambiguate the decline FAIL-CLOSED, the workspace handler's
            # template: a live provider mid-turn → roll back and 409; a live
            # IDLE session that declined (its turn ended before this re-read)
            # is always safe to tear down, so retry once; a second decline
            # means another turn is genuinely racing. No live provider means
            # there was nothing to tear down — the next message cold-starts
            # under the new binding, which is what the reset would arrange.
            busy_provider = state.sessions.get_provider(session_key)
            jobs_409 = _background_jobs_response(busy_provider)
            if jobs_409 is not None:
                # The reset declined on a job recorded after the check above.
                _rollback_switch()
                return jobs_409
            if isinstance(busy_provider, LLMProvider):
                if busy_provider.has_active_turn():
                    _rollback_switch()
                    return web.json_response(
                        {"error": "a turn is in flight", "code": "turn_in_flight"}, status=409
                    )
                # Retry through the same probing helper: a pre-pop raise on
                # the retry propagates (roll back + 500) exactly as the first
                # attempt, and a post-pop raise becomes the committed 200 +
                # warning. Left as a bare _reset_slot_session the retry would
                # answer a false success on a pre-pop raise, the divergence
                # the first-attempt guard prevents.
                try:
                    reset_verdict = await _reset_slot_session_or_warn(
                        state,
                        slot,
                        session_key,
                        switch_kind=switch_kind,
                        refuse_if=_runs_jobs,
                        record_switch=False,
                    )
                except BaseException:
                    _rollback_switch()
                    state.push_slots_update()
                    raise
                if reset_verdict is None:
                    teardown_incomplete = True
                else:
                    reset_ok = reset_verdict
                if not reset_ok and not teardown_incomplete:
                    jobs_409 = _background_jobs_response(state.sessions.get_provider(session_key))
                    if jobs_409 is not None:
                        _rollback_switch()
                        return jobs_409
                if (
                    not reset_ok
                    and not teardown_incomplete
                    and state.sessions.get_provider(session_key) is not None
                ):
                    _rollback_switch()
                    return web.json_response(
                        {"error": "a turn is in flight", "code": "turn_in_flight"}, status=409
                    )

        if effective_session_key(slot) != session_key:
            # The slot was bound to a different session while the resolution
            # warm-up or the reset awaited (a cron/workflow slot gets linked
            # when its first result is injected): the session this request
            # tore down is not the slot's any more, so the committed binding
            # would describe a session that never saw the switch. The
            # teardown itself was harmless (that session was idle and no
            # longer bound); roll back the commit and answer the same 409 the
            # model and workspace handlers use. Checked BEFORE the metadata
            # write below so a rolled-back agent is never persisted for
            # restart.
            _rollback_switch()
            return web.json_response(
                {"error": "slot session was rebound during the switch", "code": "session_rebound"},
                status=409,
            )

        # Persist the new agent so the session resumes under the correct
        # agent after a gateway restart. INSIDE the lock: two racing switches
        # otherwise interleave their metadata writes, and a stalled earlier
        # write finishing last would restore the older agent on restart.
        # Deliberately ``transcript_key``, NOT ``session_key``: this names
        # the slot's TRANSCRIPT (the .jsonl the restart scan reads), not the
        # live session the reset above addressed — the same history-vs-session
        # split ``_cancel_target`` documents.
        conversation_log = state.conversation_log if not slot.is_restricted else None
        if conversation_log:

            async def _rollback_history_selection() -> None:
                _rollback_switch()
                try:
                    await drained_to_thread(
                        conversation_log.update_metadata,  # type: ignore[union-attr]
                        transcript_key,
                        {
                            "agent": str(slot.agent),
                            "agent_kind": slot.agent_kind,
                            **(
                                {"crew_mode_agent": str(slot.crew_mode_agent or "")}
                                if crew_stamp_moves
                                else {}
                            ),
                        },
                    )
                except Exception:
                    logger.warning(
                        "Failed to restore agent metadata for slot %s", name, exc_info=True
                    )
                finally:
                    _forget_slack_thread_agent()
                    state.push_slots_update()

            try:
                # update_metadata enters _locked (flock + os.close); those are
                # blocking-on-loop-prohibited, so offload to a worker thread rather
                # than run them on the event loop (a wedged peer must never freeze
                # chat/WS/heartbeat).
                await drained_to_thread(
                    conversation_log.update_metadata,
                    transcript_key,
                    {
                        "agent": agent_name,
                        "agent_kind": new_agent_kind,
                        **(
                            {"crew_mode_agent": str(slot.crew_mode_agent or "")}
                            if crew_stamp_moves
                            else {}
                        ),
                    },
                )
            except asyncio.CancelledError:
                # Drain the writer before restoring history, and retain both
                # switch locks until restoration settles.
                await _rollback_history_selection()
                raise
            except Exception:
                logger.warning("Failed to persist agent for slot %s", name, exc_info=True)
                await _rollback_history_selection()
                return web.json_response(
                    {
                        "error": "Could not save the agent selection. Try again.",
                        "code": "history_unavailable",
                    },
                    status=503,
                )

        # The object that holds this switch's choice. An unlocked writer
        # (openai_compat) can store the same name as a new object; that is still
        # this choice. One identity for every re-check below: the selection
        # guards, the owner pick and the member grant all compare against it.
        held_agent = (
            slot.agent
            if slot.agent == committed_agent and slot.agent_kind == committed_agent_kind
            else committed_agent
        )
        if effective_session_key(slot) != session_key:
            # A binding can land during the metadata await too — the rebound
            # guard above ran BEFORE that await, so it must be re-validated
            # after the last await inside the lock or a workflow binding
            # landing there gets a 200 while the linked session keeps the old
            # agent. Roll back the commit AND the metadata just persisted:
            # the 409 tells the caller nothing changed, so the transcript
            # metadata must agree. Restoring ``slot.agent`` (post-rollback)
            # rather than ``prior_agent`` is deliberate — if a concurrent
            # writer took ownership during the awaits, its value is the
            # truthful current one. The metadata is transcript-scoped and
            # binding-independent, so its restore needs no further re-check.
            _rollback_switch()
            if state.conversation_log and not slot.is_restricted:
                try:
                    await drained_to_thread(
                        state.conversation_log.update_metadata,
                        transcript_key,
                        {
                            "agent": str(slot.agent),
                            "agent_kind": slot.agent_kind,
                            **(
                                {"crew_mode_agent": str(slot.crew_mode_agent or "")}
                                if crew_stamp_moves
                                else {}
                            ),
                        },
                    )
                except Exception:
                    logger.warning(
                        "Failed to restore agent metadata for slot %s", name, exc_info=True
                    )
            _forget_slack_thread_agent()
            return web.json_response(
                {"error": "slot session was rebound during the switch", "code": "session_rebound"},
                status=409,
            )

        async def _guarded_selection(
            held: Any, held_name: str, held_bindings: Any, *, raced: bool
        ) -> Any:
            """Run the member guards, then record the selection for ``held``.

            One guard sequence for the owner's choice and for a different agent
            that won the race: nothing durable is written unless every guard
            passes, and each await is followed by the slot/session re-check
            against the same ``held`` identity.
            """
            from kiro_crew.execution_context import read_session_execution

            def _still_held() -> bool:
                return (
                    state._slots.get(slot.key) is slot
                    and slot.agent is held
                    and effective_session_key(slot) == session_key
                )

            # Validate the old conversation BEFORE publishing its new
            # canonical identity; otherwise that publication would conceal
            # template history from the member-selection guard.
            selected_memory = cfg.memory_stores.get(held_bindings.memory_store_name)
            initial_execution = await asyncio.to_thread(read_session_execution, session_key)
            if raced and initial_execution is not None and initial_execution.member_id is not None:
                # The conversation belongs to its member: another agent's win
                # does not move it (the owner's pick is refused up front).
                raise _MemberMemoryRequiresNewConversation(
                    "This conversation belongs to its original member."
                )
            changed_member = initial_execution is None or initial_execution.member_id != getattr(
                selected_memory, "owner_member_id", None
            )
            if (
                selected_memory is not None
                and selected_memory.memory_version == 2
                and changed_member
            ):
                if raced and await caller.require_owner("chat.slot_agent") is not None:
                    raise PermissionError("member memory needs the owner")
                if slot.messages:
                    raise _MemberMemoryRequiresNewConversation(
                        "Open a new conversation to use this bot's memory."
                    )
                await release_prewarmed_session(state, session_key, held_name, cfg)
                await pin_private_agent_store(
                    state,
                    session_key,
                    held_name,
                    cfg,
                    memory_mode=slot.memory_mode,
                    validate_only=True,
                )
                if not _still_held() or slot.messages:
                    raise ValueError("The conversation changed during member selection.")
            return await _record_explicit_agent_selection(
                session_key,
                held_name,
                held_bindings,
                config=cfg,
                memory_mode=slot.memory_mode,
                app=slot._app or "",
            )

        # The durable selection this switch committed, with the agent object it
        # was recorded for: what a Slack thread hydrating from the transcript
        # would run, so the live thread entry below is published from it.
        thread_selection: tuple[Any, Any] | None = None
        if slot.agent is not held_agent:
            # A different agent won the race and keeps its write; this answer
            # stays 200. Its durable selection is recorded only when the same
            # guards the owner's choice runs all pass, and names the agent the
            # slot holds now, so the record never names an agent the slot is not
            # running. A refusal writes nothing durable.
            raced_agent = slot.agent
            raced_name = str(raced_agent or "")
            raced_change = None
            try:
                raced_bindings = await asyncio.to_thread(
                    resolve_agent_bindings,
                    cfg,
                    raced_name,
                    slot.project or None,
                    validate_memory_files=False,
                    selection_kind=str(slot.agent_kind or ""),
                )
                if raced_bindings.requested_resolved:
                    raced_change = await _guarded_selection(
                        raced_agent, raced_name, raced_bindings, raced=True
                    )
                    if (
                        state._slots.get(slot.key) is not slot
                        or slot.agent is not raced_agent
                        or effective_session_key(slot) != session_key
                    ):
                        await drained_to_thread(restore_agent_selection, session_key, raced_change)
                    else:
                        thread_selection = (raced_agent, raced_change)
                        if state.conversation_log and not slot.is_restricted:
                            await drained_to_thread(
                                state.conversation_log.update_metadata,
                                transcript_key,
                                {"agent": raced_name, "agent_kind": str(slot.agent_kind or "")},
                            )
            except asyncio.CancelledError:
                if raced_change is not None:
                    await drained_to_thread(restore_agent_selection, session_key, raced_change)
                raise
            except Exception:
                logger.warning(
                    "Left the agent selection of slot %s unrecorded for %r",
                    name,
                    raced_name,
                    exc_info=True,
                )
        # Every authorized choice must update both durable records. Only an
        # owner choice can also admit an unbound restored member.
        elif assignment_resolved:
            selection_change = None
            selection_error = None

            async def _rollback_owner_selection() -> None:
                _rollback_switch()
                try:
                    await drained_to_thread(restore_agent_selection, session_key, selection_change)
                finally:
                    # The protected drain may re-raise cancellation. History
                    # must still settle before the slot/session locks release.
                    try:
                        if state.conversation_log and not slot.is_restricted:
                            await drained_to_thread(
                                state.conversation_log.update_metadata,
                                transcript_key,
                                {
                                    "agent": str(slot.agent),
                                    "agent_kind": slot.agent_kind,
                                    **(
                                        {"crew_mode_agent": str(slot.crew_mode_agent or "")}
                                        if crew_stamp_moves
                                        else {}
                                    ),
                                },
                            )
                    finally:
                        _forget_slack_thread_agent()

            try:
                selection_change = await _guarded_selection(
                    held_agent, agent_name, bindings, raced=False
                )
            except asyncio.CancelledError:
                await _rollback_owner_selection()
                raise
            except Exception as exc:
                selection_error = exc
            if selection_error is not None or (
                state._slots.get(slot.key) is not slot
                or slot.agent is not held_agent
                or effective_session_key(slot) != session_key
            ):
                await _rollback_owner_selection()
                if selection_error is not None:
                    if isinstance(selection_error, _MemberMemoryRequiresNewConversation):
                        # Not a store fault: this conversation already has history,
                        # so its memory binding cannot move to a member's private
                        # store in place. Name the boundary the user can act on.
                        return web.json_response(
                            {
                                "error": str(selection_error),
                                "code": "member_memory_requires_new_conversation",
                            },
                            status=409,
                        )
                    from kiro_crew.dashboard.handlers.memory import _store_unavailable_response

                    return _store_unavailable_response(slot.memory_store, selection_error)
                return web.json_response(
                    {
                        "error": "Could not save the agent selection. Try again.",
                        "code": "session_rebound",
                    },
                    status=409,
                )
            # A non-owner choice preserves the recorded session assignment.
            slot._memory_assignment_from_history = not owner_request
            thread_selection = (held_agent, selection_change)

        owner_pick = slot.agent is held_agent and assignment_resolved and caller.owner
        if owner_pick:
            slot._memory_assignment_from_history = False

        # Menu grants are for an EMPTY plain dashboard chat only. Channel,
        # cron and workflow alias tabs are excluded: an injector can set their
        # linked_session_key without the slot lock, and they carry native
        # context the pin helper refuses. With this gate, pin_key is the slot's
        # own transcript key, which nothing rebinds. The helper verifies the
        # transcript is empty before capturing member context; V1 picks pass
        # through without a grant.
        if (
            owner_pick
            and agent_name
            # A shared-template pick has no member memory to grant, even when
            # a member of the same name exists.
            and agent_kind != "template"
            and not slot.messages
            and not slot.linked_session_key
            and not slot.channel_origin
        ):
            pin_key = session_key

            async def _unwind_pin_failure() -> None:
                # A failed grant must restore the protected selection as well
                # as the slot and transcript, before either switch lock releases.
                try:
                    await _rollback_owner_selection()
                finally:
                    state.push_slots_update()

            if (
                state._slots.get(slot.key) is slot
                and slot.agent is held_agent
                and effective_session_key(slot) == pin_key
                and not slot.messages
            ):
                try:
                    # Off the loop: the create path loads it the same way, and
                    # the in-handler load above is not guaranteed to have run.
                    pin_cfg = await asyncio.to_thread(KiroCrewConfig.load)
                    # The reset above tore this slot's session down but kept its
                    # resume pointer, and a new chat is pre-warmed while it is
                    # still on the default agent. Drop that pointer for a
                    # private pick, or the pin reads it as V1 context and
                    # refuses a chat with no messages in it. Re-checked after
                    # the awaits below for the same reason the pin is.
                    await release_prewarmed_session(state, pin_key, agent_name, pin_cfg)
                    if (
                        state._slots.get(slot.key) is not slot
                        or slot.agent is not held_agent
                        or effective_session_key(slot) != pin_key
                        or slot.messages
                    ):
                        await _unwind_pin_failure()
                        return web.json_response(
                            {
                                "error": "slot changed during member assignment",
                                "code": "session_rebound",
                            },
                            status=409,
                        )
                    assigned_store = await pin_private_agent_store(
                        state, pin_key, agent_name, pin_cfg, memory_mode=slot.memory_mode
                    )
                except Exception as exc:
                    from kiro_crew.dashboard.handlers.memory import _store_unavailable_response

                    await _unwind_pin_failure()
                    return _store_unavailable_response(slot.memory_store, exc)
                # Agent committed: a raced message uses the new agent and confirms its grant.
                if assigned_store and (
                    state._slots.get(slot.key) is not slot or slot.agent is not held_agent
                ):
                    # No unwind: the owner's grant on this slot's own key is valid and immutable.
                    return web.json_response(
                        {
                            "error": "slot changed during member assignment",
                            "code": "session_rebound",
                        },
                        status=409,
                    )
                if assigned_store and slot.memory_store != assigned_store:
                    slot.memory_store = assigned_store

        # A channel-born Slack tab's next Slack message starts the session the
        # reset tore down, on the agent Slack keeps for the thread, not on
        # ``slot.agent``. Hand Slack the agent the slot holds now (a raced
        # writer's win included), with no await since the last re-check. The
        # name is the one hydration reads back from the transcript: the
        # committed execution record's template (a crewmate alias is not an
        # agent the runtime can launch), else the bare name when no record
        # was written for the agent the slot holds.
        if (
            slot.channel_origin
            and session_key.startswith("slack:")
            and state._slots.get(slot.key) is slot
            and effective_session_key(slot) == session_key
        ):
            from kiro_crew.execution_context import EXECUTION_CONTEXT_KEY
            from kiro_crew.messaging.session_resume import session_agent_from_metadata
            from kiro_crew.slack.handler import adopt_dashboard_thread_agent

            thread_agent = str(slot.agent or "")
            if thread_selection is not None and thread_selection[0] is slot.agent:
                change = thread_selection[1]
                if change is not None:
                    # The record as the metadata line carries it, so the name is
                    # the one hydration's own reader returns.
                    recorded = {EXECUTION_CONTEXT_KEY: change.published}
                    thread_agent = session_agent_from_metadata(recorded) or thread_agent
            adopt_dashboard_thread_agent(session_key, thread_agent)

        # Past the last rollback point: the reset's switch span is true now. A
        # re-pick of the bound agent keeps only its reset span.
        if (reset_ok or teardown_incomplete) and agent_changed:
            trace_sessions.switched(traced_key, switch_kind, generation=torn_down)
        # The switch is committed and the session reset: mark the boundary in
        # the transcript, still inside both locks. A re-pick of the bound agent
        # changes nothing the row could name, so it appends none.
        if caller.notice and agent_changed:
            await _append_session_switch_notice(slot, "agent", agent_name)
    # Crew Mode is a chat on the conductor TEMPLATE. Landing on it puts the work-ledger
    # board on a ROOT session's own page (its side panel Overview), so the board lives
    # there and the per-turn [DASHBOARD] block names it. Only a page nothing was adopted
    # on yet; leaving the conductor changes nothing on the page.
    from kiro_crew.dashboard_agentic import adopt_crew_mode_board_on_switch

    if crew_turned_on:
        from kiro_crew import crew_mode as _cm
        from kiro_crew.metrics import crew_mode as crew_mode_metrics

        crew_mode_metrics.record_turned_on("switch", repeat=bool(_cm.known_roots() - {slot.key}))
    # The migration moving a chat that never turned Crew Mode on changes nothing on
    # its page either; a stamped root's move keeps the board it has (nothing is
    # adopted over a page already chosen).
    if not (caller.crew_mode_migration and not prior_crew_stamp):
        await adopt_crew_mode_board_on_switch(slot, agent_name, state)
    # The reset destroyed any eagerly created session; picking an agent is
    # itself a strong first-message intent signal (it also resets the
    # project), so re-arm the speculative spawn for the new bindings. The reset
    # keeps the resume sid of a chat with history, so that spawn opts into the
    # resume prefetch; it would otherwise be refused and the next message would
    # wait on the session/load. Only for a sid the map still resumes (the same
    # on-loop lookup get_or_create makes): an unused prewarm's sid is dropped by
    # the reset, and a new chat has none, so both keep the fresh spawn a resume
    # prefetch would refuse. Not after an incomplete teardown, whose old process
    # may still hold the conversation.
    retained = not teardown_incomplete and bool(state.sessions.resumable_sid(session_key))
    schedule_eager_spawn(
        state,
        slot,
        allow_resume=retained,
        start_priority=person_priority(caller.owner),
    )
    # On a chat with no row the welcome page shows the new agent's greeting, and
    # the pick writes none there (the boundary notice above is withheld).
    from kiro_crew.dashboard.agent_welcome import refresh_welcome_preview

    await refresh_welcome_preview(state, slot)
    state.push_slots_update()
    # The acting tab writes this answer into its store, even after a slots frame
    # from a newer switch that committed while this one awaited (the greeting read
    # above runs after both locks are released). So the answer is read from the
    # slot here, after the last await and with none between the reads: the agent,
    # namespace and workspace the slot holds now, as one binding. A slot replaced
    # under this name meanwhile answers the 404 a missing one gets, so the tab
    # never writes this binding over the new slot's row.
    if state._slots.get(name) is not slot:
        return slot_not_found()
    resp_body: dict = {
        "ok": True,
        "agent": slot.agent or "",
        "agent_kind": slot.agent_kind,
        "workspace": slot.workspace or "default",
    }
    if teardown_incomplete:
        # Advisory only — the switch itself succeeded and the response
        # carries the committed state the acting tab writes optimistically.
        resp_body["warning"] = _TEARDOWN_INCOMPLETE_WARNING
    return web.json_response(resp_body)
