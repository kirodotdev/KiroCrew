"""Linking an app's skills into the Kiro Crew skills directory.

``_register_skills`` / ``_deregister_skills`` and the startup reconcile that keeps an
enabled app's manifest-declared skills linked (``reconcile_app_skills``).

Part of the ``kiro_crew.apps.bridges`` family: callers and tests reach every name here
as ``kiro_crew.apps.bridges.<name>``, and a patch there reaches this module too
(:mod:`kiro_crew._facade_mirror`). This module never imports the facade.
"""

from __future__ import annotations

import errno
import json
import logging
import os
import shutil
import stat
import threading
from pathlib import Path

from kiro_crew import pinned_fs, platform_compat, skill_live_loaders
from kiro_crew.apps.bridges_sources import (
    _namespace,
    _registration_denied,
    _registration_source,
    _skills_dir,
)
from kiro_crew.apps.manager import INSTALLED_META_FILENAME, app_dir, get_app
from kiro_crew.apps.manifest import (
    AppManifest,
    Containment,
    contained_in_screened_root,
    screen_app_path,
)
from kiro_crew.atomic_write import atomic_write
from kiro_crew.sel import sel
from kiro_crew.skills_builtin_provenance import _APP_SKILL_COPY_MARKER

logger = logging.getLogger("kiro_crew.apps.bridges")


# ---------------------------------------------------------------------------
# Skill registration
# ---------------------------------------------------------------------------

_RESERVED_SKILL_DIRS = {"auto"}

#: Names the owning app of every app-skill link (see ``_write_app_skill_links``).
_APP_SKILL_LINKS = ".app-skill-links.json"
_APP_SKILL_LINKS_LOCK = threading.Lock()

#: A symlink refused with one of these means the filesystem holds no links at all
#: (Linux answers EPERM on FAT and exFAT), so the skill is copied instead. Any other
#: error (EACCES, ENOSPC, ...) still leaves the skill out.
_NO_LINK_ERRNOS = frozenset(
    code
    for code in (
        errno.EPERM,
        errno.ENOSYS,
        getattr(errno, "ENOTSUP", None),
        getattr(errno, "EOPNOTSUPP", None),
    )
    if code is not None
)


def _is_app_skill_copy(path: Path) -> bool:
    """Whether *path* is a skill folder ``_copy_app_skill`` made (a real folder, marked).

    The folder is opened with ``O_NOFOLLOW`` and the marker looked up relative to
    that descriptor, so a link at *path*, or one swapped in mid-check, is never
    followed and answers False. Windows never makes a copy, so it answers False.
    """
    if os.name == "nt":
        return False
    flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(path, flags)
    except OSError:
        return False
    try:
        os.stat(_APP_SKILL_COPY_MARKER, dir_fd=fd, follow_symlinks=False)
        return True
    except OSError:
        return False
    finally:
        os.close(fd)


def _copy_app_skill(source: Path, dest: Path, within: str) -> None:
    """Copy the skill folder *source* to the new folder *dest*, for a skills root with no links.

    POSIX only: Windows falls back to a junction and never gets here. The marker is
    written first, so a copy cut short by a crash is still recognised and replaced.
    The walk never follows a link: ``os.fwalk`` holds each source folder open and
    descends only into a folder that is the one it listed, and each file is opened
    relative to that descriptor with ``O_NOFOLLOW``. A link, a non-regular file and a
    hard link the installed RECORD does not vouch for are left out, so the copy
    holds only bytes that are the app's own; a ``SKILL.md`` left out so, in any
    folder, fails the copy. The source folder, once open, must really be inside *within* (the
    screened app root), so a folder swapped for a link after the path screen copies
    nothing. The destination is written relative to descriptors the same way.
    No mode or time is copied: FAT refuses a chmod it cannot express, so only the
    owner's execute bit is carried, in the mode ``os.open`` creates the file with.
    Raises ``OSError``; the caller removes what was made.

    shortcut: the copy is not size-capped, as app skills are small; add a cap if an
    app ever ships a large skill tree.
    """
    nofollow = getattr(os, "O_NOFOLLOW", 0)
    os.mkdir(dest, 0o700)
    dest_fd = os.open(dest, os.O_RDONLY | os.O_DIRECTORY | nofollow)
    try:
        os.close(
            os.open(
                _APP_SKILL_COPY_MARKER,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL | nofollow,
                0o600,
                dir_fd=dest_fd,
            )
        )
        walked = False
        # onerror re-raises: a folder the walk cannot open fails the copy instead of
        # leaving a skill that looks whole with part of it missing.
        for dirpath, dirnames, filenames, src_fd in os.fwalk(
            source, follow_symlinks=False, onerror=_reraise
        ):
            rel = os.path.relpath(dirpath, source)
            if rel == ".":
                walked = True
                real = pinned_fs.fd_real_path(src_fd)
                if real is None or not Path(real).is_relative_to(within):
                    raise OSError(errno.EXDEV, "the skill folder is no longer inside the app")
                out_fd = dest_fd
            else:
                # Opened on arrival and closed when its files are done, so a wide
                # tree holds one destination descriptor besides the root's.
                out_fd = os.open(rel, os.O_RDONLY | os.O_DIRECTORY | nofollow, dir_fd=dest_fd)
            try:
                _copy_folder_entries(src_fd, out_fd, dirnames, filenames, nofollow)
                if "SKILL.md" in filenames:
                    try:
                        os.stat("SKILL.md", dir_fd=out_fd, follow_symlinks=False)
                    except FileNotFoundError:
                        # Left out above (a link, or a hard link no RECORD vouches
                        # for): fail rather than register a skill that is not there.
                        where = "SKILL.md" if rel == "." else f"{rel}/SKILL.md"
                        raise OSError(
                            errno.EPERM, f"{where} is a link or an unverified hard link"
                        ) from None
            finally:
                if out_fd != dest_fd:
                    os.close(out_fd)
        if not walked:
            # fwalk yields nothing for a top that is a link.
            raise OSError(errno.ENOENT, "the skill folder could not be opened")
    finally:
        os.close(dest_fd)


def _reraise(exc: OSError) -> None:
    raise exc


def _copy_folder_entries(
    src_fd: int, out_fd: int, dirnames: list[str], filenames: list[str], nofollow: int
) -> None:
    """Make one source folder's subfolders and copy its files, for ``_copy_app_skill``.

    *dirnames* is pruned in place to the real folders, so ``os.fwalk`` never opens
    a link.
    """
    kept: list[str] = []
    for name in dirnames:
        if not stat.S_ISDIR(os.stat(name, dir_fd=src_fd, follow_symlinks=False).st_mode):
            continue  # a link to a folder: left out, never followed
        os.mkdir(name, 0o700, dir_fd=out_fd)
        kept.append(name)
    dirnames[:] = kept
    for name in filenames:
        if name == _APP_SKILL_COPY_MARKER:
            continue
        if not stat.S_ISREG(os.stat(name, dir_fd=src_fd, follow_symlinks=False).st_mode):
            continue  # a link, socket, FIFO or device: left out, never opened
        try:
            fd = os.open(name, os.O_RDONLY | nofollow | os.O_NONBLOCK, dir_fd=src_fd)
        except OSError as exc:
            if exc.errno == errno.ELOOP:
                continue  # a link: left out
            raise
        with os.fdopen(fd, "rb") as src:
            info = os.fstat(src.fileno())
            if not stat.S_ISREG(info.st_mode):
                continue
            data: bytes | None = None
            if info.st_nlink != 1:
                # A hard link is copied only when its bytes are the ones the
                # installed package's RECORD lists for it (uv hard-links a wheel's
                # files); any other is left out.
                from kiro_crew.skills_discovery import _recorded_bytes_match

                data = src.read()
                real = pinned_fs.fd_real_path(src.fileno())
                if real is None or not _recorded_bytes_match(real, data):
                    continue
            mode = 0o700 if info.st_mode & stat.S_IXUSR else 0o600
            out = os.open(
                name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | nofollow, mode, dir_fd=out_fd
            )
            with os.fdopen(out, "wb") as dst:
                if data is None:
                    shutil.copyfileobj(src, dst)
                else:
                    dst.write(data)


def _drop_stale_copy(app_skills_dir: Path, skill_path: Path) -> None:
    """Remove the marked copy of a declared skill whose source is gone or refused.

    A link to a missing source serves nothing, but a copy would keep serving the old
    files, so it goes once registration has judged the source.
    """
    stale = app_skills_dir / skill_path.name
    if _is_app_skill_copy(stale):
        shutil.rmtree(stale)


def _register_skills(
    app_name: str,
    manifest: AppManifest,
    app_root: Path,
    io_failures: list[str] | None = None,
    left_out: list[str] | None = None,
) -> list[str]:
    """Symlink app skill directories into ~/.kiro/crew/skills/.

    Always creates a namespaced link (``skills/{app_name}/{skill_name}``), and
    usually a flat link (``skills/{skill_name}``) too, so the skill scanner finds
    the skill whether it walks subdirectories or only checks the top level. The
    flat link is skipped when the skill has the app's own name (the flat path IS
    the namespaced directory), when the name is in ``_RESERVED_SKILL_DIRS``, and
    when a real directory of that name already exists; an existing flat link is
    repointed, so it belongs to whichever app registered last. Only the
    namespaced path is safe to name in a ``skill://`` mapping.

    ``io_failures``, when supplied, collects the skills skipped because the path
    screen could not check them, which a later registration can still link.

    ``left_out``, when supplied, receives one line per declared skill this pass
    did not link for a reason a retry does not fix (the entry as the manifest
    spells it and the reason), so enable and update can show the person what to fix.

    Returns list of registered skill names (namespaced).
    """
    registered: list[str] = []

    def skipped(entry: str, reason: str) -> None:
        if left_out is not None:
            left_out.append(f"skill {entry!r} was not registered: {reason}")

    if not manifest.skills:
        # Nothing to link. Creating the namespaced dir anyway leaves an EMPTY
        # ``skills/<app_name>/`` behind, and when a PACKAGED builtin skill shares
        # the app's name that empty dir masks it: ``_ensure_builtin_skills`` copies
        # at gateway start, app registration runs after, and the mkdir then leaves a
        # directory whose ``SKILL.md`` is gone — so every SOP the app's cron prompts
        # point at silently does not exist on disk. A former built-in whose skill
        # shipped under ``builtin_skills/`` (Ops Mission Control's did, because a
        # builtin's app dir is never copied into the data home) shares its name so.
        return registered

    skills_root = _skills_dir()
    app_skills_dir = skills_root / app_name
    app_skills_dir.mkdir(parents=True, exist_ok=True)

    screened_root = screen_app_path(app_root)
    for skill_path_str in manifest.skills:
        skill_path = app_root / skill_path_str
        contained = contained_in_screened_root(skill_path, screened_root)
        if contained is Containment.UNCHECKED:
            # Unverified is not refused: report it as retryable.
            logger.warning("App %s: skill path could not be checked: %s", app_name, skill_path)
            if io_failures is not None:
                io_failures.append(str(skill_path))
            continue
        if contained is Containment.REFUSED:
            logger.warning(
                "App %s: skill path is refused by the path screen: %s", app_name, skill_path
            )
            skipped(skill_path_str, "the path is refused by the path screen")
            _drop_stale_copy(app_skills_dir, skill_path)
            continue
        if contained is Containment.OUTSIDE:
            logger.warning("App %s: skill path escapes app root: %s", app_name, skill_path)
            skipped(skill_path_str, "the path is outside the app")
            _drop_stale_copy(app_skills_dir, skill_path)
            continue
        if not skill_path.is_dir():
            logger.warning("App %s: skill directory not found: %s", app_name, skill_path)
            skipped(skill_path_str, "directory not found")
            _drop_stale_copy(app_skills_dir, skill_path)
            continue

        skill_name = skill_path.name

        # Namespaced link: ~/.kiro/crew/skills/{app_name}/{skill_name}
        link_path = app_skills_dir / skill_name
        if link_path.exists() or platform_compat.is_link_or_junction(link_path):
            if platform_compat.is_link_or_junction(link_path):
                # Symlink OR Windows junction — remove the link, not its target.
                platform_compat.unlink_link_or_junction(link_path)
            else:
                shutil.rmtree(link_path)

        # Flat link: ~/.kiro/crew/skills/{skill_name} (for skill scanner)
        if skill_name in _RESERVED_SKILL_DIRS:
            logger.info("App %s: skipping flat link for reserved name %s", app_name, skill_name)
            flat_link = None
        else:
            flat_link = skills_root / skill_name
            if flat_link.exists() or platform_compat.is_link_or_junction(flat_link):
                if platform_compat.is_link_or_junction(flat_link):
                    platform_compat.unlink_link_or_junction(flat_link)
                else:
                    logger.info(
                        "App %s: skipping flat link for %s — non-symlink dir exists",
                        app_name,
                        skill_name,
                    )
                    flat_link = None  # type: ignore[assignment]

        try:
            # symlink on POSIX; directory junction on non-admin Windows (a plain
            # os.symlink there raises WinError 1314 and would silently drop every
            # app skill for the ordinary user).
            platform_compat.symlink_or_junction(str(skill_path), str(link_path))
        except OSError as exc:
            if exc.errno not in _NO_LINK_ERRNOS or not isinstance(screened_root, str):
                logger.warning("Failed to link skill %s: %s", skill_name, exc)
                skipped(skill_path_str, f"the link failed ({exc.strerror or type(exc).__name__})")
                continue
            # The filesystem holds no links (FAT or exFAT on Linux): copy the skill
            # in. Every registration (enable, update, each start) replaces the copy.
            # No flat entry: a second copy is a second skill to the catalog.
            try:
                _copy_app_skill(skill_path, link_path, screened_root)
            except OSError as copy_exc:
                shutil.rmtree(link_path, ignore_errors=True)
                logger.warning("Failed to copy skill %s: %s", skill_name, copy_exc)
                skipped(
                    skill_path_str,
                    "the data home cannot hold links and the copy failed "
                    f"({copy_exc.strerror or type(copy_exc).__name__})",
                )
                continue
            namespaced = _namespace(app_name, skill_name)
            registered.append(namespaced)
            logger.info("Registered skill as a copy: %s <- %s", namespaced, skill_path)
            continue
        try:
            if flat_link is not None:
                platform_compat.symlink_or_junction(str(skill_path), str(flat_link))
            namespaced = _namespace(app_name, skill_name)
            registered.append(namespaced)
            logger.info("Registered skill: %s -> %s", namespaced, skill_path)
        except OSError as exc:
            logger.warning("Failed to link skill %s: %s", skill_name, exc)
            skipped(skill_path_str, f"the link failed ({exc.strerror or type(exc).__name__})")

    _write_app_skill_links()
    if registered:
        sel().log_tool_invocation(
            session_key="",
            agent="kirocrew",
            source="app_bridge",
            tool_name="register_skills",
            tool_kind="permission_change",
            outcome="completed",
            resources=f"app={app_name} skills={registered}",
        )
    else:
        sel().log_tool_invocation(
            session_key="",
            agent="kirocrew",
            source="app_bridge",
            tool_name="register_skills",
            tool_kind="permission_change",
            outcome="no_op",
            resources=f"app={app_name} skills=[]",
        )
    return registered


def _deregister_skills(app_name: str) -> int:
    """Remove the app's skill symlinks from ~/.kiro/crew/skills/.

    Removes **only what registration created** — the symlinks, the marked copies
    made where the filesystem holds no links, and the directory itself once it
    holds nothing else. It must NOT ``rmtree`` unconditionally: when a
    PACKAGED builtin skill shares the app's name, ``skills/<app_name>/`` is that
    skill's real directory, not an app-owned link farm. Blowing it away deletes a
    shipped skill and every SOP under it, leaving the app's cron prompts pointing at
    missing files — silently, since a missing skill file is not an error anywhere.
    Real case: a former built-in whose skill shipped under ``builtin_skills/`` (Ops
    Mission Control's did), because a builtin app's own directory is never copied
    into the data home.
    """
    skills_root = _skills_dir()
    app_skills_dir = skills_root / app_name
    if not app_skills_dir.exists():
        return 0
    try:
        removed_skills = [
            item.name
            for item in app_skills_dir.iterdir()
            if platform_compat.is_link_or_junction(item) or _is_app_skill_copy(item)
        ]
        for item in app_skills_dir.iterdir():
            if _is_app_skill_copy(item):
                # A copy registration made where links are refused (FAT, exFAT).
                shutil.rmtree(item)
                continue
            # Symlink on POSIX, directory junction on non-admin Windows.
            if platform_compat.is_link_or_junction(item):
                if item.name in _RESERVED_SKILL_DIRS:
                    continue
                target = item.resolve()
                flat_link = skills_root / item.name
                # is_link_or_junction: a junction (non-admin Windows) is not a
                # symlink, and unlink_link_or_junction removes the link, never
                # the target it points at.
                if platform_compat.is_link_or_junction(flat_link) and flat_link.resolve() == target:
                    platform_compat.unlink_link_or_junction(flat_link)

                    # Another app that declares the same skill name keeps the flat link.
                    def _installed_namespace(path: Path) -> bool:
                        # A user's own file or folder here is not an app's, and a name
                        # that is not a valid app name is skipped, not raised on.
                        try:
                            return (
                                path.is_dir()
                                and (app_dir(path.name) / INSTALLED_META_FILENAME).is_file()
                            )
                        except ValueError:
                            return False

                    for other in sorted(skills_root.iterdir()):
                        sibling = other / item.name
                        if (
                            other != app_skills_dir
                            and not platform_compat.is_link_or_junction(other)
                            and _installed_namespace(other)
                            and platform_compat.is_link_or_junction(sibling)
                            and sibling.is_dir()
                        ):
                            platform_compat.symlink_or_junction(
                                str(sibling.resolve()), str(flat_link)
                            )
                            break
                platform_compat.unlink_link_or_junction(item)
        # Only prune the directory if registration is all that was ever in it.
        # Any surviving real file means this path belongs to something else.
        if any(app_skills_dir.iterdir()):
            logger.info(
                "Deregistered %d app skill link(s) for %s; keeping %s "
                "(contains files this app does not own)",
                len(removed_skills),
                app_name,
                app_skills_dir,
            )
            return 1 if removed_skills else 0
        app_skills_dir.rmdir()
        logger.info("Deregistered skills for app %s", app_name)
        sel().log_tool_invocation(
            session_key="",
            agent="kirocrew",
            source="app_bridge",
            tool_name="deregister_skills",
            tool_kind="permission_change",
            outcome="completed",
            resources=f"app={app_name} skills={removed_skills}",
        )
        return 1
    except OSError:
        sel().log_tool_invocation(
            session_key="",
            agent="kirocrew",
            source="app_bridge",
            tool_name="deregister_skills",
            tool_kind="permission_change",
            outcome="failed",
            resources=f"app={app_name}",
        )
        return 0
    finally:
        _write_app_skill_links()


# ---------------------------------------------------------------------------
# Skill reconcile (startup — ensures manifest-declared skills are linked)
# ---------------------------------------------------------------------------


def reconcile_app_skills(app_name: str) -> list[str]:
    """Reconcile skill symlinks for an enabled app at gateway startup.

    Ensures manifest-declared skills are registered (idempotent: existing
    correct symlinks are overwritten by _register_skills, missing ones are
    created).  Also removes stale symlinks for skills that were removed from
    the manifest since the last registration.

    Called from start_enabled_app_backends() so that an app upgraded in-place
    (new manifest declaring new skills) gets its symlinks without needing a
    disable/enable cycle.

    Returns list of currently-registered namespaced skill names.
    """
    info = get_app(app_name)
    if info and info.get("resources") == "app":
        # Self-managed apps own their registration lifecycle -- never touch
        # their symlinks here, even when the manifest declares no skills
        # (dynamically managed skills are not manifest-declared).
        return []

    manifest, app_root = _registration_source(app_name)
    if _registration_denied(
        app_name,
        action="skill_reconcile",
        app_root=app_root,
    ):
        # A policy tightened after a prior registration must revoke stale links,
        # not merely decline to create new ones.
        _deregister_skills(app_name)
        return []

    if not manifest or not manifest.skills:
        # No skills declared — remove any stale symlinks left from a prior version
        _deregister_skills(app_name)
        return []

    # _register_skills is already idempotent (overwrites existing symlinks)
    registered = _register_skills(app_name, manifest, app_root)

    # Clean stale links: skills present as symlinks but absent from the manifest
    skills_root = _skills_dir()
    app_skills_dir = skills_root / app_name
    if app_skills_dir.is_dir():
        manifest_skill_names = {Path(s).name for s in manifest.skills}
        for entry in list(app_skills_dir.iterdir()):
            # is_link_or_junction: a junction (non-admin Windows) is not a symlink.
            if platform_compat.is_link_or_junction(entry) and (
                entry.name not in manifest_skill_names
            ):
                # Stale link — skill was removed from manifest
                target = entry.resolve()
                platform_compat.unlink_link_or_junction(entry)
                # Also remove the flat link if it points to the same target
                flat_link = skills_root / entry.name
                if platform_compat.is_link_or_junction(flat_link):
                    try:
                        if flat_link.resolve() == target:
                            platform_compat.unlink_link_or_junction(flat_link)
                    except OSError:
                        pass
                logger.info(
                    "Reconcile: removed stale skill link %s/%s for app %s",
                    app_name,
                    entry.name,
                    app_name,
                )
            elif entry.name not in manifest_skill_names and _is_app_skill_copy(entry):
                shutil.rmtree(entry)
                logger.info("Reconcile: removed stale skill copy %s/%s", app_name, entry.name)
        _write_app_skill_links()

    return registered


def _write_app_skill_links() -> None:
    """Rewrite the skills root's ``.app-skill-links.json`` from the app-skill links on disk.

    Rebuilt whole after every link change, so a bad file heals on the next one; a
    failed write is logged. When the set of links differs from the file's (or cannot
    be read), every live skills loader of this root drops its cached catalog, so an
    app's skills appear and disappear with its install, enable, disable and
    uninstall instead of a catalog TTL later. An unchanged set (the boot reconcile
    re-linking what is already there) keeps the stored snapshot. Rules:
    app-kit-platform.md section 5.2.
    """
    skills_root = _skills_dir()
    path = skills_root / _APP_SKILL_LINKS
    changed = True
    with _APP_SKILL_LINKS_LOCK:
        try:
            owners: dict[str, str] = {}
            owner_of_target: dict[str, str] = {}
            flat_targets: dict[str, str] = {}
            for top in skills_root.iterdir():
                if platform_compat.is_link_or_junction(top):
                    flat_targets[top.name] = os.path.realpath(top)
                elif top.is_dir() and (app_dir(top.name) / INSTALLED_META_FILENAME).is_file():
                    # An installed app's namespace; a user's own folder of links is not one.
                    for link in top.iterdir():
                        if platform_compat.is_link_or_junction(link):
                            owners[f"{top.name}/{link.name}"] = top.name
                            owner_of_target[os.path.realpath(link)] = top.name
                        elif _is_app_skill_copy(link):
                            owners[f"{top.name}/{link.name}"] = top.name
            for name, target in flat_targets.items():
                if target in owner_of_target:
                    owners[name] = owner_of_target[target]
            body = {"format": 1, "links": {k: {"app": v} for k, v in sorted(owners.items())}}
            # Bytes, so the file and the comparison agree on every OS's newlines.
            data = (json.dumps(body, indent=2) + "\n").encode("utf-8")
            changed = not _holds_exactly(path, data)
            if changed:
                atomic_write(path, data)
        except OSError as exc:
            logger.warning("Could not write %s: %s", path, exc)
    if changed:
        skill_live_loaders.invalidate_loaders_of(skills_root)


def _holds_exactly(path: Path, data: bytes) -> bool:
    """Whether *path* is a regular file whose bytes are exactly *data*.

    The skills root is writable from inside the sandbox, so the name may hold
    anything. It is opened without following a link and without blocking, and read
    only once ``fstat`` says it is a regular file, so a FIFO, device or link there is
    simply "not the same" and gets atomically replaced, never waited on. At most one
    byte more than *data* is read. Absent or unreadable is also "not the same".
    """
    # Local import: a module-level name would be served by this module's facade.
    from kiro_crew.bounded_read import bounded_read

    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0)
    flags |= getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(path, flags)
    except OSError:
        return False
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return False
        with os.fdopen(fd, "rb", closefd=False) as handle:
            return bounded_read(handle, len(data) + 1) == data
    except OSError:
        return False
    finally:
        os.close(fd)
