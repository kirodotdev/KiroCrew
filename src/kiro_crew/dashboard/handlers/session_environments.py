"""Choose which Session Environment a dashboard session runs on.

Owner-only: the choice decides which machine runs the agent. It applies at the
next runtime start; a running runtime never moves.
"""

from __future__ import annotations

import asyncio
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
    from kiro_crew.coder.session_launch import KIRO_CLOUD_PROVIDER_ID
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
    # Kiro Cloud profiles need no Coder URL.
    for item in getattr(section, "kiro_cloud_profiles", None) or []:
        if isinstance(item, dict) and item.get("id") and item["id"] not in ambiguous:
            out.append(
                {
                    "id": item["id"],
                    "name": item.get("name") or item["id"],
                    "provider": KIRO_CLOUD_PROVIDER_ID,
                    # Kiro Crew never sees a directory in that sandbox.
                    "workdir": "",
                    "repositories": list(item.get("repositories") or []),
                }
            )
    out.extend(_connected_computer_choices(section))
    return out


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


# The providers a Bot's worker may run on: the VM workspaces. Their sessions
# keep the Crew servers (`_remote_session_servers`), so the worker can still
# `work_report` to its Bot. A person's own computer is chosen per chat only.
WORKER_ENVIRONMENT_PROVIDERS = frozenset({"coder", "sprites", "boxd"})


def bot_worker_backend(config: Any, crew: str | None) -> str:
    """The harness the bot *crew*'s workers run on, which the Settings readout
    offers profiles for ("" names the default a bot with no ``member_id`` uses,
    as ``create_session`` resolves it); "" when it cannot start.

    ``mate_worker.crewmate_worker_backend``: the bot's own harness pin, else
    ``agent.member_acp_backend`` through the selection gate."""
    from kiro_crew.crewmate_harness import CrewmateHarnessUnavailable
    from kiro_crew.mate_worker import crewmate_worker_backend

    try:
        return crewmate_worker_backend(config, crew)
    except CrewmateHarnessUnavailable:
        return ""


def worker_environment_profiles(backend: str) -> list[dict[str, object]]:
    """The profiles a Bot's worker on *backend* may run on; [] when it has none.

    A worker on a remote workspace needs KAS (`check_remote_workspace_supported`
    refuses every other harness), so any other *backend* gets none. Read like
    `_profiles`, so none while session environments are off. Blocking."""
    from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS

    if backend == ACP_BACKEND_KAS:
        return [p for p in _profiles() if p["provider"] in WORKER_ENVIRONMENT_PROVIDERS]
    return []


def worker_environment_refusal(wanted: str, backend: str) -> str | None:
    """Why a bot's worker on harness *backend* cannot run on the profile *wanted*,
    or None when it may.

    Only KAS can run on a remote workspace (``check_remote_workspace_supported``),
    and *wanted* must be a Coder, Sprites or boxd profile offered now (none while
    session environments are off). No write, so ``create_session`` asks it before
    its dry-run return as well as inside the bind. Blocking (reads the profiles)."""
    from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS

    head = f"this bot's workers run on the session environment {wanted!r}, which"
    if backend == ACP_BACKEND_KAS:
        if any(p["id"] == wanted for p in worker_environment_profiles(backend)):
            return None
        return (
            f"{head} is not a saved Coder, Sprites or boxd profile, or session "
            "environments are off"
        )
    return f"{head} only Kiro Agent (KAS) workers can use"


async def bind_worker_environment(slot: Any, state: Any, wanted: str, backend: str) -> str:
    """Bind a bot's new worker to the profile its bot names (``worker_environment``).

    Answers the profile id the worker now runs on, "" for no choice. A child on a
    harness other than KAS, or a bind that does not land, raises
    :class:`SessionEnvironmentUnavailable`, so the create fails rather than
    running the worker on this machine, with this machine's files and shell,
    against the owner's choice. The caller skips the prewarm of a bound worker:
    the remote start waits for its first message."""
    from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS
    from kiro_crew.session_environment import SessionEnvironmentUnavailable

    wanted = wanted.strip()
    if not wanted:
        return ""
    head = f"this bot's workers run on the session environment {wanted!r}, which"
    if backend == ACP_BACKEND_KAS:
        # No suspension before the bind takes the session's switch lock (see
        # `apply_default_environment`). The provider is judged inside it, on the
        # same profile read the choice is recorded from, so an id re-saved as
        # another provider since `create_session`'s pre-check is refused.
        if await apply_default_environment(
            slot,
            getattr(state, "sessions", None),
            getattr(state, "_terminal_sessions", None),
            profile=wanted,
            allowed_providers=WORKER_ENVIRONMENT_PROVIDERS,
        ):
            return wanted
        raise SessionEnvironmentUnavailable(
            f"{head} is not a saved Coder, Sprites or boxd profile, session environments "
            "are off, or it could not be bound to the new session"
        )
    # Only KAS can run on a remote workspace (`check_remote_workspace_supported`).
    raise SessionEnvironmentUnavailable(f"{head} only Kiro Agent (KAS) workers can use")


def _fixed_by_provider(profile: str, session_key: str) -> bool:
    """Whether the session's provider keeps its choice fixed with no workspace.

    A recorded cloud choice is fixed once Kiro's cloud holds the session (a
    cloud session id is on its row), even if its profile disappears or its id
    is reused; a cloud start refused before ``session/new`` leaves it movable.
    Only positive cloud evidence locks here: an unreadable choice answers False,
    so the caller's workspace check decides, as it does for every other chat.
    """
    from kiro_crew.coder.session_launch import (
        CONNECTED_COMPUTER_PROVIDER_ID,
        KIRO_CLOUD_PROVIDER_ID,
    )
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.session_environment import SessionEnvironmentUnavailable
    from kiro_crew.session_environments.routing import profile_provider

    try:
        choices = _choices()
        recorded = choices.resolve_choice(session_key)
        if recorded is not None and recorded[2] == CONNECTED_COMPUTER_PROVIDER_ID:
            # A chat that ran on the user's own computer stays on it: its files
            # are there, and moving it would run the next command elsewhere.
            return True
        if recorded is not None and recorded[2] == KIRO_CLOUD_PROVIDER_ID:
            try:
                return choices.cloud_session_recorded(session_key)
            except SessionEnvironmentUnavailable:
                # A cloud row holding a malformed cloud session value: still cloud evidence.
                return True
        section = KiroCrewConfig.load().session_environments
        return profile_provider(section, profile) == KIRO_CLOUD_PROVIDER_ID
    except SessionEnvironmentUnavailable:
        return False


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
    if await asyncio.to_thread(_fixed_by_provider, profile, session_key):
        # A cloud session's history lives in Kiro's cloud store once a cloud
        # session id is recorded, so it stays fixed.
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
    from kiro_crew.session_environment import remote_workspace_for, start_progress

    slot = request.app["state"]._slots.get(request.match_info["slot"])
    return web.json_response(
        {
            "profile": profile,
            "provider": choice[2] if choice else None,
            "profiles": profiles,
            "starting": start_progress(key),
            "locked": await _choice_locked(slot, key, profile),
            # None attached: a turn is still setting up before its first stage.
            "attached": remote_workspace_for(key) is not None,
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
        CloudSandboxOnly,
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
    except CloudSandboxOnly as exc:
        return web.json_response({"error": str(exc), "code": "cloud_sandbox"}, status=409)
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
        CloudSandboxOnly,
        ConnectedComputerOnly,
        NotRemote,
        WorkspaceNotRunning,
        session_health,
    )
    from kiro_crew.session_environment import SessionEnvironmentUnavailable

    try:
        return web.json_response(await session_health(key))
    except CloudSandboxOnly as exc:
        # Only the sandbox's own agent reaches it: no metrics to read, and not a failure.
        return web.json_response({"error": str(exc), "code": "cloud_sandbox"}, status=409)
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
        CloudSandboxOnly,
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
    except CloudSandboxOnly as exc:
        return web.json_response({"error": str(exc), "code": "cloud_sandbox"}, status=409)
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


def _slot_memory_mode(slot: Any) -> str:
    """The strictest memory mode known for ``slot``: a committed tightening counts."""
    from kiro_crew.dashboard.chat_persistence import pending_slot_memory_mode

    return pending_slot_memory_mode(slot) or str(getattr(slot, "memory_mode", "") or "persistent")


async def apply_default_environment(
    slot: Any,
    sessions: Any = None,
    terminals: dict | None = None,
    profile: str | None = None,
    allowed_providers: frozenset[str] | None = None,
) -> bool:
    """Bind a new empty chat to the default profile, or to *profile* when given;
    True when bound. Any failure leaves it local without failing the create;
    nothing starts. (``bind_worker_environment`` turns a False for a Bot's
    worker into a refused create instead.)

    *profile* is a Bot's ``worker_environment`` for a worker it just created
    (``create_session``); None reads ``session_environments.default_profile``.
    *allowed_providers*, when given, are the only providers the profile may be of,
    judged on the same profile read the recorded choice takes its provider from.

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

    if profile is not None:
        # A Bot's worker, published but not yet announced: the switch lock is taken
        # before this coroutine first suspends (an uncontended asyncio.Lock does not
        # yield), so a first turn another tab sends it meanwhile registers only after
        # the choice is recorded, and so starts on the profile, never here.
        key = effective_session_key(slot)
        if not key:
            return False
        async with slot_switch_session_lock(key):
            return await _apply_environment(
                slot, sessions, terminals, profile, allowed_providers, lock_held=True
            )
    try:
        section = (await asyncio.to_thread(KiroCrewConfig.load)).session_environments
    except Exception:  # noqa: BLE001 -- never fails the create; the chat runs locally
        logger.warning("default session environment: could not bind a new chat", exc_info=True)
        return False
    default = str(getattr(section, "default_profile", "") or "")
    return await _apply_environment(
        slot, sessions, terminals, default, allowed_providers, lock_held=False
    )


async def _apply_environment(
    slot: Any,
    sessions: Any,
    terminals: dict | None,
    default: str,
    allowed_providers: frozenset[str] | None,
    *,
    lock_held: bool,
) -> bool:
    """``apply_default_environment``'s bind of *default*; *lock_held* when the
    caller already holds the session's switch lock."""
    import contextlib

    from kiro_crew.llm_helpers_parts.model_fallback import slot_switch_session_lock

    try:
        if not default or _environment_locked(slot):
            return False
        providers = {p["id"]: p["provider"] for p in await asyncio.to_thread(_profiles)}
        if default not in providers:
            return False
        if providers[default] == "connected_computer":
            # A person's own computer is chosen per chat, never by a default.
            return False
        if allowed_providers is not None and providers[default] not in allowed_providers:
            return False
        from kiro_crew.coder.session_launch import cloud_needs_persistent_chat

        if cloud_needs_persistent_chat(str(providers[default]), _slot_memory_mode(slot)):
            # A private chat stays on this machine rather than taking a Kiro
            # Cloud default its starts would refuse.
            return False
        key = effective_session_key(slot)
        if not key:
            return False
        lock: Any = contextlib.nullcontext() if lock_held else slot_switch_session_lock(key)
        async with lock:
            # Held from the start (a Bot's worker), the check above ran before the
            # first suspension: a message a turn queued since then waits on this lock
            # with no session registered, so it starts where the choice says.
            if not lock_held and _environment_locked(slot):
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
                await sessions.remove(key)
            if getattr(slot, "_pending_reset_history_key", None) == key:
                slot._pending_reset_history_key = None
            # Finished even when the caller is cancelled, so a create's retraction
            # that drops a retracted worker's row never runs before the row lands.
            from kiro_crew.dashboard.chat_utils_awaits import run_to_completion

            await run_to_completion(
                asyncio.to_thread(choices.set, key, default, str(providers[default]))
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
    if profile is not None:
        known = {p["id"]: p["provider"] for p in await asyncio.to_thread(_profiles)}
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
    from kiro_crew.coder.session_launch import (
        PRIVATE_CHAT_CLOUD_REFUSAL,
        cloud_needs_persistent_chat,
    )

    if profile is not None and cloud_needs_persistent_chat(provider, _slot_memory_mode(slot)):
        return web.json_response(
            {
                "error": PRIVATE_CHAT_CLOUD_REFUSAL,
                "code": "choice_refused",
                "reason": "private_chat",
            },
            status=400,
        )
    # Serialized like the project switch; a change arms the deferred reset so an
    # idle runtime does not keep running in the old environment.
    async with slot._lock:
        if effective_session_key(slot) != key:
            return web.json_response(
                {"error": "slot session was rebound during the switch", "code": "session_rebound"},
                status=409,
            )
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
                        await asyncio.to_thread(choices.set, key, profile, provider)
            except (ValueError, SessionEnvironmentUnavailable) as exc:
                return web.json_response({"error": str(exc), "code": "choice_refused"}, status=400)
            if previous != profile:
                # Prewarm only a local session: a remote one would start billed compute.
                if profile is None:
                    # The deferred reset retires a runtime still on the old machine.
                    slot._pending_reset_history_key = key
                    schedule_eager_spawn(state, slot)
                else:
                    # A local prewarm in flight or registered must not serve this session.
                    eager = getattr(slot, "_eager_spawn_task", None)
                    if eager is not None and not eager.done():
                        eager.cancel()
                        await asyncio.gather(eager, return_exceptions=True)
                    sessions = getattr(state, "sessions", None)
                    if sessions is not None and sessions.has_session(key):
                        await sessions.remove(key)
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
