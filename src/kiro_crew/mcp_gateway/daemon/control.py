"""The one-shot control frames served on the uid-gated socket.

``ping`` (the pong the manager's adoption gate reads), ``stats``, ``claim``,
``abort``, ``set-spawn-capacity``, ``owner-port``, ``stand-down``, ``recycle-server``,
``replace-targets``, ``session-mounts`` and ``app-call`` each arrive as
the first frame of their own connection, get one reply, and end it. Trust basis
for all of them is the owner-only endpoint that authenticates Register;
``owner-port`` also checks the sender's pid, and an unowned daemon refuses it.
"""

from __future__ import annotations

import asyncio
import dataclasses
import math
import os
from typing import TYPE_CHECKING, Any, Optional

from kiro_crew import opt2_pycache, platform_compat
from kiro_crew.code_fingerprint import code_fingerprint, code_origin
from kiro_crew.edition_locks import runtime_fabric_on
from kiro_crew.env import pinned_gateway_spec_path
from kiro_crew.mcp_gateway import backend_caller_scope as _scope_hooks
from kiro_crew.mcp_gateway import (
    control_proof,
    folder_scope,
    launch_approval,
    owned_targets,
    socketsec,
)
from kiro_crew.mcp_gateway.admission import Admission
from kiro_crew.mcp_gateway.daemon import identity as _identity
from kiro_crew.mcp_gateway.daemon import logger
from kiro_crew.mcp_gateway.daemon.audit import (
    _audit_agent_binding,
    _audit_caller_claimed,
    _audit_owner_port,
    _audit_spawn_capacity,
    _audit_stand_down,
)
from kiro_crew.mcp_gateway.daemon.identity import (
    _CONN_INDEX,
    _bind_agents,
    _bind_token,
    _caller_from_register,
    _claim_has_stub,
    _confine,
    _note_unmatched_claim,
    _pid_live_tenants,
    _refresh_bound_agents,
    _release_token,
    _session_mounts,
    _session_mounts_complete,
)
from kiro_crew.mcp_gateway.daemon.launch import (
    _is_port_number,
    bound_to_owner_port,
    resolvable_target_stems,
)
from kiro_crew.mcp_gateway.daemon.session_describe import close_holders, describe_session_reply
from kiro_crew.mcp_gateway.daemon.wire import _write_json_line
from kiro_crew.mcp_gateway.pool import DRAIN_DEADLINE_SECS, BackendPool
from kiro_crew.mcp_gateway.prewarm import HotKeyStore
from kiro_crew.mcp_utils import mcp_server_alias

if TYPE_CHECKING:
    from kiro_crew.mcp_gateway import gatewayd as facade
else:
    from kiro_crew.mcp_gateway.daemon import facade


def _pong_payload() -> dict[str, Any]:
    """What a ping is answered with.

    ``targets`` lets the pinger detect a daemon whose baked target map does not
    cover its stubs. ``fingerprint`` lets it detect a daemon running DIFFERENT
    CODE -- the case the target check cannot see, since two checkouts resolve
    the same stems while disagreeing about a wire shape. ``owner_pid`` lets it
    tell whether anyone is still supervising this daemon; ``owner_port`` lets the
    owner tell whether its ``owner-port`` announce landed, and
    ``owner_port_unverifiable`` that the daemon binds pooled control-plane backends
    from its environment and refuses the announce; ``start_time`` is the
    identity a pinned kill must match; ``gateway_path`` is the gateway ``PATH``
    part this daemon folds launch approvals against; ``runtime_fabric`` (present only
    when on) the fabric value it was started with. Every field is
    additive: an older manager reads ``type`` and ``targets`` and ignores the
    rest, and an older daemon omits the new ones, which the manager treats as
    unverifiable rather than as a match.
    """
    pong: dict[str, Any] = {
        "type": "pong",
        "targets": resolvable_target_stems(),
        "fingerprint": code_fingerprint(),
        "owner_pid": facade._OWNER_PID,
        # The port the owner announced (0 = none yet), so the owner's watchdog can
        # tell a daemon that needs the announce again from one that has it.
        "owner_port": facade._OWNER_PORT,
        "owner_port_unverifiable": facade._OWNER_PORT_UNVERIFIABLE,
        # Whether the owner's last verified announce said Shared Crew is off,
        # so the owner re-sends it to a daemon that lost it (a respawn).
        "shared_roots": _scope_hooks.shared_roots(),
        # Whether that announce allowed the gateway's own tab calls (no bundled
        # ceiling tier), re-sent the same way when a respawn lost it.
        "tab_tenancy": _scope_hooks.tab_tenancy_allowed(),
        "pid": os.getpid(),
        # The daemon's own start-time identity, so a caller that decides to
        # signal this pid pins the signal on the process that ANSWERED, not on
        # whatever holds the number by the time the signal is sent.
        "start_time": facade._OWN_START_TIME,
        # The gateway PATH part this daemon folds launch approvals against, so
        # a gateway pinned to another part replaces it instead of adopting it.
        "gateway_path": pinned_gateway_spec_path(),
        # The chat servers' launch form this daemon's spawn check expects, so a
        # gateway that decided the other form replaces it instead of adopting it.
        "opt2_launch": opt2_pycache.launch_decision(),
    }
    if runtime_fabric_on():
        from kiro_crew.mcp_gateway.http_rule import FRONT_RULE_VERSION

        # The Runtime Fabric value frozen into this daemon's start environment, so a
        # gateway started with the other value replaces it instead of adopting it.
        # Absent reads off, so a daemon with the fabric off answers main's pong.
        pong["runtime_fabric"] = True
        # Its HTTP front holds the organization rule's gate (``http_rule``): a gateway
        # with the switch on replaces a daemon that does not name it.
        pong["front_rule"] = FRONT_RULE_VERSION
        # Which package ``fingerprint`` was read from, so the gateway that started this
        # daemon from the same one need not read it again (``manager_http_regrant``).
        pong["code_origin"] = code_origin()
        from kiro_crew.mcp_gateway import gatewayd_fabric

        if gatewayd_fabric.front_missing():
            # It was handed no listener: the gateway sends it one (``http_listener`` frame).
            pong["front_missing"] = True
    return pong


def _session_mounts_reply(frame: dict[str, Any]) -> dict[str, Any]:
    """Answer ``session-mounts``: which stubs registered under one session token.

    Read-only. The asker must already hold the token, which only the gateway that
    minted it and the stubs it was handed to do, so the reply tells it nothing it
    could not have known. ``since`` is when this daemon's ledger began, so a
    session opened before a daemon restart is not read as having mounted nothing.
    """
    token = frame.get("stub_session_token")
    if not isinstance(token, str) or not token:
        return {"type": "session-mounts-rejected", "reason": "missing stub_session_token"}
    after = frame.get("after", 0.0)
    if isinstance(after, bool) or not isinstance(after, (int, float)) or not math.isfinite(after):
        after = 0.0
    return {
        "type": "session-mounts",
        # Only registrations at or after ``after``: the token outlives a
        # respawned harness, and a stub of an earlier process proves nothing.
        "servers": _session_mounts(token, float(after)),
        # False when the list may have lost a name that counts (its cap, or this
        # session's own eviction after ``after``): it then cannot prove absence.
        "complete": _session_mounts_complete(token, float(after)),
        "since": _identity._MOUNT_LEDGER_SINCE,
    }


def _apply_stand_down(frame: dict[str, Any], stop_event: Optional[asyncio.Event]) -> dict[str, Any]:
    """Yield the socket voluntarily so a daemon with a current target map can bind.

    ``manager._adoption_drift`` can already SEE that an adopted survivor's
    baked target map does not cover the configured stub set; its own warning
    ends "Replace the daemon to restore them", and this frame is how that
    replacement happens without anyone unlinking a live socket.

    Setting ``stop_event`` takes exactly the graceful path SIGTERM takes (the
    signal handlers installed by ``_amain`` do only ``stop_event.set()``):
    accepts stop, attached stubs drain, ``pool.shutdown_all()`` runs, the
    endpoint is removed, the lock is released, the process exits. Doing it this
    way round is the whole point. The alternative -- the starting gateway
    unlinking the socket to take it -- is a connect-probe-then-unlink, which in
    its documented false-stale window steals a LIVE incumbent's endpoint and
    re-introduces the socket-theft class the flock guard exists to prevent. Here
    the incumbent decides, and the request only ever arrives over a connection
    that proves the incumbent is alive, so there is no stale-vs-live judgement to
    get wrong.

    ``need`` is the list of target stems the caller requires. A daemon that
    already resolves ALL of them is REFUSED: there is nothing to gain by cycling
    it, and honouring the request would turn this into a bare kill switch a
    confused caller could aim at a daemon serving it correctly. A SUPERSET is
    therefore fit -- extra stems a newer config does not ask for are harmless,
    and refusing on inequality would cycle a perfectly good daemon.

    Trust basis for the rest is the same uid-gated owner-only socket that
    authenticates Register/Claim/Abort.
    """
    # Two grounds, either sufficient. A caller running DIFFERENT CODE names
    # its own fingerprint; a daemon whose fingerprint differs yields, because
    # it cannot know which wire shapes the caller's code changed and serving
    # it anyway is how a two-day-old daemon answered a gateway that did not
    # read its control frames. A matching fingerprint is NOT a ground: the
    # caller is running this very code, so there is nothing to gain.
    caller_fp = frame.get("caller_fingerprint")
    stale_code = isinstance(caller_fp, str) and bool(caller_fp) and caller_fp != code_fingerprint()
    # Same code, another gateway PATH part: every launch the caller approves
    # would fold differently here, so this daemon yields as for other code.
    caller_part = frame.get("caller_gateway_path")
    stale_part = isinstance(caller_part, str) and caller_part != pinned_gateway_spec_path()
    # Same code, started with the other Runtime Fabric value: its topology is not the
    # caller's, so it yields as for other code. A caller that names none reads off.
    stale_fabric = (frame.get("caller_runtime_fabric") is True) != runtime_fabric_on()
    # Third ground: this daemon's own gateway has exited. The caller may CLAIM
    # it (``orphaned``), but the daemon decides from its own record -- a live
    # owner means the claim is false and nothing here yields. An orphan is
    # about to stop itself anyway (the owner sweeper); yielding now lets the
    # replacement bind before any session is handed a dying broker.
    orphaned = (
        frame.get("orphaned") is True
        and facade._OWNER_PID > 0
        and not facade._pid_exists(facade._OWNER_PID)
    )
    yield_regardless = stale_code or stale_part or stale_fabric or orphaned
    need = frame.get("need")
    if need is None and yield_regardless:
        need = []
    if not isinstance(need, list) or not all(isinstance(s, str) and s for s in need):
        _audit_stand_down("missing or invalid need list", "denied")
        return {"type": "stand-down-rejected", "reason": "missing or invalid 'need' stem list"}
    if not need and not yield_regardless:
        _audit_stand_down("missing or invalid need list", "denied")
        return {"type": "stand-down-rejected", "reason": "missing or invalid 'need' stem list"}
    served = set(resolvable_target_stems())
    missing = sorted(set(need) - served)
    if not missing and not yield_regardless:
        _audit_stand_down("already covers every needed stem", "denied")
        return {
            "type": "stand-down-rejected",
            "reason": "this daemon already resolves every requested target stem",
        }
    if stop_event is None:
        # Reached only by a handler wired without a stop event (unit tests
        # constructing _handle_connection directly). Refuse rather than claim a
        # shutdown that cannot happen -- an accepted-but-inert control frame is
        # worse than a rejected one, because the caller then waits for a lock
        # that is never released.
        _audit_stand_down("handler has no stop event", "denied")
        return {"type": "stand-down-rejected", "reason": "shutdown not wired on this handler"}
    grounds: list[str] = []
    if missing:
        grounds.append(f"cannot resolve {', '.join(missing)}")
    if stale_code:
        grounds.append(f"runs code {code_fingerprint()} while the caller runs {caller_fp}")
    if stale_part:
        grounds.append("folds launch approvals against another gateway PATH part")
    if stale_fabric:
        grounds.append("was started with the other Runtime Fabric value")
    if orphaned:
        grounds.append(f"is owned by gateway pid {facade._OWNER_PID}, which has exited")
    logger.warning(
        "gatewayd: standing down on request — this daemon %s; draining so a daemon "
        "matching the caller can bind",
        " and ".join(grounds),
    )
    _audit_stand_down("; ".join(grounds), "allowed")
    stop_event.set()
    return {
        "type": "standing-down",
        "missing": missing,
        "stale_code": stale_code,
        "orphaned": orphaned,
    }


async def _apply_claim(
    frame: dict[str, Any],
    pool: Optional["BackendPool"] = None,
    writer: Optional[asyncio.StreamWriter] = None,
    *,
    folder_trusted: bool = False,
) -> dict[str, Any]:
    """Apply a ``claim`` frame to every indexed connection of the target PID.

    Returns the ack frame. Validation is deny-by-default: a non-integer or
    out-of-range pid, or an empty/malformed caller, updates nothing and is
    audited as denied. A valid claim REPLACES existing identities (gateway-
    trusted; this is what keeps callers correct across warm-pool re-claims) —
    except, when the frame carries a ``pid_start_id``, on a connection whose
    register-time start token for the PID differs from it or could not be read
    (the PID may have been recycled to a different process); those are skipped
    and audited as denied rather than silently misattributed.

    ``stub_session_token`` narrows the claim from the RUNTIME to one of the ACP
    sessions it hosts: a connection is retargeted only when it carries that same
    token, or no token at all. A tokenless connection has no finer identity than
    its process tree, so it stays on the PID-wide behavior; only a connection
    that positively names a DIFFERENT session is excluded. A claim carrying no
    token retargets every connection under the PID, byte-for-byte as before —
    which is what a runtime whose sessions predate the token still needs.

    The binding is recorded even when the claim matches nothing: a session's
    claim is pushed before its stubs are launched, so "matched zero" is the
    normal ordering, and remembering the token is how the register that follows
    resolves to the right session instead of to the runtime's tree.

    ``"confined": true`` says the claimed runtime is fenced tighter than a
    gateway backend. It is recorded (``identity._confine``) only when *writer*
    is the daemon's owner (:func:`_owner_sender_refusal`); from any other sender
    it is ignored and audited, and the rest of the claim applies as before. A
    claim without the flag never clears a recorded confinement.
    """
    raw_pid = frame.get("pid")
    pid = raw_pid if isinstance(raw_pid, int) and not isinstance(raw_pid, bool) else 0
    updated_caller = _caller_from_register(frame)
    if pid <= 1 or updated_caller is None or not updated_caller.session_key:
        reason = f"malformed claim: pid={raw_pid!r} session_key={'' if updated_caller is None else updated_caller.session_key!r}"
        logger.warning("claim rejected: %s", reason)
        _audit_caller_claimed("", "", "pid-index", "denied", reason)
        return {"type": "claim-rejected", "reason": reason}
    raw_session_token = frame.get("stub_session_token")
    session_token = raw_session_token if isinstance(raw_session_token, str) else ""
    raw_token = frame.get("pid_start_id")
    claim_token = raw_token if isinstance(raw_token, str) else None
    if frame.get("confined") is True:
        await _apply_confinement(writer, session_token, pid, claim_token)
    _bind_token(session_token, updated_caller, pid, claim_token)
    # The session's own folder, Crew-authored on the claim (never the register
    # frame). A shared backend scopes this caller's relative paths to it and
    # may serve it as a root, so it is taken only from this daemon's owner
    # (*folder_trusted*, ``_owner_sender_refusal``): any process at this uid
    # can send a claim.
    if folder_trusted:
        if runtime_fabric_on():  # the claiming runtime keys the folder's gone-only bound
            folder_scope.record_session_folder(
                updated_caller.session_key, frame.get("work_dir"), pid=pid, pid_start_id=claim_token
            )
        else:
            folder_scope.record_session_folder(updated_caller.session_key, frame.get("work_dir"))
    # Does this runtime host more than one ACP session RIGHT NOW? The claiming
    # session is unioned in because its own stubs may not have registered yet --
    # a claim is pushed before they launch -- so the live index alone would miss
    # it. Two or more means the process tree names a RUNTIME and not a session,
    # which is what the two branches below consult it for.
    live_tenants = _pid_live_tenants(pid, session_token) | {updated_caller.session_key}
    shared_pid = len(live_tenants) >= 2
    conns = _CONN_INDEX.get(pid, set())
    if not conns:
        # Usually the normal ordering: a session's claim is pushed before its
        # stubs launch, and the binding recorded above is what the register that
        # follows resolves through. It was a WARNING saying "stub identity will
        # stay stale", which fired on every healthy session and sent operators
        # chasing it as the cause of unrelated identity_unattested refusals. It
        # can still mean a pid-index mismatch (host-pid claim vs namespace-pid
        # index), so it stays in the log and the audit trail at INFO.
        logger.info(
            "claim matched no connections yet: pid=%d session_key=%s; the session "
            "token binding is kept for the stubs that register next (a pid-index "
            "mismatch shows up the same way if they never do)",
            pid,
            updated_caller.session_key,
        )
        _audit_caller_claimed(
            "",
            updated_caller.session_key,
            "pid-index",
            "noop",
            f"claim pid={pid} matched no indexed connection",
        )
        # Followed up by the heartbeat (``identity._warn_unmatched_claims``), which
        # names it if the session's stubs never register.
        _note_unmatched_claim(session_token, updated_caller.session_key, pid)
        return {"type": "claim-noop", "updated": 0, "connections": 0}
    if session_token and not _claim_has_stub(conns, session_token, shared_pid):
        # The pid has stubs, but none of this session's: a ``spawn_run`` child
        # whose stubs have not come (or never will) under a runtime the parent's
        # stubs already sit in. Followed up the same way as the no-connection case.
        _note_unmatched_claim(session_token, updated_caller.session_key, pid)
    updated = 0
    skipped = 0
    # PID-recycle guard: the frame's token identifies the process the gateway
    # actually claimed; the recorded token identifies the process that owned
    # the PID at register time. When the frame carries a token, skip a
    # connection whose recorded token differs from it or could not be read:
    # an unreadable record cannot rule out a recycled PID. A frame with no
    # token (a claimant that could not read one, a platform with no reader)
    # checks the PID alone, so those claims still land.
    # Pass 1: retarget every eligible connection SYNCHRONOUSLY (no awaits)
    # before any eviction runs — see the wrong-principal note below.
    retargeted: list[tuple[Any, str]] = []
    # Connections whose identity this claim CLEARED. They are not retargeted, so
    # they take no ``updated`` count and no allowed audit, but they owe the same
    # subscription eviction a retarget owes.
    cleared: list[Any] = []
    # Snapshot: the eviction below AWAITS, and a connection disconnecting
    # during that await mutates the live ``conns`` set mid-iteration —
    # aborting the claim with no ack and leaving the remaining stubs stale.
    for conn in list(conns):
        if session_token and conn.stub_session_token and conn.stub_session_token != session_token:
            # This connection belongs to a different session on the same
            # runtime — the ``spawn_run`` subagent case. Not a skip worth
            # auditing as denied: nothing was attempted against it.
            continue
        if session_token and not conn.stub_session_token and shared_pid:
            # A tokened claim meeting a TOKENLESS connection on a runtime serving
            # several sessions. The connection names no session, so the only thing
            # linking it to this claim is the PID — and the PID is shared, so that
            # link cannot tell whether the connection is this claim's session or a
            # co-tenant's. Retargeting it would hand one session's tools to
            # another: its work_brief / work_report would read and write the
            # claiming session's ledger.
            #
            # Leaving the identity in place is not the answer either: whatever it
            # holds is an EARLIER guess by this same PID, so a stub belonging to
            # the second tenant would go on answering as the first. That stops the
            # misattribution moving without stopping it. So the identity is
            # CLEARED, which is the same fail-closed state the register path gives
            # a token it cannot resolve: the stub's calls carry no caller, strict
            # tools refuse with a diagnosis.
            #
            # Two real recovery paths. First: a TOKENLESS claim retargets every
            # connection under the pid unconditionally, so it can name this
            # connection when it next arrives. Second: once every co-tenant's
            # token-carrying connections have disconnected, ``_pid_live_tenants``
            # returns empty and ``live_tenants`` holds only the claiming session;
            # ``shared_pid`` is False and this branch is not taken.
            skipped += 1
            old_unattributable = conn.caller.session_key if conn.caller is not None else ""
            conn.caller = None
            # A verdict, not an absence: it is what stops the stub-initiated
            # recaller from filling the key-less state this clearing creates.
            conn.identity_refused = True
            if old_unattributable:
                # The identity is gone but its SUBSCRIPTIONS are not. They were
                # granted while this connection answered as the old session, and
                # resource-update URIs can carry tokens or presigned params, so
                # leaving them would keep delivering that session's updates to a
                # connection the gateway just declared unattributable. Evicted in
                # pass 2 with the retargeted ones, because eviction awaits and
                # every caller reassignment must land before the first await.
                cleared.append(conn)
            reason = (
                f"pid {pid} serves {len(live_tenants)} live sessions "
                f"and stub {conn.stub_uuid} carries no session token — refusing to "
                f"attribute it on PID alone (claim named "
                f"{updated_caller.session_key}); its identity is cleared until "
                f"a tokenless claim retargets it or every co-tenant disconnects"
            )
            logger.warning("claim cleared a stub it cannot attribute: %s", reason)
            _audit_caller_claimed(
                old_unattributable,
                updated_caller.session_key,
                conn.pool_label,
                "denied",
                reason,
            )
            continue
        recorded_token = conn.pid_start_ids.get(pid)
        if claim_token is not None and claim_token != recorded_token:
            skipped += 1
            reason = (
                f"pid {pid} recycled: claim start-token {claim_token} != "
                f"register-time token {recorded_token or 'unreadable'} — refusing "
                f"to retarget stub {conn.stub_uuid}"
            )
            logger.warning("claim skipped stale connection: %s", reason)
            _audit_caller_claimed(
                conn.caller.session_key if conn.caller is not None else "",
                updated_caller.session_key,
                conn.pool_label,
                "denied",
                reason,
            )
            continue
        old_key = conn.caller.session_key if conn.caller is not None else ""
        if old_key == updated_caller.session_key:
            continue  # already correct — idempotent re-claim
        # Reassign the owner BEFORE any eviction awaits — and reassign
        # EVERY eligible connection before the FIRST eviction awaits (the
        # second pass below): an eviction yields, and a sibling connection
        # still carrying the old caller during that await would forward
        # its frames as the previous session — wrong-principal execution.
        # A subscribe arriving during an await must likewise already be
        # authorized as the NEW caller on every connection.
        conn.caller = updated_caller
        # A re-attribution supersedes any prior clearing verdict: the flag stops
        # a stub from naming itself through the recaller, but once a claim has
        # given this connection a new identity the recaller can fill key-less
        # state again without mis-attributing it.
        conn.identity_refused = False
        retargeted.append((conn, old_key))
    # Pass 2: all connections now carry the new owner; run the evictions.
    #
    # The cleared ones first, and for the same reason the retargeted ones are
    # evicted at all: a subscription granted under an identity must not outlive
    # it. Here the identity went away rather than moving to a new owner, so
    # there is no new session to misdeliver to -- but the OLD session's update
    # URIs would still reach a connection that answers as nobody.
    for conn in cleared:
        if pool is None:
            break
        for backend in pool.backends_hosting_stub(conn.stub_uuid):
            try:
                await backend.evict_stub_subscriptions(conn.stub_uuid)
            except Exception:
                logger.exception(
                    "claim: subscription eviction failed for cleared stub %s",
                    conn.stub_uuid,
                )
    for conn, old_key in retargeted:
        if pool is not None:
            # The stub changed OWNER: its resource subscriptions belong to
            # the old principal, and without eviction the new session would
            # keep receiving the old session's resource-update URIs (which
            # can carry tokens or presigned params). Caller-binding
            # ownership lives here at the connection layer, so this is the
            # one moment the clearance fires; the backend releases upstream
            # as the grant-time caller.
            for backend in pool.backends_hosting_stub(conn.stub_uuid):
                try:
                    await backend.evict_stub_subscriptions(conn.stub_uuid)
                except Exception:
                    logger.exception(
                        "claim: subscription eviction failed for stub %s",
                        conn.stub_uuid,
                    )
        updated += 1
        _audit_caller_claimed(old_key, updated_caller.session_key, conn.pool_label, "allowed")
        # Every connection reaching pass 2 carries an identity DIFFERENT from the
        # claim's (an equal one is skipped above as an idempotent re-claim). On a
        # single-session runtime that is the warm-pool rekey this path exists for,
        # and it is routine. On a runtime hosting several sessions it means one
        # session's live identity was replaced by another's, which is worth an
        # operator's attention: the displaced session's tools now answer as the
        # claiming session until a claim naming its own token repairs it.
        if old_key and shared_pid:
            logger.warning(
                "stub %s claim replaced a live identity on a shared runtime: "
                "session_key=%s type=%s (was %s); pid=%d hosts %d claimed sessions",
                conn.stub_uuid,
                updated_caller.session_key,
                updated_caller.session_type,
                old_key,
                pid,
                len(live_tenants),
            )
        else:
            logger.info(
                "stub %s claim → session_key=%s type=%s (was %s)",
                conn.stub_uuid,
                updated_caller.session_key,
                updated_caller.session_type,
                old_key or "<none>",
            )
    return {"type": "claimed", "updated": updated, "connections": len(conns), "skipped": skipped}


def _claimed_for(token: str, pid: int) -> bool:
    """Whether a claim bound *token* to *pid*: its session is a tenant of that runtime."""
    entry = _identity._TOKEN_BINDINGS.get(token)
    return entry is not None and entry[1] == pid


def _granted_for(conn: Any, pid: int) -> bool:
    """With the runtime fabric on, whether *conn*'s grant names *pid* as its engine."""
    if not runtime_fabric_on():
        return False
    from kiro_crew.mcp_gateway.connection_fabric import granted_for  # noqa: PLC0415 -- on only

    return granted_for(conn, pid)


async def _apply_abort(frame: dict[str, Any], pool: "BackendPool") -> dict[str, Any]:
    """Apply an ``abort`` frame: cancel in-flight requests for the stubs under
    the named PIDs, only the named session's when the frame carries its
    ``stub_session_token`` (a process serves every session that shares it).

    ``stub_session_tokens`` on the frame narrow the abort to those sessions (the
    stopped one and its sub-agents), as a token narrows a claim: a connection
    is skipped only when its token is not in the list AND a claim bound that
    token to the same pid, so it names a co-tenant session of this runtime. Any
    other token-carrying connection (a nested run whose own runtime sits under
    this process tree) is cancelled, as before. A tokenless connection, or a frame with no token, keeps
    the PID-wide behavior.

    This is the gateway-authoritative abort path:
    on session hard-stop, the gateway sends abort for the killed runtime's
    PIDs so gatewayd can propagate MCP cancel notifications to backends.
    Backend recycle happens on the subsequent stub disconnect path, not here.
    """
    raw_pids = frame.get("pids")
    if not isinstance(raw_pids, list):
        facade._audit_abort_applied([], "missing or invalid pids", "denied")
        return {"type": "abort-rejected", "reason": "missing or invalid pids"}
    pids = [p for p in raw_pids if isinstance(p, int) and not isinstance(p, bool) and p > 1]
    if not pids:
        facade._audit_abort_applied([], "no valid pids", "denied")
        return {"type": "abort-rejected", "reason": "no valid pids"}
    reason = str(frame.get("reason", "session hard-stop"))
    raw_tokens = frame.get("stub_session_tokens")
    session_tokens = (
        {t for t in raw_tokens if isinstance(t, str) and t}
        if isinstance(raw_tokens, list)
        else set()
    )

    total_cancelled = 0
    affected_stubs = set()
    for pid in pids:
        conns = _CONN_INDEX.get(pid, set())
        for conn in list(conns):
            if (
                session_tokens
                and conn.stub_session_token
                and conn.stub_session_token not in session_tokens
                and (_claimed_for(conn.stub_session_token, pid) or _granted_for(conn, pid))
            ):
                continue  # another session on this runtime: its calls are not ours to stop
            affected_stubs.add(conn.stub_uuid)
    if runtime_fabric_on() and session_tokens:
        # A chat's per-chat copy serves several sessions over one connection.
        from kiro_crew.mcp_gateway import http_front, http_per_chat  # noqa: PLC0415 -- on only

        for token in sorted(session_tokens):
            total_cancelled += http_front.withdraw_arriving(token)
            total_cancelled += await http_per_chat.abort_session_calls(token, affected_stubs)
    # Find backends attached to the affected stubs and cancel their in-flight work
    for backend in pool.all_backends():
        for stub_uuid in affected_stubs:
            cancelled = await backend.cancel_in_flight_for_stub(stub_uuid)
            total_cancelled += len(cancelled)

    logger.info(
        "abort applied: pids=%r reason=%s cancelled=%d stubs=%d",
        pids,
        reason,
        total_cancelled,
        len(affected_stubs),
    )
    facade._audit_abort_applied(pids, reason, "allowed", total_cancelled, len(affected_stubs))
    return {"type": "aborted", "cancelled": total_cancelled, "stubs": len(affected_stubs)}


async def _apply_confinement(
    writer: Optional[asyncio.StreamWriter], token: str, pid: int, pid_start_id: Optional[str]
) -> None:
    """Record a claim's ``confined`` flag when the daemon's owner sent it.

    Any process at this uid can write a claim, so a flag from anyone else is
    refused here, audited, and changes nothing. The token is never logged.
    """
    if writer is None:
        peer_pid, reason = None, "no sender to attest"
    else:
        peer_pid, reason = await _owner_sender_refusal(writer)
    if reason:
        logger.warning("gatewayd: claim confinement refused: %s", reason)
        _audit_caller_claimed("", "", f"pid:{pid}", "denied", f"confinement refused: {reason}")
        return
    _confine(token, pid, pid_start_id)
    logger.info("gatewayd: runtime pid=%d confined by its owner's claim", pid)
    _audit_caller_claimed("", "", f"pid:{pid}", "allowed", f"confined by peer pid {peer_pid}")


async def _owner_sender_refusal(writer: asyncio.StreamWriter) -> tuple[Optional[int], str]:
    """``(peer pid, why the sender is not this daemon's owner)``; ``""`` when it is.

    The rule every frame only the owning gateway may send is held to: the
    daemon is owned (``_OWNER_PID > 0``), the kernel reports the sender's pid
    (``socketsec.get_peer_pid``), and that pid is the owner or the owner is an
    exec supervisor of it (``platform_compat.is_exec_supervisor_of``), the
    successor an in-app restart through a supervising launcher leaves running.
    Every connection already passed the same-uid peer gate, which any process at
    this uid passes too, so that gate alone does not say who sent a frame.

    A pid number is recycled by the kernel, so when the owner's start time was
    read before the bind (``_OWNER_START_TIME``) the owner pid must still carry
    it: another process that took the number after the owner exited is not the
    owner, and neither is anything it starts. An owner whose start time could
    not be read keeps the pid-only rule, as the owner-liveness sweeper does.
    """
    owner = facade._OWNER_PID
    peer_pid = socketsec.get_peer_pid(writer)
    if owner <= 0:
        return peer_pid, (
            "this daemon was started without --owner-pid, so no gateway can prove it owns it"
        )
    if peer_pid is None:
        return None, (
            "the sender's pid cannot be read (this host's socket layer reports no peer pid)"
        )
    baseline = facade._OWNER_START_TIME
    if baseline is not None:
        now = await asyncio.to_thread(facade._get_process_start_id, owner)
        if now != baseline:
            return peer_pid, (
                f"owner pid {owner} no longer runs the process that started this daemon"
            )
    if peer_pid != owner and not await asyncio.to_thread(
        platform_compat.is_exec_supervisor_of, owner, peer_pid
    ):
        return peer_pid, f"pid {peer_pid} is neither owner pid {owner} nor its exec successor"
    return peer_pid, ""


#: Re-grants taken since the last end of a re-grant pass (``http-regrant-done``).
_REGRANTED = [0]


def _audit_http_grant(frame: dict[str, Any], peer_pid: Optional[int], answer: Any) -> None:
    """The SEL row of an ``http_grant`` / ``http_revoke`` frame's answer (``http_front``).

    A grant kept names its session and servers; a refusal its reason, coalesced per
    window. A refusal from a sender that is not the owner names its pid alone, whatever
    the reason: the session key in its frame is its own choice (an answer such as
    ``no listener`` comes before the owner check). A grant's end is written where it
    ends (``_drop``).
    """
    kind = answer.get("type") if isinstance(answer, dict) else None
    caller = frame.get("caller")
    key = str(caller.get("session_key") or "")[:256] if isinstance(caller, dict) else ""
    if kind == "http-refused":
        reason = str(answer.get("reason") or "")[:128]
        owner = facade._OWNER_PID > 0 and peer_pid == facade._OWNER_PID
        who = key if owner else f"pid:{peer_pid}"
        op = (
            "mcp-gateway.http-grant"
            if frame.get("type") == "http_grant"
            else "mcp-gateway.http-revoke"
        )
        facade._audit_front(op, "denied", who, reason.split(":")[0])
    elif kind == "http-regrant-done":
        # The restart's re-grant pass ends: one row naming how many it re-granted,
        # since a row each would hold the pass up (about 0.15 ms a row on this loop).
        count, _REGRANTED[0] = _REGRANTED[0], 0
        facade._audit_front(
            "mcp-gateway.http-grant", "allowed", "gatewayd", resources=f"regrant pass={count}"
        )
    elif kind == "http-granted" and answer.get("served") and frame.get("regrant") is True:
        _REGRANTED[0] += 1
    elif kind == "http-granted" and answer.get("served"):
        served = ",".join(answer["served"])[:256]
        per_chat = ",".join(answer.get("per_chat") or [])[:256]
        facade._audit_front(
            "mcp-gateway.http-grant",
            "allowed",
            key,
            resources=f"servers={served} per_chat={per_chat or '-'} pid={frame.get('pid')}",
        )


async def _control_sender_refusal(
    writer: asyncio.StreamWriter,
    *,
    allow_orphaned: bool = False,
    proof_frame: Optional[dict[str, Any]] = None,
) -> tuple[Optional[int], str]:
    """``(peer pid, why this sender may not send a state-changing frame)``; ``""`` when it may.

    The owner rule (:func:`_owner_sender_refusal`) for ``set-spawn-capacity``
    and ``stand-down``, which only the owning gateway (or its exec successor)
    sends. Where no sender can ever be attested the rule cannot be applied, and
    the frame falls back to the same-uid socket gate it always had: a daemon
    started without ``--owner-pid`` (an operator-run or older daemon, which
    every gateway-spawned daemon is not), and a platform with no peer-pid
    mechanism (``socketsec.PEER_IDENTITY_SUPPORTED`` is False). A pid that
    cannot be read on a platform that has the mechanism is refused.

    *allow_orphaned* (``stand-down``): a daemon whose recorded owner has exited
    is already scheduled to stop itself (the owner sweeper), and the
    replacement that asks it to yield is a new process, not the owner.

    *proof_frame* (``claim`` and ``abort``): a sender that is not the owner is
    still accepted when the frame carries a valid ``control_proof``, which only
    a process outside every agent sandbox can make (a local ``kirocrew chat``,
    ``run`` or ``eval``). See :mod:`kiro_crew.mcp_gateway.control_proof`.
    """
    owner = facade._OWNER_PID
    if owner <= 0 or not socketsec.PEER_IDENTITY_SUPPORTED:
        return socketsec.get_peer_pid(writer), ""
    if allow_orphaned and not facade._pid_exists(owner):
        return socketsec.get_peer_pid(writer), ""
    peer_pid, refusal = await _owner_sender_refusal(writer)
    if refusal and proof_frame is not None:
        if await asyncio.to_thread(control_proof.verify, proof_frame):
            return peer_pid, ""
        refusal += ", and the frame carries no valid sender proof"
    return peer_pid, refusal


async def _apply_agent_binding(
    frame: dict[str, Any], writer: asyncio.StreamWriter
) -> dict[str, Any]:
    """Record which agents one session token's stubs run (the ``agent-binding`` frame).

    The gateway sends it when it hands a session its stub entries, before
    ``session/new``, so a stub registering under that token is served the
    declared env of an agent the gateway named rather than of whatever agent
    its Register frame names (``connection._handle_connection``). Accepted only
    from this daemon's owner (:func:`_owner_sender_refusal`); a refused frame
    leaves every binding as it was. ``pid`` is the runtime the session runs in,
    checked against the kernel-attested host chain of each registering stub
    exactly as a claim's pid is (``identity._token_agents``). ``"confined": true``
    records the runtime and token as confined (``identity._confine``), exactly as
    an owner's claim does.
    """
    token = frame.get("stub_session_token")
    raw_pid = frame.get("pid")
    pid = raw_pid if isinstance(raw_pid, int) and not isinstance(raw_pid, bool) else 0
    raw_agents = frame.get("agents")
    if (
        not isinstance(token, str)
        or not token
        or pid <= 1
        or not isinstance(raw_agents, list)
        or not all(isinstance(a, str) and a for a in raw_agents)
    ):
        reason = "malformed agent binding: needs a stub_session_token, a pid and an agent list"
        logger.warning("gatewayd: agent binding refused: %s", reason)
        _audit_agent_binding(socketsec.get_peer_pid(writer), "denied", raw_agents, reason)
        return {"type": "agent-binding-rejected", "reason": reason}
    _peer_pid, reason = await _owner_sender_refusal(writer)
    if reason:
        logger.warning("gatewayd: agent binding refused: %s", reason)
        _audit_agent_binding(_peer_pid, "denied", sorted(set(raw_agents)), reason)
        return {"type": "agent-binding-rejected", "reason": reason}
    raw_start = frame.get("pid_start_id")
    _bind_agents(
        token, frozenset(raw_agents), pid, raw_start if isinstance(raw_start, str) else None
    )
    if frame.get("confined") is True:
        # The sender already passed the owner check above.
        _confine(token, pid, raw_start if isinstance(raw_start, str) else None)
        logger.info("gatewayd: runtime pid=%d confined by its owner's agent binding", pid)
    else:
        _release_token(token, pid, raw_start if isinstance(raw_start, str) else None)
    refreshed = _refresh_bound_agents(token, pid)
    facade._wake_agent_binding_waiters()
    _audit_agent_binding(_peer_pid, "allowed", sorted(set(raw_agents)))
    return {"type": "agent-bound", "agents": len(set(raw_agents)), "connections": refreshed}


async def _apply_owner_port(
    frame: dict[str, Any], writer: asyncio.StreamWriter, pool: BackendPool
) -> dict[str, Any]:
    """Record the port the owning gateway's listener bound (the ``owner-port`` frame).

    Pooled control-plane backends are bound to this port
    (``launch.bind_control_plane_to_owner``), so the port decides which gateway
    they authenticate against, and only the gateway that serves it may set it.
    The frame is accepted only when ALL of these hold:

    1. the daemon is owned (``_OWNER_PID > 0``). A daemon started without
       ``--owner-pid`` has no owner to check a sender against, and any same-uid
       process can connect here, so an unowned daemon refuses every announce
       and binds pooled control-plane backends from its own environment;
    2. the kernel reports the sender's pid (``socketsec.get_peer_pid``). The
       connection already passed the same-uid peer gate. With no pid, the frame's
       port is not taken, and on every platform the owned daemon binds from its
       environment instead of refusing (``gatewayd._set_owner_port_unverifiable``).
       That wakes every acquisition that waits for the port, and the reply says
       so. On a platform with no peer-pid mechanism
       (``socketsec.PEER_IDENTITY_SUPPORTED`` is False) ``run_gatewayd`` already
       set the flag at start. On a platform that has one, the read can still
       fail, and the first frame whose pid cannot be read sets it. A verified
       announce always wins: it sets the port and drains the backends bound
       from the environment;
    3. that pid is the owner, or the owner is an exec supervisor of it
       (``platform_compat.is_exec_supervisor_of``): the successor that an in-app
       restart through a supervising launcher leaves running. That is the rule
       ``GatewayManager._owned_by_a_live_other`` uses to adopt this daemon;
    4. the port is an ``int`` in 1..65535 (a ``bool`` is not one).

    Any other frame gets ``owner-port-rejected`` with the reason, logged at
    WARNING and audited ``denied``, one row per frame. The manager does not send
    the port again to a daemon whose pong shows it binds from its environment
    (``owner_port_unverifiable``). When an unowned
    daemon or a no-peer-pid host binds from the environment, the gateway's
    per-port credential check still fails a wrong port closed. A later accepted
    announce replaces the earlier one. A change of port, the first one included,
    retires every pooled control-plane backend bound to another port to the
    draining list (``BackendPool.drain_matching_to_bluegreen``): its calls in
    flight finish, and the next acquisition spawns a backend bound to the new
    port. A connection already attached to an old-port backend, pooled or
    private, replaces it on its next frame, before that frame is forwarded
    (``connection._handle_connection``). Both outcomes are audited. Async
    because the ancestry walk reads the process table, which runs off the loop.
    """
    raw_port = frame.get("port")
    port = raw_port if _is_port_number(raw_port) else 0
    peer_pid, reason = await _owner_sender_refusal(writer)
    if reason and (peer_pid is None or facade._OWNER_PID <= 0):
        reason += "; pooled Kiro Crew backends bind from the daemon's environment"
        if facade._OWNER_PID > 0:
            # No sender can be verified, so the daemon binds from its environment, as main does.
            facade._set_owner_port_unverifiable(True)
    elif not reason and port == 0:
        reason = f"not a port number: {repr(raw_port)[:32]}"
    if reason:
        logger.warning("gatewayd: owner-port announce refused: %s", reason)
        _audit_owner_port(peer_pid, raw_port, "denied", reason)
        return {"type": "owner-port-rejected", "reason": reason}
    previous = facade._set_owner_port(port)
    if previous != port:
        # On the first port too: after a frame with no pid, or on a platform with
        # no peer-pid mechanism, the daemon bound control-plane backends from its
        # environment (owner port 0), and they can exist. With none, the drain
        # moves nothing. Set first, so a spawn
        # landing during the drain fails the pool's ``reusable`` check instead
        # of being pooled on the old port.
        retired = await pool.drain_matching_to_bluegreen(lambda b: not bound_to_owner_port(b))
        if previous > 0:
            logger.info(
                "gatewayd: owner port changed from %d to %d (pid %s); %d control-plane "
                "backend(s) bound to the old port moved to draining",
                previous,
                port,
                peer_pid,
                retired,
            )
        else:
            logger.info(
                "gatewayd: owner port is %d (pid %s); %d control-plane backend(s) "
                "bound from the daemon's environment moved to draining",
                port,
                peer_pid,
                retired,
            )
    # The owner's Shared Crew state, taken only from this verified announce. With
    # Shared Crew on, sessions may belong to different people, so a backend
    # whose roots already carry several chats' folders is retired: its next
    # acquisitions keep one copy per chat (``backend_caller_scope``).
    # Tab tenancy only when the owner says its ceiling has no bundled tier this
    # daemon cannot read; a missing or unknown answer keeps it off.
    _scope_hooks.set_tab_tenancy(frame.get("ceiling_bundled") is False)
    was_shared = _scope_hooks.set_shared_roots(frame.get("shared_crew_off") is True)
    if was_shared and not _scope_hooks.shared_roots():
        retired = await pool.drain_matching_to_bluegreen(_scope_hooks.serves_shared_roots)
        logger.info(
            "gatewayd: Shared Crew is on for the owner; %d backend(s) serving chat-folder "
            "roots moved to draining",
            retired,
        )
    _audit_owner_port(peer_pid, port, "allowed", "")
    return {"type": "owner-port-set", "port": port}


#: Longest server name a ``recycle-server`` frame may carry. Far above any
#: real ``mcp.json`` key; it bounds what reaches the log line and the SEL row.
_RECYCLE_SERVER_NAME_MAX = 256


async def _apply_recycle_server(frame: dict[str, Any], pool: BackendPool) -> dict[str, Any]:
    """Recycle one server's pooled backends so its next acquire boots fresh.

    ``kirocrew mcp reload <server>`` sends this when a server's boot-time input
    changed without its pool key changing (a token it reads from a file, an env
    key the identity hash leaves out). :meth:`BackendPool.drain_server` shuts
    the idle backends down and blue-green drains the in-use ones; the daemon
    and every other server keep running. Replies ``recycled`` with the counts,
    or ``recycle-server-rejected`` for a frame with no usable name. Both are
    SEL-audited. Trust basis: the same uid-gated owner-only socket that
    authenticates Register/Claim/Abort/Stand-down.
    """
    server = frame.get("server")
    if (
        not isinstance(server, str)
        or not server
        or len(server) > _RECYCLE_SERVER_NAME_MAX
        or not server.isprintable()
    ):
        facade._audit_recycle_server("", "denied", "missing or invalid server name")
        return {"type": "recycle-server-rejected", "reason": "missing or invalid 'server' name"}
    # Pool keys carry either the mcp.json key or its slash-free alias
    # (``npm:@playwright/mcp`` -> ``playwright-mcp``), so the operator may
    # type either spelling and both are drained.
    evicted = draining = private = 0
    for name in dict.fromkeys((server, mcp_server_alias(server))):
        drained = await pool.drain_server(name)
        evicted += drained.evicted
        draining += drained.draining
        private += drained.private
    detail = (
        f"evicted={evicted} draining={draining} private={private} "
        f"deadline={int(DRAIN_DEADLINE_SECS)}s"
    )
    logger.info("gatewayd: recycled MCP server %r on request (%s)", server, detail)
    facade._audit_recycle_server(server, "allowed", detail)
    return {
        "type": "recycled",
        "server": server,
        "evicted": evicted,
        "draining": draining,
        "private": private,
        "deadline_secs": DRAIN_DEADLINE_SECS,
    }


@dataclasses.dataclass(frozen=True)
class _TargetSwap:
    """A checked ``replace-targets`` frame."""

    servers: list[str]
    #: Servers with a launch now and a new one after: their backends may not stay.
    changed: list[str]
    added: list[str]
    dropped: list[str]
    #: Stems of every named server: the entries this swap owns.
    stems: set[str]
    targets: dict[str, str]
    #: The new list of servers whose idle backend stays, or ``None``: as it was.
    keep_alive: list[str] | None


def _server_names(value: Any) -> bool:
    """Whether *value* is a list of usable server names (an empty list is one)."""
    return isinstance(value, list) and all(
        isinstance(s, str) and s and len(s) <= _RECYCLE_SERVER_NAME_MAX and s.isprintable()
        for s in value
    )


def _checked_target_swap(frame: dict[str, Any]) -> tuple[str, _TargetSwap | None]:
    """``(why the frame is refused, None)``, or ``("", the swap)``.

    Each named server is one of three kinds, and must be what the frame says it is: one
    named in ``added`` is not routed by this daemon now, one named in ``dropped`` is and
    gets no entry, and any other is routed and gets at least one. A frame that disagrees
    with this daemon's own map comes from a gateway with another view of it, and that
    gateway's restart settles both. Every entry must belong to a named server, and every
    new launch must be one the approval store admits, the same filter the gateway runs
    before a spawn's env (``launch_approval.filter_target_env``); the spawn check still
    runs too.

    BLOCKING: reads the approval store.
    """
    servers = frame.get("servers")
    targets = frame.get("targets")
    if not servers or not _server_names(servers):
        return "missing or invalid 'servers'", None
    if not isinstance(targets, dict) or not all(
        isinstance(k, str) and isinstance(v, str) and k.isprintable() and v.isprintable()
        for k, v in targets.items()
    ):
        return "missing or invalid 'targets'", None
    added, dropped = frame.get("added", []), frame.get("dropped", [])
    keep_alive = frame.get("keep_alive")
    for label, names in (("added", added), ("dropped", dropped), ("keep_alive", keep_alive)):
        if names is not None and not _server_names(names):
            return f"invalid {label!r}", None
    added, dropped = added or [], dropped or []
    if set(added) - set(servers) or set(dropped) - set(servers):
        return "'added' or 'dropped' names a server that 'servers' does not", None
    stem = launch_approval.target_stem
    stems = {stem(s) for s in servers}
    for key in targets:
        if (
            not key.startswith("KIROCREW_MCP_TARGET_")
            or launch_approval.target_env_stem(key) not in stems
        ):
            return f"{key!r} is not a target of a named server", None
    routed = set(resolvable_target_stems())
    given = {launch_approval.target_env_stem(k) for k in targets}
    new, gone = {stem(s) for s in added}, {stem(s) for s in dropped}
    for why, found in (
        ("already routed by this daemon", new & routed),
        ("not routed by this daemon", stems - new - routed),
        ("a target for a dropped server", gone & given),
        ("no new target for", stems - gone - given),
    ):
        if found:
            return f"{why}: {', '.join(sorted(found))}", None
    kept, refused = launch_approval.filter_target_env(targets, launch_approval.load_approvals())
    if refused or len(kept) != len(targets):
        return f"not an approved launch: {', '.join(sorted(refused)) or 'unknown'}", None
    names = list(dict.fromkeys(servers))
    return "", _TargetSwap(
        servers=names,
        changed=[s for s in names if s not in added and s not in dropped],
        added=[s for s in names if s in added],
        dropped=[s for s in names if s in dropped],
        stems=stems,
        targets=dict(targets),
        keep_alive=keep_alive,
    )


async def _apply_replace_targets(
    frame: dict[str, Any], writer: asyncio.StreamWriter, pool: BackendPool
) -> dict[str, Any]:
    """Change the named servers' targets in place (the ``replace-targets`` frame).

    The gateway sends it when a server was added to the routed set, left it, or got a
    new launch: those servers' ``KIROCREW_MCP_TARGET_<SERVER>`` entries in this process's
    environment are set or emptied, and their pooled backends drained as
    ``recycle-server`` drains them. The next acquire then spawns the new launch, or finds
    no target for a dropped server. A dropped server takes no new call, from a chat still
    attached to it either (``BackendPool.dropped_servers``); the calls already running keep
    their backend for up to ``DRAIN_DEADLINE_SECS``, and a private one until its chat's turn
    ends. The gateway's own subscriptions on it stop at once
    (``session_describe.close_holders``). Every other server, with its backend, its attached
    stubs and its running calls, is untouched. The answer does not wait for idle backends to
    end: one that ignores SIGTERM would outlast the gateway's wait for it.

    Only the owning gateway or its exec successor may send it, with no fallback to
    the same-uid gate: a daemon that cannot attest its sender refuses it, and the
    gateway then restarts the daemon. SEL-audited both ways.
    """
    peer_pid, refusal = await _owner_sender_refusal(writer)
    swap: _TargetSwap | None = None
    if not refusal:
        refusal, swap = await asyncio.to_thread(_checked_target_swap, frame)
    if swap is not None:
        # A connection-private backend is left alone by a drain and would keep
        # running the old launch for its chat; only a restart ends it. A dropped
        # server's private backend ends with its chat's stub, which the gateway
        # resets once the turn is over.
        names = {n for s in swap.changed for n in (s, mcp_server_alias(s))}
        private = [b for b in list(pool._exclusive.values()) if b.pool_key.server_name in names]
        if private:
            refusal = f"{len(private)} connection-private backend(s) still run the old launch"
    if refusal or swap is None:
        logger.warning("gatewayd: replace-targets refused: %s", refusal)
        facade._audit_replace_targets(peer_pid, [], "denied", refusal)
        return {"type": "replace-targets-rejected", "reason": refusal}
    servers = swap.servers
    # Which sessions' stubs registered for these servers, read from the mount
    # ledger before the swap. An open chat that holds one re-attaches under its
    # old pool key and would keep the old launch, args and env, so the gateway
    # resets exactly those chats. A session whose list overflowed or was
    # evicted cannot prove it holds none, and is named too.
    # The ledger keeps a name cut to its cap, so the match cuts it the same way.
    cap = _identity._MOUNT_NAME_CAP
    names = {n[:cap] for s in servers for n in (s, mcp_server_alias(s))}
    mounted = sorted(k for k, held in _identity._SESSION_MOUNTS.items() if names & set(held))
    unplaced = sorted(
        set(_identity._SESSION_MOUNTS_OVERFLOWED) | set(_identity._SESSION_MOUNTS_EVICTED)
    )
    # Evicted keys are kept up to a bound; past it a session may be forgotten.
    complete = len(_identity._SESSION_MOUNTS_EVICTED) < _identity._MAX_EVICTED_KEYS
    # New entries first, then the stale ones are emptied, never removed: a
    # resolver thread copying ``os.environ`` meanwhile would raise on a key that
    # vanished under it, and ``_target_spec`` already skips an empty value.
    stale = [k for k in os.environ if launch_approval.target_env_stem(k) in swap.stems]
    for key, spec in swap.targets.items():
        os.environ[key] = spec
    # Windows env names are case-insensitive and read back upper-cased, while the
    # args hash in a key is lower-case hex: compare them folded, or the new entry
    # would be emptied under its other spelling.
    fresh = {key.upper() for key in swap.targets}
    for key in stale:
        if key.upper() not in fresh:
            os.environ[key] = ""
    if swap.keep_alive is not None:
        pool.keep_alive_servers = frozenset(swap.keep_alive)
    pool.dropped_servers = (pool.dropped_servers | {mcp_server_alias(s) for s in swap.dropped}) - {
        mcp_server_alias(s) for s in swap.added
    }
    if runtime_fabric_on():
        from kiro_crew.mcp_gateway import gatewayd_fabric  # noqa: PLC0415 -- on only

        gatewayd_fabric.servers_came()
    holders = close_holders(swap.dropped)
    evicted = draining = 0
    for server in servers:
        for name in dict.fromkeys((server, mcp_server_alias(server))):
            drained = await pool.drain_server(name, wait=False)
            evicted += drained.evicted
            draining += drained.draining
    detail = (
        f"evicted={evicted} draining={draining} holders_closed={holders} "
        f"deadline={int(DRAIN_DEADLINE_SECS)}s"
    )
    logger.info("gatewayd: changed the target of %s (%s)", ", ".join(servers), detail)
    facade._audit_replace_targets(peer_pid, servers, "allowed", detail)
    return {
        "type": "targets-replaced",
        "servers": servers,
        "evicted": evicted,
        "draining": draining,
        "mounted": mounted,
        "unplaced": unplaced,
        "complete": complete,
    }


def _apply_set_spawn_capacity(
    frame: dict[str, Any], admission: Optional[Admission]
) -> dict[str, Any]:
    """Move the spawn gate's live capacity for the adaptive controller.

    Replies ``{"type": "spawn-capacity", "capacity": <clamped>, ...}`` with the
    gate's snapshot, or ``spawn-capacity-rejected`` when the frame carries no
    usable integer or this daemon has no admission state. The gate clamps to
    ``[floor, ceiling]``; the reply reports what actually took effect so the
    controller's applied value never drifts from the daemon's.

    Every unusable value earns the typed refusal, ``inf`` and ``-inf`` included:
    ``int()`` raises ``OverflowError`` on those, and an exception here escapes to
    the connection handler, which drops the control connection with no reply of
    either kind -- so the controller learns nothing rather than being told no.
    ``1e400`` is a value ``json.loads`` produces from a well-formed frame, not a
    hostile one.
    """
    if admission is None:
        return {"type": "spawn-capacity-rejected", "reason": "no admission on this daemon"}
    raw = frame.get("capacity")
    if (
        isinstance(raw, bool)
        or not isinstance(raw, (int, float))
        or raw != raw
        or abs(raw) == float("inf")
    ):
        return {"type": "spawn-capacity-rejected", "reason": "missing or invalid capacity"}
    applied = admission.gate.set_capacity(int(raw))
    return {"type": "spawn-capacity", "capacity": applied, **admission.gate.snapshot()}


async def _serve_control_frame(
    register: dict[str, Any],
    writer: asyncio.StreamWriter,
    pool: BackendPool,
    hot_keys: Optional[HotKeyStore] = None,
    *,
    stop_event: Optional[asyncio.Event] = None,
    admission: Optional[Admission] = None,
) -> bool:
    """Answer a one-shot control frame; ``True`` when ``register`` was one.

    The connection that carried it ends once this returns ``True``: every control
    frame is the first and only frame of its own connection.
    """
    # Health-probe short-circuit: any caller can check gatewayd is alive
    # with one round-trip without advertising a PoolKey. GatewayManager
    # uses this to confirm the daemon is serving before returning from
    # ``start()``.
    if register.get("type") == "ping":
        # ``targets`` lets the pinger detect a STALE incumbent before adopting
        # it. Absent on a pre-#6xxx daemon, which the adoption gate treats as
        # unverifiable rather than assuming coverage.
        await _write_json_line(writer, _pong_payload())
        return True

    # Metrics short-circuit: return a point-in-time pool snapshot (backends,
    # sessions, RSS) for the dashboard metrics panel. Read-only, no PoolKey.
    # When prewarming is enabled, fold in the cumulative warm-pool hit tally
    # so the dashboard can show a hit rate; absent (hot_keys is None) the keys
    # simply don't appear and the card omits the metric.
    if register.get("type") == "stats":
        # The backend snapshot walks /proc for each pooled backend's RSS off the
        # event loop. The adaptive controller samples this frame every few seconds
        # and reads only ``admission``, so it asks for ``backends: false`` and the
        # daemon skips that walk. Absent the key the snapshot is included, so every
        # other caller gets it.
        snapshot = await pool.metrics_snapshot_async() if register.get("backends", True) else {}
        if hot_keys is not None:
            snapshot.update(hot_keys.hit_stats())
        # Plain blocking file I/O (≤ ~2 MiB of JSONL under the rotation cap) —
        # off the event loop, or every concurrent gateway task stalls behind a
        # stats poll. Only when the caller wants the counts: the adaptive
        # controller samples this frame every few seconds and reads only
        # ``admission``, so it asks for ``fallbacks: false`` and the daemon skips
        # reading and parsing the whole stub fallback log it would drop. Absent
        # the key the counts are included, so every other caller gets them.
        if register.get("fallbacks", True):
            snapshot["stub_fallbacks"] = await asyncio.to_thread(facade.stub_fallback_counts)
        if admission is not None:
            snapshot["admission"] = admission.snapshot()
        await _write_json_line(writer, {"type": "stats", **snapshot})
        return True

    # Claim-push short-circuit (one-shot control connection from the main
    # gateway process): "session S now owns runtime PID P" — re-target the
    # caller identity of every live stub connection under that PID. This is
    # the event-driven replacement for the stub-side recaller poll, whose
    # bounded budget stranded pool runtimes claimed later than the budget.
    # Trust basis: the owning gateway, or a sender proving it runs outside
    # every agent sandbox (``_control_sender_refusal``), so a claim may REPLACE
    # a stale identity (fixes warm-pool re-claim staleness). Validation +
    # auditing live in ``_apply_claim``.
    if register.get("type") == "claim":
        peer_pid, refusal = await _control_sender_refusal(writer, proof_frame=register)
        if refusal:
            logger.warning("gatewayd: claim refused: %s", refusal)
            _audit_caller_claimed("", "", f"peer:{peer_pid}", "denied", refusal)
            await _write_json_line(writer, {"type": "claim-rejected", "reason": refusal})
            return True
        folder_trusted = False
        if register.get("work_dir"):
            _peer, refusal = await _owner_sender_refusal(writer)
            folder_trusted = not refusal
            if refusal:
                logger.warning("claim folder ignored: %s", refusal)
        await _write_json_line(
            writer, await _apply_claim(register, pool, writer, folder_trusted=folder_trusted)
        )
        return True

    # Agent-binding short-circuit (one-shot control connection from the owning
    # gateway): which agents one session token's stubs run. Unlike a claim it is
    # held to the owner check, because what it decides is whose declared env a
    # private backend is started with. Validation lives in
    # ``_apply_agent_binding``.
    if register.get("type") == "agent-binding":
        await _write_json_line(writer, await _apply_agent_binding(register, writer))
        return True

    # HTTP MCP grants (``mcp_gateway.http_front``) and a session's verdict under the
    # organization's sandbox rule (``mcp_gateway.http_rule``): accepted only from the
    # process the kernel names as this daemon's owner, the gateway that minted
    # the token, not from any same-uid peer the socket admits. A runtime fabric
    # frame: off, none is a control frame, as on main.
    fabric_frames = ("http_grant", "http_revoke", "http_rule", "http_listener")
    if register.get("type") in fabric_frames and runtime_fabric_on():
        from kiro_crew.mcp_gateway import gatewayd_fabric, http_front, http_rule, socketsec

        peer_pid = socketsec.get_peer_pid(writer)
        if register["type"] == "http_listener":
            # The front's listener, when the hand-over at the spawn failed.
            taken = await gatewayd_fabric.take_listener(register, peer_pid, facade._OWNER_PID)
            decision = "denied" if taken["type"] == "http-refused" else "allowed"
            who, why = f"pid:{peer_pid}", str(taken.get("reason") or "")
            facade._audit_front("mcp-gateway.http-listener", decision, who, why)
            await _write_json_line(writer, taken)
            return True
        if register["type"] == "http_rule":
            # It grants nothing, so no grant row is audited.
            ruled = http_rule.apply_rule(register, peer_pid, facade._OWNER_PID)
            await _write_json_line(writer, ruled)
            return True
        if register["type"] == "http_grant":
            prepared = await http_front.prepare_per_chat(register, peer_pid, facade._OWNER_PID)
            answer = http_front.apply_grant(register, peer_pid, facade._OWNER_PID, prepared)
        else:
            answer = http_front.apply_revoke(register, peer_pid, facade._OWNER_PID)
        _audit_http_grant(register, peer_pid, answer)
        await _write_json_line(writer, answer)
        return True

    # Abort-push short-circuit (one-shot control connection from the main
    # gateway process): "cancel all in-flight tool calls for runtime PIDs X"
    # — sends MCP notifications/cancelled to each backend. Backend recycle
    # happens on the subsequent stub disconnect path, not here. Trust basis:
    # the same sender check as Claim.
    if register.get("type") == "abort":
        _peer, refusal = await _control_sender_refusal(writer, proof_frame=register)
        if refusal:
            logger.warning("gatewayd: abort refused: %s", refusal)
            facade._audit_abort_applied([], refusal, "denied")
            await _write_json_line(writer, {"type": "abort-rejected", "reason": refusal})
            return True
        await _write_json_line(writer, await _apply_abort(register, pool))
        return True

    # Spawn-capacity short-circuit (one-shot control connection from the main
    # gateway's adaptive controller): move the daemon-wide spawn gate's live
    # capacity. The gate clamps to its own [floor, ceiling] and never revokes
    # an in-flight spawn, so the worst a value it can USE does is admit fewer;
    # one it cannot use is answered ``spawn-capacity-rejected``, never raised —
    # an exception escaping here drops this connection with no reply at all.
    # Trust basis: same uid-gated 0700 socket as Register/Claim/Abort.
    # Session-open mount check (``acp.mcp_mount_check``): which of one session's
    # broker stubs reached this daemon. Read-only; same uid-gated socket.
    # Resource-subscription holder lookup (``daemon.session_describe``): the
    # Register and initialize of one session's live stub for one server.
    # Read-only; same uid-gated socket.
    if register.get("type") == "describe-session":
        # A server the gateway owns is described only to the owning gateway itself, the
        # one sender whose holder may register it (``owned_targets``).
        from_owner = False
        server = register.get("server")
        if isinstance(server, str) and server in owned_targets.offered_names():
            _peer, owner_refusal = await _owner_sender_refusal(writer)
            from_owner = not owner_refusal
        await _write_json_line(writer, describe_session_reply(register, from_owner=from_owner))
        return True

    if register.get("type") == "session-mounts":
        await _write_json_line(writer, _session_mounts_reply(register))
        return True

    if register.get("type") == "set-spawn-capacity":
        peer_pid, refusal = await _control_sender_refusal(writer)
        if refusal:
            logger.warning("gatewayd: set-spawn-capacity refused: %s", refusal)
            _audit_spawn_capacity(peer_pid, "denied", refusal)
            await _write_json_line(writer, {"type": "spawn-capacity-rejected", "reason": refusal})
            return True
        reply = _apply_set_spawn_capacity(register, admission)
        if reply.get("type") == "spawn-capacity":
            _audit_spawn_capacity(peer_pid, "allowed", f"capacity={reply.get('capacity')}")
        else:
            _audit_spawn_capacity(peer_pid, "denied", str(reply.get("reason", "")))
        await _write_json_line(writer, reply)
        return True

    # Owner-port announce (one-shot control connection from the gateway that
    # owns or adopted this daemon, once its listener is bound): the port pooled
    # control-plane backends are bound to. Only the owner or its exec successor
    # may send it, and an unowned daemon refuses it; the rules and the audit live
    # in ``_apply_owner_port``.
    if register.get("type") == "owner-port":
        await _write_json_line(writer, await _apply_owner_port(register, writer, pool))
        return True

    # Stand-down short-circuit (one-shot control connection from a STARTING
    # gateway): "your baked target map cannot resolve what my config needs --
    # yield the socket". The only frame that ends the daemon, and the mechanism
    # that turns _adoption_drift's warning into an actual repair. Trust
    # basis: the owner check (``_control_sender_refusal``), not the socket
    # gate alone. Validation, the already-covers refusal and auditing live in
    # ``_apply_stand_down``.
    if register.get("type") == "stand-down":
        _peer, refusal = await _control_sender_refusal(writer, allow_orphaned=True)
        if refusal:
            logger.warning("gatewayd: stand-down refused: %s", refusal)
            _audit_stand_down(refusal, "denied")
            await _write_json_line(writer, {"type": "stand-down-rejected", "reason": refusal})
            return True
        await _write_json_line(writer, _apply_stand_down(register, stop_event))
        return True

    # Recycle-server short-circuit (one-shot control connection from
    # ``kirocrew mcp reload <server>``): retire one server's pooled backends so
    # the next acquire boots a fresh process, without cycling the daemon.
    # Trust basis: same uid-gated owner-only socket as Register/Claim/Abort.
    # Validation and auditing live in ``_apply_recycle_server``.
    if register.get("type") == "recycle-server":
        await _write_json_line(writer, await _apply_recycle_server(register, pool))
        return True

    # Replace-targets short-circuit (one-shot control connection from the owning
    # gateway): servers were added, dropped or given a new launch, so their
    # targets are changed and their pools drained instead of the daemon
    # stopping. Trust basis: the strict owner check, no same-uid fallback.
    # Validation and auditing live in ``_apply_replace_targets``.
    if register.get("type") == "replace-targets":
        await _write_json_line(writer, await _apply_replace_targets(register, writer, pool))
        return True

    # App-call short-circuit (one-shot control connection from the dashboard):
    # an embedded MCP App iframe invoking one of its server's app-visible
    # tools. The frame carries only an opaque spool id — the gateway re-reads
    # its own spool record for routing, enforces _meta.ui.visibility, and
    # forwards through the normal stub seam. Trust basis: same uid-gated 0700
    # socket as Register/Claim/Abort. Validation + auditing live in
    # ``app_call.handle_app_call``.
    if register.get("type") == "app-call":
        # circular import: app_call/backend pull gatewayd-adjacent modules, so
        # these stay function-scoped to avoid an import cycle at module load.
        from kiro_crew.mcp_gateway.app_call import _audit, handle_app_call
        from kiro_crew.mcp_gateway.backend import _mcp_apps_enabled

        if not _mcp_apps_enabled():
            # Feature OFF ⇒ byte-identical legacy behavior on EVERY layer: never
            # execute an app-originated tool call, even if a spool capability is
            # still live within its 24h TTL from a window when the flag was on.
            # Audit the denial like every other app-call outcome (same SEL shape
            # as app_call.handle_app_call's allow/deny events).
            _audit(
                "denied",
                "mcp-apps feature disabled",
                spool_id=str(register.get("spool_id") or ""),
                tool=str(register.get("tool") or ""),
            )
            await _write_json_line(
                writer, {"type": "app-call-rejected", "reason": "mcp-apps feature disabled"}
            )
            return True
        await _write_json_line(writer, await handle_app_call(pool, register))
        return True
    return False
