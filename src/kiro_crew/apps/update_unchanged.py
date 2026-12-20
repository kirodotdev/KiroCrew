"""Whether an app update changed any installed file, and what to say when it did not.

An update copies the app's recorded source again, whatever that source holds. When it has
not moved, "updated v1.0.0 -> v1.0.0" reads as if newer files had arrived. An app installed
from a git URL meets this most: its source is a clone kept on this machine, and an update
copies that clone without pulling it.
"""

from __future__ import annotations

import os
import stat
from pathlib import Path

from kiro_crew.apps.bridges import _CRON_MANIFEST_NAME
from kiro_crew.apps.git_install import checkout_holding, newer_commits_command, on_a_branch
from kiro_crew.apps.manager import _COPY_IGNORE, _DEPS_STAGING_SWEEP_RE
from kiro_crew.jsonl_util import open_regular_nofollow
from kiro_crew.platform_compat import is_link_or_junction

_CHUNK = 1 << 20

#: Root entries the gateway keeps or writes in an installed app, which its source does not hold.
_GATEWAY_ROOT_ENTRIES = frozenset({"data", ".app_secret", _CRON_MANIFEST_NAME})


def _never_copied(name: str) -> bool:
    """Whether the copy leaves out every entry called *name*, so an installed one is not the app's."""
    return name in _COPY_IGNORE or _DEPS_STAGING_SWEEP_RE.fullmatch(name) is not None


def _same_content(installed: Path, staged: Path, size: int) -> bool:
    with (
        open_regular_nofollow(installed, max_bytes=size) as old,
        open_regular_nofollow(staged, max_bytes=size) as new,
    ):
        while chunk := old.read(_CHUNK):
            if chunk != new.read(len(chunk)):
                return False
        return not new.read(1)


def same_app_files(installed: Path, staged: Path) -> bool:
    """Whether the *staged* copy holds exactly the app files that are *installed* already.

    Names, kinds, permission bits, link targets and contents are compared; no link is
    followed. An entry only the installed app has does not count when no copy could have put
    it there: one the copy always leaves out, or one the gateway writes at the root. Any
    other extra entry counts, since the update removes it. A tree that cannot be read counts
    as changed: the answer only words a message. Blocking.
    """
    pending = [(installed, staged, _GATEWAY_ROOT_ENTRIES)]
    try:
        while pending:
            old_dir, new_dir, kept = pending.pop()
            shipped = set(os.listdir(new_dir))
            present = {
                name
                for name in os.listdir(old_dir)
                if name in shipped or not (name in kept or _never_copied(name))
            }
            if present != shipped:
                return False
            for name in shipped:
                old, new = old_dir / name, new_dir / name
                old_stat, new_stat = os.lstat(old), os.lstat(new)
                if old_stat.st_mode != new_stat.st_mode:
                    return False
                if stat.S_ISLNK(old_stat.st_mode):
                    if os.readlink(old) != os.readlink(new):
                        return False
                elif stat.S_ISDIR(old_stat.st_mode) and not is_link_or_junction(old):
                    pending.append((old, new, frozenset()))
                elif not stat.S_ISREG(old_stat.st_mode) or old_stat.st_size != new_stat.st_size:
                    return False
                elif not _same_content(old, new, old_stat.st_size):
                    return False
    except OSError:
        return False
    return True


def unchanged_message(name: str, version: str, source: Path) -> str:
    """The result line for an update of *name* from *source* that changed no file."""
    line = f"{name} v{version}: nothing changed, the installed files already match its source"
    checkout = checkout_holding(source)
    branch = on_a_branch(checkout) if checkout is not None else None
    if checkout is None or branch is None:
        return line
    return (
        f"{line}. Its source is a git clone, which an update copies but does not pull. For "
        f"newer files, run {newer_commits_command(checkout, branch=branch)}, then update it again"
    )
