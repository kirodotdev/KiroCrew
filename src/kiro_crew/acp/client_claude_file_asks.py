"""How Claude's file-tool rules spell a path, and the write-protected ask rules.

Claude Code approves some file edits on its own (the ``auto`` classifier, an allow rule,
``acceptEdits`` inside the work dir), and such a call never reaches Crew's gate. A
``permissions.ask`` rule for ``Edit`` on each
:func:`~kiro_crew.security.write_protected_home_targets` entry, and on a project's own
harness config and MCP files by name in any folder, sends it there, where the write
floor refuses it. Claude Code applies an ``Edit`` rule to every built-in that edits a
file. No ``Read`` rule: these rows stay readable.

Built apart from the credential-path asks (``client_claude_session``), with its own
bound and its own warning, so a failure of either build leaves the other's rules in
place. Where both ride the command line, these are dropped first.

The functions here take the session's ``ClaudeAcpClient`` as *client*; none is bound on
the class. The command-line budget check and the credential-path warning stay with the
credential-path asks, and their callers hand them in.
"""

from __future__ import annotations

import asyncio
import copy
import logging
import os
import re
from pathlib import PureWindowsPath
from typing import TYPE_CHECKING, Any, Callable, Collection

from kiro_crew import project_mcp_files
from kiro_crew.agent_sdk import native_allow_stores
from kiro_crew.security import write_protected_home_targets

if TYPE_CHECKING:
    from kiro_crew.acp.client import ClaudeAcpClient

#: The client's own logger, as the other claude session owners use.
logger = logging.getLogger("kiro_crew.acp.client")

#: How long a session launch waits for its write-protected ask rules before it starts
#: without them (:func:`_prepare_claude_write_asks`).
_CLAUDE_WRITE_ASK_BUILD_TIMEOUT_S = 5.0

#: gitignore's pattern characters. A rule written from a real path escapes them, as
#: Claude Code does for a path the user approves, so a directory named ``[x]`` is
#: fenced as that name rather than read as a character class.
_GITIGNORE_PATTERN_CHARS = re.compile(r"[\\*?\[\]]")

#: Whether envelope settings fit the command line (``_fits_credential_ask_argv_budget``).
_Fits = Callable[[dict[str, Any]], bool]


def _claude_root_pattern(path: str, *, windows: bool = os.name == "nt") -> str:
    """*path* as a Claude Code ``//`` rule pattern: absolute from the filesystem root.

    Claude Code matches POSIX spellings, and writes a Windows drive path as
    ``/c/Work/...``, so ``C:\\Work\\a`` becomes ``//c/Work/a``.
    """
    if windows:
        win = PureWindowsPath(path)
        path = win.as_posix()
        if len(win.drive) == 2 and win.drive[1] == ":":
            path = f"/{win.drive[0].lower()}{path[2:]}"
    return "/" + _GITIGNORE_PATTERN_CHARS.sub(lambda m: "\\" + m.group(0), path)


def _claude_write_ask_rules() -> tuple[str, ...]:
    """One ``Edit`` ask rule per write-protected target, as itself and everything under it,
    then one per project config or MCP file name, in any folder.

    A target is spelled from the filesystem root (:func:`_claude_root_pattern`). A name
    from ``PROJECT_ALLOW_STORES`` or ``PROJECT_MCP_FILES`` matches under any folder from
    the root, a directory entry (trailing ``/``) with everything under it, as the write
    floor matches them (``matches_store``, ``project_mcp_write``). Blocking (resolves the
    roots); call it off the loop.
    """
    rules: list[str] = []
    for target in write_protected_home_targets():
        pattern = _claude_root_pattern(target)
        rules.extend((f"Edit({pattern})", f"Edit({pattern}/**)"))
    names = (*native_allow_stores.PROJECT_ALLOW_STORES, *project_mcp_files.PROJECT_MCP_FILES)
    for name in names:
        # A Windows separator is a gitignore escape; the names carry no pattern character.
        rel = name.replace("\\", "/")
        rules.append(f"Edit(//**/{rel}**)" if rel.endswith("/") else f"Edit(//**/{rel})")
    return tuple(dict.fromkeys(rules))


async def _prepare_claude_write_asks(client: ClaudeAcpClient) -> None:
    """Build the session's write-protected ask rules before its launch, off the loop.

    Every session gets them, a Side Chat one too, so sibling seeds stay equal. Fail
    open: rules that cannot be built in time leave the session without them, with one
    warning, and the session still starts; the credential-path asks are unaffected.
    """
    client._claude_write_asks = ()
    try:
        rules = await asyncio.wait_for(
            asyncio.to_thread(_claude_write_ask_rules),
            timeout=_CLAUDE_WRITE_ASK_BUILD_TIMEOUT_S,
        )
    except (OSError, RuntimeError, ValueError, asyncio.TimeoutError) as exc:
        logger.warning(
            "the write-protected ask rules of a claude session could not be built "
            "(%s), so this session's file-edit tools reach those files without asking Crew",
            type(exc).__name__,
        )
        return
    client._claude_write_asks = rules


def _log_write_asks_over_argv_budget() -> None:
    logger.warning(
        "the write-protected ask rules would make this claude session's options too "
        "long for the command line, so its options go without them"
    )


def _own_claude_file_asks(client: ClaudeAcpClient) -> set[str]:
    """The credential-path and write-protected ask rules this session built itself."""
    return set(getattr(client, "_claude_credential_asks", ())) | set(
        getattr(client, "_claude_write_asks", ())
    )


def _with_asks(settings: dict[str, Any], asks: Collection[str]) -> dict[str, Any]:
    """A copy of *settings* whose ``permissions.ask`` also holds *asks*, in order."""
    carried = dict(settings)
    permissions = dict(carried.get("permissions") or {})
    ask = list(permissions.get("ask") or [])
    present = set(ask)
    ask.extend(rule for rule in asks if rule not in present)
    permissions["ask"] = ask
    carried["permissions"] = permissions
    return carried


def _carry_own_file_asks(
    client: ClaudeAcpClient,
    settings: dict[str, Any],
    fits: _Fits,
    log_credential_over: Callable[[], None],
) -> dict[str, Any]:
    """Envelope *settings* with as many of the session's own file asks as *fits* allows.

    Both sets if they fit the command line; else the credential-path asks alone, with
    one warning; else neither, with one warning naming the last set dropped.
    """
    credential = tuple(getattr(client, "_claude_credential_asks", ()))
    write = tuple(getattr(client, "_claude_write_asks", ()))
    both = _with_asks(settings, (*credential, *write))
    if fits(both):
        return both
    if write and not credential:
        _log_write_asks_over_argv_budget()
        return settings
    if write:
        alone = _with_asks(settings, credential)
        if fits(alone):
            _log_write_asks_over_argv_budget()
            return alone
    log_credential_over()
    return settings


def _own_ask_sets(client: object) -> tuple[set[str], set[str]]:
    """``(credential-path, write-protected)``: the ask rules this session built itself."""
    return set(getattr(client, "_claude_credential_asks", ())), set(
        getattr(client, "_claude_write_asks", ())
    )


def _fit_inline_own_file_asks(
    own: tuple[set[str], set[str]],
    inline: dict[str, Any],
    project_asks: set[str],
    *,
    side: bool,
    fits: _Fits,
    log_credential_over: Callable[[], None],
) -> None:
    """Drop the session's own file asks the exclusion's inline settings cannot carry.

    A Side Chat carries deny rules for the credential paths instead, so both sets go.
    Otherwise, past the command-line budget (*fits*), the write-protected asks go first,
    and the credential-path asks only if the rest still does not fit; one warning names
    the last set dropped. A project file's own rules (*project_asks*) stay, since leaving those
    out is what the later re-read refuses. *own* is the session's own asks
    (:func:`_own_ask_sets`), or the sets an auxiliary request builds the same way.
    """
    credential, write = own

    def strip(rules: set[str]) -> None:
        permissions = inline.get("permissions")
        if isinstance(permissions, dict) and isinstance(permissions.get("ask"), list):
            permissions["ask"] = [
                rule for rule in permissions["ask"] if rule not in rules or rule in project_asks
            ]

    if side:
        strip(credential | write)
        return
    if fits(inline):
        return
    if write:
        strip(write)
        if not credential or fits(inline):
            _log_write_asks_over_argv_budget()
            return
    if credential:
        strip(credential)
        log_credential_over()


def _note_own_asks_past_budget(
    client: ClaudeAcpClient,
    settings: dict[str, Any],
    hold: Any,
    *,
    fits: _Fits,
    log_credential_over: Callable[[], None],
) -> None:
    """Record whether Crew's own file asks are what keep held-tier settings too long.

    *settings* are the envelope's finished settings, carrying Crew's own seed inline
    for a held tier, measured as they are sent. Past the command-line budget (*fits*)
    they go over stdin as written, every rule kept, which a plain ``claude`` takes and a
    launcher that adds its own ``--settings`` refuses. When they would fit without
    Crew's own credential-path and write-protected asks (``_claude_own_asks_past_budget``),
    the refusal's message names those rules instead of the folder's. The held files' own
    rules always stay.
    """
    held_asks = {rule for kind, rule in hold.restrictions if kind == "ask"}
    least = copy.deepcopy(settings)
    _fit_inline_own_file_asks(
        _own_ask_sets(client),
        least,
        held_asks,
        side=True,
        fits=fits,
        log_credential_over=log_credential_over,
    )
    client._claude_own_asks_past_budget = not fits(settings) and fits(least)
