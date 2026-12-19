"""Name the MCP servers and sign-ins a scheduled job needs that its agent lacks.

A job's agent loses an MCP server when the person removes or renames it, switches
it off on the MCP Servers page, or its program cannot be found (the spec rebuild
leaves it out and records it, ``mcp_dropped_servers``). It loses a Connections
sign-in when that grant is gone. The job's next run then goes without those tools.
This check names them before that run: in the ``cron_update`` answer
(``mcp_cron``; a ``cron_add`` job has no runs yet, so it has nothing to name), on
the job's Schedule row (``GET /api/crons``, ``mcp_missing``) and in one bell note
at the first gateway start on a new build (``notifications.cron_mcp_check_note``).
It never pauses, edits or skips a job.

What a job needs: the servers its own runs called that the MCP Servers page lists,
kept per job for :data:`USED_RUN_WINDOW` runs (``CronJob.mcp_servers_used``,
:func:`note_run_servers`). A server a harness starts from its own config (codex's
``~/.codex/config.toml``) is not on that page, so it is never recorded. A new job
with no runs has nothing to check. Kiro Crew's own ``kirocrew-*`` servers are never
named. A script, command or reminder job runs no agent and is not checked.

Files only, with no network call, no session and no agent spec: the scope switches,
the drop record, the servers the MCP Servers page lists, and the grant presence the
Connections page reads. A server that page does not list is named only for a job on
the floor agent with no project (:meth:`McpCheck._on_floor`), which carries the
servers the page lists; any other agent, or a project's own MCP config, may declare
it, and this check reads neither. A source that cannot be read names nothing; the
pass records that failure so startup note reconciliation can leave its note untouched.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from kiro_crew.cron_service.model import used_servers_field

#: The cron service's logger: operators filter, and tests ``caplog``, on ``kiro_crew.cron``.
logger = logging.getLogger("kiro_crew.cron")

NOT_SET_UP = "not set up"
SWITCHED_OFF = "switched off on the MCP Servers page"
NOT_SIGNED_IN = "not signed in on the Connections page"
PROGRAM_NOT_FOUND = "program not found"

#: Each reason's stable code, from which the Schedule page words the reason in
#: its own language (``GET /api/crons``, ``mcp_missing``).
_REASON_CODES = {
    NOT_SET_UP: "not_set_up",
    SWITCHED_OFF: "switched_off",
    NOT_SIGNED_IN: "not_signed_in",
    PROGRAM_NOT_FOUND: "program_not_found",
}


@dataclass(frozen=True)
class MissingServer:
    """One server a job needs that its agent lacks, and why."""

    server: str
    reason: str

    @property
    def code(self) -> str:
        """The reason's stable code, or ``""`` for a reason without one."""
        return _REASON_CODES.get(self.reason, "")

    def line(self) -> str:
        return f"{self.server} ({self.reason})"


def describe(missing: Iterable[MissingServer]) -> str:
    """``github (not set up), notion (not signed in on the Connections page)``."""
    return ", ".join(m.line() for m in missing)


def note_run_servers(used: Mapping[str, int], called: Iterable[str]) -> dict[str, int]:
    """*used* after one more agent run of the job, which called the servers in *called*."""
    from kiro_crew.mcp_utils import mcp_server_alias

    aged = {name: age + 1 for name, age in used_servers_field(used).items()}
    for name in called:
        if isinstance(name, str) and name and not _crew_own(name):
            aged[mcp_server_alias(name)] = 0
    return used_servers_field(aged)


async def listed_server_aliases() -> frozenset[str] | None:
    """The aliases on the MCP Servers page, read off the event loop, or ``None``."""
    listed = await asyncio.to_thread(_load_configured)
    return None if listed is None else frozenset(listed)


async def after_agent_run(
    gateway: Any,
    job: Any,
    servers_called: Iterable[str],
    *,
    listed_at_start: frozenset[str] | None = None,
) -> None:
    """Record on *job* the listed servers one of its agent runs called.

    A called server the MCP Servers page lists when the run starts or when it
    ends is recorded, so one removed during the run is kept. Nothing else changes
    the record: a recorded server missing from the page stays for the rest of its
    window, even when the run still called it, because a reused session keeps a
    removed server that the next session will not get. A listing that cannot be
    read, or a start listing not passed, names nothing. Both reads run off the
    event loop.
    *job* is the run's copy, which the result merge stores
    (``execution.apply_run_record``). Never raises: a run must not fail over it.
    """
    try:
        from kiro_crew.mcp_utils import mcp_server_alias

        called = [name for name in servers_called if isinstance(name, str) and name]
        listed_at_end = await listed_server_aliases()
        known = (listed_at_start or frozenset()) | (listed_at_end or frozenset())
        kept = [name for name in called if mcp_server_alias(name) in known]
        job.mcp_servers_used = note_run_servers(job.mcp_servers_used, kept)
    except Exception:
        logger.debug("cron MCP check: run record failed for job %s", job.id, exc_info=True)


def runs_an_agent(job: Any) -> bool:
    """Whether *job*'s runs are agent turns: a script, a command or a reminder runs none."""
    return not (job.script or job.command or job.notify_only)


def _bot_job(job: Any) -> bool:
    context = job.execution_context if isinstance(job.execution_context, Mapping) else {}
    return bool(job.member_id or context.get("member_id"))


def _crew_own(name: str) -> bool:
    from kiro_crew.security.mcp_body_fields import is_kirocrew_server

    return is_kirocrew_server(name)


def _names_floor(name: Any) -> bool:
    """Whether a dispatched name is blank or its agent carries the default servers.

    A generated skill-view name is judged by the source agent the view was built from.
    """
    from kiro_crew.agent_sdk.mcp_startable import agent_carries_default_servers
    from kiro_crew.cron_service import identity

    name = name.strip() if isinstance(name, str) else ""
    if name not in ("", identity.FLOOR_TEMPLATE) and identity.names_no_agent(name):
        from kiro_crew.agent_sdk.drivers.acp import skill_view_source_agent

        source = skill_view_source_agent(name)
        if source is None:
            return False
        name = source.strip()
    return not name or agent_carries_default_servers(name)


def _dispatched_names(job: Any) -> list[Any]:
    """The agent names *job*'s runs dispatch: each step of a sequence, else its one agent."""
    from kiro_crew.cron_service import identity, readers

    if identity.agent_sequence_dispatches(job.agent_sequence):
        return list(job.agent_sequence)
    return [readers._captured_template_id(job.execution_context) or job.agent_id]


class McpCheck:
    """One pass over any number of jobs. BLOCKING: reads each source once, when first needed."""

    def __init__(self) -> None:
        self.unread = False
        self._configured: dict[str, Mapping[str, Any]] | None = None
        self._configured_loaded = False
        self._dropped: dict[str, str] = {}
        self._dropped_loaded = False
        self._muted: frozenset[str] = frozenset()
        self._muted_loaded = False
        self._default_is_floor = False
        self._default_is_floor_loaded = False
        self._signed_out: dict[str, bool | None] = {}

    def missing(self, job: Any) -> list[MissingServer]:
        """What *job* needs that its agent lacks, by server name."""
        if not runs_an_agent(job):
            return []
        found: list[MissingServer] = []
        for name in sorted(used_servers_field(job.mcp_servers_used)):
            if _crew_own(name):
                continue
            reason = self._reason(name, job)
            if reason:
                found.append(MissingServer(name, reason))
        return found

    def _on_floor(self, job: Any) -> bool:
        """Whether *job* runs only agents that carry the default agent's servers.

        A job with a ``project_path`` runs in that project, whose own MCP config may
        declare servers the page does not list. A generated skill view is judged by
        its source agent. Dispatch substitutes ``agent.default_agent`` only when an
        agent-less job's captured template is the floor itself (``""`` or
        ``kirocrew``).
        """
        if _bot_job(job) or (job.project_path or "").strip():
            return False
        names = _dispatched_names(job)
        if not all(_names_floor(name) for name in names):
            return False
        from kiro_crew.cron_service import identity

        agent_id = job.agent_id.strip() if isinstance(job.agent_id, str) else ""
        if agent_id or identity.agent_sequence_dispatches(job.agent_sequence):
            return True
        dispatched_name = names[0]
        dispatched_name = dispatched_name.strip() if isinstance(dispatched_name, str) else ""
        if dispatched_name not in ("", "kirocrew"):
            return True
        if not self._default_is_floor_loaded:
            verdict = _default_agent_is_floor()
            self._default_is_floor_loaded = True
            if verdict is None:
                self.unread = True
            else:
                self._default_is_floor = verdict
        return self._default_is_floor

    def _reason(self, name: str, job: Any) -> str:
        if not self._muted_loaded:
            muted = _load_muted()
            self._muted_loaded = True
            if muted is None:
                self.unread = True
            else:
                self._muted = muted
        if name in self._muted:
            return SWITCHED_OFF
        if not self._on_floor(job):
            return ""
        if not self._dropped_loaded:
            dropped = _load_dropped()
            self._dropped_loaded = True
            if dropped is None:
                self.unread = True
            else:
                self._dropped = dropped
        # The default agent's rebuild found no program for it on this machine. The
        # reason names no program: a `command` can hold a token typed inline, and the
        # reason is stored with the bell note and sent in the `cron_update` answer.
        if name in self._dropped:
            return PROGRAM_NOT_FOUND
        if not self._configured_loaded:
            self._configured = _load_configured()
            self._configured_loaded = True
        if self._configured is None:
            self.unread = True
            return ""
        entry = self._configured.get(name)
        if entry is None:
            return NOT_SET_UP
        unstartable = _unstartable(entry)
        if unstartable is None:
            self.unread = True
        elif unstartable:
            return PROGRAM_NOT_FOUND
        url = entry.get("url")
        if isinstance(url, str) and url and entry.get("has_headers") is not True:
            if url not in self._signed_out:
                self._signed_out[url] = _connection_signed_out(url)
            signed_out = self._signed_out[url]
            if signed_out is None:
                self.unread = True
            elif signed_out:
                return NOT_SIGNED_IN
        return ""


def missing_mcp_servers(job: Any, check: McpCheck | None = None) -> list[MissingServer]:
    """:meth:`McpCheck.missing` for *job*; ``[]`` when the check itself fails. BLOCKING."""
    active = check or McpCheck()
    try:
        return active.missing(job)
    except Exception:
        active.unread = True
        logger.debug("cron MCP check failed for job %s", getattr(job, "id", ""), exc_info=True)
        return []


def save_warning(job: Any) -> str:
    """The warning a ``cron_update`` answer carries for *job*, or ``""``.

    ``cron_add`` carries none: a new job has no runs yet, so nothing is recorded to check.
    """
    missing = missing_mcp_servers(job)
    if not missing:
        return ""
    return (
        f" Warning: this job's next run would go without MCP servers it needs: "
        f"{describe(missing)}. Tell the user to fix them on the MCP Servers or "
        "Connections page before it runs."
    )


# ── sources: each answers nothing when it cannot be read ─────────────────────


def _load_muted() -> frozenset[str] | None:
    try:
        from kiro_crew.mcp_cleanup import mcp_scope_muted_aliases

        return mcp_scope_muted_aliases()
    except Exception:
        logger.debug("cron MCP check: scope switches unreadable", exc_info=True)
        return None


def _load_dropped() -> dict[str, str] | None:
    try:
        from kiro_crew.mcp_dropped_servers import load_dropped
        from kiro_crew.mcp_utils import mcp_server_alias

        dropped: dict[str, str] = {}
        for name, record in sorted(load_dropped().items()):
            dropped.setdefault(mcp_server_alias(name), str(record.get("command") or ""))
        return dropped
    except Exception:
        logger.debug("cron MCP check: drop record unreadable", exc_info=True)
        return None


def _load_configured() -> dict[str, Mapping[str, Any]] | None:
    """The servers the MCP Servers page lists, by alias."""
    try:
        from kiro_crew.mcp_discovery_config import list_servers
        from kiro_crew.mcp_utils import mcp_server_alias

        return {
            mcp_server_alias(s.name): {
                "command": s.command,
                "env": s.env,
                "url": s.url,
                "has_headers": bool(s.headers),
            }
            for s in list_servers()
        }
    except Exception:
        logger.debug("cron MCP check: MCP config unreadable", exc_info=True)
        return None


def _default_agent_is_floor() -> bool | None:
    """Whether ``agent.default_agent`` is blank or carries the default agent's servers."""
    try:
        from kiro_crew.config import live
        from kiro_crew.config.loader import KiroCrewConfig

        cfg = live.snapshot() or KiroCrewConfig.load()
        name = cfg.agent.default_agent
    except Exception:
        logger.debug("cron MCP check: agent.default_agent unreadable", exc_info=True)
        return None
    # Dispatch reads a setting that is not a string as the floor.
    return not isinstance(name, str) or _names_floor(name)


def _unstartable(entry: Mapping[str, Any]) -> bool | None:
    """Whether the command of a stdio *entry* certainly cannot start.

    The verdict of the rule a session's array prune applies
    (``agent_sdk.mcp_startable``), so the Schedule row and the prune agree.
    """
    command = entry.get("command")
    if entry.get("url") or not isinstance(command, str) or not command:
        return False
    env = entry.get("env")
    try:
        from kiro_crew.agent_sdk.mcp_startable import command_unstartable

        reason = command_unstartable(command, env if isinstance(env, Mapping) else None)
    except Exception:
        logger.debug("cron MCP check: command check failed", exc_info=True)
        return None
    return bool(reason)


def _connection_signed_out(url: str) -> bool | None:
    """True when *url* is a Connections provider's endpoint whose grant is confirmed absent.

    The verdict the Connections card shows (``connections.status``); an unreadable
    grant store is not an absence, so it names nothing.
    """
    try:
        from kiro_crew.connections.registry import get_visible_providers
        from kiro_crew.connections.status import grant_presence_map
        from kiro_crew.mcp_grant import grant_key

        key = grant_key(url)
        matches = [p for p in get_visible_providers() if grant_key(str(p["mcp_url"])) == key]
        if not matches:
            return False
        verdicts = grant_presence_map(matches)
        states = [verdicts.get(p["slug"]) for p in matches]
        if any(state is None for state in states):
            return None
        return all(state is False for state in states)
    except Exception:
        logger.debug("cron MCP check: Connections grant unreadable", exc_info=True)
        return None
