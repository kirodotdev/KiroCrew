"""Continue and end-wait: ``continue_slot_turn`` with its route, the session-start
failure streak that refuses a repeat, and ``POST /api/chat/slots/{slot}/end-wait``.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from contextlib import AbstractContextManager
from typing import TYPE_CHECKING, Any

from aiohttp import web

if TYPE_CHECKING:
    from kiro_crew.dashboard.chat_handlers import (
        _AUTO_RESUME_MSG,
        _MANUAL_CONTINUE_MSG,
        _MANUAL_RESUME_MSG,
        _SESSION_START_REPEAT_REFUSAL_AT,
        _TURN_OPENING_INJECT_KINDS,
        RESTORED_QUEUE_KEY,
        SESSION_START_FAILED_KIND,
        SYNTHETIC_RECOVERY_KIND,
        DashboardState,
        _ChatSlot,
        _has_conversation,
        _history_key_for,
        _slot_not_found,
        _slot_replaced_while_queued,
        _start_next_queued_turn,
        _subagents_attached_response,
        deny_app_slot_access,
        effective_session_key,
        holds_conversation,
        holds_spoken_row,
        is_gateway_subagent_card,
        is_stop_event_row,
        is_system_notice,
        is_turn_interrupted,
        logger,
        read_bounded_json,
        relay_archive_refusal,
        sel,
        unspoken_request_rows,
    )
    from kiro_crew.shared_crew.turn_sender import Senders


async def api_chat_slot_continue(request: web.Request) -> web.Response:
    """POST /api/chat/slots/{slot}/continue — hand the thread back to the agent.

    Two callers, one mechanism: picking up a turn that was cut short, and asking
    a slot that finished cleanly to carry on. They are one endpoint because they
    are indistinguishable from the transcript — a force-quit runs no ``finally``,
    so a killed turn leaves no error row behind and reads exactly like a
    completed one. ``_has_conversation`` authorizes; ``_is_interrupted`` only
    chooses which of the two continuation bodies the model receives.

    Runs the same synthetic-continuation machinery the runner already uses for
    its own post-transient recovery: queue the continuation at the head, then let
    ``_start_next_queued_turn`` land it as an ``inject`` row and dispatch the
    turn. No bespoke dispatch path, and the row folds into the existing recovery
    card instead of printing machine prose as a user bubble.

    The frontend decides whether to OFFER this (it has the transcript, `running`
    and the queue locally, so it needs no server field for that). This endpoint
    re-checks under ``slot._lock`` because the client's view is a WS snapshot and
    therefore lagging: a press landing in the instant a turn starts, or a second
    browser tab acting on a stale cache, would otherwise dispatch a duplicate
    turn against one slot — real tokens, real tool calls, real repo writes. Every
    other dispatch route guards the same way (see ``api_chat_slot_regenerate``).

    NOT readiness-gated, and that is deliberate — see
    ``kiro_readiness.reject_if_kiro_unverified``. Continue is an ordinary send: it
    queues one synthetic message and lets the runner dispatch it, mutating nothing
    durable up front, so the ACP attempt is its authority and a signed-out install
    reports ``AcpAuthRequired`` in the transcript. Gating it instead put the
    button behind a latch that is refreshed by re-probing ``kiro-cli``, and a
    probe that merely TIMES OUT reads as signed-out: on a host where that probe is
    slow the press was refused with a 503 forever while typing the same request by
    hand worked. The unequal treatment of two paths that dispatch the same turn is
    the bug; the transcript's own error card is the report either way.

    The one refusal that reads the transcript's content is a different thing
    from a readiness gate: ``session_start_repeat`` fires only when the slot's
    OWN tail holds two ``session_start_failed`` error rows with nothing but
    recovery rows between them -- the same start, re-issued by Resume, failed
    twice. That is not a probe that can be wrong forever; it is the record of
    what this endpoint itself just did twice. A typed message stays allowed and
    resets the count, so the refusal never latches the slot.
    """
    state: DashboardState = request.app["state"]
    name = request.match_info["slot"]
    slot = state._slots.get(name)
    if not slot:
        return _slot_not_found()

    # App ownership check (App Kit §5.2): deny-by-default for app tokens, mirroring
    # api_chat. Without it an app token holding /api/chat could resume ANY
    # interrupted slot — including a dashboard user's — and that is not a read: it
    # dispatches an agent turn that runs tools and writes to the repo. Same
    # indistinguishable 404 as the send path, so the response cannot serve to
    # probe which foreign slots exist.
    request_app = request.get("app", "")
    denied = deny_app_slot_access(request_app, slot, slot.key, "chat_continue")
    if denied is not None:
        return denied

    # A relay archive never runs. AFTER the app-ownership 404 above: a foreign
    # app must not be able to tell an archive apart from a missing slot.
    refusal = relay_archive_refusal(slot)
    if refusal is not None:
        return refusal

    # Conductor mode "Pause all": the person's own Continue on a member the pause
    # stopped hands that one member back. A paused root resumes from the Board.
    # Imported here: this module's functions run on chat_handlers' globals.
    import asyncio
    import contextlib

    from kiro_crew import bot_pause, crew_pause
    from kiro_crew.dashboard import remote_woken
    from kiro_crew.dashboard.chat_utils_awaits import run_to_completion
    from kiro_crew.dashboard.handlers.crew_pause import (
        _ROOT_LOCKS,
        continues_first,
        drain_held_queue,
        memory_ready_for_drain,
        runs_queued,
    )
    from kiro_crew.dashboard.outside_text import asked_by_owner
    from kiro_crew.shared_crew.turn_sender import sender_of

    paused_text = bot_pause.paused_text(slot, "turn")
    if crew_pause.root_paused(slot.key) and crew_pause.slot_is_pause_root(slot):
        return web.json_response({"error": paused_text, "code": "crew_paused"}, status=409)
    still = "The earlier work of its Bot is still being stopped. Try again in a moment."
    if remote_woken.ending_over(state, slot.key):
        # As at the Bot's Resume: what goes on now would be stopped again.
        return web.json_response({"error": still, "code": "still_stopping"}, status=503)
    released: dict[str, dict[str, Any]] = {}
    past_automatic = False
    async with contextlib.AsyncExitStack() as root_locks:
        if not request.get("app", "") and crew_pause.holds_turn(slot.key):
            # The release, the Continue and its rollback take the lock Pause all
            # and Resume all take: a Resume all that dropped the record between
            # them would leave a refused Continue no record to hold the member on.
            started = slot._turns_started
            for root in crew_pause.roots_naming(slot.key):
                await root_locks.enter_async_context(_ROOT_LOCKS.hold(root))
            if slot._turns_started != started and not crew_pause.holds_turn(slot.key):
                # The Resume all this waited behind already handed the member back.
                return web.json_response({"ok": True, "slot": slot.key})
            stopped_here = any(
                slot.key in ((crew_pause.record(root) or {}).get("stopped") or [])
                for root in crew_pause.roots_naming(slot.key)
            )
            if stopped_here and not await memory_ready_for_drain(state):
                # Its card, or the Continue's own recovery entry, would only park,
                # and a parked entry owes nothing after a restart: it stays paused,
                # record unchanged, for Resume all.
                return web.json_response({"error": paused_text, "code": "crew_paused"}, status=409)
            # Until this Continue is decided no other write spends the room the
            # release frees on a memory-only owed turn: a refusal puts it back.
            root_locks.enter_context(
                crew_pause.continuing(slot.key, slot._turns_started if stopped_here else None)
            )
            roots = crew_pause.roots_naming(slot.key)
            ended = [r for r in roots if (crew_pause.record(r) or {}).get("owner_only")]
            # Of what waits for it, only what the owner typed goes on, as at the Bot's Resume.
            if ended and not await remote_woken.clear(state, ended[0], slot.key):
                return web.json_response({"error": still, "code": "still_stopping"}, status=503)
            cards_wait = bool(ended) or crew_pause.cards_wait(slot.key)

            async def release(key: str) -> dict[str, dict[str, Any]]:
                try:
                    return await asyncio.to_thread(crew_pause.release, key)
                finally:
                    if ended:  # here, so a request that is cut does it too
                        await remote_woken.clear_again(state, ended[0], {}, key)

            taking, turns = asyncio.ensure_future(release(slot.key)), slot._turns_started

            async def hold_again(cut: Any, member: Any = slot) -> None:
                # Cut or refused before a turn of this member starts: the pause still owes it.
                # By the count: the stopped turn can leave ``task`` at any moment of this.
                if cut is not None and member._turns_started == turns:
                    await asyncio.to_thread(crew_pause.rehold, member.key, taking.result())
                    if member._turns_started != turns:  # one passed the gate during that write
                        await asyncio.to_thread(crew_pause.release, member.key)

            # Under the root locks to its end, however often the request is cut.
            root_locks.push_async_exit(lambda cut, *_: run_to_completion(hold_again(cut)))
            released = await run_to_completion(taking)
            queue = list(slot._queue or [])
            owed = any("stopped" in taken.get("fields", []) for taken in released.values())
            if any(
                "stopped" in (fields := taken.get("fields", [])) and "ended" not in fields
                for taken in released.values()
            ):
                from kiro_crew.dashboard import pause_cut_note

                # A queued message may run in place of this Continue, as on Resume all.
                # Not for a turn the person stopped (``ended``).
                pause_cut_note.mark(slot)
            restored = bool(queue) and all(e.get(RESTORED_QUEUE_KEY) for e in queue)
            if owed and not slot.running:
                # As on Resume all: the stopped turn goes on before what queued by itself.
                past_automatic = await continues_first(state, slot)
            runs = runs_queued(slot, stopped=owed, cards_wait=cards_wait)
            if runs and not slot.running and not past_automatic:
                # What queued while it was paused carries the thread on, as on resume.
                # A member the pause stopped sends its first restored card too (a
                # restart during the pause); otherwise Continue below runs over a
                # restored queue, as it does on any interrupted chat.
                drained = await drain_held_queue(state, slot, send_restored=owed)
                # A chosen restored card that waits behind another hold (sub-agents,
                # an open editor) is sent by the drain that follows: holding the
                # member again would stop it.
                if drained == "drained" or (drained == "held" and owed and restored):
                    state.push_slots_update()
                    return web.json_response({"ok": True, "slot": slot.key})
            # As on Resume all: a card from before a restart waits, and does not refuse this.
            # So does what queued by itself since the stopped turn was looked at.
            past_automatic = past_automatic or cards_wait or owed

        try:
            await continue_slot_turn(
                state,
                slot,
                directive_user_origin=not bool(request.get("app", "")),
                directive_owner_origin=asked_by_owner(request),
                directive_teammate_origin=sender_of(request),
                # The dashboard Resume button is a human-initiated action: allow
                # the recovery on a slot whose queue is fully restored. The
                # restored cards stay queued for the user to send; the drain never
                # sends them on its own. Agent tools keep the default False.
                allow_restored_queue=True,
                past_automatic_queue=past_automatic,
                below_wakes=True,
                # Same-name registration can change while the lock or child probe waits.
                replaced=lambda: _slot_replaced_while_queued(
                    state, slot, name, request, "chat.slot_continue"
                ),
            )
        except SlotContinueRefusal as exc:
            if released:
                # Refused (still tearing down, sub-agents attached): the pause still
                # owes this member its hand-back, so Resume all continues it later. Not once
                # a turn started meanwhile, such as the person's words: it goes on instead.
                await run_to_completion(hold_again(exc))
            if exc.code == "slot_not_found":
                return _slot_not_found()
            if exc.response is not None:
                return exc.response
            return web.json_response({"error": exc.message, "code": exc.code}, status=exc.status)
    return web.json_response({"ok": True, "slot": slot.key})


class SlotContinueRefusal(Exception):
    """A Continue that was refused, carrying the 409 the endpoint renders.

    Raised by :func:`continue_slot_turn` so the Continue endpoint and
    session-control's ``retry_target`` map the same refusals the same way.
    ``code`` is the machine-readable contract; ``message`` is advisory prose.
    ``response`` is the refusing guard's own response when it has one (the
    ``slot_subagents_running`` 409, whose body also names the attached runs and
    rows): the endpoint returns it as is, so those fields reach the caller, while
    ``retry_target`` keeps reading ``message``, ``code`` and ``status``.
    """

    def __init__(
        self,
        message: str,
        code: str,
        status: int = 409,
        *,
        response: web.Response | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.code = code
        self.status = status
        self.response = response


async def continue_slot_turn(
    state: DashboardState,
    slot: _ChatSlot,
    *,
    directive_user_origin: bool,
    directive_owner_origin: bool | None = None,
    directive_teammate_origin: Senders = (),
    directive_channel_origin: bool = False,
    via: str = "",
    require_interrupted: bool = False,
    allow_restored_queue: bool = False,
    past_automatic_queue: bool = False,
    before_dispatch: Callable[[], None] | None = None,
    prepare_dispatch: Callable[[], Awaitable[None]] | None = None,
    dispatch_guard: Callable[[], AbstractContextManager[Any]] | None = None,
    extra_meta: dict[str, Any] | None = None,
    replaced: Callable[[], bool] | None = None,
    below_wakes: bool = False,
    person_asked: bool | None = None,
) -> str:
    """Queue the Resume/Continue body at the head of *slot* and dispatch it.

    The mechanism behind ``api_chat_slot_continue``, shared with
    ``session_control.retry_target`` and ``session_control.continue_target`` so
    the button and the ``session_retry`` / ``session_continue`` tools run one
    path and refuse the same states. Returns which body was queued:
    ``"resumed"`` for the interrupted pick-up, ``"continued"`` for the carry-on
    message a cleanly finished slot gets. Authorization is the
    caller's: this function checks only whether the slot can take a
    continuation right now, and raises :class:`SlotContinueRefusal` when it
    cannot.

    ``require_interrupted`` refuses a slot whose last turn did not fail
    (``turn_not_failed``); Continue leaves it off. ``allow_restored_queue``
    allows Resume on an interrupted slot whose queue was fully restored from
    disk (``RESTORED_QUEUE_KEY=True``); agent tools leave it off to keep the
    original refusal. ``past_automatic_queue`` (Resume all) goes ahead of a queue that
    holds nothing a person sent (``crew_pause.only_automatic_queued``); those entries
    follow this turn. ``before_dispatch`` runs
    synchronously under the slot lock immediately before the queue insert and
    may raise :class:`SlotContinueRefusal`. ``prepare_dispatch`` is awaited
    under the lock after the sub-agent probe, for a re-check that cannot run on
    the event loop, and may raise it too. ``dispatch_guard`` wraps the final
    synchronous stretch (before_dispatch, containment snapshot, insert).
    ``directive_owner_origin`` says whether the machine owner's own request asked for
    this, and ``None`` that no person's did (a usage limit that reset, Resume all): the
    turn then takes the chat's Trust or YOLO as the continued request did, while no
    teammate exists (``deny_override.turn_opens_in_chat_mode``). Another
    person's or an app's Continue takes neither, and nor does anyone's of a request that
    took neither (``dashboard/outside_text.py``). ``directive_teammate_origin`` says a
    Shared Crew teammate's own request asked for it: in a session their Continue is the
    owner's (``deny_override.is_teammate_session``).
    ``directive_channel_origin`` stamps the recovery entry as channel text, so a
    resumed turn keeps the channel's narrower authority. ``via`` is recorded on the
    ``dashboard_continue`` audit line when set. ``extra_meta`` is merged into
    the queue entry's ``meta`` (session control stamps the sending slot there,
    so a drain-time drop is reported back to it). ``replaced`` is checked after
    each await (the lock, the sub-agent probe) and refuses with a 404
    ``slot_not_found`` when it returns True: the Continue endpoint passes
    ``_slot_replaced_while_queued`` for its slot name. ``below_wakes``, for a person's
    press only, goes on with the turn a restart cut although wake-ups ran after it
    (``cut_turn.cut_turn_end``); every other caller goes on with the newest turn.
    ``person_asked`` says whether a person pressed Resume, for the words of the body
    only; left out, it is ``directive_user_origin``.
    """
    async with slot._lock:
        # Same-name registration can change while the lock or child probe waits.
        if replaced is not None and replaced():
            raise SlotContinueRefusal("not found", "slot_not_found", status=404)
        if slot.running:
            raise SlotContinueRefusal("slot is running", "slot_running")
        if slot.linked_turn_running:
            # A channel-path turn (the Slack thread this slot is bound to) is
            # answering right now on the same session; a Resume here would queue
            # a second answer to the prompt it is still answering.
            raise SlotContinueRefusal("slot is running", "slot_running")
        if slot._stopping or slot._stop_state != "idle":
            raise SlotContinueRefusal("a stop is in progress", "slot_stopping")
        from kiro_crew.dashboard.crew_api_app_turn import (
            APP_ROW_REPLAY_CODE,
            APP_ROW_REPLAY_MESSAGE,
            app_request_replay_refused,
            app_row_replay_refused,
        )

        if any(app_row_replay_refused(slot, item) for item in slot._queue):
            raise SlotContinueRefusal(APP_ROW_REPLAY_MESSAGE, APP_ROW_REPLAY_CODE)
        from kiro_crew.dashboard.slot_queue_repository import PUT_BACK_KEY

        put_back = slot._last_turn_auth_required and next(iter(slot._queue), {}).get(PUT_BACK_KEY)
        if slot.queue_depth:
            # Three cases for the dashboard Resume button (allow_restored_queue=True):
            #
            # 1. Not interrupted (clean finish + live queue): the runner is
            #    about to drain the queue on its own; adding a recovery here
            #    would double-fire the turn.
            #
            # 1b. Interrupted + live (non-restored) queue: the slot was cut
            #    off while a sign-in or memory-preparation hold was keeping an
            #    entry from draining. On restart the hold may be gone and the
            #    runner will drain the entry once the hold clears. Resume here
            #    would race with that drain. Entries from the previous process
            #    are tagged ``RESTORED_QUEUE_KEY`` by sanitize_restored_queue;
            #    entries without the tag arrived in THIS process and cannot be
            #    assumed non-drainable.
            #
            #    Note: an inserted recovery entry (``SYNTHETIC_RECOVERY_KIND``)
            #    also lacks ``RESTORED_QUEUE_KEY``, so case 1b also catches the
            #    second-Resume press (no separate case 3 needed).
            #
            # 2. Interrupted + ALL entries restored: allow; insert recovery at
            #    position 0. Or a sign-in put-back heads it: Resume sends that.
            #
            # When allow_restored_queue is False (agent-tool callers:
            # session_retry, session_continue): any queue is refused, matching
            # the pre-PR behavior. Restored cards must not be auto-dispatched
            # by an agent call without explicit human choice.
            # Imported here: this body runs on chat_handlers' globals.
            from kiro_crew import crew_pause

            if not (past_automatic_queue and crew_pause.only_automatic_queued(slot)) and (
                not allow_restored_queue
                or not _is_interrupted(slot, below_wakes=below_wakes)
                or not (put_back or all(e.get(RESTORED_QUEUE_KEY) for e in slot._queue))
            ):
                raise SlotContinueRefusal("queued messages pending", "slot_queue_pending")
        # Imported here: this body runs on chat_handlers' globals.
        from kiro_crew.dashboard.deferred_approvals import turn_waits_on_approval

        if turn_waits_on_approval(slot):
            raise SlotContinueRefusal("approval pending", "slot_approval_pending")
        # A long turn can push the request it continues out of the window. The guard
        # below counts its tool rows over the older saved rows, as the slot row's
        # has_conversation does, and the older rows are read here only for that
        # request's marks. Read before the probes, so prepare_dispatch stays the last await.
        _owner_id = str(getattr(state, "owner_id", "") or "")
        counts = (slot._disk_older_count, slot._disk_older_durable_count)
        # Imported here: this module's functions run on chat_handlers' globals.
        from kiro_crew.dashboard import archived_prefix

        # Asked again at the insert, for a newer row. Not only there: an idle chat's window
        # may let go of its first rows during the awaits below, and this request with them.
        marks, older_unread = await archived_prefix.continued_request_marks(
            getattr(state, "conversation_log", None), slot, _owner_id, below_wakes=below_wakes
        )
        if replaced is not None and replaced():
            raise SlotContinueRefusal("not found", "slot_not_found", status=404)
        if app_request_replay_refused(slot, marks):
            raise SlotContinueRefusal(APP_ROW_REPLAY_MESSAGE, APP_ROW_REPLAY_CODE)
        # Background sub-agents are still running (or waiting to start) for this
        # slot. `slot.running` is False here — the parent turn ENDS while its
        # children keep going — so nothing above catches this, and the widened
        # gate below makes it the common shape rather than the rare one (before
        # this endpoint accepted a settled transcript, a parent that finished
        # cleanly after `spawn_run` was refused only incidentally, by
        # `_is_interrupted`).
        #
        # It has to be refused HERE rather than left to the queue: a synthetic
        # recovery entry satisfies `is_system_injection_item`, so
        # `_dequeue_next_system_message` drains it straight through the
        # `hold_users` gate that exists to stop exactly this (chat_runner) — the
        # hold only holds plain USER messages. A parent turn would start and
        # interleave tool calls and repository writes with its own children's
        # completion injections. `api_chat` holds an automated send for the
        # same reason (the person's own composer send runs, which is their
        # choice); Continue has nowhere to queue to, so it refuses.
        #
        # Children guard — see _subagents_attached_response for the three
        # probes and why each is load-bearing. `effective_session_key`, never
        # `f"dashboard:{slot.key}"`: a channel-born slot's children register
        # under the channel key, and the dashboard-prefixed form silently
        # matches nothing — `_history_key_for`'s own docstring says as much.
        # After a crash, until the boot registers or refuses this chat's cut runs, a
        # Resume would repeat their spawn: refused as if they ran. Read before the probe
        # too: a hold released while it awaits is a run registered after its snapshot.
        from kiro_crew import subagent_crash_resume

        subs = getattr(state, "subagents", None)
        held = subagent_crash_resume.holds(subs, effective_session_key(slot))
        subagents_denied = await _subagents_attached_response(
            state, slot, effective_session_key(slot), "continue"
        )
        if replaced is not None and replaced():
            raise SlotContinueRefusal("not found", "slot_not_found", status=404)
        if subagents_denied is None and (
            held or subagent_crash_resume.holds(subs, effective_session_key(slot))
        ):
            subagents_denied = web.json_response(
                {
                    "error": "sub-agents are running",
                    "code": "slot_subagents_running",
                    "runs": [],
                    "queued": [],
                    "queued_partial": False,
                    "deliveries_inflight": 0,
                },
                status=409,
            )
        if subagents_denied is not None:
            raise SlotContinueRefusal(
                "sub-agents are running", "slot_subagents_running", response=subagents_denied
            )
        if prepare_dispatch is not None:
            # After the last probe: a re-check that must await (a policy read
            # kept off the event loop). It may raise SlotContinueRefusal; the
            # synchronous before_dispatch below still runs with no await between
            # it and the insert.
            await prepare_dispatch()
            if replaced is not None and replaced():
                raise SlotContinueRefusal("not found", "slot_not_found", status=404)
        # A failed read or a moved count leaves the window to decide whether there is
        # something to continue. The marks a read found stand. A request that could not be
        # found takes every limit the marks leave open (``RequestMarks``). A chat with no
        # request at all, which only the older rows make continuable, is taken as a
        # card's: its limits, never a person's authority.
        window_decides = older_unread or (
            (slot._disk_older_count, slot._disk_older_durable_count) != counts
        )
        floor = holds_conversation(slot.messages, older_rows=False)
        if not older_unread and not marks.opened and not floor:
            marks = marks._replace(card=True, page=True)
        if not (floor if window_decides else _has_conversation(slot)):
            raise SlotContinueRefusal("nothing to continue", "slot_empty")
        # The same session start has already failed twice in a row with nothing
        # but Resume presses between the attempts. Continue would re-issue the
        # identical ``session/new`` a third time: the turn has no registered
        # session, so it starts one, and nothing about the request changed
        # since the last two walls. This is the one refusal that reads the
        # transcript's CONTENT rather than its shape, and it is not a
        # readiness gate (see the docstring): the evidence is the slot's own
        # two tagged rows, not a probe that can be wrong forever, and typing a
        # message is still allowed -- a user row ends the streak, so a typed
        # retry that fails once gets its Resume back. The first failure keeps
        # today's behaviour exactly: one Resume, same continuation, same words.
        failures = session_start_failure_streak(slot.messages)
        if failures >= _SESSION_START_REPEAT_REFUSAL_AT:
            raise SlotContinueRefusal(
                f"the agent session failed to start {failures} times in a "
                "row; Resume would run the same start again. Restart the "
                "gateway (kirocrew restart), then send your message again.",
                "session_start_repeat",
            )

        # _is_interrupted does not AUTHORIZE the continue — it only picks which
        # body to inject. Both are true statements about their own case, and
        # getting this wrong is not cosmetic: telling a model that finished
        # cleanly that it was "interrupted before it finished" sends it looking
        # for half-done work that does not exist.
        interrupted = _is_interrupted(slot, below_wakes=below_wakes)
        # Imported here: this body runs on chat_handlers' globals.
        from kiro_crew.dashboard.cut_turn import resume_meta, rows_to_continue

        turn_rows = rows_to_continue(slot.messages, below_wakes=below_wakes)
        # In a chat where nobody has spoken yet, the request is a message no person typed (a
        # webhook's). Its own rows alone say how its turn ran, never those of the message
        # before it, and one that does not say takes a card's limits. The press adds no
        # person's rights to it (below): the sender of that text would get them.
        unspoken_rows = (
            []
            if marks.opened or holds_spoken_row(slot.messages)
            else unspoken_request_rows(turn_rows)
        )
        if unspoken_rows:
            marks = archived_prefix.request_marks(reversed(unspoken_rows), _owner_id, slot)
            if marks.crew is None:
                marks = marks._replace(card=True, page=not marks.card or marks.page)
        if require_interrupted and not interrupted:
            # session_retry's own refusal: a turn that finished, or that the user
            # ended with Stop, is not a failure to re-run. Continue would carry on
            # from it, but a retry verb must never become a way for another
            # session to make this one produce a fresh answer on top of a good one.
            raise SlotContinueRefusal(
                "the last turn did not fail; there is nothing to retry",
                "turn_not_failed",
            )
        resume = _MANUAL_CONTINUE_MSG
        if interrupted:
            asked = directive_user_origin if person_asked is None else person_asked
            resume = _MANUAL_RESUME_MSG if asked else _AUTO_RESUME_MSG
        resume_payload = ""
        resend_meta: dict[str, Any] = {}
        # A restart's cut turn whose message never reached the agent gets that message.
        from kiro_crew.dashboard import restart_unsent

        restarted = restart_unsent.bind(state, slot) if interrupted else None
        unsent = unsent_resend(turn_rows, slot._unsent_resends) if interrupted else None
        if unsent is not None:
            # Function-local: this owner runs on chat_handlers' globals, which do
            # not carry this name.
            from kiro_crew.dashboard.chat_utils import RecoveryPayload

            resume, resend_meta = unsent
            resume_payload = RecoveryPayload.ORIGINAL
        # ``dispatch_guard`` (when given) is entered around the final check, the
        # containment snapshot and the insert -- all synchronous -- and may raise
        # SlotContinueRefusal on entry (a caller that must not wait on a lock the
        # snapshot's readers take refuses instead of stalling the loop).
        from contextlib import nullcontext  # this part runs on the facade's globals

        with dispatch_guard() if dispatch_guard is not None else nullcontext():
            if before_dispatch is not None:
                # Synchronous, under the lock, with no await between it and the
                # insert below: a caller whose authority was decided before the lock
                # (session control) re-checks it at the last point where refusing
                # still changes nothing.
                before_dispatch()
            # circular import: session_control imports this package's modules at module level.
            from kiro_crew.dashboard import card_send
            from kiro_crew.dashboard.deny_override import OUTSIDE_TEXT_META_KEY
            from kiro_crew.dashboard.session_control import containment_meta

            # Admission stamp + provenance: recovery-kind entries are subject
            # to drain re-validation like any other externally admitted content, and
            # provenance follows the CALLER — the same request-identity split as
            # api_chat. An app hitting Continue on its own slot must not gain the
            # authenticated-human flag that gates session-mutating effects.
            # The request being continued is a Dashboard card's: so is the continuation, with
            # the same limits (the drain reads the mark off the entry).
            _now = archived_prefix.request_marks(
                reversed(unspoken_rows or turn_rows), _owner_id, slot
            )
            _is_card = _now.card or marks.is_card()
            _card_meta = {card_send.CARD_ORIGIN_META_KEY: True} if _is_card else {}
            _is_senders = _is_card and not (_now.page or marks.is_page())
            from kiro_crew.dashboard.deny_override import (
                is_teammate_session,
                teammate_wrote_in_slot,
            )
            from kiro_crew.shared_crew import turn_sender as _senders

            _teammate = bool(directive_teammate_origin) and is_teammate_session(slot)
            # Who pressed joins the turn's senders, but for a request nobody typed.
            _presser = directive_teammate_origin if _teammate and not unspoken_rows else ()
            # Everyone whose words the continued turn ran, which it runs again; None
            # when this process cannot name them all (a restart), so no chat mode.
            # A request the older rows could not show may be a teammate's too.
            _unread = marks.unknown and teammate_wrote_in_slot(state, slot)
            _reached = (
                None
                if _now.unnamed or marks.unnamed or _unread
                else _senders.merge(_now.senders, marks.senders)
            )
            _outside = (
                (directive_owner_origin is False and not _teammate)
                or _reached is None
                or (marks.is_outside() if _now.outside is None else _now.outside)
            )
            _resume_meta = {
                **containment_meta(state, slot),
                **(extra_meta or {}),
                **resend_meta,
                **resume_meta(slot.messages, turn_rows),
                **_card_meta,
                OUTSIDE_TEXT_META_KEY: _outside,
            }
            from kiro_crew import crew_pause as _crew_pause
            from kiro_crew.dashboard import stop_report_hold
            from kiro_crew.dashboard.slot_queue_repository import stamp_typed_for_check

            # A Continue ends a Stop's hold: the reports it kept follow this turn.
            stop_report_hold.release(state, slot)
            # And its mark: only a Stop pressed from here on ends this recovery.
            _crew_pause.forget_stop(slot)
            if not put_back:
                _queue_id = slot.queue_insert(
                    0,
                    resume,
                    kind=SYNTHETIC_RECOVERY_KIND,
                    payload=resume_payload,
                    meta=_resume_meta,
                    directive_user_origin=(
                        directive_user_origin and not (_card_meta or unspoken_rows)
                    ),
                    directive_owner_origin=(
                        directive_owner_origin is True
                        and not (_card_meta or _outside or unspoken_rows)
                    ),
                    directive_teammate_origin=(
                        _senders.UNNAMED
                        if _reached is None
                        else (
                            _senders.merge(_presser, _reached)
                            if not (_card_meta or _outside)
                            else ()
                        )
                    ),
                    directive_channel_origin=directive_channel_origin,
                )
                if restarted is not None and unsent is not None:
                    # A restart that cuts this resend too records it again.
                    restart_unsent.note_sent(state, slot, _queue_id, restarted)
                if _is_senders:
                    from kiro_crew.dashboard.slot_queue_repository import stamp_outside_sender

                    stamp_outside_sender(slot, _queue_id)
                # It goes on with the last turn (``turn_own_words.with_asked_words``).
                stamp_typed_for_check(slot, _queue_id, slot._typed_for_check)
                if (_outside or _card_meta) and _reached:
                    # A turn that takes no mode still runs their words: whatever it
                    # starts rests on them too (``turn_sender.RESTS_ON_KEY``).
                    for _item in slot._queue:
                        if _item.get("id") == _queue_id:
                            _item[_senders.RESTS_ON_KEY] = _senders.merge(_presser, _reached)

    # The queue entry is already committed; audit failure must not strand it.
    try:
        sel().log_tool_invocation(
            session_key=_history_key_for(slot.key),
            agent=getattr(slot, "agent", "") or "kirocrew",
            source="dashboard",
            tool_name="dashboard_continue",
            tool_kind="command",
            outcome="ok",
            metadata={"slot": slot.key, **({"via": via} if via else {})},
        )
    except Exception:
        logger.warning("continue: SEL audit failed (slot %s)", slot.key, exc_info=True)
    started = await _start_next_queued_turn(state, slot)
    if not started:
        # Lost a race for the queue entry (a concurrent dequeue consumed it).
        # The turn is running either way, so this is not an error for the caller.
        logger.info("continue: queue entry consumed by a concurrent dequeue (slot %s)", slot.key)
    state.push_slots_update()
    return "resumed" if interrupted else "continued"


def session_start_failure_streak(messages: list[dict]) -> int:
    """How many session starts in a row failed at the tail of *messages*.

    Walks back from the newest row counting ``error`` rows stamped with
    ``SESSION_START_FAILED_KIND`` (the structural tag ``chat_runner`` writes
    from the exception, never from the prose). Every row that is not the
    conversation's floor is walked past -- the ``inject`` row a Resume press
    lands as, tool rows, notices -- so two failures separated only by the user
    pressing Resume are consecutive. The walk stops at the first row that IS
    new information: a user or assistant row with content (a typed retry is a
    new attempt and starts the count over), an error row of any OTHER kind (a
    connection-lost row is a different failure, not a third start), or a row
    that OPENS a turn of its own -- a nudge, a sub-agent completion, or an
    ``inject`` whose kind begins new work (``_TURN_OPENING_INJECT_KINDS``,
    the mirror of ``INJECT_KIND_OPENS_TURN`` in ``RecoveryCard.tsx``) -- since
    a failure before such a row belongs to a different turn and must not cost
    this turn its first Resume. A typed ``/agent`` switch line (``meta.announced``) stops it
    too, though the picker's switch notice is walked past: the next start runs
    on the agent the person just typed, not the one whose starts failed. A ``recovery`` inject resumes the SAME turn and
    is walked past, which is what makes two Resume-separated failures
    consecutive.

    The transcript is the count because nothing else can hold it: a start
    that never answered registered no session, so the per-session
    ``consecutive_failures`` counter in ``SessionManager.record_failure`` is
    never reached for it. Mirrors ``sessionStartFailureStreak`` in
    ``website/src/pages/chat/ErrorCard.tsx``; the two must agree, or the card
    hides a Resume the server would have honoured (or offers one it refuses).
    """
    streak = 0
    for m in reversed(messages):
        role = m.get("role")
        meta = m.get("meta")
        if role == "error":
            kind = meta.get("kind") if isinstance(meta, dict) else None
            if kind == SESSION_START_FAILED_KIND:
                streak += 1
                continue
            break
        if is_stop_event_row(m):
            break
        if role in ("nudge", "subagent"):
            break
        if role == "inject" and (
            isinstance(meta, dict) and meta.get("injectKind") in _TURN_OPENING_INJECT_KINDS
        ):
            break
        # A typed ``/agent`` switch line puts the next start on another agent,
        # so a failure before it is not that agent's: the count starts over.
        if role == "assistant" and isinstance(meta, dict) and meta.get("announced") is True:
            break
        if is_gateway_subagent_card(m):
            continue
        if role in ("user", "assistant") and m.get("content") and not is_system_notice(role, meta):
            break
    return streak


def unsent_resend(
    messages: list[dict], record: tuple[dict[str, Any], str, dict[str, Any]] | None
) -> tuple[str, dict[str, Any]] | None:
    """The message the last turn failed to send, as text and queue meta, or None.

    A ``memory_unavailable`` error is raised while the turn's context is still
    being prepared, so the agent's own session never holds that message, and the
    generic resume body would have it finish the request before this one. When
    it is a person's own dashboard prompt the agent did not consume, the failing
    turn records its error row with the text and attachment lists it was handed
    in the slot's ``_unsent_resends`` (``turn_failures._unsent_resend``).

    The resend is that record's text, never a row's: a row can be rewritten in
    place or rebuilt from disk under the same ``mid``. It is offered only while
    the newest turn-anchor row IS the recorded error row object, so a rebuilt
    window or a later turn keeps Resume's usual body. A restart that cut such a
    turn before its prompt went out leaves a signed record the next start binds
    to its interruption row (``restart_unsent.bind``); any other restart keeps
    the usual body.
    """
    if record is None:
        return None
    error_row, text, meta = record
    # Rows that open, answer or end a turn. Any other row (a preparation chip, a
    # skill load, a wire-only marker, a sub-agent card) is passed over on the way back.
    # So is a typed ``/agent`` switch line: it answers no turn, and the message
    # before it still never reached an agent.
    anchor_roles = ("user", "inject", "nudge", "subagent", "assistant", "tool", "error")

    def _typed_switch(m: dict) -> bool:
        meta = m.get("meta")
        return (
            isinstance(meta, dict)
            and meta.get("announced") is True
            and is_system_notice(m.get("role"), meta)
        )

    anchor = next(
        (
            m
            for m in reversed(messages)
            if m.get("role") in anchor_roles
            and not is_gateway_subagent_card(m)
            and not _typed_switch(m)
        ),
        None,
    )
    if anchor is not error_row:
        return None
    return text, dict(meta)


def _is_stop_event(m: dict) -> bool:
    """True when *m* is the card recorded because the user pressed Stop.

    Thin alias over ``state.is_stop_event_row`` — the predicate lives there
    (next to ``parse_cls_meta``, its one dependency) so the slot-summary
    builder can share it without importing this handler module.
    """
    return is_stop_event_row(m)


def _is_interrupted(slot: _ChatSlot, *, below_wakes: bool = False) -> bool:
    """True when the transcript shows a turn that ended without a reply.

    Thin adapter over ``state.is_turn_interrupted``, which owns the scan of the newest
    turn, and with *below_wakes* over ``cut_turn.cut_turn_end``, which finds a turn a
    restart cut that only wake-ups have followed. Shared with the slot-summary builder so
    the Continue endpoint, the composer's Resume gate, and the sidebar's
    ``interrupted`` field can never disagree about what an interruption is.
    """
    # Imported here: this module's functions run on chat_handlers' globals.
    from kiro_crew.dashboard.cut_turn import cut_turn_end

    return is_turn_interrupted(slot.messages) or (
        below_wakes and cut_turn_end(slot.messages) is not None
    )


async def api_chat_slot_end_wait(request: web.Request) -> web.Response:
    """POST /api/chat/slots/{slot}/end-wait — ask the sleeping `wait` tool to
    return early. Body: ``{"wait_id": "..."}``.

    Cooperative, and deliberately NOT a cancel. The tool sleeps in a separate
    MCP subprocess that runs no listener, so there is nothing to signal: the
    request is parked on the slot and collected by the tool on its next
    keepalive poll (see WAIT_PING_SECS — bounded at 5s). The turn then continues
    with a normal tool result, which is the whole point of not routing this
    through /stop: /stop can only end a wait as collateral of killing the
    session, losing in-flight results and paying a respawn.

    ``wait_id`` is required and must match the sleep currently in flight. That
    rejects the two races a slot-scoped flag would have accepted: a click landing
    after the wait already elapsed, and a click from a stale tab still showing a
    previous wait's countdown.
    """
    state: DashboardState = request.app["state"]
    name = request.match_info["slot"]
    slot = state._slots.get(name)
    if not slot:
        return _slot_not_found()
    denied = deny_app_slot_access(request.get("app", ""), slot, name, "slot_end_wait")
    if denied is not None:
        return denied
    body, body_err = await read_bounded_json(request, allow_absent=True)
    if body_err is not None:
        return body_err
    assert body is not None  # read_bounded_json returns (dict, None) on success
    wait_id = str(body.get("wait_id") or "").strip()
    if not wait_id:
        return web.json_response(
            {"error": "wait_id required", "code": "wait_id_required"}, status=400
        )
    current = slot._wait_state or {}
    if current.get("wait_id") != wait_id:
        return web.json_response(
            {"error": "no such wait in flight", "code": "wait_not_in_flight"}, status=409
        )
    slot._end_wait_request = wait_id
    # The button, not a session: clears any requester a session_end_wait left
    # behind, so the woken tool reports the user as the one who ended it.
    slot._end_wait_by = ""
    sel().log_tool_invocation(
        session_key=_history_key_for(name),
        agent=getattr(slot, "agent", "") or "kirocrew",
        source="dashboard",
        tool_name="dashboard_end_wait",
        tool_kind="command",
        outcome="success",
        metadata={"slot": name, "wait_id": wait_id},
    )
    return web.json_response({"ok": True})
