"""Whether a checkout's own hooks run in a KAS session, per folder.

A project-only agent (one ``<folder>/.kiro/agents`` declares and the user level
does not) carries ``hooks``, and ``<folder>/.kiro/hooks/*.json`` holds standalone
hook files: both are commands from a cloned folder. They run only when
:func:`hooks_enabled` says so for that folder, decided in this order:

1. The owner's own choice in Crew, ``on`` or ``off``. A Crew ``off`` beats
   kiro-cli's trust. An ``on`` covers only the hooks the folder held when it was
   given (:func:`hooks_fingerprint`); once they differ it reads as
   :data:`STALE`: off, kiro-cli not consulted, and the notice asks again.
2. Otherwise kiro-cli's own "Trust this workspace?" record
   (:func:`kiro_crew.kiro_cli_workspace_trust.kiro_cli_trusts_folder`), read
   only. When kiro-cli later drops it, the hooks stop again.
3. Otherwise off, which is every folder today.

The same ``on`` is also what lets an opencode / MiMo Code session load the folder's
own project config (``opencode.json(c)`` / ``.opencode`` and the MiMo equivalents),
bound to a digest of those files per backend (:func:`harness_project_consented`).
kiro-cli's trust never counts there.
The same ``on`` is what lets a Claude session load the folder's own
``.claude/settings.json`` and ``settings.local.json``
(:mod:`kiro_crew.agent_sdk.claude_project_settings_gate`), bound to each file's bytes
(:func:`claude_settings_consented`). kiro-cli's trust never counts there.

The record is ``project_hooks_consent.json`` on the keystone floor
(``config.loader_locations.project_hooks_consent_path``): neither the agent's file
tools nor its sandboxed shell can write it. The writers are the owner-gated
``/api/project-hooks/consent`` handler (:func:`set_choice`) and the gateway's
once-per-folder notice mark (:func:`mark_kiro_cli_notice_shown`), the gateway's
one-time fingerprint of a saved ``on`` (:func:`crew_choice`), and
``kirocrew project-settings`` from the owner's own terminal, a second process. Each
load-modify-write holds :func:`_store_lock`, a lock across processes. Every read
fails soft to "no choice".
"""

from __future__ import annotations

import contextlib
import errno
import hashlib
import json
import logging
import os
import threading
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any, NamedTuple

from kiro_crew.config.loader_locations import project_hooks_consent_path

logger = logging.getLogger(__name__)

ON = "on"
OFF = "off"
SOURCE_CREW = "crew"
SOURCE_KIRO_CLI = "kiro_cli"

#: Bound on the remembered folders, so the record cannot grow without end. A full
#: record refuses a new folder rather than drop an old choice.
_MAX_FOLDERS = 1000

_LOCK = threading.Lock()
#: Where on Windows the cross-process lock sits: past any byte the record holds, so
#: a reader of the record is never refused (``platform_log_append`` does the same).
_WIN_LOCK_OFFSET = 1 << 30


@contextlib.contextmanager
def _store_lock() -> Iterator[None]:
    """Serialize a load-modify-write of the record across threads AND processes.

    The gateway and ``kirocrew project-settings`` both write the record, so a thread
    lock alone would let one write back a stale copy over the other's change (a
    revocation included). The lock is taken on the record itself, which keeps its
    inode (:func:`_write`), so no new file sits beside it. A missing record is
    created empty, which reads as no choice, like a missing one; nothing is written
    to it outside the lock. Raises ``OSError`` when the lock cannot be taken;
    callers already treat that as a failed write.
    """
    import stat

    from kiro_crew.platform_compat import file_lock, open_create_or_existing

    with _LOCK:
        path = project_hooks_consent_path()
        flags = os.O_RDWR | getattr(os, "O_BINARY", 0)
        flags |= getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
        try:
            fd = open_create_or_existing(path, flags, 0o600)
        except OSError as exc:
            if exc.errno in (errno.EACCES, errno.EPERM, errno.ELOOP):
                # The record is there and cannot be opened (no access, or a link):
                # the same state as one that does not read, answered the same way.
                raise StoreUnreadable(f"project-hooks consent store cannot be opened: {exc}")
            raise
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise StoreUnreadable(
                    f"refusing to lock {path.name}: not a single-link regular file"
                )
            with file_lock(fd, exclusive=True, win_offset=_WIN_LOCK_OFFSET):
                yield
        finally:
            os.close(fd)


#: The Claude Code settings files under ``<folder>/.claude`` a Claude session loads
#: unprompted (setting sources ``project`` and ``local``). An ``on`` covers each one
#: only with the bytes it held when the ``on`` was given
#: (:func:`claude_settings_consented`); an ``on`` saved before this record kept
#: those bytes covers none of them, so the owner is asked once.
CLAUDE_SETTINGS_FILES = ("settings.json", "settings.local.json")
_CLAUDE_PRINTS_KEY = "claude_settings_fingerprints"

#: The same owner ``on`` also lets an opencode / MiMo Code / Codex session load the
#: folder's own project config (``opencode.json(c)`` / ``.opencode``, the MiMo
#: equivalents, and the MCP servers of Codex's ``.codex/config.toml``),
#: bound to a digest of those files per backend
#: (:func:`harness_project_consented`). kiro-cli's trust never counts there.
_HARNESS_PRINTS_KEY = "harness_project_fingerprints"
#: The backend ids a harness-project digest may be stored under. Any other key makes
#: the whole record unreadable (hold everything), so a typo cannot pass as consent.
_HARNESS_BACKENDS = frozenset({"opencode", "mimocode"})
#: Codex's digests, ``{folder: digest}``, under their own top-level key: an older Crew
#: reads :data:`_HARNESS_PRINTS_KEY` with the closed set above and ignores unknown
#: top-level keys, so a Codex yes does not make the record unreadable there.
_CODEX_PRINTS_KEY = "codex_project_fingerprints"
_CODEX_BACKEND = "codex"
#: Folders whose Codex config the owner turned off, a list under its own top-level key
#: (an older Crew ignores it). A yes from another checkout never carries to them
#: (:func:`harness_project_consented`); their own yes takes them out again.
_CODEX_OFF_KEY = "codex_project_off"


def _harness_prints(doc: Mapping[str, Any]) -> dict[str, dict[str, str]]:
    """Every harness digest of *doc* by folder, then backend, Codex's included."""
    harness = {key: dict(prints) for key, prints in doc.get(_HARNESS_PRINTS_KEY, {}).items()}
    for key, digest in doc.get(_CODEX_PRINTS_KEY, {}).items():
        harness.setdefault(key, {})[_CODEX_BACKEND] = digest
    return harness


def _store_harness_prints(doc: dict[str, Any], harness: Mapping[str, Mapping[str, str]]) -> None:
    """Write :func:`_harness_prints`'s shape back: Codex's digests to their own key."""
    codex = {key: p[_CODEX_BACKEND] for key, p in harness.items() if _CODEX_BACKEND in p}
    doc[_HARNESS_PRINTS_KEY] = {
        key: {b: d for b, d in p.items() if b != _CODEX_BACKEND}
        for key, p in harness.items()
        if key not in codex or len(p) > 1
    }
    doc[_CODEX_PRINTS_KEY] = codex


#: ``{folder: [backend, ...]}``: the folders whose opencode / MiMo project config the
#: owner turned off, under its own top-level key (an older Crew ignores and keeps it).
#: A yes from another checkout never carries to them for that backend
#: (:func:`harness_project_consented`); their own yes takes them out again.
_HARNESS_OFF_KEY = "harness_project_off"
#: ``[folder, ...]``: the folders turned off (any tier but harness) and not turned on
#: again for Claude since. KAS and Claude share ``folders``, so a KAS-only ``on`` flips
#: it back; this list keeps another checkout's Claude yes from carrying in until the
#: folder's own Claude ``on``. Its own top-level key, so an older Crew ignores and keeps
#: it. Holds only keys of ``folders``, which is never evicted, so it is bounded too.
_CLAUDE_OFF_KEY = "claude_project_off"


class StoreUnreadable(OSError):
    """The record exists but cannot be read, so no writer may rewrite it."""


#: The *path* :class:`HookFilesUnreadable` and :func:`blocked_hook_path` give when
#: what did not read is Crew's own consent record, not a file of the folder. Its
#: file name only, so the row and the refusal name it without the data home.
CONSENT_RECORD = "project_hooks_consent.json"


class HookFilesUnreadable(OSError):
    """A folder's hook files could not be read completely under a yes, so whatever
    decides gating must fail toward it (:func:`consented_project_hook_files`).

    *path* is what did not read: relative to the folder, :data:`CONSENT_RECORD` for
    the consent record, ``""`` when the failure is the folder itself. *reason* is
    the operating system's short reason for it (:func:`read_failure_reason`), for
    the refusal text."""

    def __init__(self, message: str, *, path: str = "", reason: str = "") -> None:
        super().__init__(message)
        self.path = path
        self.reason = reason


class StoreFull(Exception):
    """A new folder's choice was refused: the record is at :data:`_MAX_FOLDERS`."""


class HooksChanged(Exception):
    """A Turn on was refused: the folder's hooks changed after the row it came from was drawn."""


class HarnessConfigChanged(Exception):
    """A harness ``on`` was refused: the config changed since the card was shown.

    The owner approved what a notice displayed, but the bytes on disk now digest to
    something else (an edit landed between the notice and the click). The caller re-shows
    the current config and asks again, so nothing is approved unseen.
    """


class HarnessConfigBlocked(Exception):
    """A harness ``on`` was refused: the config cannot be vouched for at all.

    The folder's config is un-vouchable (too many files, or a file that is not a regular
    file, is too large, or is unreadable), so no ``on`` can cover it. Distinct from
    :class:`HarnessConfigChanged` so the owner is told the real reason ("cannot approve:
    ...") instead of a false "config changed".
    """


class ChoiceStale(Exception):
    """A Turn on was refused: the folder's Claude settings changed since its row showed them."""


def folder_key(folder: str | os.PathLike[str] | None) -> str | None:
    """The key a folder is stored under: its resolved path, case kept.

    Never case-folded: on Windows a directory can be case-sensitive, so ``Repo`` and
    ``repo`` may be two folders, and a folded key would let one's choice cover the
    other. ``realpath`` already returns the on-disk spelling, so one folder spelled
    two ways still lands on one key.
    """
    if not folder:
        return None
    try:
        resolved = os.path.realpath(os.fspath(folder), strict=True)
    except (OSError, ValueError):
        return None
    if not os.path.isdir(resolved):
        return None
    return resolved


def _load() -> dict[str, Any]:
    """The whole record, through the ONE reader every caller uses.

    Only a missing or zero-byte file reads as empty (no Crew choice anywhere). Anything else
    that is not exactly the shape this module writes -- an unreadable file, bad
    UTF-8 or JSON, a non-object, a ``folders`` that is not an object of ``on`` /
    ``off``, a ``kiro_cli_notified`` that is not a list of strings -- raises
    :class:`StoreUnreadable`. Readers answer that with hooks off and never fall
    back to kiro-cli's trust; writers abandon the write, so a damaged record is
    never replaced by a guess.
    """
    path = project_hooks_consent_path()
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        raise StoreUnreadable(f"project-hooks consent store cannot be read: {exc}") from exc
    if not text:
        # :func:`_store_lock` creates a missing record empty.
        return {}
    try:
        doc = json.loads(text)
    except ValueError as exc:
        raise StoreUnreadable("project-hooks consent store is not valid JSON") from exc
    if not isinstance(doc, dict):
        raise StoreUnreadable("project-hooks consent store is not an object")
    folders = doc.get("folders", {})
    if not isinstance(folders, dict) or not all(
        isinstance(k, str) and v in (ON, OFF) for k, v in folders.items()
    ):
        raise StoreUnreadable("project-hooks consent store has an unknown folder entry")
    notified = doc.get("kiro_cli_notified", [])
    if not isinstance(notified, list) or not all(isinstance(k, str) for k in notified):
        raise StoreUnreadable("project-hooks consent store has an unknown notice entry")
    prints = doc.get("hook_fingerprints", {})
    if not isinstance(prints, dict) or not all(
        isinstance(k, str) and _is_fingerprint(v) for k, v in prints.items()
    ):
        raise StoreUnreadable("project-hooks consent store has an unknown fingerprint entry")
    harness = doc.get(_HARNESS_PRINTS_KEY, {})
    if not isinstance(harness, dict) or not all(
        isinstance(k, str)
        and isinstance(v, dict)
        and all(b in _HARNESS_BACKENDS and _is_fingerprint(d) for b, d in v.items())
        for k, v in harness.items()
    ):
        raise StoreUnreadable("project-hooks consent store has an unknown harness config entry")
    codex = doc.get(_CODEX_PRINTS_KEY, {})
    if not isinstance(codex, dict) or not all(
        isinstance(k, str) and _is_fingerprint(v) for k, v in codex.items()
    ):
        raise StoreUnreadable("project-hooks consent store has an unknown Codex config entry")
    codex_off = doc.get(_CODEX_OFF_KEY, [])
    if not isinstance(codex_off, list) or not all(isinstance(k, str) for k in codex_off):
        raise StoreUnreadable("project-hooks consent store has an unknown Codex off entry")
    harness_off = doc.get(_HARNESS_OFF_KEY, {})
    if not isinstance(harness_off, dict) or not all(
        isinstance(k, str)
        and isinstance(v, list)
        and all(isinstance(b, str) and b in _HARNESS_BACKENDS for b in v)
        for k, v in harness_off.items()
    ):
        raise StoreUnreadable("project-hooks consent store has an unknown harness off entry")
    claude_off = doc.get(_CLAUDE_OFF_KEY, [])
    if not isinstance(claude_off, list) or not all(isinstance(k, str) for k in claude_off):
        raise StoreUnreadable("project-hooks consent store has an unknown Claude off entry")
    claude = doc.get(_CLAUDE_PRINTS_KEY, {})
    if not isinstance(claude, dict) or not all(
        isinstance(k, str)
        and isinstance(v, dict)
        and all(n in CLAUDE_SETTINGS_FILES and _is_fingerprint(d) for n, d in v.items())
        for k, v in claude.items()
    ):
        raise StoreUnreadable("project-hooks consent store has an unknown Claude settings entry")
    return doc


def _is_fingerprint(value: object) -> bool:
    return (
        isinstance(value, str) and len(value) == 64 and all(c in "0123456789abcdef" for c in value)
    )


#: One ``.kiro/agents`` file as one scan read it: its file name, the agent name it
#: answers to, and its parsed spec (``None`` when it did not read). A standalone
#: ``.kiro/hooks/*.json`` file is one too: its file is :data:`HOOK_FILE_PREFIX` plus
#: its name, it answers to no agent (``""``), and its spec is ``{"hooks": ...}``.
_Scanned = tuple[str, str, dict[str, Any] | None]

#: The prefix of a standalone hook file's entry in a scan. An agent file's entry is
#: a bare file name, so the two never meet.
HOOK_FILE_PREFIX = ".kiro/hooks/"


def _is_hook_file(entry: _Scanned) -> bool:
    return entry[0].startswith(HOOK_FILE_PREFIX)


def _scan(folder: str) -> list[_Scanned]:
    """Every spec file of *folder*'s ``.kiro/agents``, read ONCE, in the order and by
    the name rule the firing path resolves an agent with (``project_agent_files``,
    ``project_agent_name``), then its standalone hook files (:func:`_scan_hook_files`)."""
    from kiro_crew.agent_discovery import (
        _project_agent_fallback_name,
        _read_agent_spec,
        project_agent_files,
        spec_str,
    )

    scanned: list[_Scanned] = []
    for path in project_agent_files(
        folder, operation="project_hooks_fingerprint", source="unknown"
    ):
        spec = _read_agent_spec(path, operation="project_hooks_fingerprint", source="unknown")
        fallback = _project_agent_fallback_name(path)
        name = (spec_str(spec, "name", fallback) or fallback) if spec is not None else fallback
        scanned.append((path.name, name, spec))
    scanned.extend(_scan_hook_files(folder))
    return scanned


def _scan_hook_files(folder: str) -> list[_Scanned]:
    """*folder*'s standalone ``.kiro/hooks/*.json`` files, each read ONCE.

    *folder* is a :func:`folder_key` (a resolved directory). The directory is
    listed once (:func:`_list_hook_files`) and each file read symlink- and
    hardlink-safe, the opened file inside *folder* (``safe_read_file_bytes_nolink``).
    A link the listing finds is skipped, even one inside the checkout, and a
    ``.kiro/hooks`` that leads out of the checkout is never read. A checkout at HOME,
    whose ``.kiro/hooks`` is the user's own hooks directory, has none.

    Completeness is recorded HERE, once: a listing that fails, or a file within the
    cap that does not read, adds :data:`_INCOMPLETE` to the scan, and
    :func:`consented_project_hook_files` raises on it under a yes. The marker is in
    the fingerprint, so an incomplete scan never matches a complete one. A file that
    reads but is not a v1 hook document keeps an ``invalid`` entry: it changes the
    fingerprint and nothing of it runs. Files past the cap are named only.
    """
    # circular import: spec_hooks reads this module at call time.
    from kiro_crew.agent_sdk.spec_hooks import _MAX_HOOK_FILE_BYTES, _MAX_HOOK_FILES
    from kiro_crew.dashboard.chat_folders_paths import _share_as_drive
    from kiro_crew.hooks import safe_read_file_bytes_nolink

    hooks_dir = os.path.join(folder, ".kiro", "hooks")
    names, complete = _list_hook_files(folder)
    scanned: list[_Scanned] = []
    for index, name in enumerate(names):
        if index >= _MAX_HOOK_FILES:
            scanned.append((HOOK_FILE_PREFIX + name, "", {"hooks": {"past_cap": True}}))
            continue
        try:
            raw = safe_read_file_bytes_nolink(
                _share_as_drive(os.path.join(hooks_dir, name)),
                folder,
                max_bytes=_MAX_HOOK_FILE_BYTES,
                within_root_is_canonical=True,
            )
        except Exception:  # noqa: BLE001 - recorded as incomplete below
            raw = None
        if raw is None:
            complete = False
            scanned.append((HOOK_FILE_PREFIX + name, "", {"hooks": {"unread": True}}))
            continue
        try:
            doc = json.loads(raw)
        except (ValueError, UnicodeDecodeError):
            doc = None
        if isinstance(doc, dict) and isinstance(doc.get("hooks"), list):
            hooks: object = doc["hooks"]
        else:
            hooks = {"invalid": hashlib.sha256(raw).hexdigest()}
        scanned.append((HOOK_FILE_PREFIX + name, "", {"hooks": hooks}))
    if not complete:
        scanned.append(_INCOMPLETE)
    return scanned


#: The scan entry that records a scan of a folder's hook files as incomplete.
_INCOMPLETE: _Scanned = (HOOK_FILE_PREFIX, "", {"hooks": {"incomplete": True}})


def _list_hook_files(folder: str) -> tuple[list[str], bool]:
    """The sorted names of *folder*'s ``.kiro/hooks/*.json`` regular files, and whether
    the listing completed. The ONE listing of that directory in this module.

    A missing directory is a complete, empty listing. Any other failure to open it
    (permission, a loop, not a directory), to iterate it or to classify an entry is
    incomplete. A link is skipped, never followed. A checkout at HOME lists none: its
    ``.kiro/hooks`` is the user's own (or was, before the setting moved it).
    """
    hooks_dir = os.path.join(folder, ".kiro", "hooks")
    try:
        at_home = os.path.samefile(folder, os.path.expanduser("~"))
    except FileNotFoundError:
        at_home = False  # no HOME: the folder is not it
    except OSError:
        return [], False
    if at_home or _is_user_hooks_dir(hooks_dir):
        return [], True
    # A ``.kiro/hooks`` that is a link (or a junction) is followed only while it
    # resolves inside the checkout; one that leads out is never read.
    try:
        real_dir = os.path.realpath(hooks_dir, strict=True)
    except FileNotFoundError:
        return [], True
    except OSError:
        return [], False
    try:
        inside = os.path.commonpath([real_dir, folder]) == folder
    except ValueError:  # another drive on Windows: outside the checkout
        inside = False
    if not inside:
        return [], True
    try:
        listing = os.scandir(hooks_dir)
    except FileNotFoundError:
        return [], True
    except OSError:
        return [], False
    names: list[str] = []
    try:
        with listing:
            for entry in listing:
                if not entry.name.endswith(".json") or entry.is_symlink():
                    continue
                if entry.is_file(follow_symlinks=False):
                    names.append(entry.name)
    except OSError:
        return [], False
    return sorted(names), True


def _is_user_hooks_dir(hooks_dir: str) -> bool:
    """Whether *hooks_dir* is the directory the user's own hook files load from."""
    # circular import: spec_hooks reads this module at call time.
    from kiro_crew.agent_sdk.spec_hooks import _user_hooks_dir

    user = _user_hooks_dir()
    try:
        return user is not None and os.path.samefile(hooks_dir, user)
    except OSError:
        return False


#: Added to a hook file's fingerprint entry while one of its tool matchers loads only
#: as a regex, so an ``on`` given before such matchers loaded, and listed, asks again.
_REGEX_MARKER = "tool-matchers-read-as-regex"


def _regex_marker(file: str, hooks: object) -> list[str]:
    """``[_REGEX_MARKER]`` for a hook file whose raw *hooks* hold a PreToolUse or
    PostToolUse matcher the name/glob rule refuses and the regex rule keeps."""
    if not file.startswith(HOOK_FILE_PREFIX) or not isinstance(hooks, list):
        return []
    # circular import: spec_hooks reads this module at call time.
    from kiro_crew.agent import _KAS_TRIGGER_CANONICAL
    from kiro_crew.agent_sdk.hook_file_conversion import _regex_matcher_ok
    from kiro_crew.agent_sdk.spec_hooks import _matcher_ok

    for doc in hooks:
        if not isinstance(doc, dict):
            continue
        trigger, matcher = doc.get("trigger"), doc.get("matcher")
        if (
            isinstance(trigger, str)
            and _KAS_TRIGGER_CANONICAL.get(trigger.lower()) in ("PreToolUse", "PostToolUse")
            and isinstance(matcher, str)
            and not _matcher_ok(matcher)
            and _regex_matcher_ok(matcher)
        ):
            return [_REGEX_MARKER]
    return []


def _digest(scanned: list[_Scanned]) -> str:
    entries = sorted(
        (
            [file, spec.get("name"), spec["hooks"], *_regex_marker(file, spec["hooks"])]
            for file, _name, spec in scanned
            if isinstance(spec, dict) and "hooks" in spec
        ),
        key=lambda e: e[0],
    )
    data = json.dumps(entries, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(data.encode("utf-8")).hexdigest()


def hooks_fingerprint(folder: str) -> str:
    """sha256 of every hook definition *folder*'s ``.kiro/agents`` specs declare,
    and of each of its ``.kiro/hooks/*.json`` files (:func:`_scan_hook_files`).

    An ``on`` is bound to this, not to the path alone: a folder deleted and
    re-created (or re-cloned) at the same path with other hooks gives another
    value, so its hooks wait for a new ``on``. Covers each spec that reads and sets
    ``hooks``; that is a superset of the hooks that can run, so a change can only
    re-ask, never skip one. Only ``hooks`` is hashed: an edit to a prompt or tools
    list does not re-ask.

    shortcut: a script a hook command runs is not hashed, so a swapped folder that
    copies the old hook text but changes that script still runs; hash referenced
    files if that ever matters.
    """
    return _digest(_scan(folder))


#: :func:`crew_choice` for a record that exists but cannot be trusted: hooks off.
UNREADABLE = "unreadable"
#: :func:`crew_choice` for an ``on`` given to other hooks than the folder holds now:
#: hooks off, kiro-cli not consulted, and the notice asks again.
STALE = "stale"


def _adopt_fingerprint(key: str, current: str) -> None:
    """Record *current* for a saved ``on`` that has no fingerprint yet. Best effort:
    re-read under :func:`_store_lock`, so a change another writer saved since the
    caller's read (an ``off`` included) is kept, and any failure leaves it for the
    next read."""
    try:
        with _store_lock():
            doc = _load()
            if doc.get("folders", {}).get(key) != ON or key in doc.get("hook_fingerprints", {}):
                return
            doc["hook_fingerprints"] = {**doc.get("hook_fingerprints", {}), key: current}
            _write(doc)
    except Exception:  # noqa: BLE001 - adopting is retried on the next read
        logger.debug("could not record the project-hooks fingerprint", exc_info=True)


def _crew_choice(key: str, seen: list[_Scanned] | None) -> str | None:
    """:func:`crew_choice` for a resolved *key*. A saved ``on`` leaves the scan it was
    checked against in *seen*, whether it matched or not, so a caller fires exactly
    those hooks and can still tell an unreadable spec from changed hooks."""
    try:
        # Under the writers' lock: an in-place save passes through bytes that are
        # not a whole record, which an unlocked read would take as UNREADABLE.
        with _LOCK:
            doc = _load()
            choice = doc.get("folders", {}).get(key)
            if choice != ON:
                return choice
            stored = doc.get("hook_fingerprints", {}).get(key)
            # An ``on`` given to the Claude tier alone keeps the KAS choice it found:
            # none, or an earlier off. Decided before the scan, so it is never a yes.
            if stored == _KAS_UNSET:
                return None
            if stored == _KAS_OFF:
                return OFF
            try:
                scanned = _scan(key)
                current = _digest(scanned)
            except Exception:  # noqa: BLE001 - fail closed: unread hooks are not consented
                logger.warning("could not read the folder's hooks; project hooks stay off")
                if seen is not None:
                    seen[:] = [_INCOMPLETE]  # recorded, so a gating read still sees it
                return STALE
    except StoreUnreadable:
        logger.warning("project-hooks consent store is unreadable; project hooks stay off")
        return UNREADABLE
    if stored is None and _INCOMPLETE not in scanned:
        # An ``on`` from before fingerprints was given to the agent files' hooks
        # only, so it adopts those alone: a folder that also holds standalone hook
        # files reads as STALE and asks again for them.
        stored = _digest([s for s in scanned if not _is_hook_file(s)])
        _adopt_fingerprint(key, stored)
    if seen is not None:
        seen[:] = scanned
    if stored is None or stored != current:
        logger.info("project hooks changed since they were turned on; they wait for a new yes")
        return STALE
    return ON


def crew_choice(folder: str | os.PathLike[str] | None) -> str | None:
    """The owner's own choice for *folder*: ``"on"``, ``"off"``, ``None`` (no choice),
    :data:`UNREADABLE` when the record exists but cannot be read, or :data:`STALE`
    when the ``on`` was given to other hooks than the folder declares now. An ``on``
    given to the Claude tier alone answers ``None`` here, or ``"off"`` when KAS was
    turned off before it.

    An ``on`` saved before fingerprints existed adopts the current one here, once,
    so an existing user is not asked again; if that save fails it stays ``on`` and
    the next read tries again.
    """
    key = folder_key(folder)
    if key is None:
        return None
    return _crew_choice(key, None)


def _decide(
    folder: str | os.PathLike[str] | None, seen: list[_Scanned] | None
) -> tuple[bool, str, str | None]:
    """:func:`_enabled` and the Crew choice it read (``None`` for none)."""
    key = folder_key(folder)
    choice = None if key is None else _crew_choice(key, seen)
    if choice == ON:
        return True, SOURCE_CREW, choice
    if choice is not None:  # OFF, STALE or UNREADABLE: never fall back to kiro-cli
        return False, SOURCE_CREW, choice
    from kiro_crew.kiro_cli_workspace_trust import kiro_cli_trusts_folder

    if folder and kiro_cli_trusts_folder(folder):
        if seen is not None and key is not None:
            try:
                seen[:] = _scan(key)
            except Exception:  # noqa: BLE001 - recorded, so a gating read still sees it
                seen[:] = [_INCOMPLETE]
        return True, SOURCE_KIRO_CLI, None
    return False, "", None


def _enabled(
    folder: str | os.PathLike[str] | None, seen: list[_Scanned] | None
) -> tuple[bool, str]:
    enabled, source, _choice = _decide(folder, seen)
    return enabled, source


def _under_a_yes(enabled: bool, choice: str | None) -> bool:
    """Whether the owner said yes to the folder's hooks: on, an on gone stale, or
    kiro-cli's trust (*enabled*)."""
    return enabled or choice == STALE


def hooks_enabled(folder: str | os.PathLike[str] | None) -> tuple[bool, str]:
    """Whether *folder*'s project-only spec hooks run, and who decided it.

    ``(True, "crew")``, ``(True, "kiro_cli")``, ``(False, "crew")`` for an owner
    turn-off, an ``on`` whose hooks have changed since (:data:`STALE`), or a Crew
    record that cannot be read (kiro-cli is not consulted then),
    or ``(False, "")`` when nobody turned them on. Writes only to record the
    fingerprint a saved ``on`` without one adopts (:func:`crew_choice`).
    """
    return _enabled(folder, None)


def consented_project_hooks(folder: str, agent_id: str) -> dict[str, Any] | None:
    """*agent_id*'s ``hooks`` from *folder*'s ``.kiro/agents``, when they may run.

    Taken from the SAME read the consent was checked against, so a spec rewritten
    between the check and the use cannot fire hooks nobody agreed to. ``None`` when
    the folder does not declare the agent or its hooks are off; ``{}`` for a spec
    without ``hooks``. A declared spec that cannot be read raises ``ValueError``, and
    an incomplete scan under a yes raises :class:`HookFilesUnreadable`, so PreToolUse
    fails closed and the refusal names the project hook files.
    """
    seen: list[_Scanned] = []
    enabled, _source, choice = _decide(folder, seen)
    if _under_a_yes(enabled, choice) and _INCOMPLETE in seen:
        raise _files_unreadable(folder, seen)
    for entry in seen:  # first by file stem wins, as the firing resolver
        _file, name, spec = entry
        if _is_hook_file(entry) or name != agent_id:
            continue
        if spec is None:
            # Raised for a saved "on" even when the unread file made it STALE: an
            # unreadable spec under a yes fails closed, it is not read as "off".
            raise ValueError(f"the project spec for agent {agent_id!r} could not be read")
        if not enabled:
            return None
        return {"hooks": spec["hooks"]} if "hooks" in spec else {}
    return None


def _hook_file_documents(scanned: list[_Scanned]) -> list[tuple[str, list[Any]]]:
    out: list[tuple[str, list[Any]]] = []
    for entry in scanned:
        file, _name, spec = entry
        hooks = spec.get("hooks") if isinstance(spec, dict) else None
        if _is_hook_file(entry) and isinstance(hooks, list) and hooks:
            out.append((file[len(HOOK_FILE_PREFIX) :], hooks))
    return out


def blocked_hook_path(folder: str | None, *, if_turned_on: bool = False) -> str | None:
    """Where *folder*'s blocked hooks come from, relative to it, or ``None``.

    Blocked means what :func:`consented_project_hook_files` raises on for an
    incomplete scan: the owner said yes (on, an on gone stale, or kiro-cli's trust)
    and the scan could not read everything. The path is the first file that did
    not read (``.kiro/hooks/<name>``), else ``.kiro/hooks`` itself. Also blocked,
    with :data:`CONSENT_RECORD` as the path, whatever *if_turned_on* says: the
    consent record cannot be read and the folder has hook files, which is what
    that function refuses on too. For the notice.
    *if_turned_on* answers for an off folder too: where it WOULD be blocked once
    turned on, so the card can say so right after a Turn on.
    """
    gate = folder_gate_state(folder)
    if gate is None:
        return None
    if gate.blocked_path or not if_turned_on:
        return gate.blocked_path
    return gate.would_block_path


class FolderGateState(NamedTuple):
    """:func:`folder_gate_state`: what the gate does for a folder, from ONE scan."""

    #: Whether the folder's hooks run now (a Crew on, or kiro-cli's trust).
    enabled: bool
    #: Who decided it: :data:`SOURCE_CREW`, :data:`SOURCE_KIRO_CLI` or ``""``.
    source: str
    #: The Crew choice :func:`crew_choice` answers (``None`` for none).
    choice: str | None
    #: What did not read under a yes (the gate refuses), relative to the folder.
    blocked_path: str | None
    #: Where it WOULD be blocked once turned on, for an off folder.
    would_block_path: str | None
    #: The ``.kiro/hooks`` documents that scan read, whether or not they may run.
    documents: list[tuple[str, list[Any]]]
    #: Each agent name that scan's ``.kiro/agents`` files answer to, with the spec of
    #: the first file that answers to it (``None`` when it did not read).
    agents: dict[str, dict[str, Any] | None]
    #: :func:`hooks_fingerprint` of that scan: a Turn on from a row drawn from this scan
    #: sends it back (:func:`set_choice`).
    fingerprint: str


def folder_gate_state(folder: str | os.PathLike[str] | None) -> FolderGateState | None:
    """The gate's whole answer for *folder* from one :func:`_decide` and its scan.

    The notice row (``kas_project_hooks_state``) and the consent route's read-back
    read this, so the state, the blocked path and the listed commands come from the
    same read of the folder as each other, and from the decision the gate
    (:func:`consented_project_hook_files`) makes. ``None`` for a folder that does
    not resolve.
    """
    key = folder_key(folder)
    if key is None:
        return None
    seen: list[_Scanned] = []
    enabled, source, choice = _decide(key, seen)
    if not seen:
        # Not on and not trusted: the decision read no file, so read them once here.
        seen = _scan(key)
    blocked: str | None = None
    if choice == UNREADABLE:
        blocked = CONSENT_RECORD if _record_blocks(key) else None
    elif _under_a_yes(enabled, choice) and _INCOMPLETE in seen:
        blocked = _first_unread(seen)
    would = None
    if blocked is None and not _under_a_yes(enabled, choice) and _INCOMPLETE in seen:
        would = _first_unread(seen)
    agents: dict[str, dict[str, Any] | None] = {}
    for entry in seen:  # first by file stem wins, as the firing resolver
        if not _is_hook_file(entry):
            agents.setdefault(entry[1], entry[2])
    return FolderGateState(
        enabled, source, choice, blocked, would, _hook_file_documents(seen), agents, _digest(seen)
    )


def _first_unread(seen: list[_Scanned]) -> str:
    """The first hook file an incomplete scan could not read, else ``.kiro/hooks``."""
    for file, _name, spec in seen:
        if file.startswith(HOOK_FILE_PREFIX) and isinstance(spec, dict):
            if spec.get("hooks") == {"unread": True}:
                return file
    return HOOK_FILE_PREFIX.rstrip("/")


def read_failure_reason(folder: str | None, path: str) -> str:
    """The operating system's short reason *path* (relative to *folder*) does not read.

    ``os.strerror`` of the error one more open of it gets, such as ``Permission
    denied``; ``""`` when it opens now or the failure has no errno (a link, a hard
    link, a file too large). For the row and the refusal text only: it decides
    nothing, it is not part of the fingerprint, and it never lists the directory
    (:func:`_list_hook_files` is the one listing).
    """
    key = folder_key(folder)
    if key is None or not path:
        return ""
    if path == CONSENT_RECORD:
        try:
            with open(project_hooks_consent_path(), "rb") as fh:
                fh.read(1)
        except OSError as exc:
            return os.strerror(exc.errno) if exc.errno else ""
        return ""  # opens: the record is malformed, which has no short reason
    is_dir = path == HOOK_FILE_PREFIX.rstrip("/")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    if is_dir:
        flags |= getattr(os, "O_DIRECTORY", 0)
    try:
        fd = os.open(os.path.join(key, path), flags)
        try:
            if not is_dir:
                os.read(fd, 1)
        finally:
            os.close(fd)
    except OSError as exc:
        return os.strerror(exc.errno) if exc.errno else ""
    return ""


def _record_blocks(key: str) -> bool:
    """Whether an unreadable consent record blocks *key*: it has hook files, or its
    hooks directory cannot be listed, so no choice is known for hooks that exist."""
    listed, complete = _list_hook_files(key)
    return bool(listed) or not complete


def _files_unreadable(key: str, seen: list[_Scanned]) -> HookFilesUnreadable:
    """The error for an incomplete scan of *key*, naming what did not read and why."""
    path = _first_unread(seen)
    return HookFilesUnreadable(
        "a project hook file could not be read",
        path=path,
        reason=read_failure_reason(key, path),
    )


class ConsentedHookFiles(NamedTuple):
    """:func:`consented_project_hook_files`: the documents that may run, and every
    file name the same scan listed (for the cap report)."""

    documents: list[tuple[str, list[Any]]]
    names: list[str]


def consented_project_hook_files(folder: str) -> ConsentedHookFiles:
    """*folder*'s standalone ``.kiro/hooks/*.json`` files whose hooks may run.

    ``(file name, hooks array)`` for each file that read as a v1 hook document,
    taken from the SAME scan the consent was checked against (:func:`_decide`), so a
    file rewritten between the check and the use cannot run hooks nobody agreed to.
    The same two sources start them as a folder agent's own ``hooks``: the owner's
    Turn on in Crew, or kiro-cli's trust of the folder. Empty when the folder's hooks
    are off, or it has no such file.

    The ONE place a read failure becomes a decision. :class:`HookFilesUnreadable` is
    raised under a yes (on, an on gone stale, or kiro-cli's trust) when the scan is
    incomplete (:func:`_scan_hook_files`); when the folder exists but does not resolve; and
    when the consent record cannot be read and the folder has hook files. Every
    caller that decides gating lets it through, so it fails toward gating.
    """
    key = folder_key(folder)
    if key is None:
        try:
            os.lstat(folder)
        except (FileNotFoundError, NotADirectoryError):
            return ConsentedHookFiles([], [])  # gone: nothing of it can run here
        except (OSError, ValueError):
            pass
        # It is there, or cannot be checked, but does not resolve: fail closed.
        raise HookFilesUnreadable("the project folder could not be resolved")
    seen: list[_Scanned] = []
    enabled, _source, choice = _decide(key, seen)
    if choice == UNREADABLE and _record_blocks(key):
        raise HookFilesUnreadable(
            "the project-hooks consent record could not be read",
            path=CONSENT_RECORD,
            reason=read_failure_reason(key, CONSENT_RECORD),
        )
    if _under_a_yes(enabled, choice) and _INCOMPLETE in seen:
        raise _files_unreadable(key, seen)
    names = [e[0][len(HOOK_FILE_PREFIX) :] for e in seen if _is_hook_file(e) and e != _INCOMPLETE]
    if not enabled:
        return ConsentedHookFiles([], names)
    return ConsentedHookFiles(_hook_file_documents(seen), names)


def _write(doc: dict[str, Any]) -> None:
    """Persist *doc*, rewriting an existing record IN PLACE so it keeps its inode.

    A running Linux sandbox bind-mounts that inode read-only at this name; a rename
    over it would detach the mount there and leave the new file writable from inside
    that sandbox. Same pattern as ``shared_crew.preview.write_stored``. A failed write
    (a full disk) puts the previous record back before it raises, so the stored
    choices survive. A read torn by the rewrite fails :func:`_load`'s strict parse and
    reads as ``UNREADABLE``: hooks off, no kiro-cli fallback. A symlink or hard-linked
    record is refused.
    """
    import stat

    path = project_hooks_consent_path()
    data = json.dumps(doc, indent=2, sort_keys=True).encode("utf-8")
    base = os.O_RDWR | getattr(os, "O_BINARY", 0)
    base |= getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
    created = True
    try:
        fd = os.open(path, base | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        created = False
        named = os.lstat(path)
        reparse = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
        if stat.S_ISLNK(named.st_mode) or (getattr(named, "st_file_attributes", 0) & reparse):
            raise OSError(f"refusing to rewrite {path.name}: it is a link") from None
        fd = os.open(path, base)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
            raise OSError(f"refusing to rewrite {path.name}: not a single-link regular file")
        named = os.lstat(path)
        if (named.st_dev, named.st_ino) != (st.st_dev, st.st_ino):
            raise OSError(f"refusing to rewrite {path.name}: it changed while opening")
        if hasattr(os, "fchmod"):
            os.fchmod(fd, 0o600)
        old = _read_fd(fd, st.st_size)
        try:
            # Space is reserved before a byte of the old record is touched, so a
            # full disk usually fails here with the old choices intact.
            if hasattr(os, "posix_fallocate") and len(data) > len(old):
                os.posix_fallocate(fd, 0, len(data))
            _overwrite(fd, data)
        except BaseException:
            # Back to the state before this save, then re-raise: a record this call
            # created is removed (absent means "no Crew choice"); an existing one
            # gets its last good bytes back over the same inode.
            # shortcut: a crash between the two writes still leaves a torn record,
            # which _load reads as UNREADABLE (hooks off); a sidecar copy would close
            # it if that ever matters.
            try:
                if created:
                    # Closed first: Windows cannot unlink a file that is still open.
                    os.close(fd)
                    fd = -1
                    now = os.lstat(path)
                    if (now.st_dev, now.st_ino) == (st.st_dev, st.st_ino):
                        os.unlink(path)
                else:
                    _overwrite(fd, old)
            except OSError:
                logger.warning("could not restore %s after a failed save", path.name)
            raise
    finally:
        if fd >= 0:
            os.close(fd)


def _read_fd(fd: int, size: int) -> bytes:
    """The record's current bytes, read through the open descriptor."""
    os.lseek(fd, 0, os.SEEK_SET)
    chunks: list[bytes] = []
    while size > 0:
        chunk = os.read(fd, size)
        if not chunk:
            break
        chunks.append(chunk)
        size -= len(chunk)
    return b"".join(chunks)


def _overwrite(fd: int, data: bytes) -> None:
    """Write *data* from offset 0, then cut the file to its length, and fsync."""
    os.lseek(fd, 0, os.SEEK_SET)
    view = memoryview(data)
    while view:
        view = view[os.write(fd, view) :]
    os.ftruncate(fd, len(data))
    os.fsync(fd)


def _harness_project_prints(key: str, only: str | None = None) -> dict[str, str]:
    """The digest of each gated harness's project config *key* holds now.

    Keyed by backend id (``opencode`` / ``mimocode`` / ``codex``); a backend with no project config
    in the folder gets no entry, so no ``on`` covers an absent layer. A backend whose
    config cannot be fully vouched for (:func:`project_config_blocked` -- too many
    files, or a file that is not a regular file, is too large, or is unreadable) ALSO
    gets no entry, so the owner's ``on`` records no consent for bytes Crew never saw and
    the folder stays held. ``only`` restricts the result to ONE backend, so a card that
    showed just that backend's files records just its digest (the caller merges it, so a
    sibling backend's earlier ``on`` is kept). Imported lazily: the gate pulls in the ACP
    harness backend ids, and this module is read on paths (the dashboard consent handler)
    that must not drag that in at import time.
    """
    from kiro_crew.agent_sdk.project_config_gate import (
        GATED_BACKENDS,
        project_config_blocked,
        project_config_digest,
    )

    prints: dict[str, str] = {}
    for backend in GATED_BACKENDS:
        if only is not None and backend != only:
            continue
        try:
            if project_config_blocked(key, backend):
                continue  # not vouchable: refuse to record consent for it
            digest = project_config_digest(key, backend)
        except Exception:  # noqa: BLE001 - a digest failure must not fail the save
            logger.debug("could not digest %s project config under %s", backend, key)
            continue
        if digest is not None:
            prints[backend] = digest
    return prints


def harness_project_consented(
    folder: str | os.PathLike[str] | None, backend: str, digest: str
) -> bool:
    """Whether the owner's ``on`` for *folder* covers *backend*'s project config *digest*.

    Harness consent is its OWN record, independent of the shared KAS folder flag: the
    owner's ``on`` for this backend is the recorded digest for it, nothing else. So a
    harness ``on`` neither needs nor flips the KAS ``folders`` choice -- a folder that
    kiro-cli trusts keeps its KAS hooks, and the KAS card keeps its own state. Only the
    owner's own Crew choice counts, never kiro-cli's trust: that trust was given to
    kiro-cli, not to a cloned repo's opencode / MiMo Code plugins. Fails closed: an
    unreadable record, no recorded digest, or an ``on`` given to other bytes answers
    False. An ``on`` given to the same bytes at the same place in another checkout of
    the same repository also counts (:func:`_same_repo_harness_keys`), unless the owner
    turned *folder* off for *backend*.
    """
    key = folder_key(folder)
    if key is None or not digest:
        return False
    try:
        with _LOCK:
            doc = _load()
    except StoreUnreadable:
        logger.warning(
            "project-hooks consent store is unreadable; harness project config stays off"
        )
        return False
    harness = _harness_prints(doc)
    if harness.get(key, {}).get(backend) == digest:
        return True
    if backend == _CODEX_BACKEND:
        if key in doc.get(_CODEX_OFF_KEY, []):
            return False
        return bool(_same_repo_codex_keys(key, digest, harness))
    if backend in doc.get(_HARNESS_OFF_KEY, {}).get(key, []):
        return False
    return bool(_same_repo_harness_keys(key, backend, digest, harness))


def _same_repo_codex_keys(
    key: str, digest: str, harness: Mapping[str, Mapping[str, str]]
) -> list[str]:
    """The other folders whose Codex ``on`` for *digest* also covers *key*.

    A run worktree (subagent, task, crewmate, code channel) is a new folder each time,
    so a per-folder ``on`` could never reach it. The digest is over paths relative to
    the folder, so equal digests mean the same ``.codex`` bytes the owner approved;
    an edit digests differently and asks again. Only a folder at the same place in a
    checkout of the same repository (``project_config_gate.codex_repository``) counts,
    so a copy of the files in an unrelated repository, or in another folder of this
    one, still asks. A Turn off pops these too
    (:func:`set_choice`), so Off covers what On covered.
    """
    others = [k for k, by in harness.items() if k != key and by.get(_CODEX_BACKEND) == digest]
    if not others or not digest:
        return []
    from kiro_crew.agent_sdk.project_config_gate import codex_repository

    repo = codex_repository(key)
    return [] if repo is None else [k for k in others if codex_repository(k) == repo]


def _drop_carried_codex_on(key: str, harness: dict[str, dict[str, str]]) -> str:
    """Pop the Codex ``on`` of every other checkout whose yes carries to *key*.

    A Turn off of *key* must stop its Codex config, and a carried yes would otherwise
    keep it on. Returns *key*'s Codex digest now, ``""`` when it has no Codex config.
    Blocking: digests *key*'s files and reads the ``.git`` entries.
    """
    digest = _harness_project_prints(key, only=_CODEX_BACKEND).get(_CODEX_BACKEND, "")
    for other in _same_repo_codex_keys(key, digest, harness):
        cur = dict(harness[other])
        cur.pop(_CODEX_BACKEND, None)
        if cur:
            harness[other] = cur
        else:
            harness.pop(other, None)
    return digest


def _same_repo_harness_keys(
    key: str, backend: str, digest: str, harness: Mapping[str, Mapping[str, str]]
) -> list[str]:
    """The other folders whose *backend* ``on`` for *digest* also covers *key*.

    A run worktree (subagent, task, crewmate, code channel) is a new folder each time,
    so a per-folder ``on`` could never reach it. The digest is over paths relative to
    the folder, so equal digests mean the bytes the owner approved; an edit asks again.
    Only a folder at the same place in another checkout of the same repository counts
    (``agent_sdk.linked_worktree.checkout_of``, which accepts a ``.git`` file only when
    git links back to it), so the same bytes in another repository, in another folder
    of this one, or behind a hand-made ``.git`` file still ask. A Turn off pops these
    too (:func:`_drop_carried_harness_on`).
    """
    others = [k for k, by in harness.items() if k != key and by.get(backend) == digest]
    if not others or not digest:
        return []
    from kiro_crew.agent_sdk.linked_worktree import checkout_of

    here = checkout_of(key)
    return [] if here is None else [k for k in others if checkout_of(k) == here]


def _drop_carried_harness_on(key: str, backend: str, harness: dict[str, dict[str, str]]) -> None:
    """Pop *backend*'s ``on`` of every other checkout whose yes carries to *key*.

    A Turn off of *key* must stop its config, and a carried yes would otherwise keep it
    on, so Off covers what On covered. The other folders keep their other backends.
    Blocking: digests *key*'s files and reads ``.git`` entries.
    """
    digest = _harness_project_prints(key, only=backend).get(backend, "")
    for other in _same_repo_harness_keys(key, backend, digest, harness):
        cur = {b: d for b, d in harness[other].items() if b != backend}
        if cur:
            harness[other] = cur
        else:
            harness.pop(other, None)


def _mark_codex_off(codex_off: list[str], key: str) -> None:
    """Record *key* as turned off for Codex, so no other checkout's yes carries to it."""
    if key in codex_off:
        return
    if len(codex_off) >= _MAX_FOLDERS:
        # Never evict: a dropped off would let another checkout's yes carry back to it.
        raise StoreFull("the project-hooks record holds the most folders it can")
    codex_off.append(key)


def _mark_harness_off(off: dict[str, list[str]], key: str, backend: str) -> None:
    """Record *key* as turned off for *backend*, so no other checkout's yes carries to it.

    Never evicts a live folder's mark, and never refuses: the caller has already
    revoked the yes. A full list first frees the marks of deleted folders.
    """
    if key not in off and len(off) >= _MAX_FOLDERS:
        for gone in [k for k in off if not os.path.isdir(k)]:
            del off[gone]
    if key not in off and len(off) >= _MAX_FOLDERS:
        # shortcut: with 1000 live folders already off, this one keeps its revoked yes
        # gone but is not marked, so a later sibling yes could carry in; a per-folder
        # off record in the harness digests would remove the cap.
        logger.warning("project-hooks off list is full; %s is not marked off", key)
        return
    off[key] = sorted({*off.get(key, []), backend})


def claude_settings_prints(key: str) -> dict[str, str]:
    """The digest of each :data:`CLAUDE_SETTINGS_FILES` file *key* holds now.

    Read as Claude Code reads them (a link is followed), bounded
    (``claude_project_settings_gate.settings_file_digest``; a large file is hashed in
    chunks). An absent file, or one no digest can be taken of (not a regular file, or
    over ``APPROVABLE_MAX_BYTES``), gets none, so no ``on`` covers it.
    """
    from kiro_crew.agent_sdk.claude_project_settings_gate import settings_file_digest

    prints: dict[str, str] = {}
    for name in CLAUDE_SETTINGS_FILES:
        try:
            digest = settings_file_digest(Path(key, ".claude", name))
        except OSError:
            # Absent, or a path this user cannot reach (Python 3.12 raises on the
            # probe): no digest, so no yes covers it, and the rest still saves.
            continue
        if digest is not None:
            prints[name] = digest
    return prints


def claude_settings_consented(
    folder: str | os.PathLike[str] | None, name: str, digest: str
) -> bool:
    """Whether the owner's ``on`` for *folder* covers its ``.claude/<name>`` with *digest*.

    Only the owner's own Crew choice counts, never kiro-cli's trust: that trust was
    given to kiro-cli, not to Claude Code's settings. Fails closed: an unreadable
    record, an ``off``, or an ``on`` given to other bytes answers False. An ``on`` given
    to the same bytes at the same place in another checkout of the same repository also
    counts (:func:`_same_repo_claude_keys`), unless *folder* itself is ``off`` or was
    turned off and not turned on again for Claude since (``claude_project_off``).
    """
    key = folder_key(folder)
    if key is None:
        return False
    try:
        with _LOCK:
            doc = _load()
    except StoreUnreadable:
        logger.warning(
            "project-hooks consent store is unreadable; Claude project settings stay off"
        )
        return False
    folders = doc.get("folders", {})
    if not digest or folders.get(key) == OFF:
        return False
    claude = _claude_digests(doc)
    if folders.get(key) == ON and claude.get(key, {}).get(name) == digest:
        return True
    if key in doc.get(_CLAUDE_OFF_KEY, []):
        # Turned off here and not turned on again for Claude: a KAS-only on since then
        # flips the shared folder state, and must not let a sibling's yes carry in.
        return False
    return bool(_same_repo_claude_keys(key, name, digest, folders, claude))


def _claude_digests(doc: Mapping[str, Any]) -> dict[str, dict[str, str]]:
    """``{folder: {name: digest}}`` over every Claude settings file."""
    return {k: dict(v) for k, v in doc.get(_CLAUDE_PRINTS_KEY, {}).items()}


def _same_repo_claude_keys(
    key: str,
    name: str,
    digest: str,
    folders: Mapping[str, str],
    claude: Mapping[str, Mapping[str, str]],
) -> list[str]:
    """The other folders whose Claude ``on`` for *name* with *digest* also covers *key*.

    A run worktree (subagent, task, crewmate, code channel) is a new folder each time,
    so a per-folder ``on`` could never reach it. Only a folder at the same place in
    another checkout of the same repository counts
    (``agent_sdk.linked_worktree.checkout_of``, which accepts a ``.git`` file
    only when git links back to it), so the same bytes in another repository, or a
    hand-made ``.git`` file naming this one, still ask. The digest covers the file's
    bytes, so an edit asks again. A Turn off pops these too (:func:`set_choice`).
    """
    others = [
        k
        for k, by in claude.items()
        if k != key and folders.get(k) == ON and by.get(name) == digest
    ]
    if not others or not digest:
        return []
    from kiro_crew.agent_sdk.linked_worktree import checkout_of

    here = checkout_of(key)
    return [] if here is None else [k for k in others if checkout_of(k) == here]


def _drop_carried_claude_on(
    key: str, folders: Mapping[str, str], claude: dict[str, dict[str, str]]
) -> None:
    """Pop each other checkout's Claude ``on`` that carries to *key* with its bytes now.

    A Turn off of *key* must stop its Claude settings, and a carried yes
    would otherwise keep them on. The other folders stay ``on`` for what they hold
    that *key* does not share. Blocking: digests *key*'s files and reads ``.git``.
    """
    for name, digest in claude_settings_prints(key).items():
        for other in _same_repo_claude_keys(key, name, digest, folders, claude):
            claude[other] = {n: d for n, d in claude[other].items() if n != name}


def _holds_claude_settings(key: str) -> bool:
    """Whether a Claude session in *key* holds one of the folder's own settings files."""
    from kiro_crew.agent_sdk.claude_project_settings_gate import folder_hold

    return any(folder_key(f.folder) == key for f in folder_hold(key).files)


#: ``set_choice``'s *tier*: a KAS folder agent's own hooks, the folder's own Claude
#: Code settings files, or (below) its opencode / MiMo project config.
TIER_KAS = "kas"
TIER_CLAUDE = "claude"
#: The opencode / MiMo Code project-config tier (:func:`harness_project_consented`).
TIER_HARNESS = "harness"

#: The KAS fingerprints a Claude-only ``on`` records when KAS had no ``on``. No hook
#: scan digests to either, so neither is ever a yes to the folder's hooks.
#: :data:`_KAS_UNSET` keeps "no Crew choice" for KAS (kiro-cli's trust still
#: decides); :data:`_KAS_OFF` keeps the owner's earlier KAS ``off`` (reads as
#: :data:`OFF`).
_KAS_UNSET = "0" * 64
_KAS_OFF = "f" * 64


def set_choice(
    folder: str | os.PathLike[str],
    enabled: bool,
    shown: str | None = None,
    *,
    tier: str | None = None,
    backend: str | None = None,
    expect_digest: str | None = None,
    shown_claude_prints: dict[str, str] | None = None,
) -> str:
    """Record the owner's ``on``/``off`` for *folder*; returns its key.

    *tier* scopes the choice to the card the owner clicked:

    * :data:`TIER_KAS` -- the folder's KAS hooks (:func:`hooks_fingerprint`).
    * :data:`TIER_CLAUDE` -- the folder's own Claude settings files
      (:func:`claude_settings_consented`).
      An ``off`` of the folder (any tier but harness) also pops each other checkout's
      Claude ``on`` that carries to it, so it is off in all of them.
    * :data:`TIER_HARNESS` -- the opencode / MiMo project config
      (:func:`harness_project_consented`); with *backend*, only that backend's digest.
      An ``off`` also pops each other checkout's ``on`` that carries to it, and marks
      the folder off so no later yes elsewhere carries back to it.
    * ``None`` -- every tier (``kirocrew project-settings hold`` and in-process
      callers). No HTTP caller reaches it: the PUT maps an absent tier to ``kas``.

    The KAS and Claude tiers share the folder's ``on``/``off``: a one-tier ``on`` keeps
    what the other was already given and covers nothing new there, and an ``off`` of
    either turns both off. The harness tier is its own record and never touches them.

    *shown* is the :attr:`FolderGateState.fingerprint` a KAS row was drawn from: an
    ``on`` whose hooks changed since raises :class:`HooksChanged`. *shown_claude_prints*
    is what a Claude row showed (``{file name: digest}``): the ``on`` covers only those
    files, and raises :class:`ChoiceStale` when one differs now. *expect_digest* on a
    harness+backend call raises :class:`HarnessConfigChanged` when the config digests
    differently now. Each refusal saves nothing.

    Raises ``ValueError`` for a folder that is not a directory or an unknown tier,
    :class:`StoreFull`, :class:`HarnessConfigBlocked`, and ``OSError``
    (:class:`StoreUnreadable` included) when the record cannot be read.
    """
    if tier not in (None, TIER_KAS, TIER_CLAUDE, TIER_HARNESS):
        raise ValueError("tier must be kas, claude or harness")
    key = folder_key(folder)
    if key is None:
        raise ValueError("folder is not an existing directory")
    do_folder = tier != TIER_HARNESS
    do_kas = tier in (None, TIER_KAS)
    do_claude = tier in (None, TIER_CLAUDE)
    do_harness = tier in (None, TIER_HARNESS)
    # A harness-tier card speaks for ONE backend and shows only its files, so with a
    # backend named it records just that backend's digest and leaves a sibling's own
    # ``on`` in place.
    one_backend = backend if tier == TIER_HARNESS else None
    # Read before the lock: the hold reads this record through ``_LOCK`` itself.
    empty_row_on_held = (
        enabled and do_claude and shown_claude_prints == {} and _holds_claude_settings(key)
    )
    with _store_lock():
        doc = _load()
        folders = dict(doc.get("folders", {}))
        prints = dict(doc.get("hook_fingerprints", {}))
        claude = _claude_digests(doc)
        harness = _harness_prints(doc)
        codex_off = list(doc.get(_CODEX_OFF_KEY, []))
        harness_off = {k: list(v) for k, v in doc.get(_HARNESS_OFF_KEY, {}).items()}
        claude_off = list(doc.get(_CLAUDE_OFF_KEY, []))
        if do_folder and (not enabled or do_claude) and key in claude_off:
            # An off re-adds it below; only a Claude on clears it, never a KAS-only on.
            claude_off.remove(key)
        if do_folder:
            if key not in folders and len(folders) >= _MAX_FOLDERS:
                # Never evict: a dropped Crew turn-off would hand the folder back to
                # kiro-cli's trust and start its hooks again.
                raise StoreFull("the project-hooks record holds the most folders it can")
            before = folders.get(key)
            was_on = before == ON
            folders[key] = ON if enabled else OFF
            if enabled:
                if do_claude:
                    current = claude_settings_prints(key)
                    if shown_claude_prints is None:
                        claude[key] = current
                    elif empty_row_on_held or any(
                        current.get(n) != d for n, d in shown_claude_prints.items()
                    ):
                        # A row drawn with no digests (or other ones) never covers a
                        # file the folder holds now: a new row shows what it would load.
                        raise ChoiceStale(
                            "the folder's Claude settings changed since they were shown"
                        )
                    else:
                        # Only the files the row showed: one it did not is held again
                        # and gets its own row.
                        kept = claude.get(key, {}) if was_on else {}
                        claude[key] = {**kept, **shown_claude_prints}
                    vetoed = before == OFF or key in doc.get(_CLAUDE_OFF_KEY, [])
                    if vetoed and any(claude[key].get(n) != d for n, d in current.items()):
                        # A file this on did not cover stays off here: no carry for it.
                        claude_off.append(key)
                elif not was_on:
                    claude[key] = {}
                    if before == OFF and key not in claude_off:
                        # An off saved before this list existed: keep it for Claude.
                        claude_off.append(key)
                if do_kas:
                    # An incomplete scan is fingerprinted with its marker: the folder then
                    # reads as on but blocked until its files read again (and ask again).
                    prints[key] = hooks_fingerprint(key)
                    if shown is not None and shown != prints[key]:
                        raise HooksChanged("the folder's hooks changed after the row was drawn")
                elif not was_on:
                    prints[key] = _KAS_OFF if before == OFF else _KAS_UNSET
            else:
                # Off covers what On covered: other checkouts' yes carried here too.
                _drop_carried_claude_on(key, folders, claude)
                claude_off.append(key)
                prints.pop(key, None)
                claude.pop(key, None)
        if do_harness:
            if enabled:
                if key not in harness and len(harness) >= _MAX_FOLDERS:
                    raise StoreFull("the project-hooks record holds the most folders it can")
                if one_backend is not None:
                    from kiro_crew.agent_sdk.project_config_gate import project_config_blocked

                    reason = project_config_blocked(key, one_backend)
                    if reason:
                        # Un-vouchable: no ``on`` can cover it. Say so plainly rather than
                        # letting the empty print below read as a (false) "config changed".
                        raise HarnessConfigBlocked(f"cannot approve: {reason}")
                    new = _harness_project_prints(key, only=one_backend)
                    if expect_digest is not None and new.get(one_backend) != expect_digest:
                        # The bytes changed (or became un-vouchable) since the card was
                        # shown: approve nothing, ask again.
                        raise HarnessConfigChanged(
                            "the project config changed since it was shown; re-check it"
                        )
                    merged = dict(harness.get(key, {}))
                    merged.update(new)
                    harness[key] = merged
                else:
                    harness[key] = _harness_project_prints(key)
                if one_backend in (None, _CODEX_BACKEND) and key in codex_off:
                    codex_off.remove(key)
                still_off = [b for b in harness_off.pop(key, []) if one_backend not in (None, b)]
                if still_off:
                    harness_off[key] = still_off
            elif one_backend is not None:
                if one_backend == _CODEX_BACKEND:
                    _drop_carried_codex_on(key, harness)
                    _mark_codex_off(codex_off, key)
                else:
                    _drop_carried_harness_on(key, one_backend, harness)
                    _mark_harness_off(harness_off, key, one_backend)
                cur = dict(harness.get(key, {}))
                cur.pop(one_backend, None)
                if cur:
                    harness[key] = cur
                else:
                    harness.pop(key, None)
            else:
                # Every harness off: Codex's off holds whatever the folder has now, so a
                # config it gains later takes no carried yes either.
                _drop_carried_codex_on(key, harness)
                _mark_codex_off(codex_off, key)
                for b in sorted(_HARNESS_BACKENDS):
                    # Marked even with no config now: one that returns stays held.
                    _drop_carried_harness_on(key, b, harness)
                    _mark_harness_off(harness_off, key, b)
                harness.pop(key, None)
        doc["folders"] = folders
        doc["hook_fingerprints"] = prints
        doc[_CLAUDE_PRINTS_KEY] = claude
        _store_harness_prints(doc, harness)
        if codex_off or _CODEX_OFF_KEY in doc:
            doc[_CODEX_OFF_KEY] = codex_off
        if harness_off or _HARNESS_OFF_KEY in doc:
            doc[_HARNESS_OFF_KEY] = harness_off
        if claude_off or _CLAUDE_OFF_KEY in doc:
            doc[_CLAUDE_OFF_KEY] = claude_off
        _write(doc)
    return key


def mark_kiro_cli_notice_shown(folder: str | os.PathLike[str]) -> bool:
    """Mark the "running because of kiro-cli" notice shown for *folder*.

    ``True`` only the first time, so the caller shows the notice once per folder.
    A failed write answers ``False`` (no notice) rather than raising.
    """
    key = folder_key(folder)
    if key is None:
        return False
    try:
        with _store_lock():
            doc = _load()
            shown = list(doc.get("kiro_cli_notified", []))
            if key in shown:
                return False
            doc["kiro_cli_notified"] = (shown + [key])[-_MAX_FOLDERS:]
            _write(doc)
    except Exception:  # noqa: BLE001 - a notice mark must never fail a turn
        logger.debug("could not record the project-hooks notice mark", exc_info=True)
        return False
    return True
