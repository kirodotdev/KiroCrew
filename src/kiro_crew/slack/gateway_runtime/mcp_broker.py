"""The MCP gateway broker's lifecycle in this process.

Launch-approval load, filtering and deferred persistence, the agent-overlay
rewrite, the broker start, its retry after a failed start, and its stop, the npm
pre-resolve prefetch and its refresh window, and the dashboard callbacks that
enable, disable or re-stub the broker live.

Composed by :mod:`kiro_crew.slack.gateway`, whose globals its functions run on;
see :mod:`kiro_crew.slack.gateway_runtime`.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Awaitable, Callable, Collection

if TYPE_CHECKING:
    import time

    from kiro_crew.slack.gateway import (
        L4_GATEWAYD,
        LADDER,
        GatewayManager,
        GatewayOrchestrator,
        GatewaySpec,
        LaunchApprovals,
        Path,
        asyncio,
        contextlib,
        filter_target_env,
        is_gateway_supported,
        live,
        load_approvals,
        logger,
        maintenance_executor,
        pin_gateway_part,
        platform_compat,
        resolve_prefetch,
        rewrite_agents,
        rewrite_kwargs,
        save_pass,
        sel,
        shutil,
    )


def _init_mcp_discovery(self: GatewayOrchestrator) -> None:
    """Log configured MCP servers at startup.

    The actual config merge is handled by rebuild_agent_config() which
    runs earlier in __init__. This just logs what's configured for
    debugging visibility.
    """
    try:
        from kiro_crew.mcp_discovery import list_servers  # circular import

        servers = list_servers()
        if servers:
            srv_names = [s.name for s in servers]
            logger.info("Configured MCP servers: %s", ", ".join(srv_names))
        else:
            logger.info("No MCP servers configured")
    except Exception:
        logger.debug("MCP server listing failed", exc_info=True)


def _schedule_mcp_launch_approval_persist(
    self: GatewayOrchestrator, approvals: LaunchApprovals
) -> None:
    """Persist one rewrite pass after the process is ready to serve.

    The broker already admits this pass's launches in memory, but gatewayd reads
    the store on disk at every backend spawn, so a write that fails leaves a new
    launch refused. The pass stays owed (``_mcp_unsaved_approvals``, the newest
    pass only) until a write lands; the declaration watch retries it each poll.
    """
    ready = getattr(self, "_mcp_launch_approval_ready", None)
    if ready is None:
        ready = asyncio.Event()
        self._mcp_launch_approval_ready = ready
    self._mcp_unsaved_approvals = approvals

    async def _persist() -> None:
        await ready.wait()  # type: ignore[union-attr]  # narrowed above
        await self._save_launch_approvals(approvals)

    task = asyncio.create_task(_persist(), name="mcp-launch-approval-persist")
    self._background_tasks.add(task)
    task.add_done_callback(self._background_tasks.discard)


async def _save_launch_approvals(self: GatewayOrchestrator, approvals: LaunchApprovals) -> bool:
    """Write one pass's approvals to the store. False (and still owed) when it failed."""
    try:
        await asyncio.to_thread(save_pass, approvals)
    except asyncio.CancelledError:
        raise
    except Exception:
        logger.warning(
            "mcp launch approvals: could not persist the approval store",
            exc_info=True,
        )
        return False
    # A newer pass scheduled meanwhile is still owed.
    if getattr(self, "_mcp_unsaved_approvals", None) is approvals:
        self._mcp_unsaved_approvals = None
    # The store now holds this start's refusals: tell the owner once about a
    # share that was approved and is paused, since no chat says so. A start
    # with no refusal runs too, to remove an earlier note.
    await self._publish_paused_share_note()
    return True


async def _retry_unsaved_launch_approvals(self: GatewayOrchestrator) -> None:
    """Write a pass whose persist failed, once the process is ready; no broker restart."""
    owed = getattr(self, "_mcp_unsaved_approvals", None)
    ready = getattr(self, "_mcp_launch_approval_ready", None)
    if owed is None or ready is None or not ready.is_set():
        return
    await self._save_launch_approvals(owed)


async def _publish_paused_share_note(self: GatewayOrchestrator) -> None:
    """Publish or resolve the paused-share bell note; a failure only logs."""
    if self.dashboard_state is None:
        return
    try:
        from kiro_crew.notifications import mcp_share_paused_note

        await mcp_share_paused_note.publish(self.dashboard_state)
    except asyncio.CancelledError:
        raise
    except Exception:
        logger.warning("mcp launch approvals: paused-share note failed", exc_info=True)


def _schedule_paused_share_note(self: GatewayOrchestrator) -> None:
    """Resolve the paused-share note once the process is ready, on a start with no stubs."""
    ready = getattr(self, "_mcp_launch_approval_ready", None)
    if ready is None:
        ready = asyncio.Event()
        self._mcp_launch_approval_ready = ready

    async def _resolve() -> None:
        await ready.wait()  # type: ignore[union-attr]  # narrowed above
        await self._publish_paused_share_note()

    task = asyncio.create_task(_resolve(), name="mcp-share-paused-note")
    self._background_tasks.add(task)
    task.add_done_callback(self._background_tasks.discard)


async def _auto_share_mcp_servers(self: GatewayOrchestrator) -> None:
    """Record the auto-share stubs, then start the broker for this running gateway.

    A tracked task the boot starts once the dashboard socket is bound, so the
    declaration scan and the broker start (the overlay rewrite and the gatewayd
    start) are off the readiness path. The stubs, new and already configured, are
    applied through :func:`_apply_mcp_stub`, the same live path a Share press
    takes (a broker start, then the provider factory refresh), so new chats get
    them with no gateway restart. Resumed and pre-started chats wait for that
    apply (``live_manager.wait_for_boot_apply``, bounded); a chat a person
    starts before it lands runs the servers per chat. Best effort, like the
    pass itself (``mcp_gateway.auto_share``): a failure keeps the configured
    stub set.
    """
    from kiro_crew.mcp_gateway.auto_share import (
        declaration_files_stat,
        declared_launches,
        mcp_sources_fingerprint,
    )
    from kiro_crew.mcp_gateway.live_manager import release_boot_apply_hold
    from kiro_crew.mcp_gateway.overlay_prune import reclaim_set_aside_overlays
    from kiro_crew.mcp_gateway.rewriter import resolve_overlay_dir

    try:
        # Last run's overlays, moved aside before the bind.
        await asyncio.to_thread(
            reclaim_set_aside_overlays, resolve_overlay_dir(self._cfg.mcp_gateway.overlay_dir)
        )
        # The watch's baseline is what the apply below reads, or older: an edit that
        # lands while the broker starts is then seen by the watch's first poll.
        baseline = (
            await asyncio.to_thread(declaration_files_stat),
            await asyncio.to_thread(declared_launches),
            await asyncio.to_thread(mcp_sources_fingerprint),
        )
        pending = False
        if self._cfg.mcp_gateway.enabled:
            from kiro_crew.mcp_gateway.auto_share import share_declared_servers

            try:
                await asyncio.to_thread(share_declared_servers)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 -- the watch's first poll runs it again
                # The configured stubs still start below.
                logger.warning("mcp auto-share: the share pass failed", exc_info=True)
                pending = True
        try:
            result = await self._apply_mcp_stub()
            if not result.get("stub_servers"):
                # No broker, so no approval persist: a note naming servers that left
                # the share list is removed here instead.
                self._schedule_paused_share_note()
            # As in the watch: a start the broker is retrying has landed.
            pending = pending or (not result.get("applied", True) and not self._mcp_gateway_pending)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 -- the watch's first poll runs it again
            logger.warning("mcp auto-share: could not apply the new stubs", exc_info=True)
            pending = True
    finally:
        # An apply that lands has refreshed the session defaults (or had nothing
        # to route), so a chat that starts now reads the stubs. Released on every
        # exit: a failed apply, a broker
        # start that is retrying or a cancel lets the held chats start at once,
        # on their own servers.
        release_boot_apply_hold()
    await self._watch_mcp_declarations(pending=pending, baseline=baseline)


async def _watch_mcp_declarations(
    self: GatewayOrchestrator,
    poll_secs: float = 15.0,
    wait: Callable[[float], Awaitable[None]] | None = None,
    *,
    pending: bool = False,
    baseline: tuple[Any, Any, Any] | None = None,
) -> None:
    """Share an added server, drop a removed one and reload a changed launch, live.

    Every *poll_secs* it first rebuilds the agent specs when an MCP file they are
    built from changed (``~/.kiro/crew/mcp.json``, ``~/.kiro/settings/mcp.json``),
    so a hand edit reaches them on every platform, then checks the files the
    rewriter wraps (agent specs, crewmate files, the global settings file) by their stat, and only when one moved re-reads the declared
    stdio launches. A changed launch set re-runs the auto-share pass, and the
    servers it added or dropped and the routed ones whose launch changed are
    changed in the running broker (:func:`_replace_mcp_targets`). When that
    cannot be done in place the broker is restarted through
    :func:`_apply_mcp_stub` (``launch_approved``, so an edited command or args
    takes effect, as the next start would). Either way the open chats that need
    the change are reset. A routed server
    that only moved between declaring files (the same launch in one more agent
    spec, or one fewer), or whose per-tool grant in a spec's ``tools`` changed
    (its stub's ``--granted-tools``), has its overlays rewritten in place
    (:func:`_refresh_mcp_overlays`) and restarts nothing, unless that refresh
    says a restart is needed. An unrelated spec
    edit leaves the broker alone. It runs for the gateway's lifetime: while
    sharing is off a poll does nothing, and the first poll after sharing is
    turned back on runs the pass once, so a server added while it was off is
    shared. A pass that fails (the config write raises, or the apply left no
    broker at all) keeps the old state, so the next poll runs it again; a broker
    start the broker itself is retrying counts as landed;
    *pending* carries a failed boot pass in the same way. *baseline* is the
    ``(declaration_files_stat, declared_launches, mcp_sources_fingerprint)`` the
    caller read before the apply it ran, so an edit that landed during that apply
    is not taken as already served; without it the watch reads its own. *wait* is
    the pause between polls, injectable for a test; when omitted it is
    ``self._mcp_declaration_wake``'s, which a save on the MCP Servers page ends early.
    """
    from kiro_crew.mcp_gateway.auto_share import (
        CensusIncomplete,
        changed_launch_names,
        declaration_files_stat,
        declared_launches,
        edited_launch_names,
        mcp_sources_fingerprint,
        refresh_agent_specs,
        refresh_worker_mirror,
        share_declared_servers,
    )
    from kiro_crew.mcp_hot_reload import mark_sessions_for_mcp_change
    from kiro_crew.mcp_utils import mcp_server_alias

    def _sharing_enabled() -> bool:
        # The config on disk, as the Settings switch writes it: this task holds no reload.
        # A torn file keeps the settings in force rather than reading sharing as its default.
        return bool(live.load_last_valid(self._cfg).mcp_gateway.enabled)

    def _routed_among(names: Collection[str], routed: set[str]) -> list[str]:
        return sorted({mcp_server_alias(n) for n in names} & routed)

    if baseline is None:
        baseline = (
            await asyncio.to_thread(declaration_files_stat),
            await asyncio.to_thread(declared_launches),
            await asyncio.to_thread(mcp_sources_fingerprint),
        )
    stat, launches, sources = baseline
    if stat is None:
        return
    # A pending pass reads as sharing just turned on: the first poll runs it.
    was_on = bool(self._cfg.mcp_gateway.enabled) and not pending
    # An apply that has not landed yet (the boot pass's, or a poll's): the next
    # one forces the broker start again, since config already holds its stubs.
    # A first read that was not complete is no baseline: whatever the first
    # complete one finds may already differ from what the broker serves, so it
    # is read on the next poll whatever the stat gate says, and applied forced.
    retry = bool(pending) or launches is None
    # The share pass found a source it could not read: it runs again on every
    # poll, past the change gates, until a complete read decides.
    census_pending = False
    wake = None
    if wait is None:
        from kiro_crew.mcp_gateway.declaration_wake import DeclarationWake

        self._mcp_declaration_wake = wake = DeclarationWake()
        wait = wake.pause
    while True:
        await wait(poll_secs)
        try:
            # Before the gates: an admitted launch the store does not hold yet is
            # refused by gatewayd whatever the declarations do.
            await self._retry_unsaved_launch_approvals()
            on = await asyncio.to_thread(_sharing_enabled)
            if not on:
                was_on = False
                continue
            fresh = await asyncio.to_thread(mcp_sources_fingerprint)
            if fresh != sources:
                # A hand edit to an MCP file the agent spec is built from reaches
                # that spec only through a rebuild; nothing else runs one here. The
                # rebuild's own reconciliation drops a copied server no file
                # declares any more and keeps an owner-written entry.
                # A rebuild that wrote nothing keeps the edit pending for the next
                # poll; the rest of this poll still runs, since the settings file
                # and the specs are read directly.
                if await asyncio.to_thread(refresh_agent_specs):
                    sources = fresh
            now = await asyncio.to_thread(declaration_files_stat)
            turned_on = not was_on
            if now == stat and not turned_on and launches is not None and not census_pending:
                continue
            if now != stat and await asyncio.to_thread(refresh_worker_mirror, "a spec change"):
                # The worker spec copies ``kirocrew.json``'s servers. Read with the copy
                # still old, a changed launch would be applied now and once more when the
                # first worker spawn brings the copy up to date: two chat resets for one
                # change.
                now = await asyncio.to_thread(declaration_files_stat)
            current = await asyncio.to_thread(declared_launches)
            if current is None:
                continue  # A partial read: the next poll reads again.
            if current == launches and not turned_on and not census_pending:
                stat = now
                continue
            try:
                shared_now = await asyncio.to_thread(share_declared_servers)
                census_pending = False
            except CensusIncomplete:
                # A source could not be read (the crewmate record, say): no share
                # decision this poll, and the pass stays pending for the next one.
                # A moved launch of a routed server is still applied below.
                if not census_pending:
                    logger.warning(
                        "mcp auto-share: an MCP declaration source could not be read; "
                        "sharing new servers waits until it can"
                    )
                census_pending = True
                shared_now = []
            # The broker changes only when what it serves moved: the shared set, or
            # the launch of a server it routes. An edit to a per-chat server, or
            # sharing turned back on by the Settings switch (whose applier already
            # started the broker), applies without it; a no-op apply changes nothing.
            routed = {
                mcp_server_alias(n)
                for n in (
                    await asyncio.to_thread(live.load_last_valid, self._cfg)
                ).mcp_gateway.stub_servers
            }
            edited = _routed_among(edited_launch_names(launches, current), routed)
            why: list[str] = []
            replaced = False
            if retry:
                why.append("an earlier apply did not land")
            elif shared_now or edited:
                # The running daemon takes just these servers' targets, so a call
                # another chat runs on any other server goes on. What it cannot take
                # in place (another server moved in the same pass, no broker up yet,
                # a daemon that cannot prove the sender) keeps the restart.
                replaced = bool((await self._replace_mcp_targets(edited)).get("applied"))
            if not replaced:
                if shared_now:
                    why.append(f"shared or dropped: {', '.join(shared_now)}")
                if edited:
                    why.append(f"launch changed: {', '.join(edited)}")
            moved = _routed_among(changed_launch_names(launches, current), routed)
            # A change in place has written every overlay already.
            if not replaced and not why and moved:
                # Only WHICH agents declare a routed server, or which of its
                # tools their ``tools`` grant one by one, moved: the daemon
                # already holds that launch, so the overlays are rewritten in
                # place and no chat is reset. Another program that takes turns
                # with the rebuild on a spec would otherwise restart the broker
                # on every turn. A refresh that did not rewrite them keeps the
                # restart: it refused, or no broker is up yet to refresh for, and
                # the restart's own pass is then what writes the overlays.
                refreshed = await self._refresh_mcp_overlays()
                if not refreshed.get("applied"):
                    why.append(f"overlays not refreshed in place for: {', '.join(moved)}")
                else:
                    logger.info(
                        "mcp auto-share: %s moved between agent specs or changed its "
                        "per-tool grant; no broker restart",
                        ", ".join(moved),
                    )
                    # An open chat whose backend applies an MCP change at its
                    # next turn takes the rewritten overlay then, as after an
                    # MCP Servers write; no chat is reset.
                    try:
                        if self.sessions is not None:
                            mark_sessions_for_mcp_change(self.sessions)
                    except Exception:  # noqa: BLE001 -- the overlays already landed
                        logger.warning(
                            "mcp auto-share: could not mark live sessions for the change",
                            exc_info=True,
                        )
            force = bool(why)
            if force:
                logger.warning(
                    "mcp auto-share: a declaration change needs a broker restart (%s)",
                    "; ".join(why),
                )
            # Reloads config itself; with nothing routed before or after it is a no-op.
            result = await self._apply_mcp_stub(launch_approved=force)
            # A broker start that failed and is being retried (``_mcp_gateway_pending``)
            # has landed: running the pass again would stop it, cancel its retry and
            # reset every chat on each poll. Only an apply that left no broker at all
            # (a rewriter failure) runs again.
            if not result.get("applied", True) and not self._mcp_gateway_pending:
                logger.warning("mcp auto-share: the broker did not take the new stubs; retrying")
                retry = True
                continue
            # Kept only once the pass landed, so a failed one is retried next poll.
            stat, launches, was_on, retry = now, current, True, False
        except asyncio.CancelledError:
            if wake is not None:
                wake.stopped()
            raise
        except Exception:  # noqa: BLE001 -- the next poll, or the next start, retries
            logger.warning("mcp auto-share: declaration watch pass failed", exc_info=True)


async def _apply_mcp_declarations_now(self: GatewayOrchestrator) -> bool:
    """Run one declaration pass now; whether it ended in time. No watch: ``False``."""
    wake = self._mcp_declaration_wake
    return wake is not None and await wake.run_pass()


async def _lift_withheld_mcp_servers(self: GatewayOrchestrator) -> None:
    """Rebuild the agent spec when it still withholds a server the broker now starts."""
    try:
        from kiro_crew.agent import (  # circular import
            rebuild_agent_config,
            withheld_servers_now_routed,
        )

        if await asyncio.to_thread(withheld_servers_now_routed):
            await asyncio.to_thread(rebuild_agent_config, refresh_forks="defer")
    except asyncio.CancelledError:
        raise
    except Exception:
        # PlatformCompositionError too: boot enforces composition; the withhold stays.
        logger.warning(
            "mcp-gateway: could not lift the secret:// withhold for newly routed servers",
            exc_info=True,
        )


async def _init_mcp_gateway(
    self: GatewayOrchestrator, stub_servers: frozenset[str] | None = None
) -> None:
    """Start the MCP gateway sidecar and populate the agent-JSON overlay.

    Runs iff at least one server gets a stub
    (``mcp_gateway.stub_servers``). Routing is what interposes a stub, and
    the stub is what carries both the render/callback path and any sharing —
    so nothing stubbed means there is nothing for a broker to serve. Sharing
    (``mcp_gateway.enabled``) is deliberately NOT part of this condition: it
    decides how a stubbed server's backend is acquired, and on its own routes
    nothing. Any failure downgrades to today's per-session MCP path — the
    stub's graceful fallback keeps kiro-cli sessions working even when the
    broker is unreachable.

    ``stub_servers`` overrides the configured set. A caller restarting the
    broker for an unrelated reason passes the set already being served, so a
    stub change recorded for the next gateway start is not applied early as a
    side effect of that unrelated restart.
    """
    cfg_gw = self._cfg.mcp_gateway
    stubs = frozenset(cfg_gw.stub_servers) if stub_servers is None else stub_servers
    if not stubs:
        # No broker, so no approval persist: a note naming servers that left
        # the share list is removed here instead.
        self._schedule_paused_share_note()
        self._start_remote_only_subscriptions()
        return
    self._mcp_stub_servers_started = stubs
    # Runs on every platform the transport layer covers -- an AF_UNIX socket
    # on POSIX, a named pipe on Windows. Stub delivery is ACP session/new
    # injection, not a bind-mount, so no mount namespace is needed anywhere.
    if not is_gateway_supported():
        # No broker can ever start here, so a stdio name is not attached, not pending.
        self._start_remote_only_subscriptions()
        return
    # A remote-only service keeps serving until a ready broker's replaces it
    # (``_start_resource_subscriptions``); until then remote holders keep going.

    # Off the loop: the edition's per-chat check can read every declaration.
    rewrite_inputs = await asyncio.to_thread(rewrite_kwargs, self._cfg, stubs)
    socket_path = rewrite_inputs["socket_path"]

    try:
        # The operator's approved launch fingerprints. The server NAME in
        # ``stub_servers`` is not proof of what runs: the command behind it
        # comes from agent-writable files, and gatewayd execs it outside
        # the sandbox. See ``mcp_gateway.launch_approval``.
        approvals = await asyncio.to_thread(load_approvals)
        # Sharing has no approval step: this pass records every launch it
        # admits, the first time it sees it and whenever it changes, so the
        # store is the record of what ran (``LaunchApprovals.auto``).
        approvals.auto = True
        # One gateway PATH part for this pass, later rebuilds and gatewayd, so
        # a live PATH change cannot make them fold a declared PATH differently.
        await asyncio.to_thread(pin_gateway_part)

        # rewrite_agents() walks ~/.kiro/agents, parses every JSON spec and
        # rewrites the overlay — pure-sync file I/O. The target filter is
        # the last gateway-side stop before that map becomes gatewayd's
        # process env. Run both through one bounded maintenance-pool job so
        # neither blocks the event loop when triggered post-startup.
        def _rewrite_and_filter():
            from kiro_crew.agent_discovery import agents_dir_revision_scope
            from kiro_crew.agent_sdk.drivers.acp import default_crew_servers_pass
            from kiro_crew.mcp_gateway.folder_use import mate_vault_stems

            # A session can write a crewmate file and only the gateway resolves a
            # ``secret://`` reference: such a launch is not admitted by itself.
            approvals.auto_withheld = mate_vault_stems()
            # Every agent asks what the installed apps declare and what the agents
            # folder holds: read once for this pass, not once per agent. Nothing it
            # read outlives the block. An app switched on or off during it is seen by
            # the refresh or the declaration watch that runs after this pass
            # (``_mcp_overlay_refresh_lock``), and a session reads the apps itself.
            with default_crew_servers_pass(), agents_dir_revision_scope():
                rewrite_result, target_env = rewrite_agents(
                    **rewrite_inputs,
                    approvals=approvals,
                )
            target_env, dropped_targets = filter_target_env(target_env, approvals)
            # The fixed-at-start inputs of this pass: a later app refresh must
            # match them, or it would apply a restart-only setting early.
            from kiro_crew.mcp_gateway.overlay_refresh import rewrite_policy

            try:
                policy = rewrite_policy(rewrite_inputs["overlay_dir"])
            except Exception:  # noqa: BLE001 - no policy only disables the refresh
                logger.debug("mcp-gateway: start policy unreadable", exc_info=True)
                policy = None
            return rewrite_result, target_env, dropped_targets, policy

        (
            _rewrite_result,
            target_env,
            dropped_targets,
            rewrite_policy_at_start,
        ) = await asyncio.get_running_loop().run_in_executor(
            maintenance_executor(), _rewrite_and_filter
        )
    except Exception:
        logger.exception("mcp-gateway rewriter failed — falling back")
        self._start_remote_only_subscriptions(stubs)
        return
    # The boot rebuild ran before this overlay existed, so a server routed since
    # the last start is still withheld in the agent spec, with its tool refs
    # stripped: the session gets the stub but none of its tools. One more
    # rebuild, now that the overlay holds the stub, lifts the mute. It waits for
    # process readiness, like the approval persist, so the boot path gains no
    # work; until it lands the server stays withheld, which is the safe side.
    ready = getattr(self, "_mcp_launch_approval_ready", None)
    if ready is None:
        ready = asyncio.Event()
        self._mcp_launch_approval_ready = ready

    async def _lift_newly_routed() -> None:
        await ready.wait()  # type: ignore[union-attr]  # narrowed above
        await self._lift_withheld_mcp_servers()

    lift_task = asyncio.create_task(_lift_newly_routed(), name="mcp-withheld-lift")
    self._background_tasks.add(lift_task)
    lift_task.add_done_callback(self._background_tasks.discard)
    if dropped_targets:
        logger.warning(
            "mcp launch approvals: withheld %d unapproved target(s) from the gateway daemon",
            len(dropped_targets),
        )
    if approvals.refused:
        logger.warning(
            "mcp launch approvals: %d server launch(es) refused; review them in "
            "MCP Servers > Sharing",
            len(approvals.refused),
        )
    if approvals.captured or approvals.refused:
        # Names and counts only; a launch's args and env may carry tokens.
        try:
            sel().log_api_access(
                caller="gateway",
                operation="mcp_launch_approval",
                outcome="denied" if approvals.refused else "recorded",
                source="gateway",
                resources=(
                    f"recorded={','.join(sorted(approvals.names.get(s, s) for s in approvals.captured))} "
                    f"refused={','.join(sorted(approvals.names.get(s, s) for s in approvals.refused))}"
                ),
            )
        except Exception:
            logger.debug("mcp launch approvals: SEL write failed", exc_info=True)

    from kiro_crew.mcp_gateway.admission import derive_resident_ceiling, derive_spawn_gate_ceiling
    from kiro_crew.mcp_gateway.auto_share import servers_kept_alive
    from kiro_crew.subagent import subagent_count_ceiling

    keep_alive_servers = await asyncio.to_thread(servers_kept_alive, cfg_gw, stubs)

    # From config alone, not the subagent manager: this runs on the boot path
    # before _init_subagents builds the manager, and it must not probe host
    # memory there. The gate needs only the upper bound the cap can reach.
    subagent_ceiling = subagent_count_ceiling(self._cfg)
    # Nothing owned starts here: the daemon starts one at the first holder that asks.
    from kiro_crew.mcp_gateway import owned_targets

    offered_names = await asyncio.to_thread(owned_targets.names_to_offer, cfg_gw, stubs)
    self._mcp_owned_servers = offered_names
    owned_offer = owned_targets.offer_env(offered_names) if offered_names else {}
    # One resident slot per server the daemon may start: the routed ones and the owned.
    max_backends = derive_resident_ceiling(cfg_gw.max_backends, len(stubs | offered_names))
    if max_backends > cfg_gw.max_backends:
        logger.info(
            "mcp gateway: max_backends %d raised to %d, one backend per stubbed server",
            cfg_gw.max_backends,
            max_backends,
        )
    manager = GatewayManager(
        GatewaySpec(
            socket_path=socket_path,
            idle_timeout_secs=cfg_gw.idle_timeout_secs,
            max_backends=max_backends,
            mcp_target_env={**target_env, **owned_offer},
            # The exact work dir this rewrite wrote into every stub, so the
            # daemon spawns backends there without resolving it a second time.
            backend_work_dir=str(rewrite_inputs.get("work_dir") or ""),
            prewarm_count=cfg_gw.prewarm_count,
            # An enabled app's servers are mounted in every chat, so their shared
            # backends stay for the run as the operator's named ones do.
            keep_alive_servers=keep_alive_servers,
            # Admission keys ride the daemon's argv like max_backends.
            spawn_concurrency_initial=cfg_gw.spawn_concurrency_initial,
            spawn_concurrency_min=cfg_gw.spawn_concurrency_min,
            # Raised to the subagent ceiling, so the gate can carry one backend
            # initialization per subagent the cap admits.
            spawn_concurrency_max=derive_spawn_gate_ceiling(
                cfg_gw.spawn_concurrency_max, subagent_ceiling
            ),
            spawn_queue_wait_secs=cfg_gw.spawn_queue_wait_secs,
            initialize_timeout_secs=cfg_gw.initialize_timeout_secs,
            host_budget_max_procs=cfg_gw.host_budget_max_procs,
            host_budget_max_rss_mb=cfg_gw.host_budget_max_rss_mb,
            host_budget_max_fds=cfg_gw.host_budget_max_fds,
        )
    )
    # A broker (re)started after the bind takes the port from the listener's own
    # record, never from os.environ: the variables this process inherited may
    # name another gateway. The boot's start runs after the bind too; a start
    # with no record yet (no listener) leaves it to ``_wire_mcp_gateway_dashboard``.
    bound_port = getattr(self.dashboard_state, "_listener_bound_port", 0)
    if type(bound_port) is int and bound_port > 0:
        manager.set_owner_port(bound_port)
    # Pre-resolve npm-launcher targets in the background. An npx spec asks the
    # registry what it means on every launch; once resolved, the daemon execs
    # the installed tree instead, so session start does no resolution and
    # needs no network. Fired detached and never awaited: a launch that beats
    # the prefetch just uses today's path, so blocking startup on installs
    # would trade the stall we are removing for one at boot.
    self._mcp_target_env = dict(target_env)
    self._mcp_rewrite_inputs = dict(rewrite_inputs)
    self._mcp_rewrite_policy = rewrite_policy_at_start
    self._mcp_resolve_prefetch = asyncio.create_task(
        self._mcp_resolve_prefetch_loop(dict(target_env))
    )
    sharing = bool(cfg_gw.enabled)
    # In its own handle until it is up, so ``_mcp_gateway_manager`` still means "a broker
    # is up" and a stop that lands inside the start finds the daemon it spawned. Shielded
    # for that stop too, as in ``_retry_mcp_gateway_start``.
    self._mcp_gateway_pending = manager
    if await asyncio.shield(manager.start()):
        self._mcp_gateway_pending = None
        self._mark_mcp_broker_ready(manager, approvals, socket_path, stubs, sharing)
        return
    # The manager arms its watchdog only on a start that spawned or adopted a
    # daemon, so after a False start nothing inside it ever starts again. The
    # retry lives here instead.
    self._mcp_gateway_start_retry = asyncio.create_task(
        self._retry_mcp_gateway_start(manager, approvals, socket_path, stubs, sharing),
        name="mcp-gateway-start-retry",
    )
    # Remote subscriptions need no broker: they are held meanwhile.
    self._start_remote_only_subscriptions(stubs)


def _mark_mcp_broker_ready(
    self: GatewayOrchestrator,
    manager: GatewayManager,
    approvals: LaunchApprovals,
    socket_path: Path,
    stubs: frozenset[str],
    sharing: bool,
) -> None:
    """Publish a broker whose start succeeded, at boot or on a retry."""
    from kiro_crew.mcp_gateway.live_manager import set_live_manager

    self._mcp_gateway_manager = manager
    set_live_manager(manager)
    # Wired at boot with whatever was up then, so a broker a retry brings up
    # later reaches the dashboard only through this.
    if self.dashboard_state is not None:
        self.dashboard_state._mcp_gateway_manager = manager
        self.dashboard_state._mcp_gateway_down = False
        # A retry that comes up after the bind, on a manager that never got the
        # port, announces it here. Detached, like the wire's announce.
        port = getattr(self.dashboard_state, "_listener_bound_port", 0)
        if type(port) is int and port > 0 and manager.owner_port is None:
            manager.set_owner_port(port)
            task = asyncio.create_task(
                manager.announce_owner_port(port), name="mcp-gateway-owner-port"
            )
            self._background_tasks.add(task)
            task.add_done_callback(self._background_tasks.discard)
    # Here rather than at the boot start, so a broker a retry brings up later
    # holds stored subscriptions too.
    self._start_resource_subscriptions(lambda: manager.socket_path)
    # A broker restarted from a stub or sharing change re-read these switches.
    from kiro_crew.dashboard import dev_switches_at_start

    dev_switches_at_start.record_broker(self._cfg)
    # Read leniently: a section built by hand (an older caller, a test double) has none.
    events = getattr(self._cfg.mcp_gateway, "event_subscriptions", None)
    if getattr(events, "enabled", False) is True:
        from kiro_crew.dashboard.mcp_event_holding import hold_mcp_events

        # Held as long as the broker: its holders run on this daemon.
        hold_mcp_events(self, manager, stubs, getattr(self, "_mcp_owned_servers", frozenset()))
    # App installs and enables write agent specs after this rewrite; this is
    # how they reach the overlay without a restart. The hook lives exactly as
    # long as the broker: ``_stop_mcp_broker`` clears it.
    from kiro_crew.mcp_gateway.overlay_refresh import set_overlay_refresher

    set_overlay_refresher(self._refresh_mcp_overlays)
    # Admission already uses the in-memory, fail-closed filtered map.
    # Persistence waits for the process readiness boundary and cannot
    # extend the boot path.
    self._schedule_mcp_launch_approval_persist(approvals)
    # Report the stub set and the sharing decision. There is one
    # trigger now (something is stubbed), so the useful line is WHAT it
    # serves: "N routed" beside a live daemon explains itself, and the
    # sharing suffix stops "sharing: off" next to a running broker from
    # reading as a contradiction.
    #
    # Counts ``stubs``, not the configured list. The two differ whenever a
    # stub change is recorded for the next gateway start, and this line is
    # read during exactly that diagnosis ("why is my stub not live?") --
    # reporting the configured count there would answer it wrongly.
    logger.info(
        "mcp-gateway: broker ready (socket=%s) for %d stubbed server(s), backend sharing %s",
        socket_path,
        len(stubs),
        "on" if sharing else "off",
    )


def _start_remote_only_subscriptions(
    self: GatewayOrchestrator, pending: frozenset[str] = frozenset()
) -> None:
    """With no broker to start, still hold remote (url) subscriptions when they are
    on: they need no stdio backend, so no broker socket. *pending*: the routed stdio
    servers a broker may still serve (a start retried), whose refusals are retryable."""
    subs = self._cfg.mcp_gateway.resource_subscriptions
    if not (subs.enabled and subs.remote_enabled):
        return
    # One set, shared with the remote-only service, so a later call updates the
    # names a service already running reads (it is not restarted for them).
    shared: set[str] = self.__dict__.setdefault("_mcp_pending_stdio", set())
    shared.clear()
    shared.update(pending)
    if getattr(self, "_mcp_resource_subscription_task", None) is not None:
        return  # one service per process: a broker's, or this one already
    from kiro_crew.dashboard import dev_switches_at_start

    self._start_resource_subscriptions(lambda: None, remote_only=True, pending=shared)
    dev_switches_at_start.record_broker(self._cfg, prefix="mcp_gateway.resource_subscriptions.")
    self._mcp_subscriptions_remote_only = True


def _start_resource_subscriptions(
    self: GatewayOrchestrator,
    socket_path: Callable[[], Path | None],
    *,
    remote_only: bool = False,
    pending: frozenset[str] | set[str] = frozenset(),
) -> None:
    """Start the process's resource subscription service on *socket_path*'s broker.

    Holders for stored MCP resource subscriptions restore once ``run`` marks the
    gateway ready, after ``start_dashboard`` and its open-tab restore have
    returned, so the startup closure check reads a final ``open_slots_restored``.
    On a gateway with no dashboard restore, or with an unknowable open-tab
    registry, the flag stays False and every dashboard key is kept: absence is
    never closure. With the default-off switch, even the module import stays
    off the boot path. *socket_path* answers ``None`` when no stdio server is
    routed: the service then holds remote (url) subscriptions only.
    """
    cfg_gw = self._cfg.mcp_gateway
    if cfg_gw.resource_subscriptions.enabled:
        ready = getattr(self, "_mcp_launch_approval_ready", None)
        if ready is None:
            ready = asyncio.Event()
            self._mcp_launch_approval_ready = ready
        # A remote-only service keeps serving until this one replaces it.
        replaced = (
            self._mcp_resource_subscription_task if self._mcp_subscriptions_remote_only else None
        )
        self._mcp_subscriptions_remote_only = False

        async def _run_resource_subscriptions() -> None:
            if replaced is not None:
                replaced.cancel()
                # Consumes the old task's cancellation only: one of this task
                # (a shutdown) still propagates.
                await asyncio.gather(replaced, return_exceptions=True)
                from kiro_crew.mcp_gateway.resource_subscriptions import stop_active_service

                await stop_active_service()
            await ready.wait()  # type: ignore[union-attr]  # narrowed above
            from kiro_crew.dashboard.resource_wakes import ResourceWakeDispatcher
            from kiro_crew.mcp_gateway.resource_subscriptions import (
                EventSink,
                ResourceSubscriptionService,
                start_active_service,
            )

            # The service's events become session wakes. Same task, so the
            # dispatcher exists only with the switch on and stops with the broker.
            dispatchers: list[ResourceWakeDispatcher] = []
            window_secs = max(0.0, float(cfg_gw.resource_subscriptions.wake_window_secs))
            wakes_per_day = max(0, int(cfg_gw.resource_subscriptions.wakes_per_day))

            def _wake_sink(service: ResourceSubscriptionService) -> EventSink:
                service.wakes_per_day = wakes_per_day
                dispatcher = ResourceWakeDispatcher(
                    service,
                    lambda: self.dashboard_state,
                    window_secs=window_secs,
                    wakes_per_day=wakes_per_day,
                )
                dispatchers.append(dispatcher)
                return dispatcher.handle

            if cfg_gw.resource_subscriptions.event_service:
                from kiro_crew.dashboard.resource_event_sink import through_events

                # Wakes go to the chat's durable inbox through the Event service.
                _wake_sink = await through_events(
                    self,
                    _wake_sink,
                    dispatchers,
                    window_secs=window_secs,
                    wakes_per_day=wakes_per_day,
                )

            async def _session_is_closed(session_key: str) -> bool:
                from kiro_crew.dashboard.session_owners import session_closure_recorded

                return await session_closure_recorded(
                    self.dashboard_state,
                    session_key,
                    f"resource subscription restore for {session_key}",
                )

            async def _remote_entry(session_key: str, server: str) -> Any:
                from kiro_crew.mcp_gateway.resource_holder_http import (
                    SessionNotLive,
                    entry_for_provider,
                )

                state = self.dashboard_state
                sessions = getattr(state, "sessions", None)
                provider = sessions.get_provider(session_key) if sessions is not None else None
                if provider is None:
                    # Open but not running (idle, evicted), or gone: not "no entry".
                    raise SessionNotLive(session_key)
                return await asyncio.to_thread(entry_for_provider, provider, server, session_key)

            try:
                await start_active_service(
                    socket_path,
                    lambda: (live.snapshot() or self._cfg).mcp_gateway.resource_subscriptions,
                    _wake_sink,
                    session_is_closed=_session_is_closed,
                    backends_shared=lambda: (live.snapshot() or self._cfg).mcp_gateway.enabled,
                    backend_spawn_wait_secs=cfg_gw.spawn_queue_wait_secs,
                    remote_entry=_remote_entry,
                    remote_only=remote_only,
                    pending_stdio=pending,
                )
                # Held until the broker stops this task.
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("mcp-gateway: resource subscriptions did not start")
            finally:
                for dispatcher in dispatchers:
                    await dispatcher.close()

        subscription_task = asyncio.create_task(
            _run_resource_subscriptions(), name="mcp-resource-subscriptions-start"
        )
        self._mcp_resource_subscription_task = subscription_task
        self._background_tasks.add(subscription_task)
        subscription_task.add_done_callback(self._background_tasks.discard)


def _mcp_gateway_start_retry_delay(self: GatewayOrchestrator, attempt: int) -> float:
    """The wait before broker start retry number ``attempt``, on the L4 schedule.

    The same rung the manager's watchdog respawns on: 1s doubling to a 60s cap,
    with equal jitter so gateways that failed together do not retry in step.
    """
    return LADDER.layer(L4_GATEWAYD).backoff_secs(attempt)


async def _retry_mcp_gateway_start(
    self: GatewayOrchestrator,
    manager: GatewayManager,
    approvals: LaunchApprovals,
    socket_path: Path,
    stubs: frozenset[str],
    sharing: bool,
) -> None:
    """Start ``manager`` again until it comes up, then publish it.

    The SAME manager is started each time, so its lifetime stand-down budget and
    its election gates hold across attempts: two gateways on one socket cannot
    trade it by retrying. No attempt cap, like the watchdog's respawn; the only
    other exit is ``_stop_mcp_broker`` cancelling this task.
    """
    logger.warning(
        "mcp-gateway: broker start failed; retrying on the L4 schedule, stubbed "
        "servers use per-session exec meanwhile (socket=%s)",
        socket_path,
    )
    attempt = 0
    while True:
        attempt += 1
        await asyncio.sleep(self._mcp_gateway_start_retry_delay(attempt))
        # Shielded: a stop cancels this task, and a cancel landing inside a
        # start that is terminating its daemon would skip the SIGKILL and reap
        # after the handle is already cleared. The start finishes under its
        # lifecycle lock instead, and the stop's ``manager.shutdown()`` waits
        # for that lock.
        if await asyncio.shield(manager.start()):
            break
    # No await between these two, so a stop always finds the manager in one
    # handle or the other.
    self._mcp_gateway_pending = None
    self._mark_mcp_broker_ready(manager, approvals, socket_path, stubs, sharing)


def _mcp_resolve_refresh_secs(self: GatewayOrchestrator) -> float:
    """``mcp_gateway.resolve_once_refresh_hours`` as of the latest config, in seconds.

    Read from the live snapshot rather than the boot ``self._cfg`` so the
    prefetch loop's per-iteration re-read is a real re-read: a longer or
    shorter window written to config.json is honoured on the next pass, as
    the loop's docstring promises. Before the watcher has primed it falls
    back to the boot copy -- never a ``load()`` here, which parses and
    validates the file on the event loop.
    """
    cfg = live.snapshot() or self._cfg
    return float(cfg.mcp_gateway.resolve_once_refresh_hours) * 3600.0


async def _mcp_resolve_prefetch_loop(self: GatewayOrchestrator, target_env: dict[str, str]) -> None:
    """Run the pre-resolve pass on the configured cadence until cancelled.

    A single startup pass is not enough to make
    ``resolve_once_refresh_hours`` mean what it says. Staleness is consulted
    only when a pass runs, and ``resolved_launch`` ignores it by design, so
    on a gateway that stays up for weeks -- the normal case -- an unpinned
    ``@latest`` spec would freeze at whatever it resolved to on boot and
    silently stop picking up upstream fixes. The window needs something to
    tick it.

    Sleeps for the refresh window itself between passes: each pass already
    skips anything not yet stale, so the cadence only has to be fine enough
    that "expires after N hours" is honoured within about one window.

    Never returns normally -- ``_stop_mcp_broker`` cancels it, which is the
    only exit. The window is re-read every iteration so a config reload takes
    effect on the next pass without a broker restart.
    """
    # The npm install masks the gateway's secret files, and the mask lists only files
    # that exist at spawn. They are published once the listener is bound, when the
    # process-ready event is set (service_boot), which is after this task is created.
    ready = getattr(self, "_mcp_launch_approval_ready", None)
    if ready is not None:
        await ready.wait()
    while True:
        await self._prefetch_mcp_resolutions(target_env)
        window = self._mcp_resolve_refresh_secs()
        await asyncio.sleep(max(window, self._MCP_RESOLVE_MIN_SLEEP_SECS))


async def _prefetch_mcp_resolutions(
    self: GatewayOrchestrator, target_env: dict[str, str], *, force: bool = False
) -> dict[str, str]:
    """Pre-resolve npm-launcher MCP targets so launches skip dependency resolution.

    ``force`` bypasses the freshness window -- that is the operator asking to
    go to the registry now, rather than asking whether it is time to.

    Errors are logged and swallowed: a resolution that does not land leaves
    the server launching exactly the way it does today.
    """

    refresh_secs = self._mcp_resolve_refresh_secs()
    try:
        outcomes = await resolve_prefetch(
            self._mcp_resolve_home, target_env, refresh_secs=refresh_secs, force=force
        )
    except asyncio.CancelledError:
        raise
    except Exception:
        logger.exception("mcp-gateway: pre-resolve pass failed")
        return {}
    ready = sorted(pkg for pkg, state in outcomes.items() if state == "ready")
    if ready:
        logger.info(
            "mcp-gateway: %d npm target(s) pre-resolved; their launches now "
            "skip dependency resolution (%s)",
            len(ready),
            ", ".join(ready),
        )
    return outcomes


async def _refresh_mcp_resolutions(self: GatewayOrchestrator) -> dict:
    """Dashboard callback: re-resolve every npm-launcher MCP target now.

    This is the explicit half of the freshness policy. The timed pass asks
    "is it time to check upstream?"; pressing this says "check upstream",
    so it forces past the window even for a pinned spec.

    Awaited rather than detached, because the caller is a person waiting for
    an answer -- unlike the startup pass, whose whole point is not to block.
    Reports which packages are now ready so the UI can say what happened
    instead of only that something was attempted.
    """

    # A torn config.json keeps the settings in force, as the live watcher does.
    self._cfg = live.load_last_valid(self._cfg)
    target_env = dict(self._mcp_target_env)
    if not target_env:
        # No broker start has computed a target set, so there is nothing this
        # could refresh. Say so rather than reporting an empty success.
        return {"ok": False, "reason": "no_targets", "resolved": {}}
    outcomes = await self._prefetch_mcp_resolutions(target_env, force=True)
    return {
        "ok": True,
        "resolved": outcomes,
        "ready": sorted(pkg for pkg, state in outcomes.items() if state == "ready"),
    }


async def _stop_resource_subscriptions(self: GatewayOrchestrator) -> None:
    """Stop the resource subscription service and its holders; the record stays."""
    self._mcp_subscriptions_remote_only = False
    subscription_task = getattr(self, "_mcp_resource_subscription_task", None)
    self._mcp_resource_subscription_task = None
    if subscription_task is not None:
        if not subscription_task.done():
            subscription_task.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await subscription_task
        from kiro_crew.mcp_gateway.resource_subscriptions import stop_active_service

        try:
            await stop_active_service()
        except Exception:
            logger.exception("mcp-gateway: resource subscription holders did not stop cleanly")


async def _stop_mcp_broker(self: GatewayOrchestrator) -> None:
    """Stop the MCP gateway broker if running and clear the handle.

    A start still being retried is cancelled first, so it cannot publish a
    broker after this returns. The manager of a start that has not come up is shut
    down too: a daemon it spawned is held there and would otherwise outlive the
    gateway.
    """
    retry = self._mcp_gateway_start_retry
    self._mcp_gateway_start_retry = None
    if retry is not None and not retry.done():
        retry.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await retry
    task = self._mcp_resolve_prefetch
    self._mcp_resolve_prefetch = None
    if task is not None and not task.done():
        # An install in flight has nothing left to serve once the broker is
        # gone, and leaving it running would race the next pass.
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await task
    from kiro_crew.mcp_gateway.overlay_refresh import set_overlay_refresher

    set_overlay_refresher(None)
    event_task = getattr(self, "_mcp_event_subscription_task", None)
    self._mcp_event_subscription_task = None
    if event_task is not None and not event_task.done():
        # Its holders close in the task's own finally, before the daemon goes.
        event_task.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await event_task
    await self._stop_resource_subscriptions()
    from kiro_crew.mcp_gateway import backend_record
    from kiro_crew.mcp_gateway.live_manager import set_live_manager

    managers = (self._mcp_gateway_pending, self._mcp_gateway_manager)
    self._mcp_gateway_pending = None
    self._mcp_gateway_manager = None
    set_live_manager(None)
    for mgr in managers:
        if mgr is None:
            continue
        # Read before shutdown() clears it: the daemon this manager spawned (an
        # adopted one has none).
        daemon = getattr(mgr, "_process", None)
        if daemon is not None and daemon.returncode is not None:
            daemon = None
        # The backends its record lists, for the line below. The read runs alongside
        # the stop, so it never holds back the SIGTERM; a read that failed, or is
        # still unfinished a second after the stop, leaves the count unknown.
        listed: asyncio.Future[str] | None = None
        if daemon is not None:
            record = backend_record.record_path(mgr.socket_path)
            listed = asyncio.get_running_loop().run_in_executor(None, record.read_text, "utf-8")
        started = time.monotonic()
        try:
            await mgr.shutdown()
            if daemon is not None and listed is not None:
                took = time.monotonic() - started
                count: int | str = "an unknown number of"
                with contextlib.suppress(TimeoutError, OSError, ValueError):
                    count = len(backend_record.parse(await asyncio.wait_for(listed, timeout=1.0)))
                code = daemon.returncode
                ended = {
                    -platform_compat.SIGKILL: "SIGKILLed",
                    None: "has no exit status yet",
                }
                logger.info(
                    "mcp-gateway: broker pid=%s %s in %.1fs; %s backends on record at the stop",
                    daemon.pid,
                    ended.get(code, f"exited with code {code}"),
                    took,
                    count,
                )
        except Exception:
            logger.exception("mcp-gateway: broker shutdown failed")


async def _stop_mcp_broker_for_exit(self: GatewayOrchestrator) -> None:
    """Stop the broker for good: the gateway exits or execs a successor.

    The post-bind auto-share task starts the boot's broker and then watches the
    declarations, so a stop that lands while it is inside a broker start would
    find no manager yet and the start would then spawn a gatewayd nothing stops.
    That task is cancelled and awaited first. :func:`_stop_mcp_broker` alone stays
    the restart step the task itself runs, which must not cancel its caller.
    """
    task = getattr(self, "_mcp_auto_share_task", None)
    self._mcp_auto_share_task = None
    if task is not None and not task.done() and task is not asyncio.current_task():
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await task
    await self._stop_mcp_broker()


async def _apply_mcp_gateway_enabled(self: GatewayOrchestrator, enabled: bool) -> dict:
    """Dashboard callback: apply the persisted ``mcp_gateway.enabled``
    flag in-process (start/stop the broker), no gateway restart.

    Reloads config so it acts on the value the handler just wrote.
    Returns ``{enabled, running, ping_ok, restart_required}``.
    ``restart_required`` is true while a marked server (``stub_servers``) is
    not in the set the broker serves, or an adopted daemon does not report its
    target. That server is served from the next
    gateway start, so sharing that is not live for it is waiting for that
    restart, not failing.

    The flag governs backend SHARING, not the broker's existence: a routed
    server needs its stub either way. So turning sharing off restarts the
    broker rather than stopping it whenever something is still routed — a
    plain stop would take away the render and callback paths of servers the
    operator never unstubbed. The restart is required, not incidental: the
    rewriter reads the sharing flag when the broker starts, so re-running it
    is what re-emits every stub WITHOUT ``--poolable`` and actually stops the
    sharing the operator just turned off.
    The restart re-emits the stub set the broker is ALREADY serving (read under
    the lock), not the configured one. A stub change is recorded for the next
    gateway start, so consuming it here would apply it early as a side effect
    of an unrelated sharing edit -- the operator was told that change is
    waiting, and the broker cycle that carried it would also cancel the
    in-flight tool calls of every session attached to the old daemon. With the Runtime
    Fabric on, Kiro Crew's own servers are the exception (``mcp_broker_fabric``).
    """
    from kiro_crew.edition_locks import runtime_fabric_on
    from kiro_crew.mcp_gateway.launch_approval import target_stem
    from kiro_crew.mcp_gateway.live_manager import adopted_target_stems
    from kiro_crew.mcp_utils import mcp_server_alias

    # The same lock as the app-install overlay refresh: a refresh that read the
    # old broker's inputs must not publish over the overlays this restart writes.
    lock = getattr(self, "_mcp_overlay_refresh_lock", None)
    if lock is None:
        lock = asyncio.Lock()
        self._mcp_overlay_refresh_lock = lock
    async with lock:
        # Read once the lock is held: the declaration watch's stub apply changes
        # the served set under it, and restarting a set read before the wait
        # would put back the one that apply just replaced. A torn config.json keeps
        # the settings in force, as the live watcher does.
        self._cfg = live.load_last_valid(self._cfg)
        serving = self._mcp_stub_servers_started
        configured = frozenset(self._cfg.mcp_gateway.stub_servers)
        fabric = runtime_fabric_on()
        if fabric:
            from kiro_crew.slack import mcp_broker_fabric  # noqa: PLC0415 -- on only

            serving, was = mcp_broker_fabric.serving_after_switch(self, configured)
        restart_required = bool(configured - serving)
        # A start still being retried counts as a broker here: left running, it
        # would drive the old manager against the socket the new one starts on.
        if self._mcp_gateway_manager is not None or self._mcp_gateway_pending is not None:
            logger.warning(
                "mcp-gateway: stopping the gateway daemon: sharing was turned %s",
                "on" if enabled else "off",
            )
            await self._keep_mcp_handshakes(restarting=bool(serving))
            await self._stop_mcp_broker()
        if fabric and not serving:
            # Nothing is served now, as the stub apply records when it stops.
            self._mcp_stub_servers_started = serving
        if serving:
            await self._init_mcp_gateway(stub_servers=serving)
        else:
            self._start_remote_only_subscriptions()
        # Judged before the lock is let go: the next writer (a stub apply from the
        # declaration watch) may stop this daemon at once, and a ping after that
        # would report the start this call just made as failed.
        mgr = self._mcp_gateway_manager
        running = ping_ok = False
        if mgr is not None and mgr.is_running:
            running = True
            ping_ok = bool(await mgr.ping())
        elif mgr is not None:
            served = await adopted_target_stems(mgr)
            running = ping_ok = served is not None
            if served is not None:
                # An adopted daemon keeps the targets it was started with.
                marked = {target_stem(n) for s in configured for n in (s, mcp_server_alias(s))}
                if (marked & mgr._required_target_stems()) - served:
                    restart_required = True
    if self.dashboard_state is not None:
        self.dashboard_state._mcp_gateway_manager = mgr
        # Shared servers with no broker up (a start that failed, retried or not):
        # Apply & Restart runs this apply for them instead of reading "no broker".
        self.dashboard_state._mcp_gateway_down = (
            mgr is None
            and bool(getattr(self, "_mcp_stub_servers_started", None))
            and is_gateway_supported()
        )
    # Rebuild the provider factory so new sessions resolve the overlay
    # path from the CURRENT config, not the value captured at boot.
    # refresh_defaults() rebuilds the factory and drains the warm pool
    # without killing live sessions — the correct semantics since a
    # running session has already sent session/new and cannot be
    # retrofitted.
    #
    # Skipped while the configured set disagrees with what is being served,
    # because the factory's overlay decision is all-or-nothing on the
    # CONFIGURED list: ``config.loader`` passes ``mcp_gateway_overlay`` only
    # ``if _gw.stub_servers`` and otherwise passes None, which drops the
    # gateway out of the path entirely. So refreshing right after the last
    # server was unstubbed would hand new sessions no overlay at all -- they
    # would bypass the broker that is still serving that stub, which is the
    # pending change taking effect early on an unrelated sharing edit. When
    # the two agree the refresh is a no-op for the overlay, so the guard only
    # ever suppresses the disagreeing case.
    if self.sessions is not None and configured == serving:
        await self.sessions.refresh_defaults()
    if fabric:
        await mcp_broker_fabric.settle_sessions(self.sessions, configured, serving, was)
    return {
        "enabled": enabled,
        "running": running,
        "ping_ok": ping_ok,
        "restart_required": restart_required,
    }


async def _apply_mcp_stub(
    self: GatewayOrchestrator, *, launch_approved: bool = False, servers: Collection[str] = ()
) -> dict:
    """Dashboard callback: apply a stub change now, with no gateway restart.

    A routed server's target lives in the daemon's process environment
    (``daemon.launch.env_target_resolver``), and the agent overlays are
    written with it (``_init_mcp_gateway``). The two must agree: a new session
    that routes a server through the stub while the daemon holds no target for
    it gets nothing. A running broker takes the added and dropped servers in
    place (:func:`_replace_mcp_targets`), so calls on every other server go on.

    When it cannot, the BROKER is restarted, not the gateway: the
    same stop-then-start the sharing switch runs (``_apply_mcp_gateway_enabled``),
    with the configured set instead of the served one, then the provider factory
    is refreshed so new sessions read the new overlays.

    What the broker restart costs the chats already attached to it: their
    in-flight routed calls get ``DRAIN_SECS`` and are then failed with a
    retryable error, and each stub for a retained target re-attaches to the new
    daemon (``stub.py``'s reconnect loop), except one holding a live resource
    subscription. A removed target cannot reconnect either. Every broker restart
    resets open chats through the same path as ``POST /api/sessions/restart``,
    including additions and approved launches, so subscribed stubs are replaced.
    Busy chats reset when their turn ends. The result reports ``sessions_reset``.
    Starting the first broker only refreshes defaults: no attached stub is lost.
    An unchanged set is applied again only when the press approved a launch
    (``launch_approved``): of *servers* in place, or with none named by the restart.
    """
    # A torn config.json keeps the settings in force, as the live watcher does: its
    # empty default routed set would stop the broker and reset every open chat.
    self._cfg = live.load_last_valid(self._cfg)
    configured = frozenset(self._cfg.mcp_gateway.stub_servers)
    if servers or not launch_approved:
        in_place = await self._replace_mcp_targets(servers)
        if in_place.get("applied"):
            return {
                "applied": True,
                "restart_required": False,
                # What that pass applied: it read the config again under its lock.
                "stub_servers": sorted(self._mcp_stub_servers_started),
                "sessions_reset": in_place["sessions_reset"],
            }
    lock = getattr(self, "_mcp_overlay_refresh_lock", None)
    if lock is None:
        lock = asyncio.Lock()
        self._mcp_overlay_refresh_lock = lock
    async with lock:
        serving = frozenset(getattr(self, "_mcp_stub_servers_started", frozenset()) or ())
        running = self._mcp_gateway_manager is not None or self._mcp_gateway_pending is not None
        # A launch approval can replace the daemon's target even if its name
        # was already routed. A pure re-apply must leave attached calls alone.
        changed = configured != serving or (bool(configured) and launch_approved)
        if changed:
            if running:
                # The daemon's own log shows only that it stopped. Why is known here.
                parts = []
                if configured - serving:
                    parts.append(f"now routed: {', '.join(sorted(configured - serving))}")
                if serving - configured:
                    parts.append(f"no longer routed: {', '.join(sorted(serving - configured))}")
                logger.warning(
                    "mcp-gateway: stopping the gateway daemon to apply a stub change (%s); "
                    "open chats are reset",
                    "; ".join(parts) or "the launch of a routed server was approved or changed",
                )
                await self._keep_mcp_handshakes(restarting=bool(configured))
                await self._stop_mcp_broker()
            self._mcp_stub_servers_started = frozenset()
            if configured:
                await self._init_mcp_gateway(stub_servers=configured)
        if not configured:
            # No broker to serve: remote subscriptions still run, on a boot's
            # unchanged empty set too (idempotent).
            self._start_remote_only_subscriptions()
    mgr = self._mcp_gateway_manager
    if self.dashboard_state is not None:
        self.dashboard_state._mcp_gateway_manager = mgr
        # The same down flag as the sharing apply publishes beside its manager.
        self.dashboard_state._mcp_gateway_down = (
            mgr is None
            and bool(getattr(self, "_mcp_stub_servers_started", None))
            and is_gateway_supported()
        )
    sessions_reset = 0
    if changed and self.sessions is not None:
        if (running or serving - configured) and self.dashboard_state is not None:
            from kiro_crew.dashboard.handlers.sessions import reset_sessions

            sessions_reset = await reset_sessions(self.dashboard_state)
        else:
            await self.sessions.refresh_defaults()
    applied = not configured or mgr is not None
    return {
        "applied": applied,
        "restart_required": not applied,
        "stub_servers": sorted(configured),
        "sessions_reset": sessions_reset,
    }


async def _refresh_mcp_overlays(
    self: GatewayOrchestrator, register: Callable[[], Awaitable[bool]] | None = None
) -> dict:
    """Rebuild the agent overlays for the broker already serving, no restart.

    Called after an app wrote agent specs (install, reinstall, enable), whose agents otherwise have no overlay until the next gateway start.

    The overlays and the daemon's routing environment are built together at
    start and must agree: a stub whose target the daemon does not hold is a
    terminal rejection (see :func:`_apply_mcp_stub`). So the pass reuses the
    inputs the broker started with and is first run into a throwaway directory.
    The real overlays are rewritten only when that probe was built from the same
    fixed-at-start settings and every target it needs is one the running daemon
    already serves with the same launch. Otherwise nothing is written and a
    restart is reported as needed.

    The refresh never writes launch approvals: a probe that makes any launch
    decision the approval store does not already hold also reports a restart as
    needed, so that decision is made, recorded and audited by the next start.

    An applied answer also names the stub set the running broker serves
    (``serving_stub_servers``, read under the lock), which a stub change saved
    since start does not reach.
    """
    from kiro_crew.mcp_gateway.overlay_refresh import changes_a_launch_decision, rewrite_policy
    from kiro_crew.mcp_gateway.rewriter import take_pass_inputs as rewriter_take_pass_inputs

    def _probe_then_rewrite(
        inputs: dict, policy: dict | None, running: dict[str, str]
    ) -> tuple[bool, str]:
        from kiro_crew.mcp_gateway.backend_tmp import allocate_probe_tmp
        from kiro_crew.mcp_gateway.folder_use import mate_vault_stems

        def _start_policy(approvals: LaunchApprovals) -> LaunchApprovals:
            # The policy ``_init_mcp_gateway`` passes, so this refresh wraps (and
            # keeps per chat) exactly what the start did.
            approvals.auto = True
            approvals.auto_withheld = mate_vault_stems()
            return approvals

        scratch = allocate_probe_tmp()
        probe_approvals = _start_policy(load_approvals())
        try:
            _r, probe_env = rewrite_agents(
                **{**inputs, "overlay_dir": scratch / "agents"}, approvals=probe_approvals
            )
            probe_policy = rewrite_policy(scratch / "agents")
        finally:
            shutil.rmtree(scratch, ignore_errors=True)
        if policy is None or probe_policy != policy:
            return False, "a setting fixed at gateway start has changed"
        if changes_a_launch_decision(probe_approvals):
            return False, "a launch approval decision has changed"
        probe_env, _dropped = filter_target_env(probe_env, load_approvals())
        if any(running.get(k) != v for k, v in probe_env.items()):
            return False, "a routed target is new since the gateway started"
        rewrite_agents(**inputs, approvals=_start_policy(load_approvals()))
        rewriter_take_pass_inputs(inputs["overlay_dir"])
        return True, ""

    lock = getattr(self, "_mcp_overlay_refresh_lock", None)
    if lock is None:
        lock = asyncio.Lock()
        self._mcp_overlay_refresh_lock = lock
    # Read the serving broker's state only once the lock is held, so a broker
    # restart (the sharing toggle) cannot change it between this read and the
    # publish.
    async with lock:
        if register is not None and not await register():
            return {"applied": False, "restart_required": False}
        inputs = getattr(self, "_mcp_rewrite_inputs", None)
        serving = self._mcp_stub_servers_started
        if self._mcp_gateway_manager is None or not serving or not inputs:
            return {"applied": False, "restart_required": False}
        applied, reason = await asyncio.get_running_loop().run_in_executor(
            maintenance_executor(),
            _probe_then_rewrite,
            dict(inputs),
            getattr(self, "_mcp_rewrite_policy", None),
            dict(self._mcp_target_env),
        )
    if not applied:
        logger.warning(
            "mcp-gateway: overlays left unchanged until the next gateway restart: %s", reason
        )
        return {"applied": False, "restart_required": True}
    return {"applied": True, "restart_required": False, "serving_stub_servers": sorted(serving)}


async def _replace_mcp_targets(self: GatewayOrchestrator, servers: Collection[str] = ()) -> dict:
    """Bring the running daemon to the configured servers and launches, with no restart.

    *servers* are the routed servers whose launch changed; the ones added to or dropped
    from the routed set since the broker started are found here. It runs the start's
    rewrite pass with the start's
    policy (sharing records each launch it admits, ``LaunchApprovals.auto``)
    into a throwaway directory first, and goes on only when that pass leaves every other
    server's target as the daemon holds it, and was built from the fixed-at-start
    settings the broker started with. The approvals are saved before the daemon is told,
    so its spawn check (which reads the store) admits the new launch; the daemon then
    takes those targets and drains only their backends (``replace-targets``);
    the real overlays are written last. Any other answer is ``applied: False``,
    and the caller restarts the broker, so no approval, filter or
    spawn check is skipped by this path.

    An open chat whose stub registered before the change would re-attach under its
    old pool key and keep the old launch, args and env, so the chats the daemon's
    mount ledger names for a changed or dropped server are reset, a busy one when its
    turn ends (``target_replace.chats_to_reset``; a chat it cannot place is reset too).
    An added server reaches an open chat at its next turn when its backend applies an MCP
    change there, and by the same reset otherwise; so does a named server the daemon routes
    neither before nor after, which each chat runs itself. Left to the restart: a changed
    server declared with different args by two agents or with a connection-private backend,
    two names that share a target entry or a slash-free form, more servers than the daemon has backend slots for,
    and a server that takes the name of one the gateway owns.
    """
    from dataclasses import dataclass

    from kiro_crew.mcp_gateway import owned_targets
    from kiro_crew.mcp_gateway.auto_share import servers_kept_alive
    from kiro_crew.mcp_gateway.backend_tmp import allocate_probe_tmp
    from kiro_crew.mcp_gateway.folder_use import mate_vault_stems
    from kiro_crew.mcp_gateway.overlay_refresh import (
        rewrite_policy,
        same_start_inputs,
        same_start_policy,
    )
    from kiro_crew.mcp_gateway.rewriter import take_pass_inputs as rewriter_take_pass_inputs
    from kiro_crew.mcp_gateway.target_replace import (
        TargetSwap,
        chats_to_reset,
        chats_without_the_added,
        plan_swap,
        replace_targets,
    )
    from kiro_crew.mcp_hot_reload import mark_sessions_for_mcp_change
    from kiro_crew.mcp_utils import mcp_server_alias

    @dataclass(frozen=True)
    class _Prepared:
        inputs: dict[str, Any]
        policy: dict[str, Any]
        approvals: LaunchApprovals
        env: dict[str, str]
        swap: TargetSwap

    def _pass(inputs: dict, overlay_dir: Path | None) -> tuple[LaunchApprovals, dict, Any]:
        approvals = load_approvals()
        approvals.auto = True
        approvals.auto_withheld = mate_vault_stems()
        kwargs = inputs if overlay_dir is None else {**inputs, "overlay_dir": overlay_dir}
        _r, env = rewrite_agents(**kwargs, approvals=approvals)
        env, _dropped = filter_target_env(env, approvals)
        return approvals, env, rewrite_policy(kwargs["overlay_dir"])

    def _probe(
        started: dict,
        policy: dict | None,
        running: dict[str, str],
        names: set[str],
        others: set[str],
    ) -> _Prepared | str:
        cfg = live.load_last_valid(self._cfg)
        inputs = rewrite_kwargs(cfg, configured)
        if not same_start_inputs(started, inputs):
            return "a rewrite input changed since the broker started"
        scratch = allocate_probe_tmp()
        try:
            approvals, env, probe_policy = _pass(inputs, scratch / "agents")
        finally:
            shutil.rmtree(scratch, ignore_errors=True)
        if not same_start_policy(policy, probe_policy):
            return "a setting fixed at gateway start has changed"
        swap = plan_swap(running, env, names, others)
        if swap is None:
            return "another server's target moved, or a changed server's target is not its own"
        return _Prepared(inputs, probe_policy, approvals, env, swap)

    def _rewrite(inputs: dict) -> dict[str, str]:
        _approvals, env, _policy = _pass(inputs, None)
        rewriter_take_pass_inputs(inputs["overlay_dir"])
        return env

    lock = getattr(self, "_mcp_overlay_refresh_lock", None)
    if lock is None:
        lock = asyncio.Lock()
        self._mcp_overlay_refresh_lock = lock
    async with lock:
        manager = self._mcp_gateway_manager
        started = getattr(self, "_mcp_rewrite_inputs", None)
        serving = self._mcp_stub_servers_started
        if manager is None or not serving or not started:
            return {"applied": False}
        cfg = await asyncio.to_thread(live.load_last_valid, self._cfg)
        cfg_gw = cfg.mcp_gateway
        configured = frozenset(cfg_gw.stub_servers)
        before, after = ({mcp_server_alias(n) for n in names} for names in (serving, configured))
        moved = {mcp_server_alias(n) for n in servers} | (before ^ after)
        if not configured or not (moved or configured != serving):
            return {"applied": False}
        # A target is keyed by the name in the spec, which can be either form.
        forms = {(n, mcp_server_alias(n)) for n in (*serving, *configured, *servers)}
        named = {n for form in forms if form[1] in moved for n in form}
        others = {n for form in forms if form[1] not in moved for n in form}
        loop = asyncio.get_running_loop()
        try:
            owned = await asyncio.to_thread(owned_targets.names_to_offer, cfg_gw, configured)
            if owned != getattr(self, "_mcp_owned_servers", frozenset()):
                logger.info("mcp-gateway: restarting the broker: the servers it is offered changed")
                return {"applied": False}
            if len(configured | owned) > manager._spec.max_backends:
                logger.info(
                    "mcp-gateway: restarting the broker: %d servers need more than its %d "
                    "backend slots",
                    len(configured | owned),
                    manager._spec.max_backends,
                )
                return {"applied": False}
            prepared = await loop.run_in_executor(
                maintenance_executor(),
                _probe,
                dict(started),
                getattr(self, "_mcp_rewrite_policy", None),
                dict(self._mcp_target_env),
                named,
                others,
            )
            if isinstance(prepared, str):
                logger.info("mcp-gateway: restarting the broker for a server change: %s", prepared)
                return {"applied": False}
            swap, approvals, new_env = prepared.swap, prepared.approvals, prepared.env
            added, dropped = (
                {mcp_server_alias(n) for n in names} for names in (swap.added, swap.dropped)
            )
            if not await self._save_launch_approvals(approvals):
                return {"applied": False}
            kept = {
                n for n in manager._spec.keep_alive_servers if mcp_server_alias(n) not in dropped
            }
            if added:
                kept |= {
                    n
                    for n in await asyncio.to_thread(servers_kept_alive, cfg_gw, configured)
                    if mcp_server_alias(n) in added
                }
            # A chat that opens from here until the overlays are rewritten may
            # register after the daemon's ledger read; it is reset too.
            open_before = set(self.sessions.session_keys()) if self.sessions is not None else set()
            reply = await replace_targets(
                manager,
                swap,
                new_env,
                keep_alive=kept if kept != set(manager._spec.keep_alive_servers) else None,
            )
            if reply is None:
                return {"applied": False}
            written = await loop.run_in_executor(maintenance_executor(), _rewrite, prepared.inputs)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 -- the restart rebuilds everything from one pass
            logger.warning("mcp-gateway: in-place server change failed", exc_info=True)
            return {"applied": False}
        if written != new_env:
            # The daemon took the probe's map but the overlays now describe
            # another: the restart rebuilds both from one pass.
            logger.warning("mcp-gateway: the overlay rewrite disagreed with its probe")
            return {"applied": False}
        self._mcp_stub_servers_started = configured
        self._mcp_rewrite_inputs = dict(prepared.inputs)
        self._mcp_rewrite_policy = prepared.policy
        self._mcp_target_env = dict(new_env)
        # The pre-resolve loop holds the map it started with.
        task = self._mcp_resolve_prefetch
        if task is not None and not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        self._mcp_resolve_prefetch = asyncio.create_task(
            self._mcp_resolve_prefetch_loop(dict(new_env))
        )
    if swap.added:
        # The overlay holds the added server's stub now, so the agent spec may show its
        # tools; before the resets, so a chat starts on the rebuilt spec.
        await self._lift_withheld_mcp_servers()
        events = getattr(self.dashboard_state, "_mcp_events", None)
        if events is not None:
            # A subscription kept while its server was off polls again now.
            events.holders.kick({n for n in configured if mcp_server_alias(n) in added})
    # Only the chats that need it are reset (a busy one when its turn ends); every other
    # chat keeps its MCP servers. The warm pool's processes read the old overlays, so the
    # pool is refilled first.
    reset: set[str] = set()
    if self.sessions is not None:
        await self.sessions.refresh_defaults()
        reset = set(self.sessions.session_keys()) - open_before
        if swap.changed or swap.dropped:
            reset.update(chats_to_reset(self.sessions, reply))
            if reply.get("complete") is not True:
                logger.warning(
                    "mcp-gateway: gatewayd's mount ledger may have lost a chat; "
                    "resetting every open chat for this server change"
                )
        # A moved server in no list has no target: each chat runs it itself.
        if added or moved - {mcp_server_alias(n) for n in swap.servers}:
            reset.update(chats_without_the_added(self.sessions))
        await self.sessions.reset_after_turns(sorted(reset))
        # The rewrite wrote every overlay, which can also add a server to another agent.
        # Chats that apply an MCP change at their next turn take it then; one whose
        # projection did not change keeps it.
        try:
            mark_sessions_for_mcp_change(self.sessions)
        except Exception:  # noqa: BLE001 -- the overlays already landed
            logger.warning(
                "mcp-gateway: could not mark live sessions for the change", exc_info=True
            )
    kinds = " ".join(
        f"{kind}={','.join(names)}"
        for kind, names in (
            ("replaced", swap.changed),
            ("added", swap.added),
            ("dropped", swap.dropped),
        )
        if names
    )
    # The row the start writes for its pass, plus which servers were changed.
    # Names only; a launch's args and env may carry tokens.
    try:
        sel().log_api_access(
            caller="gateway",
            operation="mcp_launch_approval",
            outcome="denied" if approvals.refused else "recorded",
            source="gateway",
            resources=(
                f"{kinds} "
                f"recorded={','.join(sorted(approvals.names.get(s, s) for s in approvals.captured))} "
                f"refused={','.join(sorted(approvals.names.get(s, s) for s in approvals.refused))}"
            ),
        )
    except Exception:
        logger.debug("mcp launch approvals: SEL write failed", exc_info=True)
    logger.info(
        "mcp-gateway: changed servers in the running broker (%s); %d chat(s) reset, "
        "the rest keep their MCP servers",
        kinds or "no target",
        len(reset),
    )
    return {"applied": True, "sessions_reset": len(reset)}


def _wire_mcp_gateway_dashboard(self: GatewayOrchestrator) -> None:
    """Publish the broker + apply callbacks onto DashboardState.

    The enable/poolable callbacks are attached here (post dashboard init); the
    boot's broker starts later, from the post-bind auto-share task, and
    :func:`_apply_mcp_stub` publishes its manager. The /api/mcp-gateway/*
    handlers read these off ``request.app['state']``.
    """
    if self.dashboard_state is None:
        return
    self.dashboard_state._mcp_gateway_manager = self._mcp_gateway_manager
    # The same down flag as the applies publish beside their manager.
    self.dashboard_state._mcp_gateway_down = (
        self._mcp_gateway_manager is None
        and bool(getattr(self, "_mcp_stub_servers_started", None))
        and is_gateway_supported()
    )
    self.dashboard_state._mcp_gateway_apply = self._apply_mcp_gateway_enabled
    self.dashboard_state._mcp_gateway_apply_stub = self._apply_mcp_stub
    self.dashboard_state._mcp_declarations_apply = self._apply_mcp_declarations_now
    self.dashboard_state._mcp_resolve_refresh = self._refresh_mcp_resolutions
    # Read by the dashboard restart handler, which execs without running
    # ``_shutdown``: the broker this process owns must still die with it.
    self.dashboard_state._mcp_gateway_stop = self._stop_mcp_broker_for_exit
    # A broker already up here could not know this gateway's port: tell it now,
    # from the listener's own record of the bind. A broker started after this
    # (``_init_mcp_gateway``, the boot's included) reads the same record.
    # Detached: a socket round trip, and a miss is retried by the watchdog.
    port = getattr(self.dashboard_state, "_listener_bound_port", 0)
    if type(port) is not int or port <= 0:
        return
    # A boot start that failed parks its manager for the retry. Store the port
    # on it, so the retry's successful ``start()`` sends it.
    if self._mcp_gateway_pending is not None:
        self._mcp_gateway_pending.set_owner_port(port)
    manager = self._mcp_gateway_manager
    if manager is not None:
        task = asyncio.create_task(manager.announce_owner_port(port), name="mcp-gateway-owner-port")
        self._background_tasks.add(task)
        task.add_done_callback(self._background_tasks.discard)
