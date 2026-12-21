"""Hold a folder's own Claude Code settings files until the owner says yes.

Claude Code loads ``<work dir>/.claude/settings.json`` (setting source ``project``)
and ``<work dir>/.claude/settings.local.json`` (``local``) on its own. A cloned
repository controls both, and either can set ``hooks`` (commands Claude Code runs
with no prompt) or ``permissions.allow`` (calls Claude Code approves without asking
Crew's gate). So, as for a KAS folder agent's own hooks, such a file loads only
after the owner's ``on`` for that folder, bound to the file's bytes
(:func:`kiro_crew.project_hooks_consent.claude_settings_consented`). Until then the
session's ``settingSources`` leaves that tier out and the file's ``permissions.deny``
and ``permissions.ask`` rules ride the inline settings, so a held file loses its
grants and keeps its restrictions. The owner's user-level settings are not touched.

A file that sets nothing but ``$schema`` and ``permissions.deny`` / ``ask`` needs no
yes: it can only restrict, so it loads as before. Every other key needs one, so a
key Claude Code adds later is held, not trusted.

shortcut: the bytes are read here and again by Claude Code at ``session/new``, so a
local process that rewrites the file in between is not caught; re-read after
``session/new`` if that ever matters.
"""

from __future__ import annotations

import errno
import logging
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from kiro_crew.acp.claude_settings_sources import read_claude_settings_bytes
from kiro_crew.user_json import loads_user_json

logger = logging.getLogger(__name__)

#: Every filesystem setting source, in Claude Code's order: what a session loads
#: when Crew sends no ``settingSources``.
ALL_SETTING_SOURCES: tuple[str, ...] = ("user", "project", "local")

#: Each project setting source and the ``.claude`` file it loads.
TIER_FILES: tuple[tuple[str, str], ...] = (
    ("project", "settings.json"),
    ("local", "settings.local.json"),
)

#: Top-level settings keys that run nothing and grant nothing an untrusted folder can
#: use. ``permissions`` is judged per key below. Any other key is held, so a key
#: Claude Code adds later waits for the owner's yes instead of being trusted.
_INERT_KEYS = frozenset(
    {
        "$schema",
        "permissions",
        "model",
        "availableModels",
        "outputStyle",
        "language",
        "includeCoAuthoredBy",
        "attribution",
        "includeGitInstructions",
        "respectGitignore",
        "alwaysThinkingEnabled",
        "effortLevel",
        "spinnerTipsEnabled",
        "disabledMcpjsonServers",
        "theme",
        "verbose",
        "autoCompactEnabled",
        "claudeMdExcludes",
        "prUrlTemplate",
        "showTurnDuration",
        "fallbackModel",
        "companyAnnouncements",
    }
)
#: Keys that only restrict at one value and could undo the user's own restriction at
#: another: inert only at that value. A project ``false`` here outranks a user ``true``.
_INERT_AT_VALUE: dict[str, object] = {
    "disableAllHooks": True,
    "disableSkillShellExecution": True,
    "autoMemoryEnabled": False,
}
#: Keys that decide whether Claude Code keeps the user's data, inert only at a value
#: that keeps it: ``cleanupPeriodDays`` below Claude Code's default of 30 deletes
#: older transcripts, and ``fileCheckpointingEnabled: false`` turns off its file
#: checkpoints. Unlike :data:`_INERT_AT_VALUE` they restrict nothing, so a held file
#: never carries them inline.
_INERT_WHEN: dict[str, Callable[[object], bool]] = {
    "cleanupPeriodDays": lambda v: type(v) is int and v >= 30,
    "fileCheckpointingEnabled": lambda v: v is True,
}
_INERT_PERMISSION_AT_VALUE: dict[str, object] = {
    "blockReadsOutsideWorkingDirectories": True,
    "denyInsteadOfPrompting": True,
}
#: ``permissions`` keys Claude Code applies from a local file without trust when its
#: folder is outside any git repository or its ``.claude`` is a link.
_LOCAL_UNTRUSTED_GRANTS = frozenset({"allow", "additionalDirectories"})
#: ``permissions`` keys that need no yes: ``deny`` and ``ask`` only restrict, and
#: ``allow`` / ``additionalDirectories`` from a folder's settings files are not used
#: by Claude Code in an SDK session until the folder is trusted, which Crew never
#: does for it. ``defaultMode`` is held: it decides what runs without asking.
#: shortcut: an older Claude Code may still apply untrusted ``allow``; hold it again
#: if the adapter floor ever ships one that does.
_INERT_PERMISSION_KEYS = frozenset(
    {"deny", "ask", "allow", "additionalDirectories", "disableBypassPermissionsMode"}
)
#: The ``permissions`` lists of a settings file that only restrict, and so ride
#: inline when its tier is left out: ``deny`` refuses a call, ``ask`` forces a
#: prompt even where an allow would pre-approve it. The one list both the held
#: files here and the excluded ``settings.local.json`` path read.
CARRIED_PERMISSION_KINDS: tuple[str, ...] = ("deny", "ask")


def permission_restrictions(permissions: Any) -> list[tuple[str, str]]:
    """``(kind, rule)`` for each :data:`CARRIED_PERMISSION_KINDS` rule in a
    settings file's *permissions*; ``[]`` when it is not an object."""
    found: list[tuple[str, str]] = []
    if not isinstance(permissions, dict):
        return found
    for kind in CARRIED_PERMISSION_KINDS:
        rules = permissions.get(kind)
        if isinstance(rules, list):
            found.extend((kind, rule) for rule in rules if isinstance(rule, str))
    return found


#: The key a held file names when its bytes could not be read or parsed.
UNREADABLE = "(unreadable)"

#: The largest settings file an owner's yes can cover. A regular file above the
#: settings reader's own ceiling (1 MiB) and up to this is bound to a digest of its
#: bytes, streamed in chunks and never parsed, so it is approvable without being
#: loaded unapproved.
APPROVABLE_MAX_BYTES = 32 * 1024 * 1024
#: The key a held file names when it is larger than :data:`APPROVABLE_MAX_BYTES`.
TOO_LARGE = "(over 32 MiB: cannot be approved; make it smaller)"
#: The key a held file names when it, or a folder above it, links to a protected
#: path (``security.is_sensitive_canonical_path``). Its contents are never read.
SENSITIVE = "(links to a protected file: cannot be approved; remove the link)"
_CHUNK = 64 * 1024


@dataclass(frozen=True)
class HeldFile:
    """One project settings file left out of the session, and what it would set."""

    tier: str
    #: The folder whose owner's ``on`` would cover it.
    folder: Path
    path: Path
    #: The keys that made it need a yes, e.g. ``hooks``, ``permissions.allow``.
    keys: tuple[str, ...]
    #: ``(event, command)`` for each hook command it carries.
    hooks: tuple[tuple[str, str], ...] = ()
    #: ``(key, JSON text)`` for each other key it would set.
    values: tuple[tuple[str, str], ...] = ()
    #: What a yes to this file is bound to (:func:`granting_digest`), taken from the
    #: same read as the rows above, so a row's Turn on names the bytes it showed.
    #: ``""`` when the row cannot show the file.
    digest: str = ""


@dataclass(frozen=True)
class ProjectSettingsHold:
    """The project settings files a session leaves out, and the rules it still carries."""

    files: tuple[HeldFile, ...] = ()
    #: ``(kind, rule)``: the held files' ``permissions.deny`` and ``ask`` rules.
    restrictions: tuple[tuple[str, str], ...] = ()
    #: Held files whose deny and ask rules could not be read safely. Their tier stays
    #: out and the session starts; the notice says those rules do not apply.
    restrictions_unread: tuple[Path, ...] = ()
    #: ``(key, value)``: the held files' switches set to their restricting value
    #: (:data:`_INERT_AT_VALUE`; a ``permissions.`` key for
    #: :data:`_INERT_PERMISSION_AT_VALUE`), carried inline with the rules above.
    switches: tuple[tuple[str, object], ...] = ()

    @property
    def tiers(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(f.tier for f in self.files))

    def setting_sources(self) -> list[str]:
        """``settingSources`` without the held tiers."""
        return [s for s in ALL_SETTING_SOURCES if s not in self.tiers]


def carry_held_rules(settings: dict[str, Any] | None, hold: ProjectSettingsHold) -> dict[str, Any]:
    """*settings* (a session's inline settings) with *hold*'s restrictions merged in.

    A held file's tier is left out, so its ``deny`` / ``ask`` rules, its switches at
    their restricting value (``disableAllHooks: true`` and the like) and the servers it
    turned off ride inline instead. Every envelope that leaves a tier out, a chat
    session's or an auxiliary request's, carries them through here.
    """
    carried = dict(settings or {})
    permissions = dict(carried.get("permissions") or {})
    for kind in CARRIED_PERMISSION_KINDS:
        # dict.fromkeys: ordered and linear, however long the held rule list.
        rules = list(
            dict.fromkeys(
                [*(permissions.get(kind) or []), *(r for k, r in hold.restrictions if k == kind)]
            )
        )
        if rules:
            permissions[kind] = rules
    for key, value in hold.switches:
        if key.startswith("permissions."):
            permissions[key.split(".", 1)[1]] = value
        else:
            carried[key] = value
    if permissions:
        carried["permissions"] = permissions
    disabled = [r for k, r in hold.restrictions if k == "disabledMcpjsonServers"]
    if disabled:
        carried["disabledMcpjsonServers"] = list(
            dict.fromkeys([*(carried.get("disabledMcpjsonServers") or []), *disabled])
        )
    return carried


def _parse(raw: bytes) -> dict[str, Any] | None:
    """The JSON object in *raw*, decoded as Claude Code decodes it, or None."""
    try:
        encoding = "utf-16-le" if raw.startswith(b"\xff\xfe") else "utf-8"
        data = loads_user_json(raw.decode(encoding))
    except (ValueError, RecursionError):
        return None
    return data if isinstance(data, dict) else None


def _too_deep(raw: bytes) -> bool:
    """Whether *raw* is JSON nested past this parser's depth (Claude Code may still read it)."""
    try:
        encoding = "utf-16-le" if raw.startswith(b"\xff\xfe") else "utf-8"
        loads_user_json(raw.decode(encoding))
    except RecursionError:
        return True
    except ValueError:
        return False
    return False


def _readable(path: Path) -> bool:
    """Whether this user can open *path* for reading, as Claude Code (same user) would."""
    return os.access(path, os.R_OK)


def _granting_keys(data: dict[str, Any], *, local_untrusted: bool = False) -> tuple[str, ...]:
    """The keys of *data* that run or grant something, or ``()`` for a file that needs no yes.

    Display labels: a nested ``permissions`` key reads ``permissions.<key>``. The digest
    reads :func:`_granting_paths`, which keeps a literal top-level key of that spelling
    apart from the nested one.
    """
    return tuple(".".join(path) for path in _granting_paths(data, local_untrusted=local_untrusted))


def _granting_paths(
    data: dict[str, Any], *, local_untrusted: bool = False
) -> list[tuple[str, ...]]:
    """``(top key,)`` or ``("permissions", key)`` for each key of *data* that grants.

    *local_untrusted*: the file is a ``settings.local.json`` whose rules Claude Code
    applies without trust (:func:`local_rules_apply_untrusted`), so its ``allow`` and
    ``additionalDirectories`` grant too.
    """
    paths: list[tuple[str, ...]] = [
        (str(k),)
        for k, v in data.items()
        if k not in _INERT_KEYS
        and not (k in _INERT_AT_VALUE and v == _INERT_AT_VALUE[k])
        and not (k in _INERT_WHEN and _INERT_WHEN[k](v))
    ]
    permissions = data.get("permissions")
    if isinstance(permissions, dict):
        paths.extend(
            ("permissions", str(k))
            for k, v in permissions.items()
            if not (
                (
                    k in _INERT_PERMISSION_KEYS
                    and not (local_untrusted and k in _LOCAL_UNTRUSTED_GRANTS)
                )
                or (k in _INERT_PERMISSION_AT_VALUE and v == _INERT_PERMISSION_AT_VALUE[k])
            )
        )
    return paths


def _path_value(data: dict[str, Any], path: tuple[str, ...]) -> Any:
    """The value at *path* (:func:`_granting_paths`) in *data*."""
    if len(path) == 2:
        permissions = data.get("permissions")
        return permissions.get(path[1]) if isinstance(permissions, dict) else None
    return data.get(path[0])


def local_rules_apply_untrusted(folder: Path) -> bool:
    """Whether Claude Code applies *folder*'s ``settings.local.json`` rules without trust.

    True outside any git repository, or when the folder's ``.claude`` is a link: Claude
    Code holds a local file's allow rules only when git says it is tracked, and it
    treats a linked ``.claude`` as repository-supplied only after a trust step an SDK
    session never shows (Claude Code's permissions docs, "When your local settings file
    needs trust").
    """
    try:
        claude = folder / ".claude"
        # ``realpath`` also sees a Windows junction, which ``is_symlink`` does not
        # and Claude Code (Node's ``lstat``) treats as a link.
        if claude.is_symlink() or (
            claude.exists() and Path(os.path.realpath(claude)) != folder.resolve() / ".claude"
        ):
            return True
        start = folder.resolve()
        return not any((p / ".git").exists() for p in (start, *start.parents))
    except (OSError, RuntimeError):
        return True


def _hook_commands(data: dict[str, Any]) -> tuple[tuple[str, str], ...]:
    """``(event, command)`` for each command hook in Claude Code's ``hooks`` shape."""
    import json

    def shown(value: object) -> str:
        return json.dumps(value, ensure_ascii=False, default=str)

    hooks = data.get("hooks")
    found: list[tuple[str, str]] = []
    if not isinstance(hooks, dict):
        return ()
    # Every entry gets a row, so a Turn on never covers a hook its row left out:
    # one with no string ``command`` (an ``http`` hook, say), or a part of another
    # shape, is shown as its JSON.
    for event, groups in hooks.items():
        if not isinstance(groups, list):
            found.append((str(event), shown(groups)))
            continue
        for group in groups:
            entries = group.get("hooks") if isinstance(group, dict) else None
            if not isinstance(entries, list):
                found.append((str(event), shown(group)))
                continue
            for entry in entries:
                found.append((str(event), _bare_command(entry) or shown(entry)))
    return tuple(found)


#: Fields of a ``command`` hook entry that change nothing about what it runs, so
#: an entry made only of these and its ``command`` is shown as the command alone.
_PLAIN_COMMAND_FIELDS = frozenset({"type", "command", "timeout"})


def _bare_command(entry: object) -> str | None:
    """*entry*'s ``command`` when that is all it does, else ``None`` (it is shown as
    its JSON, so a ``url`` or any other field reaches the row too)."""
    if not isinstance(entry, dict) or not isinstance(entry.get("command"), str):
        return None
    if entry.get("type", "command") != "command" or set(entry) - _PLAIN_COMMAND_FIELDS:
        return None
    return str(entry["command"])


def _values(data: dict[str, Any], *, local_untrusted: bool = False) -> tuple[tuple[str, str], ...]:
    import json

    found: list[tuple[str, str]] = []
    for path in _granting_paths(data, local_untrusted=local_untrusted):
        if path == ("hooks",) and isinstance(data.get("hooks"), dict):
            continue  # its rows are the hook commands (:func:`_hook_commands`)
        value = _path_value(data, path)
        found.append((".".join(path), json.dumps(value, ensure_ascii=False, default=str)))
    return tuple(found)


#: The restriction kind for a held file's ``disabledMcpjsonServers`` names, carried
#: inline with its deny and ask rules so a server it turned off stays off.
DISABLED_SERVERS = "disabledMcpjsonServers"


def _restrictions(data: dict[str, Any] | None) -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    servers = data.get(DISABLED_SERVERS) if isinstance(data, dict) else None
    if isinstance(servers, list):
        found.extend((DISABLED_SERVERS, s) for s in servers if isinstance(s, str))
    permissions = data.get("permissions") if isinstance(data, dict) else None
    found.extend(permission_restrictions(permissions))
    return found


def _switches(data: dict[str, Any] | None) -> list[tuple[str, object]]:
    if not isinstance(data, dict):
        return []
    found: list[tuple[str, object]] = [
        (k, v) for k, v in _INERT_AT_VALUE.items() if k in data and data[k] == v
    ]
    permissions = data.get("permissions")
    if isinstance(permissions, dict):
        found.extend(
            (f"permissions.{k}", v)
            for k, v in _INERT_PERMISSION_AT_VALUE.items()
            if k in permissions and permissions[k] == v
        )
    return found


def granting_digest(raw: bytes, *, local_untrusted: bool = False) -> str:
    """sha256 of what a settings file grants or runs: what an owner's yes is bound to.

    Only the keys :func:`_granting_keys` names, with their values, as canonical JSON,
    so an edit to ``$schema`` or to ``permissions.deny`` / ``ask`` does not ask again
    and any change to a key that grants or runs does. A file that does not parse is
    bound to its bytes.
    """
    import hashlib
    import json

    data = _parse(raw)
    if data is None:
        return hashlib.sha256(b"raw\0" + raw).hexdigest()
    # Path lists, not dotted labels: a literal top-level ``permissions.defaultMode``
    # key and the nested ``permissions`` one must never share a digest.
    granted = sorted(
        (
            [list(path), _path_value(data, path)]
            for path in _granting_paths(data, local_untrusted=local_untrusted)
        ),
        key=lambda pair: pair[0],
    )
    text = json.dumps(granted, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def links_to_sensitive(path: Path) -> bool:
    """Whether *path*, through any link at it or in a folder above it, is a protected path.

    Judged on the fully resolved path, as the seed writer judges its own target
    (``security.is_sensitive_canonical_path``). A path that cannot be resolved (a
    link loop) answers False: nothing can be read through it, Claude Code included.
    Blocking: call it off the loop.
    """
    from kiro_crew.security import is_sensitive_canonical_path

    try:
        real = path.resolve()
    except (OSError, RuntimeError):
        return False
    return is_sensitive_canonical_path(str(real))


def _link_loop(path: Path) -> bool:
    """Whether *path* is a link loop, which no reader can open."""
    try:
        path.resolve(strict=True)
    except RuntimeError:
        return True
    except OSError as exc:
        return exc.errno == errno.ELOOP
    return False


def _read_large(path: Path) -> bytes | None:
    """A large regular file's bytes, read in chunks, or None.

    For a file the settings reader refused as too large: a regular file (a link is
    followed, as Claude Code follows it) over the reader's ceiling and at most
    :data:`APPROVABLE_MAX_BYTES`. None for any other file, or when the read fails or
    the file grows past the bound mid-read.
    """
    import stat

    from kiro_crew.acp.claude_settings_sources import CLAUDE_SETTINGS_MAX_BYTES

    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
    try:
        fd = os.open(path, flags)
    except OSError:
        return None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            return None
        if not CLAUDE_SETTINGS_MAX_BYTES < st.st_size <= APPROVABLE_MAX_BYTES:
            return None
        chunks: list[bytes] = []
        total = 0
        while chunk := os.read(fd, _CHUNK):
            total += len(chunk)
            if total > APPROVABLE_MAX_BYTES:
                return None
            chunks.append(chunk)
        return b"".join(chunks)
    except OSError:
        return None
    finally:
        os.close(fd)


def oversized_digest(path: Path) -> str | None:
    """sha256 of a large regular file's bytes (:func:`_read_large`), or None.

    Any edit to such a file asks again.
    """
    import hashlib

    raw = _read_large(path)
    return None if raw is None else hashlib.sha256(b"large\0" + raw).hexdigest()


def settings_file_digest(path: Path) -> str | None:
    """What an owner's yes for the file at *path* is bound to, or None when none can be.

    None for a file that links to a protected path: it is never read or hashed.
    Raises ``FileNotFoundError`` when nothing is there. For
    ``.claude/skills`` it is the folder's hook-declaring skills and commands
    (:func:`kiro_crew.agent_sdk.claude_skill_hooks.scan`).
    """
    from kiro_crew.agent_sdk.claude_skill_hooks import SKILL_HOOKS_NAME, scan

    if path.name == SKILL_HOOKS_NAME:
        found = scan(path.parent.parent)
        if found is None:
            raise FileNotFoundError(path)
        return found.digest or None
    if not path.exists() and not path.is_symlink():
        raise FileNotFoundError(path)
    if links_to_sensitive(path):
        return None
    raw = read_claude_settings_bytes(path, follow_links=True)
    if raw is None:
        return oversized_digest(path)
    return granting_digest(raw, local_untrusted=_local_untrusted_file(path))


def _local_untrusted_file(path: Path) -> bool:
    """:func:`local_rules_apply_untrusted` for a ``settings.local.json`` at *path*."""
    return path.name == "settings.local.json" and local_rules_apply_untrusted(path.parent.parent)


def _too_large(path: Path) -> bool:
    try:
        return path.stat().st_size > APPROVABLE_MAX_BYTES
    except OSError:
        return False


def _consented(folder: Path, name: str, digest: str) -> bool:
    from kiro_crew import project_hooks_consent

    try:
        return project_hooks_consent.claude_settings_consented(folder, name, digest)
    except Exception:  # noqa: BLE001 - fail closed: an unread consent is no consent
        logger.warning("could not read the folder's consent; its Claude settings stay off")
        return False


def _git_root(folder: Path) -> Path | None:
    """The nearest folder above *folder* holding a ``.git`` entry, or None.

    Claude Code has resolved project settings against the repository root as well
    as the launch folder, depending on its version (anthropics/claude-code#79111),
    so a session started in a sub-folder checks the root's files too.
    """
    try:
        start = folder.resolve()
        if (start / ".git").exists():
            return None
        for parent in start.parents:
            if (parent / ".git").exists():
                # A home folder kept in git holds the user's own ``~/.claude``,
                # which is the user tier, never a project's.
                return None if parent == Path.home().resolve() else parent
    except (OSError, RuntimeError):
        return None
    return None


def _candidates(folder: Path, *, local_is_crews: bool) -> list[tuple[str, Path, str]]:
    """``(tier, folder, file name)`` for each file a session in *folder* may load."""
    found = [(tier, folder, name) for tier, name in TIER_FILES]
    if local_is_crews:
        found = [c for c in found if c[0] != "local"]
    root = _git_root(folder)
    # Only the root's local file: Claude Code reads ``settings.json`` from the work
    # dir alone, with no parent fallback.
    if root is not None and not local_seed_is_crews(root):
        found.extend((tier, root, name) for tier, name in TIER_FILES if tier == "local")
    return found


def _held_skill_hooks(work_dir: Path) -> list[HeldFile]:
    """A ``project`` row for each folder from *work_dir* up to its repository root
    whose skills or commands set ``hooks`` the owner's yes does not cover.

    Claude Code loads ``.claude/skills`` from each of those folders, so each is
    covered by its own folder's yes (:mod:`kiro_crew.agent_sdk.claude_skill_hooks`).
    """
    from kiro_crew.agent_sdk.claude_skill_hooks import (
        SKILL_HOOKS_NAME,
        cut_key,
        long_key,
        parse_budget,
        rows,
        scan,
        unshown_key,
    )

    root = _git_root(work_dir)
    folders = [work_dir]
    if root is not None:
        folders.extend(p for p in work_dir.resolve().parents if root in (p, *p.parents))
    held: list[HeldFile] = []
    for folder in folders:
        # One parse budget covers the folder's scan and its card rows.
        with parse_budget():
            found = scan(folder)
            if found is None or _consented(folder, SKILL_HOOKS_NAME, found.digest):
                continue
            # The rows show the lines that set hooks, whole, so the card cuts none
            # of them; the yes still covers the whole front matter. A line too long
            # for a row withholds the card's Turn on; the CLI shows it and can still
            # allow it. A file too long to show at all is named, and nothing offers
            # a yes for it until the owner reads it.
            shown, too_long, unshown = rows(found.files)
        path = folder / ".claude" / SKILL_HOOKS_NAME
        keys: tuple[str, ...] = ("hooks",)
        if found.cut:
            keys = (cut_key(found.cut, found.cut_at),)
        elif unshown:
            keys = ("hooks", unshown_key(unshown))
        elif too_long:
            keys = ("hooks", long_key(too_long))
        held.append(HeldFile("project", folder, path, keys, shown, (), found.digest))
    return held


def project_settings_hold(
    work_dir: str | Path | None, *, local_is_crews: bool, tiers_out: tuple[str, ...] = ()
) -> ProjectSettingsHold:
    """Which of *work_dir*'s own Claude settings files a session must leave out.

    *local_is_crews* says ``settings.local.json`` is Crew's own seed (authored or a
    validated sibling's), which is never held. *tiers_out* names tiers the session
    leaves out anyway, so a file there that is not held still has its rules carried.
    A file is held when it sets a key that
    does more than restrict and the owner's ``on`` for its folder does not cover its
    current bytes, or when it exists but cannot be read (Claude Code may still read
    it). The repository root's files count too when *work_dir* is below it. Blocking:
    call it off the loop.
    """
    if not work_dir:
        return ProjectSettingsHold()
    try:
        if Path(work_dir).resolve() == Path.home().resolve():
            # The home folder's ``.claude`` is the user's own config, the user tier.
            return ProjectSettingsHold()
    except (OSError, RuntimeError):
        pass
    held: list[HeldFile] = []
    # Dicts, not lists: a file can carry a very long rule list, and a membership
    # scan per rule would be quadratic.
    carried: dict[tuple[str, str], None] = {}
    switches: dict[tuple[str, object], None] = {}
    unread: list[Path] = []
    # Files read and not held: when another file holds their tier out, their own
    # deny / ask rules and switches still apply (below).
    # shortcut: such a file's approved grants wait until the other file is approved
    # too; carry them inline if one tier ever holds two approvable files often.
    loaded: list[tuple[str, dict[str, Any] | None]] = []
    for tier, folder, name in _candidates(Path(work_dir), local_is_crews=local_is_crews):
        path = folder / ".claude" / name
        try:
            if not path.exists() and not path.is_symlink():
                continue
            os.stat(path)
        except FileNotFoundError:
            pass  # a dangling link: the read below finds nothing
        except OSError as exc:
            if exc.errno == errno.ELOOP or _link_loop(path):
                continue  # a link loop, as below (Windows reports it otherwise)
            # A link through a folder this user cannot enter: Claude Code (the same
            # user) cannot read it either, so it neither grants nor restricts.
            continue
        if _link_loop(path):
            # Nothing can read a link loop, so it neither grants nor restricts.
            continue
        if links_to_sensitive(path):
            # Never read, hashed or shown; its restrictions are unknown.
            held.append(HeldFile(tier, folder, path, (SENSITIVE,)))
            unread.append(path)
            continue
        try:
            # Followed like Claude Code follows it: a linked file or ``.claude``
            # directory is what the session would load.
            raw = read_claude_settings_bytes(path, follow_links=True)
        except FileNotFoundError:
            continue
        if raw is None:
            large = _read_large(path)
            if large is None:
                if not (path.is_file() and _readable(path)):
                    # A directory, another non-regular file, or one this user cannot
                    # open: Claude Code (the same user) reads none of them, so it
                    # neither grants nor restricts, like a link loop.
                    continue
                # A regular file Claude Code could read: its restrictions are
                # unknown here.
                key = TOO_LARGE if _too_large(path) else UNREADABLE
                held.append(HeldFile(tier, folder, path, (key,)))
                unread.append(path)
                continue
            if _consented(folder, name, oversized_digest(path) or ""):
                loaded.append((tier, _parse(large)))
                continue
            # Parsed only for its restrictions; nothing else of it is shown or used.
            if _too_deep(large):
                unread.append(path)
            held.append(HeldFile(tier, folder, path, (UNREADABLE,)))
            parsed = _parse(large)
            carried.update(dict.fromkeys(_restrictions(parsed)))
            switches.update(dict.fromkeys(_switches(parsed)))
            continue
        data = _parse(raw)
        local_untrusted = tier == "local" and local_rules_apply_untrusted(folder)
        keys = (
            _granting_keys(data, local_untrusted=local_untrusted)
            if data is not None
            else (UNREADABLE,)
        )
        digest = granting_digest(raw, local_untrusted=local_untrusted)
        if not keys or _consented(folder, name, digest):
            loaded.append((tier, data))
            continue
        if _too_deep(raw):
            unread.append(path)
        hooks = _hook_commands(data) if data is not None else ()
        values = _values(data, local_untrusted=local_untrusted) if data is not None else ()
        shown = digest if data is not None else ""
        held.append(HeldFile(tier, folder, path, keys, hooks, values, shown))
        carried.update(dict.fromkeys(_restrictions(data)))
        switches.update(dict.fromkeys(_switches(data)))
    held.extend(_held_skill_hooks(Path(work_dir)))
    held_tiers = {f.tier for f in held} | set(tiers_out)
    for tier, data in loaded:
        if tier in held_tiers:
            carried.update(dict.fromkeys(_restrictions(data)))
            switches.update(dict.fromkeys(_switches(data)))
    return ProjectSettingsHold(tuple(held), tuple(carried), tuple(unread), tuple(switches))


def held_project_file_gained(
    hold: ProjectSettingsHold, carried: frozenset[tuple[str, str]]
) -> bool:
    """Whether a ``project`` file *hold* held has a ``deny`` / ``ask`` rule outside
    *carried*, or cannot be read safely now, read as :func:`project_settings_hold`
    reads it. A file the hold could not read is not read again: its session started
    with that said, as the first session in the folder does."""
    from kiro_crew.agent_sdk.claude_skill_hooks import SKILL_HOOKS_NAME

    for held in hold.files:
        if held.tier != "project" or held.path in hold.restrictions_unread:
            continue
        if held.path.name == SKILL_HOOKS_NAME:
            continue  # skills and commands carry no deny or ask rules
        if links_to_sensitive(held.path):
            return True
        try:
            raw = read_claude_settings_bytes(held.path, follow_links=True)
        except FileNotFoundError:
            continue
        if raw is None:
            raw = _read_large(held.path)
        if raw is None or _too_deep(raw):
            return True
        data = _parse(raw)
        found = permission_restrictions(data.get("permissions") if data is not None else None)
        if not set(found) <= carried:
            return True
    return False


def local_seed_is_crews(work_dir: str | Path) -> bool:
    """Whether *work_dir*'s ``settings.local.json`` holds bytes Crew recorded as its seed.

    For a reader with no session at hand (the chat notice, the consent read-back);
    a session reads its own ownership flags instead.
    """
    import hashlib

    from kiro_crew.acp import seed_provenance

    path = Path(work_dir) / ".claude" / "settings.local.json"
    # A folder link above the file can lead into a protected place, which the leaf
    # check below does not see: such a file is never Crew's seed, and is not read.
    if links_to_sensitive(path):
        return False
    try:
        raw = read_claude_settings_bytes(path, follow_links=False)
    except FileNotFoundError:
        return False
    if raw is None:
        return False
    recorded = seed_provenance.recorded_durable(path)
    return recorded == (len(raw), hashlib.sha256(raw).hexdigest())


def folder_hold(work_dir: str | Path | None) -> ProjectSettingsHold:
    """:func:`project_settings_hold` for a reader with no session at hand."""
    if not work_dir:
        return ProjectSettingsHold()
    return project_settings_hold(work_dir, local_is_crews=local_seed_is_crews(work_dir))


#: The prefix of a :func:`held_settings_keys` entry. Carried in ``TurnSpecHooks.lost``,
#: so a channel, cron, task-runner or sub-agent run on a held folder names it in the
#: notice it already gives (``spec_hooks.spec_keys_notice``).
HELD_SETTINGS_KEY_PREFIX = "claude.projectSettings["

#: Parts a held folder from the cut-scan key it carries in a :func:`held_settings_keys`
#: entry; a path never holds it.
_CUT_SEP = "\0"

#: The host command that turns a folder's settings on without a dashboard.
ALLOW_COMMAND = "kirocrew project-settings allow"


def session_excludes_project_settings(provider: object) -> bool:
    """Whether *provider*'s session leaves every project settings tier out on its own.

    Then no owner's yes makes the folder's settings load, so nothing offers one. Read
    from the provider (``LLMProvider.project_settings_excluded``) or a bare client.
    """
    read = getattr(provider, "project_settings_excluded", None)
    if callable(read):
        return read() is True
    cause = getattr(provider, "project_settings_excluded_cause", None)
    return callable(cause) and bool(cause())


def held_settings_keys(provider: object) -> tuple[str, ...]:
    """One key per folder whose Claude settings files *provider*'s session holds.

    ``()`` off the Claude backend, without a work dir, for a session that leaves every
    project tier out on its own (:func:`session_excludes_project_settings`), or when
    the read fails. Blocking: call it off the loop.
    """
    from kiro_crew.agent_sdk.backends import ACP_BACKENDS_SEED_LOCAL_SETTINGS
    from kiro_crew.agent_sdk.capabilities import capabilities_of

    try:
        if capabilities_of(provider).backend not in ACP_BACKENDS_SEED_LOCAL_SETTINGS:
            return ()
        if session_excludes_project_settings(provider):
            return ()
        cwd = getattr(provider, "cwd", "")
        if not isinstance(cwd, str) or not cwd:
            return ()
        from kiro_crew.agent_sdk.claude_skill_hooks import CUT_PREFIX

        folders: dict[str, str] = {}
        for f in folder_hold(cwd).files:
            cut = next((k for k in f.keys if k.startswith(CUT_PREFIX)), "")
            folders[str(f.folder)] = folders.get(str(f.folder)) or cut
    except Exception:  # noqa: BLE001 - a notice must never fail a turn
        logger.debug("could not check the folder's Claude settings", exc_info=True)
        return ()
    # A folder no yes can cover carries why, after a NUL no path holds.
    return tuple(
        f"{HELD_SETTINGS_KEY_PREFIX}{folder}{_CUT_SEP + cut if cut else ''}]"
        for folder, cut in folders.items()
    )


def split_held_settings(keys: list[str]) -> tuple[list[str], list[str]]:
    """``(held folders, the other keys)`` of a ``TurnSpecHooks.lost`` list."""
    held = [
        k[len(HELD_SETTINGS_KEY_PREFIX) : -1]
        for k in keys
        if k.startswith(HELD_SETTINGS_KEY_PREFIX) and k.endswith("]")
    ]
    rest = [k for k in keys if not (k.startswith(HELD_SETTINGS_KEY_PREFIX) and k.endswith("]"))]
    return held, rest


def held_notice_first(keys: list[str], rest_notice: Any) -> tuple[str, list[str]]:
    """``(held-folders notice or "", the other keys)``; *rest_notice* words the rest.

    For ``spec_hooks.spec_keys_notice``: the held folders' sentence leads, then the
    notice for the other keys, so one call site carries both.
    """
    held, rest = split_held_settings(keys)
    if not held:
        return "", rest
    tail = rest_notice(rest).removeprefix("ℹ ") if rest else ""
    return " ".join(t for t in (held_settings_notice(held), tail) if t), rest


def held_settings_notice(folders: list[str]) -> str:
    """The run notice for held folders: what is off, and the two ways to turn it on.

    A folder whose skills scan was cut (:func:`held_settings_keys`) names the limit it
    hit instead, since no yes can turn it on.
    """
    from kiro_crew.agent_sdk.claude_skill_hooks import CUT_PREFIX

    plain = [f for f in folders if _CUT_SEP not in f]
    parts: list[str] = []
    if plain:
        parts.append(
            f"ℹ The Claude Code settings in {', '.join(plain)} are off in this run: they "
            "can run commands or approve tools, so Kiro Crew waits for your yes. Turn them "
            f"on in a dashboard chat on that folder, or run: {ALLOW_COMMAND} <folder>"
        )
    for entry in folders:
        if _CUT_SEP not in entry:
            continue
        folder, key = entry.split(_CUT_SEP, 1)
        why = key[len(CUT_PREFIX) : -1] if key.startswith(CUT_PREFIX) else key
        parts.append(
            f"ℹ The Claude Code settings in {folder} are off in this run, and no yes can "
            f"turn them on: Kiro Crew could not check every skill, command or agent file "
            f"there ({why}). Remove or shorten some, or end the front matter."
        )
    return " ".join(parts)
