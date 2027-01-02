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
because nothing about the conversation changed; the model is told once that its tool
processes started again (:func:`return_note`). A session that carries a server which may
keep state in its process stays until the idle timeout (:func:`holds_tool_state`).

What hibernation must NOT do is run the session's expiry early. Expiry
(``on_session_expire``: consolidating the transcript into memory) belongs to the
idle timeout the operator set, so a hibernated session's expiry is recorded here
and fired by a later sweep once that timeout has passed, unless the session came
back first (a returning session is live again and on its own clock).
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any, NamedTuple

if TYPE_CHECKING:  # pragma: no cover
    from kiro_crew.session_cleanup import SessionCleanup


class Hibernated(NamedTuple):
    """What a hibernated session's expiry is judged by: ``session_idle_clock.idle_limit``
    reads the mark, so each sweep applies the idle timeout in force then."""

    last_activity: float
    last_turn_automated: bool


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


def holds_tool_state(session: Any) -> bool:
    """Whether *session* carries an MCP server that is not one of Kiro Crew's own.

    Such a server may keep state in its process or per connection (an open page, a
    login, a cursor), which the session's end loses and nothing brings back; Crew's own
    keep theirs on disk. Read from the session's own MCP report, in memory: the servers
    its start was sent, the ones its agent's spec leaves enabled after any narrowing, and
    the ones the engine reported ready. A spec with more servers than the report keeps
    names for counts as holding one.
    """
    from kiro_crew.mcp_cleanup import KIROCREW_BIN_MCP_SERVERS
    from kiro_crew.mcp_utils import mcp_server_alias

    report = session.provider.mcp_session_report()
    if report is None:
        return False
    if report.declared_omitted:
        return True
    said = report.payload() or {}
    names = {*report.declared, *said.get("configured", ()), *said.get("ready", ())}
    crew = {mcp_server_alias(name) for name in KIROCREW_BIN_MCP_SERVERS}
    return any(mcp_server_alias(name) not in crew for name in names)


def keeps_resident(cleanup: SessionCleanup, key: str, session: Any) -> bool:
    """Whether something in memory about *session* rules out an early hibernation.

    An MCP server that may keep state (:func:`holds_tool_state`), or work its end would
    lose (:func:`_holds_work`). The holds that read the disk are :func:`held_on_disk`'s.
    Such a session keeps the ordinary idle timeout and the hold, exactly as without
    hibernation. A turn, and so an open approval, holds the semaphore and is skipped
    before this is asked. An unreadable answer keeps the session resident.
    """
    try:
        if holds_tool_state(session):
            return True
    except Exception:
        cleanup._deps.logger.debug("Hibernation hold probe failed for %s", key, exc_info=True)
        return True
    return _holds_work(cleanup, key, session)


def _holds_work(cleanup: SessionCleanup, key: str, session: Any) -> bool:
    """Whether ending *session* now would lose work nothing brings back.

    Read from memory: background work its harness launched (a backgrounded command or
    Workflow, at any age: the hold window only bounds the ordinary expiry), a KAS
    background job that runs or whose wake is on its way or unread
    (``provider_jobs_held``: the engine ends both with the session) and an armed
    monitor loop bound to its slot. An unreadable answer counts as holding some.
    """
    try:
        if cleanup._harness_background_launch(session) is not None:
            return True
        from kiro_crew import autonudge
        from kiro_crew.agent_sdk.background_tasks import provider_jobs_held

        if provider_jobs_held(getattr(session, "provider", None)):
            return True
        binding = autonudge.binding_key_for(key)
        if binding is not None:
            service = autonudge.get_instance()
            loop = None if service is None else service.get_by_slot(binding)
            # A finished one stays listed; one that does not say counts as armed.
            if loop is not None and getattr(loop, "active", True):
                return True
        return False
    except Exception:
        cleanup._deps.logger.debug("Hibernation hold probe failed for %s", key, exc_info=True)
        return True


def held_on_disk(cleanup: SessionCleanup, sessions: dict[str, Any]) -> frozenset[str]:
    """The keys of *sessions* whose stored facts rule out an early hibernation.

    The session verdict (``fabric_session_verdict.may_hibernate_early``) over
    :func:`resumable` and :func:`workspace_hold`. Both can read a file: call it off the
    event loop, holding no lock. An unreadable answer holds the session.
    """
    from kiro_crew.fabric_session_verdict import SessionFacts, may_hibernate_early

    held = set()
    for key, session in sessions.items():
        try:
            facts = SessionFacts(
                resumable=resumable(cleanup._owner, key, getattr(session, "provider", None)),
                remote_workspace=workspace_hold(key),
            )
            if may_hibernate_early(facts):
                continue
        except Exception:
            cleanup._deps.logger.debug("Hibernation hold probe failed for %s", key, exc_info=True)
        held.add(key)
    return frozenset(held)


async def holds_live_work(sessions: Any, key: str) -> bool:
    """Whether a reset of *key*'s session would end work it holds.

    *sessions* is the gateway's session manager. The idle sweep's questions, asked for a
    session that leaves a shared engine inside its turn (``acp.engine_native_leave``):
    its attached sub-agents and the facts on disk (:func:`held_on_disk`, on a thread)
    first, the ones that await, then :func:`_holds_work` and an injection on its way. Not
    :func:`holds_tool_state`: that turn's re-injection starts the session's MCP servers
    again on either engine. A caller that acts on False with no await in between acts on
    the present. A session the manager does not hold
    cannot be judged, so it counts as busy, and so does one replaced during an await.
    """
    cleanup = sessions._cleanup_boundary()
    if await cleanup._has_attached_subagents(key):
        return True
    session = sessions._sessions.get(key)
    if session is None:
        return True
    if await asyncio.to_thread(held_on_disk, cleanup, {key: session}):
        return True
    if sessions._sessions.get(key) is not session:
        return True
    return _holds_work(cleanup, key, session) or cleanup._injection_pending(key)


def limit_for(
    cleanup: SessionCleanup,
    key: str,
    session: Any,
    full_limit: int,
    now: float | None = None,
    *,
    held: bool = False,
) -> int:
    """The idle seconds after which the sweep ends *session*'s resident copy.

    *held*: :func:`held_on_disk` named it, so it keeps *full_limit*. Reads memory only.
    With *now* (the sweep's scan), the holds are asked only of a session idle past
    the shorter limit at *now*. One that is not is not idle past *full_limit*
    either (its activity under the longer limit is no earlier), so either answer
    judges it the same, and the scan probes nothing for it.
    """
    from kiro_crew.session_idle_clock import hibernate_limit, last_activity

    limit = hibernate_limit(session, full_limit, key=key)
    if limit >= full_limit:
        return limit
    if held:
        return full_limit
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
    passed. Its expiry is due once the idle timeout has (:func:`expire_hibernated`).
    """
    if full_limit <= 0 or cleanup._deps.monotonic() - last_activity > full_limit:
        return False
    cleanup.state.hibernated[key] = Hibernated(
        last_activity, getattr(session, "last_turn_automated", False) is True
    )
    cleanup._deps.logger.info("Idle sweep: hibernating %s (its conversation stays on disk)", key)
    return True


#: Sessions a sweep hibernated whose next prompt has not said so yet, oldest first.
_left_early: dict[str, None] = {}
_LEFT_EARLY_MAX = 4096

_RETURN_NOTE = (
    "[SESSION RESUMED — while this session was idle its tool processes were stopped to "
    "free memory, and they have started again. Anything a tool kept only in its own "
    "process (a shell's variables or directory, an open page, a login, loaded data) is "
    "gone; the conversation and the files on disk are unchanged. Set such state up again "
    "before relying on it.]\n\n"
)


def note_left_early(key: str) -> None:
    """Record that a sweep hibernated *key*, so its return says so once."""
    from kiro_crew.messaging.link import canonical_key

    key = canonical_key(key)
    if len(_left_early) >= _LEFT_EARLY_MAX:
        _left_early.pop(next(iter(_left_early)))
    _left_early[key] = None


def return_note(session_key: str | None, *, has_history: bool) -> str:
    """The line the first prompt after *session_key*'s hibernation carries, else ``""``.

    With the runtime fabric off no session hibernates, so its tools live until the idle
    timeout. A session that starts with no history of its own (*has_history* false: a new
    conversation under the key) had no tools to lose, so its record is dropped unsaid.
    """
    from kiro_crew.messaging.link import canonical_key

    key = canonical_key(session_key or "")
    if key not in _left_early:
        return ""
    del _left_early[key]
    return _RETURN_NOTE if has_history else ""


async def expire_hibernated(
    cleanup: SessionCleanup, now: float, timeout_secs: int, automated_timeout_secs: int
) -> None:
    """Fire the expiry of every hibernated session whose idle timeout has passed.

    The timeout is the one this sweep runs with, as for a resident session.
    A key that is live again came back before its timeout and is dropped: its
    own idle clock decides from here. One a turn was admitted onto is on its way back, so
    it waits for a later sweep. Never raises.
    """
    hibernated = cleanup.state.hibernated
    if not hibernated:
        return
    from kiro_crew.messaging.link import canonical_key
    from kiro_crew.session_idle_clock import idle_limit, turn_waiting

    live = cleanup._owner._sessions
    for key, left in list(hibernated.items()):
        if key in live:
            hibernated.pop(key, None)
            continue
        if now - left.last_activity < idle_limit(left, timeout_secs, automated_timeout_secs):
            continue
        if turn_waiting(cleanup._owner, key):
            continue
        hibernated.pop(key, None)
        # Past the ordinary timeout its tools would have ended with the fabric off too.
        _left_early.pop(canonical_key(key), None)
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


def runtime_of(session: Any) -> object | None:
    """The runtime *session* holds its lease on, or None when it names none."""
    provider = getattr(session, "provider", None)
    client = getattr(provider, "_client", None)
    return getattr(provider if client is None else client, "_runtime", None)


def recheck_activity(session: Any, limit: int, stamp: float | None, cotenant_ended: bool) -> float:
    """The idle clock the sweep re-reads for *session* before it acts.

    Ending one tenant of a shared process makes the engine send frames to the
    tenants beside it, which stamp them as active; read live, every co-tenant the
    scan found expired was then left running, one hibernation per sweep (a test
    host: "4 checked, 4 expired", one hibernated). So once this sweep has
    ended a tenant of its shared process (*cotenant_ended*), *session* is re-read
    with the frame stamp its scan saw; frames on any other process are its own. A
    turn still counts: it moves ``last_used`` and takes the semaphore, both read live.
    """
    from kiro_crew.session_idle_clock import last_activity

    if not (cotenant_ended and on_shared_process(session)):
        return last_activity(session, limit)
    if stamp is None:
        return float(session.last_used)
    return max(session.last_used, min(stamp, session.last_used + limit))
