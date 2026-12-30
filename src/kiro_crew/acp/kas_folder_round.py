"""KAS's folder question for a shell command, answered from the person's yes when it adds nothing.

KAS asks about a shell call that states its own ``cwd`` twice, under the call's one
``toolCallId``: first the command, then, once that is allowed, ``list_directory`` of
the folder (``acp-client.md``, consent rounds). The second request carries no
arguments of its own, so the permission builder reads it with the command's, and the
person was asked about the same command a second time.

This module answers that second request with the yes the first one got, but only
when it can be shown to ask about nothing new:

* the session opted in (:attr:`AcpSessionHandle.answers_call_folder_round`: a
  dashboard chat turn that is not a card's reply);
* the request is KAS's folder round: ``toolId`` ``list_directory``, consent
  capability ``fs_read``, no ``command``, and the call is a shell call whose own
  request this session approved in this turn (:func:`note_approved_shell_call`);
* the engine says the folder is in its workspace (``consent.workspaceRoot``), that
  root is the session's own folder, and the folder the engine names and the
  command's own ``cwd``, each resolved the engine's way (relative to the root,
  ``.`` and ``..`` collapsed, links followed), are the same folder;
* the gate, judging a plain listing of that folder for this session, approves it
  on its own, and no Bot's held rule covers it.

Anything else goes to the consumer as before, with its card.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import logging
import os
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from kiro_crew.acp.session_handle import AcpSessionHandle
    from kiro_crew.acp.types import AcpEvent

logger = logging.getLogger(__name__)

#: The tool KAS names for the folder round, and the capability it asks under.
_FOLDER_TOOL = "list_directory"
_FOLDER_CAPABILITY = "fs_read"


def handle_flag(name: str) -> property:
    """A session provider's property that reads and sets its handle's opt-in *name*."""

    def _get(provider: Any) -> bool:
        return bool(getattr(provider._handle, name, False))

    def _set(provider: Any, value: bool) -> None:
        if hasattr(provider._handle, name):
            setattr(provider._handle, name, bool(value))

    return property(_get, _set, doc=f"See AcpSessionHandle.{name}.")


def _call_key(event: Any) -> tuple[str, str]:
    return (str(getattr(event, "sub_session_id", "") or ""), str(event.tool_call_id or ""))


def _asks_for_a_folder_round(event: AcpEvent | None) -> bool:
    """Whether *event* is a shell call's own request that KAS follows with a folder round.

    KAS asks about the folder only for a call that states ``cwd``. A request that is
    itself a folder round is not one.
    """
    return bool(
        event is not None
        and event.is_shell
        and event.tool_call_id
        and event.harness_tool_id not in ("", _FOLDER_TOOL)
        and isinstance(event.raw_tool_params, dict)
        and event.raw_tool_params.get("cwd")
    )


def note_approved_shell_call(handle: AcpSessionHandle, event: AcpEvent | None) -> None:
    """Record that this session is answering a shell call's own request with a yes.

    Written before the answer goes out, because KAS sends the folder round only after
    it reads the answer. Each entry is a call id the engine's own frame named, and is
    taken by the folder round or cleared with the turn.
    """
    from kiro_crew.acp._dispatch import TOOL_CALL_CACHE_MAX_ENTRIES

    # shortcut: past the per-turn cache size nothing more is recorded, and those
    # calls keep their second card, as every call did before.
    if (
        _asks_for_a_folder_round(event)
        and len(handle._approved_shell_calls) < TOOL_CALL_CACHE_MAX_ENTRIES
    ):
        handle._approved_shell_calls.add(_call_key(event))


def forget_approved_shell_call(handle: AcpSessionHandle, event: AcpEvent | None) -> None:
    """Undo :func:`note_approved_shell_call` for an answer that did not go out."""
    if _asks_for_a_folder_round(event):
        handle._approved_shell_calls.discard(_call_key(event))


def _kiro_meta(params: object) -> dict:
    meta = params.get("_meta") if isinstance(params, dict) else None
    kiro = meta.get("kiro") if isinstance(meta, dict) else None
    return kiro if isinstance(kiro, dict) else {}


def _resolved(path: object, base: str) -> str:
    """*path* resolved as the engine resolves a folder it judges, or ``""`` when in doubt.

    The engine joins a relative path to its workspace root, collapses ``.`` and
    ``..`` and follows links. A path that names a variable or the home folder
    (``$``, ``%``, ``~``) is not resolved here: the engine does not expand a
    variable, and such a spelling leaves the card in place.
    """
    if not isinstance(path, str) or not path.strip() or any(c in path for c in "$%~"):
        return ""
    if not os.path.isabs(path):
        if not base:
            return ""
        path = os.path.join(base, path)
    return os.path.normcase(os.path.realpath(path))


def _inside(folder: str, root: str) -> bool:
    try:
        return os.path.commonpath([folder, root]) == root
    except ValueError:
        return False


def folder_round_target(event: AcpEvent, params: object, session_folder: str) -> str:
    """The folder a KAS folder round asks about, when it is the command's own; else ``""``."""
    kiro = _kiro_meta(params)
    consent = kiro.get("consent")
    if (
        kiro.get("toolId") != _FOLDER_TOOL
        or "command" in kiro
        or not isinstance(consent, dict)
        or consent.get("capability") != _FOLDER_CAPABILITY
        or not event.is_shell
        or not event.raw_params_trusted
        or not isinstance(event.raw_tool_params, dict)
    ):
        return ""
    root = _resolved(session_folder, "")
    engine_root = _resolved(consent.get("workspaceRoot"), "")
    # No workspaceRoot: the engine judged the folder outside its workspace.
    if not root or engine_root != root:
        return ""
    asked = _resolved(consent.get("resource"), engine_root)
    own = _resolved(event.raw_tool_params.get("cwd"), root)
    if not asked or asked != own or not _inside(asked, root):
        return ""
    return asked


def listing_event(event: AcpEvent, folder: str) -> AcpEvent:
    """The event of a plain KAS listing of *folder*, built from the folder round's own."""
    return dataclasses.replace(
        event,
        is_shell=False,
        raw_tool_params={"path": folder},
        tool_input=json.dumps({"path": folder}, indent=2),
    )


def _gate_config() -> Any:
    """The gate's config, built from the live config as ``permission_floor`` builds it."""
    from kiro_crew import hooks as hooks_mod
    from kiro_crew.config import KiroCrewConfig, load_memo

    cfg = load_memo.memoized("context.config", KiroCrewConfig.load, lambda c: c)
    return hooks_mod.hooks_config_from_config_dict(cfg.hooks)


def _listing_runs_unasked(
    listing: AcpEvent, *, session_key: str, agent: str, session_folder: str
) -> bool:
    """Whether the gate approves *listing* on its own for this session, with no held rule."""
    from kiro_crew import hooks as hooks_mod
    from kiro_crew import mate_held_rules

    try:
        if mate_held_rules.held_for(listing, session_key=session_key, agent=agent):
            return False
        manager = hooks_mod.HookManager(_gate_config())
        decision = manager.on_tool_call(
            listing.title or "",
            session_key=session_key,
            agent=agent,
            **hooks_mod.hook_gate_kwargs(listing, session_cwd=session_folder),
        )
    except Exception:
        logger.warning("folder round: the gate could not be consulted; asking", exc_info=True)
        return False
    # The answer itself still passes the security floor in ``approve_tool``.
    return decision.action == hooks_mod.TOOL_AUTO_APPROVE


def _answerable(
    event: AcpEvent, params: object, *, session_key: str, agent: str, session_folder: str
) -> bool:
    """Off the loop: the folder check follows links, and the gate reads config."""
    folder = folder_round_target(event, params, session_folder)
    return bool(folder) and _listing_runs_unasked(
        listing_event(event, folder),
        session_key=session_key,
        agent=agent,
        session_folder=session_folder,
    )


async def answer_folder_round(handle: AcpSessionHandle, params: object, event: AcpEvent) -> bool:
    """Answer KAS's folder round from the command's yes when it adds nothing; True when answered."""
    if not handle.answers_call_folder_round:
        return False
    key = _call_key(event)
    if key not in handle._approved_shell_calls:
        return False
    if not await asyncio.to_thread(
        _answerable,
        event,
        params,
        session_key=handle._session_key or "",
        agent=handle._crew_agent or "",
        session_folder=handle._bound_cwd or "",
    ):
        return False
    # One folder round per yes.
    handle._approved_shell_calls.discard(key)
    logger.info(
        "folder round answered from the command's yes [session=%s]", handle._session_key or ""
    )
    return bool(await handle.approve_tool(event.request_id))
