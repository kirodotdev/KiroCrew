"""The read gate's refused paths as they are spelled on disk, for a reader that compares inodes.

One more owner of ``kiro_crew.security``, imported only when a dashboard read meets a file
with more than one name, so the helper servers that load the security package at start do
not carry it. Every source is read from :mod:`kiro_crew.security.paths` at call time, so a
patch through that facade reaches this module too.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import NamedTuple

from kiro_crew.security import paths as _paths


class ReadGateDiskTargets(NamedTuple):
    """The read gate's targets in on-disk case, for a reader that compares inodes."""

    #: Refused as themselves and with everything beneath them.
    targets: tuple[str, ...]
    #: Directories whose direct ``.tmp`` / ``.lock`` children are refused.
    artifact_parents: tuple[str, ...]


def read_gate_disk_targets() -> ReadGateDiskTargets:
    """Every path :func:`is_sensitive_path` refuses, spelled as it is on disk.

    The gate compares casefolded spellings, so it cannot be stat'ed; a reader that must
    recognise a refused file under another name (a hard link) needs the real paths. Built
    from the gate's own sources, none restated: :data:`_SENSITIVE_HOME_DIRS` and the
    installed apps' credential-mask rows anchored as :func:`sandbox_credential_targets`
    anchors them, plus the anchors that function leaves out or filters (each WSL Windows
    profile for the static rows, ``KIROCREW_OS_HOME``, and each profile-folder row on any
    drive, as :func:`_home_dir_targets_uncached` adds them), the machine token file, the
    scratch override's index files, and the keystone artifact parents under the same roots. Blocking (resolves
    the roots, lists the apps and the WSL profiles); call it off the loop. Raises
    :class:`PathResolutionStalled` or :class:`OSError` when a source cannot be read, so a
    caller can refuse rather than judge a partial set.
    """
    rows, app_parents = _paths._app_credential_mask_rows(inline=True)
    leaves = [*_paths._SENSITIVE_HOME_DIRS, *rows]
    parents = [*_paths._KEYSTONE_ARTIFACT_PARENTS, *app_parents]
    resolved = _paths._resolve_root_anchors(str(Path.home()))
    # Each WSL Windows profile, as written and as its listing resolved it, on this drive
    # and on every other drive that answered. The gate anchors only the static rows there.
    # A users folder whose listing has not answered names no profile to anchor on, so the
    # set would be partial: refuse.
    profiles, drives, fenced = resolved.wsl_profiles
    if fenced:
        raise OSError(f"the Windows profiles under {fenced[0]} could not be listed")
    _refuse_unlisted_fixed_users_folder()
    wsl_roots = [root for p, real in profiles for root in (p, real)]
    wsl_roots += [root for p, real, _reals in drives for root in (p, real)]
    # The gate anchors a profile-folder row under its folder as configured and as found,
    # whatever drive it is on; the sandbox anchoring below leaves off-drive ones out.
    profile_roots = {env: (root, found) for env, root, found in resolved.profile_roots}
    profile_rows = [
        (leaf, envs, under)
        for leaf, envs, under in _paths._OVERRIDE_ANCHORED_LEAVES
        if leaf in _paths._PROFILE_FOLDER_LEAVES
    ]

    def anchored(entries: list[str], static: list[str]) -> set[str]:
        found = set(_paths._anchored_home_targets((), entries))
        found.update(os.path.join(r, *_paths._leaf_segments(d)) for r in wsl_roots for d in static)
        if resolved.os_home:
            found.update(os.path.join(resolved.os_home, *_paths._leaf_segments(d)) for d in entries)
        for leaf, envs, under in profile_rows:
            if leaf in entries:
                for env in envs:
                    for root in profile_roots.get(env, ()):
                        if root:
                            found.add(os.path.join(root, *_paths._leaf_segments(under)))
        return found

    targets = anchored(leaves, list(_paths._SENSITIVE_HOME_DIRS))
    artifact_parents = anchored(parents, list(_paths._KEYSTONE_ARTIFACT_PARENTS))
    targets.update(_machine_token_targets_on_disk())
    # The scratch root an override moves: its tree index and owners files are refused,
    # and so are its ``.tmp`` children, listed here because the gate refuses no ``.lock``
    # there (an artifact parent would compare both).
    from kiro_crew.config.paths import scratch_root_override_path_hint

    scratch = scratch_root_override_path_hint()
    if scratch is not None:
        from kiro_crew.agent_scratch_trees import OWNERS_FILENAME, TREE_INDEX_FILENAME

        root = os.path.expanduser(str(scratch))
        targets.update(os.path.join(root, name) for name in (TREE_INDEX_FILENAME, OWNERS_FILENAME))
        try:
            names = os.listdir(root)
        except (FileNotFoundError, NotADirectoryError):
            names = []
        for name in names:
            child = os.path.join(root, name)
            # Only the child itself is refused, so a ``.tmp`` folder is not walked.
            if name.casefold().endswith(".tmp") and _is_file_or_gone(child):
                targets.add(child)
    return ReadGateDiskTargets(tuple(sorted(targets)), tuple(sorted(artifact_parents)))


def _refuse_unlisted_fixed_users_folder() -> None:
    """Raise when the fixed WSL users folder is there but cannot be listed.

    The profile listing answers such a folder with no profiles and does not fence it, so
    the targets under its profiles would be missing without a refusal. Off WSL, or with
    no such folder, nothing is checked.
    """
    from kiro_crew.sandbox_probe import is_wsl  # call time: patched by tests

    if not is_wsl():
        return
    from kiro_crew.security import paths_wsl_profiles

    users = paths_wsl_profiles._WSL_WINDOWS_USERS
    try:
        os.listdir(users)
    except (FileNotFoundError, NotADirectoryError):
        return
    except OSError as exc:
        raise OSError(f"the Windows profiles under {users} could not be listed") from exc


def _is_file_or_gone(path: str) -> bool:
    """Whether *path* is not a folder: a file, a link to one, or gone. Other errors raise."""
    import stat as _stat

    try:
        return not _stat.S_ISDIR(os.stat(path).st_mode)
    except (FileNotFoundError, NotADirectoryError):
        return True


def _machine_token_targets_on_disk() -> tuple[str, ...]:
    """The machine token file as configured, which a stat resolves as its reader does."""
    from kiro_crew.agent_sdk.kas_machine import fenced_token_path  # call time

    path = fenced_token_path()
    if not path or not os.path.isabs(path):
        return ()
    return (path,)
