"""One bell note naming the scheduled jobs whose MCP servers or sign-ins are missing.

``cron_service.mcp_check`` names what each job's agent lacks. At the first gateway
start on a new build (``restart_resume.running_build``, recorded in
``cron-mcp-check.json`` once the start has settled the note), this checks every
enabled job and keeps one keyed ``system.cron`` note naming them, so the person
hears of it before those runs. A paused job has no next run and is left out.

The note records the job ids it names and a sha256 digest of each server name
(``_cron_mcp_check``). A start on the same build rings nothing new: it only drops
what is back from the stored note, quietly, and removes the note once nothing it
names is missing. A start that cannot read the cron store, or any source the
check reads, changes no note and records no build, so the next start checks again. A new build stores its note
under a build-specific key, then removes the earlier note, so a failed write keeps
the earlier warning and a successful write rings.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from typing import Any

from kiro_crew.cron_service.mcp_check import McpCheck, MissingServer, missing_mcp_servers
from kiro_crew.notifications.bus import _MAX_BODY_LEN, NotificationPayload

logger = logging.getLogger(__name__)

CHANNEL = "system.cron"
SOURCE = "system"
#: Base key for this source's build-keyed note.
KEY = "cron-mcp-check"
#: The note field that records which jobs and servers it names.
NOTE_KEY = "_cron_mcp_check"
#: The data-home file holding the build the last start-time check ran on.
MARKER = "cron-mcp-check.json"
SCHEDULE_URL = "/schedule"
#: Jobs the note body lists by name; the rest are counted.
_LISTED_JOBS = 10
#: Servers each listed job names; the rest are counted.
_LISTED_SERVERS = 4
# The body keeps each listed job and server whole: a cut can leave part of a
# token that the bell's redaction then fails to match. A line that would put the
# body over the bell's limit is counted instead, including data hand-edited past
# the save caps.

#: job id -> (job name, what it lacks)
Found = dict[str, tuple[str, list[MissingServer]]]
#: job id -> ordered [server-name digest, reason] pairs stored on the note
Record = dict[str, list[list[str]]]


def _digest(name: str) -> str:
    """Return the sha256 digest stored for a server name."""
    return hashlib.sha256(name.encode("utf-8", "surrogatepass")).hexdigest()


class NoteNotSaved(RuntimeError):
    """The bell change was not stored."""


def _marker_path() -> Any:
    from kiro_crew.config.paths import config_dir

    return config_dir() / MARKER


def _read_build() -> str:
    try:
        data = json.loads(_marker_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    build = data.get("build") if isinstance(data, dict) else None
    return build if isinstance(build, str) else ""


def _write_build(build: str) -> None:
    from kiro_crew.atomic_write import atomic_write

    atomic_write(_marker_path(), json.dumps({"build": build}) + "\n")


def check_jobs(jobs: list[Any], check: McpCheck | None = None) -> Found:
    """What each enabled agent job lacks, for the jobs that lack something. BLOCKING."""
    check = check or McpCheck()
    found: Found = {}
    for job in jobs:
        if not job.enabled:
            continue
        missing = missing_mcp_servers(job, check)
        if missing:
            found[job.id] = (job.name, missing)
    return found


def _stored(state: Any) -> list[dict]:
    return [
        n
        for n in getattr(state, "_notification_log", ())
        if n.get("source") == SOURCE
        and isinstance(n.get("key"), str)
        and (n["key"] == KEY or n["key"].startswith(KEY + ":"))
    ]


def _record_of(note: dict) -> Record:
    record = note.get(NOTE_KEY)
    jobs = record.get("jobs") if isinstance(record, dict) else None
    if not isinstance(jobs, dict):
        return {}
    parsed: Record = {}
    for jid, servers in jobs.items():
        if not isinstance(jid, str) or not isinstance(servers, list):
            continue
        parsed[jid] = [
            item.copy()
            for item in servers
            if isinstance(item, list)
            and len(item) == 2
            and all(isinstance(field, str) for field in item)
        ]
    return parsed


def _record(found: Found) -> Record:
    return {
        jid: [[_digest(m.server), m.reason] for m in missing]
        for jid, (_name, missing) in found.items()
    }


def _describe(missing: list[MissingServer]) -> str:
    parts = [f"{item.server} ({item.reason})" for item in missing[:_LISTED_SERVERS]]
    if len(missing) > _LISTED_SERVERS:
        parts.append(f"and {len(missing) - _LISTED_SERVERS} more")
    return ", ".join(parts)


def _body(found: Found) -> str:
    closing = (
        "Fix them on the MCP Servers or Connections page before these jobs run again. "
        "Each job's row on the Schedule page shows what it lacks."
    )
    lines: list[str] = []
    for name, missing in sorted(found.values(), key=lambda item: item[0]):
        if len(lines) == _LISTED_JOBS:
            break
        line = f"- **{name}**: {_describe(missing)}"
        candidate = [*lines, line]
        omitted = len(found) - len(candidate)
        if omitted:
            candidate.append(f"- and {omitted} more")
        candidate.extend(("", closing))
        if len("\n".join(candidate)) <= _MAX_BODY_LEN:
            lines.append(line)

    omitted = len(found) - len(lines)
    if omitted:
        lines.append(f"- and {omitted} more")
    lines.extend(("", closing))
    return "\n".join(lines)


def _payload(found: Found, key: str = KEY) -> NotificationPayload:
    title = (
        "A scheduled job is missing MCP servers"
        if len(found) == 1
        else "Scheduled jobs are missing MCP servers"
    )
    payload = NotificationPayload(
        source=SOURCE,
        channel=CHANNEL,
        priority="default",
        kind="cron",
        title=title,
        body=_body(found),
        url=SCHEDULE_URL,
        key=key,
    )
    payload.validate()
    return payload


async def _dismiss(state: Any, key: str, which: str) -> None:
    _removed, persisted = await state.dismiss_notification(source=SOURCE, key=key)
    if not persisted:
        raise NoteNotSaved(f"could not remove the {which} note")


async def _push(state: Any, found: Found, payload: NotificationPayload) -> bool:
    note = state.notification_bus.push(payload)
    # The record is attached after push() has scrubbed the note's own fields, so it
    # holds no typed text: only server-name digests and McpCheck's fixed reasons.
    # Set before any await: the keyed write copies the note when it runs, so the
    # record is stored with it and a restart compares against it.
    note[NOTE_KEY] = {"jobs": _record(found)}
    # Read before any await: a later note replaces the state-wide future.
    persisted = getattr(state, "last_notification_persist", None)
    if persisted is not None and not await persisted:
        raise NoteNotSaved("the note was not stored")
    return True


async def ring(state: Any, found: Found, build: str) -> bool:
    """Keep the note for *found*, ringing when it names something new. True when pushed."""
    stored = _stored(state)
    if not found:
        for note in stored:
            await _dismiss(state, note["key"], "resolved")
        return False
    if stored and _record_of(stored[-1]) == _record(found):
        for note in stored[:-1]:
            await _dismiss(state, note["key"], "earlier")
        return False
    key = f"{KEY}:{build}"
    payload = _payload(found, key)
    pushed = await _push(state, found, payload)
    for note in stored:
        if note["key"] != key:
            await _dismiss(state, note["key"], "earlier")
    return pushed


async def narrow(state: Any, found: Found) -> None:
    """Keep in the stored note only what *found* names; remove the note when nothing is left."""
    stored = _stored(state)
    if not stored:
        return
    current = stored[-1]
    key = current["key"]
    named = _record_of(current)
    kept: Found = {}
    for jid, servers in named.items():
        name, missing = found.get(jid, ("", []))
        named_digests = {digest for digest, _reason in servers}
        still = [m for m in missing if _digest(m.server) in named_digests]
        if still:
            kept[jid] = (name, still)
    if _record(kept) == named:
        return
    if not kept:
        await _dismiss(state, key, "resolved")
        return
    # Same key and priority: the narrowed note replaces the old one quietly.
    await _push(state, kept, _payload(kept, key))


async def publish_at_start(state: Any, cron_svc: Any) -> bool:
    """Check every enabled job on a new build; on the same build only narrow. True when rung."""
    from kiro_crew.cron_service.store import CronStoreUnreadable
    from kiro_crew.dashboard.restart_resume import running_build

    # Off the loop: an uncached build runs ``git rev-parse`` in a source checkout.
    build = await asyncio.to_thread(running_build)
    last = await asyncio.to_thread(_read_build)
    jobs = await cron_svc.list_jobs_async(include_disabled=True)
    try:
        # An unreadable store loads as an empty job list without raising.
        cron_svc.raise_if_store_unreadable()
    except CronStoreUnreadable:
        logger.warning("cron MCP check note: cron store unreadable; leaving note unchanged")
        return False
    check = McpCheck()
    found = await asyncio.to_thread(check_jobs, jobs, check)
    if check.unread:
        logger.warning("cron MCP check note: source read failed; leaving note unchanged")
        return False
    try:
        if last == build:
            await narrow(state, found)
            return False
        rung = await ring(state, found, build)
    except NoteNotSaved as exc:
        logger.warning("cron MCP check note: %s", exc)
        return False
    await asyncio.to_thread(_write_build, build)
    return rung


def _in_background(gateway: Any, work: Any) -> None:
    """Run the coroutine *work* as one of *gateway*'s background tasks."""
    task = asyncio.get_running_loop().create_task(work)
    tasks = getattr(gateway, "_background_tasks", None)
    if isinstance(tasks, set):
        tasks.add(task)
        task.add_done_callback(tasks.discard)


def schedule_at_start(gateway: Any) -> None:
    """Run :func:`publish_at_start` in the background of a gateway start; a failure only logs."""
    state = getattr(gateway, "dashboard_state", None)
    cron_svc = getattr(gateway, "cron_svc", None)
    if state is None or cron_svc is None:
        return

    async def _run() -> None:
        try:
            await publish_at_start(state, cron_svc)
        except Exception:  # a report must never break boot
            logger.warning("cron MCP check at start failed", exc_info=True)

    _in_background(gateway, _run())
