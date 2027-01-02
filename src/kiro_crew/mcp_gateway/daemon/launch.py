"""What the daemon launches for a PoolKey: the command, the env, and the approval.

Target resolution reads the ``KIROCREW_MCP_TARGET_<SERVER>`` map baked into the
daemon's environment and spawns only a launch the operator approved
(:mod:`~kiro_crew.mcp_gateway.launch_approval`). The declared-env projection reads
the rewriter's ``0600`` sidecar and forwards only what is coherent with the PoolKey
and approved. One acquisition reads ONE approval snapshot, carried into each
worker thread by :data:`_LAUNCH_APPROVAL_SNAPSHOT`. On an owned daemon, a Kiro
Crew control-plane backend waits for the port its gateway announces
(:func:`_await_owner_port`), is bound to it (:func:`bind_control_plane_to_owner`),
and is not reused once the port changes (:func:`bound_to_owner_port`). An unowned
daemon, or an owned one that cannot read the announcing sender's pid, binds it
from the daemon's environment instead.
"""

from __future__ import annotations

import asyncio
import json
import os
import shlex
import threading
import time
from contextvars import ContextVar
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Collection, Optional, Sequence, TypeGuard

from kiro_crew import ssh_auth_sock_consent
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.edition_locks import runtime_fabric_on
from kiro_crew.env import _SPEC_ENV_DENIED_PREFIXES
from kiro_crew.mcp_gateway import agent_socket
from kiro_crew.mcp_gateway import backend as _backend
from kiro_crew.mcp_gateway import launch_approval, owned_targets
from kiro_crew.mcp_gateway.admission import (
    QUEUED_KEEPALIVE_SECS,
    Admission,
    OnQueued,
    QueuePosition,
)
from kiro_crew.mcp_gateway.claim import STUB_SESSION_TOKEN_ENV
from kiro_crew.mcp_gateway.daemon import logger
from kiro_crew.mcp_gateway.daemon.control_plane import CONTROL_PLANE_BACKENDS
from kiro_crew.mcp_gateway.hashing import (
    hash_command,
    hash_effective_env,
    hash_launch_env,
    non_secret_env,
)
from kiro_crew.mcp_gateway.manager import (
    BACKEND_WORK_DIR_ENV,
    _scrub_sensitive_env,
    is_credential_env_key,
)
from kiro_crew.mcp_gateway.pool import PoolKey
from kiro_crew.mcp_gateway.rewriter import env_sidecar_dir, env_sidecar_name, resolve_overlay_dir
from kiro_crew.sandbox import without_python_env

if TYPE_CHECKING:
    from kiro_crew.mcp_gateway import gatewayd as facade
    from kiro_crew.mcp_gateway.backend import Backend
else:
    from kiro_crew.mcp_gateway.daemon import facade


# --- Type aliases -----------------------------------------------------------

#: A ``target_resolver`` takes a :class:`PoolKey` and returns the
#: ``(command, args, env, work_dir)`` tuple that spawns the backend, or
#: ``None`` if the server is unknown. The default resolver looks up
#: ``KIROCREW_MCP_TARGET_<SERVER>`` env vars (accepts legacy ``MC_MCP_TARGET_<SERVER>``
#: for backward compatibility; matches the Rust PoC and existing
#: rewriter wiring); tests inject their own resolver to avoid env-coupling.
TargetResolver = Callable[
    [PoolKey],
    Optional[tuple[str, list[str], dict[str, str], str]],
]

# One acquisition's immutable approval snapshot is propagated into each worker
# thread that resolves its command and declared env. Direct synchronous callers
# see ``None`` and retain the public helper's load-on-call behavior.
_LAUNCH_APPROVAL_SNAPSHOT: ContextVar[Optional[launch_approval.LaunchApprovals]] = ContextVar(
    "mcp_gateway_launch_approval_snapshot", default=None
)


class _TargetUnknown(RuntimeError):
    """Resolver returned no mapping — treated as a clean Register rejection
    rather than an internal error."""


class _RunsPerChat(_TargetUnknown):
    """The edition runs the server in each chat now (``mcp_share_now``): a fall-back
    like a missing target, but the target is there."""


def _declared_non_secret_env(pool_key: PoolKey) -> dict[str, str]:
    """Return the FORWARDABLE declared env for a SHARED ``pool_key``, or ``{}``.

    Reads the ``0600`` sidecar the rewriter wrote for this ``(agent, server)``
    and applies two independent filters:

    1. :func:`hashing.non_secret_env` — drops rotating-secret keys. Those are
       excluded from ``effective_env_hash``, so co-tenants of one backend can
       disagree on their values and no single value is correct to apply.
    2. :func:`manager.is_credential_env_key` — drops every key the daemon's own
       credential scrub removes (``AWS_ACCESS``, ``SSH_AUTH_SOCK``,
       ``GNUPGHOME``, ``GIT_ASKPASS``). This list is broader than (1), so
       forwarding never re-introduces a credential that ``_scrub_sensitive_env``
       deliberately stripped.

    What survives is operator-declared, non-secret, and part of the PoolKey —
    every session sharing this backend agrees on it by construction.

    A name in ``mcp_gateway.pool_identity_env`` survives (1) BECAUSE it is part
    of the PoolKey: :func:`rewriter.pool_identity_env_keys` is the authoritative
    read, the same one the coherence gate in :func:`_declared_env_pairs` uses, so
    the sentence above stays true rather than being weakened. It cannot bypass
    (2) — that helper drops credential-scrub names before returning them.

    BLOCKING: reads a file. Callers must run it off the event loop.
    """
    identity_keys = facade.pool_identity_env_keys()
    # SHARED backend, so no declaring agent is asked for and none is needed. A
    # shared backend has no single declaring agent by construction, and every
    # sidecar coherent with this key agrees on the keys this function returns:
    # the two filters below keep only ``non_secret_env``, which is exactly the
    # set ``effective_env_hash`` is computed over, so two coherent sidecars that
    # differ at all differ only in keys dropped here. Taking any one of them is
    # therefore not a choice with consequences -- which is why this path may
    # scan, while :func:`_declared_env_for_private_backend` may not.
    coherent = _coherent_env_sidecars(pool_key, identity_keys)
    pairs = coherent[0] if coherent else {}
    if not _declared_env_launch_approved(pool_key, pairs):
        return {}
    return {
        k: v
        for k, v in non_secret_env(pairs, identity_keys=identity_keys).items()
        if not is_credential_env_key(k)
    }


def _env_sidecar_dir_for_config() -> Path:
    """The declared-env sidecar directory this daemon reads.

    Falls back to the default overlay dir when config is unreadable, so an
    unparseable config degrades to the standard location rather than raising
    into a spawn.
    """
    try:
        overlay_dir = resolve_overlay_dir(KiroCrewConfig.load().mcp_gateway.overlay_dir)
    except Exception:
        logger.debug("declared-env: config unreadable; using default overlay dir", exc_info=True)
        overlay_dir = resolve_overlay_dir()
    return env_sidecar_dir(overlay_dir)


def _load_env_sidecar(path: Path) -> Optional[dict[str, str]]:
    """Parse one sidecar file into str/str pairs, or ``None``.

    The coercion mirrors the stub's ``_parse_env_json`` (str keys and values,
    empty keys dropped) so a sidecar the stub hashed always reproduces that hash
    here.
    """
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError:
        # No sidecar: the server declared no env. Not an error.
        return None
    except UnicodeDecodeError:
        # Caught HERE and not at the ``json.loads`` below, which is too late:
        # ``read_text`` decodes, so a file holding a non-UTF-8 byte raises
        # before any JSON parsing happens. That matters because
        # ``_coherent_env_sidecars`` SCANS the directory -- one undecodable
        # ``*.json`` in it would otherwise escape as an uncaught exception
        # through every scanning caller, taking down the spawn of servers that
        # have nothing to do with that file. Skipping the candidate degrades to
        # "declares no env", which is what an absent sidecar already does.
        logger.warning("declared-env: sidecar %s is not valid UTF-8; ignoring", path)
        return None
    try:
        decoded = json.loads(raw)
    except json.JSONDecodeError:
        logger.warning("declared-env: sidecar %s is not valid JSON; ignoring", path)
        return None
    if not isinstance(decoded, dict):
        logger.warning("declared-env: sidecar %s is not a JSON object; ignoring", path)
        return None
    return {str(k): str(v) for k, v in decoded.items() if k}


def _read_declared_env_sidecar(
    pool_key: PoolKey, *, declaring_agent: str
) -> Optional[dict[str, str]]:
    """Return the sidecar ``declaring_agent`` declared for this server, or ``None``.

    EXACT, by name: ``declaring_agent`` is the agent the daemon resolved for the
    one stub this read is for (``connection._declaring_agent``: one the owning
    gateway bound to that stub's session token, never the bare name its
    Register frame carries), and :func:`rewriter.env_sidecar_name` is injective
    over ``(agent, server)``, so this can only ever open that stub's own
    declaration. That is the whole point -- the returned pairs are UNFILTERED,
    rotating secrets included, so opening another agent's file here would hand
    one agent's credentials to another agent's backend. The PoolKey cannot
    substitute for the agent: ``effective_env_hash`` excludes every
    ``AWS_SECRET``/``AWS_SESSION``/``OAUTH`` key, so two agents declaring one
    server with different credentials are indistinguishable by key alone.

    ``declaring_agent`` empty (a stub predating the field, one with no agent
    behind it, or one the gateway did not bind to that agent) yields a name the
    rewriter never writes, hence ``None`` and no forwarding -- fail-closed.

    ``None`` means no readable JSON object exists. The values are ungated;
    :func:`_declared_env_pairs` applies the coherence and approval gates.

    BLOCKING: reads a file. Callers must run it off the event loop.
    """
    return _load_env_sidecar(
        _env_sidecar_dir_for_config() / env_sidecar_name(declaring_agent, pool_key.server_name)
    )


def _coherent_env_sidecars(
    pool_key: PoolKey, identity_keys: Collection[str]
) -> list[dict[str, str]]:
    """Every sidecar whose contents hash to ``pool_key.effective_env_hash``.

    Returns the VERIFIED CONTENTS, never the paths. The bytes a caller acts on
    must be the bytes this function hashed: handing back a path and letting the
    caller re-open it reintroduces the very window the coherence check exists to
    close, because the rewriter can replace the file between the two reads and
    the second read carries no hash at all. One read, one hash, one answer.

    More than one entry is legitimate and ordinary: two agents declaring one
    server with the same non-secret env hash equal however their credentials
    differ, and each has its own file. Ordered by file name, so the answer is
    deterministic across passes.

    For readers that have NO declaring agent and need none -- see
    :func:`_declared_non_secret_env` for why "any coherent one" is a complete
    answer there rather than a guess.

    Scans rather than computing a name because the name is keyed by the agent
    that declared the file, and these callers (a shared backend's cold spawn, a
    prewarm replayed from a recorded payload, an idle-reap respawn) have no one
    agent to name. The coherence test is the same one
    :func:`_declared_env_pairs` applies, so an entry this returns is one that
    function would also have accepted.

    BLOCKING: lists a directory and reads files. Keep it off the event loop.
    """
    if runtime_fabric_on():  # one grant asks about all its servers: each file is read once
        from kiro_crew.mcp_gateway import gatewayd_fabric  # noqa: PLC0415 -- on only

        if (read := gatewayd_fabric.SIDECARS_READ.get()) is not None:
            return list(read.get(pool_key.effective_env_hash, ()))
    try:
        candidates = sorted(_env_sidecar_dir_for_config().glob("*.json"))
    except OSError:
        return []
    out: list[dict[str, str]] = []
    for path in candidates:
        pairs = _load_env_sidecar(path)
        if pairs is None:
            continue
        if hash_effective_env(pairs, identity_keys=identity_keys) == pool_key.effective_env_hash:
            out.append(pairs)
    return out


def _declared_env_launch_approved(pool_key: PoolKey, pairs: dict[str, str]) -> bool:
    """Whether ``pairs`` is the env of an operator-approved launch of this server.

    Empty ``pairs`` is approved vacuously: there is nothing to forward, so there
    is nothing for an approval to authorise.
    """
    if not pairs:
        return True
    if _launch_approved_from_snapshot(
        pool_key.server_name,
        pool_key.command_args_hash,
        launch_approval.env_fingerprint(pairs),
    ):
        return True
    logger.warning(
        "declared-env: sidecar for %r does not match an approved launch; "
        "skipping forwarding for this backend",
        pool_key.server_name,
    )
    return False


def _declared_env_pairs(
    pool_key: PoolKey, identity_keys: Collection[str], *, declaring_agent: str
) -> dict[str, str]:
    """Return the declared env sidecar's contents for ``pool_key``, or ``{}``.

    Unfiltered, but coherence-gated: a sidecar whose contents do not hash to
    ``pool_key.effective_env_hash`` yields ``{}``. Callers apply whatever
    co-tenancy filtering their acquisition path requires.

    ``declaring_agent`` is REQUIRED and has no default, because what this
    function returns is unfiltered: every caller must state WHOSE declaration it
    is asking for rather than inherit a guess. See
    :func:`_read_declared_env_sidecar` for why no PoolKey field can stand in for
    it. A caller that genuinely has no declaring agent must not use this
    function -- it wants :func:`_declared_non_secret_env`, whose answer does not
    depend on which coherent sidecar it reads.

    ``identity_keys`` is REQUIRED rather than read here, so the caller's ONE
    snapshot of ``pool_identity_env_keys()`` governs both the hash recomputed
    below and whatever filtering the caller then applies. Reading it here as well
    would make those two decisions two different observations of a file an
    operator can edit at any moment: the gate could accept a sidecar under one
    set while the caller filtered under another, and the wider of the two would
    decide what reaches the backend. Passing it in makes that mismatch
    unrepresentable instead of merely unlikely.

    BLOCKING: reads a file. Callers must run it off the event loop.
    """
    pairs = _read_declared_env_sidecar(pool_key, declaring_agent=declaring_agent)
    if pairs is None:
        return {}
    # COHERENCE GATE — the invariant that makes forwarding safe must be
    # ENFORCED, not assumed. The stub hashed the sidecar as it read it at ITS
    # start; this read happens later, at cold spawn. An operator editing
    # ``mcpServers.<name>.env`` makes ``rewrite_agents`` rewrite the sidecar
    # while already-running stubs keep their old PoolKey (an adopted daemon can
    # hold such a stub across a gateway restart). A crash/idle-reap respawn
    # would then apply the NEW values to a backend keyed by the OLD hash — so
    # co-tenants would run under configuration they never declared, exactly what
    # the PoolKey partition exists to prevent.
    #
    # Recomputing the hash here and requiring equality closes that window. The
    # construction mirrors the stub's ``_parse_env_json`` (str-coerced keys and
    # values, empty keys dropped) so a coherent sidecar always matches.
    #
    # ``identity_keys`` comes from the OPERATOR's config, never from the Register
    # frame, and is the CALLER's single snapshot -- see this function's docstring
    # for why it is a parameter rather than a second read. The stub was handed the
    # same set on its argv only so it could compute this hash; a stub that claims a
    # different set produces a hash this line does not reproduce, so the mismatch
    # branch runs and nothing is forwarded. That is what keeps "which secrets may
    # reach a shared backend" an operator decision while leaving the stub the
    # untrusted client it is documented to be — and it needs no new check, because
    # the gate that already guards a spec edited mid-session guards a lying stub
    # identically.
    if hash_effective_env(pairs, identity_keys=identity_keys) != (pool_key.effective_env_hash):
        logger.warning(
            "declared-env: sidecar for %r no longer matches the PoolKey it was "
            "hashed under (the spec was edited after this session started); "
            "skipping forwarding for this backend",
            pool_key.server_name,
        )
        return {}
    # APPROVAL GATE. The coherence gate above compares the sidecar with a hash
    # the STUB reported, and both are agent-writable, so together they prove
    # only that two agent-controlled inputs agree. The env forwarded here runs
    # outside the sandbox, so it must be one the gateway derived from an
    # operator-approved launch (``launch_approval``). Fails closed.
    if not _declared_env_launch_approved(pool_key, pairs):
        return {}
    return pairs


def _declared_env_for_private_backend(
    pool_key: PoolKey, *, declaring_agent: str = ""
) -> dict[str, str]:
    """Return the declared env for a CONNECTION-PRIVATE backend, or ``{}``.

    A private backend has exactly one stub, so both filters that
    :func:`_declared_non_secret_env` applies are inapplicable by construction:
    there is no co-tenant that could disagree on a rotating secret's value, and
    the credential scrub exists to stop one session's credentials reaching
    another session's backend. Here the declaring session and the only consuming
    session are the same one.

    Nor is this gated on ``forward_declared_env``: post-flip that switch is an
    escape hatch for disabling forwarding fleet-wide, not a gate on accepting a
    co-tenancy hazard — the hazard it once gated is closed by construction for
    pooled backends (only keys inside ``effective_env_hash`` are forwarded, and
    the coherence gate re-checks the sidecar against that hash at spawn). Note
    the per-server opt-out is membership in ``mcp_gateway.stub_servers``, which is
    the only stub trigger; this flag is the coarser fleet-wide spelling.
    Withholding the env here would instead be a regression — the same server
    spawned without a gateway gets its declared env from the agent runtime, so a
    private backend that silently dropped it would break servers that work today.

    The coherence gate still applies: a sidecar edited after this session
    started yields ``{}`` rather than values the running stub never hashed.

    ``declaring_agent`` is the agent the daemon resolved for the ONE stub this
    backend belongs to (``connection._declaring_agent``), and it is what selects
    the sidecar -- this is the
    only reader that returns rotating secrets, so it is also the only one that
    must not scan. Reading a sidecar by anything the PoolKey carries would let
    another agent's credentials reach this backend, because
    ``effective_env_hash`` excludes exactly the keys that would differ. Default
    ``""`` finds no sidecar and so forwards nothing, which is the outcome for a
    stub that names no agent and is fail-closed.

    BLOCKING: never call this on the event loop.
    """
    return _declared_env_pairs(
        pool_key, facade.pool_identity_env_keys(), declaring_agent=declaring_agent
    )


def _declared_env_to_forward(pool_key: PoolKey) -> dict[str, str]:
    """Return the declared env to apply to a cold-spawned backend, or ``{}``.

    Combines the opt-in flag check with the sidecar read so the whole thing is
    ONE blocking unit the caller can hand to a single ``asyncio.to_thread`` —
    both halves read config / touch the filesystem and must stay off the event
    loop. Fails closed: flag off, unreadable config, or unreadable sidecar all
    yield ``{}``.

    BLOCKING: never call this on the event loop.
    """
    if not facade.forward_declared_env_enabled():
        return {}
    return facade._declared_non_secret_env(pool_key)


def resolvable_target_stems(env: Optional[dict[str, str]] = None) -> list[str]:
    """The set of target-env STEMS this daemon can resolve, sorted.

    A stem is the env key with its prefix and any ``__<command_args_hash>``
    suffix removed -- e.g. both ``KIROCREW_MCP_TARGET_KIROCREW_CORE`` and
    ``KIROCREW_MCP_TARGET_KIROCREW_CORE__61774e20...`` yield ``KIROCREW_CORE``.

    Reported on the ``pong`` reply so an adopting :class:`GatewayManager` can
    tell whether an incumbent daemon's env still covers the servers the current
    config wants stubbed. This is the ONLY way to see that: the daemon's target
    map is baked into its process env at spawn (``manager._spawn_once``) and a
    frozen :class:`GatewaySpec` is never re-applied to an adopted survivor, so a
    daemon that predates a ``stub_servers`` change serves a stale map forever.

    Deliberately reports STEMS rather than server names. Recovering a name would
    mean undoing ``upper().replace("-", "_")``, which is lossy -- ``my-server``
    and ``my_server`` normalize identically (the rewriter warns about exactly
    that collision). Both sides comparing stems needs no such guess.
    """
    source = os.environ if env is None else env
    # An emptied entry is a dropped server's (``control._apply_replace_targets``).
    # ``target_env_stem`` strips the prefix (canonical or the legacy
    # ``MC_MCP_TARGET_``) and the args-disambiguated suffix, so a hashed-only
    # entry still reports the server it serves.
    stems = {
        stem
        for key, spec in source.items()
        if spec and (stem := launch_approval.target_env_stem(key))
    }
    return sorted(stems)


def _approval_env_identity(pool_key: PoolKey) -> str:
    """The full-env approval identity of the launch behind ``pool_key``.

    EXACTLY ONE coherent sidecar yields the complete declared env's fingerprint,
    the identity the approval stores. In every other case the PoolKey's
    non-secret env stands, hashed as approvals are (the gateway's ``PATH`` part
    folded), which matches an approval only when that approval's env carried no
    secret-prefixed key.

    Ambiguity is counted over DISTINCT CONTENTS, not over files, and the
    difference is the Goal's own case. Two agents declaring one server
    identically each get their own sidecar holding the SAME bytes, so two files
    are one declaration and there is nothing to be ambiguous about: counting
    files would push that case onto the fallback below, and an approval whose env
    holds an ``OAUTH``/``AWS_SECRET`` key never matches that fallback, so the one
    shared spawn this change exists to enable would be refused.

    Genuinely different contents are a real ambiguity. This runs on the
    :data:`TargetResolver` path, whose one-argument signature carries no
    declaring agent, so two DIFFERENT coherent declarations cannot be told
    apart. Each has its own approval, and returning one would answer "is this
    launch approved" with another agent's approval -- a server one agent is
    approved to launch would spawn for an agent who is not. The PoolKey hash is
    then the stricter answer, not a weaker one: it matches an approval only when
    that approval's env carried no secret-prefixed key, so ambiguity narrows what
    may spawn.

    BLOCKING: reads a file. Callers must run it off the event loop.
    """
    identity_keys = facade.pool_identity_env_keys()
    coherent = [pairs for pairs in _coherent_env_sidecars(pool_key, identity_keys) if pairs]
    # Sorted items, because a dict is unhashable and two sidecars written from
    # one declaration are equal as mappings however their key order landed.
    distinct = {tuple(sorted(pairs.items())) for pairs in coherent}
    if len(distinct) == 1:
        # The verified contents, not a re-read of the file they came from: a
        # second read could pick up a replacement that no hash ever covered.
        return launch_approval.env_fingerprint(coherent[0])
    if coherent:
        # Every coherent sidecar projects to the PoolKey hash; hashing that
        # projection the way approvals are hashed (the gateway's PATH part
        # folded) keeps it matching a secret-free approval, as the PoolKey
        # hash did before the fold.
        return hash_launch_env(non_secret_env(coherent[0], identity_keys=identity_keys))
    return pool_key.effective_env_hash


def _launch_approved_from_snapshot(
    server_name: str,
    command_hash: str,
    derived_env_hash: str,
) -> bool:
    """Check the acquisition snapshot, loading only for synchronous callers."""
    approvals = _LAUNCH_APPROVAL_SNAPSHOT.get()
    if approvals is None:
        return launch_approval.launch_approved(server_name, command_hash, derived_env_hash)
    return approvals.admits_launch(
        launch_approval.target_stem(server_name), command_hash, derived_env_hash
    )


#: Control-plane server names whose wait, refusal or environment binding for an
#: unknown owner port was already logged at WARNING (see
#: :func:`_note_owner_port_unknown`). Process lifetime: the daemon is one gateway
#: generation's.
_OWNER_PORT_DECLINES_WARNED: set[str] = set()


class OwnerPortUnproven(RuntimeError):
    """A pooled control-plane backend cannot be spawned: the owner's port is unknown.

    Raised by :func:`bind_control_plane_to_owner` on an owned daemon that has
    accepted no ``owner-port`` announce and has not switched to environment binding,
    and by :func:`_await_owner_port` when an acquisition's wait budget runs out
    before one arrives. An unowned daemon, or an owned one that cannot verify an
    announce, never raises it: it binds from its environment. It is a ``capacity``
    failure (``admission_protocol._CAPACITY_FAILURES``), because it describes this
    moment and not the target: the stub is refused with ``retry_after_secs`` and
    is never told to exec the server itself. That exec would run the server inside
    the session's sandbox, where the Codex masks hide ``run/`` and ``trust/``, and
    every gateway tool of that session would fail.
    """


def _is_port_number(value: object) -> TypeGuard[int]:
    """A TCP port number: an ``int`` in 1..65535. A ``bool`` is not one."""
    return type(value) is int and 0 < value < 65536


def _binds_from_environment() -> bool:
    """Whether a control-plane backend with no owner port binds from the environment.

    True on an unowned daemon, which accepts no announce, and on an owned daemon
    that cannot verify one (``gatewayd._OWNER_PORT_UNVERIFIABLE``). That flag is
    set at start on a platform with no peer-pid mechanism
    (``socketsec.PEER_IDENTITY_SUPPORTED`` is False), and also by the first
    ``owner-port`` frame whose sender pid cannot be read, on any platform. Both
    bind as before the
    announce existed, with the environment the resolver built left unchanged. The
    gateway's per-port credential check still fails a wrong port closed.
    """
    return facade._OWNER_PID <= 0 or facade._OWNER_PORT_UNVERIFIABLE


def _owner_port_pending(server_name: str) -> bool:
    """Whether a pooled *server_name* backend has to wait for the owner's port.

    True for Kiro Crew's own control-plane servers while an owned daemon has no
    port yet and has not switched to environment binding: the backends
    :func:`bind_control_plane_to_owner` would refuse.
    """
    return (
        server_name in CONTROL_PLANE_BACKENDS
        and facade._OWNER_PORT <= 0
        and not _binds_from_environment()
    )


def _owner_label() -> str:
    """Who is expected to announce the port, for log and refusal text on an owned daemon."""
    return f"owner pid {facade._OWNER_PID}"


def bound_to_owner_port(backend: "Backend") -> bool:
    """Whether *backend* may serve a frame under the current owner port.

    True for every backend but a Kiro Crew control-plane one spawned for a port
    other than :data:`~kiro_crew.mcp_gateway.gatewayd._OWNER_PORT`. The owner
    announces a new port when its listener moves (an in-app restart under
    ``--port auto`` keeps the daemon), and a backend bound to the old one dials
    a closed listener. ``control._apply_owner_port`` retires those through
    :meth:`~kiro_crew.mcp_gateway.pool.BackendPool.drain_matching_to_bluegreen`,
    and the acquire path passes this check to ``get_or_create`` so a spawn that
    was bound before the change and lands after it is not handed out either. The
    acquire path also checks a private spawn with it, and the connection handler
    checks the backend it holds before each forward. A backend bound from the
    daemon's environment records owner port 0, so it passes while the port is 0
    and fails once a verified announce sets one.
    """
    return (
        backend.pool_key.server_name not in CONTROL_PLANE_BACKENDS
        or backend.owner_port == facade._OWNER_PORT
    )


def _note_owner_port_unknown(server_name: str, message: str, *args: object) -> None:
    """Log at WARNING the first time per server, and at DEBUG after that.

    The first wait is what an operator needs to see. A line on every acquisition
    would bury the gateway log, and each refusal is audited per connection
    anyway (``_audit_pool_rejected``).
    """
    first = server_name not in _OWNER_PORT_DECLINES_WARNED
    _OWNER_PORT_DECLINES_WARNED.add(server_name)
    (logger.warning if first else logger.debug)(message, *args)


def bind_control_plane_to_owner(env: dict[str, str], server_name: str = "") -> int:
    """Point a pooled control-plane backend at the gateway that owns this daemon.

    A control-plane backend (``kirocrew-core``, ``kirocrew-dashboard``, ...) reads
    the session's tool policy and posts back to the gateway on the port
    :func:`kiro_crew.port_resolution.resolve_client_port_src` resolves, using the
    credential published for that port. The port therefore decides which
    INSTANCE the backend authenticates against.

    The daemon's own environment cannot be trusted to name that instance. The
    gateway starts this daemon during boot, BEFORE its dashboard binds and
    exports ``KIROCREW_BOUND_PORT`` (``service_boot`` runs ``_init_mcp_gateway``
    ahead of ``_init_dashboard``), so the daemon never inherits the bound port.
    It does inherit any ``KIROCREW_PORT`` the gateway's own shell carried, which
    the client chain reads first. A gateway launched from another gateway's agent
    shell then hands every pooled backend THAT gateway's port: the backend dials
    it with this home's credential, and every call fails ``internal_auth_mismatch``
    when the other gateway is up, or the policy read fails ``resolution_failed``
    (``URLError``) when it is not.

    Neither port variable in that environment is evidence. ``KIROCREW_PORT`` may
    be the other gateway's, and so may ``KIROCREW_BOUND_PORT``: an agent shell of
    gateway A carries A's export, a gateway started from it inherits it, and that
    gateway's daemon is spawned before its own export replaces it.

    The port comes from the gateway instead. Once its listener is bound, the
    gateway that owns this daemon, or that owner's exec successor, sends it the
    port over the control socket (the ``owner-port`` frame,
    ``control._apply_owner_port``), and
    a daemon it respawns after the bind gets it on argv (``--owner-port``). The
    daemon keeps it as ``gatewayd._OWNER_PORT``. With it the backend's
    ``KIROCREW_BOUND_PORT`` is SET to that port, whatever was inherited, and an
    inherited ``KIROCREW_PORT`` naming any other port is dropped: the same
    correction the ACP launcher applies to its own children.

    An owned daemon whose host reports peer pids guesses nothing before the
    announce. With no port it raises :class:`OwnerPortUnproven`, whatever the
    environment carries: an inherited port may be another instance's, and with
    none the client chain still picks one (a lone live marker, else the default
    port) that may be a sibling gateway on this data home. A backend spawned on
    that guess would stay pinned to it for its whole life.

    Two daemons have no port that they can verify, and they bind from the
    environment as before the announce existed. An unowned daemon refuses every
    announce and ignores ``--owner-port``: with no owner, no sender can prove the
    port is its own. An owned daemon that cannot read a sender's pid cannot check
    the sender (``gatewayd._OWNER_PORT_UNVERIFIABLE``). That flag is set at start
    on a platform with no peer-pid mechanism, and by the first frame whose pid
    cannot be read on any platform. For both, *env* stays
    exactly as the resolver built it, which is main's binding, and the bound port
    is 0. Nothing is dropped: the environment branch is reached only while no
    owner port is known, so an inherited ``KIROCREW_BOUND_PORT`` is never known to
    be this gateway's export and cannot prove an inherited ``KIROCREW_PORT``
    foreign. A verified port, once one is set, always wins over the second case. The
    credential each call sends is still read per port and the gateway still
    verifies it, so a wrong port can only fail closed.

    Mutates *env* when an owner port is known, and returns the port it bound, 0
    for an environment binding.
    """
    from kiro_crew.port_resolution import drop_foreign_inherited_port

    port = facade._OWNER_PORT
    if port <= 0:
        if _binds_from_environment():
            _note_owner_port_unknown(
                server_name,
                "mcp-gateway: pooled control-plane backend %r is bound from the "
                "daemon's environment because %s; the gateway's per-port "
                "credential check still fails a wrong port closed",
                server_name,
                (
                    "the daemon has no owner (it was started without --owner-pid)"
                    if facade._OWNER_PID <= 0
                    else "no owner-port announce can be verified: this host reports "
                    "no peer pid, or a sender's pid could not be read"
                ),
            )
            # Main's binding: *env* stays as the resolver built it. No owner port
            # is known here, so no inherited bound port is proven to be ours.
            return 0
        # No announce yet. ``_acquire_backend`` waits for one before it resolves
        # a control-plane target (:func:`_await_owner_port`), so this is reached
        # only by a resolver call that skipped that wait. Refused, never guessed:
        # see the docstring.
        raise OwnerPortUnproven(f"{server_name!r}: {_owner_label()} has not announced its port")
    env["KIROCREW_BOUND_PORT"] = str(port)
    drop_foreign_inherited_port(env)
    return port


async def _await_owner_port(
    pool_key: PoolKey,
    *,
    admission: Optional[Admission],
    deadline: Optional[float],
    on_queued: Optional[OnQueued],
    keepalive_secs: float = QUEUED_KEEPALIVE_SECS,
) -> None:
    """Hold a pooled control-plane acquisition until the owner announces its port.

    Returns at once for every other acquisition (:func:`_owner_port_pending`).
    The daemon starts before its owner's listener binds, so a stub that connects
    in that window waits here, on the loop, before the off-loop target
    resolution: no resolver thread is held. The wait follows the spawn gate's
    rules. *deadline* is the same monotonic deadline the gate gets (the stub's
    negotiated budget, less the refusal margin), ``None`` waits without a bound,
    and *on_queued* sends a ``queued`` keepalive every *keepalive_secs* (the
    gate's :data:`~kiro_crew.mcp_gateway.admission.QUEUED_KEEPALIVE_SECS`), which
    renews a queue-aware stub's silence timer. ``position`` 0 in that frame means "not
    in the gate yet".

    An unowned daemon never waits: it refuses every announce and binds from its
    environment (:func:`bind_control_plane_to_owner`). An owned daemon on a
    platform whose socket layer reports no peer pid
    (``socketsec.PEER_IDENTITY_SUPPORTED`` is False) never waits either.
    ``run_gatewayd`` sets ``gatewayd._OWNER_PORT_UNVERIFIABLE`` before anything
    can connect, and the acquisition binds from the environment too. On any
    other platform the wait also ends when the first ``owner-port`` frame whose
    sender pid cannot be read sets that flag, and the acquisition then binds
    from the environment.

    Raises :class:`OwnerPortUnproven` when the deadline passes first. That is a
    ``capacity`` refusal, so the stub answers its session with a typed error and
    does not exec the server itself. The wait, and not the refusal, is what a
    normal boot meets: a stub serves that error for the rest of its life.
    """
    server_name = pool_key.server_name
    if not _owner_port_pending(server_name):
        return
    _note_owner_port_unknown(
        server_name,
        "mcp-gateway: pooled control-plane backend %r waits for %s to announce the "
        "port it serves; a stub whose wait budget runs out first is refused with "
        "class capacity",
        server_name,
        _owner_label(),
    )
    event = facade._owner_port_event()
    started = time.monotonic()
    while _owner_port_pending(server_name):
        now = time.monotonic()
        remaining = None if deadline is None else deadline - now
        if remaining is not None and remaining <= 0:
            raise OwnerPortUnproven(
                f"{server_name!r}: {_owner_label()} announced no port "
                f"within {now - started:.0f}s"
            )
        tick = keepalive_secs if remaining is None else min(keepalive_secs, remaining)
        try:
            await asyncio.wait_for(event.wait(), timeout=tick)
        except asyncio.TimeoutError:
            # No keepalive on the tick that spent the budget: the refusal is next.
            spent = deadline is not None and time.monotonic() >= deadline
            if on_queued is not None and not spent and _owner_port_pending(server_name):
                await on_queued(
                    QueuePosition(
                        position=0,
                        capacity=admission.gate.capacity if admission is not None else 0,
                        in_flight=admission.gate.in_flight if admission is not None else 0,
                        waited_secs=time.monotonic() - started,
                    )
                )


def _backend_work_dir() -> Optional[str]:
    """The directory every resolved backend runs in, or ``None`` when it cannot be named.

    It is the gateway's own default work dir (``workspace_root()/_default``, or
    ``<data home>/run/mcp-work`` on Windows): the one ``--work-dir`` the rewriter
    writes into every stub it generates. The
    daemon names it itself rather than reading it from the PoolKey, because
    ``PoolKey.work_dir`` comes from a stub's register frame, and any same-user
    process on the socket can send a frame. The launch approval covers command,
    arguments and env only, so a cwd taken from the frame would let a caller run
    an approved launch from a directory it chose, and an interpreter that loads
    code from its cwd would run that caller's code.

    One resolution, :func:`backend._default_work_dir`, shared with
    :func:`backend._restore_default_work_dir`, so the directory the daemon spawns
    in is the one it is willing to recreate. It is the directory the gateway
    pinned in this process's env at spawn (``manager.BACKEND_WORK_DIR_ENV``), the
    one its rewrite wrote into every stub. When it cannot be named,
    :func:`env_target_resolver` falls back to the frame's directory, as before.
    """
    default = _backend._default_work_dir()
    return None if default is None else str(default)


def _target_spec(pool_key: PoolKey) -> str:
    """The ``KIROCREW_MCP_TARGET_<SERVER>`` mapping for *pool_key*, or ``""`` when none is set."""
    base = "KIROCREW_MCP_TARGET_" + pool_key.server_name.upper().replace("-", "_")
    # Accept the legacy MC_MCP_TARGET_ prefix for overlays/daemons written by
    # older versions that haven't been regenerated.
    legacy_base = "MC_MCP_TARGET_" + pool_key.server_name.upper().replace("-", "_")
    # Prefer the args-disambiguated entry (written by
    # rewriter._collect_target_env) so two agents that share a server name but
    # declare different --target-args each spawn their OWN backend command,
    # instead of resolving to whichever agent sorted first alphabetically. Fall
    # back to the bare server-name entry for older overlays predating the
    # disambiguated keys.
    return (
        os.environ.get(base + "__" + pool_key.command_args_hash)
        or os.environ.get(base)
        or os.environ.get(legacy_base + "__" + pool_key.command_args_hash)
        or os.environ.get(legacy_base)
        or ""
    )


def declared_launch(pool_key: PoolKey, command: str, args: Sequence[str]) -> tuple[str, list[str]]:
    """The launch the operator approved for *pool_key*: its mapping, which *command* and
    *args*, the resolved start, may have replaced (:func:`resolve_once_resolver`).

    The resolved start itself when no mapping names one, as with an injected resolver.
    """
    mapped = shlex.split(_target_spec(pool_key))
    return (mapped[0], mapped[1:]) if mapped else (command, list(args))


def _target_unknown_reason(pool_key: PoolKey) -> str:
    """The ``_TargetUnknown`` text for a resolver that found no target for *pool_key*.

    Both texts begin with ``stub_link.TARGET_UNKNOWN_REASON``, the frozen fragment a
    stub matches, so either refusal stays fallback-eligible. A mapping that names a
    command and still resolved to nothing was refused by the launch approval: that is
    :func:`env_target_resolver`'s only ``None`` once such a mapping is found.
    """
    prefix = f"no target mapping for server {pool_key.server_name!r}"
    if _target_spec(pool_key).strip():
        return f"{prefix}: its launch is not an approved one; review it in MCP Servers > Sharing"
    return f"{prefix}; set KIROCREW_MCP_TARGET_<SERVER> env var or pass a target_resolver"


#: The variables that name ONE chat, which a backend gatewayd spawns must not inherit.
#:
#: Each is set on a chat's own process tree: the session key and the stub token by
#: the ACP launch (``acp.client_spawn_env``), the channel by ``acp.client_start``,
#: the host pid by the sandbox launcher, the label on an opted-in server
#: (``acp.session_label.SESSION_LABEL_ENV``). A gateway started from such a tree (an
#: agent shell, see :func:`bind_control_plane_to_owner`) hands them to this daemon,
#: and a backend here serves every chat routed to it, so the values name a chat that
#: is not the caller. The caller arrives per call in ``_meta.kirocrew.caller`` and
#: the token per frame (``control_plane._caller_for_backend``), so no backend needs
#: them from its environment. The daemon's own routing reads none of them.
CHAT_IDENTITY_ENV: tuple[str, ...] = (
    "KIROCREW_SESSION_KEY",
    "KIROCREW_CHANNEL_ID",
    "KIROCREW_HOST_PID",
    "KIROCREW_SESSION_LABEL",
    STUB_SESSION_TOKEN_ENV,
)


def _owned_target(pool_key: PoolKey) -> tuple[str, list[str], dict[str, str], str]:
    """The spawn tuple of a server the gateway owns (``owned_targets``).

    Its launch is a code constant, so there is no operator launch to approve. The env is
    the daemon's, scrubbed as for any backend and with no chat's identity, plus what
    ``owned_targets.owned_env`` adds for this server alone (the validated ``gh``
    handoff). The daemon's Python settings are kept, as for Kiro Crew's own servers: the
    server is Kiro Crew's code and must import the same build as the gateway.
    """
    command, args = owned_targets.owned_launch(pool_key.server_name)
    env = _scrub_sensitive_env(dict(os.environ))
    env.pop(BACKEND_WORK_DIR_ENV, None)
    for key in CHAT_IDENTITY_ENV:
        env.pop(key, None)
    env = owned_targets.owned_env(pool_key.server_name, env)
    work_dir = _backend_work_dir() or os.getcwd()
    return command, args, env, work_dir


def env_target_resolver(pool_key: PoolKey) -> Optional[tuple[str, list[str], dict[str, str], str]]:
    """Look up ``KIROCREW_MCP_TARGET_<SERVER>`` in the process env and return the
    spawn tuple, or ``None`` if no mapping is set or its launch is not approved.
    Raises :class:`_TargetUnknown` for an edited launch that has an env.

    Wire format: ``KIROCREW_MCP_TARGET_SLACK_MCP="slack-mcp --stdio"``.
    The server name is upper-cased with ``-`` replaced by ``_``. Env is
    inherited from the gateway process without :data:`CHAT_IDENTITY_ENV`: a
    backend learns its caller, channel included, per call.

    Defense-in-depth: env is scrubbed through
    :func:`kiro_crew.mcp_gateway.manager._scrub_sensitive_env` so even if
    the gateway process somehow inherited credential vars, backends won't.
    """
    if owned_targets.is_owned_pool_key(pool_key):
        return _owned_target(pool_key)
    spec = _target_spec(pool_key)
    if not spec:
        return None
    parts = shlex.split(spec)
    if not parts:
        return None
    command, *args = parts
    # The mapping above is spec-derived; the server name that selected it is
    # not proof of what it runs. Spawn only a command+args the operator
    # approved for this name (``launch_approval``). ``None`` is the clean
    # "no target" rejection, so the stub falls back to a launch inside the
    # session sandbox. Fails closed on a missing or unreadable store.
    if not _launch_approved_from_snapshot(
        pool_key.server_name,
        hash_command(command, args),
        _approval_env_identity(pool_key),
    ):
        logger.warning(
            "mcp-gateway: refusing to spawn %r: its launch is not an approved one",
            pool_key.server_name,
        )
        return None
    # :func:`_target_spec` found another launch than the one registered, by the server's
    # name alone: the command or args were edited. Its env cannot be told from this frame
    # and would be left out, so only a server without one starts. A new chat registers
    # the edited launch itself.
    found_hash = hash_command(command, args)
    if found_hash != pool_key.command_args_hash and not launch_approval.edited_launch_has_no_env(
        pool_key.server_name,
        found_hash,
        pool_key.effective_env_hash,
        _LAUNCH_APPROVAL_SNAPSHOT.get(),
    ):
        raise _TargetUnknown(
            f"no target mapping for server {pool_key.server_name!r}: its command or "
            "arguments changed after this chat started; a new chat uses the new ones"
        )
    # The cwd is the daemon's own when it can be named: see
    # ``_backend_work_dir``. A frame naming another directory still gets its
    # backend, in the gateway's directory, and the mismatch is logged because no
    # stub the rewriter wrote sends one. When the gateway's directory cannot be
    # named, the spawn goes ahead in the frame's directory, as before.
    work_dir = _backend_work_dir()
    if work_dir is None:
        work_dir = pool_key.work_dir
    elif os.path.normcase(pool_key.work_dir) != os.path.normcase(work_dir):
        logger.warning(
            "mcp-gateway: %r registered work dir %r; spawning in %r instead",
            pool_key.server_name,
            pool_key.work_dir,
            work_dir,
        )
    env = _scrub_sensitive_env(dict(os.environ))
    # The daemon's own setting; the backend gets the directory as its cwd instead.
    env.pop(BACKEND_WORK_DIR_ENV, None)
    # One chat's identity, if the gateway's own shell carried one: see
    # :data:`CHAT_IDENTITY_ENV`.
    for key in CHAT_IDENTITY_ENV:
        env.pop(key, None)
    # A reserved control plane receives the session token only after every
    # launcher-injection namespace is gone. Third-party backends never receive
    # that token and keep settings outside the four Python interpreter roots
    # that can make them load Kiro Crew's packages instead of their own.
    if pool_key.server_name in CONTROL_PLANE_BACKENDS:
        for key in tuple(env):
            if any(key.upper().startswith(prefix) for prefix in _SPEC_ENV_DENIED_PREFIXES):
                env.pop(key, None)
        # On an owned daemon with no port yet, raises OwnerPortUnproven (a
        # capacity refusal) rather than returning None: None is the "no target"
        # answer, and that one tells the stub to exec the server itself.
        bind_control_plane_to_owner(env, pool_key.server_name)
    else:
        env = without_python_env(env)
    # No KIROCREW_CHANNEL_ID is exported into the backend env. Copying it from
    # PoolKey.channel_id would only make sense while a backend was owned by one
    # channel. A pooled backend serves several channels, so a
    # single channel baked into its environment at spawn would be actively
    # wrong — it would tell the server it belongs to whichever channel happened
    # to spawn it first. The channel is delivered PER CALL instead, in
    # _meta.kirocrew.caller (see _inject_caller_meta).
    return command, args, env, work_dir


def _resolve_once_home() -> str:
    """The data home whose resolve-once store this daemon reads.

    Mirrors the socket-path resolution so the daemon and the gateway that filled
    the store agree on where it lives.
    """
    home = os.environ.get("KIROCREW_HOME")
    return str(Path(home).expanduser() if home else facade._config_dir())


def resolve_once_resolver(inner: TargetResolver) -> TargetResolver:
    """Wrap ``inner`` so an already-resolved npm spec launches without npm.

    An ``npx`` target re-asks the registry what its spec means on every launch.
    When the gateway has pre-resolved that spec into its store, this substitutes
    the recorded entry point, turning the launch into a plain ``node`` exec with
    no network and no dependency resolution.

    Purely a substitution: env and work_dir are whatever ``inner`` computed, so
    the PoolKey's env hash still describes what is spawned. Anything not
    pre-resolved -- a non-npm command, a spec never prefetched, a store entry
    that has gone stale on disk -- passes through untouched, so this can only
    remove work from the launch path, never add a failure to it.
    """

    def _resolver(pool_key: PoolKey) -> Optional[tuple[str, list[str], dict[str, str], str]]:
        target = inner(pool_key)
        if target is None:
            return None
        command, args, env, work_dir = target
        try:
            launch = facade.resolved_launch(facade._resolve_once_home(), command, args)
        except Exception:  # pragma: no cover — a store read must never break spawn
            logger.debug("resolve-once lookup failed; using npm launcher", exc_info=True)
            return target
        if launch is None:
            return target
        resolved_command, resolved_args = launch
        logger.info(
            "resolve-once: %s launching pre-resolved tree instead of %s",
            pool_key.server_name,
            os.path.basename(command),
        )
        return resolved_command, resolved_args, env, work_dir

    return _resolver


def agent_socket_resolver(inner: TargetResolver, socket_path: str) -> TargetResolver:
    """Wrap *inner* so a backend the operator named gets the gateway's agent socket.

    *socket_path* is the ``SSH_AUTH_SOCK`` the supervising gateway was started
    with. It is added to a COPY of the env *inner* returned -- after the scrub
    there -- only when every check below holds, and each is made again on every
    resolve:

    * *inner* resolved a launch: an unapproved launch is ``None`` and stays so,
      so this can never widen what may spawn;
    * the exact server name is in ``ssh_auth_sock_consent.json``
      (``mcp_gateway_backends``), read now, so a removed name stops at once;
    * the name is not a control-plane backend under any spelling gatewayd
      resolves to one;
    * ``agent_socket.agent_socket_refusal`` finds nothing wrong with the path.

    It covers every launch of the server, pooled or connection-private. gatewayd
    resolves and approves a launch by the name's normalized form (``my-server``
    and ``my_server`` are one), so a grant reaches every launch the operator
    approved under that form. Anything else passes the target through
    untouched. Each change in the decision for a server is logged and audited
    once; it applies to every launch of that server from then on.
    """
    control_plane_stems = {launch_approval.target_stem(n) for n in CONTROL_PLANE_BACKENDS}
    last_decision: dict[str, tuple[str, str]] = {}
    decision_lock = threading.Lock()

    def _decided(server_name: str, outcome: str, reason: str = "") -> None:
        # Recorded under the lock so the audit trail's order is the decisions' order.
        with decision_lock:
            if last_decision.get(server_name) == (outcome, reason):
                return
            last_decision[server_name] = (outcome, reason)
            if outcome == "allowed":
                logger.info(
                    "mcp-gateway: launches of %r get the gateway's ssh-agent socket", server_name
                )
            else:
                logger.warning(
                    "mcp-gateway: launches of %r get no ssh-agent socket: %s", server_name, reason
                )
            facade._audit_agent_socket_decision(server_name, outcome, reason)

    def _resolver(pool_key: PoolKey) -> Optional[tuple[str, list[str], dict[str, str], str]]:
        target = inner(pool_key)
        if target is None:
            return None
        name = pool_key.server_name
        try:
            granted = name in ssh_auth_sock_consent.mcp_gateway_backends_granted()
        except Exception:
            logger.debug("ssh-agent backend grant unreadable; offering no socket", exc_info=True)
            granted = False
        if not granted:
            if last_decision.get(name, ("", ""))[0] == "allowed":
                _decided(name, "denied", "no longer named in the operator's consent")
            return target
        if launch_approval.target_stem(name) in control_plane_stems:
            _decided(name, "denied", "a control-plane backend never receives it")
            return target
        try:
            refusal = agent_socket.agent_socket_refusal(socket_path)
        except Exception:
            logger.debug("agent socket check failed", exc_info=True)
            refusal = "the socket could not be checked"
        if refusal is not None:
            _decided(name, "denied", refusal)
            return target
        _decided(name, "allowed")
        command, args, env, work_dir = target
        return command, args, {**env, "SSH_AUTH_SOCK": socket_path}, work_dir

    return _resolver


def _call_with_approval_snapshot(
    callback: Callable[[PoolKey], Any],
    pool_key: PoolKey,
    approvals: launch_approval.LaunchApprovals,
) -> Any:
    """Run one resolver callback against an immutable approval snapshot."""
    token = _LAUNCH_APPROVAL_SNAPSHOT.set(approvals)
    try:
        return callback(pool_key)
    finally:
        _LAUNCH_APPROVAL_SNAPSHOT.reset(token)


async def _resolve_target_off_loop(
    resolver: TargetResolver,
    pool_key: PoolKey,
    approvals: Optional[launch_approval.LaunchApprovals] = None,
) -> Optional[tuple[str, list[str], dict[str, str], str]]:
    """Resolve one backend target without blocking the gateway event loop."""
    if runtime_fabric_on():
        from kiro_crew.mcp_gateway import gatewayd_fabric  # noqa: PLC0415 -- on only

        if not await gatewayd_fabric.servers_known():
            return None
    snapshot = approvals
    if snapshot is None:
        snapshot = await asyncio.to_thread(launch_approval.load_approvals)
    return await asyncio.to_thread(_call_with_approval_snapshot, resolver, pool_key, snapshot)
