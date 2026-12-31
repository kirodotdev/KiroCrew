"""KAS's folder question for a shell command, read as the folder listing it is.

KAS asks about a shell call that states its own ``cwd`` twice, under the call's one
``toolCallId``: first the command, then, once that is allowed, ``list_directory`` of
the folder (``acp-client.md``, consent rounds). The second request carries no
arguments of its own, so the permission builder reads it with the command's, and
every consumer judged the same command a second time.

This module corrects what that second request says; it never answers it. When the
request can be shown to be the folder round of the command, it is handed on as a
listing of that folder, and the consumer decides it as it decides any listing:

* the request is KAS's folder round: ``toolId`` ``list_directory``, consent
  capability ``fs_read``, no ``command``, and the call is a shell call of the
  session itself (not a sub-agent's sub-session) whose own request this session
  approved in this turn (:func:`note_approved_shell_call`);
* the engine says the folder is in its workspace (``consent.workspaceRoot``), that
  root is the session's own folder, and the folder the engine names and the
  command's own ``cwd``, each resolved the engine's way (relative to the root,
  ``.`` and ``..`` collapsed, links followed), are the same folder.

Anything else goes to the consumer as before.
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


def _call_key(event: Any) -> tuple[str, str]:
    return (str(getattr(event, "sub_session_id", "") or ""), str(event.tool_call_id or ""))


def _asks_for_a_folder_round(event: AcpEvent | None) -> bool:
    """Whether *event* is a shell call's own request that KAS follows with a folder round.

    KAS asks about the folder only for a call that states ``cwd``. A request that is
    itself a folder round is not one.

    shortcut: a KAS sub-session's request (``sub_session_id``) is left as it is and
    keeps its second card; extend this once a child's folder round is tested end to end.
    """
    return bool(
        event is not None
        and not event.sub_session_id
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

    The case is kept as ``realpath`` gives it (on Windows the folder's own case on
    disk), so the listing names the folder as it is spelled. Two spellings that
    differ only in case compare as different folders, which keeps the card.
    """
    if not isinstance(path, str) or not path.strip() or any(c in path for c in "$%~"):
        return ""
    if not os.path.isabs(path):
        if not base:
            return ""
        path = os.path.join(base, path)
    return os.path.realpath(path)


def _inside(folder: str, root: str) -> bool:
    """Whether *folder* is *root* or under it, compared exactly (no case folding)."""
    if folder == root:
        return True
    prefix = root if root.endswith(os.sep) else root + os.sep
    return folder.startswith(prefix)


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
    """The event of a plain KAS listing of *folder*, built from the folder round's own.

    It reads as any KAS listing does: not a shell call, its classification settled
    (the engine itself names ``list_directory``, and the folder is the call's cached
    ``cwd``), so every surface's read rules apply and none takes it for an
    unclassified request. ``folder_round`` tells the consumers that keep a call's
    input or in-flight state that this request does not restate its call, and keeps
    it out of path grants (``AcpEvent.path_scope_trusted``): no card for it saves a
    grant on the folder, and no saved grant answers it.

    ``raw_tool_params`` keeps the folder as it is, for hooks and the gate. The shown
    ``tool_input`` goes through the redaction the permission builder applies to an
    input it renders, and ``tool_input_redacted`` says whether that changed it.
    """
    from kiro_crew.acp._dispatch import redact_text

    shown = json.dumps({"path": folder}, indent=2)
    safe = redact_text(shown)
    return dataclasses.replace(
        event,
        is_shell=False,
        shell_classified=True,
        folder_round=True,
        raw_tool_params={"path": folder},
        tool_input=safe,
        tool_input_redacted=safe != shown,
    )


def _target(event: AcpEvent, params: object, session_folder: str) -> str:
    try:
        return folder_round_target(event, params, session_folder)
    except Exception:
        logger.warning("folder round: the folder could not be resolved", exc_info=True)
        return ""


def follows_a_yes(handle: AcpSessionHandle, event: AcpEvent) -> bool:
    """Whether *event* is under a call this turn approved (:func:`note_approved_shell_call`).

    Only such a request can be a folder round, so only it is checked by
    :func:`corrected`; every other request goes on without a wait.
    """
    return _call_key(event) in handle._approved_shell_calls


async def corrected(handle: AcpSessionHandle, params: object, event: AcpEvent) -> AcpEvent:
    """*event* as the listing it is when it is the folder round of a shell call this
    turn approved, else *event* unchanged.

    The listing keeps the request's id, options and every field the engine wrote
    (its consent rule, provenance); only the shell reading built from the command's
    cached arguments is replaced. It is also what the floor judges at the answer.
    """
    key = _call_key(event)
    if key not in handle._approved_shell_calls:
        return event
    # One request per yes: the first request under the call takes the record,
    # whether or not it is a folder round this module corrects.
    handle._approved_shell_calls.discard(key)
    # Off the loop: the check follows links.
    folder = await asyncio.to_thread(_target, event, params, handle._bound_cwd or "")
    if not folder:
        return event
    listing = listing_event(event, folder)
    if event.request_id != "":
        handle._permission_gate_events[event.request_id] = listing
    return listing
