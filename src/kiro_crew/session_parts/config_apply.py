"""How configuration reaches a live ``SessionManager``.

A ``config.json`` write the watcher observes (the three start widths among it), a
compaction threshold another writer published, the provider factory the gateway start
hands over once its agent specs are settled, and the cold-start queue widths it sizes
from the host after it binds.

Each function here whose first parameter is ``self`` is a ``SessionManager``
member: the class binds it by name (``kiro_crew.session``), so it reads and writes the
manager's own state on the instance, and a patch of the member on the class or
on an instance reaches every caller.

Instance fields written: ``_adopted_autocompact_pct``, ``_cfg``, ``_cold_start_agent``,
``_provider_factory``.

Instance fields read: ``_background_runtime``, ``_compaction``.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

from kiro_crew.agent_sdk.backends import ACP_BACKEND_CODEX
from kiro_crew.cold_start_sizing import cached_cold_start_concurrency, configure_runtime_spawn_width
from kiro_crew.config import live
from kiro_crew.config.load_memo import own_copy
from kiro_crew.config.loader import published_autocompact_pct
from kiro_crew.config.resolution import degraded_now
from kiro_crew.session_allocation import resize_cold_start_semaphore, widen_cold_start_semaphore
from kiro_crew.session_parts.policy import BACKGROUND_AGENT, BACKGROUND_KEY, CONSOLIDATE_KEY
from kiro_crew.session_start_sizing import host_capacity

if TYPE_CHECKING:
    from kiro_crew.config import KiroCrewConfig
    from kiro_crew.config.live import ConfigChange
    from kiro_crew.session import ProviderFactory, SessionManager
    from kiro_crew.start_priority import PrioritySemaphore


# The sections this manager subscribes to; a degraded one defers the apply.
_CONFIG_SECTIONS: tuple[str, ...] = (
    "session",
    "agent",
    "watchdog",
    "agents",
    "workspaces",
    "default_workspace",
    # aws.project_profiles is read off ``_cfg`` at each spawn.
    "aws",
    # apps.<name>.model is a tier of the new-session model ladder, read off
    # ``_cfg`` at each cold start (session._session_model).
    "apps",
    # templates.<name>.model is the tier above a template's spec pin, read off
    # ``_cfg`` at each cold start and at a warm claim.
    "templates",
)
# Paths honoured only by a rebuilt provider factory or a re-derived warm pool.
# Anything else under ``session``/``agent`` is read off ``_cfg`` at its point of
# use, so adopting the new config object is the whole apply.
_FACTORY_CONFIG_PATHS: tuple[str, ...] = (
    "agent.model",
    "agent.reasoning_effort",
    "agent.acp_backend",
    "agent.role_efforts",
    "agent.tool_search",
    "agent.tool_search_min_pct",
    "agent.tool_search_min_tokens",
    "agent.sandbox",
    "agent.harness_sandbox",
    "agent.sandbox_allow_no_isolation",
    "agent.sandbox_allow_unsandboxed_exec",
    # A warm process carries the read-only layer it was spawned under.
    "agent.sandbox_readonly_paths",
    "agent.sandbox_readonly_exceptions",
    "agent.member_acp_backend",
    # A warm process carries the environment it was spawned with.
    "agent.env",
    # Codex is told at spawn whether it may run commands in Crew's sandbox alone.
    "agent.codex_external_sandbox",
    # The warm pool's agent is `session.pool_agent or agent.default_agent`, and
    # WarmPoolState.agent is captured once, so the default is a factory input.
    "agent.default_agent",
    # A pin picks which file a pooled provider of a contested name runs, so a
    # warm provider started under the previous pin is retired, not claimed.
    "agent.spec_pins",
    # The factory's fallback launches a template on templates.<name>.model, so a
    # warm process started under the previous pick is retired, not claimed.
    "templates",
    "session.pool_size",
    "session.pool_agent",
    "session.pool_ttl_secs",
    # The warm pool's cwd is `default_project_dir()`, resolved from these two
    # and captured into WarmPoolState, so a workspace edit must re-derive the
    # pool or a cwd-less subagent keeps inheriting the previous directory.
    "workspaces",
    "default_workspace",
)


async def _on_config_change(self: SessionManager, change: ConfigChange) -> None:
    """Hot-apply a ``config.json`` write observed by the config watcher.

    Every writer (dashboard, ``kirocrew config set``, ``$EDITOR``) lands here.
    The new config is adopted as ``_cfg`` unconditionally, since the cleanup loop
    and soft-stop read it live. A factory-bound default goes through
    ``refresh_defaults`` so live sessions keep running; a ``watchdog.*`` or
    per-crew ``watchdog_*`` change re-clamps every live handle.

    Fails closed: a watched section the change's own read discarded holds
    DEFAULTS, and adopting them would rebuild the factory on the default model and
    drain the warm pool, so the apply is deferred and the watcher retries each tick;
    the load that repairs it applies (``degraded_now``).
    """
    if degraded_now(change.new).intersection(self._CONFIG_SECTIONS):
        raise live.ConfigDeferred(change.changed)
    # A crewmate's harness pin (``agents.<name>.acp_backend``) is read by the
    # provider factory from the config it was built with, so editing it outside
    # the crew editor (``kirocrew config set``, ``$EDITOR``) rebuilds the factory
    # the same way, or the edit would wait for the next gateway start. Its effort
    # pin is read the same way, and the Bot's chat reset the dashboard's applier
    # arms after this one must restart through a factory that holds it.
    if change.touched(*self._FACTORY_CONFIG_PATHS) or any(
        path.rsplit(".", 1)[-1] in ("acp_backend", "reasoning_effort")
        for path in change.under("agents")
    ):
        await self.refresh_defaults(cfg=change.new)
        if change.touched("agent.env"):
            # The shared background runtime is a long-lived process with the
            # environment it was spawned with; the factory rebuild above does
            # not reach it, so free its slot for one that reads the new map.
            await self._background_runtime.retire_for_spawn_change("agent.env changed")
        elif change.touched("agent.codex_external_sandbox"):
            # Codex is told of it at spawn too; other backends never read it.
            await self._background_runtime.retire_for_spawn_change(
                "agent.codex_external_sandbox changed", backend=ACP_BACKEND_CODEX
            )
        if change.touched("agent.env", f"templates.{BACKGROUND_AGENT}.model"):
            # So do the persistent background sessions, which also start on this
            # pin when it is set (``background_session_model``): reset each once no
            # turn holds it, once for both, so the next one spawns with both.
            from kiro_crew.consolidation_gate import keys  # main's one key with the fabric off

            await self.reset_after_turns((BACKGROUND_KEY, CONSOLIDATE_KEY, *keys()[1:]))
    else:
        async with self._lock:
            self._cfg = change.new
    if change.touched(*_START_WIDTH_PATHS):
        # An ``auto`` width sizes from the host reading; with none taken yet it would
        # size to the floor and stay there, so take it first (disk I/O, off the loop).
        await asyncio.to_thread(host_capacity)
        self._cold_start_agent = getattr(change.new, "agent", None)
        _resize_cold_start_queues(self._start_sem, self._cold_start_agent)
    if not getattr(getattr(change.new, "session", None), "idle_compaction", False):
        # Turning the setting off ends every pending idle stretch now, rather
        # than leaving each timer to decline when it fires.
        compaction = self.__dict__.get("_compaction")
        if compaction is not None:
            compaction.idle.cancel_all()
    # Every config input ``_load_watchdog_settings`` reads: the windows, the
    # ceiling that clamps them, the interactive policy and the crew overrides.
    if change.touched(
        "watchdog", "agent.chat_turn_timeout_secs", "agent.interactive_command_policy"
    ) or any(path.rsplit(".", 1)[-1].startswith("watchdog_") for path in change.under("agents")):
        await self._rebind_live_watchdogs(change.new)


async def refresh_defaults(self: SessionManager, cfg: KiroCrewConfig | None = None) -> None:
    """Adopt changed defaults for new sessions without touching live sessions.

    ``cfg`` is an already-loaded config (the watcher's); ``None`` loads one
    off-loop.
    """
    await self._lifecycle_boundary().refresh_defaults(cfg)


def _sync_autocompact_pct(self: SessionManager) -> None:
    """Adopt a newly published compaction threshold, if one arrived.

    ``_cfg`` captures the threshold at start; every ``KiroCrewConfig.load``
    publishes it and prompt assembly loads config once per turn, so a write from
    any writer is in force by the next context reading without a restart.

    Adopt only on CHANGE: a manager built with its own threshold keeps it, and
    the sync stays idempotent for the gate that calls it on every reading. Reads
    a module-level snapshot, never config.json, because it runs on the loop.
    """
    published = published_autocompact_pct()
    if published != self._adopted_autocompact_pct:
        self._adopted_autocompact_pct = published
        self._cfg = own_copy(self._cfg)  # the watcher's snapshot after a live apply
        self._cfg.session.autocompact_pct = published


async def reload_provider_factory(
    self: SessionManager, cfg: KiroCrewConfig | None = None, *, defer_busy: bool = False
) -> None:
    """Rebuild the provider factory and retire sessions created by the old one.

    ``cfg`` is the config the live applier already holds; ``None`` loads.
    ``defer_busy`` resets a session a turn holds when that turn ends instead of now.
    """
    await self._lifecycle_boundary().reload_provider_factory(cfg=cfg, defer_busy=defer_busy)


def install_provider_factory(self: SessionManager, provider_factory: ProviderFactory) -> None:
    """Let sessions start: hand over the factory this manager was built without.

    The gateway start builds the manager before its agent specs are settled and calls
    this once they are. Until then every start path finds no factory and refuses.
    """
    self._provider_factory = provider_factory


def widen_cold_start_queues(self: SessionManager) -> None:
    """Grow both cold-start queues to the widths the cached host reading gives.

    The gateway calls this on the loop after its post-bind sizing task has
    read the host, so for ``"auto"`` the manager's ``_start_sem`` and the
    published runtime spawn width move from their floors to the host-sized
    widths without a probe here. An explicit integer is already at its
    width, so this is a no-op for it. Never shrinks a queue.

    Sized from ``_cold_start_agent``, the settings the queues were last sized
    from: the manager was built with them, and :func:`_on_config_change` moves
    them, and the queues, when one of the three start widths changes. This runs
    again whenever a later host reading raises the ``auto`` width
    (``start_gate_widening``).
    """
    agent = self._cold_start_agent
    configure_runtime_spawn_width(agent)
    widen_cold_start_semaphore(self._start_sem, cached_cold_start_concurrency(agent))
    from kiro_crew.edition_locks import runtime_fabric_on

    if runtime_fabric_on():
        from kiro_crew.cold_start_sizing import widen_unshared  # the main-width permit beside it

        widen_unshared(self._start_sem, agent)


#: The settings the cold-start queues are sized from: their own two widths and
#: the ``session/new`` width their ``auto`` follows.
_START_WIDTH_PATHS: tuple[str, ...] = (
    "agent.session_start_concurrency",
    "agent.cold_start_concurrency",
    "agent.runtime_spawn_concurrency",
)


def _resize_cold_start_queues(start_sem: PrioritySemaphore, agent: object) -> None:
    """Size both cold-start queues from *agent*, wider or narrower.

    ``PrioritySemaphore.resize``: a narrower queue admits no new start until
    fewer than its width hold a permit, and no start already in is cancelled.
    *start_sem* is the manager's own queue; the runtime spawn admission takes
    the published width on its next lookup. No I/O: ``"auto"`` is sized from
    the cached host reading.
    """
    configure_runtime_spawn_width(agent)
    resize_cold_start_semaphore(start_sem, cached_cold_start_concurrency(agent))
    from kiro_crew.edition_locks import runtime_fabric_on

    if runtime_fabric_on():
        from kiro_crew.cold_start_sizing import resize_unshared  # the main-width permit beside it

        resize_unshared(start_sem, agent)
