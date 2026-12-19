"""A session's own folders and sandbox level: what an app's conversation runs in.

An app that makes a conversation through ``POST /v1/conversations`` may give it a
sandbox level (``crew.sandbox``, only ``strict``) and a set of folders
(``crew.mounts``, each ``read`` or ``read_write``, and ``crew.workdir``)
(``crew_api_conversations``). Every turn of that conversation binds them to the
session key it runs on (:func:`bind`) before its session exists, and the launch of
that session's agent process reads them back (:func:`launch_masks`):

* **The tier only goes up.** A bound session runs at :data:`TIER` or stricter: the
  provider factory raises the host's tier for it (:func:`raised_tier`), the governance
  floor still clamps it further up, and a launch that cannot apply the tier refuses
  the spawn (``acp.launch``). Nothing here can make a session looser than the host.
* **Mounts never reach past the grant.** Each mount sits strictly inside one of the
  workspace's roots, the folders the grant may show a session at all. Every root is
  hidden from the process and only the mounts are opened again, read-write or
  read-only, so a session of one project does not see the checkouts of another beside
  its own. A conversation with mounts always runs at :data:`TIER`.
* **Paths are taken as they are.** A mount or root is absolute, already normalised,
  an existing directory, and has no symbolic link anywhere in it
  (``realpath(path) == path``). No mount holds or sits inside another. The identity
  each mount had when its turn started (``st_dev``, ``st_ino``) goes to the sandbox,
  which refuses the spawn when the name reaches another directory by then
  (``sandbox_launcher_parts.mask_stages``).
* **One process each.** A bound session takes no pooled process and joins no shared
  chat runtime: both were spawned without its masks
  (``session_allocation_parts.cold_start_reads``, ``acp.chat_runtime_sharing``).
* **It starts no other work.** Work the gateway would start for the session on its
  own (a spawned agent, a new session, a workflow, a scheduled job) would run without
  these masks, so an internal request made as a bound session is refused
  (``dashboard.token_auth``), except the few that only report on the session itself
  (:data:`ALLOWED_INTERNAL_PATHS`).

The registry is memory only and lives in the gateway process: a restart forgets every
binding, and with it the turns that were running (a restart stops them).
"""

from __future__ import annotations

import dataclasses
import os
import stat
import threading
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Final

from kiro_crew import platform_compat

#: The one tier a conversation may ask for, and the tier every conversation with
#: mounts runs at.
TIER: Final = "strict"
#: The two ways a mount can be opened.
READ: Final = "read"
READ_WRITE: Final = "read_write"
ACCESS: Final = (READ, READ_WRITE)
#: The most mounts a conversation has, and the longest path one may name, in
#: characters: with them a conversation's reply stays well inside the reply that an
#: Idempotency-Key retry is answered with (``crew_api_idempotency``), so a retry
#: never makes a second conversation. ``crew-public`` spec ``ConversationWorkspace``.
MAX_MOUNTS: Final = 8
MAX_PATH_CHARS: Final = 1024

#: Internal routes a bound session may still call: none of them starts work.
ALLOWED_INTERNAL_PATHS: Final = frozenset({"/api/session-keepalive"})


class WorkspaceRefused(ValueError):
    """A workspace that is not allowed, with the contract error code that says why."""

    def __init__(self, code: str, message: str, param: str | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.param = param


@dataclass(frozen=True)
class Mount:
    """One folder a session sees: its canonical path and whether it may write there."""

    path: str
    writable: bool

    def served(self) -> dict[str, str]:
        return {"path": self.path, "access": READ_WRITE if self.writable else READ}


@dataclass(frozen=True)
class SessionWorkspace:
    """What one session runs in: the roots it hides, the mounts it opens again, its
    working directory, and the tier it runs at. ``mounts`` empty: the tier alone."""

    roots: tuple[str, ...] = ()
    mounts: tuple[Mount, ...] = ()
    workdir: str = ""
    tier: str = TIER
    #: The folders hidden whole when the turn starts, of which only the mounts are
    #: reopened: each root, or a folder holding it. Empty: the roots themselves.
    screens: tuple[str, ...] = field(default=(), compare=False)
    #: Each mount's ``(path, st_dev, st_ino)`` as :func:`check_workspace` admitted it.
    #: Not kept in a record and not compared: a kept workspace is admitted again, and
    #: pinned again, by each turn.
    ids: tuple[tuple[str, int, int], ...] = field(default=(), compare=False)


@dataclass(frozen=True)
class WorkspaceMasks:
    """What the launch adds for a bound session: folders to hide, folders to open
    again read-only and read-write, the identity each opened folder must have, and the
    tier its process must be wrapped at."""

    hidden: tuple[str, ...]
    readonly: tuple[str, ...]
    writable: tuple[str, ...]
    ids: tuple[tuple[str, int, int], ...]
    #: The tier the process must be wrapped at.
    tier: str = TIER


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
        raise _refuse("invalid_request", f"{what} must be an absolute path written without . or ..")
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
    """*roots* as the folders a workspace may open mounts in. Blocking.

    A root that is not an existing real directory gives no mount at all, so it is
    refused here rather than dropped.
    """
    kept = tuple(dict.fromkeys(_real_directory(root, "a granted folder") for root in roots))
    return kept


def _written_path(path: object, what: str) -> str:
    """*path* when it is written as an absolute, normalised path; reads no filesystem."""
    if not isinstance(path, str) or not path or "\x00" in path:
        raise _refuse("invalid_request", f"{what} must be a non-empty path")
    if not os.path.isabs(path) or os.path.normpath(path) != path:
        raise _refuse("invalid_request", f"{what} must be an absolute path written without . or ..")
    return path


def mounts_supported() -> bool:
    """Whether this host's sandbox can open a mount as the very folder a turn admitted.

    Only Linux's namespace launcher opens each window from a descriptor it pinned and
    compares the inode (``sandbox_launcher_parts.mask_stages``). macOS Seatbelt opens
    a window by its path, so a folder replaced after the check would be opened; mounts
    are refused there, and the strict tier alone stays available.
    """
    import sys

    return sys.platform.startswith("linux")


def _overlaps(path: str, other: str) -> bool:
    return path == other or _within(path, other) or _within(other, path)


def _owner_sealed(path: str, readonly: Sequence[str]) -> bool:
    """Whether the owner's read-only layer touches *path*: a read-only folder at, above
    or below it. A writable mount there is refused whatever the owner's write
    exceptions (``agent.sandbox_readonly_exceptions``) say: the sandbox judges those
    against rules this check cannot see (it refuses one that holds a Kiro Crew folder,
    and re-seals a read-only folder nested in one), and a window opened over a seal
    would be bound back over it."""
    return any(_overlaps(path, seal) for seal in readonly)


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
                if name not in _KIRO_SETTINGS_OWN or not stat.S_ISREG(os.lstat(path).st_mode):
                    return path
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
    root = next((r for r in roots if workdir == r or _within(workdir, r)), workdir)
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


def check_workspace(
    mounts: object,
    workdir: object,
    roots: Sequence[str],
    *,
    forbidden: Sequence[str] = (),
    readonly: Sequence[str] = (),
    sealed: Sequence[str] = (),
) -> SessionWorkspace:
    """The workspace a request asks for, or :class:`WorkspaceRefused`. Blocking.

    *mounts* is the request's ``crew.mounts`` list and *workdir* its ``crew.workdir``
    (``None`` for the default). *roots* are the folders the caller's grant may show a
    session; with none, any mount is ``workspace_not_granted``. *forbidden* are folders
    no mount may hold or sit inside: the sandbox's own masks and the caller's declared
    secrets, which a window would otherwise open or lose writes under. *readonly* are the
    owner's read-only folders (``agent.sandbox_readonly_paths``): a ``read_write``
    mount that overlaps one is refused (:func:`_owner_sealed`). *sealed* are folders a
    ``read_write`` mount may never overlap either: the App's own ``agentReadOnlyDirs``.

    A path is judged as written, and against the roots by its spelling, before the
    filesystem is read: a path outside the grant is refused the same whether it exists
    or not.
    """
    if not isinstance(mounts, list) or not mounts:
        raise _refuse("invalid_request", "crew.mounts must be a non-empty list")
    if len(mounts) > MAX_MOUNTS:
        raise _refuse("invalid_request", f"crew.mounts holds more than {MAX_MOUNTS} folders")
    if not mounts_supported():
        raise _refuse(
            "capability_unavailable",
            "this Kiro Crew's sandbox cannot hold a folder to the one it checked, so it "
            "cannot mount folders",
        )
    if not roots:
        raise _refuse(
            "workspace_not_granted", "this app's grant gives no folder a conversation can mount"
        )
    canonical_roots = checked_roots(roots)
    asked: list[tuple[str, str, bool]] = []
    for index, entry in enumerate(mounts):
        where = f"crew.mounts[{index}]"
        if not isinstance(entry, dict) or set(entry) - {"path", "access"}:
            raise _refuse("invalid_request", f"{where} must be an object with path and access")
        access = entry.get("access", READ)
        if access not in ACCESS:
            raise _refuse("invalid_request", f"{where}.access must be read or read_write")
        path = _written_path(entry.get("path"), f"{where}.path")
        if not any(_within(path, root) for root in canonical_roots):
            raise _refuse(
                "mount_outside_grant", f"{where}.path is not inside a folder this grant gives"
            )
        asked.append((where, path, access == READ_WRITE))
    # Sorted by components, a folder's descendants follow it, so nesting is one pass.
    ordered = sorted(asked, key=lambda item: item[1].split(os.sep))
    for (_w, before, _a), (where, after, _b) in zip(ordered, ordered[1:]):
        if after == before or _within(after, before):
            raise _refuse("invalid_request", f"{where}.path is or holds another mount")
    if not isinstance(workdir, (str, type(None))):
        raise _refuse("invalid_request", "crew.workdir must be a path")
    if workdir is not None:
        written = _written_path(workdir, "crew.workdir")
        # One of the mounts, so the identity the turn admits is the folder it runs in.
        if not any(written == path for _w, path, _a in asked):
            raise _refuse("invalid_request", "crew.workdir must be one of the mounts")
    picked: list[Mount] = []
    ids: list[tuple[str, int, int]] = []
    for where, path, writable in asked:
        for mask in forbidden:
            if _overlaps(path, mask):
                raise _refuse("mount_forbidden", f"{where}.path holds a folder the sandbox hides")
        if writable and any(_overlaps(path, seal) for seal in sealed):
            raise _refuse("mount_forbidden", f"{where}.path is in a folder the App made read-only")
        if writable and _owner_sealed(path, readonly):
            raise _refuse(
                "mount_forbidden", f"{where}.path is in a folder the owner made read-only"
            )
        ids.append(_pinned_directory(path, f"{where}.path"))
        picked.append(Mount(path, writable))
    chosen = (
        next((m.path for m in picked if m.writable), picked[0].path)
        if workdir is None
        else str(workdir)
    )
    if not any(m.path == chosen and m.writable for m in picked):
        # Kiro Crew writes its own settings overlay into a kiro-family engine's working
        # directory before each spawn, so a read-only mount there would be written.
        # shortcut: refused until those files live in a session folder.
        raise WorkspaceRefused(
            "invalid_request",
            "crew.workdir must be a read_write mount; add one, or make this mount read_write",
            param="crew.workdir",
        )
    _refuse_engine_config(chosen, canonical_roots)
    return SessionWorkspace(
        roots=canonical_roots, mounts=tuple(picked), workdir=chosen, ids=tuple(ids)
    )


def readonly_layer() -> tuple[str, ...]:
    """The owner's read-only folders, each spelled as typed and as it resolves now.
    Blocking; reads the config documents the sandbox reads."""
    from kiro_crew.sandbox_tiers import configured_readonly_layer

    sealed, _exceptions = configured_readonly_layer()
    out: list[str] = []
    for raw in sealed:
        if not os.path.isabs(raw):
            continue
        out.append(os.path.normpath(raw))
        try:
            out.append(os.path.realpath(raw))
        except (OSError, ValueError):
            pass
    return tuple(dict.fromkeys(out))


def served(workspace: SessionWorkspace) -> dict[str, Any]:
    """The ``crew`` fields a conversation answers with for *workspace*."""
    out: dict[str, Any] = {"sandbox": workspace.tier}
    if workspace.mounts:
        out["mounts"] = [m.served() for m in workspace.mounts]
        out["workdir"] = workspace.workdir
    return out


def to_record(workspace: SessionWorkspace) -> dict[str, Any]:
    """*workspace* as a conversation record keeps it."""
    return {
        "tier": workspace.tier,
        "roots": list(workspace.roots),
        "mounts": [m.served() for m in workspace.mounts],
        "workdir": workspace.workdir,
    }


def from_record(raw: object) -> SessionWorkspace:
    """A kept workspace, or ``ValueError``: a record is never half believed."""
    if not isinstance(raw, Mapping) or set(raw) != {"tier", "roots", "mounts", "workdir"}:
        raise ValueError("workspace record has the wrong fields")
    roots, mounts, workdir = raw["roots"], raw["mounts"], raw["workdir"]
    if raw["tier"] != TIER or not isinstance(roots, list) or not isinstance(mounts, list):
        raise ValueError("workspace record has a wrong value")
    if not all(isinstance(r, str) and os.path.isabs(r) for r in roots):
        raise ValueError("workspace record has a wrong root")
    picked: list[Mount] = []
    for entry in mounts:
        if (
            not isinstance(entry, Mapping)
            or set(entry) != {"path", "access"}
            or not isinstance(entry["path"], str)
            or entry["access"] not in ACCESS
        ):
            raise ValueError("workspace record has a wrong mount")
        picked.append(Mount(entry["path"], entry["access"] == READ_WRITE))
    if not isinstance(workdir, str) or bool(picked) != bool(workdir) or bool(picked) != bool(roots):
        raise ValueError("workspace record has a wrong working directory")
    return SessionWorkspace(roots=tuple(roots), mounts=tuple(picked), workdir=workdir)


def recheck(
    workspace: SessionWorkspace,
    roots: Sequence[str],
    forbidden: Sequence[str] = (),
    sealed: Sequence[str] = (),
    screens: Sequence[str] = (),
) -> SessionWorkspace:
    """*workspace* admitted again for one turn, with each mount pinned now. Blocking.

    *screens* are folders hidden whole at the turn's start instead of its roots, each
    one a root or a folder that holds one.

    Refuses a kept *workspace* that its grant would not give now: the roots must still
    be among *roots*, the folders the grant gives today, and each mount and the working
    directory must still pass :func:`check_workspace`. The identities read here are the
    ones the sandbox later requires, so a folder replaced after this check refuses the
    spawn rather than being opened.
    """
    if not workspace.mounts:
        return workspace
    now = set(checked_roots(roots)) if roots else set()
    if not set(workspace.roots) <= now:
        raise _refuse(
            "workspace_not_granted", "this grant does not give the conversation's folders now"
        )
    readonly = readonly_layer()
    admitted = check_workspace(
        [m.served() for m in workspace.mounts],
        workspace.workdir,
        workspace.roots,
        forbidden=forbidden,
        readonly=readonly,
        sealed=sealed,
    )
    if screens and not all(any(r == s or _within(r, s) for s in screens) for r in admitted.roots):
        # A screen that holds no root would leave the folders beside a mount in view.
        raise _refuse("workspace_not_granted", "the conversation's folders cannot be hidden now")
    return dataclasses.replace(admitted, screens=checked_roots(screens) if screens else ())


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


def bound_roots() -> tuple[str, ...]:
    """The roots of every workspace bound now, which the sandbox seals around their
    mounts (``sandbox_argv``)."""
    with _LOCK:
        return tuple(dict.fromkeys(r for ws in _BOUND.values() for r in (ws.screens or ws.roots)))


def gateway_may_write(work_dir: str, path: str) -> bool:
    """Whether the gateway may write *path* on behalf of a session working in
    *work_dir*: always, unless *work_dir* is a bound conversation's working directory,
    and then only inside one of that conversation's ``read_write`` mounts that is still
    the folder its turn admitted."""
    # Matched by the name as written and as it resolves now, so a working directory
    # replaced by a link since its turn was admitted still finds its conversation.
    names = {os.path.normpath(work_dir), os.path.realpath(work_dir)}
    path = os.path.realpath(path)
    with _LOCK:
        bound = [ws for ws in _BOUND.values() if ws.mounts and ws.workdir in names]
    return all(
        any(
            m.writable and (path == m.path or _within(path, m.path)) and _still_admitted(ws, m)
            for m in ws.mounts
        )
        for ws in bound
    )


def _still_admitted(workspace: SessionWorkspace, mount: Mount) -> bool:
    """Whether *mount*'s name still reaches, with no link, the folder its turn admitted.
    A mount with no admitted identity is not. Blocking."""
    pinned = {path: (dev, ino) for path, dev, ino in workspace.ids}.get(mount.path)
    if pinned is None:
        return False
    try:
        info = os.lstat(mount.path)
    except (OSError, ValueError):
        return False
    return stat.S_ISDIR(info.st_mode) and (info.st_dev, info.st_ino) == pinned


def confined(session_key: str | None) -> bool:
    """Whether *session_key*'s session runs in a workspace."""
    return workspace_of(session_key) is not None


def raised_tier(session_key: str | None, tier: str) -> str:
    """*tier*, raised to the workspace's for a bound *session_key*."""
    workspace = workspace_of(session_key)
    if workspace is None:
        return tier
    from kiro_crew.mcp_gateway.runtime_confinement import stricter_tier

    return stricter_tier(tier, workspace.tier)


def launch_masks(session_key: str | None) -> WorkspaceMasks | None:
    """What the launch of *session_key*'s process adds, or ``None`` when it is not bound.

    Blocking: each mount is read again here, so a folder that became a link or stopped
    being a directory since the turn started refuses the spawn
    (:class:`WorkspaceRefused`). Each mount goes to the sandbox with the identity its
    turn admitted (:func:`recheck`), never one read now.
    """
    workspace = workspace_of(session_key)
    if workspace is None:
        return None
    if workspace.mounts and not mounts_supported():
        raise _refuse("capability_unavailable", "this sandbox cannot hold a mount to its folder")
    readonly: list[str] = []
    writable: list[str] = []
    pinned = {path: (path, dev, ino) for path, dev, ino in workspace.ids}
    # The owner's read-only layer as the launch applies it: a folder made read-only
    # after the turn was admitted refuses a writable mount of it, since the window
    # would otherwise be bound back over the rule.
    owner_readonly = readonly_layer()
    ids: list[tuple[str, int, int]] = []
    if workspace.mounts:
        if not any(m.path == workspace.workdir and m.writable for m in workspace.mounts):
            raise _refuse("invalid_request", "the working directory is not a read_write mount")
        # Read again at every spawn: a turn may have written one since it was admitted.
        _refuse_engine_config(workspace.workdir, workspace.roots)
    for mount in workspace.mounts:
        _real_directory(mount.path, "a mount")
        if mount.path not in pinned:
            raise _refuse("mount_not_found", "a mount was not pinned when its turn started")
        # The identity the turn admitted, never one read now: the sandbox compares it
        # with what the name reaches at spawn.
        ids.append(pinned[mount.path])
        if mount.writable and _owner_sealed(mount.path, owner_readonly):
            raise _refuse("mount_forbidden", "a mount is in a folder the owner made read-only")
        (writable if mount.writable else readonly).append(mount.path)
    hidden = workspace.screens or workspace.roots
    for root in hidden:
        _real_directory(root, "a granted folder")
    # The gateway's internal-API secret, which a sandboxed process can otherwise read:
    # with it a shell could call the gateway as no session and start work outside
    # these folders. A bound session's own Kiro Crew tools are refused anyway.
    from kiro_crew.sandbox_tiers import app_backend_secret_mask_targets

    return WorkspaceMasks(
        hidden=tuple(dict.fromkeys((*hidden, *app_backend_secret_mask_targets()))),
        readonly=tuple(readonly),
        writable=tuple(writable),
        ids=tuple(ids),
        tier=workspace.tier,
    )
