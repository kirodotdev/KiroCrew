"""The start's agent specs: rebuilt beside the rest of the start, settled before use.

The rebuild re-derives every generated spec's grants under the governance ceiling of
this start, so nothing may read a spec, start a session, a worker or an app, or probe
an MCP server before it is done. ``_begin_agent_specs`` hands it to a worker thread
where ``_init_services`` reaches it, and the services that read no spec are built
meanwhile. ``_follow_agent_specs`` then runs, in order and on one tracked task, the
start steps that need its result:

1. the rebuild's own report, the launch decision and first-run setup
   (``_install_agent_specs``);
2. last run's MCP overlays set aside, after the rebuild has read which servers they
   route;
3. the app crons reconciled, after first-run setup has seeded the admission policy, and
   after an app whose update was killed half-way has its old version back;
4. the session manager's provider factory, whose fallback model is the rebuilt spec's.

``_agent_specs_ready`` is the one wait for all of it. ``start_dashboard`` awaits it
before built-in adoption, the first step that writes the same files, and the API-only
start awaits it before its server is built, so both hold it ahead of the listener. Until
step 4 the session manager has no factory, and every session start refuses without one,
whoever asks. A failure of any step but the rebuild stops the start at that wait. Some
homes do not overlap the rebuild (``_begin_agent_specs``).

Orchestrator fields read: ``_cfg``, ``sessions``.
Orchestrator fields written: ``_agent_specs_task``, ``_agent_specs_settled``,
``_background_tasks``.

Composed by :mod:`kiro_crew.slack.gateway`, whose globals its functions run on;
see :mod:`kiro_crew.slack.gateway_runtime`.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import asyncio
    import contextvars
    import os
    from pathlib import Path

    from kiro_crew.slack.gateway import (
        GatewayOrchestrator,
        build_provider_factory,
        current_context,
        kiro_agents_dir,
        logger,
        safe_context_call,
    )


async def _begin_agent_specs(self: GatewayOrchestrator) -> None:
    """Start the agent-spec rebuild on a worker thread; ``_agent_specs_ready`` waits for it.

    Handed to the executor here, not on the task's first step: ``_init_services`` keeps
    the loop busy after this line, and the rebuild runs through that.

    Two kinds of rebuild are waited for here instead. The first of an install also
    creates the first crewmate, which opens a private memory store, and the memory
    barrier the caller closes next refuses every memory consumer until after the bind.
    And one that loads whole packages must not do it beside the loop's own imports
    (``spec_rebuild_imports.enters_packages``).
    """
    loop = asyncio.get_running_loop()
    rebuilt: asyncio.Future[Path]
    alone = True
    try:
        # On the loop first: importing this loads what the rebuild's thread needs.
        from kiro_crew import spec_rebuild_imports
        from kiro_crew.agent import (  # circular import
            first_crewmate_pending,
            rebuild_agent_config,
        )

        alone = await asyncio.to_thread(
            lambda: first_crewmate_pending() or spec_rebuild_imports.enters_packages()
        )
        context = contextvars.copy_context()
        # Off-loop, with the fork refresh deferred: per-fork work scales with fork count.
        # rebuild_agent_config owns the deferral (skip + background schedule together),
        # so this caller cannot get half the pair.
        rebuilt = loop.run_in_executor(
            None, lambda: context.run(rebuild_agent_config, refresh_forks="defer")
        )
    except Exception as exc:
        # Reported where a failed rebuild is.
        rebuilt = loop.create_future()
        rebuilt.set_exception(exc)
    self._agent_specs_task = asyncio.create_task(self._install_agent_specs(rebuilt))
    self._background_tasks.add(self._agent_specs_task)
    self._agent_specs_task.add_done_callback(self._background_tasks.discard)
    if alone:
        await self._agent_specs_installed()


async def _install_agent_specs(self: GatewayOrchestrator, rebuilt: asyncio.Future[Path]) -> None:
    """Report *rebuilt*, run first-run setup, and verify the specs are on disk."""
    # Auto-install agent config so MCP servers are always up to date
    try:
        path = await rebuilt
        logger.info("Agent config installed: %s", path)
        # The chat servers' -OO launch decision those specs were written with, in
        # this process's env, so the gatewayd it spawns later checks spawns against
        # the same argv (``opt2_pycache.adopt_launch_decision``).
        from kiro_crew import opt2_pycache

        await asyncio.to_thread(opt2_pycache.hand_launch_decision, os.environ)

        # Deliver shim + one-time stale-MCP purge automatically — the
        # desktop app launches the gateway but never runs `kirocrew setup`.
        #
        # Routed through the CPP seam (``AgentRuntime.run_first_run_setup``)
        # rather than importing ``agent.run_first_run_setup`` directly, so
        # first-run setup is genuinely extensible: an edition composes an
        # adapter that adds its own one-time provisioning on top. The
        # ``DefaultAgentRuntime`` delegates to exactly the same
        # ``agent.run_first_run_setup()`` a direct import would call, so the
        # standalone build is behaviorally identical (asserted in
        # test_cpp_wiring_standalone).
        #
        # ``safe_context_call`` keeps a transient adapter error from breaking
        # startup (``fallback=None`` matches the seam's ``-> None`` contract),
        # matching the best-effort posture of this block.
        # The fail-closed guarantee for a non-standalone host is already
        # discharged EARLIER, by ``boot_platform`` in ``run_gateway``: it
        # aborts before the orchestrator is built, so a companion that cannot
        # compose never reaches this line. (Note the enclosing
        # ``except Exception`` would itself absorb a PlatformCompositionError
        # raised here — which is why boot, not this call site, is where that
        # invariant is enforced.)
        # In a thread: its MCP cleanup waits for the lock the MCP page's saves hold.
        await asyncio.to_thread(
            safe_context_call,
            lambda: current_context().agent_runtime.run_first_run_setup(),
            fallback=None,
            log_message="agent_runtime.run_first_run_setup failed",
        )
    except Exception:
        # A rebuild PlatformCompositionError lands here too: platform boot enforces composition.
        # Boot deliberately continues: a gateway with no agent spec still
        # serves the dashboard, and one command repairs it. But this is NOT a
        # warning-level event — without a spec on disk kiro-cli answers every
        # session/set_mode with "Mode '<name>' not found", so EVERY chat turn
        # and every background turn fails for the life of the install. Log at
        # ERROR and print the remedy, mirroring _check_missing_deps: the
        # desktop app launches the gateway with no terminal in sight, so the
        # log is the only durable record and the print is what a
        # console-launched operator actually sees.
        logger.error("Agent config install failed", exc_info=True)
        print(
            "ERROR: agent config install failed — chat sessions cannot start. "
            "Repair with: kirocrew setup --agent-only --clean"
        )

    # Verify what actually landed on disk, whether or not the block above
    # raised. An exception is only one of the ways to end up with no spec (see
    # missing_required_agent_specs for the two silent ones), and the failure
    # mode is identical in all of them: every turn dies at session/set_mode.
    # Deliberately outside the try above so a raising install still gets
    # verified, and best-effort itself so a stat error cannot break boot.
    try:
        from kiro_crew.agent import missing_required_agent_specs  # circular import

        missing = missing_required_agent_specs()
        if missing:
            logger.error(
                "Agent specs missing after install: %s (in %s) — every chat turn "
                "will fail at session/set_mode with \"Mode '<name>' not found\". "
                "Repair with: kirocrew setup --agent-only --clean",
                ", ".join(missing),
                kiro_agents_dir(),
            )
            print(
                f"ERROR: agent specs missing after install: {', '.join(missing)} — "
                "chat sessions cannot start. "
                "Repair with: kirocrew setup --agent-only --clean"
            )
    except Exception:
        logger.debug("Agent spec verification failed", exc_info=True)


def _follow_agent_specs(self: GatewayOrchestrator) -> None:
    """Start the task that settles the specs and runs what needs them, in order."""
    task = asyncio.create_task(self._settle_agent_specs())
    self._agent_specs_settled = task
    self._background_tasks.add(task)
    task.add_done_callback(self._background_tasks.discard)


async def _settle_agent_specs(self: GatewayOrchestrator) -> None:
    """The start steps that need the rebuilt specs (the module docstring's order)."""
    await self._agent_specs_installed()
    # Last run's overlays are moved aside in one rename (deleted after the bind): they
    # name last run's stubs, so a chat that starts before this run's rewrite would
    # start a server since removed. After the rebuild, which reads from them which
    # servers the gateway routes.
    from kiro_crew.mcp_gateway.overlay_prune import set_aside_overlays
    from kiro_crew.mcp_gateway.rewriter import resolve_overlay_dir

    await asyncio.to_thread(
        set_aside_overlays, resolve_overlay_dir(self._cfg.mcp_gateway.overlay_dir)
    )
    # Before the reconcile, which removes the jobs of an app it finds no record of, and
    # before the apps are vetted. One listing of an empty folder when no update was cut.
    from kiro_crew.apps.interrupted_updates import recover_all

    await recover_all()
    await self._reconcile_app_crons()
    if self.sessions is not None:
        self.sessions.install_provider_factory(build_provider_factory(self._cfg))


async def _agent_specs_installed(self: GatewayOrchestrator) -> None:
    """Wait for the rebuild and first-run setup alone.

    ``asyncio.wait`` leaves the task running when the waiter is cancelled: several
    steps wait for it, and one of them ending early must not end the install.
    """
    task = getattr(self, "_agent_specs_task", None)
    if task is not None:
        await asyncio.wait({task})
        task.result()


async def _agent_specs_ready(self: GatewayOrchestrator) -> None:
    """Wait until every step of ``_settle_agent_specs`` is done; raise what stopped one."""
    task = getattr(self, "_agent_specs_settled", None)
    if task is not None:
        await asyncio.wait({task})
        task.result()
