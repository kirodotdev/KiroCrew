"""Whether ``kirocrew update`` still owes a source checkout its dashboard build.

The dashboard is built into ``static/dist``, which git does not track, so moving the
checkout never moves it: after a plain ``git pull``, or an update whose build failed or
found no npm, the code is current and the dashboard is not. Both answers here come from
what is on disk and from the checkout's own git; nothing contacts a remote.
"""

from __future__ import annotations

from pathlib import Path

from kiro_crew.dashboard.stale_bundle_guard import read_dist_tree
from kiro_crew.frontend import edition_sources_missing
from kiro_crew.platform.update_governance import _git_probe


def dashboard_is_stale(proj: str, env: dict[str, str]) -> bool:
    """Whether *proj*'s built dashboard is known to come from another ``website/`` tree.

    A build that recorded no tree (never built, or built with uncommitted edits) cannot
    be judged and is not stale, nor is an edition's dashboard whose sources are absent,
    which no build here can replace. *env* is the update's own git environment.
    """
    if edition_sources_missing():
        return False
    built = read_dist_tree(Path(proj) / "src" / "kiro_crew" / "static" / "dist")
    if built is None:
        return False
    current = (_git_probe(proj, "rev-parse", "--verify", "HEAD:website", env=env) or "").strip()
    return bool(current) and built[0] != current


def has_tracked_changes(proj: str, env: dict[str, str]) -> bool:
    """Whether a tracked file differs from ``HEAD``; an unreadable answer counts as yes.

    The caller must have refused repo-named git drivers first, since comparing a file
    runs its clean filter.
    """
    # `--quiet` exits 1 on a difference, which the probe answers with None.
    clean = _git_probe(
        proj, "diff", "--no-ext-diff", "--no-textconv", "--quiet", "HEAD", "--", env=env
    )
    return clean is None


_UNTRACKED = ("ls-files", "-z", "--others", "--exclude-per-directory=.gitignore", "--", "website")

#: Read whatever git ignores: Vite copies ``public/`` into the dashboard, and reads these
#: env files. The two names left out are what macOS and Windows write by themselves.
_IGNORED_TOO = (
    "ls-files",
    "-z",
    "--others",
    "--exclude=.DS_Store",
    "--exclude=Thumbs.db",
    "--",
    "website/public",
    "website/.env",
    "website/.env.local",
)

#: What shows a person the files :func:`untracked_build_inputs` names.
UNTRACKED_INPUTS_COMMANDS = tuple(
    " ".join(("git", *(word for word in listing if word != "-z")))
    for listing in (_UNTRACKED, _IGNORED_TOO)
)


def untracked_build_inputs(proj: str, env: dict[str, str]) -> list[str] | None:
    """Files the dashboard build could use that git does not track; ``None`` if unreadable.

    The build runs in the checkout: Vite takes ``vite.config.js`` before the tracked
    ``vite.config.ts``. A file git ignores counts where the build publishes or reads it
    all the same (``_IGNORED_TOO``). Only the checkout's own ``.gitignore`` files count
    as ignoring, so a line in ``.git/info/exclude`` or in the user's ignore file hides
    nothing from this answer.
    """
    names: set[str] = set()
    for listing in (_UNTRACKED, _IGNORED_TOO):
        listed = _git_probe(proj, *listing, env=env)
        if listed is None:
            return None
        names.update(name for name in listed.split("\0") if name)
    return sorted(names)


__all__ = [
    "UNTRACKED_INPUTS_COMMANDS",
    "dashboard_is_stale",
    "has_tracked_changes",
    "untracked_build_inputs",
]
