"""Choose which Session Environment a dashboard session runs on.

Owner-only: the choice decides which machine runs the agent. It applies at the
next runtime start; a running runtime never moves. A chat already running on a
server runner keeps its runner until its next message (``_keep_for_next_message``).
"""

from __future__ import annotations

import asyncio
import functools
import logging
from typing import Any

from aiohttp import web

from kiro_crew.dashboard.chat_utils import effective_session_key
from kiro_crew.dashboard.handlers._shared import read_bounded_json, require_owner_dashboard_request
from kiro_crew.dashboard.slot_ownership import slot_not_found

logger = logging.getLogger(__name__)


def _choices():
    from kiro_crew.session_environment import _choices as choices

    return choices()


def _profiles() -> list[dict[str, object]]:
    """The profiles a chat may pick; none while the developer flag is off, which
    hides the picker and leaves the default profile unapplied.

    Read from the applied config snapshot, the one a remote start and the file
    browser resolve against, so a profile edit the watcher has not reloaded yet
    is never advertised ahead of them. Disk only before any snapshot exists."""
    from kiro_crew.config import live
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.config.session_environments import VM_PROVIDERS
    from kiro_crew.session_environment import session_environments_enabled
    from kiro_crew.session_environments.routing import ambiguous_profile_ids

    if not session_environments_enabled():
        return []
    config = live.snapshot()
    if config is None:
        config = KiroCrewConfig.load()
    section = config.session_environments
    # An id saved for two providers names neither: the launch path refuses it,
    # so it is not offered.
    ambiguous = ambiguous_profile_ids(section)
    if ambiguous:
        logger.warning(
            "session environments: profile id(s) %s are saved for more than one provider; "
            "not offering them",
            sorted(ambiguous),
        )
    out: list[dict[str, object]] = []
    if section.coder_url:
        for p in section.profiles:
            if p.id in ambiguous:
                continue
            out.append(
                {
                    "id": p.id,
                    "name": p.name or p.id,
                    "provider": "coder",
                    "workdir": p.workdir,
                    "template": p.template,
                }
            )
    # Sprites and boxd profiles need no Coder URL.
    for provider, key, _label in VM_PROVIDERS:
        for item in getattr(section, key, None) or []:
            if isinstance(item, dict) and item.get("id") and item["id"] not in ambiguous:
                out.append(
                    {
                        "id": item["id"],
                        "name": item.get("name") or item["id"],
                        "provider": provider,
                        "workdir": item.get("workdir") or "",
                    }
                )
    out.extend(_connected_computer_choices(section))
    return out


async def _server_pool_rows() -> list[dict[str, object]]:
    """The pools and shared folders of every connected Kiro Crew Server, as rows."""
    from kiro_crew.connected_servers import folder_choices, pool_choices

    try:
        pools, folders = await asyncio.gather(
            pool_choices.picker_rows(), folder_choices.picker_rows()
        )
    except Exception:  # noqa: BLE001 -- an unreadable server list offers no pool
        logger.warning("Kiro Crew Servers: pools unreadable", exc_info=True)
        return []
    return [*pools, *folders]


def _server_row_label(row: dict[str, object]) -> str:
    """``<pool> on <server>`` for a server's pool or folder row, at most 256 characters.

    A folder row names its pool: the folder is what is shared, not where the chat runs."""
    name, server = str(row.get("pool_name") or row.get("name") or ""), str(row.get("server") or "")
    label = f"{name} on {server}" if name and server else name or server
    return label[:256]


def _profile_name(profile: str, profiles: list[dict[str, object]], placement: dict) -> str:
    """The name a chat's choice is shown by, never its raw id when another is known.

    The listed row's name; else the label saved when it was picked; else, for a
    connected server's choice, that server's name; else the id."""
    for row in profiles:
        if row.get("id") == profile:
            return _server_row_label(row) if row.get("server") else str(row.get("name") or profile)
    if placement.get("label"):
        return str(placement["label"])
    from kiro_crew.connected_servers import folder_choices, pool_choices, store

    parsed = pool_choices.parse_choice_id(profile) or folder_choices.parse_choice_id(profile)
    if parsed is not None:
        try:
            server = store.server(parsed[0])
        except Exception:  # noqa: BLE001 -- an unreadable store names no server
            server = None
        if server is not None and server.get("name"):
            return f"a runner on {server['name']}"
    return profile


def _runs_on(
    session_key: str, profile: str | None, profiles: list[dict[str, object]]
) -> dict[str, str] | None:
    """The pool, runner and server a chat on a server runner uses; None for any other chat.

    A shared folder's listed row follows its lease, so its runner wins; else the
    runner the chat's live runtime is piped to. ``runner`` is empty until one is known."""
    from kiro_crew.connected_servers import folder_choices, pool_choices
    from kiro_crew.connected_servers.runner_engine import attached_session

    row = next((r for r in profiles if r.get("id") == profile), {})
    live = attached_session(session_key)
    if live is not None and live.profile_id != profile:
        live = None
    provider = row.get("provider")
    if provider == folder_choices.PROVIDER_ID:
        pool = row.get("pool_name")
    elif provider == pool_choices.PROVIDER_ID:
        pool = row.get("name")
    else:
        pool = ""
    pool = str(pool or "") or (live.pool_name if live is not None else "")
    if not pool:
        return None
    return {
        "pool": pool,
        "runner": str(row.get("runner_name") or "")
        or (live.runner_name if live is not None else ""),
        "server": str(row.get("server") or "") or (live.server_name if live is not None else ""),
    }


def _connected_computer_choices(section: Any) -> list[dict[str, object]]:
    """Enrolled, active computers with ids no configured provider profile uses.

    Hidden and ambiguous profiles reserve their ids too: picker and PUT choices
    use bare ids, so a computer must not alias a stored provider choice.
    """
    from kiro_crew.connected_computers.flag import remote_enabled

    if not remote_enabled():
        return []
    from kiro_crew.connected_computers.provider import PROVIDER_ID
    from kiro_crew.session_environments.routing import _provider_ids_of

    taken = set().union(*_provider_ids_of(section).values())
    try:
        from kiro_crew.connected_computers.remote_routes import device_rows

        rows = device_rows()
    except Exception:  # noqa: BLE001 -- an unreadable vault offers no computer
        logger.warning("connected computers: enrolled computers unreadable", exc_info=True)
        return []
    return [
        {
            "id": row["device_id"],
            "name": row["label"],
            "provider": PROVIDER_ID,
            "workdir": row["root"],
            "connected": row["connected"],
            "label_is_shared": row["label_is_shared"],
        }
        for row in rows
        if row["status"] == "active" and row["device_id"] not in taken
    ]


def _fixed_by_provider(session_key: str) -> bool:
    """Whether the session's provider keeps its choice fixed with no workspace.

    Only positive evidence locks here: an unreadable choice answers False, so
    the caller's workspace check decides, as it does for every other chat.
    """
    from kiro_crew.coder.session_launch import (
        CONNECTED_COMPUTER_PROVIDER_ID,
        REMOVED_KIRO_CLOUD_PROVIDER_ID,
    )
    from kiro_crew.session_environment import SessionEnvironmentUnavailable

    try:
        recorded = _choices().resolve_choice(session_key)
    except SessionEnvironmentUnavailable:
        return False
    # A chat that ran on the user's own computer stays on it: its files are
    # there, and moving it would run the next command elsewhere. A chat that ran
    # on the removed Kiro Cloud Sessions keeps its conversation in Kiro's cloud,
    # so it is never moved either; its starts refuse and say to start a new chat.
    return recorded is not None and recorded[2] in (
        CONNECTED_COMPUTER_PROVIDER_ID,
        REMOVED_KIRO_CLOUD_PROVIDER_ID,
    )


async def api_session_environments_check(request: web.Request) -> web.Response:
    """Is the saved setup ready to run?

    Owner-only, read-only against Coder (``whoami``, template list) and
    status-only for git logins (exit codes; no credential is read). Answers::

        {"coder": {"ok", "owner" | "error"},
         "profiles": [{"id", "ok", "error"?}],
         "sprites": [{"id", "ok", "error"?}],
         "boxd": [{"id", "ok", "error"?}],
         "git": {host: "signed_in" | "not_signed_in" | "unchecked" | "withheld" | "unsupported"}}

    The Sprites check lists at most one sprite per profile (proving its token);
    the boxd check runs one ``boxd machine list`` (proving the CLI's login).
    Neither creates or wakes anything.
    """
    if (
        refusal := await require_owner_dashboard_request(request, "session_environments.check")
    ) is not None:
        return refusal
    from kiro_crew.coder.client import CoderClientError
    from kiro_crew.coder.session_launch import CoderSessionEnvironments
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.config.paths import data_home
    from kiro_crew.remote_session.git_gateway import git_readiness
    from kiro_crew.session_environment import SessionEnvironmentUnavailable

    section = (await asyncio.to_thread(KiroCrewConfig.load)).session_environments
    git = await git_readiness()
    others = {"sprites": await _check_sprites(section), "boxd": await _check_boxd(section)}
    if not section.coder_url:
        return web.json_response(
            {
                "coder": {"ok": False, "error": "no Coder URL is saved"},
                "profiles": [],
                **others,
                "git": git,
            }
        )
    try:
        # Resolving the coder binary walks PATH, and a missing one raises.
        envs = CoderSessionEnvironments(section, await asyncio.to_thread(data_home))
        client = await asyncio.to_thread(envs._client)
    except SessionEnvironmentUnavailable as exc:
        # Neither the git rows nor the other providers depend on Coder: a
        # missing CLI still reports them.
        return web.json_response(
            {"coder": {"ok": False, "error": str(exc)[:300]}, "profiles": [], **others, "git": git}
        )
    try:
        owner, _owner_id = await client.current_user()
    except CoderClientError as exc:
        # The CLI's own words: a timeout or a bad identity reply is not a
        # sign-in problem, and the card shows them under Details.
        return web.json_response(
            {"coder": {"ok": False, "error": str(exc)[:200]}, "profiles": [], **others, "git": git}
        )
    profiles: list[dict[str, object]] = []
    for profile in section.profiles:
        try:
            await client.probe(template=profile.template, preset="")
            profiles.append({"id": profile.id, "ok": True})
        except CoderClientError as exc:
            profiles.append({"id": profile.id, "ok": False, "error": str(exc)[:200]})
    return web.json_response(
        {"coder": {"ok": True, "owner": owner}, "profiles": profiles, **others, "git": git}
    )


def _template_names(raw: object) -> list[str]:
    """Template names from ``coder templates list --output json``, sorted.

    Current Coder wraps each record under its display-column label ("Template");
    older releases return the record itself. Anything else is skipped.
    """
    names: set[str] = set()
    for value in raw if isinstance(raw, list) else []:
        if not isinstance(value, dict):
            continue
        record = value.get("Template", value)
        if isinstance(record, dict) and isinstance(record.get("name"), str) and record["name"]:
            names.add(record["name"])
    return sorted(names)[:200]


async def api_session_environments_templates_get(request: web.Request) -> web.Response:
    """``GET /api/session-environments/templates``: owner-only, read-only list of the
    templates the saved Coder deployment offers, for the profile editor's picker.

    Answers ``{"templates": [...]}``, or ``{"templates": [], "error": ...}`` when
    the list cannot be read; the editor then keeps its free-text field.
    """
    if (
        refusal := await require_owner_dashboard_request(request, "session_environments.templates")
    ) is not None:
        return refusal
    from kiro_crew.coder.client import CoderClientError
    from kiro_crew.coder.session_launch import CoderSessionEnvironments
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.config.paths import data_home
    from kiro_crew.session_environment import SessionEnvironmentUnavailable

    section = (await asyncio.to_thread(KiroCrewConfig.load)).session_environments
    if not section.coder_url:
        return web.json_response({"templates": [], "error": "no Coder URL is saved"})
    try:
        envs = CoderSessionEnvironments(section, await asyncio.to_thread(data_home))
        client = await asyncio.to_thread(envs._client)
        raw = client._json(
            await client._call("templates", "list", "--output", "json"), "template query"
        )
    except (SessionEnvironmentUnavailable, CoderClientError) as exc:
        return web.json_response({"templates": [], "error": str(exc)[:200]})
    return web.json_response({"templates": _template_names(raw)})


class _WorkspacesUnreadable(Exception):
    """The workspace registry could not be read (I/O failure or corrupt file)."""


async def _check_sprites(section: Any) -> list[dict[str, object]]:
    """Per Sprites profile: is its token saved and accepted? Creates or wakes nothing."""
    from kiro_crew.config.paths import data_home
    from kiro_crew.session_environment import SessionEnvironmentUnavailable
    from kiro_crew.sprites_session.launch import NAME_PREFIX, SpritesSessionEnvironments

    environments = SpritesSessionEnvironments(section, await asyncio.to_thread(data_home))
    out: list[dict[str, object]] = []
    for profile in environments.profiles():
        try:
            client = await environments.client(profile)
            await client.list_sprites(prefix=NAME_PREFIX, max_results=1)
            out.append({"id": profile.get("id"), "ok": True})
        except SessionEnvironmentUnavailable as exc:
            out.append({"id": profile.get("id"), "ok": False, "error": str(exc)[:200]})
    return out


async def _check_boxd(section: Any) -> list[dict[str, object]]:
    """Per boxd profile: CLI installed and signed in? One shared ``machine list``.

    Every boxd profile shares the gateway's one ``boxd auth login``, so one
    listing answers for all of them.
    """
    profiles = [p for p in getattr(section, "boxd_profiles", None) or [] if isinstance(p, dict)]
    if not profiles:
        return []
    from kiro_crew.boxd_session.cli import BoxdCLI
    from kiro_crew.session_environment import SessionEnvironmentUnavailable

    try:
        cli = await asyncio.to_thread(BoxdCLI)
        await cli.list_machines()
        error = ""
    except SessionEnvironmentUnavailable as exc:
        error = str(exc)[:200]
    return [
        {"id": p.get("id"), "ok": not error, **({"error": error} if error else {})}
        for p in profiles
    ]


async def api_session_environments_workspaces_get(request: web.Request) -> web.Response:
    """``GET /api/session-environments/workspaces``: owner-only, registry-only (no
    Coder command) state and deletion date per owned workspace."""
    if (
        refusal := await require_owner_dashboard_request(request, "session_environments.workspaces")
    ) is not None:
        return refusal

    def _read() -> list[dict[str, object]]:
        from kiro_crew.coder.registry import WorkspaceBindingRegistry, WorkspaceRegistryCorrupt
        from kiro_crew.config.paths import data_home
        from kiro_crew.session_environment import SessionEnvironmentUnavailable

        registry = WorkspaceBindingRegistry(data_home() / "coder" / "session-envs.json")
        try:
            rows = registry.list_bindings()
        except (OSError, WorkspaceRegistryCorrupt) as exc:
            # Not an empty inventory: workspaces may exist that this read cannot see.
            raise _WorkspacesUnreadable(str(exc)) from exc
        choices = _choices()

        def profile_of(session_key: str) -> str:
            # Which profile the chat is bound to, so the card can say which chats a
            # removed profile strands; unknown reads as none.
            try:
                return choices.get(session_key) or ""
            except (OSError, ValueError, SessionEnvironmentUnavailable):
                return ""

        out: list[dict[str, object]] = list(_persistent_workspaces(data_home()))
        for row in rows:
            out.append(
                {
                    "workspace": row.workspace_name,
                    "provider": "coder",
                    "kind": "session",
                    # A dashboard session's slot, so the card can name it.
                    "slot": (
                        row.session_key.split(":", 1)[1]
                        if row.session_key.startswith("dashboard:")
                        else ""
                    ),
                    "profile": profile_of(row.session_key),
                    "state": row.state,
                    "template": row.template,
                    "created_at": row.created_at,
                    "deletion_due_at": row.deletion_due_at,
                }
            )
        out.sort(key=lambda r: str(r["created_at"]))
        return out

    try:
        workspaces = await asyncio.to_thread(_read)
    except _WorkspacesUnreadable as exc:
        logger.warning("session environments: workspace registry unreadable: %s", exc)
        return web.json_response(
            {"error": "the workspace registry could not be read", "code": "workspaces_unreadable"},
            status=500,
        )
    return web.json_response({"workspaces": workspaces})


def _slot_of(session_key: str) -> str:
    """A dashboard session's slot, so the card can name it."""
    return session_key.split(":", 1)[1] if session_key.startswith("dashboard:") else ""


def _persistent_registries(home: Any) -> list[tuple[str, Any]]:
    from kiro_crew.boxd_session.launch import BoxdSessionEnvironments
    from kiro_crew.session_environments.persistent_vm import SessionResourceRegistry
    from kiro_crew.sprites_session.launch import SpritesSessionEnvironments

    return [
        (cls.label.lower(), SessionResourceRegistry(home / cls.registry_file, cls.label))
        for cls in (SpritesSessionEnvironments, BoxdSessionEnvironments)
    ]


def _persistent_workspaces(home: Any) -> list[dict[str, object]]:
    """Sessions' sprites and boxd machines, from their own registries (no remote call)."""
    from kiro_crew.session_environment import SessionEnvironmentUnavailable

    out: list[dict[str, object]] = []
    for provider, registry in _persistent_registries(home):
        try:
            rows = registry.all()
        except SessionEnvironmentUnavailable as exc:
            # Not an empty inventory: machines and their deadlines may still exist.
            raise _WorkspacesUnreadable(str(exc)) from exc
        for row in rows:
            out.append(
                {
                    "workspace": row.name,
                    "provider": provider,
                    "kind": "session",
                    "slot": _slot_of(row.session_key),
                    "profile": row.profile_id,
                    # The registry records no live state; the card shows none.
                    "state": "",
                    "template": row.profile_id,
                    "created_at": row.created_at,
                    "deletion_due_at": row.deletion_due_at,
                }
            )
    return out


def _environment_locked(slot: object) -> bool:
    """True once the session has any message: the environment is then fixed."""
    total = getattr(slot, "total_messages", 0)
    return bool(total if isinstance(total, int) else 0) or bool(getattr(slot, "messages", None))


def _remote_workspace_created(session_key: str) -> bool:
    """Whether a verified workspace exists; an unreadable registry says yes."""
    from kiro_crew.coder.registry import WorkspaceBindingRegistry, WorkspaceRegistryCorrupt
    from kiro_crew.config.paths import data_home
    from kiro_crew.session_environment import SessionEnvironmentUnavailable

    home = data_home()
    for _provider, persistent in _persistent_registries(home):
        try:
            # A row is written before the create call, so one means a VM may exist.
            if persistent.get(session_key) is not None:
                return True
        except SessionEnvironmentUnavailable:
            return True
    registry = WorkspaceBindingRegistry(home / "coder" / "session-envs.json")
    try:
        binding = registry.get_by_session(session_key)
    except (OSError, WorkspaceRegistryCorrupt):
        return True
    return binding is not None and bool(binding.workspace_uuid)


async def _keep_for_next_message(
    slot: object,
    session_key: str,
    profile: str | None,
    provider: str,
    placement: dict[str, str] | None,
) -> bool:
    """Keep a pick for the next message of a started chat on a server runner; True when kept.

    Its runtime, a reply in progress and its sub-agents stay on the runner they are
    on; the next message moves the chat (``dashboard.environment_switch``). Every
    other chat answers False and switches at once, or is locked, as before.
    """
    from kiro_crew.coder.session_launch import PROVIDER_ID, SERVER_RUNNER_PROVIDERS
    from kiro_crew.dashboard.state import load_window_off_loop

    choices = _choices()
    recorded = await asyncio.to_thread(choices.resolve_choice, session_key)
    if recorded is None or recorded[2] not in SERVER_RUNNER_PROVIDERS:
        return False
    try:
        await load_window_off_loop(slot)
        started = _environment_locked(slot) or bool(getattr(slot, "running", False))
    except Exception:  # noqa: BLE001 -- an unreadable transcript may have started
        logger.warning("session environment: could not load a restored chat", exc_info=True)
        started = True
    if not started:
        return False
    return await asyncio.to_thread(
        functools.partial(
            choices.set_next, session_key, profile, provider or PROVIDER_ID, placement=placement
        )
    )


async def _choice_locked(slot: object, session_key: str, profile: str | None) -> bool:
    """Whether ``profile`` is fixed: once messaged, unless remote and never created."""
    from kiro_crew.dashboard.state import load_window_off_loop

    try:
        # A restored row's window is read off the loop first: ``messages`` would
        # otherwise read and replay the whole transcript on it.
        await load_window_off_loop(slot)
    except Exception:  # noqa: BLE001 -- an unreadable transcript is not a free switch
        logger.warning("session environment: could not load a restored chat", exc_info=True)
        return True
    if not _environment_locked(slot):
        return False
    if profile is None:
        return True
    if await asyncio.to_thread(_saved_for_two_providers, profile):
        # It may have run on either provider, so it stays fixed.
        return True
    if await asyncio.to_thread(_fixed_by_provider, session_key):
        return True
    return await asyncio.to_thread(_remote_workspace_created, session_key)


def _saved_for_two_providers(profile: str) -> bool:
    """Whether ``profile`` names profiles of more than one provider (a hand edit)."""
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.session_environment import SessionEnvironmentUnavailable
    from kiro_crew.session_environments.routing import profile_provider

    try:
        profile_provider(KiroCrewConfig.load().session_environments, profile)
    except SessionEnvironmentUnavailable:
        return True
    return False


def _slot_session_key(request: web.Request) -> str | None:
    slot = request.app["state"]._slots.get(request.match_info["slot"])
    return effective_session_key(slot) if slot is not None else None


async def api_chat_slot_environment_get(request: web.Request) -> web.Response:
    if (
        refusal := await require_owner_dashboard_request(request, "chat.slot_environment")
    ) is not None:
        return refusal
    key = _slot_session_key(request)
    if key is None:
        return slot_not_found()
    from kiro_crew.session_environment import (
        SessionEnvironmentUnavailable,
        session_environments_enabled,
    )

    # With the developer flag off every session runs here, so the store is not
    # read: an unreadable one cannot lock a local chat's Files and Terminal.
    # Part A's ``resolve`` also answers None then; this route does not rely on it.
    if not session_environments_enabled():
        choice = None
        profile = None
    else:
        try:
            choice = await asyncio.to_thread(_choices().resolve_choice, key)
            profile = choice[0] if choice else None
        except SessionEnvironmentUnavailable as exc:
            return web.json_response({"error": str(exc), "code": "choices_unreadable"}, status=500)
    profiles = await asyncio.to_thread(_profiles)
    from kiro_crew.connected_servers.runner_engine import attached as runner_attached
    from kiro_crew.session_environment import remote_workspace_for, start_progress

    slot = request.app["state"]._slots.get(request.match_info["slot"])
    if session_environments_enabled():
        # A connected Kiro Crew Server's pools, read live; none while
        # their switches are off (connected_servers.flag).
        # A shared session is one chat to open, not a place to start another: it is
        # listed only for a chat already in it.
        profiles = profiles + [
            row
            for row in await _server_pool_rows()
            if row.get("kind") != "session" or row["id"] == profile
        ]
    placement = await asyncio.to_thread(_choices().placement, key) if choice is not None else {}
    waiting = await asyncio.to_thread(_choices().next_choice, key) if choice is not None else None
    return web.json_response(
        {
            "profile": profile,
            # What to call it: a live server list can miss the chat's own choice.
            "profile_name": (
                await asyncio.to_thread(_profile_name, profile, profiles, placement)
                if profile
                else None
            ),
            # A chat on a server runner: the pool, runner and server in use.
            "runs_on": _runs_on(key, profile, profiles) if profile else None,
            "provider": choice[2] if choice else None,
            # A pick that takes over with the chat's next message; null when none waits.
            "next": (
                {
                    "profile": waiting.profile,
                    "name": (
                        await asyncio.to_thread(
                            _profile_name, waiting.profile, profiles, {"label": waiting.label}
                        )
                        if waiting.profile
                        else None
                    ),
                }
                if waiting is not None
                else None
            ),
            # What a chat on a server runner was given: its lease, pool and folder.
            "placement": placement or None,
            "profiles": profiles,
            "starting": start_progress(key),
            "locked": await _choice_locked(slot, key, profile),
            # None attached: a turn is still setting up before its first stage. A chat
            # on a server runner attaches no workspace here, only a pipe to its runner.
            "attached": remote_workspace_for(key) is not None or runner_attached(key),
        }
    )


async def api_chat_slot_environment_browse(request: web.Request) -> web.Response:
    """``GET .../environment/browse?op=list|read&path=REL``: owner-only remote reads;
    ``from`` names a renamed file's old path for ``op=git_diff``."""
    if (
        refusal := await require_owner_dashboard_request(request, "chat.slot_environment_browse")
    ) is not None:
        return refusal
    key = _slot_session_key(request)
    if key is None:
        return slot_not_found()
    from kiro_crew.coder.session_browse import (
        ConnectedComputerOnly,
        NotRemote,
        WorkspaceNotRunning,
        browse_session,
    )
    from kiro_crew.session_environment import SessionEnvironmentUnavailable

    op = request.query.get("op", "list")
    path = request.query.get("path", ".")
    try:
        result = await browse_session(key, op, path, request.query.get("from"))
    except ValueError as exc:
        return web.json_response({"error": str(exc), "code": "invalid_request"}, status=400)
    except ConnectedComputerOnly as exc:
        return web.json_response({"error": str(exc), "code": "connected_computer"}, status=409)
    except NotRemote:
        return web.json_response(
            {"error": "this session runs on this machine", "code": "not_remote"}, status=409
        )
    except WorkspaceNotRunning as exc:
        return web.json_response({"error": str(exc), "code": "workspace_stopped"}, status=409)
    except SessionEnvironmentUnavailable as exc:
        return web.json_response({"error": str(exc), "code": "unavailable"}, status=502)
    if "error" in result:
        return web.json_response(
            {"error": str(result["error"])[:500], "code": "path_refused"}, status=400
        )
    return web.json_response(result)


async def api_chat_slot_environment_health(request: web.Request) -> web.Response:
    """``GET .../environment/health`` -- the remote workspace's state and metrics.

    Owner-only. A stopped workspace reports ``state: stopped`` and is never
    started to be measured.
    """
    if (
        refusal := await require_owner_dashboard_request(request, "chat.slot_environment_health")
    ) is not None:
        return refusal
    key = _slot_session_key(request)
    if key is None:
        return slot_not_found()
    from kiro_crew.coder.session_browse import (
        ConnectedComputerOnly,
        NotRemote,
        WorkspaceNotRunning,
        session_health,
    )
    from kiro_crew.session_environment import SessionEnvironmentUnavailable

    try:
        return web.json_response(await session_health(key))
    except ConnectedComputerOnly as exc:
        # Its own agent reaches it through the computer's grant: no metrics here.
        return web.json_response({"error": str(exc), "code": "connected_computer"}, status=409)
    except NotRemote:
        return web.json_response(
            {"error": "this session runs on this machine", "code": "not_remote"}, status=409
        )
    except WorkspaceNotRunning as exc:
        # Not created yet: report it as a state, the card's normal case.
        return web.json_response({"state": "not_created", "error": str(exc)})
    except SessionEnvironmentUnavailable as exc:
        return web.json_response({"error": str(exc), "code": "unavailable"}, status=502)


async def api_chat_slot_environment_file_put(request: web.Request) -> web.Response:
    """``PUT .../environment/file`` ``{path, content, expected?, workdir?}``: owner-only
    save; a stale ``expected``, or a ``workdir`` (the profile's working folder when the
    file was opened) other than the profile's current one, is a 409, never an overwrite."""
    if (
        refusal := await require_owner_dashboard_request(request, "chat.slot_environment_write")
    ) is not None:
        return refusal
    key = _slot_session_key(request)
    if key is None:
        return slot_not_found()
    from kiro_crew.coder.session_browse import (
        MAX_WRITE_BYTES,
        ConnectedComputerOnly,
        NotRemote,
        WorkdirChanged,
        WorkspaceNotRunning,
        write_session_file,
    )
    from kiro_crew.session_environment import SessionEnvironmentUnavailable

    body, error = await read_bounded_json(request, max_bytes=2 * MAX_WRITE_BYTES + 8192)
    if error is not None:
        return error
    assert body is not None
    path, content, expected = body.get("path"), body.get("content"), body.get("expected")
    workdir = body.get("workdir")
    if not isinstance(path, str) or not isinstance(content, str):
        return web.json_response(
            {"error": "path and content must be strings", "code": "invalid_request"}, status=400
        )
    if expected is not None and not isinstance(expected, str):
        return web.json_response(
            {"error": "expected must be a string", "code": "invalid_request"}, status=400
        )
    if workdir is not None and not isinstance(workdir, str):
        return web.json_response(
            {"error": "workdir must be a string", "code": "invalid_request"}, status=400
        )
    try:
        result = await write_session_file(key, path, content, expected, workdir=workdir)
    except WorkdirChanged:
        # The edits were made against the profile's previous working folder: a
        # same-named file under the folder this write resolves is another file.
        return web.json_response(
            {
                "error": "the profile's working folder changed since this file was opened",
                "code": "root_changed",
            },
            status=409,
        )
    except ValueError as exc:
        return web.json_response({"error": str(exc), "code": "invalid_request"}, status=400)
    except ConnectedComputerOnly as exc:
        return web.json_response({"error": str(exc), "code": "connected_computer"}, status=409)
    except NotRemote:
        return web.json_response(
            {"error": "this session runs on this machine", "code": "not_remote"}, status=409
        )
    except WorkspaceNotRunning as exc:
        return web.json_response({"error": str(exc), "code": "workspace_stopped"}, status=409)
    except SessionEnvironmentUnavailable as exc:
        return web.json_response({"error": str(exc), "code": "unavailable"}, status=502)
    if result.get("conflict"):
        return web.json_response(
            {"error": str(result.get("error")), "code": "file_changed"}, status=409
        )
    if "error" in result:
        return web.json_response(
            {"error": str(result["error"])[:500], "code": "path_refused"}, status=400
        )
    from kiro_crew.sel import sel

    sel().log_api_access(
        caller=str(request.get("user") or "dashboard"),
        operation="chat.slot_environment_write",
        outcome="allowed",
        resources=f"session={key} path={str(result.get('path'))[:200]}",
    )
    return web.json_response(result)


async def apply_default_environment(
    slot: Any, sessions: Any = None, terminals: dict | None = None
) -> bool:
    """Bind a new empty chat to the default profile; True when bound. Any failure
    leaves it local without failing the create; nothing starts.

    The check and the write run under the session's switch lock, the one turn
    admission holds while it registers a cold start. So a first message sent by
    another tab before this lands either finds the default already chosen, or
    has registered its session first, in which case the chat stays local
    (``sessions`` reports it) rather than recording a choice it does not run on.

    The chat is published before this runs, so another tab can open a local
    shell for it first. Once bound, the chat's local shells in ``terminals``
    are retired, as an explicit switch does.
    """
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.llm_helpers_parts.model_fallback import slot_switch_session_lock

    try:
        section = (await asyncio.to_thread(KiroCrewConfig.load)).session_environments
        default = str(getattr(section, "default_profile", "") or "")
        providers = {p["id"]: p["provider"] for p in await asyncio.to_thread(_profiles)}
        if not default or _environment_locked(slot):
            return False
        if default not in providers:
            return False
        if providers[default] == "connected_computer":
            # A person's own computer is chosen per chat, never by a default.
            return False
        key = effective_session_key(slot)
        if not key:
            return False
        async with slot_switch_session_lock(key):
            if _environment_locked(slot):
                return False
            choices = _choices()
            if await asyncio.to_thread(choices.get, key) is not None:
                return False
            # A local prewarm (another tab's project change schedules one) must not
            # serve this session: stop it, as the explicit switch does, before the
            # choice lands. One still starting is not yet visible to has_session.
            eager = getattr(slot, "_eager_spawn_task", None)
            if eager is not None and not eager.done():
                eager.cancel()
                await asyncio.gather(eager, return_exceptions=True)
            if sessions is not None and sessions.has_session(key):
                if eager is None:
                    # Registered by a first turn, not a prewarm: it stays local.
                    return False
                await sessions.remove(key, forget_unused_start=True)
            if getattr(slot, "_pending_reset_history_key", None) == key:
                slot._pending_reset_history_key = None
            await asyncio.to_thread(
                functools.partial(choices.set, key, default, str(providers[default]))
            )
            if isinstance(terminals, dict):
                from kiro_crew.dashboard.handlers.terminal import retire_local_shells_of_chat

                await retire_local_shells_of_chat(terminals, slot.key)
        return True
    except Exception:  # noqa: BLE001 -- never fails the create; the chat runs locally
        logger.warning("default session environment: could not bind a new chat", exc_info=True)
        return False


async def api_chat_slot_environment_put(request: web.Request) -> web.Response:
    if (
        refusal := await require_owner_dashboard_request(request, "chat.slot_environment")
    ) is not None:
        return refusal
    key = _slot_session_key(request)
    if key is None:
        return slot_not_found()
    body, error = await read_bounded_json(request, max_bytes=4096)
    if error is not None:
        return error
    assert body is not None
    profile = body.get("profile")
    if profile is not None and not isinstance(profile, str):
        return web.json_response(
            {"error": "profile must be a string or null", "code": "invalid_request"}, status=400
        )
    provider = ""
    placement: dict[str, str] | None = None
    if profile is not None:
        known = {p["id"]: p["provider"] for p in await asyncio.to_thread(_profiles)}
        from kiro_crew.session_environment import session_environments_enabled

        if profile not in known and session_environments_enabled():
            from kiro_crew.connected_servers.pool_choices import PROVIDER_ID as POOL_PROVIDER

            for row in await _server_pool_rows():
                if str(row["id"]) == profile:
                    known[profile] = str(row.get("provider") or POOL_PROVIDER)
                    label = _server_row_label(row)
                    if label:
                        placement = {**(placement or {}), "label": label}
            # A shared folder row may name one of the folder's sessions to join
            # (a session someone else started); none starts a new one.
            from kiro_crew.connected_servers.folder_choices import PROVIDER_ID as FOLDER_PROVIDER
            from kiro_crew.connected_servers.folder_choices import is_session_key

            joined = body.get("folderSession")
            if joined is not None:
                if known.get(profile) != FOLDER_PROVIDER or not is_session_key(joined):
                    return web.json_response(
                        {
                            "error": "folderSession names a shared folder's session",
                            "code": "invalid_request",
                        },
                        status=400,
                    )
                placement = {**(placement or {}), "session": str(joined)}
        if profile not in known:
            return web.json_response(
                {"error": "profile is not configured", "code": "unknown_profile"}, status=400
            )
        provider = str(known[profile])
    from kiro_crew.dashboard.chat_runner import schedule_eager_spawn
    from kiro_crew.llm_helpers_parts.model_fallback import slot_switch_session_lock
    from kiro_crew.session_environment import SessionEnvironmentUnavailable

    state = request.app["state"]
    slot = state._slots.get(request.match_info["slot"])
    if slot is None:
        return slot_not_found()
    # Serialized like the project switch; a change arms the deferred reset so an
    # idle runtime does not keep running in the old environment.
    async with slot._lock:
        if effective_session_key(slot) != key:
            return web.json_response(
                {"error": "slot session was rebound during the switch", "code": "session_rebound"},
                status=409,
            )
        # Before the switch lock: a first start holds that while it waits for a runner.
        try:
            if await _keep_for_next_message(slot, key, profile, provider, placement):
                return web.json_response({"profile": profile, "applies": "next_message"})
        except (ValueError, SessionEnvironmentUnavailable) as exc:
            return web.json_response({"error": str(exc), "code": "choice_refused"}, status=400)
        # Then the per-session switch lock (the order the agent and model switches
        # use). Turn admission holds it across a cold start, which is when a remote
        # workspace is created, so an in-flight first start settles before the lock
        # check reads whether a workspace exists. A failed start releases it with no
        # workspace recorded, so the chat can still be switched.
        async with slot_switch_session_lock(key):
            choices = _choices()
            try:
                previous = await asyncio.to_thread(choices.get, key)
                if previous != profile and await _choice_locked(slot, key, previous):
                    # Fixed for the session's life: its files and history live there.
                    return web.json_response(
                        {
                            "error": "this session's environment is fixed once it has started",
                            "code": "environment_locked",
                            "profile": previous,
                        },
                        status=409,
                    )
                if previous != profile:
                    if profile is None:
                        await asyncio.to_thread(choices.set, key, None)
                    else:
                        await asyncio.to_thread(
                            functools.partial(
                                choices.set, key, profile, provider, placement=placement
                            )
                        )
            except (ValueError, SessionEnvironmentUnavailable) as exc:
                return web.json_response({"error": str(exc), "code": "choice_refused"}, status=400)
            if previous != profile:
                # Prewarm only a local session: a remote one would start billed compute.
                if profile is None:
                    # The deferred reset retires a runtime still on the old machine.
                    slot._pending_reset_history_key = key
                    # Owed whatever directory the session runs in.
                    slot._pending_reset_project_only = False
                    schedule_eager_spawn(state, slot)
                else:
                    # A local prewarm in flight or registered must not serve this session.
                    eager = getattr(slot, "_eager_spawn_task", None)
                    if eager is not None and not eager.done():
                        eager.cancel()
                        await asyncio.gather(eager, return_exceptions=True)
                    sessions = getattr(state, "sessions", None)
                    if sessions is not None and sessions.has_session(key):
                        await sessions.remove(key, forget_unused_start=True)
                    # Removed here, so no reset is owed for this key: an armed one
                    # would tear the remote runtime down after its first turn and
                    # make the second message cold-start the workspace again.
                    if getattr(slot, "_pending_reset_history_key", None) == key:
                        slot._pending_reset_history_key = None
                    # A shell already open on this machine for the chat is not
                    # re-checked per keystroke: retire it, so typing meant for
                    # the workspace cannot run here from a tab with a stale read.
                    from kiro_crew.dashboard.handlers.terminal import retire_local_shells_of_chat

                    registry = getattr(state, "_terminal_sessions", None)
                    if isinstance(registry, dict):
                        await retire_local_shells_of_chat(registry, request.match_info["slot"])
    return web.json_response({"profile": profile, "applies": "next_start"})
