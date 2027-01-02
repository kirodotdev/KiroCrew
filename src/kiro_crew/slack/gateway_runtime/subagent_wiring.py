"""Build the sub-agent manager and the callbacks it reports through.

``_init_subagents`` snapshots the recovery ladder and wires the manager's
callbacks: the status and event frames, spawn approval, the orphan notices, and
``_subagent_done``, the one consumer every terminal report goes through. That
consumer resolves the parent's tab, composes the report, peeks at the wave, and
hands the completion to the wave digest and then to its delivery route. This
module also owns the manager reads made off the loop, the scale coalescer, and
which slot governs a workflow step's spawn.

Orchestrator fields read: ``_background_tasks``, ``_batch_progress``, ``_cfg``,
``_owner_id``, ``ctx_builder``, ``dashboard_state``, ``sessions``, ``slack``.
Orchestrator fields written: ``_subagent_coalescer_inst``, ``subagent_mgr``.

Composed by :mod:`kiro_crew.slack.gateway`, whose globals its functions run on;
see :mod:`kiro_crew.slack.gateway_runtime`.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import asyncio

    from kiro_crew.slack.gateway import (
        ORPHAN_NOTICE_OWED,
        OUTCOME_FAILED,
        SUBAGENT_COMPLETION_META_KEY,
        SUBAGENT_COMPLETION_PREFIX,
        Any,
        GatewayOrchestrator,
        HostSpawnDecision,
        LLMEvent,
        SubagentDelivery,
        SubagentEventCoalescer,
        SubagentInfo,
        SubagentManager,
        _compose_subagent_completion,
        _injection_notice_outcome,
        _queued_depth_off_loop,
        dashboard_slot_key,
        deliver_spawn_approval,
        drain_idle_parent_queue_for_stall,
        format_subagent_usage,
        load_window_off_loop,
        logger,
        redact_and_truncate,
        redact_credentials,
        redact_exfiltration_urls,
        resolve_max_subagents,
        safety_override,
        single_completion_meta,
        subagent_event_slot,
    )


async def _subagent_work_pending(manager: Any, parent_session_key: str) -> bool:
    """Whether *parent_session_key* still has sub-agents running or QUEUED.

    Asked through ``SubagentManager.has_pending_work_for_async``, whose store
    ``count_pending`` runs on the task store's writer thread: the synchronous
    entry takes the SQLite connection on this loop, and a wait there freezes
    every session's turn behind it. A manager double without the async sibling
    is asked synchronously -- the pre-queue behaviour those doubles model, and
    the same probe ``dashboard.handlers.messaging._spawn_on_loop`` makes for
    ``spawn_async``.
    """
    import inspect

    entry = getattr(manager, "has_pending_work_for_async", None)
    if inspect.iscoroutinefunction(entry):
        return bool(await entry(parent_session_key))
    return bool(manager.has_pending_work_for(parent_session_key))


async def _subagent_queued_count(manager: Any, parent_session_key: str) -> int:
    """This parent's QUEUED spawn count, read off-loop like
    :func:`_subagent_work_pending` (which also counts the running ones)."""
    return await _queued_depth_off_loop(manager, parent_session_key)


async def _subagent_batch_pending(manager: Any, batch_id: str) -> bool:
    """Whether any member of *batch_id* is still outstanding, read off-loop for
    :func:`_subagent_work_pending`'s reason: the store half of
    ``batch_members_pending`` is a ``fetch_pending_by_batch`` on the connection
    this loop would otherwise block on."""
    import inspect

    entry = getattr(manager, "batch_members_pending_async", None)
    if inspect.iscoroutinefunction(entry):
        return bool(await entry(batch_id))
    return bool(manager.batch_members_pending(batch_id))


async def _subagent_nested_live(manager: Any, batch_id: str) -> bool:
    """Whether a member of *batch_id* has nested work outstanding, store rows
    included, read off-loop for :func:`_subagent_batch_pending`'s reason. A
    manager with no async entry answers False here; the digest still makes its
    own in-memory check."""
    import inspect

    entry = getattr(manager, "wave_has_live_nested_spawns_async", None)
    if inspect.iscoroutinefunction(entry):
        return bool(await entry(batch_id))
    return False


#: Session-key prefixes of a workflow RUN's step sessions, each followed by
#: ``<run_id>:``: per-call (``wf:``), pooled worker, unpooled call, and the
#: memory-scoped worker key.
_WORKFLOW_STEP_PREFIXES = ("wf:", "wf-pool:", "wf-unpooled:", "wf-worker:")


def _spawn_parent_slot(parent_key: str, workflow_service: Any) -> str:
    """The dashboard slot whose Trust governs a spawn parented on *parent_key*.

    A workflow step runs in its own ``<prefix>:<run_id>:...`` session, which no
    tab displays. Its spawns answer to the chat that STARTED the run: the registry
    records that origin ``session_key`` only after the run route proved the
    caller is that session. An unknown run or a blank origin yields ``""``, so
    the spawn prompts exactly as before.
    """
    if not parent_key:
        return ""
    if not parent_key.startswith(_WORKFLOW_STEP_PREFIXES):
        return subagent_event_slot(parent_key)
    run_id = parent_key.split(":", 2)[1]
    registry = getattr(workflow_service, "registry", None)
    try:
        handle = registry.get(run_id) if run_id and registry is not None else None
    except Exception:
        logger.warning("spawn slot: workflow run %s lookup failed", run_id, exc_info=True)
        return ""
    origin = str(getattr(handle, "session_key", "") or "")
    return subagent_event_slot(origin) if origin else ""


def _subagent_coalescer(self: GatewayOrchestrator) -> "SubagentEventCoalescer":
    """Lazily construct the scale coalescer (needs dashboard_state +
    subagent_mgr, both wired after __init__)."""
    if self._subagent_coalescer_inst is None:
        from kiro_crew.subagent_scale import SubagentEventCoalescer

        _state = self.dashboard_state

        def _bcast_all(t: str, d: dict) -> None:
            if _state:
                _state.broadcast_ws(t, d)

        def _bcast_subs(t: str, d: dict) -> None:
            if _state:
                _state.broadcast_ws_subagent_subscribers(t, d)

        self._subagent_coalescer_inst = SubagentEventCoalescer(
            _bcast_all,
            _bcast_subs,
            lambda: self.subagent_mgr.running_count if self.subagent_mgr else 0,
        )
    return self._subagent_coalescer_inst


def _init_subagents(self: GatewayOrchestrator) -> None:
    """Initialize the subagent manager."""
    from kiro_crew.recovery.ladder import configure_default_ladder
    from kiro_crew.recovery_schedule import follow_recovery_schedule

    # The process recovery ladder takes its schedule from config HERE because
    # this step is unconditional and runs before the task runner, the
    # dashboard and any chat slot — i.e. before any layer can decide a
    # retry, and outside the event-loop failure branch that would otherwise
    # be the first to want a delay. A saved change of either key reaches it
    # through the applier subscribed next.
    configure_default_ladder(self._cfg)
    follow_recovery_schedule()

    # Per-slot WS events route by EXACT slot-key match in the frontend —
    # `subagent_event_slot` maps a parent session key to the tab that
    # displays it (cron-born tabs are `cron-<id>`, channel-born tabs their
    # transcript stem), falling back to the legacy prefix-strip when no
    # tab is open. A raw `removeprefix("dashboard:")` here left the
    # Subagents panel permanently empty for cron/channel-born sessions.
    _event_slot = subagent_event_slot

    async def _broadcast_subagent_status(
        info: SubagentInfo,
        event: str,
        selected_slot_name: str = "",
    ) -> None:
        """Broadcast subagent status change via WS for per-slot tracking."""
        if not self.dashboard_state:
            return
        try:
            slot = selected_slot_name or _event_slot(info.parent_session_key)
            agents = (
                self.subagent_mgr.running_agents_for(info.parent_session_key)
                if self.subagent_mgr
                else []
            )
            running = len(agents)
            payload = {
                "running": running,
                "id": info.id,
                "event": event,
                "slot": slot,
                "agents": agents,
            }
            logger.info(
                "📡 subagent_status WS: event=%s slot=%s running=%d agents=%d",
                event,
                slot,
                running,
                len(agents),
            )
            self.dashboard_state.broadcast_ws("subagent_status", payload)
        except Exception:
            logger.info("Failed to broadcast subagent %s status", info.id, exc_info=True)

    async def _subagent_done(info: SubagentInfo) -> None:
        # A synthetic flush-only record is NOT a wave member (see
        # SubagentManager.force_digest_flush): it exists only to force the
        # wave's pending digest chunk out when its hold deadline expired.
        # Every per-member side effect below must be skipped for it — a
        # terminal WS event, orchestration accounting or a done/ok counter
        # bump would invent an agent that never ran.
        _flush_only = getattr(info, "_digest_flush_only", False) is True
        parent_key = info.parent_session_key
        try:
            _parent_slot_name, _injection_slot, _injection_slot_name = await self._parent_tab(
                parent_key
            )
        except Exception:
            # A restored tab whose window cannot be read is treated as closed:
            # the parent's own route delivers the completion now, rather than
            # leaving it to the next start's re-announce.
            logger.warning(
                "Subagent %s: the tab showing %s could not be read; "
                "delivering its completion through the parent's own route",
                info.id,
                parent_key,
                exc_info=True,
            )
            _parent_slot_name, _injection_slot = "", None
            _injection_slot_name = subagent_event_slot(parent_key)

        if not _flush_only:
            await _broadcast_subagent_status(info, "done", _injection_slot_name)
        report = _compose_subagent_completion(info, _flush_only=_flush_only)

        # ── Batch accounting + wave digest (scale plumbing) ──
        # Every batch member is accounted here (the single completion
        # consumer for all terminal paths). Waves larger than the digest
        # threshold deliver ONE consolidated injection turn when the wave
        # finishes, instead of N per-agent turns — at 60-100 agents the
        # per-agent turns are the parent-context flood (N full LLM turns)
        # and bury the 2 failures among 58 successes.
        # (Type guards: test doubles pass MagicMock infos whose attrs are
        # truthy mocks — only real str/int batch identity participates.)
        _batch_id = getattr(info, "batch_id", "")
        _batch_total = getattr(info, "batch_total", 0)
        if not isinstance(_batch_id, str):
            _batch_id = ""
        if not isinstance(_batch_total, int):
            _batch_total = 0
        if _flush_only and not _batch_id:
            # A flush-only record without wave identity has nothing to
            # release and MUST NOT fall through to the per-agent routing
            # below — that would inject a completion turn for an agent that
            # never ran.
            return
        # The awaits on the wave-accounting path run BEFORE this
        # member touches the wave record. Everything from reading
        # ``_batch_progress`` to the hold-or-flush decision below is then a
        # single synchronous block, so a sibling completion can never close
        # the wave between this member writing its result line and deciding
        # how that line is delivered: the closer's settle set always carries
        # every member its digest names. While this member awaits, its own
        # report hold is still armed, so no sibling closes the wave on it.
        # The membership lookup is skipped when this member's count alone
        # closes the wave.
        _no_batch_pending = False
        _nested_live = False
        if _batch_id and not _flush_only and self.subagent_mgr:
            _peek = self._batch_progress.get(_batch_id)
            _peek_done = _peek["done"] if _peek is not None else 0
            if not (_batch_total > 0 and _peek_done + 1 >= _batch_total):
                try:
                    _members = await _subagent_batch_pending(self.subagent_mgr, _batch_id)
                    _no_batch_pending = not _members
                except Exception:
                    _no_batch_pending = False
            # A completion that may close the wave reads the members' nested
            # work here too: a child queued only in the task store is a store
            # read, which the synchronous digest block must not make. A
            # sibling landing during this await cannot close the wave: this
            # member's done-count contribution has not landed and its report
            # hold is still armed.
            if _no_batch_pending or (_batch_total > 0 and _peek_done + 1 >= _batch_total):
                try:
                    _nested_live = await _subagent_nested_live(self.subagent_mgr, _batch_id)
                except Exception:
                    _nested_live = False
        wave = self._subagent_wave_digest(
            info,
            report=report,
            _flush_only=_flush_only,
            _batch_id=_batch_id,
            _batch_total=_batch_total,
            _no_batch_pending=_no_batch_pending,
            _injection_slot_name=_injection_slot_name,
            _nested_live=_nested_live,
        )
        if wave is None:
            return

        # ── Route completion back to the originating session ──
        await self._route_completion(
            info,
            announce=wave.announce,
            body=wave.body,
            title=report.title,
            sub_meta=wave.sub_meta,
            carried=wave.carried,
            flush_only=_flush_only,
            parent_key=parent_key,
            slot_name=_parent_slot_name,
            slot=_injection_slot,
            event_slot=_injection_slot_name,
        )

    assert self.sessions is not None
    assert self.ctx_builder is not None

    def _is_yolo() -> bool:
        # ``gateway --approval yolo``'s grant is the dashboard's only: a dashboard
        # parent passes it on through its stored session policy instead.
        so = safety_override()
        return so.is_active() and so.is_cli_launch is not True

    def _spawn_slot_resolver(request_id: str) -> str:
        """Resolve slot from spawn request_id (spawn:{agent_id})."""
        agent_id = request_id.removeprefix("spawn:")
        info = self.subagent_mgr.get(agent_id) if self.subagent_mgr is not None else None
        # A workflow step's spawn resolves to the run's origin chat.
        slot = _spawn_parent_slot(
            info.parent_session_key if info else "",
            getattr(self.dashboard_state, "workflow_service", None),
        )
        logger.info(
            "_spawn_slot_resolver: rid=%s agent_id=%s info=%s slot=%s",
            request_id,
            agent_id,
            info is not None,
            slot,
        )
        return slot

    async def _approve_subagent(
        event: LLMEvent, parent_session_key: str = ""
    ) -> bool | HostSpawnDecision:
        # A running child's tool prompt. An answer given with nobody asked comes
        # back as the host's, so the parent's crew log does not record it as a
        # person's. Built per request: a tool request's id is counted per
        # connection, so two children can ask with the same one at once.
        causes: list[str] = []
        approve = self._interactive_approval(
            "subagent",
            slot_resolver=_spawn_slot_resolver,
            on_host_decision=lambda _request_id, cause: causes.append(cause),
        )
        approved = await approve(event, parent_session_key)
        return HostSpawnDecision(approved, causes[0]) if causes else approved

    # The spawn gate's instance of the same callback, differing in the
    # unreachable behaviour. It is a separate closure because the one above is
    # wired as ``on_tool_approval``: a mid-run tool prompt has no terminal path
    # that could report the refusal, so raising there would turn a recoverable
    # park into a lost turn. Its answers given with nobody asked are keyed by
    # the request's unique ``spawn:<id>``.
    _host_decided: dict[str, str] = {}
    _approve_spawn_gate = self._interactive_approval(
        "subagent",
        slot_resolver=_spawn_slot_resolver,
        raise_when_unreachable=True,
        on_host_decision=_host_decided.__setitem__,
    )

    async def _spawn_approve(
        request_id: str, description: str, parent_session_key: str = ""
    ) -> bool | HostSpawnDecision:
        # Channel-side delivery FIRST. A spawn parented on
        # a live channel conversation (Telegram, …) is best answered where the
        # human already is, with that channel's own Approve/Deny/Trust
        # keyboard. The seam returns True/False when the channel surfaced the
        # prompt and got a press, a HostSpawnDecision when the prompt's wait
        # elapsed unpressed; None means no channel hook owns this session,
        # or the hook could not surface it here — either way, fall through to
        # the unchanged Slack-DM/dashboard gate below (which still raises
        # SpawnApprovalUnreachable when no surface is attached).
        channel_decision = await deliver_spawn_approval(request_id, description, parent_session_key)
        if channel_decision is not None:
            return channel_decision
        event = LLMEvent(kind="permission_request", request_id=request_id, title=description)
        approved = await _approve_spawn_gate(event, parent_session_key)
        cause = _host_decided.pop(request_id, None)
        return approved if cause is None else HostSpawnDecision(approved, cause)

    # Debounced slots push: keep slots[].subagents_running and
    # slots[].subagents_queued live for every
    # SSE consumer (composer busy affordance, Board "working" lane, and
    # external readers of the slots stream). Without this, the field is
    # only fresh on a full GET — serialize_slots() computes it at call
    # time but nothing pushed on sub-agent lifecycle transitions. The
    # 0.2s coalesce window collapses batch spawns into one push. Covers
    # the reaper too: _force_reap fires subagent_done through the same
    # on_event path.
    _slots_push_pending = False

    def _flush_slots_push() -> None:
        nonlocal _slots_push_pending
        _slots_push_pending = False
        if self.dashboard_state:
            self.dashboard_state.push_subagent_patch()

    def _schedule_slots_push() -> None:
        nonlocal _slots_push_pending
        if _slots_push_pending:
            return
        _slots_push_pending = True
        asyncio.get_running_loop().call_later(0.2, _flush_slots_push)

    def _tab_queued_depth(parent_key: str, slot_name: str, extra: dict) -> object:
        """The queued depth a ``subagent_queued`` frame carries: its tab's sum.

        Several parents can route to one tab (a cron tab's ``cron:<job>:<run>``
        and ``cron:<job>:<agent>`` runs). The client reducer sets the tab's
        count from each frame, and the slot list sums the published depths by
        tab, so a frame carrying only its own parent's depth would disagree
        with the next slots push and the count would flip between the two.
        The frame therefore carries this parent's depth plus every other
        parent's published depth on the same tab. A non-int depth is passed
        through unchanged for the client to ignore.
        """
        own = extra.get("queued")
        if not isinstance(own, int) or isinstance(own, bool) or not self.subagent_mgr:
            return own
        total = max(own, 0)
        for other, depth in self.subagent_mgr.published_queued_depths().items():
            if other != parent_key and _event_slot(other) == slot_name:
                total += depth
        return total

    async def _subagent_event(etype: str, info: SubagentInfo, extra: dict) -> None:
        if not self.dashboard_state:
            return
        slot_name = _event_slot(info.parent_session_key)
        base = {"id": info.id, "slot": slot_name}
        # A nested run's cards draw in the tab its spawn tree started from. Its
        # parent's queued depth and wave start stay on the parent's own slot, the
        # one the slot list sums and ``batch_finished`` names. (Type guard: test
        # doubles pass MagicMock infos.)
        _root = getattr(info, "root_session_key", "")
        if (
            isinstance(_root, str)
            and _root
            and etype not in ("subagent_queued", "spawn_batch_started")
        ):
            base["slot"] = _event_slot(_root)
        # Batch identity rides every frame when present so the UI can
        # group/aggregate a wave without a lookup table. (Type guard:
        # test doubles pass MagicMock infos.)
        _ebid = getattr(info, "batch_id", "")
        if isinstance(_ebid, str) and _ebid:
            base["batch_id"] = _ebid
        if etype == "subagent_spawn":
            # Imported here: this function runs with the gateway's module globals.
            from kiro_crew.dashboard.computer_use_live_runs import run_started

            run_started(self.dashboard_state, info)
        if etype == "subagent_queued":
            extra = {
                **extra,
                "queued": _tab_queued_depth(info.parent_session_key, slot_name, extra),
            }
        if etype == "subagent_injection_failed":
            # The held wave members ride the event for the ledger below only:
            # delivery records are not part of the UI frame.
            held_deliveries = list(extra.get("held_deliveries") or ())
            extra = {key: value for key, value in extra.items() if key != "held_deliveries"}
            # Show error in UI + queue for LLM context on next turn.
            slot = self.dashboard_state.get_slot(slot_name)
            if slot is not None and getattr(slot, "window_pending", False) is True:
                # A parent tab restored as a sidebar row loads its window
                # before the card is appended, with the read off the loop.
                # A window that cannot be read is treated as no tab: the
                # frame below still reaches the UI.
                try:
                    await load_window_off_loop(slot)
                    slot = self.dashboard_state.get_slot(slot_name)
                except Exception:
                    logger.warning(
                        "Subagent %s: the tab %s could not be read; "
                        "its failure card is sent as a frame only",
                        info.id,
                        slot_name,
                        exc_info=True,
                    )
                    slot = None
            if slot:
                # Imported here: this function runs with the gateway's module globals.
                from kiro_crew.preview_text import clip_preview

                task_preview = clip_preview(redact_and_truncate(info.task or ""), 100)
                error_text, _ = redact_exfiltration_urls(extra.get("error", "timed out"))
                error_text, _ = redact_credentials(error_text)
                # The visible transcript card must state the run's real
                # outcome, same as the queued LLM copy: this event fires for
                # every terminal state whose report could not be injected,
                # not only successful completions.
                outcome_line = _injection_notice_outcome(info)
                picked = info.picked_model
                if isinstance(picked, str) and picked:
                    picked = redact_and_truncate(picked)
                usage = format_subagent_usage(info.credits, info.elapsed)
                slot.append(
                    "assistant",
                    f"{SUBAGENT_COMPLETION_PREFIX}\n"
                    f"Agent `{info.id}` failed: result delivery failed\n"
                    f"Task: {task_preview}\n\n"
                    f"Usage: {usage}\n\n"
                    f"Error: {error_text}\n"
                    f"Warning: Result delivery failed — {outcome_line}"
                    + (
                        "\nAlso not delivered, held in the same wave digest: "
                        + ", ".join(f"`{d.agent_id}`" for d in held_deliveries)
                        if held_deliveries
                        else ""
                    ),
                    "msg msg-a",
                    meta={
                        SUBAGENT_COMPLETION_META_KEY: single_completion_meta(
                            agent_id=info.id,
                            outcome=OUTCOME_FAILED,
                            agent_name=info.agent or "",
                            task=task_preview,
                            requested_model=info.requested_model or info.model or "",
                            resolved_model=info.resolved_model or "",
                            picked_model=picked,
                            backend=info.harness_backend,
                        )
                    },
                )
                # Queue failure for LLM context drain
                failure_msg = extra.get("failure_msg", "")
                if failure_msg:
                    failure_msg, _ = redact_exfiltration_urls(failure_msg)
                    failure_msg, _ = redact_credentials(failure_msg)
                    slot._pending_subagent_failures.append(failure_msg)
                    # A completed run keeps no delivered tombstone while its
                    # report is undelivered, and the drain that hands this
                    # notice to the parent writes it, keyed on the text. So do
                    # the wave digest members the notice names.
                    owed = held_deliveries
                    if info.outcome == "completed":
                        owed.insert(
                            0,
                            SubagentDelivery(
                                info.id,
                                info.elapsed,
                                info.credits,
                                leaked_process=(getattr(info, "_leaked_process", False) is True),
                            ),
                        )
                    if owed:
                        try:
                            slot.note_pending_subagent_delivery(failure_msg, owed)
                        except Exception:
                            logger.debug(
                                "Subagent %s: could not record the notice's delivery",
                                info.id,
                                exc_info=True,
                            )
                self.dashboard_state.push_slots_update()
                logger.warning(
                    "Injected timeout error for subagent %s into slot %s", info.id, slot_name
                )
            self.dashboard_state.broadcast_ws(etype, {**base, **extra})
        elif etype in ("subagent_chunk", "subagent_thinking", "subagent_tool_result"):
            # Heavy data (the agent's text, its reasoning, or one finished
            # call's input and result) — only to subscribed clients. At scale
            # (>threshold active agents) the coalescer absorbs text and
            # reasoning into the ~1s subagent_batch_chunks frame instead of a
            # per-event frame, and holds a call's result, never merged, until
            # the batch update carrying its buffered call frame has gone out.
            if self._subagent_coalescer().handle(etype, {**base, **extra}):
                return
            self.dashboard_state.broadcast_ws_subagent_subscribers(etype, {**base, **extra})
        else:
            # Lightweight status events — broadcast to all. High-frequency
            # deltas (tool/stalled/retrying) coalesce at scale into ONE
            # subagent_batch_update frame per tick; lifecycle events
            # (spawn/done/recovering/batch_*) always pass through.
            #
            # A child the reaper flagged stalled does not hold the parent's
            # user messages (``subagents_hold_user_messages``), yet nothing
            # else starts that drain: a message queued BEFORE the flag is set
            # stays queued until the next send or the wall-clock reap. Kick
            # the parent slot's drain here — before the coalescer can absorb
            # the UI frame — so the parked message starts now. The drain
            # re-reads the hold under the slot lock, so a live sibling keeps
            # the queue parked and a running slot is left alone.
            if etype == "subagent_stalled" and extra.get("stalled"):
                _drain = asyncio.ensure_future(
                    drain_idle_parent_queue_for_stall(self.dashboard_state, info.parent_session_key)
                )
                self.dashboard_state._background_tasks.add(_drain)
                _drain.add_done_callback(self.dashboard_state._background_tasks.discard)
            if self._subagent_coalescer().handle(etype, {**base, **extra}):
                return
            self.dashboard_state.broadcast_ws(etype, {**base, **extra})
            if etype == "subagent_done":
                # Imported here: this function runs with the gateway's module globals.
                from kiro_crew.dashboard.computer_use_live_runs import run_ended

                run_ended(self.dashboard_state, info)
            # subagents_running flips truth value exactly at spawn/done, and
            # subagents_queued changes with every queued-depth frame — push
            # (debounced) so slots-stream consumers stay live, and a client
            # that missed a depth frame is corrected by the next push.
            if etype in ("subagent_spawn", "subagent_done", "subagent_queued"):
                _schedule_slots_push()

    async def _orphan_notify(
        parent_session: str,
        msg: str,
        meta: dict | None = None,
        delivery: SubagentDelivery | None = None,
        visible: bool = True,
    ) -> bool | str:
        """Inject an orphan notification into the parent dashboard slot.

        Mirrors the subagent_injection_failed delivery: visible transcript
        card + queue into ``slot._pending_subagent_failures`` so the LLM
        drains it (as a digest with any other pending failures) on its next
        turn. Returns False when the slot is gone, so the manager
        falls through to the owner-DM path. ``msg`` is redacted by the
        manager before delivery; re-redact defensively anyway.

        ``meta`` carries the structured completion facts so the
        orphan row renders as a card without re-parsing its prose header.
        *delivery* is the tombstone the notice owes. It is recorded on the
        slot's ledger under the queued text, for the drain of that text to
        write, and ``ORPHAN_NOTICE_OWED`` tells the manager it was taken.
        ``visible=False`` queues the notice for the parent agent only: no row.
        """
        # Deliver to whichever tab shows the parent conversation, including a
        # channel-born one and a Task Runner result chat or workflow result tab
        # (``_displaying_slot``); only a parent with no tab wants the owner DM.
        if not self.dashboard_state:
            return False
        from kiro_crew.dashboard.state import _displaying_slot

        slot = _displaying_slot(self.dashboard_state, parent_session)
        if slot is None:
            return False
        slot_name = getattr(slot, "key", "") or dashboard_slot_key(parent_session)
        if getattr(slot, "window_pending", False) is True:
            # A parent tab restored as a sidebar row loads its window before
            # the notice is appended, with the read off the loop. A window
            # that cannot be read is treated as no tab, so the manager falls
            # through to the owner DM.
            try:
                await load_window_off_loop(slot)
            except Exception:
                logger.warning(
                    "The tab %s could not be read; its orphan notice goes to the owner",
                    slot_name,
                    exc_info=True,
                )
                return False
            slot = self.dashboard_state.get_slot(slot_name)
        if not slot:
            return False
        safe_msg, _ = redact_exfiltration_urls(msg)
        safe_msg, _ = redact_credentials(safe_msg)
        # A notice the parent agent has not drained yet is announced again at
        # the next start, because its tombstone waits for that drain. The agent
        # still gets it queued; the tab already shows the same row, so it is
        # not appended twice.
        agent_id = (meta or {}).get("agentId")
        shown = bool(agent_id) and any(
            row.get("content") == safe_msg
            and ((row.get("meta") or {}).get(SUBAGENT_COMPLETION_META_KEY) or {}).get("agentId")
            == agent_id
            for row in slot.messages
        )
        if not shown and visible:
            slot.append(
                "assistant",
                safe_msg,
                "msg msg-a",
                meta={SUBAGENT_COMPLETION_META_KEY: meta} if meta else None,
            )
        slot._pending_subagent_failures.append(safe_msg)
        owed = False
        if delivery is not None:
            try:
                slot.note_pending_subagent_delivery(safe_msg, [delivery])
                owed = True
            except Exception:
                logger.debug(
                    "Could not record orphan %s's notice delivery",
                    delivery.agent_id,
                    exc_info=True,
                )
        self.dashboard_state.push_slots_update()
        logger.info("Orphan notification injected into slot %s", slot_name)
        return ORPHAN_NOTICE_OWED if owed else True

    async def _orphan_dm(msg: str) -> bool:
        """Owner-DM fallback for orphan notifications (bell + Slack DM)."""
        safe_msg, _ = redact_exfiltration_urls(msg)
        safe_msg, _ = redact_credentials(safe_msg)
        delivered = False
        if self.dashboard_state:
            try:
                self.dashboard_state.notify("subagent", "Sub-agent orphaned by restart", safe_msg)
                delivered = True
            except Exception:
                logger.debug("Orphan bell notification failed", exc_info=True)
        try:
            if self.slack and self._owner_id:
                ch = await self.slack.open_dm(self._owner_id)
                if ch:
                    await self.slack.post_message(ch, safe_msg)
                    delivered = True
        except Exception as exc:
            logger.warning("Failed to send orphan notification to Slack DM: %s", exc)
        return delivered

    async def _health_notify(info: Any, text: str, *, reason: str = "") -> bool:
        """Wake the parent's dashboard chat with a run's health notice.

        With no run limit the parent model decides what a stalled child needs. Only a dashboard chat is woken: a cron, a channel thread or a
        sub-agent parent is not one, with or without a tab that shows it, and the
        run's completion still reaches it as before. The answer is whether the notice
        started the chat's turn: a chat that is running, paused, closing, stopped by
        its person or holding queued messages does not take it, nor does any chat
        once the fact *reason* names has passed (the run ended, or a stalled run
        streamed again or is inside a tool call: ``notice_fact_holds``).
        """
        state = self.dashboard_state
        parent = getattr(info, "parent_session_key", "") or ""
        # The parent's origin, not whether a tab shows it: a scheduled job or a channel
        # conversation with an open tab runs on its own session and takes no extra turn.
        if state is None or not parent.startswith("dashboard:") or not dashboard_slot_key(parent):
            return False
        # Imported here: the chat layer imports this one.
        from kiro_crew import crew_pause
        from kiro_crew.dashboard import stop_report_hold
        from kiro_crew.dashboard.chat_delivery import (
            COMMANDS_OFF_META_KEY,
            EXPANSIONS_OFF_META_KEY,
        )
        from kiro_crew.dashboard.chat_utils_injected_rows import (
            SUBAGENT_HEALTH_META,
            SUBAGENT_HEALTH_PROMPT_KIND,
            TEXT_INJECTED_META_KEY,
        )
        from kiro_crew.dashboard.chat_utils_slots import effective_session_key
        from kiro_crew.dashboard.handlers.messaging import _slot_for_parent
        from kiro_crew.dashboard.session_control import containment_meta
        from kiro_crew.dashboard.session_deliver import drain_behind_waiting
        from kiro_crew.subagent_manager.health_notice import notice_fact_holds

        slot = _slot_for_parent(state, parent)
        if slot is None or slot.executor == "remote":
            return False
        if getattr(slot, "window_pending", False) is True:
            await load_window_off_loop(slot)
        # The tab a stateless cron run falls back to is the job's, not the run's: its
        # turns run on another session, which has none of this run's context.
        if effective_session_key(slot) != parent:
            return False
        # Never left waiting: a notice that waits (a busy or paused parent) can outlive
        # the fact it states. A declined notice is offered again after the gap.
        stale = not notice_fact_holds(info, reason)
        if stale or slot.running or slot._queue or crew_pause.holds_automatic(slot):
            return False
        # A person's Stop keeps this tab's sub-agent reports for its next turn; a
        # notice about one of those children starts no turn there either.
        if stop_report_hold.holds(slot):
            return False
        text, _ = redact_exfiltration_urls(text)
        text, _ = redact_credentials(text)
        # Through the queue drain, the one dispatcher of kind-tagged injections, never a
        # turn started here: it reads the slot's admission under its lock (a closing
        # tab, a Stop, a sign-in hold, shutdown), bounds the turn by the chat's time
        # limit, draws the `inject` row and names the turn's actor from the kind. The
        # text is an automatic prompt, so commands and `$skill` expansions stay off, also
        # on a recovery's replay. The queue is empty here, so the notice is its head.
        # The entry names its run and reason: the drain waits for the slot's lock, and
        # at its last synchronous point before the dequeue it drops a notice whose run
        # ended or streamed again meanwhile (`_drop_stale_health_notices`).
        meta = {
            **containment_meta(state, slot),
            TEXT_INJECTED_META_KEY: True,
            COMMANDS_OFF_META_KEY: True,
            EXPANSIONS_OFF_META_KEY: True,
            SUBAGENT_HEALTH_META: {"id": info.id, "reason": reason},
        }
        queue_id = slot.queue_append(text, kind=SUBAGENT_HEALTH_PROMPT_KIND, meta=meta)
        if not await drain_behind_waiting(state, slot, set()):
            # Not started (refused, or dropped as stale): nothing is left waiting. The
            # drain can publish the slot while the notice is still queued, so the queue
            # as it is now is published after the removal.
            slot.queue_remove_by_id(queue_id)
            state.push_slots_update()
            return False
        state.push_slots_update()
        return True

    self.subagent_mgr = SubagentManager(
        sessions=self.sessions,
        ctx_builder=self.ctx_builder,
        on_done=_subagent_done,
        on_health_notice=_health_notify,
        max_concurrent=resolve_max_subagents(self._cfg),
        default_timeout=self._cfg.agent.subagent_timeout_secs,
        default_max_credits=self._cfg.agent.subagent_max_credits,
        stall_idle_secs=self._cfg.agent.subagent_stall_idle_secs,
        on_tool_approval=_approve_subagent,
        on_spawn_approval=_spawn_approve,
        is_yolo=_is_yolo,
        on_event=_subagent_event,
        on_orphan_notify=_orphan_notify,
        on_orphan_dm=_orphan_dm,
        completion_keep=self._cfg.agent.completion_keep,
        completion_keep_chars=self._cfg.agent.completion_keep_chars,
        # Rows that survived the restart are claimed by the manager's pump,
        # which the reaper start below kicks as soon as the loop yields --
        # that yield is ``run()``'s memory barrier. Hold the pump until
        # ``_start_subagent_dispatch_after_memory_ready`` opens it.
        defer_queue_dispatch=True,
        # The boot orphan sweep starts with the reaper below, before the dashboard
        # has restored the tabs its notices belong in. ``run()`` releases them
        # once the dashboard has rebuilt its tabs, channel ones included, and at
        # once for the API-only server or a start that failed.
        hold_orphan_notices=True,
    )
    # A parent that ends takes its children with it, on every backend. The
    # session lifecycle owns the boundary and drives both halves at each of its
    # parent-end paths, so no surface that closes, resets, discards or retires a
    # conversation needs a cancel call of its own. The manager is passed whole
    # rather than as two bound methods because the halves have to agree about
    # which runs they are talking about.
    self.sessions.set_child_teardown_handler(self.subagent_mgr)
    # Imported here: this function runs with the gateway's module globals.
    from kiro_crew.dashboard.computer_use_live_runs import spawn_place

    self.subagent_mgr.spawn_place = lambda parent, root: spawn_place(
        self.dashboard_state, parent, root
    )

    def _crash_wake(parents: frozenset[str]) -> None:
        # After a crash, the boot sweep's idle dashboard parents get one turn each.
        from kiro_crew.dashboard.crash_wake import schedule_crash_wakes  # not on a clean boot

        schedule_crash_wakes(self.dashboard_state, parents)

    self.subagent_mgr.on_crash_wake = _crash_wake
    self.subagent_mgr.start_reaper()
