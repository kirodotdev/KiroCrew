"""Which sessions a Hooks-page hook fires in: every chat, one bot, or one folder.

A hook with no scope fires everywhere, as before. A hook may name a bot
(``scope_bot``, that bot's immutable ``member_id``), a folder (``scope_folder``,
an absolute path), or both; it fires when ANY scope it names matches.

The match is decided from ONE fact per session, :func:`scope_of`: the bot the
session belongs to and the project directory it works in. Never from the hook's
script, the agent's words or a tool call's arguments. Every event path asks
:func:`hook_in_scope` with the key the call runs under (:func:`scope_key`).

- The bot: the member the gateway admitted the session as (its execution
  record, which a worker, a delegate and a sub-agent inherit, and an explicit
  dispatch to another bot replaces), or the bot whose worker the gateway
  recorded it as. Only a bot that is still configured counts.
- The project: the session's own chat project (the dashboard's lookup, which
  finds a channel-linked chat by the key its turns run on); a sub-agent takes the
  project of the chat it was started from.

Fail direction: when the caller cannot be named, a scoped hook does NOT fire; the
miss is logged once. Withholding auto-approval goes the other way: a lookup that
fails counts every scoped hook (:func:`gating_scope_of`), so a call a scoped
PreToolUse hook might cover asks instead of skipping that hook.

shortcut: a folder hook does not fire when a chat whose project is elsewhere
touches files in that folder. To guard a folder from every chat, scope the hook to
All chats and test the path in its command.
"""

from __future__ import annotations

import logging
import os
import re
import sys
from collections.abc import Callable, Mapping
from typing import Any

from kiro_crew.platform_compat_links import strip_extended_length_prefix

logger = logging.getLogger(__name__)

#: A bot's ``member_id``: what ``scope_bot`` stores.
MEMBER_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}\Z")

#: Longest stored folder path.
FOLDER_MAX = 4096

#: Whether this system's volumes compare paths without case by default.
_CASE_INSENSITIVE_FS = sys.platform in ("darwin", "win32")

#: How the dashboard answers "which project is this session bound to". Set once
#: by the dashboard at startup (:func:`set_project_resolver`); a process with no
#: dashboard answers no project, which only ever makes a folder hook miss.
_project_resolver: Callable[[str], str | None] | None = None
#: The chat a session key was started from (a sub-agent's or a task step's), set
#: with the project lookup; a session whose own key names no bot takes that chat's.
_root_resolver: Callable[[str], str] | None = None
#: The chat that started the workflow run a step's session serves, set with the
#: project lookup: a step's worker key names no folder or bot of its own.
_step_origin_resolver: Callable[[str], str] | None = None

#: (hook id, session key) pairs whose miss was already logged, bounded.
_LOGGED_MISSES: set[tuple[str, str]] = set()
_LOGGED_MISSES_MAX = 512


#: What a scope that cannot be read loads as: a value no bot id and no real folder
#: equals, so the hook matches nothing rather than every chat.
UNREADABLE_SCOPE = "\x00unreadable"


def loaded_scope(data: Mapping[str, Any], key: str) -> str:
    """One scope field of a stored hook. A scope written as something other than a
    string still narrows: it loads as :data:`UNREADABLE_SCOPE`, never as every chat."""
    value = data.get(key, "")
    if value in (None, ""):
        return ""
    if isinstance(value, str):
        return value
    logger.warning("hook %s carried an unreadable %s; it fires nowhere", data.get("id", "?"), key)
    return UNREADABLE_SCOPE


def set_project_resolver(
    resolver: Callable[[str], str | None] | None,
    *,
    root: Callable[[str], str] | None = None,
    step_origin: Callable[[str], str] | None = None,
) -> None:
    """Register how a session key maps to its project directory, to the chat it was
    started from, and for a workflow step to the chat that started its run
    (dashboard startup)."""
    global _project_resolver, _root_resolver, _step_origin_resolver
    _project_resolver = resolver
    _root_resolver = root
    _step_origin_resolver = step_origin


def is_scoped(hook: Any) -> bool:
    return bool(getattr(hook, "scope_bot", "") or getattr(hook, "scope_folder", ""))


def validate_scope(scope_bot: object, scope_folder: object) -> None:
    """Refuse a malformed scope at a write boundary (``ValueError``)."""
    if not isinstance(scope_bot, str) or not isinstance(scope_folder, str):
        raise ValueError("scope_bot and scope_folder must be strings")
    if scope_bot and not MEMBER_ID_RE.match(scope_bot):
        raise ValueError("scope_bot must be a bot's id")
    if scope_folder:
        if len(scope_folder) > FOLDER_MAX:
            raise ValueError("scope_folder is too long")
        if "\x00" in scope_folder or not os.path.isabs(os.path.expanduser(scope_folder)):
            raise ValueError("scope_folder must be an absolute path")


class FolderMoved(ValueError):
    """The folder a person confirmed now resolves to another path."""


def normalize_folder(folder: str) -> str:
    """*folder* as stored: ``~`` expanded, ``..`` and symlinks resolved."""
    if not folder:
        return ""
    return os.path.realpath(os.path.expanduser(folder))


def _inside(project: str, folder: str) -> bool:
    """Whether the resolved *project* is *folder* or under it. Reads no file system:
    :func:`scope_of` resolved the project and the store saved the folder resolved
    (:func:`normalize_folder`), so this runs on the event loop. Windows'
    extended-length prefix is dropped from both sides, as ``realpath`` can return it."""
    project = strip_extended_length_prefix(project)
    root = os.path.normpath(strip_extended_length_prefix(folder))
    if _CASE_INSENSITIVE_FS:
        # macOS and Windows volumes are case-insensitive by default, and a realpath
        # keeps the spelling it was given, so "Work/Repo" and "work/repo" are one
        # folder there. Folding can only make a guard fire on a case-sensitive
        # volume of those systems, never miss on the default one.
        project, root = project.casefold(), root.casefold()
    return project == root or project.startswith(root.rstrip(os.sep) + os.sep)


def _member_id_for(session_key: str) -> str | None:
    """The ``member_id`` of the bot *session_key* belongs to, ``""``, or ``None`` when
    the lookup failed."""
    if not session_key:
        return ""
    try:
        from kiro_crew import context as ctx  # circular import: context imports hooks
        from kiro_crew.config import load_memo
        from kiro_crew.crewmate_harness import crewmate_for_session

        # Every tool call asks once a scoped hook exists, so the config is not rebuilt
        # for it while its files are unchanged (``config.load_memo``). Read-only: the
        # object is shared across calls. The session's records are read on every call.
        cfg = load_memo.memoized("hook_scope.config", ctx.KiroCrewConfig.load, lambda c: c)
        crew = crewmate_for_session(cfg, session_key)
        record = cfg.agents.get(crew) if crew else None
        member_id = str(getattr(record, "member_id", "") or "") if record is not None else ""
        return member_id or _execution_member_id(cfg, session_key)
    except Exception:  # noqa: BLE001 - an unnamed caller is a miss, never a fire
        logger.debug("hook scope: bot lookup for %s failed", session_key, exc_info=True)
        return None


def _execution_member_id(cfg: Any, session_key: str) -> str:
    """The bot the gateway admitted *session_key* as, when that bot still exists.

    A task a bot's worker starts under another agent (``spawn_run(agent=...)``) is not
    recorded as that bot's worker, but its admission keeps the bot's member identity
    (:func:`kiro_crew.execution_context.read_session_execution`). Only a member that is
    still one configured bot counts, so a deleted bot's hook stays firing nowhere.
    """
    from kiro_crew.execution_context import member_config_for_id, read_session_execution

    execution = read_session_execution(session_key)
    member_id = getattr(execution, "member_id", None) if execution is not None else None
    if not member_id:
        return ""
    try:
        member_config_for_id(cfg, member_id)
    except ValueError:
        return ""
    return str(member_id)


def _project_for(session_key: str) -> str | None:
    """The project of *session_key*, ``""``, or ``None`` when the lookup failed."""
    resolver = _project_resolver
    if resolver is None or not session_key:
        return ""
    try:
        return str(resolver(session_key) or "")
    except Exception:  # noqa: BLE001 - no project is a miss, never a fire
        logger.debug("hook scope: project lookup for %s failed", session_key, exc_info=True)
        return None


def start_folder(session_key: str) -> str | None:
    """The folder a task started from *session_key* keeps for its whole life.

    Read once, when the task starts, and stored on the run: the task's folder-scoped
    hooks then follow that folder whatever later happens to the chat (its project
    changed or cleared, the chat closed, the gateway restarted). A task started by a
    task gets its parent's stored folder the same way. Reads the slot table, so a
    caller on the event loop runs it in a worker thread.
    """
    return _project_for(session_key) or None


def _log_miss(hook: Any, session_key: str, why: str) -> None:
    key = (str(getattr(hook, "id", "")), session_key)
    if key in _LOGGED_MISSES:
        return
    if len(_LOGGED_MISSES) >= _LOGGED_MISSES_MAX:
        _LOGGED_MISSES.clear()
    _LOGGED_MISSES.add(key)
    logger.info(
        "hook %s (%s) did not run for session %r: %s",
        getattr(hook, "id", "?"),
        getattr(hook, "name", ""),
        session_key,
        why,
    )


def scope_key(
    session_key: str | None = None,
    *,
    subagent_id: str | None = None,
    parent_session_key: str | None = None,
) -> str:
    """The key a call runs under: its own session, a sub-agent's own key, else the
    key it was handed as its parent (a task step runs under its starting chat)."""
    if session_key:
        return str(session_key)
    if subagent_id:
        return f"subagent:{subagent_id}"
    return str(parent_session_key or "")


def _scope_lookup(session_key: str) -> tuple[str, str, bool]:
    """``(member_id, project, known)``; *known* is False when a lookup failed.

    A workflow step's fire is the chat's that launched it
    (``hook_event_governance.governed_origin``): the step's worker key names no
    chat, task run or folder of its own.
    """
    if not session_key:
        return "", "", True
    from kiro_crew.hook_event_governance import governed_origin

    session_key = governed_origin() or session_key
    found = _project_for(session_key)
    known = found is not None
    try:
        project = normalize_folder(found or "")
    except (OSError, ValueError):
        project = ""
    member = _member_id_for(session_key)
    if member is None:
        known, member = False, ""
    if not member:
        # A task step or a sub-agent with no bot record of its own is its chat's.
        root = _root_for(session_key)
        if root is None:
            known = False
        elif root != session_key:
            root_member = _member_id_for(root)
            if root_member is None:
                known = False
            member = root_member or ""
    return member, project, known


def scope_of(session_key: str) -> tuple[str, str]:
    """``(member_id, project)`` for *session_key*: the one fact a scoped hook reads.

    Reads the config and the file system (the project comes back resolved), so an
    async caller runs it off the event loop; :func:`in_scope` then reads neither.
    A failed lookup reads as no bot or no project, so the hook misses.
    """
    member, project, _known = _scope_lookup(session_key)
    return member, project


def gating_scope_of(session_key: str) -> tuple[str, str] | None:
    """:func:`scope_of` for withholding auto-approval: ``None`` when a lookup failed.

    The caller then counts every scoped hook, as with no session key: a call such a
    hook might cover asks once rather than being auto-approved past it.

    A workflow step's session is judged as the chat that started its run, as its
    hooks fire (:func:`_scope_lookup`): the session is projected before any fire, so
    that chat is the one recorded for the step's key when the step opened it
    (:func:`_step_origin`). Any other key, or a step with no record, is judged by
    itself as before.
    """
    member, project, known = _scope_lookup(_step_origin(session_key) or session_key)
    return (member, project) if known else None


def _step_origin(session_key: str) -> str:
    """The chat that started the workflow run *session_key* is a step of, else ``""``."""
    resolver = _step_origin_resolver
    if resolver is None or not session_key:
        return ""
    try:
        return str(resolver(session_key) or "")
    except Exception:  # noqa: BLE001 - an unknown step is judged by its own key
        logger.debug("hook scope: step lookup for %s failed", session_key, exc_info=True)
        return ""


def _root_for(session_key: str) -> str | None:
    """The chat *session_key* was started from, ``""``, or ``None`` when the lookup failed."""
    resolver = _root_resolver
    if resolver is None:
        return ""
    try:
        return str(resolver(session_key) or "")
    except Exception:  # noqa: BLE001 - no chat found is a miss, never a fire
        logger.debug("hook scope: chat lookup for %s failed", session_key, exc_info=True)
        return None


def in_scope(hook: Any, scope: tuple[str, str], session_key: str = "") -> bool:
    """Whether *hook* fires for a session whose :func:`scope_of` is *scope*."""
    scope_bot = str(getattr(hook, "scope_bot", "") or "")
    scope_folder = str(getattr(hook, "scope_folder", "") or "")
    if not scope_bot and not scope_folder:
        return True
    if not session_key:
        _log_miss(hook, "", "the caller could not be named")
        return False
    member, project = scope
    if scope_bot and member == scope_bot:
        return True
    if scope_folder and project and _inside(project, scope_folder):
        return True
    return False


def hook_in_scope(hook: Any, *, session_key: str | None = None) -> bool:
    """Whether *hook* fires for a call that runs under *session_key*."""
    if not is_scoped(hook):
        return True
    key = str(session_key or "")
    return in_scope(hook, scope_of(key), key)
