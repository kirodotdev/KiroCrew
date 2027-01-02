"""The relaunch transactions: reload (``reload_slot_session``), the workspace change and
the project change.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING

from aiohttp import web

from kiro_crew.start_priority import StartPriority

if TYPE_CHECKING:
    from kiro_crew.dashboard.chat_handlers import (
        _SESSION_RELOAD_NOTICE,
        _TEARDOWN_INCOMPLETE_WARNING,
        SESSION_RELOAD_DEFERRED_TEXT,
        SESSION_RELOAD_KIND,
        SESSION_RELOAD_READY_TEXT,
        AcpProvider,
        DashboardState,
        LLMProvider,
        _app_cancel_denied,
        _append_session_switch_notice,
        _background_jobs_response,
        _ChatSlot,
        _CommitToken,
        _configured_backend_for_slot,
        _reset_slot_session,
        _reset_slot_session_or_warn,
        _save_recent_project,
        _slot_not_found,
        _slot_replaced_while_queued,
        _slot_switch_session_lock,
        _subagents_attached_response,
        _switch_target_busy,
        _test_interleave,
        default_project_dir,
        deny_app_slot_access,
        effective_session_key,
        is_sensitive_canonical_path,
        is_system_notice,
        logger,
        owner_start_priority,
        read_bounded_json,
        relay_archive_refusal,
        row_mid,
        schedule_eager_spawn,
        sel,
        session_reload_failed_notice,
        slot_not_found,
        voice_runtime_workspace_conflict,
    )


async def api_chat_slot_reload(request: web.Request) -> web.Response:
    """POST /api/chat/slots/{slot}/reload -- relaunch the slot's agent process.

    A live agent process mounts its MCP servers and builds its tool table once,
    at session-init time; config that changes afterwards (a newly added MCP
    server, an env or agent-spec fix) never reaches it. Reload is the in-place
    remedy: tear the process down exactly like the agent/workspace switch
    handlers do, then eagerly re-arm the resume spawn, so the relaunched
    process re-reads its agent spec and environment and re-initializes MCP
    servers via session/load -- with the conversation preserved.

    The teardown itself is :func:`reload_slot_session`, shared with the
    session-control ``session_reload`` verb; this handler supplies the
    dashboard route's own authorization (slot identity and app isolation).
    """
    state: DashboardState = request.app["state"]
    name = request.match_info["slot"]
    slot = state._slots.get(name)
    if not slot:
        return slot_not_found()

    def _still_ours(_after_reset: bool) -> bool:
        # Re-authorize after every await: ``name`` can be recreated for a
        # DIFFERENT app while this request queued on a lock (slot removal +
        # re-registration under the same name is how a client reconnects), and
        # the stale ``slot`` object's app-isolation check would then authorize
        # this teardown against the NEW slot's session -- the same
        # cross-slot-identity gap the tags/folders/regenerate handlers close
        # with this exact re-check (e.g. chat_tags.py's ``is not slot`` guard).
        return not _slot_replaced_while_queued(state, slot, name, request, "chat.slot_reload")

    def _denied(session_key: str) -> web.Response | None:
        # App isolation, same policy as the cancel routes: reload is a
        # teardown, so an app token must own both the slot and the session the
        # teardown lands on, and a denial is indistinguishable from a missing
        # slot.
        return _app_cancel_denied(request, slot, "chat.slot_reload", session_key)

    def _busy(session_key: str) -> bool:
        # The registered provider's own view first, as this route always read
        # it (any provider object, not only an ``LLMProvider``). Then
        # ``_switch_target_busy``, the predicate the switch handlers and the
        # ``session_reload`` verb refuse with: it adds this slot's own
        # ``running`` reservation and every SIBLING alias's turn on the same
        # session. Both cover a first turn still in ``provider.start()``, which
        # has no registered provider to ask -- reloading then finds no session,
        # reports success and eagerly spawns a second start beside the one in
        # flight. The menu item is already disabled while this slot runs; this
        # makes the route agree with it. A fast path: the reset's
        # ``skip_if_busy`` stays the authority.
        provider = state.sessions.get_provider(session_key)
        if provider is not None and provider.has_active_turn():
            return True
        return _switch_target_busy(state, slot, session_key, provider)  # type: ignore[arg-type]

    return await reload_slot_session(
        state,
        slot,
        name,
        still_ours=_still_ours,
        denied=_denied,
        busy=_busy,
        notice=_SESSION_RELOAD_NOTICE,
        # The owner pressed Reload on their own tab and is about to type: the
        # respawn is a start a person waits on (rule: kiro_crew.start_priority).
        start_priority=owner_start_priority(request),
    )


async def reload_slot_session(
    state: DashboardState,
    slot: _ChatSlot,
    name: str,
    *,
    still_ours: Callable[[bool], bool],
    denied: Callable[[str], web.Response | None],
    busy: Callable[[str], bool],
    notice: str,
    after_reset_in_lock: Callable[[str], Awaitable[None]] | None = None,
    start_priority: StartPriority = StartPriority.BACKGROUND,
    refuse_if: Callable[[str], bool] | None = None,
    refuse_on_subagents: bool = True,
    wake_jobs: bool = True,
    on_respawn_ended: Callable[[Exception | None], None] | None = None,
) -> web.Response:
    """Tear down *slot*'s agent process and re-arm its resume spawn.

    The one reload teardown, shared by ``api_chat_slot_reload`` (the tab menu)
    and ``session_control.reload_target`` (the ``session_reload`` MCP verb), so
    the lock order and the re-checks below cannot drift between the two. The
    transcript is not touched: only the agent session is reset, and one notice
    row (*notice*, tagged ``SESSION_RELOAD_KIND``) is appended afterwards, then
    one more once the respawn has ended, unless a reply already followed the
    notice (``_report_reload_respawn``).
    ``start_priority`` is the respawn's (rule: ``kiro_crew.start_priority``):
    FOREGROUND only from the owner's own tab menu.

    The caller supplies its own authorization as three callbacks:

    * ``still_ours(after_reset)`` -- re-run after every await; False answers
      the byte-identical ``slot_not_found`` 404. ``after_reset`` is True only
      for the re-check that follows ``_reset_slot_session``, so a caller can
      tell "refused, nothing was torn down" from "the process is already
      gone" without inferring the phase from call order. It may also RAISE
      (the session-control verb re-runs its gate here and lets a pre-reset
      refusal propagate); the lock stack still unwinds.
    * ``denied(session_key)`` -- the teardown-target check, run once the
      session key is resolved inside both locks; a response it returns is
      returned as-is.
    * ``busy(session_key)`` -- the fast-path busy probe, refusing with
      ``turn_in_flight``.
    * ``refuse_if(session_key)`` -- optional: busy-ness the reset cannot see, read
      in its pop's lock hold; true declines that reset. Passed on only when set.

    Refused with 409 while a turn is in flight (killing an in-flight ACP
    process orphans the streaming prompt: resume refusals, empty responses)
    and while sub-agent children are attached (their shared runtime is torn
    down with the parent session -- see ``SessionManager.reset`` -- so a
    reload under a working child silently discards its work). Only the owner's
    Bot restart passes ``refuse_on_subagents=False``: it stops the children
    itself first, and one that is slow to end must not refuse it. It also passes
    ``wake_jobs=False``, since its contract starts no stopped job again, and
    *on_respawn_ended*, called as ``schedule_eager_spawn``'s ``on_ended``. The ``busy``
    check is a best-effort fast path; the authoritative guard is the reset's
    skip_if_busy, which evaluates busyness atomically with the session pop
    (see _reset_slot_session for why the unblock half of the chokepoint is
    safe even when the guard declines).
    """
    # Two locks, in the order documented at _slot_switch_session_lock:
    # slot._lock, then the session lock. The four commit-before-reset switch
    # handlers hold both across their commit-then-reset span, and reload joins
    # them so its probe-then-teardown is serialized against that span:
    # reload holds no setting to commit, but it tears the session down
    # the same way, and holding neither lock let a reload land inside a
    # switch's span -- the switch could report success on a session reload had
    # already replaced, or vice versa. An ExitStack because the session lock's
    # KEY is only known after the in-lock read below, and locking on any
    # earlier read could leave this holding the wrong session lock.
    async with contextlib.AsyncExitStack() as _stack:
        await _stack.enter_async_context(slot._lock)
        # Re-authorize after the await above. A mismatch here is
        # indistinguishable from a missing slot.
        if not still_ours(False):
            return slot_not_found()
        # The session the reload will tear down. ``effective_session_key``,
        # never ``_history_key_for``: a channel- or cron-born slot runs its
        # turns under its linked key, and the dashboard-prefixed spelling
        # names a session that never existed -- the reset would "succeed"
        # against nothing while the live process kept its stale config.
        # Resolved INSIDE slot._lock, not before it: a channel/cron rebind can
        # land while this request queues on the lock, so keying the session
        # lock on an earlier read would guard the wrong session (see
        # _slot_switch_session_lock).
        session_key = effective_session_key(slot)
        # Now serialize against every OTHER alias slot's switch on this same
        # session, keyed on the value resolved just above -- the same one the
        # probe and reset below use.
        await _stack.enter_async_context(_slot_switch_session_lock(session_key))
        # Re-authorize again: the session-lock wait above is a SECOND await
        # point (real contention when a switch on the same session holds it),
        # and a slot removal + re-registration under this name can land while
        # this request queued on THAT lock just as easily as on slot._lock
        # above. Without this, the 7396 check would guard only the first
        # await and leave the exact gap it exists to close open on the
        # second.
        if not still_ours(False):
            return slot_not_found()
        # Re-derive rather than trust the captured session_key: it names a
        # MUTABLE attribute (slot.linked_session_key), so a cron/channel
        # rebind landing on the SAME slot object during the session-lock wait
        # changes what effective_session_key(slot) resolves to without
        # tripping the identity check above. Mirrors the switch handlers'
        # own post-lock ``effective_session_key(slot) != session_key`` guard.
        if effective_session_key(slot) != session_key:
            return web.json_response(
                {"error": "slot session was rebound during the switch", "code": "session_rebound"},
                status=409,
            )
        refusal = denied(session_key)
        if refusal is not None:
            return refusal
        # Children guard, shared with api_chat_slot_continue: RUNNING children
        # die with the parent runtime, and _subagents_attached_response
        # documents why queued children and in-flight deliveries count too.
        if refuse_on_subagents:
            denied_409 = await _subagents_attached_response(state, slot, session_key, "reload")
            if denied_409 is not None:
                return denied_409
        if _test_interleave is not None:
            # Reload now holds slot._lock and _slot_switch_session_lock across
            # its probe-then-teardown, so its teardown is serialized against a
            # switch's commit-then-reset span. Suspending here holds that
            # span open across another actor's transaction so a test
            # can observe that the other actor now blocks on the session lock
            # instead of interleaving.
            await _test_interleave("reload:pre_reset")
        # Re-authorize once more before the teardown: the children probe (and
        # the test seam) above are awaits too, and a channel link, mirror or
        # slot replacement landing during them would otherwise reach
        # _reset_slot_session on authorization read before that await. This
        # is the last pre-reset check, so a refusal here still means nothing
        # was torn down.
        if not still_ours(False):
            return slot_not_found()
        # The busy probe goes LAST, after every await above, for the same
        # reason the switch handlers re-probe right before their reset: message
        # dispatch takes neither lock held here, so a turn -- this slot's own
        # or a sibling alias's cold start, neither of which has a provider to
        # ask yet -- can begin during the children probe. Read before it, that
        # turn would be invisible to this check and to the reset's
        # ``skip_if_busy`` alike, which sees only a registered session.
        if busy(session_key):
            return web.json_response(
                {"error": "a turn is in flight", "code": "turn_in_flight"}, status=409
            )
        teardown_incomplete = False
        declines = {} if refuse_if is None else {"refuse_if": lambda: refuse_if(session_key)}

        async def _reset() -> bool:
            # SessionManager.reset pops the session before its shutdown can
            # raise, so a raise after the pop means the old process is gone and
            # the reload has happened with a degraded teardown. Propagating it
            # would answer 500 with no notice and no respawn for a completed
            # teardown. Same identity probe as _reset_slot_session_or_warn: the
            # SAME provider still registered means the raise came before the
            # pop, nothing was torn down, and the raise propagates.
            nonlocal teardown_incomplete
            prior_provider = state.sessions.get_provider(session_key)
            try:
                return await _reset_slot_session(
                    state, slot, session_key, skip_if_busy=True, wake_jobs=wake_jobs, **declines
                )
            except Exception:
                if (
                    prior_provider is not None
                    and state.sessions.get_provider(session_key) is prior_provider
                ):
                    raise
                logger.exception("Slot %s reload: old session teardown incomplete", name)
                teardown_incomplete = True
                return True

        # Read before the reset: the reset drops the resume pointer of a start
        # no turn prompted (``forget_unused_start``), so the respawn below
        # starts fresh instead of a resume prefetch that would find no pointer
        # and start nothing.
        unused_start = state.sessions.fresh_start_unclaimed(session_key) is True
        reloaded = await _reset()
        if not reloaded:
            provider = state.sessions.get_provider(session_key)
            if provider is not None and provider.has_active_turn():
                return web.json_response(
                    {"error": "a turn is in flight", "code": "turn_in_flight"}, status=409
                )
            if provider is not None:
                # A turn slipped into the guard window and already FINISHED:
                # the declined reset left a live idle session untouched, and
                # falling through would report success while the stale process
                # survives -- the silent failure this endpoint exists to
                # prevent. Retry once; a second decline means another turn is
                # genuinely racing, which is the turn-in-flight case.
                reloaded = await _reset()
                if not reloaded:
                    return web.json_response(
                        {"error": "a turn is in flight", "code": "turn_in_flight"},
                        status=409,
                    )
        # Re-check once more, still inside both locks: _reset_slot_session
        # (and its one retry above) is itself an await, and _bind_cron_slot
        # writes slot.linked_session_key with NO lock of its own, so a rebind
        # can land during that specific await just as it can during the
        # earlier lock-acquisition waits. Skipping this would report success
        # while the now-current session was never touched -- the exact silent
        # stale-session failure the two earlier checks exist to prevent, just
        # moved one await later.
        #
        # Identity first, same as the 7399/7422 checks above: registry
        # mutation (slot removal + same-name re-registration for a DIFFERENT
        # app) takes no lock of its own, so it can land during this same
        # await exactly as it can during the two earlier lock-acquisition
        # waits those checks guard. A key-only re-check would still pass for
        # a stale ``slot`` object recreated under app B's name whenever B's
        # session happens to resolve to the same key, and the notice/
        # broadcast below would then fire under B's identity -- the same
        # cross-slot-identity gap the two earlier checks close, just moved to
        # this last await. Same response as those checks: a mismatch here is
        # indistinguishable from a missing slot.
        if not still_ours(True):
            return slot_not_found()
        if effective_session_key(slot) != session_key:
            return web.json_response(
                {"error": "slot session was rebound during the switch", "code": "session_rebound"},
                status=409,
            )
        # Optional work that must run while the agent process is DOWN and both
        # locks are held -- the image-repair route rewrites the on-disk
        # transcript here, which ``session_image_repair`` refuses to touch while
        # a kiro-cli holds it. It runs AFTER the teardown (the process is gone,
        # the transcript lock released) and BEFORE the respawn below re-reads
        # that transcript via ``session/load``. A failure propagates so the
        # route maps it to a response instead of respawning onto an unrepaired
        # transcript; the teardown has already happened, so the next message
        # cold-starts and loads the conversation either way.
        if after_reset_in_lock is not None:
            await after_reset_in_lock(session_key)
            # ``after_reset_in_lock`` can itself await (the image-repair hook
            # rewrites the transcript off the event loop via
            # ``asyncio.to_thread``), and the lock-free slot swap above can land
            # during THAT await just as it can during the earlier ones. Re-check
            # once more so the notice and respawn below fire under this slot's
            # identity, not a same-name slot recreated for a different app
            # mid-hook. A mismatch is indistinguishable from a missing slot.
            if not still_ours(True):
                return slot_not_found()
            if effective_session_key(slot) != session_key:
                return web.json_response(
                    {
                        "error": "slot session was rebound during the switch",
                        "code": "session_rebound",
                    },
                    status=409,
                )
    logger.info("Slot %s session reloaded (had_live_session=%s)", name, reloaded)
    # Feed notice: the visible confirmation (and the durable record) that the
    # relaunch happened. Tagged so the last-real-message scans skip it on both
    # sides (is_system_notice here, isSystemNoticeKind on the frontend).
    # append() itself broadcasts the row -- with the per-row ``mid`` identity
    # clients dedupe on -- so an explicit broadcast here would deliver the
    # notice twice.
    notice_mid = row_mid(
        slot.append(
            "assistant",
            notice,
            "msg msg-a",
            meta={"kind": SESSION_RELOAD_KIND},
        )
    )

    # Respawn + session/load now rather than on the next message, so the fresh
    # process (and its rebuilt toolset) is ready when the user comes back.
    def _ended(failure: Exception | None) -> None:
        if on_respawn_ended is not None:
            on_respawn_ended(failure)
        _report_reload_respawn(state, slot, failure, notice_mid)

    respawn = schedule_eager_spawn(
        state,
        slot,
        allow_resume=not unused_start,
        start_priority=start_priority,
        on_ended=_ended,
    )
    if respawn is None:
        # Eager spawn is off or held back: nothing starts before a message.
        _report_reload_respawn(state, slot, None, notice_mid)
    state.push_slots_update()
    if teardown_incomplete:
        return web.json_response({"ok": True, "warning": _TEARDOWN_INCOMPLETE_WARNING})
    return web.json_response({"ok": True})


def _report_reload_respawn(
    state: DashboardState, slot: _ChatSlot, failure: Exception | None, notice_mid: str | None
) -> None:
    """Append the row that says how a reload's respawn ended.

    The reload's notice (its row id is *notice_mid*) says the agent process is
    being relaunched; this row closes it: the agent is ready (a live session is
    registered for the slot), it failed to start (*failure*), or it starts with
    the next message (the respawn stood down, or eager spawn is off). A message
    still waiting on the respawn gets the row. Nothing is appended once a row
    other than a person's message or a system notice follows the notice (a
    reply, a tool call, an error card): that turn already shows how the agent
    came back, and a respawn that ends late (one queued for its start permit)
    would land this row after it. Nor while a turn is running with no live
    session yet, which is starting the agent itself, or for a slot closed or
    replaced meanwhile.
    """
    if state.get_slot(slot.key) is not slot:
        return
    if notice_mid is not None:
        for row in reversed(slot.messages):
            if row_mid(row) == notice_mid:
                break
            role = row.get("role")
            if role != "user" and not is_system_notice(role, row.get("meta")):
                return  # a turn already answered after the notice
        else:
            return  # the notice is gone (the chat was cleared): nothing to close
    sessions = getattr(state, "sessions", None)
    if sessions is not None and sessions.has_session(effective_session_key(slot)):
        text = SESSION_RELOAD_READY_TEXT
    elif slot.running:
        return
    elif failure is not None:
        text = session_reload_failed_notice(failure)
    else:
        text = SESSION_RELOAD_DEFERRED_TEXT
    slot.append("assistant", text, "msg msg-a", meta={"kind": SESSION_RELOAD_KIND})


async def api_chat_slot_workspace(request: web.Request) -> web.Response:
    """POST /api/chat/slots/{slot}/workspace — set workspace for a chat slot."""
    state: DashboardState = request.app["state"]
    name = request.match_info["slot"]
    slot = state._slots.get(name)
    if not slot:
        return slot_not_found()
    denied = deny_app_slot_access(request.get("app", ""), slot, name, "slot_workspace")
    if denied is not None:
        return denied
    body, body_err = await read_bounded_json(request)
    if body_err is not None:
        return body_err
    assert body is not None  # read_bounded_json returns (dict, None) on success
    ws_name = body.get("workspace", "default")
    if not isinstance(ws_name, str):
        # The sibling project handler's guard: with the message-count refusal
        # lifted, this value reaches `default_project_dir` and the slot header
        # on a live conversation, so a non-string is rejected at the boundary.
        return web.json_response(
            {"error": "workspace must be a string", "code": "invalid_workspace"}, status=400
        )
    refusal = relay_archive_refusal(slot)
    if refusal is not None:
        return refusal
    # Same serialization as the agent switch: the reset await yields the event
    # loop, so the mutate-then-reset section runs under the slot's lock — an
    # unlocked write here would interleave with the agent handler's locked
    # compare-and-set on the same workspace/project fields, and two racing
    # workspace switches could each reset against the other's half-applied
    # state. Commit-before-reset ordering per the agent-handler template: a
    # send landing while the reset await is in flight cold-starts a session
    # from the slot's CURRENT bindings, so the new pair must already be
    # visible.
    # Two locks, in the order documented at _slot_switch_session_lock:
    # slot._lock, then the session lock. An ExitStack because the session
    # lock's KEY is only known after the in-lock read below, and locking on
    # any earlier read could leave this holding the wrong session lock.
    async with contextlib.AsyncExitStack() as _stack:
        await _stack.enter_async_context(slot._lock)
        # Re-authorize after the await above (see _slot_replaced_while_queued):
        # ``name`` can be recreated for a different app while this request
        # queued, and every read of ``slot`` below would be of the stale one.
        if _slot_replaced_while_queued(state, slot, name, request, "chat.slot_workspace"):
            return slot_not_found()
        # The session the reset tears down — effective_session_key, never
        # _history_key_for (see api_chat_slot_model), resolved INSIDE the lock
        # so a binding that lands while this request waits on it is what the
        # reset addresses — with the same session-level app isolation the
        # model handler applies.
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
        if _slot_replaced_while_queued(state, slot, name, request, "chat.slot_workspace"):
            return slot_not_found()
        denied = _app_cancel_denied(request, slot, "chat.slot_workspace", session_key)
        if denied is not None:
            return denied
        # A started conversation is NOT refused. Such a refusal protects
        # nothing the sibling handlers protect: the transcript and its
        # session key are workspace-independent (the name is a metadata
        # field inside the same history file, never part of its path), so a
        # switch costs the LIVE agent context and nothing persisted -- and
        # `api_chat_slot_agent` already re-points
        # ``slot.workspace`` mid-conversation, with no message-count guard,
        # whenever the picked agent carries different bindings. The restart
        # is marked in the transcript at the commit point below, by the same
        # helper every sibling reset site uses.
        #
        # Same-value re-pick: nothing to switch, so nothing to tear down.
        # Checked INSIDE the locks (the model handler's ordering): a serialized
        # predecessor targeting this workspace may have committed while this
        # request waited, and resetting again would kill the session that
        # predecessor just set up. Answers the same 200 a real switch does,
        # since the slot IS on the requested workspace.
        if slot.workspace == ws_name:
            return web.json_response({"ok": True, "workspace": ws_name})
        # Children attached to this session run on the runtime the reset
        # below tears down, so refuse rather than discard their work -- the
        # same probe every sibling switch (agent, model, effort, reload)
        # applies. Before the commit, so no rollback is needed.
        children_409 = await _subagents_attached_response(
            state, slot, session_key, "slot_workspace"
        )
        if children_409 is not None:
            return children_409
        # Never tear down an in-flight turn: the model handler's early
        # refusal, shared through _switch_target_busy. The reset
        # below calls _unblock_pending_waits BEFORE SessionManager.reset's
        # atomic busy decline, so without this check a turn parked on a
        # pending approval has that approval rejected and only then gets a
        # 409 -- the turn is altered despite the refusal; and without the
        # helper's third signal a switch through this slot while a sibling
        # alias cold-starts would report success while that turn runs on the
        # old project. The atomic skip_if_busy decline stays as the backstop
        # for a turn that starts after this read.
        pre_provider = state.sessions.get_provider(session_key)
        if _switch_target_busy(state, slot, session_key, pre_provider):
            return web.json_response(
                {"error": "a turn is in flight", "code": "turn_in_flight"}, status=409
            )
        # The reset below would stop a background job of this chat (the agent switch's check).
        jobs_409 = _background_jobs_response(pre_provider, "change the workspace")
        if jobs_409 is not None:
            return jobs_409
        prior_workspace = slot.workspace
        prior_project = slot.project
        # Commit as identity tokens (the agent handler's _CommitToken
        # precedent): ``slot.project`` has lock-free writers -- the in-turn
        # set_project directive lands during the reset await -- so a rollback
        # must unwind only the value THIS request wrote, never a concurrent
        # write of a different (or even the same) text.
        committed_workspace = _CommitToken(ws_name)
        committed_project = _CommitToken(default_project_dir(ws_name))
        slot.workspace = committed_workspace
        slot.project = committed_project
        logger.info("Slot %s workspace switched to %r, resetting session", name, ws_name)

        def _rollback() -> None:
            """Unwind this request's commit on every 409 path.

            Identity-scoped per field (see the tokens above), then re-marked
            dirty: the periodic flush runs unlocked every few seconds and may
            already have written the provisional bindings to disk during the
            reset await (a started slot is dirty whenever a turn is active),
            so without the re-mark a rejected switch would survive a restart.
            The flush rebuilds the metadata line from the live fields, so the
            re-mark reconverges disk to whatever the rollback left.
            """
            if slot.workspace is committed_workspace:  # type: ignore[union-attr]
                slot.workspace = prior_workspace  # type: ignore[union-attr]
            from kiro_crew.dashboard.transcript_binding import rollback_project

            rollback_project(slot, committed_project, prior_project)
            slot._dirty = True  # type: ignore[union-attr]

        # skip_if_busy: message dispatch does not take slot._lock, so a send
        # can land while this request holds it. SessionManager.reset evaluates busyness
        # atomically with the session pop (the authoritative backstop
        # api_chat_slot_reload documents), so the slipped-in turn is declined
        # here instead of torn down mid-stream.
        # Set when the old session's teardown RAISED after the pop: the
        # switch is committed, the response carries an advisory warning
        # (agent-handler precedent via _reset_slot_session_or_warn).
        teardown_incomplete = False
        reset_ok = await _reset_slot_session_or_warn(
            state, slot, session_key, switch_kind="workspace"
        )
        if reset_ok is None:
            # Teardown raised after the session pop: the switch is COMMITTED
            # (see _reset_slot_session_or_warn), so the answer is the
            # committed state with an advisory warning — never a 500 that
            # strands clients on the old bindings. Deliberately no rollback
            # of slot.workspace/slot.project: rollback is only for the
            # decline/409 paths, where nothing was torn down. NOT an early
            # return: the rebind guard below must still run, so a slot
            # rebound during the raising await answers the same rollback +
            # 409 as any other rebind.
            teardown_incomplete = True
        elif not reset_ok:
            # Disambiguate FAIL-CLOSED, same as the model handler: dispatch
            # captures the slot bindings at its call site but registers the
            # session only after a multi-second provider.start(), so no
            # identity or registration-time reasoning can prove which
            # bindings a live session carries. A false 409 is retryable; a
            # false success strands a live session on the old bindings.
            busy_provider = state.sessions.get_provider(session_key)
            live_serves_target = False
            if isinstance(busy_provider, AcpProvider) and slot.project:
                # Truth-based check, mirroring the model handler: when the
                # live session's actual working directory already equals the
                # COMMITTED project, the session cold-started on the new
                # bindings (a first send captured them after the commit) —
                # rolling back would advertise the old workspace while the
                # live process runs the new one. Success without teardown is
                # the truthful answer.
                live_serves_target = busy_provider.cwd == slot.project
                if live_serves_target:
                    logger.info(
                        "Slot %s workspace switch: live session already runs under %r; "
                        "declined reset left it in place",
                        name,
                        slot.project,
                    )
            if not live_serves_target and isinstance(busy_provider, LLMProvider):
                if busy_provider.has_active_turn():
                    # Roll back the commit (commit-before-reset means the new
                    # pair is already visible) and answer the same 409 the
                    # guard gives.
                    _rollback()
                    return web.json_response(
                        {"error": "a turn is in flight", "code": "turn_in_flight"}, status=409
                    )
                # A live IDLE session declined the reset. Tearing down an idle
                # session is always safe, so retry once
                # (api_chat_slot_reload's template); a second decline means
                # another turn is genuinely racing.
                reset_ok = await _reset_slot_session_or_warn(
                    state, slot, session_key, switch_kind="workspace"
                )
                if reset_ok is None:
                    # Retry teardown raised: same committed-switch answer as
                    # the first attempt, and same fall-through to the rebind
                    # guard below.
                    teardown_incomplete = True
                elif not reset_ok:
                    _rollback()
                    return web.json_response(
                        {"error": "a turn is in flight", "code": "turn_in_flight"}, status=409
                    )
            # No live provider: no registered session to tear down — the next
            # message cold-starts under the new bindings.
        if effective_session_key(slot) != session_key:
            # The slot was bound to a different session during the reset
            # await(s): the session torn down is not the slot's, so the
            # committed bindings would describe a session that never saw the
            # switch. Roll back and answer 409; the retry resolves the
            # current binding.
            _rollback()
            return web.json_response(
                {"error": "slot session was rebound during the switch", "code": "session_rebound"},
                status=409,
            )
        # Mark for the periodic flush: the flush writes a slot's metadata
        # line only while ``_dirty`` is set, and nothing else on this path
        # sets it. The switch is allowed on a started conversation, so
        # without the mark a gateway crash before the next message restores
        # the OLD workspace/project over a switch the user saw succeed. The
        # same-value no-op changes nothing, so it does not need this.
        slot._dirty = True
        # The transcript boundary for the reset, still inside both locks so
        # the same-value check above and this append cannot interleave.
        await _append_session_switch_notice(slot, "workspace", ws_name)
    # The welcome page's greeting is read per project: a project's own agent
    # spec can shadow the user-level one.
    from kiro_crew.dashboard.agent_welcome import refresh_welcome_preview

    await refresh_welcome_preview(state, slot)
    state.push_slots_update()
    # Read after that await, as the agent switch reads its answer: a newer switch
    # can commit during it, and the acting tab writes what this answer names.
    if state._slots.get(name) is not slot:
        return slot_not_found()
    ws_resp: dict = {"ok": True, "workspace": slot.workspace or "default"}
    if teardown_incomplete:
        # Advisory only — the switch itself succeeded and the response
        # carries the committed state (agent-handler precedent).
        ws_resp["warning"] = _TEARDOWN_INCOMPLETE_WARNING
    return web.json_response(ws_resp)


def probe_project_dir(raw: str) -> tuple[str, bool, bool] | None:
    """Judge a project directory the way a person's pick is judged.

    Returns ``(resolved, is_dir, sensitive)``, or ``None`` when the text cannot
    name a path or its lookup fails. Blocking: call it off the loop. Shared by the
    project route and a create that carries its project (``slot_create``), so both
    refuse alike.
    """
    # A NUL byte, or a lone surrogate the filesystem encoding cannot carry,
    # makes expanduser/realpath raise ValueError; refuse it lexically first.
    try:
        if b"\x00" in os.fsencode(raw):
            return None
    except UnicodeEncodeError:
        return None
    try:
        resolved = os.path.realpath(os.path.expanduser(raw))
        is_dir = os.path.isdir(resolved)
    except OSError:
        # A deleted start folder, or a path the OS cannot look up (an unreachable share).
        logger.warning("A project folder could not be looked up", exc_info=True)
        return None
    # *resolved* is canonical, so the canonical gate judges it: it answers
    # inline off the loop, where a resolver stall cannot read as a match.
    return resolved, is_dir, is_dir and is_sensitive_canonical_path(resolved)


async def api_chat_slot_project(request: web.Request) -> web.Response:
    """POST /api/chat/slots/{slot}/project — set project directory for file search scoping."""
    state: DashboardState = request.app["state"]
    name = request.match_info["slot"]
    slot = state._slots.get(name)
    if not slot:
        return slot_not_found()
    denied = deny_app_slot_access(request.get("app", ""), slot, name, "slot_project")
    if denied is not None:
        return denied
    body, body_err = await read_bounded_json(request)
    if _slot_replaced_while_queued(state, slot, name, request, "chat.slot_project"):
        return _slot_not_found()
    if body_err is not None:
        return body_err
    assert body is not None  # read_bounded_json returns (dict, None) on success
    project = body.get("project", "")
    if not isinstance(project, str):
        return web.json_response({"error": "project must be a string"}, status=400)
    # Kept as sent: a folder name can end in a space, and the picker already trims the
    # path a person types. Text that is only whitespace names no folder: a clear.
    if not project.strip():
        project = ""
    # Session-level app isolation BEFORE any filesystem probing: the
    # isdir / sensitive-path / voice-runtime checks below answer differently
    # for existing vs missing paths, so running them ahead of the denial
    # would hand an app caller that owns a linked slot an unauthorized
    # filesystem existence oracle. Best-effort read outside the lock — the
    # locked re-check below stays authoritative for a binding that moves
    # while this request waits on the lock.
    denied = _app_cancel_denied(request, slot, "chat.slot_project", effective_session_key(slot))
    if denied is not None:
        return denied
    if project:
        from kiro_crew.hooks import unc_root_refused

        # Lexical, before probe_project_dir resolves it: on Windows, resolving
        # a share spelling contacts the named host. A NUL makes expanduser
        # raise; probe_project_dir refuses that text below.
        try:
            expanded = os.path.expanduser(project)
        except ValueError:
            expanded = project
        if await asyncio.to_thread(unc_root_refused, expanded):
            sel().log_api_access(
                caller=request.get("user", "dashboard"),
                operation="chat_slot_project",
                outcome="denied",
                resources=f"slot={name} project={project}",
                error="network share",
            )
            return web.json_response(
                {
                    "error": "Project must be a local directory, not a network share",
                    "code": "unc_path_refused",
                },
                status=400,
            )
        probed = await asyncio.to_thread(probe_project_dir, project)
        if probed is None:
            return web.json_response(
                {"error": "Not a directory", "code": "not_a_directory"}, status=400
            )
        typed = project
        project, is_dir, sensitive = probed
        if _slot_replaced_while_queued(state, slot, name, request, "chat.slot_project"):
            return _slot_not_found()
        if not is_dir:
            from kiro_crew.dashboard.chat_folders_paths import wsl_spelling_hint

            # Off the loop: the WSL probes read /proc and binfmt_misc, which can automount.
            hint = await asyncio.to_thread(wsl_spelling_hint, typed)
            return web.json_response(
                {"error": f"Not a directory. {hint}" if hint else "Not a directory"}, status=400
            )
        if sensitive:
            sel().log_api_access(
                caller=request.get("user", "dashboard"),
                operation="chat_slot_project",
                outcome="denied",
                resources=f"slot={name} project={project}",
                error="sensitive path",
            )
            return web.json_response({"error": "Access denied"}, status=403)
        # Pre-flight the voice-runtime workspace guard: a
        # workspace that contains (or sits inside) the Kiro Crew data home is
        # refused at agent spawn anyway, but only after the session exists and
        # with a spawn-time stack trace. Reject it here, at the moment of
        # choice, with the same actionable message. Off-loop: the check primes
        # the runtime path cache (mkdir/realpath) on first use.
        # Judged by the backend the spawn will pick (member-aware gate); a pin
        # that cannot start keeps the strict answer.
        from kiro_crew.crewmate_harness import CrewmateHarnessUnavailable

        try:
            spawn_backend: str | None = await _configured_backend_for_slot(slot)
        except CrewmateHarnessUnavailable:
            spawn_backend = None
        conflict = await asyncio.to_thread(
            voice_runtime_workspace_conflict, project, backend=spawn_backend
        )
        if _slot_replaced_while_queued(state, slot, name, request, "chat.slot_project"):
            return _slot_not_found()
        if conflict is not None:
            sel().log_api_access(
                caller=request.get("user", "dashboard"),
                operation="chat_slot_project",
                outcome="denied",
                resources=f"slot={name} project={project}",
                error="voice runtime overlap",
            )
            return web.json_response(
                {"error": conflict, "code": "workspace_overlaps_data_home"},
                status=400,
            )
    # Same serialization as the agent/model/workspace switch handlers: this is
    # the one remaining live HTTP mutator of slot.project (the MCP set_project
    # directive in session_directive_apply also writes it, but from inside the
    # slot's own running turn, where this lock is not an option), and unlocked
    # it could interleave with a locked switch's mutate-then-reset section —
    # the workspace handler's rollback would then erase a project pick that
    # landed during its reset await. The lock only serializes the write; the
    # reset stays DEFERRED via the flag (the killpg constraint below), so no
    # reset is awaited while holding the lock beyond what the other switch
    # handlers already hold.
    #
    # Two locks, in the order documented at _slot_switch_session_lock:
    # slot._lock, then the session lock. The session lock is the one a turn's
    # dispatch in chat_runner._run_chat holds while it captures its binding
    # (slot.project included) and registers its session. Without it a pick
    # made in the first moments of a reply lands inside that window, and the
    # turn's _require_current_binding check fails the message just sent with
    # "conversation binding changed during preparation". Under it the pick
    # waits until the turn has registered (the dispatch releases the lock
    # there, never holding it across the turn), so the running reply keeps
    # its captured project and the pick applies from the next turn via the
    # deferred reset below.
    async with contextlib.AsyncExitStack() as _stack:
        await _stack.enter_async_context(slot._lock)
        if _slot_replaced_while_queued(state, slot, name, request, "chat.slot_project"):
            return _slot_not_found()
        # The session the deferred reset will address — ``effective_session_key``,
        # never ``_history_key_for`` (see api_chat_slot_model): a channel- or
        # cron-born slot runs its turns under its linked key, and the
        # dashboard-prefixed spelling names a session that never existed, so
        # the deferred reset would "succeed" against nothing while the live
        # process kept the old CWD. Resolved INSIDE the lock (a binding can
        # land while this request waits on it), and the flag below carries
        # THIS key — the one the app gate authorized — so authorization and
        # action cannot disagree. session_directive_apply's set_project path
        # already resolves the flag the same way.
        session_key = effective_session_key(slot)
        # Keyed on the value resolved just above, so the lock provably guards
        # the session this request acts on (see _slot_switch_session_lock).
        await _stack.enter_async_context(_slot_switch_session_lock(session_key))
        # Second lock-acquisition await, second re-check: a same-name recreate
        # lands during this wait just as easily as during the first.
        if _slot_replaced_while_queued(state, slot, name, request, "chat.slot_project"):
            return _slot_not_found()
        # App isolation on the SESSION, not just the slot (the cancel routes'
        # policy): slot ownership does not imply ownership of a linked
        # channel session, so an app caller may not repoint the project a
        # channel thread runs under. Denied as an indistinguishable 404.
        denied = _app_cancel_denied(request, slot, "chat.slot_project", session_key)
        if denied is not None:
            return denied
        if project != slot.project:
            # The next message restarts the agent in the new folder, which would stop a
            # background job of this chat (the agent switch's check).
            jobs_409 = _background_jobs_response(
                state.sessions.get_provider(session_key), "change the folder"
            )
            if jobs_409 is not None:
                return jobs_409
        if not project:
            try:
                await state.sessions.aprepare_cwd_clear()
            except Exception:
                logger.warning("Slot %s: the session map cannot save a clear", name, exc_info=True)
                return web.json_response(
                    {
                        "error": "the project clear could not be saved",
                        "code": "project_clear_not_saved",
                    },
                    status=500,
                )
            if _slot_replaced_while_queued(state, slot, name, request, "chat.slot_project"):
                return _slot_not_found()
        old_project = slot.project
        # _CommitToken (identity-gated rollback), the agent handler's pattern:
        # slot.project has unlocked writers (the in-turn set_project directive
        # writes this field without the lock, and may legitimately write the
        # very project this handler sets). A value compare-and-set rollback
        # cannot tell such a same-text write from this handler's own commit and
        # would erase it; a per-request identity token can.
        committed_project = _CommitToken(project)
        slot.project = committed_project
        # A person's pick, the folder the slot already has included: a Bot worker
        # keeps it instead of being moved to the Bot's worktree on its next turn
        # (crewmate_worktree_scope). Set before any await, so a write that moves the
        # folder meanwhile clears it and a rollback restores the flag with the
        # directory. An app caller's write is not a person's pick and leaves the flag
        # as it is. A clear hands the choice back.
        if not request.get("app", "") and slot._project_picked != bool(project):
            slot._project_picked = bool(project)
            slot._dirty = True
        logger.info("Slot %s project set to %r", name, project)
        sel().log_api_access(
            caller=request.get("user", "dashboard"),
            operation="chat_slot_project",
            outcome="allowed",
            resources=f"slot={name} project={project}",
        )
        # Track recent projects
        if project:
            try:
                await asyncio.to_thread(_save_recent_project, project)
            except Exception:
                logger.warning("Failed to save recent project", exc_info=True)
            # A detached slot cannot arm a reset for its same-name successor.
            if _slot_replaced_while_queued(state, slot, name, request, "chat.slot_project"):
                from kiro_crew.dashboard.transcript_binding import rollback_project

                rollback_project(slot, committed_project, old_project)
                return _slot_not_found()
        # Reset the session so the next message cold-starts with the new CWD and
        # picks up project-level .kiro/steering/**/*.md (mirrors api_chat_slot_agent).
        # Only on an actual change — avoids a needless cold start on a no-op set.
        #
        # Deferred via a flag because this endpoint is reachable over loopback HTTP
        # from inside the kiro-cli process group (the set_project MCP tool); an
        # inline reset would killpg() the caller. Consumed in chat_runner.
        if project != old_project:
            if effective_session_key(slot) != session_key:
                # The slot was bound to a different session while the
                # recent-project save awaited: arming the flag with the key
                # this request resolved would have the consumer tear down a
                # session nobody is on while the slot's ACTUAL session keeps
                # the old CWD — the exact stale-binding class this handler
                # was converted to remove. Re-resolving here instead is not
                # an option either: it would arm a key the app gate above
                # never authorized. Roll back the commit (identity-gated on
                # the _CommitToken — the in-turn set_project directive writes
                # this field without the lock, and a same-value write must not
                # be mistaken for this handler's own commit) and answer the
                # same 409 the sibling switch handlers use.
                from kiro_crew.dashboard.transcript_binding import rollback_project

                rollback_project(slot, committed_project, old_project)
                return web.json_response(
                    {
                        "error": "slot session was rebound during the switch",
                        "code": "session_rebound",
                    },
                    status=409,
                )
            slot._dirty = True
            if not project:
                state.sessions.retract_cwd(session_key)
            # Determine whether a start that captured the OLD cwd is already
            # in flight BEFORE scheduling the replacement eager spawn, because
            # that scheduling cancels any prior eager task and roots a new one
            # at the NEW project. A start carries the old cwd when:
            #   * a session is already registered under the key, or
            #   * a turn is in flight (running, or its admission reserved) whose
            #     own get_or_create captured slot.project BEFORE this switch and
            #     will register a session rooted at the old cwd, or
            #   * a cold start is already reserved under the key — a
            #     channel-linked turn (Slack/Discord) resuming on
            #     effective_session_key(slot) passes no cwd and resolves the
            #     stored old cwd, yet nothing is in the session map and this
            #     slot's own ``running`` is False. session_keys() includes
            #     allocation reservations, so it catches that window that both
            #     get_provider and slot.running miss. It also subsumes the
            #     registered case above, kept explicit for readability, or
            #   * no session is live or reserved but the key still has a
            #     resumable entry — an idle-reaped session, or one lost in a
            #     restart, whose resume sid and old cwd remain on disk. The
            #     next channel turn resumes it in the old project and later
            #     dashboard turns reuse that live session, so the reset must
            #     still be owed. resumable_hint() answers exactly that.
            arm_reset = (
                state.sessions.get_provider(session_key) is not None
                or slot.running
                or session_key in state.sessions.session_keys()
                or state.sessions.resumable_hint(session_key)
            )
            # Speculatively re-create the session rooted at the NEW project so the
            # cwd change is paid during think-time. This cancels any prior eager
            # task and the fresh one roots at the new project, so a newly
            # scheduled spawn never carries the old cwd — it must NOT by itself
            # arm the reset, or the first turn's correctly rooted session is torn
            # down at turn end for nothing (the exact waste this guard avoids,
            # where the teardown costs a full tool_search replay). The eager task
            # consumes the deferred reset itself, but only when no turn is
            # running — the same killpg constraint that deferred the reset
            # applies to it.
            schedule_eager_spawn(state, slot, start_priority=owner_start_priority(request))
            # _consume_pending_reset spends the flag on a real teardown, or with
            # none once the session runs in the new project, so an arm that races
            # a cold start in the old one stays queued for the next consume.
            if arm_reset:
                from kiro_crew.dashboard.transcript_binding import arm_project_reset

                arm_project_reset(state, slot, session_key, clears_cwd=not project)
    if not project:
        try:
            await state.sessions.aflush()
        except Exception:
            logger.warning("Slot %s: saving the cleared project cwd failed", name, exc_info=True)
            state.push_slots_update()
            return web.json_response(
                {
                    "error": "the project clear could not be saved",
                    "code": "project_clear_not_saved",
                },
                status=500,
            )
    # The welcome page's greeting is read per project, as on a workspace switch.
    from kiro_crew.dashboard.agent_welcome import refresh_welcome_preview

    await refresh_welcome_preview(state, slot)
    state.push_slots_update()
    # Read after the awaits since the locks were released, as the workspace switch
    # reads its answer.
    if state._slots.get(name) is not slot:
        return _slot_not_found()
    return web.json_response({"ok": True, "project": slot.project or ""})
