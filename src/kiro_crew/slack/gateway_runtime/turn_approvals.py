"""The tool-approval callbacks unattended and channel turns ask.

The interactive approval that races the dashboard prompt against the Slack DM, the
check for an attached dashboard client, and the heartbeat's read-only gate.

Orchestrator fields read: ``_approval_mode``, ``_cfg``, ``_owner_id``,
``_background_tasks``, ``autonudge_svc``, ``dashboard_state``, ``sessions``, ``slack``.
Orchestrator fields written: none.

Composed by :mod:`kiro_crew.slack.gateway`, whose globals its functions run on;
see :mod:`kiro_crew.slack.gateway_runtime`.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    import asyncio
    import re
    import uuid

    from kiro_crew.slack.gateway import (
        _BACKGROUND_APPROVAL_SOURCES,
        DENY_CAUSE_APPROVAL_TIMEOUT,
        HEARTBEAT_KEY,
        Callable,
        DashboardState,
        GatewayOrchestrator,
        LLMEvent,
        SpawnApprovalUnreachable,
        ToolApprovalCallback,
        _auto_approve_reason,
        _is_heartbeat_safe_tool,
        _is_read_only_tool,
        _slot_is_trusted,
        command_invokes_git,
        dashboard_slot_key,
        escape_mrkdwn,
        is_read_only_bash,
        logger,
        name_grant,
        reads_unfamiliar_share,
        redact,
        redact_credentials,
        redact_exfiltration_urls,
        redact_for_display,
        redact_log_via_context,
        safety_override,
        sel,
    )


def _dashboard_client_attached(self: GatewayOrchestrator) -> bool:
    """Report whether an attached dashboard client could answer a prompt NOW.

    Asked at exactly one place: the dashboard-only fallback in
    ``_interactive_approval``. Reaching it means Slack has already had its
    turn — either no owner DM was configured, or posting the prompt to it
    raised and the callback fell through — so the question left is only about
    the dashboard, and a Slack term here would report a surface that
    demonstrably did NOT receive the prompt.

    Counts DASHBOARD-USER sockets, not every ``/api/ws`` registration. An app
    token registers as a client too, and the broadcast chokepoint sends it an
    owner-surface frame only if its manifest declared that event -- so an open
    app UI is not somebody who can answer the prompt, for the same reason a
    configured-but-failed Slack DM is not.

    Deliberately narrow, because a false "attached" merely restores today's
    behaviour while a false "detached" refuses a spawn a human WOULD have
    approved:

    * an unreadable client count is treated as attached;
    * no ``dashboard_state`` at all is genuinely no surface, but the caller
      reaches its own no-UI branch before asking, so that answer never
      refuses anything.
    """
    if self.dashboard_state is None:
        return False
    try:
        return int(self.dashboard_state.dashboard_user_ws_count()) > 0
    except Exception:
        logger.debug(
            "dashboard_user_ws_count failed; treating the dashboard as attached",
            exc_info=True,
        )
        return True


def _interactive_approval(
    self: GatewayOrchestrator,
    source: str,
    slot_resolver: Callable[[str], str] | None = None,
    nudge_key: str = "",
    *,
    raise_when_unreachable: bool = False,
    requester: str = "",
    on_host_decision: Callable[[str, str], None] | None = None,
    follows_approval_mode: bool = False,
) -> ToolApprovalCallback:
    """Return an approval callback that races dashboard vs Slack DM.

    Uses the same rich Block Kit message as the main-agent approval flow
    so users see full command text, security redactions, and Trust-session
    controls for background agents too.

    ``nudge_key`` names the monitoring loop whose cycle this callback serves,
    when one does. A channel-bound loop's turns are approved here rather than
    through the dashboard runner, so without it an unanswered prompt on this
    path records no evidence and such a loop keeps waking, being declined and
    spending its cycle cap -- while the expiry notice still promises a stop.

    ``raise_when_unreachable`` opts this callback into raising
    ``SpawnApprovalUnreachable`` instead of parking on a prompt no surface
    received. Only the spawn gate sets it, because only the spawn gate has a
    terminal path that can report the refusal to the calling agent; a mid-run
    tool approval parks on the prompt instead.

    ``requester`` names what asked, in plain text (a cron job's name, id and
    agent), shown on the Slack card, its fallback and the answered card.

    ``on_host_decision`` is told ``(request_id, cause)`` on every answer given
    with nobody asked: an auto-approve source, the ``--approval`` mode, the YOLO
    override, slot trust, no UI at all, or a prompt whose window closed on Slack or
    on the dashboard alone. *cause* is a ``DENY_CAUSE_*`` code when one names the
    host's reason (an expired window), ``""`` otherwise. A dashboard-only wait that
    is cancelled raises to such a caller instead of answering ``False``.

    ``follows_approval_mode`` makes the source answer as a channel turn does under
    the gateway's approval mode (the CLI ``--approval`` flag, else config
    ``agent.approval_mode``): under ``auto`` a call reaching this callback, which the
    tool gate did not deny, is approved like an ``auto_approve_sources`` one. A call
    under a held Bot limit, a low-fidelity child request and a host whose policy
    denies ``trust`` still go to the prompt. The gateway sets it only for an app
    turn whose session runs one of that app's own agents. Resolved when the
    callback is made, from the live config, as every channel resolves it per turn.
    """

    is_background = source in _BACKGROUND_APPROVAL_SOURCES
    if follows_approval_mode:
        # The channel dispatchers' own resolver, so the two cannot drift.
        from kiro_crew.slack.events_queue import _configured_approval_mode

        mode_auto = _configured_approval_mode(self) == "auto"
    else:
        mode_auto = False
    # A job name is user-authored. Folded to one visible line first, so a line
    # break or control character cannot draw a forged line (a fake "Approved")
    # on the card; then redacted and escaped once, because Slack parses entity
    # markup in the block text AND the top-level fallback text (a job named
    # ``<!channel>`` would notify the channel from either sink).
    # Redacted in display form: Slack renders emphasis away, so ``AKIA*<rest>*``
    # would show an intact key that a literal scan sees as split.
    requester_safe = escape_mrkdwn(
        redact_for_display(
            " ".join("".join(ch if ch.isprintable() else " " for ch in requester).split()),
            redact,
        )[0]
    )
    requester_md = f"From {requester_safe}" if requester_safe else ""

    def _mode_auto_permitted() -> bool:
        # Asked per call, as a cron job's ``auto`` is: a policy that denies
        # ``trust`` sends the call to the prompt instead.
        if not mode_auto:
            return False
        from kiro_crew.approval_mode_policy import session_mode_permitted

        return session_mode_permitted("trust")

    async def _approve(event: LLMEvent, parent_session_key: str = "") -> bool:
        request_id = str(event.request_id)

        def _by_host(approved: bool, cause: str = "") -> bool:
            if on_host_decision is not None:
                on_host_decision(request_id, cause)
            if not approved:
                from kiro_crew.llm_helpers import note_host_declined

                note_host_declined(cause)
            return approved

        def _by_mode(mode: str) -> bool:
            person_ask.answered_by_mode(event, mode)
            return _by_host(True)

        def _by_person(approved: bool, *, said_here: bool = False) -> bool:
            """Settle a person's answer. *said_here*: Approve on the Slack prompt, which
            says what a yes covers for the session as the dashboard's button does."""
            session_yes = session_approvals.take_session_yes(self.dashboard_state, approval_id)
            by = ""
            if approved and _person_only.get("yolo_answers"):
                by = take_mode_answer(self.dashboard_state, approval_id)
            elif approved and _mode_answers:
                # Drawn while no mode answered it, so a mode turned on since did, not a
                # person: the sweep of every waiting card says which, and a YOLO is live.
                by = take_mode_answer(self.dashboard_state, approval_id)
                if not by and (safety_override().is_active() or _chat_yolo()):
                    by = ANSWERED_BY_YOLO
            if approved and not by and (session_yes or said_here) and _mode_slot is not None:
                session_approvals.remember(_mode_slot, _kinds)
            person_ask.answered_by_mode(event, by)
            if approved and not by:
                note_persons_yes()
            return approved

        # Low-fidelity CHILD request: the structured security context is
        # absent, so every field a content-matching shortcut below would
        # judge (title, read-only classification, trust patterns) is
        # agent-authored. Unless its canonical MCP identity is verified
        # (``_child_grant_eligible`` below), only a mode that reads none of
        # them (``--approval yolo``, a live YOLO, slot trust, for a call the
        # mode may answer: ``_follows``) or the human
        # prompt at the end of this callback may approve such a request:
        # auto_approve_sources, an app's expiring grant, an app turn's ``auto``
        # and ``--approval reads`` are skipped for it. Strict ``is True``: real events
        # (AcpEvent) return a genuine bool; anything else (e.g. a mock
        # or a foreign event type) must not accidentally enter the
        # restricted path on a truthy non-bool.
        _child_lf = getattr(event, "child_low_fidelity", False) is True
        # Hoisted grant-eligibility — see
        # AcpEvent.child_unconditional_grant_eligible for which shortcuts
        # below read it (per-source auto-approve, an app turn's ``auto``, the
        # 'reads' mode, which MATCHES the agent-authored title). The outer
        # ``not _child_lf`` short-circuit keeps a foreign event type or
        # mock — which never entered the restricted path via the strict
        # ``_child_lf`` probe — eligible without consulting an attribute
        # it may not have; the property is only reached for a genuinely
        # low-fidelity event, with the same strict ``is True`` rationale
        # as ``_child_lf``.
        _child_grant_eligible = (not _child_lf) or (
            getattr(event, "child_unconditional_grant_eligible", False) is True
        )
        # A call under a moved Bot's limit its worker could not carry exactly
        # (``mate_held_rules``): marked by the unattended gate, or found here for
        # the parent session (a sub-agent of the Bot's worker). Of the shortcuts below
        # only YOLO approves it; else the person's prompt at the end can.
        from kiro_crew import mate_held_rules, person_ask
        from kiro_crew.agent_sdk.tool_input import stated_reason
        from kiro_crew.dashboard import answering_mode, session_approvals
        from kiro_crew.dashboard.approval_posture import take_mode_answer
        from kiro_crew.dashboard.deny_override import RUN_FOLLOWS
        from kiro_crew.dashboard.grant_answers import (
            ANSWERED_BY_TRUST,
            ANSWERED_BY_YOLO,
            on_trust,
        )
        from kiro_crew.late_approvals import note_persons_yes
        from kiro_crew.messaging import owner_grants
        from kiro_crew.subagent_backend_guards import BackendGuardHold

        # The limits it is held under, without the phrases a mode answers (a plan
        # approval's, a first AWS use's) or a person's yes below covers (a dangerous
        # cloud command's): the request itself names those (``_person_term``). When only
        # guard holds are marked, the Bot's own are read too, so the audit row below
        # can tell the two apart.
        _held_limits = person_ask.only_limits(mate_held_rules.current_held())
        if all(isinstance(limit, BackendGuardHold) for limit in _held_limits):
            _held_limits += await asyncio.to_thread(
                mate_held_rules.held_for, event, session_key=parent_session_key
            )
        # A call no rule may approve (``person_ask``: an LTS organisation's
        # ``ask`` on a KAS web call, the AWS access tool, a Kiro Agent plan handoff).
        # A cloud command that cannot be undone asks too, but not under YOLO and not
        # for a background source (cron, task runner, app, loop) or a sub-agent whose
        # parent is not a dashboard chat, which run it as before and leave an audit
        # row. The sub-agent scope is the one ``subagent_manager.run`` holds under.
        # The session a sub-agent's run follows, when a mode may answer for it
        # (``deny_override.RUN_FOLLOWS``): for a workflow step's, the chat that started
        # the run.
        _followed = RUN_FOLLOWS.get() if source == "subagent" else ""
        _root_key = _followed or parent_session_key
        if _root_key.startswith("subagent:") and self.dashboard_state is not None:
            # A nested run: the chat its spawn tree started from decides.
            from kiro_crew.dashboard.handlers.files import _subagent_parent_session_key

            _root_key = _subagent_parent_session_key(self.dashboard_state, _root_key)
        from kiro_crew.security import soft_confirm as _soft_confirm
        from kiro_crew.security.soft_confirm import person_drives

        _unattended = is_background or (source == "subagent" and not person_drives(_root_key))
        from kiro_crew.dashboard import chat_yolo

        # The channel's own YOLO (``/yolo on`` while YOLO is per chat): never a
        # background run's (cron, task runner, app, loop).
        _channel_yolo = not _unattended and chat_yolo.slack_channel_live(
            self.sessions, parent_session_key
        )
        # Whether a mode, or an earlier yes in the chat, may answer what it answers in the
        # owner's own sessions: not for an app's turn, nor for a sub-agent whose
        # spawn tree started from a turn outside the chat's mode or from an app
        # (``answering_mode.run_takes_mode``). Such a call keeps those asks, and takes the
        # gateway's YOLO and the slot's Trust as an ordinary request alone.
        # Nor for a run a non-owner's channel turn reached, which takes neither of those
        # two either (``messaging.owner_grants``).
        _withheld = owner_grants.asking_run_withheld()
        _follows = source != "app" and not _withheld and (source != "subagent" or bool(_followed))
        # The chat whose person answers for this call: its own YOLO reaches its
        # sub-agents, and its session keeps what the person said yes to.
        _mode_slot = None
        if _follows and self.dashboard_state is not None:
            if source == "subagent":
                _mode_slot = answering_mode.of_session(self.dashboard_state, _root_key).chat
            elif _root_key.startswith("dashboard:"):
                _mode_slot = (self.dashboard_state._slots or {}).get(dashboard_slot_key(_root_key))
        from kiro_crew.dashboard.effective_mode import chat_yolo_reaches

        def _chat_yolo() -> bool:
            if is_background or _mode_slot is None:
                return False
            return chat_yolo_reaches(_mode_slot, any_turn=source == "subagent")

        _yolo_live = self._approval_mode == "yolo" or (
            not _withheld and (safety_override().is_active() or _channel_yolo or _chat_yolo())
        )
        _held_limits = answering_mode.Answer(
            ANSWERED_BY_YOLO if _yolo_live and _follows else "", _mode_slot
        ).limits_left(_held_limits)
        _held_call = bool(_held_limits)
        # A run that follows its chat was judged when it started: the turn the chat runs
        # now (a job's wake that takes no grant) says nothing of it.
        _granted = source == "subagent" and _mode_slot is not None
        _on_trust = (
            _mode_slot is not None
            and not is_background
            and answering_mode.chat_trusts(_mode_slot, granted=_granted)
        )
        # An earlier yes to a cloud service counts while a mode answers. On none, each such
        # command asks and says why.
        _allowed = session_approvals.cloud_services(_mode_slot if _on_trust else None)
        _person_term = await person_ask.needs_person(
            event, soft_confirm=not (_unattended or _yolo_live), allowed=_allowed
        )
        if _unattended:
            await _soft_confirm.audit_unattended(
                event, session_key=parent_session_key, agent=source, surface=source or "background"
            )
        # A plan handoff alone, and where a mode may answer a first AWS use alone, are held
        # from every rule (a source's auto-approve, ``reads``) and answered by every approval
        # mode (an app turn's ``auto``, ``--approval yolo``, the YOLO override, the parent
        # chat's Trust), and their waiting card is not person-only, so a Trust or YOLO switch
        # answers it (``person_ask.held_past_trust``).
        _mode_answers: bool = (
            not _held_call
            and bool(_person_term)
            and not person_ask.term_past_mode(_person_term, "trust" if _follows else "")
        )
        # Passed only when set, so every other request is made exactly as before.
        _person_only: dict[str, Any] = {
            **({"person_only": True} if _person_term and not _mode_answers else {}),
            **person_ask.aws_card_mark(_person_term),
            **await person_ask.soft_card_mark(_person_term, event, _allowed),
            **person_ask.flagged_mark(event),
        }
        # Under the chat's Trust a yes to a held limit or a dangerous cloud command
        # covers its kind for the chat's session, as on the chat's own card.
        _kinds: tuple[str, ...] = ()
        if _on_trust:
            _services: tuple[str, ...] = ()
            if _person_term == _soft_confirm.TERM:
                _services = await _soft_confirm.held_services(event, _allowed)
            if _person_term in ("", _soft_confirm.TERM):
                _limits = [li for li in _held_limits if not isinstance(li, BackendGuardHold)]
                _kinds = session_approvals.held_kinds(_services, _limits)
            if _kinds:
                _covers = session_approvals.card_value(_kinds)
                _person_only.update(person_only=True, session_allow=_covers)

        async def _show(slack: Any, channel: str, ts: str, text: str) -> None:
            """Put *text* in place of an ended Slack card, best effort."""
            try:
                await slack.update_message(channel, ts, text=text)
            except Exception:
                logger.debug("Slack approval card not updated", exc_info=True)

        def _answered_with() -> Any:
            # A yes to the same kinds on another card of the chat answers this one.
            # Never a start held for a backend guard too, which only its own yes answers.
            _dash: Any = self.dashboard_state
            return session_approvals.answered_with(
                _mode_slot,
                () if _guard_held else _kinds,
                lambda: _dash.resolve_approval(approval_id, True),
            )

        from kiro_crew.subagent_backend_guards import guard_hold_in
        from kiro_crew.subagent_manager.admission.spawn_preview import whole_text

        # A start held for a backend guard: a bulk Trust or YOLO change is not a
        # person's answer to it, and its card offers a one-time answer only.
        _guard_held = guard_hold_in(mate_held_rules.current_held()) is not None
        if _guard_held:
            _person_only.setdefault("person_only", True)
        # Turning YOLO on answers a card a live YOLO would not have drawn.
        elif (
            _follows
            and _person_only.get("person_only")
            and _person_term in ("", _soft_confirm.TERM)
            and not mate_held_rules.past_yolo(_held_limits)
        ):
            _person_only["yolo_answers"] = True
        # What an app's expiring grant (``_trust_scope``) may answer: an ordinary call or a
        # plan handoff, for a request its own context or a verified identity vouches for.
        _vouched = _child_grant_eligible
        _scope_answers = (
            _vouched and not _held_call and not person_ask.term_past_mode(_person_term, "")
        )
        # Nor is it for a run a non-owner's channel turn reached: only the owner's press.
        if _withheld:
            _person_only.setdefault("person_only", True)
        _held_call = _held_call or bool(_person_term)
        # Trust and YOLO read nothing of the request, so they answer a low-fidelity
        # child's too, where a mode may answer; an app turn's ``auto`` does not.
        _mode_eligible = (_mode_answers or not _held_call) and (_follows or _vouched)
        _trust_grant_eligible = _child_grant_eligible and _mode_eligible
        if _held_call:
            _child_grant_eligible = False
        # A tool request's id is the backend's JSON-RPC id, counted per connection,
        # so two runtimes ask with the same one (each sub-agent's first is ``1``).
        # Every background source shares the dashboard's approval registry, so the
        # id registered there names THIS call; a reused id would replace the other
        # request's record and leave it waiting with no card. The backend is still
        # answered through the event's own id. A spawn id already names one agent,
        # and the spawn card and ``slot_resolver`` read its form, so it is kept.
        approval_id: str = (
            request_id
            if request_id.startswith("spawn:")
            else f"{request_id}-{uuid.uuid4().hex[:12]}"
        )
        # Background callers pass the authoritative parent session key. Prefer it
        # over a request-ID resolver because a tool permission ID names no agent,
        # unlike spawn approvals (``spawn:<agent_id>``). Treating a tool request ID
        # as an agent ID loses the dashboard slot and hides the approval prompt.
        # Trust is read from the authorization slot ``dashboard_slot_key`` names,
        # as before; a result tab's published name is used only for the prompt
        # slot below, never to grant Trust.
        parent_slot = dashboard_slot_key(parent_session_key)

        # NO heuristic fallback. A background caller (cron / taskrunner /
        # autonudge) that supplies neither an authoritative parent session
        # nor a ``slot_resolver`` has no owning conversation, and there is
        # no way to guess one. Borrowing "the first slot that is running"
        # hijacks an unrelated chat and is wrong in three directions at
        # once:
        #   * the prompt surfaces in a conversation that never raised it,
        #     with a truncated label and no provenance;
        #   * the Trust control resolves against that innocent slot, so
        #     trusting a cron's command grants blanket auto-approval to
        #     the borrowed session (and does nothing for the cron);
        #   * conversely, a borrowed slot that already has trust enabled
        #     silently auto-approves the background command below —
        #     privilege the cron was never granted.
        # Unowned approvals carry slot="" and are surfaced ONLY on the
        # global approvals surface (notification feed / /api/approvals).
        if parent_slot:
            approval_slot = parent_slot
        elif slot_resolver:
            try:
                approval_slot = slot_resolver(request_id) or ""
            except Exception:
                logger.warning("slot_resolver failed for %s", request_id, exc_info=True)
                approval_slot = ""
        else:
            approval_slot = ""

        # The prompt goes to the tab showing the parent, the one running its turn
        # first (including a Task Runner result chat or workflow result tab), while
        # Trust below is still read from ``approval_slot``.
        def _prompt_tab_for(state: Any, key: str) -> str:
            """The tab a prompt for session *key* belongs on, or ``""``."""
            if state is not None and key and callable(getattr(state, "get_slot", None)):
                try:
                    from kiro_crew.dashboard.state import _displaying_slot

                    slot = _displaying_slot(state, key)
                except Exception:  # noqa: BLE001 -- unreadable state keeps the published name
                    slot = None
                name = getattr(slot, "key", "") if slot is not None else ""
                if isinstance(name, str) and name:
                    return name
            from kiro_crew.session_surface import dashboard_tab_name

            return dashboard_tab_name(key) if key else ""

        prompt_slot = _prompt_tab_for(self.dashboard_state, parent_session_key) or approval_slot
        if parent_session_key.startswith("subagent:") and self.dashboard_state is not None:
            from kiro_crew.dashboard.handlers.files import _subagent_parent_session_key

            root_key = _subagent_parent_session_key(self.dashboard_state, parent_session_key)
            prompt_slot = (
                _prompt_tab_for(self.dashboard_state, root_key)
                or dashboard_slot_key(root_key)
                or approval_slot
            )

        # The slot whose Trust answers for the call: the parent's, from the authoritative
        # parent session key or an explicit slot_resolver -- never from a guess. The same
        # verdict the slot's own tool approvals take: the human's session flag OR a live
        # SafetyOverride scoped grant, re-checked here per request and never renewed.
        _ps = (
            (self.dashboard_state._slots or {}).get(approval_slot)
            if self.dashboard_state and approval_slot
            else None
        )
        if _withheld:
            _ps = None  # a slot's Trust is the owner's grant too
        elif source == "subagent" and _mode_slot is not None:
            _ps = _mode_slot  # the chat it follows, through a workflow's step too
        _ps_trusted = bool(_ps) and _slot_is_trusted(_ps, granted=_granted)
        _ps_answers = _ps_trusted and (_mode_eligible if on_trust(_ps) else _scope_answers)

        # Per-source auto-approve (e.g. cron, taskrunner, subagent). A request it cannot
        # vouch for goes on to the mode below when one answers it.
        if (
            source in self._cfg.hooks.get("auto_approve_sources", [])
            and not _held_call
            and (_child_grant_eligible or not (_ps_answers or (_yolo_live and _mode_eligible)))
        ):
            if not _child_grant_eligible:
                # The operator explicitly configured this source to run
                # UNATTENDED — nobody is watching the interactive window,
                # so parking a low-fidelity child request there would
                # stall the run for the full approval timeout and then
                # deny anyway. Fail closed fast instead (an approve is
                # still never allowed on agent-authored context).
                logger.warning(
                    "Fast-denying low-fidelity child request under "
                    "auto-approve source %s (unattended; title is "
                    "agent-authored)",
                    source,
                )
                return _by_host(False)
            logger.info("Auto-approving tool %s from source %s", event.title, source)
            return _by_host(True)

        # A source that follows the gateway's ``auto`` approval mode (an app
        # turn on its own agent), as a channel turn does. A held call other than a
        # plan handoff alone, or a low-fidelity child request, falls through to the
        # prompt below.
        if _trust_grant_eligible and _mode_auto_permitted():
            try:
                sel().log_api_access(
                    caller="config:approval_mode=auto",
                    operation=f"{source}.approval_mode_auto_approve",
                    outcome="ok",
                    resources=redact_log_via_context(event.title or ""),
                )
            except Exception:
                logger.warning("SEL audit failed for approval-mode auto-approve", exc_info=True)
            return _by_host(True)

        # CLI --approval flag override (composable test mode).
        # 'yolo' auto-approves all; 'reads' auto-approves read-only tools;
        # 'interactive' falls through to the standard flow.
        # 'yolo' is an UNCONDITIONAL grant (consumes no event data) so any
        # child qualifies; 'reads' classifies the
        # agent-authored TITLE, so it requires the composite fidelity.
        # 'yolo' answers a plan handoff alone and a first AWS use alone; 'reads'
        # does not (``_child_grant_eligible`` is False for any held call).
        if (self._approval_mode == "yolo" and _mode_eligible) or (
            self._approval_mode == "reads" and _child_grant_eligible
        ):
            # A shell command is a 'reads' grant only when the read-only
            # classifier accepts its own text and it runs no git, whatever its
            # title says: the title is agent-authored, and git reads
            # `.git/config`, whose `core.fsmonitor` / `core.hooksPath` name a
            # program no text classifier sees.
            _shell_command = getattr(event, "shell_command", None) or ""
            _reads_git = bool(
                getattr(event, "is_shell", False)
                and (not is_read_only_bash(_shell_command) or command_invokes_git(_shell_command))
            )
            # Nor is a Windows read of a share the tool gate asks for.
            _reads_share = await asyncio.to_thread(
                reads_unfamiliar_share,
                _shell_command if getattr(event, "is_shell", False) else None,
                getattr(event, "raw_tool_params", None),
                project_dir=getattr(event, "session_cwd", "") or "",
            )
            approve = self._approval_mode == "yolo" or (
                self._approval_mode == "reads"
                and not _child_lf
                and not _reads_git
                and not _reads_share
                and _is_read_only_tool(event.title or "")
            )
            if approve and self._approval_mode == "reads":
                # 'reads' is a NAME-shaped grant: it classifies the title,
                # and the shell resolves the command's program names again
                # through a PATH that can lead with agent-writable
                # directories — the same tier the dashboard's trust-reads
                # rung verifies. A refused name falls through to the
                # interactive prompt below (never a hard block), so a
                # PATH-shadowed program cannot ride the reads grant on an
                # unattended cron/autonudge turn. 'yolo' is unconditional
                # (consumes no event data) and stays unverified by design.
                _ng_refusal = await name_grant.refusal_for_event(event)
                if _ng_refusal is not None:
                    # Once per session for a platform-scope code (its text is a
                    # constant); the audit row below is still written per call.
                    if name_grant.should_log_decline(parent_session_key, _ng_refusal):
                        logger.warning(
                            "declining a reads-mode auto-approve: %s; the "
                            "request falls through to the interactive prompt",
                            _ng_refusal.log_text,
                        )
                    name_grant.log_decline(
                        source="background",
                        session_key=parent_session_key,
                        event=event,
                        refusal=_ng_refusal,
                        tier="cli_approval_reads",
                        metadata={"caller_source": source},
                        sel_factory=sel,
                    )
                    approve = False
            if approve:
                # Emit a SEL audit event so the audit trail records WHICH
                # mode auto-approved the tool. Downstream sites already
                # log the invocation itself; this captures the decision.
                try:
                    _safe = redact(event.title or "")
                    sel().log_api_access(
                        caller=f"cli:approval={self._approval_mode}",
                        operation=f"{source}.cli_approval_auto_approve",
                        outcome="ok",
                        resources=_safe,
                    )
                except Exception:
                    logger.warning(
                        "SEL audit failed for cli --approval auto-approve", exc_info=True
                    )
                return _by_mode(ANSWERED_BY_YOLO if self._approval_mode == "yolo" else "")

        # Every YOLO source: the gateway's grant, a Slack channel's own, and the own YOLO
        # of the dashboard chat this call's spawn tree started from.
        if _yolo_live and _mode_eligible:
            return _by_mode(ANSWERED_BY_YOLO)

        if self.dashboard_state:
            # Check if the parent slot is trusted (not all slots). When a
            # slot_resolver exists but returns falsy we do NOT fall back to
            # the all-slots rule: if the explicit resolver cannot find the
            # parent, widening trust scope would be unsound.

            def _sel_log(*, caller: str, operation: str, outcome: str, resources: str = "") -> None:
                try:
                    sel().log_api_access(
                        caller=caller,
                        operation=operation,
                        outcome=outcome,
                        resources=resources,
                    )
                except Exception:
                    logger.warning("SEL audit failed for trust check", exc_info=True)

            _safe_title = redact(event.title)

            _parent_slot_key = None if _withheld else approval_slot or getattr(_ps, "key", None)

            if _parent_slot_key:
                _ps_via_scope = _ps_trusted and _auto_approve_reason(_ps, False) == "trust_scope"
                # A Crew Mode card trust ("Trust this worker") is a slot trust
                # here like any other (``_slot_is_trusted``): it covers the
                # worker's spawn_run and its subagents' tools.
                if _ps_trusted and not _ps_answers:
                    # Slot IS trusted; a limit the Bot's move could not apply, a
                    # dangerous cloud command, a first AWS use, a backend guard hold or a
                    # request nothing vouches for blocks the auto-approve, so the audit
                    # names which.
                    _why = (
                        person_ask.held_audit_reason(_person_term, _held_limits)
                        if _held_call
                        else "scoped_trust_blocked_low_fidelity_child"
                    )
                    _sel_log(
                        caller=f"slot:{_parent_slot_key}",
                        operation=f"{source}.{_why}",
                        outcome="not_auto_approved",
                        resources=_safe_title,
                    )
                elif _ps_via_scope:
                    _sel_log(
                        caller=f"slot:{_parent_slot_key}",
                        operation=f"{source}.trust_scope_auto_approve",
                        outcome="ok",
                        resources=f"scope:{getattr(_ps, '_trust_scope', '')} {_safe_title}",
                    )
                    return _by_mode(ANSWERED_BY_TRUST)
                elif _ps_trusted:
                    _sel_log(
                        caller=f"slot:{_parent_slot_key}",
                        operation=f"{source}.scoped_trust_auto_approve",
                        outcome="ok",
                        resources=_safe_title,
                    )
                    return _by_mode(ANSWERED_BY_TRUST)
                elif _ps:
                    _sel_log(
                        caller=f"slot:{_parent_slot_key}",
                        operation=f"{source}.scoped_trust_not_trusted",
                        outcome="not_auto_approved",
                        resources=_safe_title,
                    )
                else:
                    _sel_log(
                        caller=f"slot:{_parent_slot_key}",
                        operation=f"{source}.scoped_trust_slot_not_found",
                        outcome="not_auto_approved",
                        resources=_safe_title,
                    )
            elif not slot_resolver:
                # No owning slot and no resolver at all. There is NO
                # implicit trust path here: an unowned background command
                # always prompts.
                #
                # An "all open conversations are trusted" rule does not
                # narrow this enough to be safe: for a single-user dashboard
                # with one trusted chat open -- the typical state -- `all()`
                # is trivially satisfied, so a cron's command would be
                # silently auto-approved with no prompt: privilege the job
                # was never granted, justified by trust the user granted to a
                # conversation the job has nothing to do with.
                #
                # Session trust means "auto-approve tools for THIS chat
                # session". An unattended job is not this session, so no
                # amount of session trust should speak for it. Operators who
                # do want a source to run unprompted have the explicit
                # opt-in above (``hooks.auto_approve_sources``), which is
                # consent for that source rather than a side effect of
                # trusting a chat.
                _sel_log(
                    caller=f"source:{source}",
                    operation=f"{source}.unowned_no_implicit_trust",
                    outcome="not_auto_approved",
                    resources=_safe_title,
                )
            else:
                # Resolver existed but failed -- fall through to interactive approval
                _sel_log(
                    caller=f"source:{source}",
                    operation=f"{source}.scoped_trust_fallthrough",
                    outcome="not_auto_approved",
                    resources=_safe_title,
                )

        # Post approval buttons to Slack DM if available. Not for a Crew Mode crew
        # member's request (its spawn, its subagents) once the routing is live: the
        # conductor's card is the one place it is decided. Read from the lineage the
        # slot frame reads, so a released crew member gets its buttons again; off
        # while ``crew_mode.APPROVAL_ROUTING_LIVE`` is, and on any fault.
        _crew_member = False
        if approval_slot and self.dashboard_state is not None:
            try:
                from kiro_crew import crew_mode

                if crew_mode.APPROVAL_ROUTING_LIVE:
                    from kiro_crew.dashboard.session_control_parts.crew_filing import (
                        _frame_parents,
                    )

                    _crew_member = bool(
                        crew_mode.live_stamps(
                            self.dashboard_state._slots or {},
                            _frame_parents(self.dashboard_state),
                            settled=crew_mode.lineage_is_settled(),
                        ).get(approval_slot, ("", False))[0]
                    )
            except Exception:
                logger.debug("Bot check failed for %s", approval_slot, exc_info=True)
        if self.slack and self._owner_id and not _crew_member:
            try:
                # Resolve parent thread context for threaded approval prompts
                thread_ts: str | None = None
                channel: str | None = None
                if parent_session_key and self.sessions:
                    channel = self.sessions.get_channel(parent_session_key)
                    thread_ts = self.sessions.get_thread(parent_session_key)
                    if not thread_ts and channel:
                        # Slack ts format: "{epoch_seconds}.{microseconds}" — pure digits + one dot
                        if re.fullmatch(r"\d+\.\d+", parent_session_key):
                            thread_ts = parent_session_key
                    if not thread_ts:
                        # A threaded cron does not claim its own inherited
                        # thread, so cron:<id> has no recorded outbound
                        # anchor and the ts-shaped fallback above cannot match
                        # it. Resolve the job's own thread_ts so the approval
                        # buttons a threaded run is blocked on thread under
                        # the human's thread instead of posting top-level.
                        thread_ts = self._cron_outbound_thread(parent_session_key)
                is_dm = not channel
                if not channel:
                    channel = await self.slack.open_dm(self._owner_id)
                    thread_ts = None
                from dataclasses import replace

                from kiro_crew.late_approvals import card_secs
                from kiro_crew.slack.handler import (
                    _build_approval_blocks,
                    _pending_approvals,
                    _PendingApproval,
                )

                # The prompt says what a yes on it covers, as the dashboard's button does.
                _risk = person_ask.soft_card_text(_person_only)
                _flag = person_ask.FLAG_NOTICE if person_ask.flagged(event) else ""
                _scope = session_approvals.scope_line(_person_only.get("session_allow", ""))
                # A start held for a backend guard, or a card whose yes covers the
                # session, which no other grant's press may stand for: no Trust button.
                _no_trust = _guard_held or bool(_kinds)
                opens = "" if event.tool_input else whole_text()
                if opens and not is_dm:
                    # A session in the owner's own DM keeps that channel's id.
                    try:
                        in_dm = channel.startswith("D") and channel == await self.slack.open_dm(
                            self._owner_id
                        )
                    except Exception:  # noqa: BLE001 -- the short card still goes out
                        logger.debug("Could not look up the owner's DM", exc_info=True)
                        in_dm = False
                    opens = opens if in_dm else ""
                blocks = _build_approval_blocks(
                    # In the owner's DM a start's card shows the whole of what starts.
                    replace(event, tool_input=opens) if opens else event,
                    is_dm=is_dm and not _no_trust,
                    source=source,
                    notice="\n".join(filter(None, [_risk, _flag, _scope and f"{_scope}."])),
                )
                if requester_md:
                    blocks.append(
                        {"type": "context", "elements": [{"type": "mrkdwn", "text": requester_md}]}
                    )
                title_safe, _ = redact_exfiltration_urls(event.title)
                title_safe, _ = redact_credentials(title_safe)
                title_safe = escape_mrkdwn(title_safe)
                fallback = f"🔐 [{escape_mrkdwn(source)}] Approve: {title_safe}?"
                if requester_safe:
                    fallback += f" ({requester_safe})"
                approval_ts = await self.slack.post_blocks(
                    channel, blocks, fallback, thread_ts  # type: ignore[arg-type]
                )

                # Create a pending approval that the interactive handler can resolve.
                # Use a dummy provider — the actual approve/reject is handled by
                # returning True/False from this callback.
                pending = _PendingApproval(
                    provider=None,  # type: ignore[arg-type]
                    request_id=request_id,
                    session_key=parent_session_key,
                    one_time=_no_trust,
                )
                key = f"{channel}:{approval_ts}"
                _pending_approvals[key] = pending

                # Also request via dashboard if available
                dashboard_future = None
                if self.dashboard_state:
                    dashboard_future = asyncio.ensure_future(
                        self.dashboard_state.request_approval(
                            approval_id,
                            source,
                            event.title,
                            tool_input=event.tool_input or whole_text(),
                            tool_purpose=stated_reason(event),
                            slot=prompt_slot,
                            is_background=is_background,
                            requester=requester,
                            **_person_only,
                        )
                    )

                    # When dashboard resolves, also resolve the Slack future
                    def _on_dashboard_done(fut: asyncio.Future) -> None:  # type: ignore[type-arg]
                        if fut.cancelled() or fut.exception():
                            return
                        result = "approved" if fut.result() else "rejected"
                        if not pending.future.done():
                            pending.future.set_result(result)

                    dashboard_future.add_done_callback(_on_dashboard_done)

                # Wait for either Slack or dashboard approval. Background
                # sources (no human present) deny-fast on a short window
                # instead of burning the full 2h human window, unless the run goes on.
                approval_timeout = card_secs(
                    DashboardState._BACKGROUND_APPROVAL_TIMEOUT_SECS
                    if is_background
                    else DashboardState._APPROVAL_TIMEOUT
                )
                # Read by the cleanup below, which runs on a cancelled wait too.
                outcome = "cancelled"
                _on_slack = False
                try:
                    with _answered_with():
                        outcome = await asyncio.wait_for(pending.future, timeout=approval_timeout)
                    _on_slack = dashboard_future is None or not dashboard_future.done()
                    # Answered on Slack or the dashboard: a loop paused for
                    # approval in this thread resumes.
                    if nudge_key:
                        from kiro_crew.autonudge import release_approval_hold_for

                        release_approval_hold_for(nudge_key, why="an approval was answered")
                except asyncio.TimeoutError:
                    outcome = "expired"
                    # Nobody answered on either surface -- this branch also
                    # cancels the dashboard future below, so it is the single
                    # authoritative "unanswered" point for a channel-bound
                    # loop's cycle. Record it so the loop stops on its next
                    # wake instead of spending the rest of its cap.
                    if nudge_key:
                        try:
                            svc = self.autonudge_svc
                            if svc is not None:
                                svc.notify_approval_stalled(nudge_key)
                        except Exception:
                            logger.debug("autonudge.notify_approval_stalled failed", exc_info=True)
                finally:
                    _pending_approvals.pop(key, None)
                    # Resolve dashboard approval if Slack responded first. A wait that
                    # ended unanswered decides nothing: its card is retired below.
                    if self.dashboard_state and outcome in ("approved", "rejected"):
                        self.dashboard_state.resolve_approval(approval_id, outcome == "approved")
                    if dashboard_future and not dashboard_future.done():
                        dashboard_future.cancel()
                    # The answered card keeps who asked: it is the record the
                    # user scrolls back to.
                    status = {"approved": "✅ Approved", "cancelled": "Closed"}.get(
                        outcome, "🚫 Rejected"
                    )
                    resolved = f"🔐 *{title_safe}* — {status}"
                    if requester_md:
                        resolved += f"\n{requester_md}"
                    # Beside the answer, which the network does not hold up, and shown
                    # for a cancelled wait too: its buttons answer nothing now.
                    shown = asyncio.ensure_future(_show(self.slack, channel, approval_ts, resolved))
                    held = getattr(self, "_background_tasks", None)
                    if isinstance(held, set):
                        held.add(shown)
                        shown.add_done_callback(held.discard)

                if outcome == "expired":
                    return _by_host(False, DENY_CAUSE_APPROVAL_TIMEOUT)
                if pending.answer_failed:
                    # An Approve or Trust press that broke before it was carried out.
                    from kiro_crew.deny_notice import DENY_CAUSE_ANSWER_FAILED

                    return _by_host(False, DENY_CAUSE_ANSWER_FAILED)
                return _by_person(outcome == "approved", said_here=_on_slack)
            except Exception:
                logger.debug("Slack approval failed, falling back to dashboard", exc_info=True)

        # Fallback: dashboard only
        if self.dashboard_state:
            # The single park-with-nobody-attached point. Every non-human
            # shortcut above has already been evaluated and skipped, and the
            # Slack branch either was not taken or fell through after failing
            # to post — so "nobody received this prompt" is now the only
            # remaining reading, which is what makes the check sound here and
            # nowhere else.
            if raise_when_unreachable and not self._dashboard_client_attached():
                raise SpawnApprovalUnreachable("no dashboard client is connected")
            with _answered_with():
                approved = await self.dashboard_state.request_approval(
                    approval_id,
                    source,
                    event.title,
                    tool_input=event.tool_input or whole_text(),
                    tool_purpose=stated_reason(event),
                    slot=prompt_slot,
                    is_background=is_background,
                    requester=requester,
                    **_person_only,
                    on_host_decision=(
                        None
                        if on_host_decision is None
                        else lambda cause: on_host_decision(request_id, cause)
                    ),
                )
            waiting = asyncio.current_task()
            if not approved and waiting is not None and waiting.cancelling():
                # The wait answers ``False`` when its turn is cancelled: nobody said it.
                from kiro_crew.deny_notice import DENY_CAUSE_TURN_ENDED

                return _by_host(False, DENY_CAUSE_TURN_ENDED)
            return _by_person(approved)
        if _child_lf or _held_call:
            # No human surface answered and none of the (skipped)
            # shortcuts may speak for an agent-authored request, for a call a
            # held Bot limit covers, or for one only a person may answer
            # (``person_ask``): fail closed.
            return _by_host(False)
        return _by_host(True)  # no UI → auto-approve

    return _approve


# ------------------------------------------------------------------
# Heartbeat tool approval — strict allowlist, no UI prompt
# ------------------------------------------------------------------
async def _heartbeat_approval(
    self: GatewayOrchestrator, event: LLMEvent, _parent_session_key: str = ""
) -> bool:
    """Tool-approval callback for heartbeat sessions.

    Heartbeat runs unattended on a timer — there is no human to click an
    approval button.  We auto-approve only tools whose TRUSTED identity
    ``_is_heartbeat_safe_tool`` accepts (the core heartbeat allowlist and the
    edition's pinned additions, each qualified to its owning server; a
    read-only, git-free shell command) and reject everything else with a
    SEL audit event.

    This is the "Option A" mitigation for the heartbeat security review
    on blanket ``AUTO_APPROVE`` was rejected because polled
    external content (CR comments, ticket bodies) is untrusted; a strict
    name-based allowlist gives heartbeat the tool access it needs while
    keeping the write surface closed to deny-by-default.

    Both approve and deny outcomes emit SEL audit events
    (``log_tool_invocation``) so operators can audit every permission
    decision made on behalf of an unattended heartbeat session.
    """
    title = (event.title or "").strip()
    # Tool titles are LLM-originated input. Redact before any external
    # surface — SEL audit AND dashboard-visible logger warnings —
    # per the security-controls "never trust LLM output" guideline.
    safe_title = redact(title)
    # The audit row names what the decision keyed on. On a trusted event that
    # is the ``server/tool`` identity (a real ``fs_read`` displays as ``Read``,
    # so the title alone would record a different name than the one judged);
    # on an untrusted event the trusted fields prove nothing, so the redacted
    # title -- the possibly forged input that was refused -- stays the label.
    audit_label = safe_title or "<unknown>"
    if event.mcp_identity_trusted and event.tool_name:
        audit_label = (
            f"{event.mcp_server_name}/{event.tool_name}"
            if event.mcp_server_name
            else event.tool_name
        )

    def _audit(outcome: str, *, critical: bool = False, **metadata: str) -> None:
        """Emit a SEL ``log_tool_invocation`` event.

        With ``critical=True`` the write is synchronous and raises on
        failure — callers must decide whether the underlying permission
        decision can proceed without an audit trail. The approve path
        passes ``critical=True`` and treats SEL failure as fatal
        (deny-by-default, preserve audit invariant). The deny path
        tolerates SEL failure because the tool is rejected regardless.
        """
        sel().log_tool_invocation(
            session_key=HEARTBEAT_KEY,
            source="heartbeat",
            agent="kirocrew-heartbeat",
            tool_name=audit_label,
            tool_kind=event.tool_kind,
            outcome=outcome,
            request_id=event.request_id,
            metadata=metadata or None,
            critical=critical,
        )

    from kiro_crew import person_ask
    from kiro_crew.constants import DENY_CAUSE_AUDIT_UNAVAILABLE
    from kiro_crew.llm_helpers import note_host_declined

    _person_term = await person_ask.needs_person(event)
    if _person_term:
        # A call only a person may approve (``person_ask``): the heartbeat has
        # nobody to ask, so it refuses the call, never approves it.
        try:
            _audit("denied", reason=person_ask.audit_reason(_person_term))
        except Exception:
            logger.warning(
                "SEL audit failed on heartbeat person-hold deny path — tool was still rejected",
                exc_info=True,
            )
        note_host_declined(why="only a person may approve this call, and a heartbeat has none")
        return False

    if _is_heartbeat_safe_tool(event):
        # A shell command passed on its text; the program names in it still
        # resolve through a PATH that can lead with agent-writable directories,
        # so run the name-grant check every other unattended auto-approve path
        # runs (``llm_helpers._resolve_permission``). A refusal is a deny here,
        # this session's own no-approver fallback.
        if event.is_shell:
            _ng_refusal = await name_grant.refusal_for_event(event)
            if _ng_refusal is not None:
                # Once per session for a platform-scope code; audited per call.
                if name_grant.should_log_decline(HEARTBEAT_KEY, _ng_refusal):
                    logger.warning(
                        "declining a heartbeat shell auto-approve: %s; the request "
                        "falls through to deny-by-default",
                        _ng_refusal.log_text,
                    )
                name_grant.log_decline(
                    source="heartbeat",
                    session_key=HEARTBEAT_KEY,
                    agent="kirocrew-heartbeat",
                    event=event,
                    refusal=_ng_refusal,
                    tier="heartbeat_safe_tool",
                    sel_factory=sel,
                )
                try:
                    _audit("denied", reason="name_grant_refused")
                except Exception:
                    logger.warning(
                        "SEL audit failed on heartbeat name-grant deny path — "
                        "tool was still rejected",
                        exc_info=True,
                    )
                note_host_declined(why=f"a heartbeat cannot run this: {_ng_refusal.log_text}")
                return False
        # Fail-closed: if SEL is down we cannot record the auto-approve
        # decision, and unattended sessions must not run tools without
        # an auditable permission record. Deny rather than approve
        # silently (security-controls deny-by-default). critical=True
        # forces a synchronous SEL write so a filesystem failure reaches
        # this except instead of being swallowed by the async writer.
        # Offloaded to a worker thread: the critical write does blocking
        # file IO + a Condition.wait() drain, which must not run on the
        # gateway event loop (no-blocking-call-on-event-loop). The
        # exception still propagates through await, preserving fail-closed.
        try:
            await asyncio.to_thread(
                _audit, "auto_approved", critical=True, reason="in_heartbeat_safe_tools"
            )
        except Exception:
            logger.warning(
                "SEL audit failed on heartbeat approve path — "
                "denying tool to preserve audit-or-deny invariant",
                exc_info=True,
            )
            note_host_declined(DENY_CAUSE_AUDIT_UNAVAILABLE)
            return False
        return True

    # Reject + audit. Logged via the same SEL channel as the interactive
    # approval path so operators can see what got blocked and decide
    # whether to extend the heartbeat allowlist. SEL failure here is
    # tolerated because the tool is denied regardless — the safety
    # property the audit protects (no unaudited tool runs) is preserved.
    # The deny reason splits on the gate's own first two checks: a trusted
    # identity AND a non-empty tool name. A backend whose adapter stamps no
    # ``_meta`` identity yields a cache hit on empty names, which sets the
    # trusted flag with no name behind it, so the flag alone cannot tell
    # that backend apart. Either missing half gets ``no_trusted_identity``:
    # on such a backend every heartbeat tool call lands here, and the
    # operator reads it as a backend property, not a list to extend.
    untrusted = not (event.mcp_identity_trusted and event.tool_name)
    try:
        _audit(
            "denied",
            reason="no_trusted_identity" if untrusted else "not_in_heartbeat_safe_tools",
        )
    except Exception:
        logger.warning(
            "SEL audit failed on heartbeat deny path — " "tool was still rejected",
            exc_info=True,
        )
    if untrusted:
        logger.warning(
            "Heartbeat blocked tool call: %s (this backend published no trusted tool "
            "identity, so every heartbeat tool call is denied on it; heartbeat runs "
            "text-only here)",
            audit_label,
        )
    else:
        logger.warning(
            "Heartbeat blocked tool call: %s (not on the heartbeat allowlist)",
            safe_title or "<unknown>",
        )
    note_host_declined(
        why=(
            "a heartbeat runs only tools it can identify, and this backend named none it can trust"
            if untrusted
            else "a heartbeat runs only its own read-only tools, and this call is not one of them"
        )
    )
    return False
