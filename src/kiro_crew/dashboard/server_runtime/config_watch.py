"""The live config watcher's gateway wiring.

The appliers whose holder is the dashboard state, the watcher's cleanup, and its start
once the listener serves.
"""

from __future__ import annotations

import asyncio
import functools
from typing import TYPE_CHECKING, Any

from aiohttp import web

if TYPE_CHECKING:
    from kiro_crew.dashboard.server import (
        DashboardState,
        KiroCrewConfig,
        hold_file_to_ring,
        logger,
    )


def _register_config_watch(
    app: web.Application, state: DashboardState, initial: KiroCrewConfig | None
) -> None:
    """Arm the live config watcher for both server modes and register the appliers
    that need ``DashboardState``.

    MUST be called BEFORE ``runner.setup()`` freezes the signal lists, because it
    registers the cleanup hook; the watcher itself is started later by
    ``_kick_config_watch``, strictly after the listener binds. *initial* is the
    config this boot loaded, primed so the first tick reports only what
    changed since boot rather than replaying every leaf. Appliers owned by a
    long-lived object (sessions, subagents, channels transports) register in that
    object's constructor; only the ones whose holder is the dashboard state, or
    that must rebuild agent artifacts, live here.
    """
    from kiro_crew import model_registry
    from kiro_crew.config import live
    from kiro_crew.config.live import ConfigChange
    from kiro_crew.dashboard.handlers.terminal import apply_terminal_enabled
    from kiro_crew.dashboard.handlers.updates import apply_log_level_from_config

    state.boot_config = initial
    # Wiring only: optional producer import/construction belongs after bind.
    live.bind("dashboard.dynamic_dashboard_cards", state.set_dynamic_cards_enabled)
    # The declared served windows are the model registry's own state, so no holder owns the
    # applier. The boot document's map is installed here because the first tick reports only
    # what changed since boot; every later change replaces it through the bind.
    if initial is not None:
        model_registry.apply_operator_windows(initial.agent.model_context_tokens)
    live.bind("agent.model_context_tokens", model_registry.apply_operator_windows)

    from kiro_crew.notifications import config_syntax_note

    # A save that leaves a config file unparseable keeps the settings in force; the
    # bell says so, and where the file breaks, until a later save parses.
    live.watch().tear_reporter = functools.partial(config_syntax_note.publish_tear, state)

    async def _switch_provider(cfg: KiroCrewConfig) -> None:
        # Refresh agent artifacts so the target provider is immediately usable.
        # For claude_code this (re)writes ~/.claude/agents/kirocrew.mcp.json --
        # the MCP registry the claude-agent-acp backend reads at session/new --
        # picking up any servers installed while on kiro. Best-effort: a failure
        # here must not block the provider switch (gateway boot also rebuilds).
        try:
            from kiro_crew.agent import rebuild_agent_config

            await asyncio.to_thread(rebuild_agent_config)
        except Exception:
            # PlatformCompositionError too: boot enforces composition; the previous spec stays.
            logger.warning("Agent config rebuild after provider switch failed", exc_info=True)
        # reload_provider_factory() is ONLY for a provider switch: it clears every
        # session and shuts the providers down, which is correct here and wrong
        # for any default change (those go through refresh_defaults()).
        # Installed from the watcher's CURRENT snapshot, not the change this task
        # was scheduled with: the task runs off the cycle, so a later change can
        # already be in force (refresh_defaults installs owner._cfg), and
        # installing the scheduling-time document would silently revert it. A
        # torn snapshot holds defaults, so that case keeps the scheduled config.
        from kiro_crew.config.resolution import DEGRADED_WHOLE_CONFIG

        snap = live.snapshot()
        if snap is not None:
            degraded = snap.degraded_sections
            if DEGRADED_WHOLE_CONFIG not in degraded and "agent" not in degraded:
                cfg = snap
        await state.sessions.reload_provider_factory(cfg=cfg)
        # Clear model on all slots -- aliases are provider-specific.
        for slot in state._slots.values():
            if slot.model:
                slot.model = ""
                # Deliberate model change: bump the pick generation so the
                # fallback restore probe drops any sticky state instead of
                # restoring a model id from the previous provider.
                slot._model_pick_gen += 1
                # ...and stamp that generation as the runtime's own, so a reader
                # that keys "a person picked this" off the generation (a crew's
                # triage model switch) does not read this clear as a person's pick.
                slot._model_runtime_pick_gen = slot._model_pick_gen
        state.push_slots_update()
        logger.info(
            "Provider switched to %s -- config rebuilt, factory reloaded, slot models cleared",
            cfg.agent.provider,
        )

    async def _apply_provider(change: ConfigChange) -> None:
        if not change.touched("agent.provider"):
            return
        # The switch runs OFF the watcher's cycle, like a channel reconnect. It
        # clears the session registry and then shuts every retired provider down
        # one at a time, which can outlast the applier bound; a timed-out applier
        # is retried on the next tick, and a retried switch would clear the
        # sessions created with the new provider in between. Scheduled as a
        # tracked task, the applier returns at once and the switch runs exactly
        # once per change.
        task = asyncio.create_task(_switch_provider(change.new), name="provider-switch-applier")
        state._background_tasks.add(task)
        task.add_done_callback(state._background_tasks.discard)

    # The value each model applier last saw its rebuild refuse, keyed by config path.
    refused_values: dict[str, object] = {}

    async def _rebuild_specs(key: str, value: object) -> bool:
        """Rebuild the agent specs for *key* now at *value*; whether the rebuild wrote.

        The shared-home guard writes a denied audit row on every rebuild it refuses,
        and a refusal can last the whole process (a linked worktree, a data home
        beside another install's specs), so the watcher's retry would write one per
        tick. A retry of a refused value therefore asks the guard read-only first and
        skips the rebuild while it still declines: the saved value's refusal is
        audited once, and a retry that only re-checks it writes nothing. The retry
        still runs every tick, so a refusal that clears is applied on the next one.
        """
        from kiro_crew.agent import _decline_shared_agent_home, rebuild_agent_config_reporting

        if key in refused_values and refused_values[key] == value:
            if await asyncio.to_thread(_decline_shared_agent_home, audit=False) is not None:
                return False
        refused_values.pop(key, None)
        _spec_path, wrote = await asyncio.to_thread(rebuild_agent_config_reporting)
        if not wrote:
            refused_values[key] = value
        return wrote

    async def _apply_background_model(change: ConfigChange) -> None:
        # The background role model is baked into the lite / heartbeat kiro specs
        # at agent-build time, so a change must rewrite them to take effect. The
        # subagent role is read live at spawn and needs no rebuild.
        if not change.touched("agent.role_models.background"):
            return
        # Raised, never swallowed: ConfigWatch retries only an applier that
        # raises, so a failed or unwritten rebuild would otherwise leave the
        # specs on the previous background model until a restart. Same contract
        # as the agent.model applier, a shared-home refusal (wrote=False)
        # included. PlatformCompositionError raises here too; the previous spec
        # stays.
        background = change.new.agent.role_models.get("background")
        if not await _rebuild_specs("agent.role_models.background", background):
            raise RuntimeError(
                "background agent spec rebuild did not write (shared agent home "
                "refused, or the existing spec could not be read)"
            )
        logger.info("agent.role_models.background changed -- background agent specs rebuilt")
        # The open background sessions keep the model they started on, across
        # conversations: reset each once no turn holds it, so no running turn is
        # cut. Best-effort: the specs are written, so a failed reset must not make
        # the watcher rebuild them again.
        from kiro_crew.session import BACKGROUND_KEY, CONSOLIDATE_KEY

        try:
            await state.sessions.reset_after_turns((BACKGROUND_KEY, CONSOLIDATE_KEY))
        except Exception:
            logger.warning("background sessions not reset for the new model", exc_info=True)

    default_model_failure_notified = False

    async def _apply_default_model(change: ConfigChange) -> None:
        # The default (chat) model is baked into the main ``kirocrew`` spec at
        # agent-build time via ``_refresh_dynamic_fields`` (which reads
        # config.json ``agent.model``). A dashboard/CLI change to that key only
        # rewrites config.json, so without this rebuild the installed
        # ``~/.kiro/agents/kirocrew.json`` keeps its previous ``model`` and
        # kiro-cli's ``--agent`` startup loads the STALE pin — a newly created
        # session then runs the old model even though the picker shows the new
        # default (and "auto" can never clear a prior concrete pin). Mirrors
        # ``_apply_background_model``: same authoritative rebuild, keyed on the
        # chat-model config key instead of the background role key.
        if not change.touched("agent.model"):
            return
        nonlocal default_model_failure_notified
        try:
            # ``rebuild_agent_config_reporting`` returns ``wrote=False`` — WITHOUT
            # writing — when the shared-home guard refuses to rewrite this
            # instance's spec or the existing spec could not be read. That is a
            # no-op, not a success: the installed
            # ``kirocrew.json`` keeps its old ``model`` pin, so treating it as
            # applied would clear the failure state, broadcast a refresh, and log
            # "rebuilt" while new sessions still run the previous model. Route a
            # refusal into the failure branch below so it notifies once and defers
            # for the watcher's retry, the same as any other unwritten spec.
            if not await _rebuild_specs("agent.model", change.new.agent.model):
                raise RuntimeError(
                    "agent spec rebuild did not write (shared agent home refused, "
                    "or the existing spec could not be read); config saved but "
                    "kirocrew.json still pins the previous model"
                )
            # Close the ordering window against SessionManager's own applier.
            # It subscribes to ``agent.model`` FIRST (its subscription predates
            # this one), so on the same change it runs ``refresh_defaults``
            # before this rebuild — draining the warm pool and re-filling it
            # via ``start_pool(blocking=False)`` from the spec as it stood
            # BEFORE the rebuild. A warm provider spawned in that window still
            # pins the previous model until consumed or TTL-evicted. Now that
            # the spec on disk is correct, re-run the same idempotent refresh so
            # any provider minted in the race is discarded and re-spawned from
            # the rebuilt spec. Best-effort and re-entrant: it never touches a
            # live session, and a manager that is absent (tests) simply has no
            # pool to reconcile.
            sessions = getattr(state, "sessions", None)
            if sessions is not None:
                try:
                    await sessions.refresh_defaults(cfg=change.new)
                except Exception:
                    logger.warning(
                        "default-model warm-pool reconcile after rebuild failed",
                        exc_info=True,
                    )
            # The config value and generated agent spec now agree. Tell every
            # dashboard window to refetch both the config-backed picker and the
            # effective-model endpoints only after that rebuild has completed;
            # otherwise an eager refetch can cache the old spec indefinitely.
            recovered = default_model_failure_notified
            default_model_failure_notified = False
            from kiro_crew.dashboard import agent_folders

            await agent_folders.announce_written(state)
            if recovered:
                try:
                    state.notify(
                        "agent",
                        "Default model applied",
                        "The saved default model is now active. New sessions will use it.",
                        i18n={"id": "default_model_applied"},
                    )
                except Exception:
                    logger.debug("default-model recovery notification failed", exc_info=True)
            logger.info("agent.model changed -- kirocrew agent spec rebuilt")
        except Exception:
            # PlatformCompositionError too: boot enforces composition; the previous spec stays.
            logger.warning("default-model rebuild failed", exc_info=True)
            # The config write is already durable, but the generated spec is
            # still the one new sessions actually consume. Surface that split
            # to the operator instead of silently reporting the saved setting
            # as active. Re-raise so ConfigWatch records this subscriber as
            # stale and retries it on later ticks; a successful retry emits the
            # refresh above and brings every open dashboard back into sync.
            if not default_model_failure_notified:
                default_model_failure_notified = True
                try:
                    state.notify(
                        "agent",
                        "Default model could not be applied",
                        "The setting was saved but new sessions will keep using the "
                        "previous model. Kiro Crew retries automatically; "
                        "check the gateway logs if this persists.",
                        i18n={"id": "default_model_failed"},
                    )
                except Exception:
                    logger.debug("default-model failure notification failed", exc_info=True)
            raise

    async def _apply_channel_surfacing(change: ConfigChange) -> None:
        if not change.touched("dashboard.surface_channel_sessions"):
            return
        from kiro_crew.dashboard.channel_surfacing import apply_channel_surfacing

        apply_channel_surfacing(state, change.new.dashboard)

    async def _apply_relay_labels(change: ConfigChange) -> None:
        # Display labels for relayed people with no name; never identity or access.
        if not change.touched("tunnel.relay_handle_email_domains"):
            return
        from kiro_crew.dashboard.kiro_relay.ingress import RELAY_INGRESS_APP_KEY

        ingress = app.get(RELAY_INGRESS_APP_KEY)
        if ingress is not None:
            ingress.set_handle_email_domains(change.new.tunnel.relay_handle_email_domains)

    async def _apply_typing_idle(change: ConfigChange) -> None:
        if not change.touched("dashboard.shared_crew.typing_idle_seconds"):
            return
        from kiro_crew.shared_crew.typing_lease import apply_configured_idle_seconds

        await apply_configured_idle_seconds(state)

    tool_grant_keys = ("hooks.confirm_tools", "mcp.honour_auto_approve")

    async def _apply_tool_grants(change: ConfigChange) -> None:
        # The gate reads both keys live, but the static grants the agent specs carry
        # (an ``allowedTools`` entry a confirm pattern withholds, an ``autoApprove``
        # verb the opt-in keeps) are written at a spec rebuild, and a kept verb
        # never reaches the gate at all. Rebuilt here; then, as the MCP writers do,
        # the open chats are marked, and reset unless every one applies a spec change
        # at its next turn, so a withdrawn grant reaches every chat.
        # The reset runs off the applier, which the watcher cancels after 10 s.
        # Raised when the rebuild did not write, so the watcher retries it.
        if not change.touched(*tool_grant_keys):
            return
        hooks = change.new.hooks if isinstance(change.new.hooks, dict) else {}
        value = (hooks.get("confirm_tools"), change.new.mcp.honour_auto_approve)
        if not await _rebuild_specs("agent.tool_grants", value):
            raise RuntimeError(
                "agent spec rebuild for the tool grants did not write (shared agent "
                "home refused, or the existing spec could not be read)"
            )
        logger.info("tool grant settings changed -- agent specs rebuilt")
        sessions = getattr(state, "sessions", None)
        if sessions is None:
            return
        from kiro_crew.mcp_hot_reload import sessions_apply_mcp_live

        if sessions_apply_mcp_live(sessions):
            return
        from kiro_crew.dashboard.handlers.sessions import reset_sessions

        async def _reset() -> None:
            try:
                await reset_sessions(state)
            except Exception:  # noqa: BLE001 -- the specs are written; a new chat takes them
                logger.warning("open chats not reset for the tool grant change", exc_info=True)

        task = asyncio.create_task(_reset(), name="tool-grants-reset")
        state._background_tasks.add(task)
        task.add_done_callback(state._background_tasks.discard)

    async def _apply_crew_mode_agent(change: Any) -> None:
        # One switch for every Crew Mode chat: a new ``agent.crew_mode_agent`` moves
        # every Crew Mode root onto it, busy ones at their next idle point.
        from kiro_crew.dashboard import crew_mode_migration

        # Off the applier: the watcher cancels an applier after 10 s, and a cancel
        # landing inside a root's switch must never leave it half moved.
        crew_mode_migration.schedule_on_config_change(state, getattr(change, "new", None))
        state.push_refresh("agents")

    def _recheck_owner_wakes(change: ConfigChange) -> None:
        # A Bot that was deleted, lost its approval mode or has another chat now ends the
        # wakes it holds: the first two at once, the last as the flush next looks.
        from kiro_crew.dashboard.crew_api_owner_bot_wake import recheck

        recheck(state, change.old, change.new)

    async def _follow_profile_mode(change: ConfigChange) -> None:
        # A Bot's approval mode written into the file: its open chats take a stricter one.
        from kiro_crew.dashboard import crewmate_approval

        await crewmate_approval.follow_changed_profiles(state, change)

    async def _apply_terminal_enabled(change: ConfigChange) -> None:
        # Off the applier, like the provider switch: ending a shell can wait seconds
        # for it to exit, and the watcher cancels an applier after 10 s.
        task = asyncio.create_task(
            apply_terminal_enabled(state._terminal_sessions, change.new.dashboard.terminal),
            name="terminal-enabled-applier",
        )
        state._background_tasks.add(task)
        task.add_done_callback(state._background_tasks.discard)

    def _push_feature_previews(change: ConfigChange) -> None:
        # Feature previews and the Chat reply-threads row read the shared config query,
        # which never goes stale on its own; a refresh frame is what makes every
        # other open dashboard re-read it, so a switch flipped on one surface
        # reaches the others without a reload.
        if change.touched("dashboard.feature_previews", "dashboard.crewmate_threads"):
            state.push_refresh("config")
        if change.touched("dashboard.feature_previews"):
            # Connected computers has server behavior: switching it off ends its
            # live sockets and local grants (scheduled off this cycle). A no-op
            # while it stays off.
            from kiro_crew.connected_computers import disable as connected_computers

            connected_computers.apply(change)

    def _push_command_bar(change: ConfigChange) -> None:
        # What the quick-search shortcut opens is read from the shared config query
        # too (the shell, its trigger labels and the Settings toggle), so a switch
        # set from the CLI, $EDITOR or another dashboard reaches every open one only
        # through a refresh frame.
        if change.touched("dashboard.command_bar_enabled"):
            state.push_refresh("config")

    def _push_sandbox_posture(change: ConfigChange) -> None:
        # Settings -> Security's Process Sandbox row is the posture answer's `sandbox`
        # field, which these two keys decide. The row reads it from a query no config
        # save invalidates, so a change from this dashboard, another one, the CLI or
        # $EDITOR reaches every open one only through a refresh frame.
        if change.touched(*sandbox_posture_keys):
            state.push_refresh("config")

    def _push_sidebar_switches(change: ConfigChange) -> None:
        # The Channels, Schedule and Bots sidebar rows and search results (and Channels'
        # Settings row) read the shared config query, so a switch set from the CLI,
        # $EDITOR or another dashboard reaches every open one only through a refresh frame.
        if change.touched(*sidebar_switch_keys):
            state.push_refresh("config")

    def _push_dashboard_language(change: ConfigChange) -> None:
        # Settings -> Sessions previews the title prompt the gateway words in this
        # language, from a query that never goes stale on its own, so a language set
        # from any dashboard, the CLI or $EDITOR reaches every open one only through a
        # refresh frame, sent once the new value is in force.
        if change.touched("dashboard.language"):
            state.push_refresh("config")

    def _push_overnight_update(change: ConfigChange) -> None:
        # Settings -> About's overnight update switch reads the saved value off the shared
        # config query, so a switch set from the CLI or $EDITOR reaches every open
        # dashboard only through a refresh frame (the toggle route pushes its own).
        if change.touched("overnight_update"):
            state.push_refresh("config")

    def _push_update_reminders(change: ConfigChange) -> None:
        # The update popup, the top-bar pill and Settings -> About's switch read the
        # saved value off the shared config query, so a switch set from the CLI,
        # $EDITOR, a change card or another dashboard reaches every open one only
        # through a refresh frame.
        if change.touched("dashboard.update_reminders"):
            state.push_refresh("config")

    def _push_decisions(change: ConfigChange) -> None:
        # The Decisions card says what is sent and who answers from three reads that never
        # go stale on their own, and the sampled share, the judge and the provider under
        # ``decisions`` decide them. A change from the CLI, $EDITOR, an agent's shell or
        # another dashboard reaches every open one only through this frame.
        if change.touched(
            *(f"decisions.provider.{key}" for key in ("endpoint", "model", "api_key"))
        ):
            # Another address, model or key reference may put a failure right.
            from kiro_crew.decisions import pause

            pause.clear()
        if change.touched("decisions"):
            state.push_refresh("decisions")

    smart_notification_keys = (
        "dashboard.smart_notification",
        "dashboard.smart_notification_remote_crews",
        "session_summary.enabled",
    )

    def _push_smart_notification(change: ConfigChange) -> None:
        # The bell, its badge, the banner and the sounds read the saved value off the
        # shared config query, so a switch set from the CLI, $EDITOR or another
        # dashboard redraws every open one only through a refresh frame. Delivery
        # reads it from the live snapshot at each note and needs nothing here. The bell's
        # briefs carry a chat's summary only while session summaries are on.
        if change.touched(*smart_notification_keys):
            state.push_refresh("config")
        # The file is held to the rule it was written under, so a restart keeps the notes
        # the running gateway lists.
        if change.old is not None and change.touched("dashboard.smart_notification"):
            hold_file_to_ring(on=change.old.dashboard.smart_notification)

    def _push_note_feedback(change: ConfigChange) -> None:
        # The bell's answer buttons and Settings -> Notifications' switch read the saved
        # value off the shared config query, so a switch set from the CLI, $EDITOR, a
        # change card or another dashboard reaches every open one only through a
        # refresh frame.
        if change.touched("dashboard.note_feedback"):
            state.push_refresh("config")
            # Turned on: read the learned rule file in a worker, as a start with it on does.
            from kiro_crew.dashboard.notification_coordinator import load_rules_soon

            load_rules_soon(state)

    sandbox_posture_keys = ("agent.sandbox", "agent.sandbox_allow_unsandboxed_exec")

    sidebar_switch_keys = (
        "dashboard.channels_enabled",
        "dashboard.schedule_enabled",
        "dashboard.bots_enabled",
    )

    sidebar_view_keys = (
        "dashboard.folder_sort",
        "dashboard.session_sort",
        "dashboard.show_unread_dot",
        "dashboard.recent_tint_count",
        "dashboard.expand_linked_items",
        "dashboard.unfiled_sessions_above_folders",
    )

    def _push_sidebar_view(change: ConfigChange) -> None:
        # The sidebar's folder and session order, unread dot, recency tint, linked-items
        # strip and unfiled-sessions placement (and the folder pickers) read the saved
        # values off the shared config query. A value set from the CLI, $EDITOR, a change
        # card or another dashboard reaches every open one only through a refresh frame.
        if change.touched(*sidebar_view_keys):
            state.push_refresh("config")

    async def _stop_ended_installed_turns(change: ConfigChange) -> None:
        # A preview write can withdraw an installed grant's access mid-turn, and a
        # deleted Bot ends the background turns a grant runs with it.
        if not change.touched("dashboard.feature_previews", "agents"):
            return
        from kiro_crew.dashboard.crew_api_response_cancel import stop_ended_grant_turns

        # Off the watcher's cycle: turns stop one after another and can outlast the
        # applier bound, whose cancel would leave the rest marked but never stopped.
        task = asyncio.create_task(stop_ended_grant_turns(state), name="grant-turns-sweep")
        state._background_tasks.add(task)
        task.add_done_callback(state._background_tasks.discard)
        await asyncio.shield(task)

    async def _settle_decision_cards(change: ConfigChange) -> None:
        # The decision cards preview turned on, from whichever writer: settle a card
        # left ``sending`` while it was off, as startup does.
        from kiro_crew.dashboard import decision_cards_gate

        decision_cards_gate.on_preview_change(state, change)

    def _count_chat_runtime_sharing_toggle(change: ConfigChange) -> None:
        # Adoption telemetry: one count per on/off flip of the preview, from
        # whichever writer flipped it. A synthesized change has no old document.
        if change.old is None or not change.touched("dashboard.feature_previews"):
            return
        from kiro_crew.agent_sdk.chat_runtime_sharing import chat_runtime_sharing_enabled
        from kiro_crew.metrics.chat_runtime_share import record_toggled

        after = chat_runtime_sharing_enabled(change.new)
        if chat_runtime_sharing_enabled(change.old) != after:
            record_toggled(after)

    def _push_app_settings(change: ConfigChange) -> None:
        # The app session mute and the per-app model picker read ``apps`` off the
        # ``kirocrewConfig`` query, which only a refresh frame invalidates.
        if change.touched("apps"):
            state.push_refresh("config")

    def _push_workspaces(change: ConfigChange) -> None:
        # Every Bot's Workspace list and Settings' Workspaces card read queries that
        # never go stale on their own, so a workspace made in another dashboard or
        # window, or by the CLI, is offered there only after a refresh frame.
        state.push_refresh("config")

    def _push_catalog_config(change: ConfigChange) -> None:
        # The agent catalog lists the crewmates and reads these keys, and no writer
        # of them announces itself (the CLI, $EDITOR, a turn's shell, the dashboard's
        # crewmate routes), so this frame is what makes every open picker re-read it.
        # ``agent.kas_bundle`` takes a restart, and a dashboard re-reads the catalog
        # when its socket reconnects.
        state.push_refresh("agents")

    def _push_bot_session_listing(change: ConfigChange) -> None:
        # Each Bot thread's row carries whether its sessions are listed
        # (``crew_mode.stamp_rows``: the global switch, else the Bot's own), so a
        # flip of either from any writer re-sends the slot list and refreshes the
        # roster and config, and every dashboard's lists and switches follow it.
        per_bot = any(p.endswith(".show_sessions_in_list") for p in change.under("agents"))
        if not per_bot and not change.touched("dashboard.show_bot_sessions_in_list"):
            return
        state.push_slots_update()
        state.push_refresh("agents")

    # The workflow-run ceiling and the channel caps are not registered here:
    # WorkflowService and ChannelManager bind their own setters in their
    # constructors (``live.bind``), the rule for an applier a long-lived object owns.
    async def _apply_browser_settings(change: ConfigChange) -> None:
        # Settings -> Browser and the side panel's Preview tab read these keys
        # through the dashboard's `kirocrewConfig` query, which only a `refresh`
        # frame invalidates. A write from this dashboard already invalidates its
        # own cache; a write from the CLI, another window or `$EDITOR` (the
        # origin list edited in config.json while a Preview tab is open) reaches
        # the gateway only through this watcher, so the frame is pushed here.
        if not change.touched("dashboard.browser_local_origins", "browser"):
            return
        state.push_refresh("config")
        if change.touched("dashboard.browser_local_origins"):
            _restart_browser_for_loopback_names(change)
        if change.touched("browser.choice"):
            _release_browser_for_new_choice(change)

    def _release_browser_for_new_choice(change: ConfigChange) -> None:
        # The supervisor reads the choice only when it starts a browser, so a held
        # one stays in use until it stops; the next op then starts the one picked.
        from kiro_crew.browser_harness import supervisor as harness_supervisor
        from kiro_crew.config.paths import config_dir

        sup = harness_supervisor.get_supervisor(config_dir())
        had = None if change.old is None else change.old.browser.choice
        if sup.holds_browser and had != change.new.browser.choice:
            logger.info("browser: browser choice changed; stopping the held browser")
            sup.stop_soon()

    def _restart_browser_for_loopback_names(change: ConfigChange) -> None:
        # Kiro's Chromium maps the listed hostnames to loopback by launch flag, so a
        # list with other names takes effect only in a new browser. Until it stops,
        # the gate admits a mapped name only while it is still listed.
        from kiro_crew.browser_harness import supervisor as harness_supervisor
        from kiro_crew.config.paths import config_dir
        from kiro_crew.config.sections import browser_local_hostnames

        sup = harness_supervisor.get_supervisor(config_dir())
        wanted = browser_local_hostnames(change.new.dashboard.browser_local_origins)
        had = (
            None
            if change.old is None
            else browser_local_hostnames(change.old.dashboard.browser_local_origins)
        )
        if (sup.runs_kiro_chromium or sup.kiro_chromium_starting) and had != wanted:
            logger.info("browser: local preview hostnames changed; restarting Kiro's Chromium")
            sup.stop_soon()

    async def _reconcile_bot_chat_app_tools(change: ConfigChange) -> None:
        # Switching the preview adds or takes away app servers on every Bot chat
        # that has them, from whichever writer flipped it.
        from kiro_crew import bot_chat_app_tools

        await bot_chat_app_tools.on_preview_change(state, change)

    async def _revoke_execution_denied_bot_chats(change: ConfigChange) -> None:
        # Closing blanket third-party trust or removing a per-app grant removes
        # execution admission for apps that relied on it.  Bot chats that are
        # currently running those apps must be stopped immediately -- the same
        # path individual trust revocation takes via stop_app_bot_chat_servers.
        from kiro_crew import bot_chat_app_tools

        await bot_chat_app_tools.on_execution_trust_change(state)

    async def _alarm_crewmate_harness_fallback(change: ConfigChange) -> None:
        # A new Settings harness Crew bots cannot run on moves them onto KAS (where a
        # policy denies KAS, onto the harness a Bot pin lands on, or the gate's own
        # landing when no selectable harness carries a Bot), and so
        # does a cleared pin on a Crew bot whose worker tool limits that harness
        # cannot apply; the bell says so, from whichever writer changed it
        # (dashboard, CLI, $EDITOR).
        from kiro_crew import crewmate_harness_notice

        await crewmate_harness_notice.deliver(state, change.new)

    def _apply_bot_chat_follow(change: ConfigChange) -> None:
        from kiro_crew.dashboard.bot_chat_follow import follow_config_change

        follow_config_change(state, change)

    async def _apply_voice_reply(change: ConfigChange) -> None:
        from kiro_crew.slack.handler import apply_voice_reply_change

        await apply_voice_reply_change(change)
        # A tab reads auto-speak, its after-dictation switch and the speech rate
        # once, when its socket opens; a change from the CLI, a hand edit or
        # another tab reaches an open one only through this frame. Not sent when
        # the apply deferred (it raised): nothing is in force yet.
        state.push_refresh("voice")

    def _follow_kas_workflows(change: ConfigChange) -> None:
        # Each running Kiro Agent chat gets the switch for its next turn. Nothing to
        # do while no Kiro Agent session has started: the module that records them
        # is loaded only by such a start, and every later start states the switch.
        # Off the applier, like the provider switch: a chat's call waits for its
        # session lock, which a turn's cold start can hold past the 10 s bound; each
        # call reads the switch once it holds that lock.
        import sys

        if sys.modules.get("kiro_crew.kas_workflows.chat") is None:
            return
        from kiro_crew.kas_workflows.chat_switch import follow_switch

        task = asyncio.create_task(follow_switch(state), name="kas-workflows-switch")
        state._background_tasks.add(task)
        task.add_done_callback(state._background_tasks.discard)

    def _install_memory_index(change: ConfigChange) -> None:
        # Turning the index on, from any writer, installs usearch in the background.
        from kiro_crew.dashboard import memory_index_install

        memory_index_install.schedule(state, change.new)

    subs = [
        # First, so no other applier's wait comes between the read and these: a wake
        # accepted meanwhile would be judged by the older read.
        live.subscribe("agents", callback=_recheck_owner_wakes, name="owner_bot_wakes"),
        live.subscribe("agents", callback=_follow_profile_mode, name="crewmate.approval_mode"),
        live.subscribe(
            "agent.acp_backend",
            "agent.member_acp_backend",
            "agents",
            callback=_alarm_crewmate_harness_fallback,
            name="crewmate.harness_fallback",
        ),
        live.subscribe(
            "dashboard.browser_local_origins",
            "browser",
            callback=_apply_browser_settings,
            name="browser.settings",
        ),
        live.subscribe("agent.provider", callback=_apply_provider, name="agent.provider"),
        live.subscribe("memory.index", callback=_install_memory_index, name="memory.index.install"),
        live.subscribe(
            "agent.kas_workflows", callback=_follow_kas_workflows, name="agent.kas_workflows"
        ),
        live.subscribe(
            "agent.role_models.background",
            callback=_apply_background_model,
            name="agent.role_models.background",
        ),
        live.subscribe("agent.model", callback=_apply_default_model, name="agent.model"),
        live.subscribe(*tool_grant_keys, callback=_apply_tool_grants, name="agent.tool_grants"),
        live.subscribe(
            "dashboard.surface_channel_sessions",
            callback=_apply_channel_surfacing,
            name="dashboard.chat_list_surfacing",
        ),
        live.subscribe(
            "tunnel.relay_handle_email_domains",
            callback=_apply_relay_labels,
            name="tunnel.relay_labels",
        ),
        live.subscribe(
            "dashboard.shared_crew.typing_idle_seconds",
            callback=_apply_typing_idle,
            name="dashboard.shared_crew.typing_idle_seconds",
        ),
        live.subscribe(
            "agent.log_level", callback=apply_log_level_from_config, name="agent.log_level"
        ),
        live.subscribe(
            "agent.crew_mode_agent",
            callback=_apply_crew_mode_agent,
            name="agent.crew_mode_agent",
        ),
        live.subscribe(
            "dashboard.feature_previews",
            "dashboard.crewmate_threads",
            callback=_push_feature_previews,
            name="dashboard.feature_previews",
        ),
        live.subscribe(
            "dashboard.feature_previews",
            "agents",
            callback=_stop_ended_installed_turns,
            name="dashboard.installed_app_crew_api",
        ),
        live.subscribe(
            "dashboard.feature_previews",
            callback=_settle_decision_cards,
            name="dashboard.decision_cards_settle",
        ),
        live.subscribe(
            "dashboard.feature_previews",
            callback=_count_chat_runtime_sharing_toggle,
            name="dashboard.chat_runtime_sharing_toggle",
        ),
        live.subscribe(
            "dashboard.feature_previews",
            callback=_reconcile_bot_chat_app_tools,
            name="dashboard.bot_chat_app_tools",
        ),
        live.subscribe(
            "agent.apps_allow_third_party",
            "agent.apps_trusted",
            "agent.apps_trusted_repositories",
            "agent.apps_trusted_local",
            callback=_revoke_execution_denied_bot_chats,
            name="agent.bot_chat_execution_trust",
        ),
        live.subscribe("apps", callback=_push_app_settings, name="apps"),
        live.subscribe(
            "workspaces", "default_workspace", callback=_push_workspaces, name="workspaces"
        ),
        live.subscribe(
            "agents",
            "agent.acp_backend",
            "agent.member_acp_backend",
            "agent.default_agent",
            callback=_push_catalog_config,
            name="agent_catalog.config",
        ),
        live.subscribe(
            "dashboard.show_bot_sessions_in_list",
            callback=_push_bot_session_listing,
            name="dashboard.show_bot_sessions_in_list",
        ),
        live.subscribe(
            "agents", callback=_push_bot_session_listing, name="agents.show_sessions_in_list"
        ),
        live.subscribe(
            "dashboard.command_bar_enabled",
            callback=_push_command_bar,
            name="dashboard.command_bar_enabled",
        ),
        live.subscribe(
            *sidebar_switch_keys,
            callback=_push_sidebar_switches,
            name="dashboard.sidebar_switches",
        ),
        live.subscribe(
            "dashboard.language", callback=_push_dashboard_language, name="dashboard.language"
        ),
        live.subscribe(
            "overnight_update", callback=_push_overnight_update, name="overnight_update"
        ),
        live.subscribe(
            "dashboard.update_reminders",
            callback=_push_update_reminders,
            name="dashboard.update_reminders",
        ),
        live.subscribe("decisions", callback=_push_decisions, name="decisions.card"),
        live.subscribe(
            *smart_notification_keys,
            callback=_push_smart_notification,
            name="dashboard.smart_notification",
        ),
        live.subscribe(
            "dashboard.note_feedback", callback=_push_note_feedback, name="dashboard.note_feedback"
        ),
        live.subscribe(
            *sandbox_posture_keys, callback=_push_sandbox_posture, name="agent.sandbox.posture"
        ),
        live.subscribe(
            *sidebar_view_keys, callback=_push_sidebar_view, name="dashboard.sidebar_view"
        ),
        # Slack's live voice state follows the file, so a CLI or hand edit of
        # voice_reply (enabled above all) reaches a running gateway.
        live.subscribe("voice_reply", callback=_apply_voice_reply, name="voice_reply"),
        live.subscribe(
            "dashboard.terminal.enabled",
            callback=_apply_terminal_enabled,
            name="dashboard.terminal.enabled",
        ),
        # A Bot's model or effort changed by the CLI or a hand edit clears the Bot's
        # chat's own pick, as an editor save does. After the session manager's
        # applier, whose subscription predates this one, has rebuilt the factory.
        live.subscribe(
            "agents",
            callback=_apply_bot_chat_follow,
            name="bot_chat.follow",
        ),
    ]
    # Closures are held strongly by the registry; keep the handles on the app so
    # the registrations are visible (and cancellable) from tests.
    app["config_watch_subscriptions"] = subs

    # The watcher is NOT started from ``on_startup``: aiohttp runs those hooks
    # inside ``runner.setup()``, before the listener binds, and ``start()`` awaits
    # an off-loop fingerprint. ``no-new-work-on-gateway-boot-path`` forbids a new
    # awaited step there, so both entrypoints call ``_kick_config_watch`` strictly
    # after ``_start_site`` returns, like the connections scavenge. Only the
    # cleanup hook is registered here, before ``runner.setup()`` freezes the lists.
    app["config_watch_initial"] = initial

    async def _config_watch_shutdown(app_: web.Application) -> None:
        try:
            await live.watch().stop()
        except Exception:  # noqa: BLE001 — one cleanup hook must not suppress later hooks
            logger.warning("Config watcher stop failed during shutdown", exc_info=True)
        # Connected computers: stop local connectors (and their process trees)
        # and close remote connector sockets. Grants and records are kept.
        # Nothing to stop (a no-op) unless the preview was on.
        from kiro_crew.connected_computers.disable import shutdown as connected_shutdown

        try:
            await connected_shutdown()
        except Exception:  # noqa: BLE001 — one cleanup hook must not suppress later hooks
            logger.warning("Connected computers shutdown failed", exc_info=True)
        lifecycle = getattr(state, "_dynamic_cards", None)
        if lifecycle is not None:
            try:
                # One call rather than reaching for a worker attribute: the producer owns
                # two tasks, the model queue and the number refresher, and both must settle.
                await lifecycle.shutdown()
            except Exception:  # noqa: BLE001 — one cleanup hook must not suppress later hooks
                logger.warning("Dynamic cards shutdown failed", exc_info=True)
        # Cancel back-off retry timers for unconfirmed KAS close handles so they
        # do not fire after the event loop is closed.
        try:
            from kiro_crew.bot_chat_app_tools import cancel_pending_close_timers

            cancel_pending_close_timers()
        except Exception:  # noqa: BLE001 — one cleanup hook must not suppress later hooks
            logger.warning("Bot-chat pending-close timer cancel failed", exc_info=True)

    app.on_cleanup.append(_config_watch_shutdown)


def _kick_config_watch(app: web.Application, state: DashboardState) -> None:
    """Start the live-config watcher as a tracked background task, post-bind.

    Called by both gateway entrypoints only after ``_start_site`` has returned.
    The watcher primes from the config the gateway booted with, then reloads and
    diffs the file on its first cycle, so an edit made between the boot-time
    load and this point is applied rather than lost.

    The prime is done HERE, synchronously, before the task is scheduled:
    ``create_task`` runs nothing until the caller yields, and
    ``GatewayOrchestrator.run`` reaches ``_start_channel_transports`` a few
    awaits after this returns, so a prime left to ``start()`` leaves
    ``live.snapshot()`` at ``None`` for the first transports -- whose per-turn
    reads then fall back to a disk ``KiroCrewConfig.load()``. ``prime`` is a
    plain attribute store, so nothing here awaits on the boot path;
    ``start(initial=...)`` re-primes the same object with the fingerprint unset,
    so the first cycle still reloads and diffs the file.
    """
    from kiro_crew.config import live

    initial = app.get("config_watch_initial")
    watcher = live.watch()
    if initial is not None and not watcher.started:
        watcher.prime(initial)

    async def _start() -> None:
        # The setting is known now: the notification boot load, which kept what either
        # ring rule keeps, is held to the one rule (the in-memory trim each delivery
        # runs, ``inbox.kept_in_ring``). Here rather than on the boot path.
        try:
            coordinator = getattr(state, "_notification_coordinator", None)
            if coordinator is not None and live.snapshot() is not None:
                coordinator._trim_held_notes(state)
        except Exception:  # noqa: BLE001 — the next delivery trims again
            logger.warning("Notification ring trim failed to run", exc_info=True)
        current = initial
        try:
            current = live.snapshot() or initial
            if current is not None:
                state.set_dynamic_cards_enabled(current.dashboard.dynamic_dashboard_cards)
        except Exception:  # noqa: BLE001 — optional cards must not disable live configuration
            logger.warning("Automatic dashboard cards failed to start", exc_info=True)
        if current is not None:
            # An index that was already on gets its dependency now; a switch-on
            # later comes through the `memory.index` applier.
            from kiro_crew.dashboard import memory_index_install

            memory_index_install.schedule(state, current)
        try:
            await live.watch().start(initial=initial)
        except Exception:  # noqa: BLE001 — a dead watcher must not take the gateway down
            logger.warning("Live config watcher failed to start", exc_info=True)
        # Post-bind, in this background task: the local controller of connected
        # computers, only when this machine opted in. Off starts and reads nothing.
        from kiro_crew.connected_computers.disable import start_if_enabled

        start_if_enabled()
        # The owner's event watches: a deferred task that ends when there are none.
        from kiro_crew.event_watch.service import start_if_needed

        start_if_needed(state)

    task = asyncio.create_task(_start())
    state._background_tasks.add(task)
    task.add_done_callback(state._background_tasks.discard)
