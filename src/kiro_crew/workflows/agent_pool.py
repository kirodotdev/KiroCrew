"""Warm session pool for workflow ``ctx.agent()`` calls.

The cold path (``agent_exec.build_agent_fn``) gives every call a fresh session
keyed ``wf:{run_id}:{i}``, so each pays a full cold start: subprocess spawn, ACP
``initialize`` and ``session/new`` (the MCP-toolset + system-prompt load, the
dominant cost).

This module uses :class:`kiro_crew.acp.worker_pool.WorkerPool` to keep a small set
of WARM workflow sessions alive and reuse them across calls:

  * **Isolation preserved** — the engine hands each *concurrent* task a DISTINCT
    worker (its own live session), so parallel ``ctx.agent()`` calls never share
    conversational state.
  * **Warm reuse** — a *sequential* task reuses an idle worker after a cheap
    clean-slate reset (``provider.new_conversation()`` — fresh ``session/new`` on
    the same live process, skipping spawn + ``initialize``). No cold start on a
    backend on the shared runtime or in ``ACP_BACKENDS_CLIENT_NEW_CONVERSATION``;
    any other backend on its own ``AcpClient`` is reset by kill and respawn.
  * **Self-healing** — a worker whose process died is retired and replaced.
  * **Bounded** — at most ``max_workers`` live sessions; startup throttled to
    ``max_starting`` concurrent spawns (matches the workflow concurrency cap).

Each worker owns a stable SessionManager key ``wf-pool:{run_id}:{worker_id}`` so
the manager's own warm per-key fast path returns it instantly on reuse.

Kept dependency-light: ``SessionManager`` and ``stream_and_collect`` are injected,
so this is unit-testable with fakes and never spawns kiro-cli in tests.
"""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import itertools
import logging
import time
from contextvars import ContextVar
from typing import Any, Callable, Optional

from kiro_crew.acp.worker_pool import WorkerPool
from kiro_crew.agent_sdk.mcp_problems import UNATTENDED_MCP_WAIT_SECS, wait_for_declared_mcp
from kiro_crew.channel_spec_hooks import SessionSpecGate
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.dashboard.workflow_step_mode import under_launch
from kiro_crew.llm_helpers import ToolApprovalPolicy, stream_and_collect
from kiro_crew.llm_helpers_parts.backend_errors import wide_fanout_transient_retries
from kiro_crew.messaging.identity import publish_turn_identity
from kiro_crew.security import redact
from kiro_crew.subagent_backend_guards import judge_step_session
from kiro_crew.taskq.adapters.runner import (
    RunnerAdmission,
    RunnerAdmissionRefused,
    RunnerLane,
    lane_for,
    workflow_task_id,
)
from kiro_crew.taskq.dependency import DEFAULT_MAX_ATTEMPTS as DEPENDENCY_MAX_ATTEMPTS
from kiro_crew.taskq.dependency import DependencySignal, classify_exception
from kiro_crew.taskq.model import KIND_WORKFLOW_AGENT, SIDE_EFFECT_UNKNOWN
from kiro_crew.unattended_fail_closed import unattended_kwargs
from kiro_crew.usage_limit_pause import SCOPE as LIMIT_SCOPE

# Per-step tool-call ceiling is imported from agent_exec so the pooled and cold
# paths cannot diverge; ``test_workflows_agent_pool.py`` pins them equal.
from kiro_crew.workflows import shared_nodes
from kiro_crew.workflows.agent_exec import (
    _MAX_TURNS_PER_STEP,
    StepStopWatch,
    WorkflowEffortInvalid,
    WorkflowSpawnRefused,
    apply_step_effort,
    step_backend_kwargs,
    step_effort_kwargs,
    step_gate_agent,
    step_gate_app_kwargs,
    step_limit_continue,
    step_on_event,
    step_session_name,
    step_text,
    step_usage_row,
    vet_step_spawn,
)
from kiro_crew.workflows.shared_nodes import acquire_step_session
from kiro_crew.workflows.step_hooks import StepTurnHooks, open_step_hooks

logger = logging.getLogger(__name__)

#: The oldest a conversation prepared ahead (:meth:`_WorkflowSessionWorker.prepare_reuse`)
#: may be when its step starts. Its session-start projection (agent spec, steering,
#: which MCP servers mount) is from when it was made, and a worker can sit idle
#: between a workflow's phases; past this the step makes its conversation again.
PREPARED_MAX_AGE_SECS = 30.0


def _config_generation() -> object:
    """The adopted config object: a new one each time the watcher adopts a change."""
    from kiro_crew.config import live

    return live.snapshot()


#: The ``opts`` of the step ``agent_fn`` is running. Set by ``agent_fn`` around
#: each call and read by ``_run_step``: a pooled worker's
#: ``send_message(prompt, timeout)`` carries no step options, and
#: ``WorkerPool.send`` awaits it in the caller's own task, so the value reaches it.
_STEP_OPTS: ContextVar[Optional[dict]] = ContextVar("workflow_step_opts", default=None)

# A warm sub-pool's identity: (agent, model, cwd, effort).
_PoolKey = tuple[Optional[str], Optional[str], Optional[str], Optional[str]]


def _log_unpooled_teardown_failure(action: str, exc: BaseException) -> None:
    """Record a failed unpooled ``release``/``destroy`` without leaking detail.

    Type name only — no ``str(exc)``, no ``exc_info`` — because provider errors
    can echo conversation text. A leaked lease or provider process is
    operator-relevant, hence WARNING.
    """
    logger.warning(
        "workflow pool: unpooled session teardown (%s) failed: %s",
        action,
        type(exc).__name__,
    )


async def _run_step(
    provider: Any,
    prompt: str,
    hooks: Optional[StepTurnHooks] = None,
    *,
    key: str,
    timeout: Optional[float] = None,
    stop: Optional[StepStopWatch] = None,
    app: str = "",
    agent: str = "",
) -> str:
    """Stream one workflow agent step through ``provider`` and redact its output.

    *hooks* are the step's turn hooks (``step_hooks.open_step_hooks``): their spec
    PreToolUse gate judges each call and they fire ``PostToolUse``; the caller opens
    them and fires ``Stop`` once the turn has landed. Without them only the spec's
    PreToolUse gate runs.

    Single source of truth for the per-step contract shared by the pooled worker
    and the ``session=`` bypass path: AUTO_APPROVE policy, the shared
    ``_MAX_TURNS_PER_STEP`` tool-call ceiling, an optional per-task ``timeout``
    (via ``asyncio.wait_for`` — the pool passes its per-task bound here so a
    wedged turn is terminated instead of holding a permit until the run ceiling),
    and canonical output redaction (parity with ``agent_exec`` — prevents
    credential or exfiltration-URL leakage into workflow results stored in
    history / injected into parent chat). A person-only directive the step
    calls is refused and audited on *key*, the step's session, and the refusal
    leads the text unless the step has a ``schema=`` (``_STEP_OPTS``), whose text
    is validated as JSON; each tool call it starts goes to the run's progress
    (``agent_exec.step_on_event``). Its permission requests are answered under the
    approval mode of the chat the run follows (``workflow_step_mode.under_launch``).

    A caller that writes the turn's usage row passes its own ``stop`` and calls
    ``stop.raise_if_interrupted()`` after that write, so a turn cut off from outside
    is still billed; without one, a cut-off turn raises here. *app* is the app a run an
    app started belongs to, whose profile the gate judges the step's calls under. *agent*
    is the step's agent (``agent_exec.step_gate_agent``), whose own profile judges them
    when no app's does.
    """
    watch = stop if stop is not None else StepStopWatch()
    refusals: list[str] = []
    opts = _STEP_OPTS.get() or {}
    turn = stream_and_collect(
        provider,
        prompt,
        approval_policy=ToolApprovalPolicy.AUTO_APPROVE,
        max_turns=_MAX_TURNS_PER_STEP,
        transient_retries=wide_fanout_transient_retries(),
        budget_key=key,
        on_complete=watch.on_complete,
        on_event=watch.observe(step_on_event(key, refusals, opts, provider)),
        spec_hooks=hooks or SessionSpecGate(provider, key),
        agent=agent,
        request_limit_continue=step_limit_continue(),
        **step_gate_app_kwargs(app),
        **(await unattended_kwargs()),
    )
    coro = under_launch(opts, turn)
    # The Hooks page's PreToolUse fires inside the stream, judged as the step's agent.
    async with hooks.streaming() if hooks is not None else contextlib.nullcontext():
        text = await (asyncio.wait_for(coro, timeout) if timeout is not None else coro)
    if stop is None:
        watch.raise_if_interrupted()
    if hooks is not None:
        hooks.reply = text  # Stop hears the reply, not the executor's refusal lines
    return redact(step_text(refusals, text, opts))


def _takes_background_end(new_conv: Callable[..., Any]) -> bool:
    """Whether *new_conv* accepts ``end_old_in_background`` (an ``AcpProvider``'s does)."""
    try:
        return "end_old_in_background" in inspect.signature(new_conv).parameters
    except (TypeError, ValueError):
        return False


class _WorkflowSessionWorker:
    """A warm ``SessionManager`` session reused across workflow agent steps.

    Implements the :class:`kiro_crew.acp.worker_pool.PoolWorker` protocol. One
    worker == one long-lived session keyed ``wf-pool:{run_id}:{worker_id}``.
    """

    def __init__(
        self,
        sessions: Any,
        *,
        key: str,
        agent: Optional[str],
        model: Optional[str],
        cwd: Optional[str],
        extra_env: Optional[dict[str, str]] = None,
        memory_scope: Any = None,
        context_builder: Any = None,
        effort: Optional[str] = None,
        budget_parent: str = "",
        parent_session_key: str = "",
        app: str = "",
        fabric: Optional[bool] = None,
    ) -> None:
        self._sessions = sessions
        #: The runtime fabric's pool (``build_pooled_agent_fn``): off, main's reset.
        if fabric is None:  # a worker built outside a pool follows the switch
            from kiro_crew.edition_locks import runtime_fabric_on

            fabric = runtime_fabric_on()
        self._fabric = fabric
        # The app a run an app started belongs to (``ExecutionContext.app``): its
        # session runs under that app's governance and its calls are judged under it.
        self._app = app
        # The run's launching chat: its KAS process may host this worker's
        # session (``shared_nodes``).
        self._parent_session_key = parent_session_key
        self._key = key
        #: The run whose slots this worker's turns borrow (``workflow_run_key``).
        self._budget_parent = budget_parent
        self._agent = agent
        self._model = model
        self._cwd = cwd
        self._extra_env = extra_env
        # Fixed for the worker's life: a warm reuse keeps the session's effort,
        # which is why the sub-pool key carries it.
        self._effort_kwargs = step_effort_kwargs({"effort": effort})
        self._memory_scope = memory_scope
        self._context_builder = context_builder
        # Lifecycle only; EssentialDelivery owns successful delivery evidence.
        self._is_new = True
        self._resumed = False
        self._provider: Any = None
        #: Whether this worker holds its agent-budget slot now: from a start or a
        #: turn's claim until the turn ends (:meth:`_idle`).
        self._holds_slot = False
        #: Whether :meth:`prepare_reuse` already swapped in the next step's fresh
        #: conversation, so :meth:`reset` runs only the checks that must see the
        #: moment the next step starts.
        self._prepared = False
        #: When the prepared conversation was made, and under which adopted config.
        self._prepared_at = 0.0
        self._prepared_config: object = None

    async def start(self) -> None:
        """Cold-start THIS worker's session once (the only cold start it pays)."""
        if self._memory_scope is not None:
            if self._fabric:
                await self._memory_scope.prepare(
                    self._context_builder, self._key, step_agent=self._agent or "", cwd=self._cwd
                )
            else:
                await self._memory_scope.prepare(self._context_builder, self._key)
        if self._fabric and self._budget_parent:  # a reset's start borrows from the run
            from kiro_crew.workflow_memory_fabric import relink

            relink(self._key, self._budget_parent)
        # Read before the session is acquired: a start cancelled in an await after
        # the acquisition would leave the session held with no worker to release it.
        delete_delay = await self._configured_delete_delay()
        provider, self._is_new, self._resumed = await acquire_step_session(
            self._sessions,
            self._key,
            parent_session_key=self._parent_session_key,
            agent=self._agent,
            model=self._model,
            cwd=self._cwd,
            extra_env=self._extra_env,
            effort_kwargs=self._effort_kwargs,
            memory_scope=self._memory_scope,
            on_notice=(_STEP_OPTS.get() or {}).get("_on_notice"),
            **shared_nodes.owning_app_kwargs(self._app),
        )
        self._provider = provider
        self._holds_slot = self._fabric  # the fabric's agent budget: main has none
        provider.set_delete_delay(delete_delay)

    async def _configured_delete_delay(self) -> int:
        """``session.kas_delete_delay_secs``, for the conversation the next reset ends.

        Each reuse ends the previous step's conversation (``reset`` below). Where the
        host can keep the record, it waits this long before Crew deletes it, so a
        finished step can still be read. Read again before each reuse rather than
        once at start, so a changed setting applies to the next conversation a
        reuse ends.
        """

        def _configured() -> int:
            try:
                if not self._fabric:
                    return KiroCrewConfig.load().session.kas_delete_delay_secs
                # The watcher's snapshot (``live.adopted``): parsing config.json from
                # disk again for every step was a cost each of 1000 steps paid.
                from kiro_crew.config import live

                return live.adopted().session.kas_delete_delay_secs
            except Exception:
                # An unreadable config ends the conversation as before.
                return 0

        return await asyncio.to_thread(_configured)

    async def send_message(self, prompt: str, timeout: float = 1800.0) -> str:
        if self._provider is None:
            await self.start()
        if not self._fabric:  # main has no agent budget
            return await self._send(prompt, timeout)
        if not self._holds_slot:
            from kiro_crew.workflow_memory_fabric import claim_turn

            await claim_turn(self._sessions, self._key, self._budget_parent)
            self._holds_slot = True
        try:
            return await self._send(prompt, timeout)
        finally:
            self._idle()

    def _idle(self) -> None:
        """Give this worker's slot back between tasks; the next turn claims it again.

        An idle worker kept in the pool is no active work. Held until shutdown, the
        pool's idle workers could hold every slot the run may borrow, so a worker
        of another identity, which the run waits on, queued forever (final review
        D2). The session's one release at shutdown then does nothing
        (:meth:`AgentBudget.give_back`).
        """
        if self._holds_slot:
            from kiro_crew.workflow_memory_fabric import give_back

            self._holds_slot = False
            give_back(self._key)

    async def _send(self, prompt: str, timeout: float) -> str:
        # Publish this turn's session identity so managed MCP tools resolve
        # X-Session-Key — same point in the turn as every other sending surface
        # (after the session exists, before the prompt is built or streamed).
        # A workflow worker's kiro-cli runs with no ambient KIROCREW_SESSION_KEY,
        # so the gateway PID-walk is the ONLY way its MCP calls carry THIS
        # worker's key. Per turn, not once at start: a hard reset respawns the
        # process (new pid). One shared writer lives in messaging.identity; it
        # is fail-safe by contract, so it can never break the turn.
        await publish_turn_identity(self._sessions, self._key)
        if self._is_new:
            # A cold start or a reset's fresh conversation: the first prompt waits
            # (bounded) for the agent spec's MCP servers, as the cold path does.
            await wait_for_declared_mcp(self._provider, UNATTENDED_MCP_WAIT_SECS)
        # Honor the pool's per-task timeout: a wedged turn is terminated here
        # instead of holding a _task_sema permit until the run-level ceiling.
        step_hooks = await open_step_hooks(
            self._provider,
            self._key,
            step_gate_agent(self._sessions, self._key, self._agent),
            prompt,
            is_new=self._is_new,
            app=self._app,
            origin=self._parent_session_key,
        )
        if self._memory_scope is not None:
            prompt = await self._memory_scope.prompt(
                self._context_builder,
                self._key,
                prompt,
                is_new=self._is_new,
                provider=self._provider,
                resumed=self._resumed,
                agent=self._agent,
                cwd=self._cwd,
                # A memory=True step never reaches a warm worker (``agent_fn``),
                # so a warm turn follows agent.subagent_memory.
                include_memory=False,
            )
        # Wall clock for THIS turn only (acp leaves TurnUsage.duration_ms at 0),
        # started right before the turn so session reuse is not charged to it.
        prompt = await step_hooks.with_context(prompt)
        _turn_t0 = time.monotonic()
        stop = StepStopWatch()
        # Per-turn usage row on the warm pool's REAL key (wf-pool:…), through the
        # same shared writer the cold path uses — surface/trigger "workflow".
        async with step_usage_row(
            slot_key=self._key,
            model=self._model or "",
            provider=self._provider,
            agent=self._agent or "",
            turn_t0=_turn_t0,
        ):
            result = await _run_step(
                self._provider,
                prompt,
                step_hooks,
                key=self._key,
                timeout=timeout,
                stop=stop,
                app=self._app,
                agent=step_gate_agent(self._sessions, self._key, self._agent),
            )
        stop.raise_if_interrupted()
        await step_hooks.stop(step_hooks.reply)
        if self._memory_scope is not None:
            await self._memory_scope.validate()
        self._is_new = False
        self._resumed = False
        return result

    async def reset(self) -> None:
        """Cheap clean slate before REUSE — fresh conversation on the warm process.

        Uses ``provider.new_conversation()``, which skips the expensive
        spawn+initialize on a backend served through the shared runtime (kiro, KAS)
        and on claude's own ``AcpClient``. Codex, whose closed session leaves its MCP
        servers running, and any other backend on its own ``AcpClient`` have no such
        reset and raise ``NotImplementedError``. On that, or
        any other failure, fall back to a hard ``SessionManager.reset`` so a
        reused worker can NEVER carry prior-task context into the next task
        (correctness over speed on the fallback path).

        The Kiro account check runs first. The worker holds its session's lease
        from ``start()`` to ``shutdown()``, so it never acquires again and a sweep
        only flags that session. A session the check flagged (``is_retiring``)
        takes the hard reset, whose re-acquire starts one on the current account.

        After :meth:`prepare_reuse` the fresh conversation already exists; the
        checks that answer for the moment this step starts (the account check, the
        sandbox tier, the configured delete delay) still run here, and a session
        either of them flags takes the same hard reset or fresh process as below."""
        if self._prepared:
            self._prepared = False
            if await self._prepared_still_holds():
                if self._memory_scope is not None:
                    await self._memory_scope.prepare(self._context_builder, self._key)
                # Judged at this step's start, before its first prompt, as reset's swap is.
                await self._judge_fresh_conversation()
                return
            if self._provider is None:
                # The sandbox check recycled the session: start a fresh one.
                await self.start()
                return
        if self._memory_scope is not None:
            if self._fabric:
                await self._memory_scope.prepare(
                    self._context_builder, self._key, step_agent=self._agent or "", cwd=self._cwd
                )
            else:
                await self._memory_scope.prepare(self._context_builder, self._key)
        delete_delay = await self._configured_delete_delay()
        # Lifecycle only; EssentialDelivery owns successful delivery evidence.
        self._is_new = True
        self._resumed = False
        await self._sessions.run_identity_check()
        prov = self._provider
        if prov is not None:
            prov.set_delete_delay(delete_delay)
        new_conv = getattr(prov, "new_conversation", None) if prov is not None else None
        if new_conv is not None and not self._sessions.is_retiring(self._key):
            # End the previous conversation's sub-agent runs BEFORE ``new_conv()``: the
            # cheap path keeps the process, and a child that finishes during the swap
            # lands in whichever conversation handle exists when it reports, so ending
            # them afterwards would silently deliver the old task's result into the
            # next one. Outside the try below, so a failure here does not send a
            # healthy warm worker down a hard reset.
            try:
                await self._sessions.end_children_for(self._key)
            except Exception:
                logger.debug(
                    "workflow pool: ending %s's children on reuse failed",
                    self._key,
                    exc_info=True,
                )
            # A worker keeps one claim across tasks, so a stricter agent.sandbox
            # reaches it here, at its task boundary, as a fresh process.
            if await self._sessions.recycle_if_sandbox_tightened(self._key):
                self._provider = None
                await self.start()
                return
            try:
                # The replaced conversation ends in the background where the provider
                # can do that (``AcpProvider.new_conversation``), so the next step does
                # not wait for the engine's ``_kiro/session/delete``.
                if self._fabric and _takes_background_end(new_conv):
                    await prov.new_conversation(end_old_in_background=True)
                else:
                    await prov.new_conversation()
                await self._reapply_effort()
            except NotImplementedError as exc:
                logger.info("workflow pool: %s cold-starts for reuse: %s", self._key, exc)
            except Exception:
                logger.debug(
                    "workflow pool: new_conversation reset failed for %s, "
                    "falling back to hard reset",
                    self._key,
                    exc_info=True,
                )
            else:
                await self._judge_fresh_conversation()
                return
        # Fallback: hard reset (kill+respawn) via the manager, then re-acquire.
        try:
            # This method STARTS A NEW CONVERSATION on a pooled key, so the previous
            # one ends here and its sub-agent runs end with it.
            await self._sessions.reset(self._key, ends_conversation=True)
        except Exception:
            logger.debug("workflow pool: hard reset failed for %s", self._key, exc_info=True)
        self._provider = None
        await self.start()

    async def prepare_reuse(self) -> bool:
        """Swap in the next step's fresh conversation now, while no task waits on it.

        Called by the pool right after a step ends (``WorkerPool(prepare_ahead=)``),
        so the engine's ``session/new`` and the session start run beside other
        steps' turns instead of in front of the next one. The previous
        conversation's sub-agent runs end first, as in :meth:`reset`. Returns False,
        leaving the conversation as it was, when there is no cheap path or it
        failed: :meth:`reset` then takes the full path at the next step.
        """
        prov = self._provider
        new_conv = getattr(prov, "new_conversation", None) if prov is not None else None
        if new_conv is None or self._sessions.is_retiring(self._key):
            return False
        try:
            await self._sessions.end_children_for(self._key)
        except Exception:
            logger.debug(
                "workflow pool: ending %s's children ahead of reuse failed",
                self._key,
                exc_info=True,
            )
        made_under = _config_generation()  # a change while it is made is not in it
        try:
            prov.set_delete_delay(await self._configured_delete_delay())
            if _takes_background_end(new_conv):
                await prov.new_conversation(end_old_in_background=True)
            else:
                await prov.new_conversation()
            await self._reapply_effort()
        except Exception:
            logger.debug(
                "workflow pool: %s's conversation was not prepared ahead",
                self._key,
                exc_info=True,
            )
            return False
        self._is_new = True
        self._resumed = False
        self._prepared = True
        self._prepared_at = time.monotonic()
        self._prepared_config = made_under
        return True

    async def _prepared_still_holds(self) -> bool:
        """The start-of-step checks for a prepared conversation. True: use it as is."""
        if (
            time.monotonic() - self._prepared_at > PREPARED_MAX_AGE_SECS
            or _config_generation() is not self._prepared_config
        ):
            # Made too long ago, or before a config change: the full reset below.
            return False
        await self._sessions.run_identity_check()
        if self._sessions.is_retiring(self._key):
            return False
        if await self._sessions.recycle_if_sandbox_tightened(self._key):
            self._provider = None
            return False
        prov = self._provider
        if prov is None:
            return False
        from kiro_crew.agent_sdk.spec_hooks import hook_projection_stale

        if await hook_projection_stale(prov, self._agent or ""):
            # A PreToolUse hook added since the conversation was made covers what its
            # batch auto-approves: the full reset makes it again with that hook.
            return False
        # The conversation this step's reuse will end waits as long as the setting
        # says now.
        prov.set_delete_delay(await self._configured_delete_delay())
        return True

    async def _judge_fresh_conversation(self) -> None:
        """Judge the warm process's agent and backend before the new conversation's first prompt.

        Against the configuration as it is now, as a cold start is
        (``judge_step_session``): the line once on a configured backend, else the
        step fails with ``WorkflowSpawnRefused`` and the session is closed, so the
        worker is never sent to again.
        """
        try:
            await judge_step_session(
                self._sessions,
                self._key,
                self._provider,
                agent=self._agent,
                cwd=self._cwd,
                origin_key=self._parent_session_key,
                opened=True,
                on_notice=(_STEP_OPTS.get() or {}).get("_on_notice"),
            )
        except BaseException:
            self._provider = None
            raise

    async def _reapply_effort(self) -> None:
        """Push this worker's effort onto the fresh conversation a cheap reset made.

        ``new_conversation`` re-applies the model but, except on claude, not the
        effort, and a harness that takes effort as a per-session config option (KAS,
        Codex) pushes it only at cold start, so without this every reuse after the
        first would run at the backend default. ``change_effort`` answering False means the model takes no
        effort, which a cold start drops the same way; a raise sends the caller down
        the hard reset, which cold-starts with the override, except a level kiro-cli
        refuses, which keeps the conversation as it runs.
        """
        # A level this session does not advertise is skipped, as on a cold start;
        # pushing it would raise and turn every reuse into a respawn for nothing.
        try:
            await apply_step_effort(
                self._provider, self._effort_kwargs.get("reasoning_effort_override")
            )
        except Exception as exc:
            if getattr(exc, "command_refused", False) is not True:
                raise
            # kiro-cli refused the level: a hard reset would only replay it.
            logger.warning("workflow pool: %s keeps its effort: %s", self._key, exc)

    async def shutdown(self) -> None:
        # A pooled worker owns an ephemeral ``wf-pool:`` session that can never
        # resume, so tear it down for real: release the turn semaphore, then
        # ``destroy()`` (kills the provider process + deletes the session_map).
        # ``release(cleanup=True)`` alone would NOT reap it — its file-cleanup
        # branch only fires for ``subagent:`` keys — leaking the warm kiro-cli
        # process across runs.
        try:
            self._sessions.release(self._key)
        except Exception:
            logger.debug("workflow pool: release failed for %s", self._key, exc_info=True)
        try:
            await self._sessions.destroy(self._key)
        except Exception:
            logger.debug("workflow pool: destroy failed for %s", self._key, exc_info=True)
        shared_nodes.forget(self._key)
        self._provider = None

    def is_alive(self) -> bool:
        prov = self._provider
        if prov is None:
            return False
        checker = getattr(prov, "is_process_alive", None) or getattr(prov, "is_alive", None)
        try:
            return bool(checker()) if checker else True
        except Exception as exc:
            logger.debug(
                "workflow pool: is_alive check failed for %s: %s",
                self._key,
                type(exc).__name__,
            )
            return False


def build_pooled_agent_fn(
    sessions: Any,
    *,
    run_id: str,
    default_agent: Optional[str] = None,
    default_model: Optional[str] = None,
    cwd: Optional[str] = None,
    extra_env: Optional[dict[str, str]] = None,
    max_workers: int = 4,
    max_starting: int = 2,
    max_identities: int = 8,
    memory_scope: Any = None,
    context_builder: Any = None,
    session_key: str = "",
    app: str = "",
) -> "tuple[Callable[[str, dict], Any], _AggregatePool]":
    """Return ``(agent_fn, pool)`` where ``agent_fn`` reuses WARM sessions.

    Drop-in replacement for ``agent_exec.build_agent_fn`` for the DEFAULT
    (subagent-semantics) path: each ``ctx.agent()`` call runs on a pooled warm
    session instead of a fresh cold-started one. A ``session=<key>`` (stateful)
    call still gets its own dedicated session via ``get_or_create`` so a chain
    keeps its history — pooling only covers the ephemeral default path.

    The caller owns ``pool`` and MUST ``await pool.shutdown()`` when the run ends
    (e.g. in the runner's finally / on_done) so the warm sessions are released.
    Per-call ``ctx.agent(agent=/model=/cwd=/effort=)`` overrides are honored: each
    distinct ``(agent, model, cwd, effort)`` identity gets its OWN warm sub-pool (so a
    multi-specialist fan-out still gets warm reuse per specialist, and a worker
    built for one identity never serves a call that asked for another). Calls
    with no override share the default sub-pool. A ``backend=`` or ``memory=True``
    call skips the pool and runs on a one-shot session of its own.
    ``pool.shutdown()`` tears down every
    sub-pool.
    """
    from kiro_crew.edition_locks import runtime_fabric_on

    # Read once per run: with the runtime fabric off every pool of it is main's.
    fabric = runtime_fabric_on()
    worker_ids = itertools.count()

    def _make_pool(
        agent: Optional[str],
        model: Optional[str],
        work_dir: Optional[str],
        effort: Optional[str] = None,
    ) -> WorkerPool:
        def _factory() -> _WorkflowSessionWorker:
            wid = next(worker_ids)
            budget_parent = ""
            if runtime_fabric_on():  # a worker runs on a slot the run reserved
                from kiro_crew.workflow_memory_fabric import note_run_child, run_parent

                note_run_child(f"wf-pool:{run_id}:{wid}", run_id)
                budget_parent = run_parent(run_id)
            return _WorkflowSessionWorker(
                sessions,
                key=f"wf-pool:{run_id}:{wid}",
                budget_parent=budget_parent,
                fabric=fabric,
                agent=agent,
                model=model,
                cwd=work_dir,
                extra_env=extra_env,
                memory_scope=memory_scope,
                context_builder=context_builder,
                effort=effort,
                parent_session_key=session_key,
                app=app,
            )

        return WorkerPool(
            _factory,
            max_workers=max(1, max_workers),
            max_starting=max(1, max_starting),
            name=f"wf-pool:{run_id}",
            # A step's fresh conversation is made while other steps run, not in
            # front of the next step: a reset was 1.2-2.1 s of each 4.5-6.7 s step
            # (64 steps at width 16). Half the width again in spare workers
            # covers a reset that takes up to half a turn.
            # Off (the runtime fabric's switch): main's pool, no spare and nothing ahead.
            prepare_ahead=fabric,
            spare=max(1, max_workers // 2) if fabric else 0,
        )

    # Default sub-pool (no per-call override) + a registry of identity-keyed
    # sub-pools created on demand. ``pool`` (the default) is returned to the
    # caller for shutdown; it delegates to every sub-pool via _AggregatePool.
    default_pool = _make_pool(default_agent, default_model, cwd)
    subpools: dict[_PoolKey, WorkerPool] = {}

    def _pool_for(
        agent: Optional[str],
        model: Optional[str],
        work_dir: Optional[str],
        effort: Optional[str],
    ) -> Optional[WorkerPool]:
        # ``agent=None`` on the call means "use the run default" — identical to
        # build_agent_fn's ``opts.get("agent") or default_agent``. Resolve first
        # so a call that explicitly asks for the default reuses the default pool.
        # Effort has no run default: an unset one is ``None`` on both sides.
        key = (agent or default_agent, model or default_model, work_dir or cwd, effort or None)
        if key == (default_agent, default_model, cwd, None):
            return default_pool
        sp = subpools.get(key)
        if sp is not None:
            return sp
        # Aggregate bound: each sub-pool holds up to ``max_workers`` live kiro-cli
        # processes and a run can make up to 1000 calls with distinct identities.
        # Past ``max_identities`` sub-pools a new identity gets NO pool and runs
        # unpooled, so live workers stay at most ``(max_identities + 1) * max_workers``.
        if len(subpools) >= max(1, max_identities):
            return None
        sp = _make_pool(*key)
        subpools[key] = sp
        return sp

    _unpooled = itertools.count()

    async def _run_unpooled(prompt: str, opts: dict, backend_kwargs: dict) -> Any:
        named = step_session_name(opts)
        key = named if named is not None else f"wf-unpooled:{run_id}:{next(_unpooled)}"
        if memory_scope is not None:
            if named is not None:
                key = memory_scope.worker_key(f"named:{named}")
            if runtime_fabric_on():
                from kiro_crew.workflow_memory_fabric import prepare_step

                await prepare_step(
                    memory_scope,
                    context_builder,
                    key,
                    opts,
                    default_agent,
                    backend_kwargs,
                    named,
                    cwd=opts.get("cwd") or cwd,
                )
            else:
                await memory_scope.prepare(context_builder, key)
        if runtime_fabric_on():
            from kiro_crew.workflow_memory_fabric import note_run_child

            note_run_child(key, run_id)
        effort_kwargs = step_effort_kwargs(opts)
        provider, is_new, _resumed = await sessions.get_or_create(
            key,
            agent=opts.get("agent") or default_agent,
            model=opts.get("model") or default_model,
            cwd=opts.get("cwd") or cwd,
            extra_env=extra_env,
            **effort_kwargs,
            **backend_kwargs,
            **shared_nodes.owning_app_kwargs(app),
        )
        # The backend this session really runs on, judged before its first prompt.
        await judge_step_session(
            sessions,
            key,
            provider,
            agent=opts.get("agent") or default_agent,
            cwd=opts.get("cwd") or cwd,
            origin_key=session_key,
            # A named session's conversation outlives the step: only its lease is returned.
            opened=named is None,
            backend_kwargs=backend_kwargs,
            on_notice=opts.get("_on_notice"),
        )
        try:
            if named is not None and not is_new:
                # A live named session keeps the effort it started with; push
                # this step's effort onto it before the turn is sent.
                await apply_step_effort(provider, effort_kwargs.get("reasoning_effort_override"))
            # Same identity publication as the pooled worker (see
            # _WorkflowSessionWorker.send_message): a named ``session=`` chain
            # and the identity-cap overflow session both run on their own
            # kiro-cli process with no ambient session key.
            await publish_turn_identity(sessions, key)
            if is_new:
                await wait_for_declared_mcp(provider, UNATTENDED_MCP_WAIT_SECS)
            step_hooks = await open_step_hooks(
                provider,
                key,
                step_gate_agent(sessions, key, opts.get("agent") or default_agent),
                prompt,
                is_new=is_new,
                app=app,
                origin=session_key,
            )
            if memory_scope is not None:
                prompt = await memory_scope.prompt(
                    context_builder,
                    key,
                    prompt,
                    is_new=is_new,
                    provider=provider,
                    resumed=_resumed,
                    agent=opts.get("agent") or default_agent,
                    cwd=opts.get("cwd") or cwd,
                    include_memory=opts.get("memory") is True,
                )
            prompt = await step_hooks.with_context(prompt)
            # Wall clock for this turn only (acp leaves TurnUsage.duration_ms at 0).
            _turn_t0 = time.monotonic()
            stop = StepStopWatch()
            # Per-turn usage row on this overflow session's REAL key
            # (wf-unpooled:… or the named session= key), through the same shared
            # writer the cold and pooled paths use — surface/trigger "workflow".
            async with step_usage_row(
                slot_key=key,
                model=opts.get("model") or default_model or "",
                provider=provider,
                agent=opts.get("agent") or default_agent or "",
                turn_t0=_turn_t0,
            ):
                result = await _run_step(
                    provider,
                    prompt,
                    step_hooks,
                    key=key,
                    stop=stop,
                    app=app,
                    agent=step_gate_agent(sessions, key, opts.get("agent") or default_agent),
                )
            stop.raise_if_interrupted()
            await step_hooks.stop(step_hooks.reply)
            if memory_scope is not None:
                await memory_scope.validate()
            return result
        finally:
            # Best-effort teardown: a raise from this ``finally`` would REPLACE
            # the step's outcome (hide a good ``result`` or swallow the body's
            # own exception). So a teardown failure is logged and dropped.
            # ``CancelledError`` is a BaseException and is NOT caught, so a
            # cancel still propagates.
            #
            # Log the exception TYPE only (no message, no traceback): session
            # error text can carry restricted conversation content.
            if named is not None:
                # Release the turn lease, not the named conversation.
                try:
                    sessions.release(key, cleanup=False)
                except Exception as exc:
                    _log_unpooled_teardown_failure("release", exc)
            else:
                try:
                    await sessions.destroy(key)
                except Exception as exc:
                    _log_unpooled_teardown_failure("destroy", exc)

    async def agent_fn(prompt: str, opts: dict) -> Any:
        if memory_scope is not None:
            await memory_scope.validate()
        # The same gates the cold path runs, at the single entry: the pooled
        # leg and the unpooled leg both allocate a child session.
        step_effort_kwargs(opts)
        backend_kwargs = step_backend_kwargs(opts)
        # Warm workers run the default harness, and their sessions follow
        # agent.subagent_memory, so a ``memory=True`` step gets a session of its own.
        # A step that names its MCP servers runs on a session of its own: a warm
        # worker carries only what a step naming none carries.
        unpooled = (
            opts.get("session") is not None
            or backend_kwargs
            or opts.get("memory") is True
            or opts.get("mcp_servers") is not None
        )
        # A ``wf-pool:`` worker key is stateless, so the pooled leg always
        # cold-starts and never claims a warm-pool process (session_parts/policy.py);
        # a ``backend=`` step cold-starts too (``bypass_backend_override``). Only
        # the rest of the unpooled leg (``unpooled`` above, or the identity overflow
        # below) can claim one, so only it is vetted as the pool's agent.
        step_cwd = await vet_step_spawn(
            session_key=session_key,
            agent=opts.get("agent") or default_agent,
            cwd=opts.get("cwd"),
            app=app,
            sessions=sessions,
            can_claim_pool=bool(unpooled and not backend_kwargs),
        )
        if step_cwd != opts.get("cwd"):
            # Launch in the RESOLVED directory and key the warm sub-pool on it, so
            # a worker is never built for an unresolved spelling of a path.
            opts = {**opts, "cwd": step_cwd}
        opts_token = _STEP_OPTS.set(opts)
        try:
            if unpooled:
                return await _run_unpooled(prompt, opts, backend_kwargs)
            target = _pool_for(
                opts.get("agent"), opts.get("model"), opts.get("cwd"), opts.get("effort")
            )
            if target is not None:
                return await target.send(prompt)
            # Identity overflow: the step runs unpooled and can claim a warm process.
            await vet_step_spawn(
                session_key=session_key,
                agent=opts.get("agent") or default_agent,
                cwd=None,
                app=app,
                sessions=sessions,
            )
            return await _run_unpooled(prompt, opts, backend_kwargs)
        finally:
            _STEP_OPTS.reset(opts_token)

    pool = _AggregatePool(default_pool, subpools)
    return agent_fn, pool


class _AggregatePool:
    """Owns the default sub-pool + the on-demand identity-keyed sub-pools, and
    shuts them all down together. Returned to the caller as ``pool`` so a single
    ``await pool.shutdown()`` releases every warm session across all identities.
    """

    def __init__(
        self,
        default_pool: WorkerPool,
        subpools: dict[_PoolKey, WorkerPool],
    ) -> None:
        self._default = default_pool
        self._subpools = subpools

    async def shutdown(self) -> None:
        # Snapshot: sub-pools may be added concurrently while a run is still live.
        pools = [self._default, *list(self._subpools.values())]
        for p in pools:
            try:
                await p.shutdown()
            except Exception:
                logger.debug("workflow pool: sub-pool shutdown failed", exc_info=True)


def admitted_agent_fn(
    agent_fn: Callable[[str, dict], Any],
    admission: "RunnerAdmission",
    *,
    run_id: str,
    session_key: str = "",
    source: str = "",
    workspace: Optional[str] = None,
    width: Optional[int] = None,
    run_secs: Optional[float] = None,
) -> Callable[[str, dict], Any]:
    """Wrap ``agent_fn`` so every ``ctx.agent()`` call is a ``workflow_agent`` row.

    *width* gives the run a lane of its own (``RunnerAdmission.with_lane``) that
    admits at most that many of its calls at once, so runs do not queue behind
    each other on the shared lane: four runs of 256 had about two running while
    the rest waited on ``SubagentManager.max_concurrent``. ``None`` keeps the
    shared lane, the adaptive controller's.

    The call is persisted BEFORE it runs (write-before-ack), admitted through
    the shared runner lane (deferred under memory pressure, bounded by the
    effective cap -- the run's own lane when *width* is given, else the adaptive
    controller's shared one -- and claimed under a lease), and settled from its outcome. A dependency error
    the adapters recognise (a 429 with ``Retry-After``, a 5xx, an auth
    failure) parks the row in ``waiting_dependency`` with its slot released
    and re-runs the call when the coordinator wakes it; terminal signals fail
    it. *run_secs* is the run's wall-clock ceiling: a usage limit that resets after
    the run must end fails the call at once, since the wait could only end in the
    run's timeout. The ``WorkerPool`` beneath keeps its own ``max_workers`` bound, so live
    workers never exceed ``min(max_workers, lane.effective)``.
    """
    call_no = itertools.count(1)
    lane = lane_for(session_key, source)
    if width is not None and width > 0:
        admission = admission.with_lane(RunnerLane(width, name=f"wf-lane:{run_id}"))
    run_ends = None if run_secs is None else time.monotonic() + run_secs

    def _resets_after_the_run(signal: DependencySignal) -> bool:
        if run_ends is None or signal.retry_at is None or signal.dependency_scope != LIMIT_SCOPE:
            return False
        return signal.retry_at - time.time() >= run_ends - time.monotonic()

    async def _admitted(prompt: str, opts: dict) -> Any:
        # Measured before the lane slot is taken: a script may pass a non-string
        # prompt, and a raise between ``admit`` and the call would hold the slot.
        prompt_chars = len(str(prompt))
        n = next(call_no)
        row_id = workflow_task_id(run_id, n)
        rec = await admission.accept_async(
            kind=KIND_WORKFLOW_AGENT,
            task_id=row_id,
            session_key=session_key,
            source=source,
            params={
                "run_id": run_id,
                "call": n,
                "agent": opts.get("agent"),
                "session": opts.get("session"),
            },
            workspace=opts.get("cwd") or workspace,
            side_effect_class=SIDE_EFFECT_UNKNOWN,
            provider=opts.get("model"),
        )
        handle = await admission.admit(
            rec.id if rec is not None else row_id,
            kind=KIND_WORKFLOW_AGENT,
            lane=lane,
            session_key=session_key,
        )
        try:
            marked = await handle.running_async({"call": n, "prompt_chars": prompt_chars})
        except asyncio.CancelledError:
            # Synchronous, like the call's own cancel arm below, which is not
            # reached yet: the handle already holds the lane slot and the row's
            # lease, and nothing else would give them back.
            handle.cancel("workflow run cancelled")
            raise
        if not marked:
            # PERSIST BEFORE PUBLISH: ``admit`` committed ``starting`` under this
            # generation one statement ago, so a refused ``starting -> running``
            # is a newer owner or a store outage, never a forbidden edge. The
            # call does not run under it -- a row left ``starting`` reaches no
            # WAITING state, so the dependency park below could not persist, and
            # a fenced row means another incarnation owns this call.
            error = "the durable row did not take the running mark; the call did not run"
            await handle.fail_async(error)
            raise RunnerAdmissionRefused(f"{handle.task_id}: {error}")
        waits = 0
        while True:
            try:
                result = await agent_fn(prompt, opts)
            except asyncio.CancelledError:
                # The SYNCHRONOUS write here and in the ``BaseException`` arm
                # below, deliberately: an ``await`` on an unwinding path can be
                # interrupted before the terminal write is submitted, and a
                # dropped one leaves the row active for the next boot's
                # reconciler to re-dispatch.
                handle.cancel("workflow run cancelled")
                raise
            except (WorkflowSpawnRefused, WorkflowEffortInvalid) as exc:
                # A policy refusal or an invalid effort is TERMINAL and is settled
                # before the dependency adapters see it. The step did not run and
                # cannot run as written, so a wait buys nothing -- and the text
                # carries operator- or script-supplied values (an allowed root, a
                # profile reason, the effort string), which the generic text
                # adapters read for status tokens: a root spelled
                # ``/srv/status 503`` or ``effort="HTTP 503"`` would classify the
                # step as a retryable outage and park it in ``waiting_dependency``.
                await handle.fail_async(f"{type(exc).__name__}: {exc}"[:500])
                raise
            except Exception as exc:
                from kiro_crew.usage_limit_pause import resolve_reset

                try:
                    await resolve_reset(exc)  # a Kiro 402 names no reset: read usage first
                except asyncio.CancelledError:
                    handle.cancel("workflow run cancelled")  # as the arm above
                    raise
                signal = classify_exception(exc)
                waits += 1
                if (
                    signal is None
                    or not signal.retryable
                    or waits > DEPENDENCY_MAX_ATTEMPTS
                    or _resets_after_the_run(signal)
                ):
                    await handle.fail_async(f"{type(exc).__name__}: {exc}"[:500])
                    raise
                if not await admission.yield_dependency(handle, signal):
                    await handle.fail_async(
                        f"dependency {signal.dependency_scope} unavailable: {signal.detail or exc}"
                    )
                    raise
                # No ``running`` mark here: the row already carries one when the
                # wait returns True (see ``task_executor``'s dependency arm).
                continue
            except BaseException as exc:
                handle.fail(f"{type(exc).__name__}: {exc}"[:500])
                raise
            await handle.done_async()
            return result

    def _run_starts() -> None:
        nonlocal run_ends
        run_ends = None if run_secs is None else time.monotonic() + run_secs

    # The runner calls it once the run holds its slot: a wait in line is not run time.
    setattr(_admitted, "run_starts", _run_starts)
    return _admitted
