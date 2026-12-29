"""``!jobs``: list and stop a native Slack thread's KAS background jobs from the thread.

A native Slack thread's session runs long calls as background jobs (``acp.kas_background_jobs``). Only the model could see
or stop them there; this gives the people in the thread the same controls a dashboard
chat has:

* ``!jobs`` lists the thread's jobs (running first);
* ``!jobs stop <id>`` stops one running job;
* ``!jobs stop all`` stops every running job.

A stop is KAS's own ``_kiro/job/cancel``, sent through
``agent_sdk.background_settle.stop_running``, so KAS records it as a person's stop.
The dispatcher in :mod:`kiro_crew.slack.handler_runtime.commands` admits exactly the
people it admits to ``!stop`` (the owner, an allowed user, and a shared user on a
session that is not a code channel's), because a person who may stop the thread's
turn may stop the jobs that turn started, and nobody else. A thread linked to a
dashboard chat, or whose session started with jobs off, is told so and nothing runs.

Job descriptions are the commands the model ran; each one is redacted against what
Slack renders, its markup is made literal, and the whole reply passes the same
display-form redaction before it is posted.
"""

from __future__ import annotations

from typing import Any

from kiro_crew.agent_sdk import background_settle
from kiro_crew.agent_sdk import background_tasks as bt

#: Most ended jobs one ``!jobs`` reply lists; the rest are counted. Every running job
#: is listed, so each one's id is there for ``!jobs stop <id>``.
LIST_MAX = 15
#: Longest description shown per job.
_DESCRIPTION_MAX = 120

USAGE = "Usage: `!jobs` to list, `!jobs stop &lt;id&gt;` or `!jobs stop all` to stop."
LINKED_TEXT = (
    "This thread runs on a dashboard chat: its background jobs are in that chat's "
    "Background tasks panel."
)
NONE_TEXT = "This thread has no background jobs."
NO_RUNNING_TEXT = "No background job is running in this thread."


def slack_display(text: str) -> str:
    """*text* redacted against what Slack renders (``messaging.renderer.display_safe_for``,
    so a key split by emphasis or a link is caught), less its ``@`` defang.
    The active platform policy's credential patterns apply (``redact_via_context``).

    Every piece this command interpolates escapes ``<``, ``>`` and ``&``, so no
    ``<!channel>`` or ``<@user>`` survives to ping anyone, and a bare ``@`` does not
    ping from a bot message. The defang's zero-width space would instead split a
    command's ``user@host`` once ``one_line`` makes it a space.
    """
    from kiro_crew.messaging.renderer import display_safe_for
    from kiro_crew.platform.context import redact_via_context
    from kiro_crew.slack.transport import SLACK_CAPABILITIES

    shown = display_safe_for(text, SLACK_CAPABILITIES, redactor=redact_via_context)
    return shown.replace("@\u200b", "@")


def _slack_safe(text: str) -> str:
    """*text* as one plain line (:func:`slack_display`), shown as inline code so its
    markup characters stay literal."""
    clean = bt.one_line(slack_display(text), _DESCRIPTION_MAX)
    # Inside inline code Slack shows `_ * ~` as typed, so a command reads as it ran;
    # only a backtick, which would end the code span, is changed.
    clean = clean.replace("`", "'").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    return f"`{clean}`"


def _id_safe(job_id: str) -> str:
    """A job id as ``!jobs stop`` takes it back: only Slack's three control characters
    escaped, inside inline code (ids are ``bt.plain_id`` already)."""
    return job_id.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace("`", "'")


def _line(task: bt.BackgroundTask) -> str:
    status = bt.STATUS_RUNNING if task.status == bt.STATUS_LAUNCHED else task.status
    what = _slack_safe(task.description) if task.description else "(no description)"
    return f"• `{_id_safe(task.id)}` {status.replace('_', ' ')}: {what}"


def _listing(tasks: list[bt.BackgroundTask]) -> str:
    if not tasks:
        return NONE_TEXT
    # Running first, then the ended ones; each newest first, as the store keeps them.
    live = [t for t in tasks if t.live]
    ended = [t for t in tasks if not t.live]
    lines = ["Background jobs in this thread:", *(_line(t) for t in live + ended[:LIST_MAX])]
    if len(ended) > LIST_MAX:
        lines.append(f"…and {len(ended) - LIST_MAX} more.")
    if any(t.live for t in tasks):
        lines.append("Stop one with `!jobs stop &lt;id&gt;`, or all with `!jobs stop all`.")
    return "\n".join(lines)


def _outcome(results: dict[str, str]) -> str:
    """The audit word of a stop: ``stopped`` when the engine confirmed one,
    ``stop_refused`` when it refused one and confirmed none, else ``stop_unconfirmed``."""
    ends = set(results.values())
    if ends & {"confirmed", "left_running"}:
        return "stopped"
    return "stop_refused" if "refused" in ends else "stop_unconfirmed"


def _stopped_text(
    tasks: list[bt.BackgroundTask], results: dict[str, str], left: dict[str, dict[str, Any]]
) -> str:
    """The reply to a stop: the jobs it asked, grouped by how each stop ended, each by its
    id (two jobs can run the same command) and its description."""
    by_id = {t.id: t for t in tasks}

    def named(end: str, *, unchecked: bool = False) -> list[str]:
        out = []
        for job_id, got in results.items():
            if got != end:
                continue
            detail = left.get(job_id, {})
            if end == "left_running" and bool(detail.get("left_unchecked")) != unchecked:
                continue
            task = by_id.get(job_id)
            what = _slack_safe(task.description) if task and task.description else ""
            label = f"`{_id_safe(job_id)}`" + (f" {what}" if what else "")
            if processes := detail.get("left_running"):
                pids = ", ".join(f"pid {p['pid']}" for p in processes)
                more = detail["left_running_total"] - len(processes)
                if more > 0:
                    pids += f", +{more}"
                label += f" ({pids})"
            out.append(label)
        return out

    parts = []
    if done := named("confirmed"):
        parts.append(f"⏹ Stopped {len(done)} background job(s): {', '.join(done)}.")
    if survivors := named("left_running"):
        parts.append(
            f"⏹ Stopped {len(survivors)} background job(s), but they may have left processes "
            f"running in a session of their own: {', '.join(survivors)}."
        )
    if unchecked := named("left_running", unchecked=True):
        parts.append(
            f"⏹ Stopped {len(unchecked)} background job(s), but Kiro Crew could not check "
            f"whether they left a process running: {', '.join(unchecked)}."
        )
    if refused := named("refused"):
        parts.append(
            f"The engine refused to stop {len(refused)} background job(s): {', '.join(refused)}."
        )
    if pending := named("unanswered"):
        parts.append(
            f"Asked to stop {len(pending)} background job(s), but the engine did not "
            f"confirm it yet: {', '.join(pending)}."
        )
    return " ".join(parts) or NO_RUNNING_TEXT


async def handle(args: str, *, sessions: Any, session_key: str, linked: bool) -> tuple[str, str]:
    """:func:`_handle`, its reply passed through the display-form redaction once more."""
    reply, outcome = await _handle(args, sessions=sessions, session_key=session_key, linked=linked)
    return slack_display(reply), outcome


async def _handle(args: str, *, sessions: Any, session_key: str, linked: bool) -> tuple[str, str]:
    """``(reply, outcome)`` for ``!jobs <args>`` in the thread whose session is *session_key*.

    *linked*: the thread runs on another session (a dashboard chat's), whose jobs this
    command does not reach. *outcome* is the audit word: ``listed``, ``stopped``,
    ``stop_refused``, ``stop_unconfirmed``, ``not_running``, ``no_jobs``, ``linked``, ``usage``.
    """
    words = args.split()
    if words and (words[0].lower() != "stop" or len(words) != 2):
        return USAGE, "usage"
    if linked:
        return LINKED_TEXT, "linked"
    provider = sessions.get_provider(session_key) if sessions is not None else None
    session_id = bt.provider_session(provider)[0] if provider is not None else ""
    if not session_id or not bt.provider_jobs_on(provider):
        return NONE_TEXT, "no_jobs"
    tasks = bt.STORE.tasks(session_id)
    if not words:
        return _listing(tasks), "listed"
    target = words[1]
    left: dict[str, dict[str, Any]] = {}
    if target.lower() == "all":
        if not bt.STORE.running(session_id):
            return NO_RUNNING_TEXT, "not_running"
        results: dict[str, str] = {}
        await background_settle.stop_running(provider, "", reason=None, results=results, left=left)
        return _stopped_text(tasks, results, left), _outcome(results)
    task = next((t for t in tasks if t.id == target), None)
    if task is None:
        return f"No background job `{_id_safe(target)}` in this thread.", "not_running"
    if task.status != bt.STATUS_RUNNING:
        return f"Background job `{_id_safe(target)}` is not running.", "not_running"
    one: dict[str, str] = {}
    await background_settle.stop_running(
        provider, "", reason=None, only=task.id, results=one, left=left
    )
    return _stopped_text(tasks, one, left), _outcome(one)
