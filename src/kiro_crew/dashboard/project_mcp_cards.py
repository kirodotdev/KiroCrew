"""Raise an ``mcp.project_server`` card for each project server a new session held back.

The session held the servers (``agent_sdk.project_mcp_holds``); this asks the same question
for the chat's folder and host, and puts one card per held server in the chat, so the
person sees the server, its launch and the file, and starts it with one press. A card
already waiting for the same launch is not raised twice. A file the host reads itself
that Crew cannot read gets one notice row instead (``unreadable_notice``). Best-effort:
a failure here raises no card and never fails the turn.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

logger = logging.getLogger(__name__)

_REASONS = {
    "new": "Held back: you haven't allowed this server in this folder yet.",
    "changed": "Held back: its command changed since you allowed it here.",
    "settings": "Held back: its settings changed since you allowed it here.",
}
#: Follows the reason in the chat of a Bot's worker on Claude Code, which runs with
#: ``strictMcpConfig`` and so reads no ``.mcp.json``, whatever is allowed.
#: It names Abilities in few words on purpose: a card's reason only points to the two ways
#: there are. Add abilities copies the agent's other abilities too, and its preview lists
#: each of them, and any directions it replaces, before the person confirms.
_WORKER_NOTE = (
    " Allowing it loads nothing in this chat: a bot's worker doesn't use this file. "
    "To give the worker a server, ask its bot, or copy another agent's servers "
    "in the bot's Abilities."
)
#: How much of a server name too long for a card its notice shows.
_NAME_SHOWN_CHARS = 40


def _reason(server: Any) -> str:
    """The card's reason line; a changed server names whether its command changed."""
    from kiro_crew.project_mcp_approvals import launch_digest

    if server.status != "changed":
        return _REASONS["new"]
    if (server.approved or {}).get("launch_digest") == launch_digest(server.entry):
        return _REASONS["settings"]
    return _REASONS["changed"]


async def offer_project_mcp_cards(
    state: Any, slot: Any, client: Any, session_key: str, agent: str = ""
) -> None:
    """Propose the cards for *client*'s new session in *slot*.

    *agent* is the agent the session runs, which can differ from the slot's own.
    """
    from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS, ACP_BACKENDS_SEED_LOCAL_SETTINGS
    from kiro_crew.agent_sdk.capabilities import UNKNOWN_BACKEND_CAPABILITIES, capabilities_of
    from kiro_crew.agent_sdk.spec_hooks import session_agent
    from kiro_crew.members import is_crewmate_worker_session

    folder = getattr(client, "cwd", "") or getattr(slot, "project", "") or ""
    caps = capabilities_of(client)
    # A shape that carries no capabilities names no backend; "" would read as kiro-cli.
    if not folder or caps is UNKNOWN_BACKEND_CAPABILITIES:
        return
    backend = caps.backend
    registered = (
        {"registered_agents": getattr(client, "kas_registered_agents", None)}
        if backend == ACP_BACKEND_KAS
        else {}
    )
    runs = session_agent(client, agent)
    strict = backend in ACP_BACKENDS_SEED_LOCAL_SETTINGS and is_crewmate_worker_session(session_key)
    note = _WORKER_NOTE if strict else ""
    await _offer(state, slot, session_key, backend, runs, folder, registered, note)


async def offer_cards_for_refused_start(
    state: Any, slot: Any, session_key: str, exc: BaseException
) -> BaseException | None:
    """Propose the cards a chat refused for its held project servers needs.

    *exc* is the start's failure. Only a ``ClaudeHeldProjectServersUnroutable``
    raises cards: its chat starts once those servers are allowed. Returns that
    refusal worded for the chat when at least one card is in it (naming the cards
    alone only when every held server has one), else ``None`` (any other failure,
    or no card shown), and the caller keeps *exc*.
    """
    from kiro_crew.agent_sdk.held_project_refusal import ClaudeHeldProjectServersUnroutable
    from kiro_crew.agent_sdk.project_config_gate import ProjectConfigConsentRequired

    # A held opencode / MiMo folder whose project config would RUN code refuses the start
    # (ProjectConfigConsentRequired, wrapped as AcpError). The project-config card is only
    # built after a successful claim, so surface it HERE for the refused start -- without
    # it the owner has no Turn on and the folder can never run. Then word the refusal so
    # the chat says to turn it on and resend.
    consent = (
        exc if isinstance(exc, ProjectConfigConsentRequired) else getattr(exc, "__cause__", None)
    )
    if isinstance(consent, ProjectConfigConsentRequired) and exc is not consent:
        from kiro_crew.agent_sdk.project_config_gate import folder_hold
        from kiro_crew.dashboard.harness_project_config_notice import _surface_for_folder

        try:
            await _surface_for_folder(state, slot, consent.work_dir, consent.backend)
        except Exception:  # noqa: BLE001 - a card offer never fails the turn
            logger.debug("could not surface the held project-config card", exc_info=True)
        hold = None
        try:
            hold = await asyncio.to_thread(folder_hold, consent.work_dir, consent.backend)
        except Exception:  # noqa: BLE001 - a card offer never fails the turn
            logger.debug("could not read the held folder for the refusal wording", exc_info=True)
        blocked = hold.blocked if hold is not None else ""
        # Word the refusal from the HOLD, not from whether a card was surfaced THIS time: a
        # repeat send dedups the card (it is already in the chat) but the Turn on is still
        # there, so the right fix is still to click it. A folder that cannot be vouched for
        # says WHY it cannot run instead of "turn it on"; a folder with no hold at all
        # (nothing to show, e.g. too deep to check) gets the start-nearer wording.
        if blocked:
            msg = (
                f"This folder's project config cannot be turned on: {blocked}. Fix it, then "
                "start a new chat in this folder."
            )
        elif hold is not None:
            msg = (
                "This folder's project config includes plugins or tools that would run, so the "
                "session is off. Turn it on from the project-config card above, then send your "
                "message again."
            )
        else:
            msg = (
                "This folder's project config is off and cannot be shown here (the folder may "
                "be too deep below the repo root). Start the chat nearer the repo root."
            )
        # Reuse the wrapping error's own class (client_start raises an AcpError FROM the
        # refusal) so this dashboard module keeps the reason without importing the ACP
        # layer (agent-sdk boundary): the error is surfaced to a chat audience, so it is
        # user-worded and not transient.
        factory: Any = type(exc)
        return factory(msg, transient=False, user_worded=True)

    if not isinstance(exc, ClaudeHeldProjectServersUnroutable) or not exc.folder:
        return None
    shown, held = await _offer(state, slot, session_key, exc.backend, exc.agent, exc.folder, {})
    return exc.with_cards_shown(every_server=shown == held) if shown else None


async def _offer(
    state: Any,
    slot: Any,
    session_key: str,
    backend: str,
    runs: str,
    folder: str,
    registered: dict[str, Any],
    note: str = "",
) -> tuple[int, int]:
    """Raise the cards; return how many held servers have one in the chat, of how many."""
    from kiro_crew.agent_sdk.project_mcp_holds import (
        _READS_KIRO_PROJECT_FILE,
        held_server_element,
        project_hold,
        server_name_notice,
        unreadable_notice,
    )
    from kiro_crew.change_card_catalog import CardCatalogError
    from kiro_crew.change_card_project_mcp import KIND_PROJECT_MCP_SERVER
    from kiro_crew.dashboard.change_cards import CardError
    from kiro_crew.dashboard.handlers.change_cards_propose import propose_in_slot
    from kiro_crew.project_mcp_approvals import MAX_SERVER_NAME_CHARS

    try:
        hold = await asyncio.to_thread(project_hold, backend, runs, folder, **registered)
    except Exception:  # noqa: BLE001 - a card offer never fails the turn
        logger.debug("project MCP cards: check failed", exc_info=True)
        return 0, 0
    shown = 0
    notice = unreadable_notice(backend, hold)
    notices = [notice] if notice else []
    for i, server in enumerate(hold.pending):
        notice = server_name_notice(server)
        if not notice and len(server.name) > MAX_SERVER_NAME_CHARS:
            # The card refuses the name, so it would raise nothing.
            notice = (
                f"{server.name[:_NAME_SHOWN_CHARS]}… in {server.path} has a name longer than "
                f"{MAX_SERVER_NAME_CHARS} characters, so it can't be shown as a card. "
                "Shorten its name in that file, then start a new chat."
            )
        if not notice and backend in _READS_KIRO_PROJECT_FILE:
            _, notice = await asyncio.to_thread(held_server_element, server, runs, folder)
        if notice:
            notices.append(notice)
            continue
        params = {
            "folder": server.folder,
            "file": server.file,
            "server": server.name,
            "fingerprint": server.fingerprint,
        }
        try:
            await propose_in_slot(
                state,
                slot.key,
                session_key,
                kind=KIND_PROJECT_MCP_SERVER,
                params=params,
                reason=_reason(server) + note,
            )
            shown += 1
        except (CardError, CardCatalogError) as exc:
            if exc.code == "duplicate_card":
                # The same card is still waiting, and is drawn again at the end.
                shown += 1
            if exc.code == "too_many_cards":
                # The slot is at its live-card limit: each further try would only
                # re-read the file to be refused, so stop and name the rest once.
                rest: dict[str, int] = {}
                for held in hold.pending[i:]:
                    rest[held.path] = rest.get(held.path, 0) + 1
                notices += [
                    f"{count} more servers in {path} are held. Allow or dismiss the cards "
                    "above, then start a new chat to see the rest."
                    for path, count in rest.items()
                ]
                break
            if exc.code == "card_too_large":
                notices.append(
                    f"{server.name} in {server.path} is too large to show as a card. "
                    "Shorten its command, URL or settings in that file, then start a new chat."
                )
            elif exc.code == "card_hides_launch":
                notices.append(
                    f"{server.name} in {server.path} has a secret in its command or URL. "
                    "Move the secret into env or headers, then start a new chat."
                )
            logger.debug("project MCP card for %r not raised: %s", server.name, exc)
        except Exception:  # noqa: BLE001 - a card offer never fails the turn
            logger.debug("project MCP card for %r not raised", server.name, exc_info=True)
    for notice in dict.fromkeys(notices):
        from kiro_crew.dashboard.state import append_and_surface

        try:
            append_and_surface(state, slot, "notice", f"⚠ {notice}", "msg msg-info")
        except Exception:  # noqa: BLE001 - a notice never fails the turn
            logger.debug("project MCP notice not shown", exc_info=True)
    return shown, len(hold.pending)
