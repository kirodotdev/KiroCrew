"""Upkeep of a git clone the app owns: git's orphaned temporary pack files (seam level 22).

A fetch that is killed before its pack arrives whole (a timeout is such a kill) leaves
``.git/objects/pack/tmp_pack_*`` behind, and git never goes back for it, so a clone
fetched on a timer fills the disk. :func:`reap_stale_tmp_packs` is the gateway's own
reaper (``kiro_crew.git_tmp_packs``), called after such a fetch. It runs in the caller's
process and removes only files that process could remove itself.
"""

from __future__ import annotations

import os

from kiro_crew import git_tmp_packs

__all__ = ["reap_stale_tmp_packs"]


def reap_stale_tmp_packs(clone: str | os.PathLike[str]) -> list[str]:
    """Remove every stale ``tmp_pack_*`` in *clone*'s object store; return what went (level 22).

    ``kiro_crew.git_tmp_packs.reap_stale_tmp_packs``, looked up at call time, with the
    gateway's own age threshold: a pack still being received is touched continuously,
    so only a regular file older than the longest fetch the gateway allows is removed.
    The age is not offered as a parameter, since a shorter one could remove a pack a
    live fetch is still writing. Best effort: it never raises, and the answer is the
    absolute paths it removed.
    """
    return list(git_tmp_packs.reap_stale_tmp_packs(clone))
