"""The skill folders a KAS engine has read, so a replaced one sends the next chat to a new engine.

A KAS engine scans the skill folders once for all its sessions and keeps the result current
with a file watcher. The watcher follows the folder it was given, not its path. A skill folder
that is deleted and made again (an unpacked archive, a sync tool, ``rm -rf`` and a copy) is
another folder, so the engine keeps the old list for every later chat it takes. A chat with a
process of its own reads the folder as it starts, and a shared engine has to give the same.

So the lease table remembers which folder stood at each path when a chat was placed
(:class:`SkillFolders`), and a placement that finds another one there, or none, closes that
engine to joins. The chats on it keep running, as they do beside a process each. A folder that did not
exist when the engine started and is made later is seen by the engine, so that is no change
here. Fabric-only: main's path never imports this module.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from kiro_crew.config.paths import kiro_home
from kiro_crew.platform_compat_files import birth_time

#: Which folder stands at a path: device, file number and creation time. The time is part of
#: it because ext4 gives a folder made right after a delete the number of the deleted one.
FolderId = tuple[int, int, float | None]


def read_skill_folders(work_dir: str | Path) -> dict[str, FolderId | None]:
    """The folder at each path KAS reads skills from for a chat in *work_dir*; None for no
    folder. Reads the disk, so call it off the event loop."""
    roots = (
        kiro_home() / "skills",
        Path.home() / ".agents" / "skills",
        Path(work_dir) / ".kiro" / "skills",
        Path(work_dir) / ".agents" / "skills",
    )
    return {str(root): object_at(root) for root in roots}


def object_at(root: str | Path) -> FolderId | None:
    """Which folder or file *root* reaches now, or ``None`` for none. Blocking."""
    try:
        real = os.path.realpath(root)
        info = os.stat(real)
    except (OSError, ValueError):
        return None
    return info.st_dev, info.st_ino, birth_time(info, path=real)


@dataclass
class SkillFolders:
    """The folders one engine has read, by path."""

    read: dict[str, FolderId] = field(default_factory=dict)

    def note(self, now: dict[str, FolderId | None]) -> None:
        """A chat that sees *now* was placed here. The first folder at a path stays: that is
        the one the engine watches."""
        for path, folder in now.items():
            if folder is not None:
                self.read.setdefault(path, folder)

    def replaced(self, now: dict[str, FolderId | None]) -> bool:
        """Whether a folder read here is gone from one of *now*'s paths, or another one is there.

        A gone folder counts: the chat placed while it is away stays on its engine, and an
        engine whose watched folder went does not see the one put back."""
        return any(self.read.get(path, folder) != folder for path, folder in now.items())
