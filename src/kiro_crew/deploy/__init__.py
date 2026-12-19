"""KiroCrew core deploy module — AWS deploy engine, profiles, and route handlers.

Core owns the AWS deploy layer directly; the "Artifact Deploy" page lives
at ``/artifacts/deploy`` in the main dashboard.
"""

from __future__ import annotations

import logging
import shutil
from pathlib import Path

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


def _register_core_skills(only: str | None = None) -> None:
    """Idempotently install deploy skills into <home>/skills/.

    ``only`` limits the pass to that one skill, so restoring one deleted skill
    does not replace every other managed copy under a live gateway.

    Always copies (never symlinks) so that _find_skills' realpath containment
    check sees the skill files as living inside the skill root. A symlink whose
    target is in site-packages resolves outside the root and gets pruned.

    Called at gateway startup. Uses config_dir() so pods/tests isolate correctly.

    Safety: only removes/replaces directories that contain a `.kirocrew-managed`
    marker file (written by us on creation). User-placed directories with the
    same name are left untouched with a warning.

    The Context-budget switch (``inject_on_trigger: false`` in the installed
    ``SKILL.md``) is carried onto the fresh copy, as the builtin sync does, so
    a restart does not turn full-body injection back on behind the user's back.
    """
    target = config_dir() / "skills"
    target.mkdir(parents=True, exist_ok=True)
    # Imported here, not at the top: ``kiro_crew.deploy`` loads on mcp-core's tool-list
    # path, which test_mcp_listing_import_budget holds to a module ceiling.
    from kiro_crew import skills_builtin_sync as _builtin_sync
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
        carry_opt_out = False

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
            # The switch lives only in this copy's SKILL.md (a packaged one
            # never carries it), so read it before the copy is removed, through
            # the reader the builtin sync uses.
            carry_opt_out = _builtin_sync._dest_opted_out_of_injection(link)
            # A managed copy made from a read-only source carries read-only
            # FILES (copytree preserves file modes), which plain rmtree
            # refuses on Windows -- and this runs at startup, so that refusal
            # aborts the gateway. rmtree_force clears the read-only bit and
            # retries; a tree that still survives is a genuinely failed
            # install and keeps the fail-loud contract below.
            if not rmtree_force(link):
                raise OSError(f"could not remove managed deploy-skill copy {link}")

        # The packaged SKILL.md with the user's opt-out line applied, published
        # by the copy itself, or None to copy the packaged file verbatim.
        carried = _builtin_sync._carried_skill_md(skill_dir) if carry_opt_out else None

        # Always copy (not symlink) so realpath stays within skill root.
        try:
            if carried is None:
                shutil.copytree(skill_dir, link)
            else:
                shutil.copytree(
                    skill_dir,
                    link,
                    copy_function=_builtin_sync._copy_with_carried_skill_md(link, carried),
                )
            # copytree preserves source modes verbatim, so a read-only
            # install source (0o555 -- a Nix store path, a read-only mount)
            # yields a copy whose directories reject the marker write below,
            # which the OSError re-raise turns into a gateway abort. Add
            # owner rwx to the copy's directories first: marker creation
            # needs a writable and searchable parent.
            ensure_owner_rwx_dirs(link)
            # Write the managed marker so future refreshes know it's ours
            (link / _MANAGED_MARKER).write_text("")
            logger.debug("Copied deploy skill %s", skill_dir.name)
        except OSError:
            logger.error("Failed to install deploy skill %s", skill_dir.name)
            raise
