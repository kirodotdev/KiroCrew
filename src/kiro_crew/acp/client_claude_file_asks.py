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
place. Where both ride the command line, these are dropped first; before a set is dropped,
the rules that only spell the home folder a second way are (:func:`_respelled_home_asks`).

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
from pathlib import Path, PureWindowsPath
from typing import TYPE_CHECKING, Any, Callable, Collection

from kiro_crew import project_mcp_files, security
from kiro_crew.agent_sdk import native_allow_stores
from kiro_crew.security import write_protected_home_targets
from kiro_crew.security.paths import write_protected_home_target_split
from kiro_crew.security.paths_resolver import _WIN_LOCAL_NS_RE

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
    ``/c/Work/...``, so ``C:\\Work\\a`` becomes ``//c/Work/a``. A local-namespace drive
    (``\\\\?\\C:\\Work\\a``) is that drive and gets the same rule; a share keeps its spelling.
    """
    if windows:
        win = PureWindowsPath(_WIN_LOCAL_NS_RE.sub("", path, count=1))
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
    return _write_ask_rules_for(write_protected_home_targets())


def _write_ask_rules_for(targets: Collection[str]) -> tuple[str, ...]:
    """:func:`_claude_write_ask_rules` on *targets*."""
    rules: list[str] = []
    for target in targets:
        pattern = _claude_root_pattern(target)
        rules.extend((f"Edit({pattern})", f"Edit({pattern}/**)"))
    names = (*native_allow_stores.PROJECT_ALLOW_STORES, *project_mcp_files.PROJECT_MCP_FILES)
    for name in names:
        # A Windows separator is a gitignore escape; the names carry no pattern character.
        rel = name.replace("\\", "/")
        rules.append(f"Edit(//**/{rel}**)" if rel.endswith("/") else f"Edit(//**/{rel})")
    return tuple(dict.fromkeys(rules))


def _claude_cut_first_write_asks() -> frozenset[str]:
    """The write-protected ask rules of the ``native_allow_stores.ASK_CUT_FIRST_*`` rows.

    Their targets are the ones only those leaves add. Blocking (resolves the roots); call
    it off the loop.
    """
    leaves = native_allow_stores.ASK_CUT_FIRST_LEAVES
    later = set(security.write_protected_home_targets()) - set(
        security.write_protected_home_targets(leaves)
    )
    return _cut_first_rules_for(later)


def _cut_first_rules_for(later: Collection[str]) -> frozenset[str]:
    """:func:`_claude_cut_first_write_asks` on the targets only those leaves add."""
    patterns = [_claude_root_pattern(target) for target in later]
    rules = {rule for p in patterns for rule in (f"Edit({p})", f"Edit({p}/**)")}
    return frozenset(
        rules | {f"Edit(//**/{n})" for n in native_allow_stores.ASK_CUT_FIRST_PROJECT_STORES}
    )


def _claude_write_ask_rule_sets() -> tuple[tuple[str, ...], frozenset[str]]:
    """:func:`_claude_write_ask_rules` and :func:`_claude_cut_first_write_asks` from ONE
    root lookup, so the second cannot be lost on its own. Blocking; call it off the loop."""
    targets, later = write_protected_home_target_split(native_allow_stores.ASK_CUT_FIRST_LEAVES)
    return _write_ask_rules_for(targets), _cut_first_rules_for(later)


def _respelled_home_asks(rules: Collection[str]) -> frozenset[str]:
    """The *rules* under the resolved home folder that repeat one under the home as written.

    Where the home folder is a symlink (``/home/u`` to ``/data/home/u``), the target sets
    name each row under both spellings. Claude Code matches a rule under the written one
    against a file opened by either, a row that is itself a symlink included. The reverse
    does not hold: a rule under the resolved spelling misses a ``Read`` through the written
    one when the file is a symlink (both measured on Claude Code 2.1.331 and 2.1.333). So
    the written spelling is the one that stays. Empty where the two are the same. Blocking
    (resolves the home); call it off the loop.
    """
    if not rules:
        return frozenset()
    home = str(Path.home())
    written, resolved = _claude_root_pattern(home), _claude_root_pattern(os.path.realpath(home))
    if written == resolved:
        return frozenset()
    present = set(rules)
    repeats: set[str] = set()
    for rule in present:
        tool, _, pattern = rule.partition("(")
        if pattern.startswith(f"{resolved}/"):
            if f"{tool}({written}{pattern[len(resolved):]}" in present:
                repeats.add(rule)
    return frozenset(repeats)


async def _prepare_claude_write_asks(client: ClaudeAcpClient) -> None:
    """Build the session's write-protected ask rules before its launch, off the loop.

    Every session gets them, a Side Chat one too, so sibling seeds stay equal. Fail
    open: rules that cannot be built in time leave the session without them, with one
    warning, and the session still starts; the credential-path asks are unaffected.
    Runs after the credential-path build, so it also records which rules of either set
    repeat another (``_claude_respelled_asks``); with that unread, none counts as one.
    """
    client._claude_write_asks = ()
    client._claude_write_asks_cut_first = frozenset()
    client._claude_respelled_asks = frozenset()
    try:
        rules, cut_first = await asyncio.wait_for(
            asyncio.to_thread(_claude_write_ask_rule_sets),
            timeout=_CLAUDE_WRITE_ASK_BUILD_TIMEOUT_S,
        )
    except (OSError, RuntimeError, ValueError, asyncio.TimeoutError) as exc:
        client._claude_file_asks_incomplete = True
        logger.warning(
            "the write-protected ask rules of a claude session could not be built "
            "(%s), so this session's file-edit tools reach those files without asking Crew",
            type(exc).__name__,
        )
        rules, cut_first = (), frozenset()
    client._claude_write_asks = rules
    client._claude_write_asks_cut_first = cut_first
    try:
        client._claude_respelled_asks = await asyncio.wait_for(
            asyncio.to_thread(_respelled_home_asks, _own_claude_file_asks(client)),
            timeout=_CLAUDE_WRITE_ASK_BUILD_TIMEOUT_S,
        )
    except (OSError, RuntimeError, ValueError, asyncio.TimeoutError) as exc:
        logger.debug("the home folder's spellings could not be read (%s)", type(exc).__name__)


def _log_cut_first_write_asks_over_argv_budget() -> None:
    logger.warning(
        "the write-protected ask rules would make this claude session's options too "
        "long for the command line, so its options go without those cut first"
    )


def _cut_first_too(warn: Callable[[], None] | None) -> Callable[[], None]:
    """*warn*, after the warning that the write-protected asks cut first are left out."""

    def both() -> None:
        _log_cut_first_write_asks_over_argv_budget()
        if warn:
            warn()

    return both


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
    *,
    own: _OwnAsks | None = None,
) -> dict[str, Any]:
    """Envelope *settings* with as many of the session's own file asks as *fits* allows.

    Both sets if they fit the command line; else the first of :func:`_ask_cuts` that
    fits, or the last one, with its warning. *own* is what the cuts read (by default
    :func:`_own_ask_sets`).
    """
    asks = (
        *getattr(client, "_claude_credential_asks", ()),
        *getattr(client, "_claude_write_asks", ()),
    )
    carried = _with_asks(settings, asks)
    if fits(carried):
        return carried
    warn: Callable[[], None] | None = None
    for cut, warn in _ask_cuts(own or _own_ask_sets(client), log_credential_over):
        kept = [rule for rule in asks if rule not in cut]
        carried = _with_asks(settings, kept) if kept else settings
        if fits(carried):
            break
    if warn:
        warn()
    return carried


#: ``(credential-path, write-protected, repeats, cut first)``: a session's own ask rules,
#: those of either set that only spell the home folder a second way
#: (:func:`_respelled_home_asks`) or otherwise protect nothing the session mounts, which the
#: cuts drop first, and the write-protected ones they drop before the rest of that set.
_OwnAsks = tuple[set[str], set[str], Collection[str], Collection[str]]


def _own_ask_sets(client: object) -> _OwnAsks:
    """The :data:`_OwnAsks` this session built itself."""
    return (
        set(getattr(client, "_claude_credential_asks", ())),
        set(getattr(client, "_claude_write_asks", ())),
        getattr(client, "_claude_respelled_asks", frozenset()),
        getattr(client, "_claude_write_asks_cut_first", frozenset()),
    )


def _ask_cuts(
    own: _OwnAsks, log_credential_over: Callable[[], None]
) -> list[tuple[set[str], Callable[[], None] | None]]:
    """What to leave out of settings past the command-line budget: each cut to try, in
    order, with the warning it needs. The last one is taken whether or not it fits,
    unless its warning (*log_credential_over*) refuses the session instead.

    The write-protected asks go before the credential-path ones, and a set's repeats
    before the set. A set is cut to its repeats only where it would otherwise go whole.
    So the credential-path asks keep both spellings while they fit alone, even where
    cutting both sets' repeats would make room for the write-protected ones: a Claude Code
    that matched only the spelling in a rule still asks for every path it did before.
    The write-protected asks to cut first go, repeats first, before any other cut, and
    stay out of each later one, so each later cut keeps what it keeps without them. Each
    cut past their repeats warns that they go, then as the same cut warns without them.
    """
    credential, write, respelled, cut_first = own
    first = write & set(cut_first)
    cuts: list[tuple[set[str], Callable[[], None] | None]] = []
    if first:
        if first & set(respelled):
            cuts.append((first & set(respelled), None))
        cuts.append((first, _log_cut_first_write_asks_over_argv_budget))
        rest = _ask_cuts((credential, write - first, respelled, ()), log_credential_over)
        return [*cuts, *((cut | first, _cut_first_too(warn)) for cut, warn in rest)]
    write_repeats, credential_repeats = write & set(respelled), credential & set(respelled)
    if write_repeats:
        cuts.append((write_repeats, None))
    if write:
        cuts.append((write, _log_write_asks_over_argv_budget))
    if credential_repeats:
        if write:
            cuts.append((credential_repeats | write_repeats, None))
        cuts.append(
            (credential_repeats | write, _log_write_asks_over_argv_budget if write else None)
        )
    if credential:
        cuts.append((credential | write, log_credential_over))
    return cuts


def _fit_inline_own_file_asks(
    own: _OwnAsks,
    inline: dict[str, Any],
    project_asks: set[str],
    *,
    side: bool,
    fits: _Fits,
    log_credential_over: Callable[[], None],
) -> None:
    """Drop the session's own file asks the exclusion's inline settings cannot carry.

    A Side Chat carries deny rules for the credential paths instead, so both sets go.
    Otherwise, past the command-line budget (*fits*), the first of :func:`_ask_cuts` that
    fits goes, or the last one, with its warning. A project file's own rules
    (*project_asks*) stay, since leaving those out is what the later re-read refuses.
    *own* is the session's own asks (:func:`_own_ask_sets`), or the sets an auxiliary
    request builds the same way.
    """
    permissions = inline.get("permissions")
    asks = permissions.get("ask") if isinstance(permissions, dict) else None

    def strip(rules: set[str]) -> None:
        if isinstance(permissions, dict) and isinstance(asks, list):
            permissions["ask"] = [r for r in asks if r not in rules or r in project_asks]

    if side:
        strip(own[0] | own[1])
        return
    if fits(inline):
        return
    warn: Callable[[], None] | None = None
    for cut, warn in _ask_cuts(own, log_credential_over):
        strip(cut)
        if fits(inline):
            break
    if warn:
        warn()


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


def _shorten_project_settings(client: object) -> str:
    """How a size refusal tells the person to shorten what the project's files add.

    Name the files the exclusion left out, with their rule counts, unless the
    folder's settings hold carries rules that cannot be attributed to a file.
    """
    hold = getattr(client, "_claude_project_settings_hold", None)
    if (hold is None or not hold.restrictions) and getattr(
        client, "_claude_local_settings_excluded", False
    ):
        named = [
            f"{os.path.join('.claude', name)} ({count} deny/ask rules)"
            for name, count in getattr(client, "_claude_rules_files", ())
        ]
        if named:
            return f"shorten or move away {' and '.join(named)}"
    return "shorten the project's .claude settings files"


def _refuse_settings_past_arg_limit(
    client: ClaudeAcpClient, options: dict[str, Any], version: str, within_limit: _Fits
) -> None:
    """Raise ``AcpToolGateUnroutable`` where *options*' ``settings`` would fail the spawn.

    That is past the argument limit (*within_limit*), where the spawn fails (``E2BIG`` on
    Linux), on an adapter whose *version* is plain x.y.z below 0.114.0, for a CLI that the
    launch, the session's own or the shared runtime's, names in
    ``CLAUDE_CODE_EXECUTABLE`` (``_claude_cli_named``): there Crew never names stdin,
    and the adapter's own choice is ``--settings``. A version that is not plain x.y.z
    and the adapter's own bundled CLI, for which it picks stdin (``cliDelivery`` in
    0.113.0), keep the delivery left to the adapter.
    """
    from kiro_crew.acp.harness.claude import settings_go_over_stdin
    from kiro_crew.acp.transport_errors import AcpToolGateUnroutable

    # A shared process started before the upgrade goes on running the old adapter.
    shared = not getattr(client, "_claude_restarts_on_stdin_refusal", False)
    restart = ", and restart the gateway" if shared else ""
    settings = options.get("settings")
    if (
        isinstance(settings, dict)
        and getattr(client, "_claude_cli_named", False)
        and re.fullmatch(r"\d{1,9}\.\d{1,9}\.\d{1,9}", version)
        and not settings_go_over_stdin(version)
        and not within_limit(settings)
    ):
        raise AcpToolGateUnroutable(
            "this claude session's settings are too long for the command line, where "
            "claude-agent-acp below 0.114.0 puts them; the session was not started. To "
            "start it, upgrade claude-agent-acp to 0.114.0 or later, which takes the "
            f"settings over stdin{restart}, or {_shorten_project_settings(client)}",
            transient=False,
            user_worded=True,
        )
