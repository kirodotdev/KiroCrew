"""Shipped skills the user deleted: listing them and putting one back.

``delete_skill`` records a deleted shipped skill in the uninstalled record
(``skills_uninstalled``) and both startup installers skip recorded names. This module
lists the recorded names the package still ships and restores one: it clears the
record and reruns the installers a gateway start runs, so the restored copy is the
packaged one with fresh provenance.

Each function here whose first parameter is ``self`` is a ``SkillsLoader`` method: the
class binds it by name.

Instance fields read: ``_dir``.
"""

from __future__ import annotations

import logging
import os

from kiro_crew.config.loader import config_dir
from kiro_crew.platform_compat import ensure_owner_rwx_dirs, rmtree_force
from kiro_crew.skills_builtin_sync import _ensure_builtin_skills
from kiro_crew.skills_selection import _packaged_skill_names
from kiro_crew.skills_uninstalled import mark_uninstalled, read_uninstalled, unmark_uninstalled

#: The facade's logger, so a filter or a capture on ``kiro_crew.skills`` sees these records.
logger = logging.getLogger("kiro_crew.skills")


def uninstalled_builtins(self) -> list[str]:
    """Shipped skills the user deleted that this package still ships, sorted."""
    return sorted(read_uninstalled(self._dir) & _packaged_skill_names())


def restore_builtin(self, name: str) -> bool:
    """Reinstall a shipped skill the user deleted. Returns whether it was uninstalled.

    Clears the record, then runs the same syncs a gateway start runs, so the
    restored copy is the packaged one with fresh provenance.
    """
    if name not in _packaged_skill_names():
        return False
    if not unmark_uninstalled(self._dir, name):
        return False
    from kiro_crew.deploy import _SKILLS_DIR as deploy_skills_dir
    from kiro_crew.deploy import _register_core_skills

    dest = self._dir / name
    # Absent here means any tree at ``dest`` after a failure is this
    # restore's own partial copy, which a retry's mtime check would accept.
    created_here = not os.path.lexists(dest)
    try:
        # Only this skill: a full pass would also set aside any other edited
        # skill with an update due, and restore has no notice to tell the user.
        _ensure_builtin_skills(self._dir, only=name)
        # The deploy installer always targets the home's skills dir, so run it
        # only when that is this loader's dir; otherwise it would install into
        # a tree this loader does not own.
        if (deploy_skills_dir / name).is_dir() and self._dir.resolve() == (
            config_dir() / "skills"
        ).resolve():
            _register_core_skills(only=name)
        # The builtin sync logs a failed copy and goes on to the next skill,
        # so a sync that returns is no proof the skill came back.
        if not (dest / "SKILL.md").is_file():
            raise OSError(f"Restoring {name!r} installed no SKILL.md")
    except Exception:
        # Drop a partial copy this restore made, then keep the skill listed
        # as uninstalled so a retry reinstalls a clean packaged copy from
        # the same row instead of keeping a truncated one. copytree carries a
        # read-only package's 0555 directory modes onto the partial copy, where
        # rmtree(ignore_errors=True) silently leaves files behind; restore owner
        # rwx first and say so when the tree stays.
        if created_here and dest.is_dir() and not dest.is_symlink():
            ensure_owner_rwx_dirs(dest)
            if not rmtree_force(dest):
                logger.warning("Could not remove the partial restore of %s at %s", name, dest)
        mark_uninstalled(self._dir, name)
        raise
    finally:
        self._invalidate_iter_cache()
    logger.info("Restored shipped skill: %s", name)
    return True
