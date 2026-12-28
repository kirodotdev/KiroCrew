"""A session's own working directory: the folder an app's conversation runs in.

An app that makes a conversation through ``POST /v1/conversations`` may give it a
working directory (``crew.workdir``) inside a folder its grant gives
(``crew_api_conversations``). Every turn of that conversation admits the folder
again (:func:`recheck`) and binds it to the session key it runs on (:func:`bind`)
before its session exists; the turn runs there at the host's own sandbox tier:

* **The folder never reaches past the grant.** The working directory sits strictly
  inside one of the workspace's roots, the folders the grant gives a session at all.
* **Paths are taken as they are.** A working directory or root is absolute, already
  normalised, an existing directory, and has no symbolic link anywhere in it
  (``realpath(path) == path``). The identity the working directory had when its turn
  started (``st_dev``, ``st_ino``) is pinned, and the launch refuses the spawn when the
  name reaches another directory by then (:func:`refuse_moved`), before anything is
  made or written there.
* **No engine settings.** A working directory, or a folder between it and its root,
  that holds an engine's own agent, tool, permission or MCP settings is refused when
  the turn is admitted and again at each spawn (:func:`_refuse_engine_config`).
* **One process each.** A bound session takes no pooled process and joins no shared
  chat runtime: both were spawned in another folder
  (``session_allocation_parts.cold_start_reads``, ``acp.chat_runtime_sharing``).

The registry is memory only and lives in the gateway process: a restart forgets every
binding, and with it the turns that were running (a restart stops them).
"""

from __future__ import annotations

import os
import re
import stat
import threading
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Final

from kiro_crew import platform_compat

#: The longest path a working directory may name, in characters: with it a
#: conversation's reply stays well inside the reply that an Idempotency-Key retry is
#: answered with (``crew_api_idempotency``), so a retry never makes a second
#: conversation. ``crew-public`` spec ``ConversationWorkspace``.
MAX_PATH_CHARS: Final = 1024
_NOT_NORMAL_PATH: Final = (
    "must be an absolute path in its normal form (for example no . or .., no redundant "
    "separator, no trailing separator except at a filesystem root, and backslashes on Windows)"
)


class WorkspaceRefused(ValueError):
    """A workspace that is not allowed, with the contract error code that says why."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class SessionWorkspace:
    """What one session runs in: the grant roots its working directory sits in, and
    that working directory."""

    roots: tuple[str, ...]
    workdir: str
    #: The working directory's ``(st_dev, st_ino)`` as :func:`check_workspace` admitted
    #: it. Not kept in a record and not compared: a kept workspace is admitted again,
    #: and pinned again, by each turn.
    pinned: tuple[int, int] | None = field(default=None, compare=False)


def _refuse(code: str, message: str) -> WorkspaceRefused:
    return WorkspaceRefused(code, message)


def _within(path: str, parent: str) -> bool:
    """Whether *path* is strictly below *parent*; both canonical."""
    return path.startswith(parent.rstrip(os.sep) + os.sep)


def _real_directory(path: object, what: str) -> str:
    """*path* when it is an absolute, normalised directory with no link in it.

    Blocking. Raises :class:`WorkspaceRefused` otherwise.
    """
    return _pinned_directory(path, what)[0]


def _pinned_directory(path: object, what: str) -> tuple[str, int, int]:
    """:func:`_real_directory`, with the identity the checked name had."""
    if not isinstance(path, str) or not path or "\x00" in path:
        raise _refuse("invalid_request", f"{what} must be a non-empty path")
    if len(path) > MAX_PATH_CHARS:
        raise _refuse("invalid_request", f"{what} is longer than {MAX_PATH_CHARS} characters")
    if not os.path.isabs(path) or os.path.normpath(path) != path:
        raise _refuse("invalid_request", f"{what} {_NOT_NORMAL_PATH}")
    try:
        info = os.lstat(path)
        real = os.path.realpath(path)
    except (UnicodeError, ValueError):
        raise _refuse("invalid_request", f"{what} is not a path this host can name") from None
    except OSError:
        raise _refuse("mount_not_found", f"{what} is not an existing directory") from None
    if stat.S_ISLNK(info.st_mode) or real != path:
        raise _refuse("mount_is_link", f"{what} goes through a symbolic link")
    if not stat.S_ISDIR(info.st_mode):
        raise _refuse("mount_not_found", f"{what} is not an existing directory")
    return path, info.st_dev, info.st_ino


def checked_roots(roots: Iterable[str]) -> tuple[str, ...]:
    """*roots* as the folders a working directory may sit in. Blocking.

    A root that is not an existing real directory holds no working directory at all,
    so it is refused here rather than dropped.
    """
    return tuple(dict.fromkeys(_real_directory(root, "a granted folder") for root in roots))


def _written_path(path: object, what: str) -> str:
    """*path* when it is written as an absolute, normalised path; reads no filesystem."""
    if not isinstance(path, str) or not path or "\x00" in path:
        raise _refuse("invalid_request", f"{what} must be a non-empty path")
    if not os.path.isabs(path) or os.path.normpath(path) != path:
        raise _refuse("invalid_request", f"{what} {_NOT_NORMAL_PATH}")
    return path


#: What an engine reads from its working directory, or from a folder above it, as its
#: own agent, tool, permission or MCP settings, in a folder the App and the turn can
#: write: Claude Code loads ``.claude/settings.json`` and ``.claude/settings.local.json``
#: (``agent_sdk.claude_project_settings_gate``) and every ``.mcp.json`` from its folder
#: up (``project_mcp_approvals.claude_mcp_json_folders``); codex layers each
#: ``.codex/config.toml`` from the project root down (``acp.harness.codex.
#: _codex_project_config_files``). kiro-cli's ``.kiro/agents`` and ``.kiro/settings``
#: are judged by :func:`_kiro_config_entry`. Instruction files (``CLAUDE.md``,
#: ``AGENTS.md``, ``.kiro/steering``) are only text.
ENGINE_CONFIG_ENTRIES: Final = (
    os.path.join(".claude", "settings.json"),
    os.path.join(".claude", "settings.local.json"),
    ".mcp.json",
    ".codex",
)
#: The files Kiro Crew itself writes into a kiro-family session's ``.kiro/settings``
#: before each spawn (``session_work_dir._RESIDUE_FILES``): the ``cli.json`` overlay,
#: whose keys pick a model, effort and resources and grant no tool, and its lock.
_KIRO_SETTINGS_OWN: Final = frozenset({"cli.json", ".kirocrew-cli-settings.lock"})
#: The temp file ``atomic_write`` stages beside ``cli.json`` while another turn's
#: overlay is being written (``_mkstemp_at``'s ``.<8>.tmp``, ``tempfile.mkstemp``'s
#: ``tmp<8>.tmp``). kiro-cli reads no ``.tmp`` file, so one is not engine settings.
_KIRO_SETTINGS_STAGED: Final = re.compile(r"(?:\.[A-Za-z0-9_]{8}|tmp[a-z0-9_]{8})\.tmp")


def _kiro_config_entry(folder: str) -> str | None:
    """The kiro-cli settings in *folder* that would choose the turn's agent or MCP
    servers, or ``None``. kiro-cli resolves ``--agent`` against ``.kiro/agents``
    (``agent_parts.spec_lookup._project_shadow_of``) and creates that folder empty
    itself, so only an entry in it counts; in ``.kiro/settings`` anything but Kiro
    Crew's own files counts (``mcp.json`` above all)."""
    agents = os.path.join(folder, ".kiro", "agents")
    try:
        # Kiro Crew writes into ``.kiro/settings`` and ``.claude`` before a spawn, so
        # neither may be a link that leads out of the folder.
        for name in (".kiro", os.path.join(".kiro", "settings"), ".claude"):
            path = os.path.join(folder, name)
            if os.path.lexists(path) and (
                platform_compat.is_link_or_junction(path)
                or not stat.S_ISDIR(os.lstat(path).st_mode)
            ):
                return path
        if os.path.lexists(agents) and (
            not stat.S_ISDIR(os.lstat(agents).st_mode) or os.listdir(agents)
        ):
            return agents
        settings = os.path.join(folder, ".kiro", "settings")
        if os.path.lexists(settings):
            if not stat.S_ISDIR(os.lstat(settings).st_mode):
                return settings
            for name in os.listdir(settings):
                path = os.path.join(settings, name)
                if name in _KIRO_SETTINGS_OWN:
                    if not stat.S_ISREG(os.lstat(path).st_mode):
                        return path
                elif not _KIRO_SETTINGS_STAGED.fullmatch(name):
                    return path
                else:
                    try:
                        if not stat.S_ISREG(os.lstat(path).st_mode):
                            return path
                    except FileNotFoundError:
                        continue  # renamed into cli.json since the listing
    except OSError:
        return os.path.join(folder, ".kiro")
    return None


def _claude_seed_is_crews(path: str) -> bool:
    """Whether *path*, a ``.claude/settings.local.json``, is the seed Kiro Crew wrote
    for its own Claude session there (``seed_provenance``)."""
    from kiro_crew.agent_sdk.claude_project_settings_gate import local_seed_is_crews

    try:
        return local_seed_is_crews(os.path.dirname(os.path.dirname(path)))
    except (OSError, ValueError):
        return False


def _refuse_engine_config(workdir: str, roots: Sequence[str]) -> None:
    """Refuse a working directory when it, or a folder between it and the grant root
    that holds it (the root included), holds an engine's own settings: the App can
    write all of those folders."""
    # The outermost root that holds it, whatever order the roots were given in.
    holding = [r for r in roots if workdir == r or _within(workdir, r)]
    root = min(holding, key=len) if holding else workdir
    folder = workdir
    while True:
        found = _kiro_config_entry(folder)
        for entry in ENGINE_CONFIG_ENTRIES:
            path = os.path.join(folder, entry)
            if found is None and os.path.lexists(path):
                if entry.endswith("settings.local.json") and _claude_seed_is_crews(path):
                    continue
                found = path
        if found is not None:
            raise _refuse(
                "mount_forbidden",
                f"{found} is an engine's own settings, which the turn would run with",
            )
        if folder == root or os.path.dirname(folder) == folder:
            return
        folder = os.path.dirname(folder)


def check_workspace(workdir: object, roots: Sequence[str]) -> SessionWorkspace:
    """The workspace a request asks for, or :class:`WorkspaceRefused`. Blocking.

    *workdir* is the request's ``crew.workdir``. *roots* are the folders the caller's
    grant gives a session; with none, any working directory is
    ``workspace_not_granted``.

    A path is judged as written, and against the roots by its spelling, before the
    filesystem is read: a path outside the grant is refused the same whether it exists
    or not.
    """
    if not isinstance(workdir, str):
        raise _refuse("invalid_request", "crew.workdir must be a path")
    if not roots:
        raise _refuse(
            "workspace_not_granted",
            "this app's grant gives no folder a conversation can work in",
        )
    canonical_roots = checked_roots(roots)
    path = _written_path(workdir, "crew.workdir")
    if not any(_within(path, root) for root in canonical_roots):
        raise _refuse("mount_outside_grant", "crew.workdir is not inside a folder this grant gives")
    _path, dev, ino = _pinned_directory(path, "crew.workdir")
    _refuse_engine_config(path, canonical_roots)
    return SessionWorkspace(roots=canonical_roots, workdir=path, pinned=(dev, ino))


def served(workspace: SessionWorkspace) -> dict[str, Any]:
    """The ``crew`` fields a conversation answers with for *workspace*."""
    return {"workdir": workspace.workdir}


def to_record(workspace: SessionWorkspace) -> dict[str, Any]:
    """*workspace* as a conversation record keeps it."""
    return {"roots": list(workspace.roots), "workdir": workspace.workdir}


def from_record(raw: object) -> SessionWorkspace:
    """A kept workspace, or ``ValueError``: a record is never half believed."""
    if not isinstance(raw, Mapping) or set(raw) != {"roots", "workdir"}:
        raise ValueError("workspace record has the wrong fields")
    roots, workdir = raw["roots"], raw["workdir"]
    if not isinstance(roots, list) or not roots:
        raise ValueError("workspace record has a wrong value")
    if not all(isinstance(r, str) and os.path.isabs(r) for r in roots):
        raise ValueError("workspace record has a wrong root")
    if not isinstance(workdir, str) or not os.path.isabs(workdir):
        raise ValueError("workspace record has a wrong working directory")
    return SessionWorkspace(roots=tuple(roots), workdir=workdir)


def roots_still_given(workspace: SessionWorkspace, roots: Iterable[str]) -> list[str]:
    """The roots of *workspace* that are among *roots*, the folders its grant gives now;
    ``[]`` when none of those holds its working directory, so the grant does not give
    it now."""
    now = set(roots)
    still = [r for r in workspace.roots if r in now]
    return still if any(_within(workspace.workdir, r) for r in still) else []


def recheck(workspace: SessionWorkspace, roots: Sequence[str]) -> SessionWorkspace:
    """*workspace* admitted again for one turn, with its working directory pinned now.
    Blocking.

    Refuses a kept *workspace* that its grant would not give now: a kept root that
    holds its working directory must still be among *roots*, the folders the grant
    gives today, and the working directory must still pass :func:`check_workspace`
    against the kept roots still given, the same set it was admitted with less any
    the grant dropped. A dropped root that does not hold the working directory
    changes nothing for this conversation.
    """
    still = roots_still_given(workspace, checked_roots(roots) if roots else ())
    if not still:
        raise _refuse(
            "workspace_not_granted", "this grant does not give the conversation's folder now"
        )
    return check_workspace(workspace.workdir, still)


# --- the registry ------------------------------------------------------------------

_LOCK = threading.Lock()
_BOUND: dict[str, SessionWorkspace] = {}


def bind(session_key: str, workspace: SessionWorkspace) -> None:
    """Run *session_key*'s session in *workspace*. A key already bound is refused."""
    if not session_key:
        raise ValueError("a workspace needs a session key")
    with _LOCK:
        if session_key in _BOUND:
            raise ValueError("this session already has a workspace")
        _BOUND[session_key] = workspace


def unbind(session_key: str) -> None:
    """Forget *session_key*'s workspace; a key with none is left as it is."""
    with _LOCK:
        _BOUND.pop(session_key, None)


def workspace_of(session_key: str | None) -> SessionWorkspace | None:
    """The workspace *session_key*'s session runs in, or ``None``."""
    if not session_key:
        return None
    with _LOCK:
        return _BOUND.get(session_key)


def gateway_may_write(work_dir: str, path: str) -> bool:
    """Whether the gateway may write *path* on behalf of a session working in
    *work_dir*: always, unless *work_dir* is a bound conversation's working directory,
    and then only inside it while it is still the folder its turn admitted."""
    # Matched by the name as written and as it resolves now, so a working directory
    # replaced by a link since its turn was admitted still finds its conversation.
    names = {os.path.normpath(work_dir), os.path.realpath(work_dir)}
    path = os.path.realpath(path)
    with _LOCK:
        bound = [ws for ws in _BOUND.values() if ws.workdir in names]
    return all(
        (path == ws.workdir or _within(path, ws.workdir)) and _still_admitted(ws) for ws in bound
    )


def _still_admitted(workspace: SessionWorkspace) -> bool:
    """Whether the working directory's name still reaches, with no link, the folder its
    turn admitted. A working directory with no admitted identity is not. Blocking."""
    if workspace.pinned is None:
        return False
    try:
        info = os.lstat(workspace.workdir)
    except (OSError, ValueError):
        return False
    return stat.S_ISDIR(info.st_mode) and (info.st_dev, info.st_ino) == workspace.pinned


def refuse_moved(session_key: str | None, work_dir: str | os.PathLike[str] | None = None) -> None:
    """Refuse the spawn of *session_key*'s session when its working directory is
    missing, is another folder than the one its turn admitted, has become a link, or
    holds an engine's own settings (:func:`_refuse_engine_config`). Blocking. The
    launch runs it before it prepares, writes or creates anything there
    (``acp.launch.refuse_moved_workspace``), so a folder put at the name since, or a
    folder removed since, is never written into or made again. A session with no
    workspace is left as it is.

    *work_dir*, when given, is the directory the process is about to run in: a bound
    session whose process would run anywhere but its working directory is refused too,
    so its turn never runs against another folder."""
    workspace = workspace_of(session_key)
    if workspace is None:
        return
    if work_dir is not None and _spelled(work_dir) != _spelled(workspace.workdir):
        raise _refuse(
            "mount_not_found",
            f"this session would run in another folder than {workspace.workdir}",
        )
    if not _still_admitted(workspace):
        raise _refuse("mount_not_found", f"{workspace.workdir} is not the folder its turn admitted")
    _real_directory(workspace.workdir, "the working directory")
    # Read again at every spawn: a turn may have written one since it was admitted.
    _refuse_engine_config(workspace.workdir, workspace.roots)


def _spelled(path: str | os.PathLike[str]) -> str:
    """*path* as an absolute, normalised name in this host's case; reads no filesystem."""
    return os.path.normcase(os.path.normpath(os.path.abspath(os.fspath(path))))


def confined(session_key: str | None) -> bool:
    """Whether *session_key*'s session runs in a workspace."""
    return workspace_of(session_key) is not None
