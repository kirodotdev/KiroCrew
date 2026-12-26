"""The whole data home hidden from an app's sandboxed child (App Kit seam level 71).

``hide_data_home`` on the backend SDK's spawn names asks for this. The child gets a mask
over every root the gateway's data home is reached at: the live ``config_dir()``, its
``apps`` folder when that resolves somewhere else, and the default ``~/.kiro/crew`` and
``~/.kirocrew`` when they exist. Each root is spelled by the path it resolves to, or on
Linux, on a home that is a link, as ``config_dir()`` is written through that link
(:func:`_launcher_names`), and everything ``hide_data_home_secrets`` hides is hidden as
well. Inside that mask two things stay reachable, and nothing else:

* **The four governance ceilings** (``spawn.READABLE_CEILING_LEAVES``), readable and
  never writable at every data home: each file as a read-only copy on Linux (taken when
  the child starts) and a read carve-out on macOS, and ``profiles`` as a read-only window
  over the live directory. A hidden ceiling reads as the permissive default, so hiding
  one would remove it.
* **The child's working directory**, when it sits strictly inside the calling app's own
  ``data_dir``: one read-write window, pinned by the device and inode read here. The
  child starts in the directory's resolved path. Its ancestors and siblings,
  the rest of ``data_dir`` included, stay masked.

Only the working directory can open a window: no list and no other keyword names a
path. The rules for it, each a refusal before anything is prepared:

* it must resolve to a directory, and may not hold a ``..`` component;
* when it is in the data home by its name or by the path it resolves to, it must
  resolve strictly inside the app's own ``data_dir``, never to ``data_dir`` itself, an
  ancestor, the data home or another app's directory, so a link out of ``data_dir``
  refuses too. The app is the context passed as ``hide_data_home`` (its ``data_dir``
  must be the one the gateway keeps for that app), or the app the gateway started this
  backend for; with neither, no directory in the data home is exempt;
* it may not hold or sit in a protected path: any hidden or read-only data-home leaf
  (the ceilings and an app's declared masks included), any entry of
  ``security.sensitive_home_dirs()``, or any path the caller hides. This is judged by
  name and by directory identity, so a second name for a protected directory (another
  case on a case-insensitive filesystem) refuses too;
* a working directory outside the data home opens no window and is passed resolved.

``hide_kiro_home=True`` beside it (seam level 94) adds kiro-cli's own folders to the
candidates: ``~/.kiro`` and the folder ``KIRO_HOME`` names, read through
``config.paths.kiro_home`` (:func:`kiro_folders`). Each is taken as the ``apps`` folder
is, a root when it resolves to a directory and never a data home, so the outermost root
is the mask, the ceilings stay readable at every data home beneath it, and a working
directory in one of them is judged as one in the data home. A folder that is or holds the
home directory refuses with ``SandboxUnavailableError``; one that is absent is skipped. A
name of the live data home (``config_dir()`` as written, or a default home that resolves
to it) that passes through a link inside one of the roots (``~/.kiro/crew`` linked to a
relocated data home) refuses too: the root's mask drops that link.

A layout the launcher could not mask by name (the data home reached through a link the
sandbox folds onto a link) and a ceiling that is not a plain file or directory refuse
with ``SandboxUnavailableError``. Every resolution here reads the filesystem, so it
runs off the event loop for the async names.
"""

from __future__ import annotations

import os
import stat
import sys
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

from kiro_crew import sandbox
from kiro_crew.apps.backend_sdk import spawn

#: ``(path, st_dev, st_ino)``: a window and the directory it was checked at.
WindowId = tuple[str, int, int]


def _unavailable(reason: str) -> sandbox.SandboxUnavailableError:
    return sandbox.SandboxUnavailableError(
        f"the data home cannot be hidden from a child here: {reason}, so no child was started",
        kind="no_backend",
        detail=reason,
    )


def _resolved(path: str) -> str | None:
    """*path* with every link resolved, or ``None`` when nothing is there."""
    try:
        return os.path.realpath(path, strict=True)
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        raise _unavailable(f"{path} could not be resolved") from exc


def _absolute(name: str) -> str:
    """*name* made absolute without folding it: each ``..`` stays where it was written.

    ``os.path.abspath`` folds ``a/link/../b`` to ``a/b`` before any link is read, while
    the kernel climbs from where ``link`` leads, so a folded name can reach another folder.
    """
    return name if os.path.isabs(name) else os.path.join(os.getcwd(), name)


def kiro_folders() -> tuple[str, ...]:
    """kiro-cli's own folders, as absolute paths: ``~/.kiro`` and the one ``KIRO_HOME`` names.

    ``config.paths.kiro_home`` reads ``KIRO_HOME``, as the gateway's own kiro-cli readers
    do: an unset value, or one it refuses (a filesystem root or a system directory),
    answers ``~/.kiro``, so the two are one folder then. ``~/.kiro`` keeps ``HOME`` as
    written, a ``..`` in it unfolded, and ``kiro_home`` returns ``KIRO_HOME`` resolved, so
    each is the folder the kernel reaches.
    """
    from kiro_crew.config.paths import KIRO_BASE_DIR_NAME, kiro_home

    try:
        folders = (Path.home() / KIRO_BASE_DIR_NAME, kiro_home())
    except Exception as exc:  # noqa: BLE001 - a folder that cannot be located refuses
        raise _unavailable("kiro-cli's folder could not be located") from exc
    return tuple(dict.fromkeys(_absolute(str(folder)) for folder in folders))


def _refuse_a_folder_over_home(folder: str, user_home: str) -> None:
    """Refuse a kiro-cli folder that is, or holds, the home directory.

    Judged by directory identity against the home directory and each of its ancestors,
    so another spelling of the same directory (another case on a case-insensitive
    filesystem) refuses too.
    """
    try:
        info = os.stat(folder)
    except OSError as exc:
        raise _unavailable(f"{folder} could not be read") from exc
    mine = (info.st_dev, info.st_ino)
    current = os.path.realpath(user_home)
    while True:
        try:
            found: os.stat_result | None = os.stat(current)
        except OSError:
            found = None
        if found is not None and (found.st_dev, found.st_ino) == mine:
            raise _unavailable("kiro-cli's folder is or holds the home directory")
        parent = os.path.dirname(current)
        if parent == current:
            return
        current = parent


#: Links followed on the way from the live data home's names before the walk refuses:
#: the limit Linux puts on the links in one path lookup.
_MAX_LINK_STEPS = 40


def _refuse_a_home_link_in_a_root(names: Iterable[str], roots: tuple[str, ...]) -> None:
    """Refuse when a name of the live data home passes through a link inside one of the *roots*.

    *names* are the live data home's names: ``config_dir()`` as written, ``KIROCREW_HOME``
    as the child inherits it, and each default home that resolves to the live data home.
    A root's mask is a stand-in that holds none of the root's own entries, so in the child
    such a link is absent and the name reaches nothing. For a crew-home alias, the
    launcher's check that it still names the data home once the masks are placed
    (``confirm_crew_home_aliases``) stops the child; for ``config_dir()`` itself, the
    gateway's own spelling of the data home reaches none of its ceilings. ``~/.kiro/crew``
    linked to a relocated data home is that layout, and so is a ``KIROCREW_HOME`` that
    names a link inside ``~/.kiro``, directly or by way of another link: each link a name
    meets is followed, so a link inside a root on the path the name takes is found wherever
    it sits. A name is walked as written, made absolute but never folded, so a ``..`` after
    a link climbs from where the link leads, as the kernel reads it. A link above every
    root, as a linked ``~/.kiro`` is, stays in the child's view, and a default home that
    resolves elsewhere, or nowhere, is not a name of the live data home. More than
    :data:`_MAX_LINK_STEPS` links refuses, as a link loop would.
    """
    pending = [_absolute(name) for name in names]
    seen = set(pending)
    followed_links = 0
    while pending:
        full = pending.pop()
        current, parent = full, os.path.dirname(full)
        while parent != current:
            if os.path.islink(current):
                real_parent = os.path.realpath(parent)
                held = [root for root in roots if spawn._within(real_parent, root)]
                if held:
                    raise _unavailable(
                        f"the link {current} leads to it from inside {held[0]}, which is masked"
                    )
                try:
                    target = os.readlink(current)
                except OSError as exc:
                    raise _unavailable(f"the link {current} could not be read") from exc
                # The path the name takes from here: the link's target, read from the link's
                # own folder, then the rest of the name below the link as written, so a ``..``
                # in either climbs from where the link leads, as the kernel's lookup does.
                followed = os.path.join(real_parent, target)
                rest = full[len(current) :].lstrip(os.sep)
                if rest:
                    followed = os.path.join(followed, rest)
                if followed not in seen:
                    followed_links += 1
                    if followed_links > _MAX_LINK_STEPS:
                        raise _unavailable(f"{full} passes through too many links")
                    seen.add(followed)
                    pending.append(followed)
            current, parent = parent, os.path.dirname(parent)


def data_home_roots(
    hide_kiro_home: bool = False,
) -> tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...]]:
    """``(roots, homes, spellings)`` of the data home, or the refusal.

    The candidates are the live ``config_dir()``, its ``apps`` folder and each default
    home under ``$HOME`` (``security.crew_home_prefixes()``), each taken on its own, and
    with *hide_kiro_home* kiro-cli's own folders (:func:`kiro_folders`), taken as the ``apps``
    folder is. *roots* are the outermost resolved directories among them, which the mask
    covers. They are told apart by resolved path, never by directory identity: a default
    home that is a bind mount of the live one has its identity and is still a second path
    to it, so it is masked too. *homes* are the resolved data homes (neither the ``apps``
    folder nor a kiro-cli folder is one), where the ceilings sit. *spellings* are every
    candidate as written and as resolved, for telling whether a working directory is in
    the data home.
    """
    from kiro_crew import security
    from kiro_crew.config.paths import config_dir

    try:
        live = _absolute(str(config_dir()))
        user_home = str(Path.home())
    except Exception as exc:  # noqa: BLE001 - a data home that cannot be located refuses
        raise _unavailable("the data home could not be located") from exc
    live_root = _resolved(live)
    if live_root is None or not os.path.isdir(live_root):
        raise _unavailable("the data home is not a directory")
    kiro = kiro_folders() if hide_kiro_home else ()
    candidates = [
        (os.path.join(live, "apps"), False),
        *((os.path.join(user_home, prefix), True) for prefix in security.crew_home_prefixes()),
        *((folder, False) for folder in kiro),
    ]
    found, homes, spellings = [live_root], [live_root], [live, live_root]
    # The live data home's names: as config_dir() writes it, KIROCREW_HOME as the child
    # inherits it (config_dir() returns it resolved, so a link in it is not seen there),
    # and each default home that resolves to it.
    live_names = [live]
    override = os.environ.get("KIROCREW_HOME") if kiro else None
    if override:
        spelled = _absolute(os.path.expanduser(override))
        if _resolved(spelled) == live_root:
            live_names.append(spelled)
    for name, is_home in candidates:
        spellings.append(os.path.normpath(name))
        real = _resolved(name)
        if real is None or not os.path.isdir(real):
            continue
        if name in kiro:
            # A mask over the home directory would hold every mask the tier places.
            _refuse_a_folder_over_home(real, user_home)
        spellings.append(real)
        found.append(real)
        if is_home:
            homes.append(real)
            if real == live_root:
                live_names.append(name)
    roots = [
        root
        for root in dict.fromkeys(found)
        if not any(other != root and spawn._within(root, other) for other in found)
    ]
    if kiro:
        _refuse_a_home_link_in_a_root(live_names, tuple(roots))
    return (
        tuple(roots),
        tuple(dict.fromkeys(homes)),
        tuple(dict.fromkeys(os.path.normcase(s) for s in spellings)),
    )


def _refuse_linked_layout(roots: tuple[str, ...]) -> None:
    """Refuse when the namespace plan would respell a root onto a link.

    The plan folds a ``$HOME`` spelling of the data home onto ``config_dir()``
    (``sandbox_plan.fold_crew_home_alias``), and the launcher opens a mask root without
    following a link before it pins the windows below it, so a fold onto a link would
    stop every window. Refused here, on every host, so the semantics are one.
    """
    from kiro_crew.sandbox_plan import fold_crew_home_alias

    aliases = sandbox._crew_home_alias_roots()
    for root in roots:
        folded = fold_crew_home_alias(root, aliases)
        if folded != root and os.path.islink(folded):
            raise _unavailable("the data home is reached through a link the sandbox masks by name")


def _launcher_names() -> Callable[[str], str]:
    """Gives, for a resolved path, the name the Linux launcher is to know it by.

    On a home that is a link (``/home/u -> /mnt/home/u``) ``config_dir()`` is written through
    it, and so is every leaf the sandbox records and pins there. The launcher looks each one
    up by name, so a mask of the resolved data home would hide them under names it does not
    know, and it would refuse the child. A path in that home is therefore handed over as
    ``config_dir()`` is written. A path elsewhere, a data home written resolved, and the
    macOS profile, which matches resolved paths, keep the resolved name. So does a data home
    reached through another link (a linked ``~/.kiro``), whose child the launcher still
    refuses. The platform decides, not the backend probe: one that fails here may pass when
    the spawn is admitted.
    """
    from kiro_crew.config.paths import config_dir

    home, live = str(Path.home()), str(config_dir())
    real = os.path.realpath(home)
    linked = os.path.normpath(home) == home != real and spawn._within(live, home)
    linked = linked and os.path.realpath(live) == real + live[len(home) :]
    if not linked or not sys.platform.startswith("linux"):
        return lambda path: path
    return lambda path: home + path[len(real) :] if spawn._within(path, real) else path


def _identity(root: str, name: str) -> WindowId:
    """*name*, which a link leads to the resolved *root*, tied to the folder found there, so
    the launcher refuses the child when the link leads elsewhere by then."""
    try:
        info = os.lstat(root)
    except OSError as exc:
        raise _unavailable(f"{root} could not be read") from exc
    return name, info.st_dev, info.st_ino


def _ceilings(homes: tuple[str, ...]) -> tuple[list[str], list[str], list[WindowId]]:
    """``(files, windows, window ids)`` that keep the ceilings readable at each data home.

    A directory leaf (``profiles``) is a read-only window, pinned when it exists; a file
    leaf is a read-only copy (Linux) or carve-out (macOS), skipped by the launcher when
    absent, as the host has none either. Anything else at a ceiling's name refuses.
    """
    files: list[str] = []
    windows: list[str] = []
    ids: list[WindowId] = []
    for home in homes:
        for leaf in spawn.READABLE_CEILING_LEAVES:
            path = os.path.join(home, leaf)
            try:
                info: os.stat_result | None = os.lstat(path)
            except FileNotFoundError:
                info = None
            except OSError as exc:
                raise _unavailable(f"the governance ceiling {path} could not be read") from exc
            if leaf in sandbox._CREW_PRECREATE_READONLY_DIR_LEAVES:
                if info is not None and not stat.S_ISDIR(info.st_mode):
                    raise _unavailable(f"the governance ceiling {path} is not a directory")
                windows.append(path)
                if info is not None:
                    ids.append((path, info.st_dev, info.st_ino))
            else:
                if info is not None and not stat.S_ISREG(info.st_mode):
                    raise _unavailable(f"the governance ceiling {path} is not a regular file")
                files.append(path)
    return files, windows, ids


def _protected_targets(hidden: tuple[str, ...]) -> tuple[str, ...]:
    """Every path a working-directory window may neither hold nor sit in.

    The gateway's read+write floor (``security.sensitive_home_dirs()``), every hidden,
    read-only and visible data-home leaf with the ones apps declare, at each data-home
    spelling, and the caller's own hidden paths. Read per call, so a leaf the gateway or
    an app manifest adds is judged by the next spawn.
    """
    from kiro_crew import security

    home = str(Path.home())
    leaves = (
        *sandbox._CREW_HIDDEN_LEAVES,
        *sandbox._RELOCATED_CREW_HIDDEN_LEAVES,
        *sandbox._CREW_READONLY_LEAVES,
        *sandbox._CREW_SANDBOX_VISIBLE_LEAVES,
        *sandbox._app_declared_leaves(),
        *sandbox._app_declared_readonly_leaves(),
    )
    return (
        *(os.path.join(home, rel) for rel in security.sensitive_home_dirs()),
        *spawn._crew_leaf_targets(tuple(dict.fromkeys(leaves))),
        *hidden,
    )


def _own_data_dir(caller: tuple[str, Path | None]) -> str:
    """The resolved ``data_dir`` the gateway keeps for the calling app, or ``ValueError``."""
    from kiro_crew.apps.execution import APP_NAME_RE
    from kiro_crew.apps.manager import app_dir

    name, claimed = caller
    if not APP_NAME_RE.fullmatch(name):
        raise ValueError(f"not an app name: {name!r}")
    try:
        own = _resolved(os.path.join(str(app_dir(name)), "data"))
    except (ValueError, sandbox.SandboxUnavailableError) as exc:
        raise ValueError(f"the data directory of the app {name!r} could not be resolved") from exc
    if own is None or not os.path.isdir(own):
        raise ValueError(f"the app {name!r} has no data directory")
    if claimed is not None and os.path.realpath(os.fspath(claimed)) != own:
        raise ValueError("ctx.data_dir is not the data directory the gateway keeps for this app")
    return own


def exempt_cwd(
    cwd: Any,
    spellings: tuple[str, ...],
    caller: tuple[str, Path | None] | None,
    hidden: tuple[str, ...],
) -> tuple[str, WindowId | None]:
    """``(resolved cwd, window)`` for the child's working directory, or the refusal.

    The window is ``None`` for a directory outside the data home, which needs none.
    """
    raw = os.fspath(cwd)
    if not isinstance(raw, str) or not raw or "\x00" in raw:
        raise TypeError("with hide_data_home, cwd must be a non-empty str or os.PathLike[str]")
    if ".." in Path(raw).parts:
        raise ValueError("with hide_data_home, the child's working directory may not hold '..'")
    lexical = os.path.normcase(os.path.abspath(raw))
    try:
        real = os.path.realpath(raw, strict=True)
        info = os.lstat(real)
    except (OSError, ValueError) as exc:
        raise ValueError("the child's working directory could not be resolved") from exc
    if not stat.S_ISDIR(info.st_mode):
        raise ValueError("the child's working directory is not a directory")
    resolved = os.path.normcase(real)
    if not any(spawn._within(name, root) for root in spellings for name in (lexical, resolved)):
        return real, None
    if caller is None:
        raise ValueError(
            "a working directory in the data home needs the calling app: pass "
            "hide_data_home=ctx, or start the child from the app's spawned backend"
        )
    own = os.path.normcase(_own_data_dir(caller))
    if resolved == own or not spawn._within(resolved, own):
        raise ValueError(
            "with hide_data_home, the child's working directory must resolve strictly "
            "inside the app's own data_dir"
        )
    targets = {s for target in _protected_targets(hidden) for s in spawn._spellings(target)}
    window = (info.st_dev, info.st_ino)
    by_name = any(spawn._within(s, resolved) or spawn._within(resolved, s) for s in targets)
    if by_name or _overlaps_by_identity(real, own, window, targets):
        # The protected path is not named: the list records where secrets live.
        raise ValueError(
            "the child's working directory holds or sits in a path the sandbox "
            "keeps hidden or read-only, so it cannot be opened to the child"
        )
    return real, (real, *window)


def _overlaps_by_identity(
    real: str, own: str, window: tuple[int, int], targets: Iterable[str]
) -> bool:
    """Whether the window at *real* is, sits in or holds a protected target by identity.

    A name comparison misses a second name the filesystem gives one directory. On a
    case-insensitive filesystem (APFS, ext4 casefold) ``data/EDITS`` and ``data/edits``
    are one directory, and ``realpath`` keeps the spelling it was given, so the window
    would bind that directory under a name no mask matches. ``(st_dev, st_ino)`` is the
    filesystem's own answer, read with ``lstat`` as ``sandbox_workspace`` reads it. The
    window sits in a target when the target's identity is the window's or one of its
    ancestors' up to *own*, the app's ``data_dir``; it holds one when the window's
    identity is on a target's ancestor chain, a target not created yet included. A path
    that cannot be read has no identity and matches nothing, so a filesystem that keeps
    case apart answers as the name comparison does.
    """
    seen: dict[str, tuple[int, int] | None] = {}

    def identity(path: str) -> tuple[int, int] | None:
        if path not in seen:
            try:
                found = os.lstat(path)
            except (OSError, ValueError):
                seen[path] = None
            else:
                seen[path] = (found.st_dev, found.st_ino)
        return seen[path]

    chain: set[tuple[int, int]] = set()
    current = real
    while True:
        found = identity(current)
        if found is not None:
            chain.add(found)
        parent = os.path.dirname(current)
        if os.path.normcase(current) == own or parent == current:
            break
        current = parent
    for target in targets:
        if identity(target) in chain:
            return True
        current = target
        while True:
            if identity(current) == window:
                return True
            parent = os.path.dirname(current)
            if parent == current:
                break
            current = parent
    return False


def whole_data_home(
    hidden: tuple[str, ...],
    cwd: Any,
    caller: tuple[str, Path | None] | None,
    *,
    hide_kiro_home: bool = False,
) -> spawn.SpawnMasks:
    """The masks for one ``hide_data_home`` spawn, or the refusal (module docstring).

    *hidden* is the caller's checked paths with the data home's secrets; the data home
    roots, kiro-cli's folders among them with *hide_kiro_home*, are added after them. A
    context given as the value must name its app's own ``data_dir`` whether or not there
    is a *cwd*. It reads the filesystem, so it blocks.
    """
    if caller is not None and caller[1] is not None:
        # A context passed as the value is checked on every spawn, a cwd or none.
        _own_data_dir(caller)
    resolved_roots, homes, spellings = data_home_roots(hide_kiro_home)
    named = _launcher_names()
    roots = tuple(map(named, resolved_roots))
    _refuse_linked_layout(roots)
    root_ids = [_identity(root, name) for root, name in zip(resolved_roots, roots) if root != name]
    files, readonly, readonly_ids = _ceilings(homes)
    work_dir: str | None = None
    window: WindowId | None = None
    if cwd is not None:
        work_dir, window = exempt_cwd(cwd, spellings, caller, hidden)
    window_ids = (*((window,) if window else ()), *readonly_ids)
    return spawn.SpawnMasks(
        hidden=tuple(dict.fromkeys((*hidden, *roots))),
        hidden_ids=tuple(root_ids),
        private_dirs=(named(window[0]),) if window else (),
        private_dir_ids=tuple((named(path), dev, ino) for path, dev, ino in window_ids),
        readonly_windows=tuple(dict.fromkeys(map(named, readonly))),
        expose_files=tuple(dict.fromkeys(map(named, files))),
        cwd=work_dir,
        cwd_id=window,
    )
