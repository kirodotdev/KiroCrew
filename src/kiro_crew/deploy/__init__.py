"""KiroCrew core deploy module — AWS deploy engine, profiles, and route handlers.

Core owns the AWS deploy layer directly; the "Artifact Deploy" page lives
at ``/artifacts/deploy`` in the main dashboard.
"""

from __future__ import annotations

import logging
import os
import secrets
import shutil
from contextlib import ExitStack, suppress
from pathlib import Path

from kiro_crew import platform_compat
from kiro_crew.config.paths import config_dir
from kiro_crew.platform_compat import (
    ensure_owner_rwx_dirs,
    is_link_or_junction,
    rmtree_force,
    unlink_link_or_junction,
)

logger = logging.getLogger(__name__)

_SKILLS_DIR = Path(__file__).resolve().parent / "skills"


_MANAGED_MARKER = ".kirocrew-managed"


def _is_current_copy(copy: Path, source: Path) -> bool:
    """Whether the managed *copy* holds exactly what copying *source* again would.

    The same entries, modes and bytes, the marker aside. An edited, added, missing,
    linked or unreadable entry answers False, and so does a compile cache beside a
    script, so the copy is made again.
    """
    # Imported here for the reason _register_core_skills gives.
    from kiro_crew.skills_builtin_provenance import _tree_entries

    held = [entry for entry in _tree_entries(copy) if entry[0] != _MANAGED_MARKER]
    wanted = list(_tree_entries(source, assume_owner_rwx_dirs=True))
    if held != wanted or any(kind == "unreadable" for _rel, kind, _detail in wanted):
        return False
    try:
        return all(
            (copy / rel).read_bytes() == (source / rel).read_bytes()
            for rel, kind, _detail in wanted
            if kind == "file"
        )
    except OSError:
        return False


def _publish_copy(packaged: Path, copy: Path, *, keep_old: bool) -> None:
    """Replace the managed copy at *copy* with *packaged*, by folder renames.

    *keep_old* lets a refused refresh go on with the old copy, for a gateway start; a
    restore the user asked for raises instead.

    Windows only. It refuses to rename a folder while a file inside is held open, and a
    refused rename changes nothing. A stop at any point leaves the old copy, the new one
    or nothing at *copy*, never a partial folder.
    """
    # Lazy for the same import budget as ``read_uninstalled`` below.
    from kiro_crew.atomic_write import rename_with_retry

    # Siblings share the volume and permissions of *copy*, also when ``skills`` is a link.
    # Skill discovery skips dot folders. No packaged skill has a shorter name than these.
    while True:
        token = secrets.token_hex(2)
        new, old = copy.with_name(f".new-{token}"), copy.with_name(f".old-{token}")
        if not (os.path.lexists(new) or os.path.lexists(old)):
            break
    new.mkdir()  # refuses a taken name, so only our own folder is removed below
    published = False
    try:
        shutil.copytree(packaged, new, dirs_exist_ok=True)
        ensure_owner_rwx_dirs(new)
        # Last, so a folder with this name in its marker is complete: see _recover_copy.
        (new / _MANAGED_MARKER).write_bytes(copy.name.encode())
        try:
            rename_with_retry(copy, old)
            try:
                # Read where it moved to: another folder can take the name during the retry.
                # ``exists()`` can read a failed lookup as "not ours"; any other error raises,
                # a denied one as a plain OSError: it is no refused rename.
                try:
                    os.stat(old / _MANAGED_MARKER)
                    ours = True
                except FileNotFoundError:
                    ours = False
                except PermissionError as exc:
                    raise OSError(f"could not look up the marker of {copy}: {exc}") from exc
                if ours:
                    rename_with_retry(new, copy)
                    published = True
            finally:
                if not published:
                    try:
                        rename_with_retry(old, copy)
                    except OSError as exc:
                        raise OSError(f"could not move {old} back to {copy}: {exc}") from exc
        except PermissionError as exc:
            if not (keep_old and (copy / "SKILL.md").is_file()):
                raise
            logger.warning(
                "Did not refresh deploy skill %s; the installed copy at %s stays in use. "
                "Windows refused to move a folder: a program holds a file in it open, or "
                "this account may not change it. Each start tries again (%s)",
                copy.name,
                copy,
                exc,
            )
        else:
            if not ours and not keep_old:
                raise OSError(f"did not install {copy.name}: a user-placed folder is at {copy}")
            elif not ours:
                logger.warning("Skipping deploy skill %s: user-placed at %s", copy.name, copy)
            else:
                rmtree_force(old)  # logs what it cannot remove
    finally:
        # Nothing at *copy* means the old folder could not go back. Then both stay, for
        # _recover_copy at the next start.
        if not published and os.path.lexists(new) and os.path.lexists(copy):
            rmtree_force(new)


def _is_there(path: Path) -> bool:
    """Whether *path* exists. A denied lookup raises; ``Path.is_file`` hides it on Python 3.14."""
    try:
        os.stat(path)
    except FileNotFoundError:
        return False
    return True


def _recover_copy(copy: Path) -> bool:
    """Finish the swap that a kill or a refused rename left open in ``_publish_copy``.

    Best effort, for a Windows start with nothing at *copy*: without it the start installs
    straight to *copy*. The rename never overwrites there. False means a user's folder
    could not go back: an install would take its name for good, so this start skips it.
    """
    from kiro_crew.atomic_write import rename_with_retry

    users = None
    try:
        # Only a pair with one token is such a swap; a lone folder can be a user's backup.
        for old in list(copy.parent.glob(".old-" + "[0-9a-f]" * 4)):
            # Not a replace in the name: Windows also finds ``.OLD-``.
            new = old.with_name(".new-" + old.name[-4:])
            marker = new / _MANAGED_MARKER
            # Without a marker the folder that moved is a user's, so it goes back. Known
            # first: when a lookup below fails, a user's folder still keeps its name.
            users = old
            if _is_there(old / _MANAGED_MARKER):
                users = None
            # A removal that stopped part way can leave the marker without SKILL.md.
            if not (_is_there(marker) and _is_there(new / "SKILL.md")):
                continue
            if marker.read_bytes() == copy.name.encode():
                rename_with_retry(users or new, copy)
                break
    except OSError as exc:
        if users:
            logger.warning(
                "Did not install deploy skill %s: could not move the user-placed folder %s "
                "back to %s. Each start tries again (%s)",
                copy.name,
                users,
                copy,
                exc,
            )
            return False
        logger.info("Could not finish the refresh of deploy skill %s: %s", copy.name, exc)
    return True


def _refresh_opted_out_copy(packaged: Path, copy: Path, carried: bytes) -> None:
    """Write each packaged file over *copy*, with *carried* as its ``SKILL.md``.

    Nothing is removed or moved, so a stop at any point leaves every file there and the
    switch off. *copy* stays open from its marker check to the last write: POSIX writes
    into that folder even if its name moves, and Windows refuses to move it. A link at
    *copy* or at a folder in it is refused, never followed.
    """
    # Lazy for the same import budget as ``read_uninstalled`` below.
    from kiro_crew.atomic_write import atomic_write

    def _raise(exc: OSError) -> None:
        raise exc

    files = sorted(
        (Path(at, name) for at, _, names in os.walk(packaged, onerror=_raise) for name in names),
        key=lambda p: (p != packaged / "SKILL.md", p.relative_to(packaged).as_posix()),
    )
    root = copy.parent.resolve() / copy.name  # ``skills`` itself can be a link
    # shortcut: a file the package dropped stays until the switch is on again; removing
    # it here is worth it once a leftover can do harm.
    with platform_compat.pinned_directory(root) as pin:
        if _MANAGED_MARKER not in pin.names():
            raise OSError("it is no longer the managed copy")
        for src in files:
            *folders, name = src.relative_to(packaged).parts
            content = src.read_bytes() if folders or name != "SKILL.md" else carried
            with ExitStack() as held:
                folder = pin
                for part in folders:
                    at = folder.fileno() if platform_compat.IS_POSIX else None
                    with suppress(FileExistsError):
                        os.mkdir(part if at is not None else Path(folder.path, part), dir_fd=at)
                    folder = held.enter_context(folder.child(part))
                at = folder.fileno() if platform_compat.IS_POSIX else None
                mode = src.stat().st_mode & 0o7777
                atomic_write(Path(folder.path, name), content, mode=mode, parent_dir_fd=at)


def _register_core_skills(only: str | None = None, *, locked: bool = False) -> None:
    """Idempotently install deploy skills into <home>/skills/.

    ``only`` limits the pass to that one skill, so restoring one deleted skill
    does not replace every other managed copy under a live gateway.

    Always copies (never symlinks) so that _find_skills' realpath containment
    check sees the skill files as living inside the skill root. A symlink whose
    target is in site-packages resolves outside the root and gets pruned.

    Called at gateway startup, where a copy that is already current is left alone.
    Uses config_dir() so pods/tests isolate correctly.

    Safety: only removes/replaces directories that contain a `.kirocrew-managed`
    marker file (written by us on creation). User-placed directories with the
    same name are left untouched with a warning.

    A copy the user switched to a pointer (``inject_on_trigger: false``) keeps that switch,
    as in the builtin sync: the packaged ``SKILL.md`` never carries it.
    """
    target = config_dir() / "skills"
    target.mkdir(parents=True, exist_ok=True)
    if not locked:  # Hold the dashboard's switch from the read to the last write.
        from kiro_crew.skills_builtin_sync import inject_switch_lock

        with ExitStack() as held:
            try:
                held.enter_context(inject_switch_lock(target))
            except OSError as exc:
                if only is not None:
                    raise
                logger.warning(
                    "Did not refresh deploy skills in %s; each start tries again (%s)", target, exc
                )
                return
            return _register_core_skills(only, locked=True)
    # Imported here, not at the top: ``kiro_crew.deploy`` loads on mcp-core's tool-list
    # path, which test_mcp_listing_import_budget holds to a module ceiling.
    from kiro_crew.skills_builtin_sync import _carried_skill_md, _dest_opted_out_of_injection
    from kiro_crew.skills_uninstalled import read_uninstalled

    # Same contract as the builtin sync: a deploy skill the user deleted from
    # the dashboard is not reinstalled behind their back.
    uninstalled = read_uninstalled(target)

    for skill_dir in _SKILLS_DIR.iterdir():
        if not skill_dir.is_dir():
            continue
        if only is not None and skill_dir.name != only:
            continue
        if skill_dir.name in uninstalled:
            continue
        link = target / skill_dir.name
        # Not for a restore: its caller removes what a failed one leaves at an empty name.
        if platform_compat.IS_WINDOWS and only is None and not os.path.lexists(link):
            if not _recover_copy(link):
                continue

        # Migration: if an existing entry is a LINK (from older versions, or
        # an app whose skill shares this name -- apps/bridges_skills.py publishes
        # ``<home>/skills/<skill>`` through ``symlink_or_junction``, which is
        # a directory JUNCTION on unelevated Windows), detach it and replace
        # it with a fresh copy regardless of target match. Link-first, and
        # through the junction-aware pair: ``is_symlink()`` answers False for
        # a junction, so a live one reached the ``exists()`` branch below and
        # ``rmtree_force`` refused it (stdlib rmtree will not descend a
        # junction root), aborting gateway startup; a dangling one answers
        # False to ``exists()`` too, fell through every branch, and the
        # copytree crashed on the surviving entry with FileExistsError.
        # ``unlink_link_or_junction`` removes the LINK, never its target.
        if is_link_or_junction(link):
            unlink_link_or_junction(link)
        elif link.exists():
            # Real directory exists at that name — only remove if we created it
            if not (link / _MANAGED_MARKER).exists():
                logger.warning(
                    "Skipping deploy skill %s: user-placed directory at %s "
                    "(remove it manually to allow KiroCrew to manage this skill)",
                    skill_dir.name,
                    link,
                )
                continue
            if _is_current_copy(link, skill_dir):
                continue
            # Without a sure answer the copy stays: the packaged file would turn a switch
            # that is off back on for good.
            try:
                opted_out = _dest_opted_out_of_injection(link)
                if opted_out is None:
                    raise OSError("could not read its SKILL.md")
                if opted_out:
                    carried = _carried_skill_md(skill_dir)
                    if carried is None:
                        raise OSError("could not carry its Context-budget switch")
                    _refresh_opted_out_copy(skill_dir, link, carried)
                    continue
            except OSError as exc:
                if only is not None:
                    raise
                logger.warning(
                    "Did not refresh %s; it stays in use, each start tries again (%s)", link, exc
                )
                continue
            # On Windows a held file would stop the removal below part way, with
            # the marker already gone, so there renames replace the copy.
            if platform_compat.IS_WINDOWS:
                _publish_copy(skill_dir, link, keep_old=only is None)
                continue
            # A managed copy made from a read-only source carries read-only
            # FILES (copytree preserves file modes), which plain rmtree
            # refuses on Windows. rmtree_force clears the read-only bit and
            # retries; a tree that still survives is a genuinely failed
            # install and keeps the fail-loud contract below.
            if not rmtree_force(link):
                raise OSError(f"could not remove managed deploy-skill copy {link}")

        # Always copy (not symlink) so realpath stays within skill root.
        try:
            shutil.copytree(skill_dir, link)
            # copytree preserves source modes verbatim, so a read-only
            # install source (0o555 -- a Nix store path, a read-only mount)
            # yields a copy whose directories reject the marker write below.
            # Add owner rwx to the copy's directories first: marker creation
            # needs a writable and searchable parent.
            ensure_owner_rwx_dirs(link)
            # Write the managed marker so future refreshes know it's ours
            (link / _MANAGED_MARKER).write_text("")
            logger.debug("Copied deploy skill %s", skill_dir.name)
        except OSError:
            logger.error("Failed to install deploy skill %s", skill_dir.name)
            raise
