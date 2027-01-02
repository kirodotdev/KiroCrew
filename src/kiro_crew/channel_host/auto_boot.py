"""The auto events shim: wake a Bot from any kit server with MCP events.

Behind the ``mcp_events`` Feature Preview (default off; read at start). It is the
base the native MCP integrations (``slack_v2``) require. Off, nothing here runs and
nothing changes. With it on, a saved change to the two lists reaches the running
supervisor (:func:`apply_auto_events`) and its next pass.

On, every :data:`RECONCILE_SECS` it looks at each Bot session (the open Bot
threads, plus the ``channel_servers.auto_event_sessions`` keys with an open slot) and,
for each server in
that session's kit:

1. asks whether the session's harness speaks MCP events itself
   (:func:`auto_detect.session_harness_events`); a harness that does gets no shim;
2. asks whether the server has them (:func:`auto_detect.probe_server_events`);
3. for each subscription ``channel_servers.auto_event_subscriptions.<server>``
   lists whose event the server offers, runs one :class:`shim.SpecEventsShim` on its
   own copy of the server (:class:`mcp_stdio.McpStdioClient`), delivering through
   :func:`deliver.deliver_to_session`: never steered in, held while the session runs,
   is paused, closed, under YOLO or trusting all tools, and marked untrusted.

A shim whose reason went away (the session's kit or harness changed, the
subscription was removed) is stopped on the next pass.
"""

from __future__ import annotations

import asyncio
import functools
import hashlib
import json
import logging
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from kiro_crew.channel_host import auto_detect

logger = logging.getLogger(__name__)

PREVIEW_NAME = "mcp_events"
#: The switch as this gateway read it at start (``/api/status`` reports it).
#: Process-wide: one gateway, one start.
started_with_preview = False
RECONCILE_SECS = 30.0
AUTO_DIRNAME = "auto-events"
#: The supervisor's name among :mod:`kiro_crew.pre_exec_stops`.
PRE_EXEC_NAME = "auto-events"
_PLAIN = re.compile(r"[^A-Za-z0-9._-]")


@dataclass(frozen=True)
class Subscription:
    name: str
    arguments: dict[str, Any]

    @property
    def digest(self) -> str:
        raw = json.dumps([self.name, self.arguments], sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def parse_subscriptions(raw: object) -> dict[str, tuple[Subscription, ...]]:
    """``{server: [{name, arguments}]}``; a bad item is skipped with a warning."""
    out: dict[str, tuple[Subscription, ...]] = {}
    if not isinstance(raw, dict):
        return out
    for server, items in raw.items():
        subs = []
        for item in items if isinstance(items, list) else []:
            name = item.get("name") if isinstance(item, dict) else None
            args = item.get("arguments", {}) if isinstance(item, dict) else None
            if not isinstance(name, str) or not name or not isinstance(args, dict):
                logger.warning("auto events: skipping a subscription of %r: needs name", server)
                continue
            subs.append(Subscription(name, dict(args)))
        out[str(server)] = tuple(subs)
    return out


def _registry_governed() -> bool:
    """Whether the install is MCP-registry governed. Unreadable reads as governed."""
    try:
        from kiro_crew.agent import _mcp_registry_mode

        return bool(_mcp_registry_mode())
    except Exception:  # noqa: BLE001 - a ceiling that cannot be read holds
        return True


def _member_kit(bindings: Any) -> dict[str, Any] | None:
    """A mate-owned Bot's own file, whose servers its thread runs; ``None`` for
    any other binding (a template, or a member that owns no file)."""
    if getattr(bindings, "selection_kind", "") != "member":
        return None
    member = getattr(bindings, "resolved_alias", "")
    if not isinstance(member, str) or not member:
        return None
    from kiro_crew.mate_worker_kit import WorkerKitError, _owned_file

    try:
        return _owned_file(member)[1]
    except WorkerKitError:
        return None


def kit_servers(
    session_key: str,
    agent: str | None = None,
    agent_kind: str = "",
    work_dir: str | None = None,
    project: str = "",
) -> dict[str, dict[str, Any]]:
    """The ``mcpServers`` the session's harness launches. Blocking.

    A mate-owned Bot's kit is its own file (``mate_worker_kit._owned_file``): its
    thread runs the conductor, which carries the Bot's servers. Any other session's
    kit is what the session mounts on the spec its member-aware bindings name
    (``bindings.kiro_agent``), for its *work_dir*
    (``agent_sdk.session_kit.session_kit_entries``: a trusted project spec, every
    scope's switch-offs and the ``tools`` allowlist applied). Either way the launch
    ceilings are applied before anything is started: under an MCP registry ceiling
    no kit server is launched by the shim, and an entry that is disabled, an admin
    catalog's record (``mcp_entry_is_registry_governed``), muted in any MCP config
    scope, not referenced by the spec's ``tools`` or withheld whole by its own
    exclusions is skipped.
    """
    from kiro_crew.agent_sdk.session_kit import mate_kit_entries, session_kit_entries
    from kiro_crew.config.loader import KiroCrewConfig, resolve_agent_bindings
    from kiro_crew.mcp_cleanup import mcp_entry_is_registry_governed, mcp_server_muted_in_any_store
    from kiro_crew.session_agent_selection import resolve_session_agent_bindings

    if _registry_governed():
        return {}
    try:
        bindings = resolve_session_agent_bindings(
            resolve_agent_bindings,
            KiroCrewConfig.load(),
            session_key,
            agent or None,
            # The chat's workspace, as turn admission and slot_effort pass it, so a
            # project-only agent resolves there instead of falling back to the default.
            project or None,
            agent_kind=agent_kind,
        )
        spec = _member_kit(bindings)
        if spec is not None:
            servers = mate_kit_entries(spec)
        else:
            name = bindings.kiro_agent
            if not name:
                return {}
            servers = session_kit_entries(name, work_dir, session_key)
    except (OSError, ValueError):
        return {}
    return {
        str(k): dict(v)
        for k, v in servers.items()
        if isinstance(v, dict)
        and v.get("disabled") is not True
        and not mcp_entry_is_registry_governed(v)
        and not mcp_server_muted_in_any_store(str(k), v)
    }


def _work_dir(session_key: str, project: str = "") -> str | None:
    """The session's work dir, where its harness starts its own copy of a kit server:
    the slot's workspace when it has one, else the session's own dir, as provider
    allocation picks it (``cwd=slot.project or None``, then ``_session_work_dir``).
    ``None`` when it cannot be read or made, and then nothing starts for the session."""
    if project:
        return project
    try:
        from kiro_crew.config.loader import _session_work_dir

        path = _session_work_dir(session_key)
        # The session's own dir, made as the harness start makes it, so the probe
        # never starts in a folder that is not there yet.
        path.mkdir(parents=True, exist_ok=True)
        return str(path)
    except Exception:  # noqa: BLE001 - no usable dir: the session gets no shim
        return None


def bot_sessions(state: Any, configured: list[str]) -> dict[str, tuple[str, str, str, str]]:
    """The open Bot threads, then the configured session keys that have an open slot:
    each session key with its slot's ``(agent, agent_kind, project, app)``.

    shortcut: a session with no open slot gets no shim, so its agent, workspace and
    checkpoint identity are always the slot's; waking a Bot that is not open belongs
    to the Bot events rework.
    """
    from kiro_crew.dashboard.chat_utils_slots import effective_session_key
    from kiro_crew.dashboard.resource_wakes import slot_key_for
    from kiro_crew.members import is_member_session_key

    out: dict[str, tuple[str, str, str, str]] = {}
    slots = list((getattr(state, "_slots", None) or {}).values())
    for slot in slots:
        if is_member_session_key(getattr(slot, "key", "")):
            out[effective_session_key(slot)] = _slot_binding(slot)
    for key in configured:
        slot = (getattr(state, "_slots", None) or {}).get(slot_key_for(key))
        if slot is None:
            continue
        # One Bot, one key: a configured spelling of an open slot is that slot's
        # effective session key, so it never gets a second shim.
        out.setdefault(effective_session_key(slot), _slot_binding(slot))
    return out


def mcp_server_permitted(
    session_key: str,
    agent: str,
    server: str,
    *,
    entry: dict[str, Any] | None = None,
    audit: bool = False,
    app: str = "",
    tool_name: str = "auto_events_shim",
) -> bool:
    """Whether the governance ceiling in force for the session (POLICY ∩ PROFILE)
    permits ``@<server>`` in the ``mcp`` scope and what it runs in the ``mcp_servers``
    scope, as the PreToolUse gate asks for each of its tools, with the chat's agent and
    *app* (an app-owned chat's own profile). *entry* is the kit entry a shim starts: a
    Bot's kit can hold a server no config file names. Fails closed: an unreadable ceiling
    permits nothing. *audit* writes the decision to the SEL trail (``vet_and_audit``).
    Blocking."""
    from kiro_crew.mcp_server_policy import launch_refused
    from kiro_crew.platform.governance_profiles import governance_permits, vet_and_audit

    try:
        if audit:
            decision = vet_and_audit(
                "mcp",
                f"@{server}",
                session_key=session_key,
                tool_name=tool_name,
                agent=agent,
                app=app,
                log_warning=False,
                fail_closed=True,
            )
        else:
            decision = governance_permits(
                "mcp",
                f"@{server}",
                session_key=session_key,
                agent=agent,
                app=app,
                log_warning=False,
                fail_closed=True,
            )
        if getattr(decision, "permitted", False) is not True:
            return False
        return not launch_refused(
            server,
            agent,
            entry=entry,
            session_key=session_key,
            app=app,
            audit_as=tool_name if audit else "",
        )
    except Exception:  # noqa: BLE001 - an unreadable ceiling denies
        logger.warning("auto events: the mcp ceiling for %r cannot be read; denied", server)
        return False


def _slot_binding(slot: Any) -> tuple[str, str, str, str]:
    """A slot's ``(agent, agent_kind, project, app)``, as :func:`bot_sessions` gives it."""
    return (*_slot_agent(slot), _slot_app(slot))


def _checkpoint_tag(
    session_key: str, server: str, sub: Subscription, entry: dict[str, Any], work_dir: str | None
) -> str:
    """The checkpoint file stem of one stream, (session, server, subscription, launch
    entry): two subscriptions never read-modify-write the same file, and an entry
    pointed at another event stream never resumes from the old stream's cursor."""
    launch = auto_detect.entry_key({"entry": entry, "cwd": work_dir})
    identity = json.dumps([session_key, server, sub.digest, launch])
    digest = hashlib.sha256(identity.encode("utf-8")).hexdigest()[:24]
    return _PLAIN.sub("_", f"{session_key}.{server}")[:80] + f".{digest}"


def _slot_bound_as(slot: Any, session_key: str, binding: tuple[str, str, str, str]) -> bool:
    """Whether *slot* runs on *session_key* with *binding*, as :func:`bot_sessions`
    keys and reads it: a tab linked to a channel session since is another session."""
    from kiro_crew.dashboard.chat_utils_slots import effective_session_key

    return effective_session_key(slot) == session_key and _slot_binding(slot) == binding


def _slot_app(slot: Any) -> str:
    """The app an app-owned chat belongs to (``slot._app``), as the tool gate reads it."""
    app = getattr(slot, "_app", "")
    return app if isinstance(app, str) else ""


def _slot_agent(slot: Any) -> tuple[str, str, str]:
    values = (getattr(slot, name, "") for name in ("agent", "agent_kind", "project"))
    agent, kind, project = (v if isinstance(v, str) else "" for v in values)
    return agent, kind, project


class AutoEvents:
    def __init__(self, orch: Any, subscriptions: object, sessions: object, state_root: Path):
        self.orch = orch
        self.subscriptions: dict[str, tuple[Subscription, ...]] = {}
        self.sessions: list[str] = []
        self.reconfigure(subscriptions, sessions)
        self.state_root = state_root
        self.tasks: dict[tuple[str, str, str, str], asyncio.Task[None]] = {}
        self._said: dict[str, str] = {}
        #: The last audited ``(agent, app, answer)`` per (session, server): a chat
        #: rebound to another agent or app, or back to an earlier one, is audited
        #: again, so the trail's latest record is always the answer acted on.
        self._permitted: dict[tuple[str, str], tuple[str, str, bool]] = {}
        #: The kit entry the running shims of each (session, server) were started from.
        self._entries: dict[tuple[str, str], dict[str, Any]] = {}
        #: The page in progress per checkpoint tag: a shim replaced on the same
        #: stream (a rebind that keeps the entry and dir) takes over the held page
        #: and the events already taken. Kept only while a pass still wants the tag.
        self._pages: dict[str, Any] = {}

    def reconfigure(self, subscriptions: object, sessions: object) -> None:
        """Take the ``auto_event_subscriptions`` and ``auto_event_sessions`` saved now.

        Nothing stops or starts here: the next pass stops each shim the lists leave out
        and starts each new one, as it does for a chat whose kit changed.
        """
        self.subscriptions = parse_subscriptions(subscriptions)
        raw = sessions if isinstance(sessions, list) else []
        self.sessions = [s for s in raw if isinstance(s, str) and s]

    def _say(self, key: str, line: str, *args: Any) -> None:
        """Log *line* at INFO once while it stays the same for *key*."""
        text = line % args
        if self._said.get(key) != text:
            self._said[key] = text
            logger.info("%s", text)

    def _shim(
        self,
        session_key: str,
        server: str,
        entry: dict[str, Any],
        sub: Subscription,
        work_dir: str | None = None,
        agent: str = "",
        project: str = "",
        app: str = "",
        agent_kind: str = "",
    ) -> Any:
        from kiro_crew.channel_host.boot import running_turn
        from kiro_crew.channel_host.deliver import deliver_to_session, mcp_event_text
        from kiro_crew.channel_host.mcp_stdio import McpStdioClient
        from kiro_crew.channel_host.shim import SPEC_CURSOR, CursorStore, SpecEventsShim, SpecPage

        tag = _checkpoint_tag(session_key, server, sub, entry, work_dir)
        folder = self.state_root / AUTO_DIRNAME
        cursors = CursorStore(folder / f"{tag}.json", pattern=SPEC_CURSOR, default="")

        binding = (agent, agent_kind, project, app)

        async def take(event: dict[str, Any]) -> bool:
            # Each event asks the ``mcp`` ceiling again before it can start a turn,
            # under the binding the chat has now: a server denied since the last pass,
            # or a chat whose agent, agent kind, workspace or app changed, holds its
            # events (the next pass stops or replaces the shim) instead of waking it.
            if not self._bound_as(session_key, binding):
                return False
            # Framed before the ceiling is asked, so no wait for it follows the answer.
            text = await asyncio.to_thread(mcp_event_text, server, event)
            permitted = functools.partial(
                mcp_server_permitted, session_key, agent, server, entry=entry, app=app
            )
            if not await asyncio.to_thread(permitted):
                return False
            # The session and binding the ceiling judged are the ones the turn starts
            # under: the resolved slot is asked again with no wait before it starts.
            return await deliver_to_session(
                lambda: self.orch.dashboard_state,
                session_key,
                text,
                admit=lambda slot: _slot_bound_as(slot, session_key, binding),
                hold_under_grants=True,
            )

        return SpecEventsShim(
            server,
            sub.digest,
            lambda: McpStdioClient(entry, stderr_path=folder / f"{tag}.log", cwd=work_dir),
            sub.name,
            sub.arguments,
            cursors,
            take,
            page=self._pages.setdefault(tag, SpecPage()),
            turn=lambda: running_turn(self.orch, session_key),
        )

    def _bound_as(self, session_key: str, binding: tuple[str, str, str, str]) -> bool:
        """Whether the chat is open and still has *binding* (agent, agent kind,
        workspace, app); a closed chat has none."""
        state = getattr(self.orch, "dashboard_state", None)
        now = bot_sessions(state, [session_key]).get(session_key) if state else None
        return now == binding

    async def _stop_shim(self, key: tuple[str, str, str, str]) -> None:
        """Take the shim under *key* out of :attr:`tasks`, cancel it and wait for it to end."""
        task = self.tasks.pop(key)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        if not any(k[:2] == key[:2] for k in self.tasks):
            self._entries.pop(key[:2], None)
        logger.info("auto events: stopped the shim for %s on %s", key[0], key[1])

    async def _permitted_now(
        self,
        session_key: str,
        agent: str,
        server: str,
        app: str = "",
        entry: dict[str, Any] | None = None,
    ) -> bool:
        """Whether the ceiling permits *server*, started from the kit's *entry*, for the
        session now; on a deny, its running shims are stopped at once. Without *entry* the
        one those shims hold is asked about. Audited when the answer is new or
        changes for this agent and app, not on every pass, and the audited answer is
        the one acted on: a ceiling edited between the two reads is judged by the
        record the trail keeps."""
        if entry is None:
            entry = self._entries.get((session_key, server))
        ask = functools.partial(
            mcp_server_permitted, session_key, agent, server, entry=entry, app=app
        )
        allowed = await asyncio.to_thread(ask)
        if self._permitted.get((session_key, server)) != (agent, app, allowed):
            allowed = await asyncio.to_thread(functools.partial(ask, audit=True))
            self._permitted[(session_key, server)] = (agent, app, allowed)
        if allowed:
            return True
        for key in [k for k in self.tasks if k[:2] == (session_key, server)]:
            await self._stop_shim(key)
        self._say(
            f"gov:{session_key}:{server}",
            "auto events: %s: the mcp governance ceiling does not permit %r",
            session_key,
            server,
        )
        return False

    async def _wanted(self, state: Any) -> dict[tuple[str, str, str, str], Any]:
        wanted: dict[tuple[str, str, str, str], Any] = {}
        sessions = bot_sessions(state, self.sessions)
        # Every running shim's server is asked first, before any probe can make the
        # pass wait: a revoked server stops before an unrelated handshake.
        for session_key, server in sorted({k[:2] for k in self.tasks}):
            if session_key in sessions:
                bound = sessions[session_key]
                await self._permitted_now(session_key, bound[0], server, bound[3])
        for session_key, (agent, agent_kind, project, app) in sessions.items():
            binding = (agent, agent_kind, project, app)
            harness = await asyncio.to_thread(
                auto_detect.session_harness_events, state, session_key
            )
            if harness is None:
                self._say(
                    session_key, "auto events: %s: its harness cannot be read yet", session_key
                )
                continue
            self._say(session_key, "auto events: %s harness: %s", session_key, harness.why)
            if harness.native:
                continue
            work_dir = await asyncio.to_thread(_work_dir, session_key, project)
            if work_dir is None or not await asyncio.to_thread(os.path.isdir, work_dir):
                # A slot's workspace that is gone: nothing starts there until it is back.
                self._say(
                    f"dir:{session_key}",
                    "auto events: %s: its work dir %s cannot be used",
                    session_key,
                    work_dir,
                )
                continue
            kit = await asyncio.to_thread(
                kit_servers, session_key, agent, agent_kind, work_dir, project
            )
            for server, entry in kit.items():
                subs = self.subscriptions.get(server, ())
                if not subs:
                    continue
                # Asked on every pass, so a server the ceiling denies later loses its
                # shim (``reconcile`` stops each shim it does not want).
                if not await self._permitted_now(session_key, agent, server, app, entry):
                    continue
                # After the waits: nothing is probed for a chat that closed or whose
                # binding changed since this pass read it (the next pass reads it anew).
                if not self._bound_as(session_key, binding):
                    continue
                try:
                    found = await auto_detect.probe_server_events(
                        server, entry, cwd=work_dir, keep=frozenset(s.name for s in subs)
                    )
                except Exception:  # noqa: BLE001 - one bad entry skips only itself
                    logger.exception("auto events: probing %r failed", server)
                    continue
                # The binding is part of the task identity: a chat rebound to another
                # agent, workspace or app gets a new shim, checked under it (its
                # checkpoint stays the stream's, keyed by the entry and dir only).
                launch = auto_detect.entry_key(
                    {
                        "entry": entry,
                        "cwd": work_dir,
                        "agent": agent,
                        "agent_kind": agent_kind,
                        "project": project,
                        "app": app,
                    }
                )
                if found.failed:
                    # A probe that could not connect says nothing about the server: a
                    # shim already polling the same launch keeps running (its kit
                    # membership and governance were just checked above).
                    for sub in subs:
                        key = (session_key, server, sub.digest, launch)
                        running = self.tasks.get(key)
                        if running is not None and not running.done():
                            wanted[key] = (entry, sub, work_dir, binding)
                    continue
                if not auto_detect.wants_shim(True, harness, found):
                    continue
                for sub in subs:
                    if sub.name not in found.names:
                        self._say(
                            f"{server}:{sub.name}",
                            "auto events: %r offers no event %r"
                            + (
                                f" ({found.dropped} names dropped by the probe's bound)"
                                if found.dropped
                                else ""
                            ),
                            server,
                            sub.name,
                        )
                        continue
                    # The launch entry is part of the identity: a changed entry
                    # replaces the shim, whose connection holds the old one.
                    key = (session_key, server, sub.digest, launch)
                    wanted[key] = (entry, sub, work_dir, binding)
        return wanted

    async def reconcile(self) -> None:
        state = getattr(self.orch, "dashboard_state", None)
        if state is None:
            return
        wanted = await self._wanted(state)
        for key in [k for k in self.tasks if k not in wanted or self.tasks[k].done()]:
            await self._stop_shim(key)
        for key, (entry, sub, work_dir, binding) in wanted.items():
            if key in self.tasks:
                continue
            agent, agent_kind, project, app = binding
            # Asked again right before the connection opens: the pass may have waited
            # on probes since this server's check, and the chat's binding may have
            # changed since its snapshot (the next pass then wants the new one).
            if not await self._permitted_now(key[0], agent, key[1], app, entry):
                continue
            # After the last wait: the chat must be open with the binding judged.
            if not self._bound_as(key[0], binding):
                continue
            shim = self._shim(key[0], key[1], entry, sub, work_dir, agent, project, app, agent_kind)
            self.tasks[key] = asyncio.create_task(shim.run(), name=f"auto-events-{key[1]}")
            self._entries[key[:2]] = entry
            logger.info("auto events: shim on for %s: server %r event %r", key[0], key[1], sub.name)
        wanted_tags = {
            _checkpoint_tag(key[0], key[1], sub, entry, work_dir)
            for key, (entry, sub, work_dir, _) in wanted.items()
        }
        self._pages = {tag: page for tag, page in self._pages.items() if tag in wanted_tags}

    async def run(self) -> None:
        try:
            while True:
                try:
                    await self.reconcile()
                except Exception:  # noqa: BLE001 - one bad pass must not stop the loop
                    logger.exception("auto events: a pass failed; retrying")
                await asyncio.sleep(RECONCILE_SECS)
        finally:
            for task in self.tasks.values():
                task.cancel()
            await asyncio.gather(*self.tasks.values(), return_exceptions=True)
            self.tasks.clear()
            self._entries.clear()


async def start_auto_events(orch: Any) -> None:
    """Start the supervisor as a detached task on *orch*; a no-op with the preview off."""
    task = getattr(orch, "_auto_events_task", None)
    if task is not None and not task.done():
        return
    from kiro_crew.edition_locks import preview_gate

    global started_with_preview
    root = getattr(orch, "_cfg", None)
    started_with_preview = root is not None and preview_gate(PREVIEW_NAME, root, logger)
    if not started_with_preview:
        return
    from kiro_crew.channel_host.boot import STATE_DIRNAME
    from kiro_crew.config.paths import data_home

    cfg = getattr(root, "channel_servers", None)
    supervisor = AutoEvents(
        orch,
        getattr(cfg, "auto_event_subscriptions", None),
        getattr(cfg, "auto_event_sessions", None),
        data_home() / STATE_DIRNAME,
    )
    task = asyncio.create_task(supervisor.run(), name="auto-events")
    orch._auto_events_task = task
    # What :func:`apply_auto_events` hands a saved change.
    orch._auto_events_supervisor = supervisor
    # The in-place restart execs without the exit path's stop: each server copy
    # would outlive it, and the new image would start another beside it.
    from kiro_crew.pre_exec_stops import register_pre_exec_stop

    unregister = register_pre_exec_stop(PRE_EXEC_NAME, lambda: stop_auto_events(orch))
    orch._auto_events_unregister = unregister
    # Nothing left to stop before an exec once the supervisor has ended.
    task.add_done_callback(lambda _done: unregister())
    logger.info("auto events: on")


def preview_at_start() -> bool:
    """Whether this gateway started with the ``mcp_events`` switch on."""
    return started_with_preview


def apply_auto_events(orch: Any, section: Any) -> bool:
    """Hand *orch*'s running supervisor the lists *section* (``channel_servers``) holds.

    False when none runs (the preview was off at start, or the supervisor stopped):
    nothing to apply then, and a later start reads the lists itself.
    """
    supervisor = getattr(orch, "_auto_events_supervisor", None)
    task = getattr(orch, "_auto_events_task", None)
    if supervisor is None or task is None or task.done():
        return False
    supervisor.reconfigure(
        getattr(section, "auto_event_subscriptions", None),
        getattr(section, "auto_event_sessions", None),
    )
    return True


async def stop_auto_events(orch: Any) -> None:
    """Stop the supervisor and its shims; safe to call again (the pre-exec stops may)."""
    orch._auto_events_supervisor = None
    task = getattr(orch, "_auto_events_task", None)
    if task is not None and not task.done():
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    unregister = getattr(orch, "_auto_events_unregister", None)
    if unregister is not None:
        orch._auto_events_unregister = None
        unregister()
