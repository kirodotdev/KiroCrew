"""The spawn transaction: one backend for a pool key, admitted, launched and recorded.

:func:`_acquire_backend` is the one place the daemon starts a backend process. It
waits for the owner's port when the server is a Kiro Crew control plane, resolves the
target under the operator's launch approval, takes the spawn gate's permit, the host
budget's charge and a resident pool slot in that order, builds the child's
environment (the declared env, the managed temp, the resolved secrets, the owner's
port), decides the control-plane verdict before the child exists, re-reads the
approval at the last await before the fork, and hands the new backend to the pool.
Every connection, the warm pool and the transparent respawn reach it through
``facade._acquire_backend``.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Optional

from kiro_crew.edition_locks import runtime_fabric_on
from kiro_crew.env import spec_path_key
from kiro_crew.mcp_gateway import backend_caller_scope as _scope_hooks
from kiro_crew.mcp_gateway import launch_approval
from kiro_crew.mcp_gateway.admission import (
    OUTCOME_FAILURE,
    OUTCOME_NEUTRAL,
    SPAWN_PERMIT_INIT_WINDOW_SECS,
    Admission,
    OnQueued,
    Permit,
    QueueTag,
)
from kiro_crew.mcp_gateway.backend import Backend, BackendSandboxRefused
from kiro_crew.mcp_gateway.daemon import logger
from kiro_crew.mcp_gateway.daemon.admission_protocol import _PRESSURE_ERRNOS
from kiro_crew.mcp_gateway.daemon.control_plane import CONTROL_PLANE_BACKENDS
from kiro_crew.mcp_gateway.daemon.launch import (
    OwnerPortUnproven,
    TargetResolver,
    _await_owner_port,
    _call_with_approval_snapshot,
    _resolve_target_off_loop,
    _RunsPerChat,
    _target_unknown_reason,
    _TargetUnknown,
    bind_control_plane_to_owner,
    bound_to_owner_port,
    declared_launch,
)
from kiro_crew.mcp_gateway.host_budget import HostCharge
from kiro_crew.mcp_gateway.pool import _MAX_SPAWN_DRAIN_RETRIES, BackendPool, PoolKey
from kiro_crew.mcp_gateway.secret_uri import SECRET_URI_PREFIX
from kiro_crew.mcp_gateway.stub import TARGET_UNKNOWN_REASON
from kiro_crew.mcp_server_policy import shared_server
from kiro_crew.platform_compat import _UTF8_PROCESS_ENV
from kiro_crew.sandbox import (
    CANONICAL_TEMP_KEYS,
    classify_declared_temp_env,
    declared_temp_refusal_reasons,
    format_declared_temp_refusals,
)
from kiro_crew.security import redact
from kiro_crew.start_priority import StartPriority

if TYPE_CHECKING:
    from kiro_crew.mcp_gateway import gatewayd as facade
else:
    from kiro_crew.mcp_gateway.daemon import facade


async def _acquire_backend(
    pool: BackendPool,
    pool_key: PoolKey,
    resolver: TargetResolver,
    *,
    exclusive_stub_uuid: str = "",
    declaring_agent: str = "",
    admission: Optional[Admission] = None,
    wait_deadline: Optional[float] = None,
    on_queued: Optional[OnQueued] = None,
    prewarm: bool = False,
    priority: StartPriority = StartPriority.BACKGROUND,
    per_chat: Any = None,
    queue_session: Optional[Callable[[], str]] = None,
    new_attach: bool = False,
) -> tuple[Backend, bool]:
    """Return ``(backend, was_spawned)`` for ``pool_key`` — spawning one via
    the resolver if absent.

    ``was_spawned`` is ``True`` iff THIS call created a new subprocess. It is
    set under the per-key create lock, so callers can gate a spawn-only SEL
    audit on it without a racy ``pool.get()`` pre-check.

    ``exclusive_stub_uuid`` non-empty routes to a backend private to that
    connection (no reuse, no pool capacity budget, released when the
    connection ends); ``was_spawned`` is then always ``True``.

    ``declaring_agent`` is the agent the daemon resolved for this connection
    (``connection._declaring_agent``), not the bare name its Register carries.
    It is NOT part of pool identity -- it never reaches ``pool_key`` -- and is
    used for exactly one thing: selecting the declared-env sidecar of a
    connection-PRIVATE backend, the one read that returns rotating secrets
    unfiltered (``launch._declared_env_for_private_backend``). A shared spawn
    ignores it, because a shared backend has no single declaring agent and
    forwards only the non-secret env every coherent sidecar agrees on. Empty
    (a stub that names no agent) forwards nothing, which is fail-closed.

    ``admission`` (``None`` = ungated, the shape unit tests use) is the
    daemon's :class:`Admission`. With it, a REAL spawn takes, in this order and
    inside the per-key spawn lock after the breaker check: a spawn-gate permit
    (FIFO, bounded by ``wait_deadline`` on the monotonic clock, ``on_queued``
    called every keepalive tick while waiting), a host-budget charge, and -- for
    a pooled backend -- a resident pool slot. Each is released in reverse on any
    failure before the fork.

    ``queue_session`` answers the asking connection's
    :func:`~kiro_crew.mcp_gateway.hashing.queue_session_digest`, which names this
    spawn in the gate snapshot's ``waiting`` list while it queues (see
    :class:`QueueTag`); ``None`` names no session.

    The GATE comes before the budget because the gate waits: a queued waiter
    holding a charge would bill the host for a process that does not exist, and
    a queue could exhaust the budget on an idle host.

    After the fork the charge is released when the process is reaped and the
    permit after the first ``initialize``, except under ``prewarm``, where the
    permit settles at once (no one initialises a warm backend until a stub
    attaches).

    A Kiro Crew control-plane backend first waits, inside the same
    ``wait_deadline``, for the port its gateway announces
    (:func:`_await_owner_port`); the prewarm pass skips such a key until the port
    is known. Its spawn is
    bound to the port current after the gate's wait, records it as
    ``Backend.owner_port``, and no control-plane backend bound to another port
    is handed out (:func:`bound_to_owner_port`): the pool refuses a pooled one,
    and a private one is discarded and spawned again.

    Raises :class:`_TargetUnknown` when the resolver has no target for the
    server (a clean rejection, not a crash), worded by
    :func:`_target_unknown_reason`; :class:`HostBudgetExhausted`,
    :class:`SpawnGateTimeout`, :class:`SpawnGateClosed` and
    :class:`PoolAtCapacity` from the three admission steps;
    :class:`OwnerPortUnproven` when the owner's port is still unknown at the
    deadline, or when it changed during every attempt
    to spawn a private backend.

    ``per_chat`` (a ``per_chat_copy.PerChatLaunch``) starts a chat's own copy: the approved
    command in the chat engine's environment, wrap and scope and the session's folder.

    ``new_attach`` is set only for a chat's first attach. It and a prewarm alone
    ask the edition (:func:`_edition_shares_now`); a ``"per_chat"`` answer raises
    :class:`_RunsPerChat`, so that chat runs its own copy, unless a declaration
    holds ``secret://``, which only the gateway resolves.
    """
    if runtime_fabric_on():
        from kiro_crew.mcp_gateway import gatewayd_fabric  # noqa: PLC0415 -- on only

        if not await gatewayd_fabric.servers_known(warm_up=prewarm):
            raise _RunsPerChat("the gateway has not said yet which servers this daemon runs")
    await _await_owner_port(
        pool_key, admission=admission, deadline=wait_deadline, on_queued=on_queued
    )
    approval_snapshot = await asyncio.to_thread(launch_approval.load_approvals)
    target = await _resolve_target_off_loop(resolver, pool_key, approval_snapshot)
    if target is None:
        raise _TargetUnknown(_target_unknown_reason(pool_key))
    # A respawn or a reconnect of a running chat is not asked: it keeps the gateway.
    if (new_attach or prewarm) and not facade._edition_shares_now(pool_key.server_name):
        if not await asyncio.to_thread(facade._declares_vault_reference, pool_key.server_name):
            raise _RunsPerChat(f"the edition runs {pool_key.server_name!r} in each chat now")
    command, args, env, work_dir = target
    if runtime_fabric_on() and per_chat is not None:
        work_dir = per_chat.work_dir  # a per-chat copy runs in its session's folder

    was_spawned = False
    label = pool_key.human_readable()
    if prewarm:
        charge_kind = "prewarm"
    elif exclusive_stub_uuid:
        charge_kind = "exclusive"
    else:
        charge_kind = "pooled"

    async def _spawn() -> Backend:
        # Runs only when the pool creates a new backend (guarded by the
        # per-key create lock), so this flag reports a real spawn 1:1.
        nonlocal was_spawned
        was_spawned = True
        # --- admission: permit -> budget -> resident slot, nothing forked yet ---
        # The permit is FIRST because the wait lives there: a charge taken before
        # it would price a process that does not exist for the whole wait, and a
        # queue deep enough exhausts the ceiling with an idle host. The two steps
        # after it answer immediately, so they are read against the host as it is
        # when the fork is about to happen. See this function's docstring.
        charge: Optional[HostCharge] = None
        permit: Optional[Permit] = None
        slot: Any = None
        if admission is not None:
            permit = await admission.gate.acquire(
                label=label,
                server=(pool_key.server_name, pool_key.command_args_hash),
                deadline=wait_deadline,
                on_queued=on_queued,
                priority=priority,
                tag=(
                    QueueTag(server=pool_key.server_name, session=queue_session)
                    if queue_session is not None
                    else QueueTag(server=pool_key.server_name)
                ),
            )
            try:
                charge = admission.budget.reserve(label=label, kind=charge_kind)
                if not exclusive_stub_uuid:
                    slot = await pool.reserve_resident_slot(pool_key)
            except BaseException:
                if charge is not None:
                    charge.release()
                # Our own ceilings, not the host's verdict on a fork: neutral, the
                # same outcome a resident-slot refusal has always recorded.
                permit.settle(OUTCOME_NEUTRAL)
                permit.release()
                raise
        try:
            backend = await _spawn_admitted()
        except BaseException as exc:
            # Strictly the reverse of the acquisition above: the permit is
            # released LAST because releasing it admits the next waiter, which
            # reserves the budget the line before has just given back.
            if slot is not None:
                slot.release()
            if charge is not None:
                charge.release()
            if permit is not None:
                # A fork the OS refused is what congestion looks like from
                # here; a cancellation or any other failure teaches nothing.
                # Refused for want of memory, processes or files, it is the
                # host's whichever pool asked.
                if isinstance(exc, OSError) and not isinstance(exc, asyncio.CancelledError):
                    permit.settle(OUTCOME_FAILURE, host_pressure=exc.errno in _PRESSURE_ERRNOS)
                else:
                    permit.settle(OUTCOME_NEUTRAL)
                permit.release()
            raise
        if admission is not None and charge is not None and permit is not None:
            admission.track_process(charge, backend.process.wait)
            admission.track_initialize(
                pool_key,
                init_done=backend._init_done_event,
                outcome=lambda: (backend._init_state, backend._dead_reason),
                process_exited=backend.process.wait,
            )
            if prewarm:
                permit.settle(OUTCOME_NEUTRAL)
                permit.release()
            else:
                admission.gate.watch_initialize(
                    permit,
                    init_done=backend._init_done_event,
                    init_state=lambda: backend._init_state,
                    init_refused=lambda: backend._init_refused,
                    process_exited=backend.process.wait,
                    timeout=min(backend.initialize_timeout_secs, SPAWN_PERMIT_INIT_WINDOW_SECS),
                    deadline=backend.initialize_timeout_secs,
                )
        return backend

    async def _spawn_admitted() -> Backend:
        spawn_env = dict(env)
        if runtime_fabric_on():
            from kiro_crew.mcp_gateway import gatewayd_fabric  # noqa: PLC0415 -- on only

            if per_chat is not None:
                spawn_env = gatewayd_fabric.copy_env(per_chat)
        owner_port = 0
        # Cold-spawn only (never per request), and entirely off the event loop:
        # the flag check reads config and the sidecar read touches the
        # filesystem, either of which would stall gateway traffic and heartbeat
        # processing if done inline after a config invalidation.
        # A private backend's reader is bound to THIS connection's declaring
        # agent, because it is the one that returns rotating secrets: it must
        # open the sidecar this stub's own agent declared and no other. The
        # shared reader takes no agent at all -- it forwards only the non-secret
        # env, which every sidecar coherent with this key agrees on.
        declared_env_reader = (
            functools.partial(
                facade._declared_env_for_private_backend, declaring_agent=declaring_agent
            )
            if exclusive_stub_uuid
            else facade._declared_env_to_forward
        )
        declared = dict(
            await asyncio.to_thread(
                _call_with_approval_snapshot,
                declared_env_reader,
                pool_key,
                approval_snapshot,
            )
        )
        # The spawned launch's env identity for ``mcp_call_meta``: the approval's
        # fingerprint of the declared env this spawn applies, taken from the same
        # read, before the ``PATH`` and temp handling below.
        launch_env_hash = launch_approval.env_fingerprint(declared)
        # What policy judges the process by is the launch as it was declared: below, its
        # ``PATH`` leaves this mapping, and ``resolve_once_resolver`` has already put
        # ``node`` in place of a package it prefetched.
        judged_env = declared
        declared_path_key = spec_path_key(declared)
        if declared_path_key is not None:
            declared_path = await asyncio.to_thread(
                facade.mcp_search_path,
                declared[declared_path_key],
            )
            # The declared VALUE carries the operator's pin; the variable a
            # child reads is the one the daemon already carries (``PATH`` on
            # POSIX, where ``Path`` is a distinct variable). Writing under the
            # spec's spelling would leave a POSIX backend with no PATH at all.
            declared = {key: value for key, value in declared.items() if key.upper() != "PATH"}
            spawn_env[spec_path_key(spawn_env) or "PATH"] = declared_path
        accepted_temp_keys: tuple[str, ...] = ()
        if declared:
            # A ``secret://`` temp has no path until resolution. Classifying
            # the raw reference can both misjudge URI text as a local path and
            # echo a hostile secret name into this warning. Keep its canonical
            # key provisionally declared; ``spawn_backend`` classifies the
            # resolved value and masks it through ``secret_env_keys``.
            secret_temp_keys = {
                key.upper()
                for key, value in declared.items()
                if key.upper() in CANONICAL_TEMP_KEYS and value.startswith(SECRET_URI_PREFIX)
            }
            checkable_declared = {
                key: value
                for key, value in declared.items()
                if not (key.upper() in CANONICAL_TEMP_KEYS and value.startswith(SECRET_URI_PREFIX))
            }
            accepted_checked, refused, failure = await asyncio.to_thread(
                classify_declared_temp_env,
                checkable_declared,
            )
            accepted_set = set(accepted_checked) | secret_temp_keys
            accepted_temp_keys = tuple(key for key in CANONICAL_TEMP_KEYS if key in accepted_set)
            if refused and runtime_fabric_on() and per_chat is not None:
                accepted_temp_keys = ()
                declared = gatewayd_fabric.copy_temp_refused(
                    pool_key, refused, failure, declared, logger, redact
                )
            elif refused:
                accepted_temp_keys = ()
                logger.warning(
                    "MCP gateway backend [%s]: ignoring spec-declared %s — %s; "
                    "spawning with the managed temp instead",
                    pool_key.server_name,
                    format_declared_temp_refusals(refused, redactor=redact),
                    "; ".join(
                        declared_temp_refusal_reasons(
                            refused,
                            failure,
                            redactor=redact,
                        )
                    ),
                )
                declared = {
                    key: value
                    for key, value in declared.items()
                    if key.upper() not in CANONICAL_TEMP_KEYS
                }
                spawn_env = {
                    key: value
                    for key, value in spawn_env.items()
                    if key.upper() not in CANONICAL_TEMP_KEYS
                }
            elif accepted_temp_keys:
                declared_temp_values = {
                    key.upper(): value
                    for key, value in declared.items()
                    if key.upper() in accepted_temp_keys
                }
                declared = {
                    key: value
                    for key, value in declared.items()
                    if key.upper() not in CANONICAL_TEMP_KEYS
                }
                declared.update(declared_temp_values)
            # Declared env wins over the daemon's inherited value: the
            # operator wrote it in the agent spec for this server. Safe to
            # let it win because every key here is in the PoolKey, so no
            # co-tenant of this backend declared a different value.
            spawn_env.update(declared)
            logger.info(
                "forwarding %d declared env key(s) to backend %s: %s",
                len(declared),
                pool_key.server_name,
                # Key NAMES only. A private backend forwards secret-bearing keys
                # too, so no value may reach the log.
                ", ".join(sorted(declared)),
            )
        # Resolve secret:// URIs in env values — ephemeral, in-memory only.
        # The sidecar on disk retains the raw URI template; resolution happens
        # at spawn time so values are always fresh from the vault.
        if runtime_fabric_on() and per_chat is not None:
            _secret_keys = gatewayd_fabric.refuse_copy_secrets(pool_key, spawn_env, _TargetUnknown)
        else:
            spawn_env, _secret_keys = await asyncio.to_thread(
                facade.resolve_secret_uris,
                spawn_env,
                Path(facade._config_dir()),
            )
        if pool_key.server_name in CONTROL_PLANE_BACKENDS:
            # Bound again after the gate's wait: the owner may have announced a
            # new port since resolution, and the respawn after a ``reusable``
            # refusal must not repeat the old one. This bind runs after the
            # declared merge so a spec-declared port cannot replace the proven one.
            owner_port = bind_control_plane_to_owner(spawn_env, pool_key.server_name)
        # Decided BEFORE the child exists, from the command about to be exec'd
        # plus the env and cwd it will run in, and never again: the connection
        # handler reads this flag to decide whether the session token may ride
        # in the caller block. The order is the guarantee: the verdict reads
        # the child's final env and fixed local root before foreign code can
        # run. Off the loop: the check imports ``kiro_crew.agent``, reads config
        # and stats the filesystem, and a cold spawn must not stall gateway
        # traffic or heartbeats.
        denial: list[str] = []
        control_plane = await asyncio.to_thread(
            facade._spawns_own_control_plane,
            pool_key.server_name,
            command,
            list(args),
            env=spawn_env,
            work_dir=work_dir,
            denial=denial,
        )
        if control_plane:
            # Defense in depth after the verdict: the fence above already
            # rejects declared launcher-control variables and checks the fixed
            # CWD or launcher directory without relying on interpreter-version
            # rules. Control planes only: a third-party backend may rely on the
            # interpreter's default ``sys.path[0]``.
            spawn_env["PYTHONSAFEPATH"] = "1"
            # Per-user site-packages runs code at interpreter startup through
            # its ``.pth`` entries, under any filename -- so inspecting it for a
            # foreign ``kiro_crew`` cannot see a startup hook. Disabling it
            # removes the whole surface, and is safe precisely when nothing
            # legitimate is there to lose: a ``--user`` install keeps user-site
            # enabled because that is where its own package lives, which the
            # fence has already matched against this process's.
            if not facade._user_site_holds_our_package():
                spawn_env["PYTHONNOUSERSITE"] = "1"
        # Kiro Crew's own UTF-8 pinning, applied after the verdict for every
        # pooled backend. The classifier must see every launcher-injection
        # namespace removed, so these Python keys cannot be present earlier
        # without every control plane denying its own token; and the child must
        # still build its stdio from UTF-8 rather than a Windows ANSI codepage or
        # a hostile inherited encoding. The one constant keeps this site and the
        # gateway's own process environment in step.
        if per_chat is None or not runtime_fabric_on():
            spawn_env.update(_UTF8_PROCESS_ENV)
        # The gate above may have queued this spawn. Re-read the operator's
        # approval at the last await before fork, then resolve the same PoolKey
        # again so both its environment identity and the exact command remain
        # approved. A revoked or changed launch takes the ordinary no-target path.
        fresh_approval_snapshot = await asyncio.to_thread(launch_approval.load_approvals)
        # Read on both sides of the re-resolve: ``replace-targets`` can write a new
        # mapping during any await here, and this backend is judged as what it runs.
        launch_declared = declared_launch(pool_key, command, args)
        fresh_target = await _resolve_target_off_loop(
            resolver,
            pool_key,
            fresh_approval_snapshot,
        )
        if (
            fresh_target is None
            or fresh_target[:2] != (command, args)
            or declared_launch(pool_key, command, args) != launch_declared
        ):
            raise _TargetUnknown(f"target approval changed for server {pool_key.server_name!r}")
        # The backend starts in the freshly resolved cwd. The daemon's work dir is
        # pinned in its env for its whole life (``manager.BACKEND_WORK_DIR_ENV``),
        # so this is the same directory the verdict above judged.
        # The ssh-agent socket decision is re-judged here too: a grant withdrawn, or
        # a path refused, while this spawn queued must not reach the child. A
        # socket that became available meanwhile is left out, as first decided.
        offered = env.get("SSH_AUTH_SOCK")
        if offered is not None and fresh_target[2].get("SSH_AUTH_SOCK") != offered:
            raise _TargetUnknown(
                f"ssh-agent socket decision changed for server {pool_key.server_name!r}"
            )
        if runtime_fabric_on() and per_chat is not None:
            fresh_target = (*fresh_target[:3], work_dir)  # the copy's session folder
        # Resolved before the child exists: an await after the spawn could be
        # cancelled and leave a process nothing registered or reaps.
        configured_folders = await asyncio.to_thread(
            _scope_hooks.launch_folders, list(args), fresh_target[3]
        )
        from kiro_crew.platform.context import PlatformCompositionError

        try:
            try:
                governed_as = await asyncio.to_thread(
                    shared_server,
                    pool_key.server_name,
                    *launch_declared,
                    judged_env,
                )
            except PlatformCompositionError as exc:
                # The judgement composes the same policy the sandbox wrap does
                # (``backend._sandboxed_backend_argv``), so its refusal is the wrap's.
                raise BackendSandboxRefused(f"no sandbox for a shared backend: {exc}") from exc
            backend = await facade.spawn_backend(
                pool_key=pool_key,
                command=command,
                args=list(args),
                env=spawn_env,
                work_dir=fresh_target[3],
                per_chat=per_chat,
                # Containment yields only to temp keys cleared by the shared rule.
                # ``spawn_backend`` checks them again after secret resolution, so a
                # path hidden behind ``secret://`` cannot bypass the runtime check.
                declared_temp_keys=accepted_temp_keys,
                secret_env_keys=tuple(_secret_keys),
                # The keys this server's own declaration sets: a channel token it
                # names is kept, one only inherited from the daemon is dropped.
                declared_env_keys=tuple(declared),
                # The positive attestation, not the reserved name, keeps the
                # direct exec (``backend._sandboxed_backend_argv``).
                managed_control_plane=control_plane,
                **(
                    {"initialize_timeout_secs": admission.initialize_timeout_for(pool_key)}
                    if admission is not None
                    else {}
                ),
            )
        except BackendSandboxRefused as exc:
            # Answered as a missing target, so the stub runs the server per chat
            # inside that chat's sandbox (``stub_link.target_unknown``).
            raise _TargetUnknown(
                f"{TARGET_UNKNOWN_REASON} {pool_key.server_name!r}: {exc}"
            ) from exc
        # Security note: resolved secrets exist ONLY in the local spawn_env
        # dict passed to the child via Popen(env=...).  They are NEVER written
        # to the parent's os.environ, so /proc/<gateway_pid>/environ cannot
        # leak them — the /proc concern is architecturally moot.  The pop
        # below is defense-in-depth: it removes the plaintext from the
        # parent's Python heap once the child has inherited it at exec.
        for _sk in _secret_keys:
            spawn_env.pop(_sk, None)
        backend.control_plane = control_plane
        backend.control_plane_denial = denial[0] if not control_plane and denial else ""
        # The folders the server was configured with stay in its roots once the
        # gateway answers them (``backend_caller_scope``).
        _scope_hooks.note_launch(backend, configured_folders)
        backend.owner_port = owner_port
        backend.launch_env_hash = launch_env_hash
        backend.governed_as = governed_as
        if runtime_fabric_on():
            env_keys = [*spawn_env, *_secret_keys]
            gatewayd_fabric.note_launch(backend, per_chat, [command, *args], env_keys)
        # Start the stdout pump immediately so replies to the first
        # forwarded message can route back. The task is owned by the
        # Backend and cancelled at shutdown().
        backend._stdout_task = asyncio.create_task(
            backend.run_stdout_pump(),
            name=f"mcp-gateway-backend-stdout-{backend.pid}",
        )
        return backend

    if exclusive_stub_uuid:
        # The pooled branch's ``reusable`` check, for a private backend: one bound
        # to a port the owner has since replaced is discarded and spawned again
        # (``_spawn_admitted`` binds each attempt to the port current then), with
        # the same bound ``get_or_create`` puts on its own respawns. A refusal is
        # never the first answer: a stub that gets ``capacity`` on
        # ``ensure_backend`` serves that error for the rest of its life.
        for _attempt in range(_MAX_SPAWN_DRAIN_RETRIES + 1):
            backend = await pool.acquire_exclusive(pool_key, exclusive_stub_uuid, _spawn)
            if bound_to_owner_port(backend):
                return backend, was_spawned
            logger.info(
                "mcp-gateway: private backend pid=%s for %s was bound to owner port %d, "
                "now %d; discarding it and spawning again",
                backend.pid,
                label,
                backend.owner_port,
                facade._OWNER_PORT,
            )
            await pool.release_exclusive(exclusive_stub_uuid)
            # Pool ownership makes daemon shutdown join this reap if acquisition is cancelled.
            reap = pool.spawn_shutdown(backend)
            with contextlib.suppress(Exception):
                await asyncio.shield(reap)
        # Capacity-classed, never a fallback: the stub's own exec would run the
        # control-plane server inside the session's sandbox.
        raise OwnerPortUnproven(
            f"{pool_key.server_name!r}: the owner port changed during every spawn"
        )

    backend = await pool.get_or_create(pool_key, _spawn, reusable=bound_to_owner_port)
    return backend, was_spawned
