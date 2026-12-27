"""A live session under a job's key that runs another agent than the fire dispatches."""

from __future__ import annotations

import logging
from typing import Any

from kiro_crew.agent_sdk.background_tasks import provider_running_jobs
from kiro_crew.agent_sdk.spec_hooks_reproject import live_session_entry
from kiro_crew.kas_record_retirement import reset_cron_session
from kiro_crew.session_background_hold import background_hold_secs
from kiro_crew.session_parts.provider_probes import _provider_background_launch

logger = logging.getLogger("kiro_crew.cron")


class ForeignSessionClaimed(RuntimeError):
    """The job's claim kept getting a session of another agent; its text is the reason to show."""

    #: Read by ``acp_error_is_transient``: deferred, never retried on its wording.
    transient = False


def _runs_background_work(sessions: Any, key: str) -> bool:
    """Whether a KAS job runs on *key*'s session, or its harness launched work lately.

    Claude Code never reports that such work ended, so a launch counts for the hold the
    idle sweep gives it.
    """
    provider = sessions.get_provider(key)
    launch = _provider_background_launch(provider)
    return provider_running_jobs(provider) > 0 or (
        launch is not None and launch[0] <= background_hold_secs(sessions._cfg)
    )


async def end_idle_foreign_session(
    gateway: Any, job: Any, key: str, agent: str | None, live_agent: str, *, retain: bool = True
) -> str:
    """End *key*'s idle session under *live_agent*; ``""`` when the fire may go on as *agent*.

    An agent picked in the job's chat leaves such a session, and so does a changed job
    agent. It is ended as a finished run's session is. While sub-agent work, an
    injection, a turn or background work runs on it, it is kept, and the answer is
    the reason to show for the deferred fire. With *retain*, a deadline that lands in
    here keeps the run as never started, as at the fire-time gate, so a one-shot stays due.
    """
    sessions = gateway.sessions
    # Before any await: the chat can replace the session while the work is probed.
    entry = live_session_entry(sessions, key)
    never_started = job.run_never_started
    job.run_never_started = retain or never_started
    failed = False
    if not await gateway._cron_key_work_pending(key):
        try:
            await reset_cron_session(
                sessions,
                key,
                expect_session=entry,
                skip_if_busy=True,
                skip_if_injecting=True,
                # Read in the pop's lock hold, as the chat's own agent switch does.
                refuse_if=lambda: _runs_background_work(sessions, key),
            )
        except Exception:  # noqa: BLE001 - the read below says whether the session is gone
            failed = True
            logger.warning(
                "Cron '%s': ending the session of %s failed", job.name, key, exc_info=True
            )
        # Asked again, not taken from the reset: the chat can start a session meanwhile.
        if gateway._retained_session_agent_mismatch(job, key, agent) is None:
            logger.info(
                "Cron '%s': ended the idle session under agent %r to run as %r",
                job.name,
                live_agent,
                agent or "",
            )
            job.run_never_started = never_started
            return ""
    if failed:
        return (
            f"the agent was changed: the session the job's chat has as {live_agent!r} could not be "
            f"closed, so this run did not start as {agent or ''!r}. The job tries again at its "
            "next time; if this keeps happening, restart Kiro Crew"
        )
    return (
        f"the agent was changed: the job's chat is still working as {live_agent!r}, so this run "
        f"did not start as {agent or ''!r}. The job runs again at its next time after that work "
        "ends; to run it sooner, stop the work in the job's chat"
    )


async def claim_is_own(
    gateway: Any,
    job: Any,
    key: str,
    agent: str | None,
    claimed: tuple[Any, bool, bool],
    *,
    last: bool,
) -> bool:
    """Whether the session the job just *claimed* runs *agent*; False to claim once more.

    A claim takes whatever session is live under the key, so one the job's chat started
    since the guard before the run would run the job as the chat's agent. It is given
    back as the chat left it and ended if idle. Kept, or met again on the *last* claim,
    it raises :class:`ForeignSessionClaimed`. A session of the job's own is answered
    without suspending, so the caller's claim token is still minted at its claim.
    """
    live_agent = gateway._retained_session_agent_mismatch(job, key, agent)
    if live_agent is None:
        return True
    sessions = gateway.sessions
    client, is_new, resumed = claimed
    if is_new:
        sessions.rearm_first_turn(key, client, resumed=resumed)
    sessions.release(key)
    # Not retained: an earlier step or attempt of this run may have run.
    reason = await end_idle_foreign_session(gateway, job, key, agent, live_agent, retain=False)
    if last and not reason:
        reason = (
            f"the agent was changed: the job's chat kept starting a session as {live_agent!r} "
            f"while this run was starting, so it did not start as {agent or ''!r}. The job runs "
            "again at its next time"
        )
    if reason:
        raise ForeignSessionClaimed(reason)
    return False
