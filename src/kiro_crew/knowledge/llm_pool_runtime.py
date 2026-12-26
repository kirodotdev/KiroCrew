"""The knowledge pool's own tool-less KAS runtime, for a KAS selection chats do not run.

A pool selection that resolves to KAS runs on the gateway's background
runtime when that runtime runs KAS (:class:`~kiro_crew.knowledge.llm_pool_session.SessionWorker`).
Anywhere else the pool starts one KAS process of its own (:class:`PoolKasRuntime`),
and each chunk is one ``run_bg_oneliner`` there (:class:`RuntimeWorker`), so every
check ``SessionWorker`` makes still applies: the spec verdict, the registered-entry
check, refused and audited tool requests, the memory gate, the closing gate, the
sign-out mapping and the cancellation shield. The process runs the pool's own agent,
``kirocrew-knowledge``, which mounts nothing, so KAS's MCP subsystem is switched off
at spawn. ``llm_pool._create_worker`` builds the worker (:func:`kas_worker`); the
choice of when is ``extraction_backend.own_runtime_runs``.

The pool owns the process: it starts at the first chunk, and once the pool's last
worker shuts down (the idle scale-to-zero, ``LLMPool.shutdown()``, a harness change)
it is killed.
"""

from __future__ import annotations

import asyncio
import logging
import os
from typing import Any

from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS
from kiro_crew.agent_spec_injections import WRITE_BACK_CAUSE
from kiro_crew.knowledge import llm_pool as _pool
from kiro_crew.knowledge.llm_pool_session import SessionWorker, _sessions_closing
from kiro_crew.start_priority import StartPriority

logger = logging.getLogger("kiro_crew.knowledge.llm_pool")


class KnowledgeKasUnstartable(_pool.KnowledgeHarnessUnavailable):
    """LTS, and boot recorded that KAS cannot start here: the batch stops, nothing stored."""

    def __init__(self, refusal: BaseException) -> None:
        # Skip the parent's Kiro CLI text: KAS's own refusal names the cause and the fix.
        RuntimeError.__init__(self, str(refusal))


def _own_spec_verdict() -> bool | None:
    """The knowledge agent's spec as KAS is sent it: True mounts nothing. Blocking; never raises."""
    from kiro_crew.agent_sdk.agent_specs import authored_spec_toolless_verdict

    try:
        return authored_spec_toolless_verdict(_pool.AGENT_NAME, backend=ACP_BACKEND_KAS)
    except Exception:
        logger.warning("RuntimeWorker: knowledge agent spec unreadable", exc_info=True)
        return None


async def _own_spec_toolless() -> bool:
    """Whether the knowledge agent's spec mounts nothing, after at most one repair.

    The repair is the pool's own (``llm_pool._repair_agent_spec``), which rewrites
    that one file. The background turns' repair is not used: it also resets the
    background runtime's ``_bg`` and ``_consolidate`` sessions.
    """
    verdict = await asyncio.to_thread(_own_spec_verdict)
    if verdict is not True:
        await asyncio.to_thread(_pool._repair_agent_spec)
        verdict = await asyncio.to_thread(_own_spec_verdict)
    return verdict is True


def _spawn_tier() -> str:
    """The ``agent.sandbox`` tier a pool worker runs under, as ``AcpWorker`` applies it. Blocking."""
    from kiro_crew.agent_sdk.tool_gate import harness_sandbox_mode

    return harness_sandbox_mode(
        ACP_BACKEND_KAS, _pool._get_sandbox_mode(), _pool._get_harness_sandbox()
    )


def _launch_signs_in_otherwise(runtime: Any) -> bool:
    """Whether a launch now would sign the engine in otherwise than *runtime*'s did. Blocking.

    The spawn's own rule, asked again outside KAS machine mode: Crew's engine signs in
    with ``KIRO_API_KEY`` when ``api_key_sign_in_applies``, else with the stored sign-in,
    and its launch recorded which as ``_kas_host_auth``. A process handed the key also
    signs in otherwise when a launch now hands another key, read as the launch reads
    it, than the one its harness recorded (``spawn_api_key_identity``).
    """
    from kiro_crew.agent_sdk.engine_sign_in import api_key_identity
    from kiro_crew.auth.bridge import api_key_sign_in_applies
    from kiro_crew.config.loader import CRED_KIRO_API_KEY, inject_kiro_cli_api_key

    if getattr(runtime, "_kas_machine_auth", None) is not None:
        return False
    if getattr(runtime, "_kas_engine_bundle", None) is not True:
        return False
    if runtime._kas_host_auth is api_key_sign_in_applies(dict(os.environ), warn=False):
        return True
    # Empty unless its launch recorded the key it handed; empty proves nothing.
    handed = getattr(getattr(runtime, "_harness_resolved", None), "spawn_api_key_identity", "")
    if not handed:
        return False
    key = inject_kiro_cli_api_key(dict(os.environ)).get(CRED_KIRO_API_KEY) or ""
    return handed != api_key_identity(key)


class PoolKasRuntime:
    """One tool-less KAS process the extraction pool owns, shared by its workers.

    Duck-types the two things ``run_bg_oneliner`` and :class:`SessionWorker` read of
    a session manager: :meth:`get_bg_session` and ``admission_closed``. Each session
    is fresh and destroyed after its call. Before one is created, a process that
    exited, whose ``agent.sandbox`` tier was tightened since it spawned
    (``sandbox_tier_tightened``), whose spawn stamp names another Kiro account
    than the live one (``identity_stamp_mismatch``), that a launch now would sign in
    otherwise (a sign-in priority switch, the stored sign-in removed or added beside
    the key, or, on a process handed the key, another key than its harness recorded),
    or that its runtime reports due for a recycle
    (``_is_stale``: age, handles or tree RSS) is retired: killed once no session runs
    or is being opened on it, and a new one is spawned.
    """

    def __init__(self) -> None:
        # The gateway's session manager: its closing gate and its identity reader.
        self.manager: Any = None
        self._runtime: Any = None
        # Retired processes a session still ran on; killed once drained.
        self._retired: list[Any] = []
        # Sessions being opened, per process: the process's own count starts only
        # inside ``create_session``, which runs outside the lock.
        self._claims: dict[int, int] = {}
        self._lock = asyncio.Lock()
        self._workers = 0

    @property
    def admission_closed(self) -> bool:
        """The gateway's own closing gate (``close_all`` or an update)."""
        return _sessions_closing(self.manager)

    def attach(self) -> None:
        self._workers += 1

    async def detach(self) -> None:
        """One worker shut down; the last one kills every process this runtime started."""
        self._workers = max(0, self._workers - 1)
        async with self._lock:
            if self._workers:
                # A replacement worker attached meanwhile and may be using it.
                return
            runtimes = [*self._retired, *([self._runtime] if self._runtime is not None else [])]
            self._runtime = None
            self._retired = []
        for runtime in runtimes:
            await _kill(runtime, "the knowledge pool stopped")

    async def get_bg_session(self, start_priority: StartPriority = StartPriority.BACKGROUND) -> Any:
        """A fresh session on this runtime's process, spawning it first when needed."""
        async with self._lock:
            await self._retire_stale()
            if self._runtime is None:
                self._runtime = await self._spawn(start_priority)
            runtime = self._runtime
            self._claims[id(runtime)] = self._claims.get(id(runtime), 0) + 1
        try:
            return await runtime.create_session(
                agent=_pool.AGENT_NAME, start_priority=start_priority, bg_runtime_start=True
            )
        finally:
            left = self._claims.pop(id(runtime), 1) - 1
            if left:
                self._claims[id(runtime)] = left

    async def _live_identity(self) -> str:
        reader = getattr(self.manager, "spawn_identity_reader", None)
        if reader is None:
            return ""
        try:
            return str(await reader() or "")
        except Exception:
            logger.debug("PoolKasRuntime: identity read failed", exc_info=True)
            return ""

    async def _stale_reason(self, runtime: Any) -> str:
        from kiro_crew.kiro_prerequisite import identity_stamp_mismatch
        from kiro_crew.session_allocation_parts.companions import sandbox_tier_tightened

        if not runtime.is_alive():
            return "its process exited"
        if sandbox_tier_tightened(runtime.sandbox_mode, await asyncio.to_thread(_spawn_tier)):
            return "agent.sandbox is stricter than its spawn tier"
        stamp = getattr(runtime, "spawn_identity", "")
        if identity_stamp_mismatch(stamp, await self._live_identity()):
            return "it was started under another Kiro account"
        try:
            moved = await asyncio.to_thread(_launch_signs_in_otherwise, runtime)
        except Exception:
            logger.debug("PoolKasRuntime: sign-in plan unreadable", exc_info=True)
            moved = False
        if moved:
            return "a launch now would sign it in otherwise"
        # The background runtime's age, handle and RSS bound: a pool kept busy by a
        # long sync, or never scaled to zero, has no idle window to end it.
        try:
            recycle = await runtime._is_stale()
        except Exception:
            logger.debug("PoolKasRuntime: staleness probe failed", exc_info=True)
            return ""
        return f"it is due for a recycle ({recycle})" if recycle else ""

    async def _retire_stale(self) -> None:
        runtime = self._runtime
        if runtime is not None:
            reason = await self._stale_reason(runtime)
            if reason:
                logger.info("PoolKasRuntime: retiring the knowledge pool's KAS process: %s", reason)
                self._runtime = None
                self._retired.append(runtime)
        await self.reap_retired()

    async def reap_retired(self) -> None:
        """Kill each retired process no session runs or is being opened on, or that exited.

        Runs before each session and when each call ends. Needs no lock: the
        drained test and the removal share no await, so two reaps, or a reap and
        ``detach``, never take the same process.
        """
        kept: list[Any] = []
        drained: list[Any] = []
        for retired in self._retired:
            idle = not self._claims.get(id(retired)) and (
                not retired.has_active_or_initializing_sessions()
            )
            (drained if idle or not retired.is_alive() else kept).append(retired)
        self._retired = kept
        for retired in drained:
            await _kill(retired, "retired knowledge pool runtime drained")

    async def _spawn(self, start_priority: StartPriority) -> Any:
        """Start the process, through the gates every KAS spawn passes."""
        from kiro_crew.agent_sdk.drivers.acp import new_runtime
        from kiro_crew.kiro_prerequisite import pre_spawn_identity, stamp_spawn_identity
        from kiro_crew.lts_boot import refuse_unstartable_kas
        from kiro_crew.session_background import BACKGROUND_RSS_FALLBACK_MB

        try:
            refuse_unstartable_kas()
        except Exception as exc:
            raise KnowledgeKasUnstartable(exc) from exc
        runtime = new_runtime(
            agent=_pool.AGENT_NAME,
            sandbox_mode=await asyncio.to_thread(_spawn_tier),
            acp_backend=ACP_BACKEND_KAS,
            expect_mcp_reports=False,
            # The background runtime's tree ceiling; the runtime's own default is
            # under a fresh KAS tree.
            max_rss_mb=float(BACKGROUND_RSS_FALLBACK_MB),
            # The pick takes the place of agent.acp_backend, as a Bot's pin does.
            harness_pin=ACP_BACKEND_KAS,
        )
        reader = getattr(self.manager, "spawn_identity_reader", None)
        pre_spawn = await pre_spawn_identity(reader)
        try:
            await runtime.spawn(start_priority=start_priority)
            await stamp_spawn_identity(reader, runtime, pre_spawn=pre_spawn)
        except BaseException:
            # Failed or cancelled (the pool's shutdown) before it was kept: no process stays.
            await _kill(runtime, "the knowledge pool's KAS spawn did not finish")
            raise
        return runtime


async def _kill(runtime: Any, reason: str) -> None:
    try:
        await runtime.kill(expected=True, reason=reason)
    except Exception:
        logger.debug("PoolKasRuntime: kill failed (%s)", reason, exc_info=True)


class RuntimeWorker(SessionWorker):
    """Runs each chunk on the pool's own KAS process (:class:`PoolKasRuntime`).

    A :class:`SessionWorker` whose session source is that process, so each call is
    the same ``run_bg_oneliner`` with the same refusals and mappings. Its own agent
    is ``kirocrew-knowledge``: before each call that spec, as KAS is sent it, must
    mount nothing, after at most one repair of that file alone. KAS sends the spec's
    prompt, so the message is the extraction prompt alone.
    """

    def __init__(
        self,
        runtime: PoolKasRuntime,
        *,
        effort: str | None = None,
        backend_key: str | None = None,
    ) -> None:
        super().__init__(runtime, backend=ACP_BACKEND_KAS, effort=effort, backend_key=backend_key)
        self._runtime = runtime
        self._attached = False

    async def start(self) -> None:
        await super().start()
        if not self._attached:
            self._attached = True
            self._runtime.attach()

    async def _check(self) -> None:
        if self._runtime.admission_closed:
            raise _pool.LLMPoolClosed()
        if not await _own_spec_toolless():
            unconfirmed = _pool.KnowledgeSpecUnconfirmed
            raise unconfirmed(
                f"{unconfirmed.code}: knowledge agent {_pool.AGENT_NAME!r} could not be "
                "confirmed to mount nothing on KAS after Kiro Crew's repair; refusing to "
                f"send document text to it. {WRITE_BACK_CAUSE}. The knowledge pool tries "
                f"again after {int(_pool.SPEC_REFUSAL_COOLDOWN_SECS)} seconds"
            )

    def _message(self, prompt: str) -> str:
        return prompt

    async def _call(self, prompt: str, *, model: str | None, timeout: float) -> str:
        try:
            return await super()._call(prompt, model=model, timeout=timeout)
        finally:
            # Inside the shielded task, so a call its caller abandoned reaps too.
            await self._runtime.reap_retired()

    async def shutdown(self) -> None:
        await super().shutdown()
        if self._attached:
            self._attached = False
            await self._runtime.detach()

    def is_alive(self) -> bool:
        return not self._closed and not self._refused


def kas_worker(pool: Any, sessions: Any, backend: str) -> _pool.Worker:
    """The worker for a backend the pool cannot spawn a client for (KAS).

    The background runtime when it runs *backend*; otherwise the pool's own
    process, which ``_get_acp_backend`` answers KAS for in the gateway whatever
    selected it (``extraction_backend.own_runtime_runs``).
    """
    if _pool._session_path_serves(backend, sessions):
        return SessionWorker(
            sessions, backend=backend, effort=pool._effort, backend_key=pool._backend_key
        )
    if pool._kas_runtime is None:
        pool._kas_runtime = PoolKasRuntime()
    pool._kas_runtime.manager = sessions
    return RuntimeWorker(pool._kas_runtime, effort=pool._effort, backend_key=pool._backend_key)
