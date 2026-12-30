"""Where a new slot's project comes from: a create's own ``project``, the default
project, and the previous chat's directory a New chat carries
(``dashboard.new_chat_previous_project``).
"""

from __future__ import annotations

import asyncio
import os
from typing import TYPE_CHECKING, Any, NamedTuple

from aiohttp import web

if TYPE_CHECKING:
    from kiro_crew.dashboard.chat_handlers import (
        DashboardState,
        KiroCrewConfig,
        SlotOrigin,
        _ChatSlot,
        _normalize_slot_key,
        configured_backend_for_session,
        default_project_dir,
        is_owner_dashboard_request,
        logger,
        probe_project_dir,
        sel,
        usable_default_project,
        voice_runtime_workspace_conflict,
    )


class PreviousChatCarry(NamedTuple):
    """What a New chat takes from the chat the person last had open.

    ``project`` is the judged directory (``""`` for none), ``picked`` the source's
    ``_project_picked`` flag, ``notice`` the create answer's notice when the
    directory could not be used, and ``drop_default_folder`` whether the person's
    default sidebar folder is linked to a different directory and so is skipped.
    """

    project: str = ""
    picked: bool = False
    notice: str = ""
    drop_default_folder: bool = False


async def _birth_default_project(cfg: KiroCrewConfig | None, workspace: str) -> str:
    """The project a new slot gets when neither it nor its folder names one."""
    cfg_proj = cfg.dashboard.default_project if cfg else ""

    def resolve() -> str:
        return usable_default_project(cfg_proj) or default_project_dir(workspace)

    # Off the loop: every branch, the workspace fallback included, touches the
    # disk or reloads config.
    return await asyncio.to_thread(resolve)


def _birth_spawn_backend(cfg: KiroCrewConfig | None) -> str | None:
    """The backend an unnamed create's chat will launch on, for the project pre-flight.

    Such a create mints a plain chat key with no backend pick and no crewmate pin, so
    the member-aware gate answers for it what it answers for no session at all: the
    configured default. ``None`` keeps the strict answer when the config could not be
    read.
    """
    return None if cfg is None else configured_backend_for_session(None, cfg)


async def _resolved_birth_project(
    raw: Any, *, caller: str, backend: str | None = None
) -> tuple[str, tuple[int, dict[str, Any]] | None]:
    """A create's ``project``: the resolved directory, or the status and body refusing it.

    The one judgment ``POST /api/chat/slots`` and ``ChatSlotSDK.open(project=)`` ask,
    with no request: *caller* names who asked on a refusal's audit row. The data-home
    overlap is judged for *backend*, the one the chat will launch on, as the project
    route judges a pick; ``None`` is the strict answer.
    """
    from kiro_crew.hooks import is_unc_shape, unc_probe_allowed

    not_a_directory = (400, {"error": "Not a directory", "code": "not_a_directory"})
    # Judged as sent, like the project route: a folder name can end in a space.
    if not isinstance(raw, str) or not raw.strip():
        return "", not_a_directory
    # The text can come from an app, so on Windows a share outside the gateway's own
    # roots is refused before any probe: resolving it would open SMB to that host.
    # Off the loop: the first call resolves and caches the trusted roots.
    if (
        os.name == "nt"
        and is_unc_shape(raw)
        and not await asyncio.to_thread(unc_probe_allowed, raw)
    ):
        return "", not_a_directory
    probed = await asyncio.to_thread(probe_project_dir, raw)
    if probed is None or not probed[1]:
        from kiro_crew.dashboard.chat_folders_paths import wsl_spelling_hint

        # Off the loop: the WSL probes read /proc and binfmt_misc, which can automount.
        hint = await asyncio.to_thread(wsl_spelling_hint, raw)
        if hint:
            return "", (400, {"error": f"Not a directory. {hint}", "code": "not_a_directory"})
        return "", not_a_directory
    project, _is_dir, sensitive = probed
    refusal = "sensitive path" if sensitive else ""
    conflict = (
        None
        if sensitive
        else await asyncio.to_thread(voice_runtime_workspace_conflict, project, backend=backend)
    )
    if conflict is not None:
        refusal = "voice runtime overlap"
    if refusal:
        sel().log_api_access(
            caller=caller,
            operation="chat_slot_create",
            outcome="denied",
            resources=f"project={project}",
            error=refusal,
        )
        if sensitive:
            return "", (403, {"error": "Access denied", "code": "sensitive_path"})
        return "", (400, {"error": conflict, "code": "workspace_overlaps_data_home"})
    return project, None


async def _birth_project(
    request: web.Request, raw: Any, *, backend: str | None = None
) -> tuple[str, web.Response | None]:
    """A create's ``project``: the resolved directory, or the refusal the project route gives."""
    project, refusal = await _resolved_birth_project(
        raw, caller=request.get("user", "dashboard"), backend=backend
    )
    if refusal is None:
        return project, None
    status, payload = refusal
    return "", web.json_response(
        {"error": payload["error"], "code": payload["code"]}, status=status
    )


def _previous_chat_lends_project(slot: _ChatSlot) -> bool:
    """Whether a person started *slot*, so a New chat may open in its directory.

    The person-started reading ``chat_follow_default._slot_model`` and
    ``chat_slack.auto_link_eligible`` use: no creator stamp, live or saved (a chat
    reopened from History keeps only the saved one), no app, the dashboard's own
    origin (an untagged slot, such as a Slack code channel's, lends nothing, as in
    ``auto_link_eligible``), not a Bot's own thread, not a channel, cron, Task Runner
    or workflow tab (each carries a link), not run on another crew. A person's chat
    with a Bot lends nothing either: it sits in that Bot's workspace.
    """
    if slot._created_by or slot._saved_created_by or slot._app:
        return False
    if slot._origin != SlotOrigin.USER:
        return False
    if slot.mode == "member" or slot.agent_kind == "member":
        return False
    if slot.linked_session_key or slot.channel_origin:
        return False
    return slot.executor != "remote"


async def _previous_chat_source(
    request: web.Request,
    state: DashboardState,
    body: dict[str, Any],
    name: Any,
    agent: str,
    agent_kind: str,
) -> _ChatSlot | None:
    """The open chat a New chat asks to start in the directory of (``previous_slot``).

    Read only on an unnamed create from the owner's own dashboard, with no app, no
    agent socket (a cron, an agent's ``session_create``), no artifact, no ephemeral
    flag, no Bot as *agent* (a Bot named by its key alone, such as a folder's pin,
    counts), no ``project`` or ``project_from_slot`` of its own, and with the
    setting on; ``None`` otherwise, and for a chat no person started.
    """
    from kiro_crew.config.loader import resolve_agent_identity

    key = body.get("previous_slot")
    if (
        not isinstance(key, str)
        or not key
        or name
        or request.get("app", "")
        or request.get("internal_auth") is True
        or body.get("artifact")
        or body.get("ephemeral")
        or agent_kind == "member"
        or "project" in body
        or body.get("project_from_slot")
        or not is_owner_dashboard_request(request)
    ):
        return None
    try:
        cfg = await asyncio.to_thread(KiroCrewConfig.load)
    except Exception:
        logger.warning("Failed to load config for the previous chat's directory", exc_info=True)
        return None
    if getattr(cfg.dashboard, "new_chat_previous_project", False) is not True:
        return None
    if resolve_agent_identity(cfg, agent, selection_kind=agent_kind)[0]:
        return None
    # One a start is still bringing back lends its directory once it is here; a New chat
    # does not fail for it.
    from kiro_crew.dashboard import owed_tabs

    previous = _normalize_slot_key(key)
    await owed_tabs.wait_for_tab(state, previous, owed_tabs.CHANGE_WAIT_SECONDS)
    source = state._slots.get(previous)
    if source is None or not _previous_chat_lends_project(source):
        return None
    return source


async def _previous_chat_carry(
    request: web.Request,
    source: _ChatSlot | None,
    *,
    folder_project: str,
    folder_from_default: bool,
    backend: str | None = None,
) -> PreviousChatCarry:
    """The directory a New chat carries from *source*, judged as a pick is.

    A folder the person chose that is linked to a project wins, so nothing is
    probed then. A directory the pick judgment refuses (gone, sensitive, inside
    the data home) carries nothing and answers the notice. A default sidebar
    folder linked to a different directory is skipped (``drop_default_folder``).
    """
    project = getattr(source, "project", "")
    if source is None or not isinstance(project, str) or not project:
        return PreviousChatCarry()
    if folder_project and not folder_from_default:
        return PreviousChatCarry()
    judged, refusal = await _resolved_birth_project(
        project, caller=request.get("user", "dashboard"), backend=backend
    )
    if refusal is not None:
        return PreviousChatCarry(notice="previous_project_unavailable")

    def _differs() -> bool:
        return os.path.normcase(os.path.realpath(folder_project)) != os.path.normcase(
            os.path.realpath(judged)
        )

    drop = bool(folder_from_default and folder_project) and await asyncio.to_thread(_differs)
    return PreviousChatCarry(judged, bool(source._project_picked), "", drop)
