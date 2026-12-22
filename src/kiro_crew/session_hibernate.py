"""Idle hibernation: a session leaves its process before its idle timeout.

The idle sweep (``session_cleanup._expire_idle``) ends a resumable KAS session's
resident copy once it has been idle past ``session_idle_clock.hibernate_limit``
(3,600 s for a person's or an app's session; for a background one 1,800 s on a shared
process, and on a process of its own 60 s after an automated turn or 300 s for a kept
sub-agent; never past the idle timeout already in force). A session no later start can
resume (:func:`resumable`) keeps that timeout. The end is the ordinary
``reset``: on a shared process it evicts the session with ``session/close`` and
returns its lease (the process dies with its last holder), on a process of its
own it ends the process. The conversation stays on disk, and the next message
reaches it through the usual resume: the session map still names the session
id, so the start loads it (``session/load``). Nothing is shown to the person,
because nothing about the conversation changed.

What hibernation must NOT do is run the session's expiry early. Expiry
(``on_session_expire``: consolidating the transcript into memory) belongs to the
idle timeout the operator set, so a hibernated session's expiry is recorded here
and fired by a later sweep once that timeout has passed, unless the session came
back first (a returning session is live again and on its own clock).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:  # pragma: no cover
    from kiro_crew.session_cleanup import SessionCleanup


def workspace_hold(session_key: str) -> bool:
    """Whether the session under *session_key* is bound to a remote workspace.

    A remote session's runtime holds its guest worker, relay and Git proxy, and
    ending the runtime stops them and every command the worker still runs
    (``AcpRuntime._close_remote_workspace``), so such a session keeps the ordinary
    idle timeout, as every chat does with the runtime fabric off. Bound means its
    runtime works in a remote workspace now
    (``session_environment.remote_workspace_for``) or its durable choice names a
    profile (``session_environment.session_runs_remotely``; never while Session
    Environments are off). The choice is read only for a session whose bound marker
    remains (``SessionEnvironmentChoices.may_be_bound``, a stat): every row is
    written after its marker, so a session without one was never bound, and the
    sweep reads no choices store for it. A session whose marker remains counts as
    bound when the store cannot be read; a never-bound session is local either way.
    """
    from kiro_crew.coder.session_launch import SessionEnvironmentChoices
    from kiro_crew.session_environment import (
        choices_path,
        remote_workspace_for,
        session_environments_enabled,
        session_runs_remotely,
    )

    if remote_workspace_for(session_key) is not None:
        return True
    if not session_environments_enabled():
        return False
    if not SessionEnvironmentChoices(choices_path()).may_be_bound(session_key):
        return False
    return session_runs_remotely(session_key)


def resumable(owner: Any, key: str, provider: Any) -> bool:
    """Whether a later start loads the conversation of *key* back (``session/load``).

    Never for an incognito or temporary session, which has nothing to load, nor for a
    stateless key (a side chat, a reply thread, a cron run, a sub-agent run:
    ``session_parts.policy``), whose next start skips the resume, unless the key is
    continuable (a sub-agent kept for ``spawn_continue``). The same rule as the
    allocator's own (``get_or_create``). Ending such a session early would lose what it
    was told and what it read.
    """
    from kiro_crew.session import _stateless_keys
    from kiro_crew.session_parts.policy import _STATELESS_PREFIXES

    if getattr(provider, "memory_mode", None) != "persistent":
        return False
    stateless = key in _stateless_keys() or key.startswith(_STATELESS_PREFIXES)
    return not stateless or owner._is_continuable_key(key) is True


def keeps_resident(cleanup: SessionCleanup, key: str, session: Any) -> bool:
    """Whether something about *session* rules out an early hibernation.

    All read synchronously: background work its harness launched (a backgrounded
    command or Workflow, at any age: the hold window only bounds the ordinary
    expiry), an armed monitor loop bound to its slot, and the session verdict
    (``fabric_session_verdict.may_hibernate_early``) over :func:`resumable` and
    :func:`workspace_hold`, asked last: the only one that reads the disk. Such a
    session keeps the ordinary idle timeout and the hold, exactly as without
    hibernation. A turn, and so an open approval, holds the semaphore and is skipped
    before this is asked. An unreadable answer keeps the session resident.
    """
    try:
        if cleanup._harness_background_launch(session) is not None:
            return True
        from kiro_crew import autonudge

        binding = autonudge.binding_key_for(key)
        if binding is not None:
            service = autonudge.get_instance()
            if service is not None and service.get_by_slot(binding) is not None:
                return True
        from kiro_crew.fabric_session_verdict import SessionFacts, may_hibernate_early

        facts = SessionFacts(
            resumable=resumable(cleanup._owner, key, getattr(session, "provider", None)),
            remote_workspace=workspace_hold(key),
        )
        return not may_hibernate_early(facts)
    except Exception:
        cleanup._deps.logger.debug("Hibernation hold probe failed for %s", key, exc_info=True)
        return True


async def holds_live_work(sessions: Any, key: str) -> bool:
    """Whether a reset of *key*'s session would end work it holds.

    *sessions* is the gateway's session manager. The idle sweep's own three questions,
    asked for a session that leaves a shared engine inside its turn
    (``acp.engine_native_leave``): its attached sub-agents first, the only one that
    awaits, then :func:`keeps_resident` and an injection on its way. A caller that acts
    on False with no await in between acts on the present. A session the manager does
    not hold cannot be judged, so it counts as busy.
    """
    cleanup = sessions._cleanup_boundary()
    if await cleanup._has_attached_subagents(key):
        return True
    session = sessions._sessions.get(key)
    if session is None:
        return True
    return keeps_resident(cleanup, key, session) or cleanup._injection_pending(key)


def limit_for(
    cleanup: SessionCleanup, key: str, session: Any, full_limit: int, now: float | None = None
) -> int:
    """The idle seconds after which the sweep ends *session*'s resident copy.

    With *now* (the sweep's scan), the holds are asked only of a session idle past
    the shorter limit at *now*. One that is not is not idle past *full_limit*
    either (its activity under the longer limit is no earlier), so either answer
    judges it the same, and the scan probes nothing for it.
    """
    from kiro_crew.session_idle_clock import hibernate_limit, last_activity

    limit = hibernate_limit(session, full_limit, key=key)
    if limit >= full_limit:
        return limit
    if now is not None and now - last_activity(session, limit) <= limit:
        return limit
    if keeps_resident(cleanup, key, session):
        return full_limit
    return limit


def defer_expiry(
    cleanup: SessionCleanup, key: str, session: Any, full_limit: int, last_activity: float
) -> bool:
    """Whether this sweep's reset of *key* is a hibernation, recording its expiry.

    A hibernation is a reset before *full_limit* (the ordinary idle timeout) has
    passed. Its expiry is due at ``last_activity + full_limit``.
    """
    if full_limit <= 0 or cleanup._deps.monotonic() - last_activity > full_limit:
        return False
    cleanup.state.hibernated[key] = last_activity + full_limit
    cleanup._deps.logger.info("Idle sweep: hibernating %s (its conversation stays on disk)", key)
    return True


async def expire_hibernated(cleanup: SessionCleanup, now: float) -> None:
    """Fire the expiry of every hibernated session whose idle timeout has passed.

    A key that is live again came back before its timeout and is dropped: its
    own idle clock decides from here. Never raises.
    """
    hibernated = cleanup.state.hibernated
    if not hibernated:
        return
    live = cleanup._owner._sessions
    for key, due in list(hibernated.items()):
        if key in live:
            hibernated.pop(key, None)
            continue
        if now < due:
            continue
        hibernated.pop(key, None)
        callback = cleanup._owner.on_session_expire
        if not callback:
            continue
        try:
            cleanup._deps.sel_factory().log_api_access(
                caller="session_manager",
                operation="consolidate_session_expire",
                outcome="allowed",
                source="idle_sweep_hibernated",
                resources=key,
            )
            callback(key)
        except Exception:
            cleanup._deps.logger.debug(
                "on_session_expire (or SEL) failed for hibernated %s", key, exc_info=True
            )


def scan_stamp(session: Any) -> float | None:
    """The backend frame stamp *session* had when the sweep's scan judged it."""
    at = getattr(getattr(session, "provider", None), "session_activity_at", None)
    return float(at) if isinstance(at, (int, float)) and not isinstance(at, bool) else None


def on_shared_process(session: Any) -> bool:
    """Whether *session* is a tenant of a process other chats share."""
    from kiro_crew.runtime_ownership import is_shared_chat_runtime

    return is_shared_chat_runtime(getattr(session, "provider", None))


def recheck_activity(session: Any, limit: int, stamp: float | None, cotenant_ended: bool) -> float:
    """The idle clock the sweep re-reads for *session* before it acts.

    Ending one tenant of a shared process makes the engine send frames to the
    tenants beside it, which stamp them as active; read live, every co-tenant the
    scan found expired was then left running, one hibernation per sweep (a test
    host: "4 checked, 4 expired", one hibernated). So once this sweep has
    ended a tenant of a shared process (*cotenant_ended*), a tenant of a shared
    process is re-read with the frame stamp its scan saw. A turn still counts: it
    moves ``last_used`` and takes the semaphore, both read live.
    """
    from kiro_crew.session_idle_clock import last_activity

    if not (cotenant_ended and on_shared_process(session)):
        return last_activity(session, limit)
    if stamp is None:
        return float(session.last_used)
    return max(session.last_used, min(stamp, session.last_used + limit))
