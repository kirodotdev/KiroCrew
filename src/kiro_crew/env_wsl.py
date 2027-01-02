"""The Windows drive folders WSL appends to a Linux ``PATH``, and their removal.

WSL's ``appendWindowsPath`` puts the Windows ``PATH`` after the distro's, as
``/mnt/<drive>/...`` folders on a drvfs mount. drvfs marks every extensionless
file executable, so a Windows ``npx`` or ``npm`` wrapper passes ``shutil.which``
and wins wherever no Linux copy comes first. On a WSL host
:func:`kiro_crew.env.find_node_tool` drops them from the inherited ``PATH`` it
searches by default, so ``npx``, ``npm`` and ``node`` resolve to a Linux program
or to nothing. App builds and app backend installs drop them too
(:mod:`kiro_crew.apps.registry`, :mod:`kiro_crew.apps.backend`). An explicit
``base_path`` and every other PATH the gateway builds keep them.
"""

from __future__ import annotations

import os
import re
from collections.abc import Iterable
from pathlib import Path

# shortcut: matches WSL's default automount root ``/mnt``; a distro whose
# ``/etc/wsl.conf`` sets another ``[automount] root`` keeps its drive entries.
_DRIVE_FOLDER = re.compile(r"/mnt/[A-Za-z](?:/|$)")


def without_windows_drives(entries: Iterable[str]) -> list[str]:
    """*entries* minus every ``/mnt/<drive>`` folder when this host is WSL.

    Off WSL the entries come back unchanged, in order, empty ones included.
    """
    # On use: sandbox_probe's import chain reaches modules that import env.
    from kiro_crew import sandbox_probe

    kept = list(entries)
    if not sandbox_probe.is_wsl():
        return kept
    return [e for e in kept if not _DRIVE_FOLDER.match(e)]


def path_without_windows_drives(path: str | None = None) -> str:
    """*path* (default: the inherited ``PATH``) minus its ``/mnt/<drive>`` folders on WSL."""
    if path is None:
        path = os.environ.get("PATH", os.defpath)  # as shutil.which does when PATH is unset
    return os.pathsep.join(without_windows_drives(path.split(os.pathsep)))


def on_drvfs_parent(path: Path | str) -> bool:
    """Whether the rename's parent lies on a Windows filesystem mounted by WSL."""
    from kiro_crew import sandbox_probe

    if not sandbox_probe.is_wsl():
        return False
    try:
        # stat follows parent links, including relative paths, but not the rename leaf.
        device = Path(path).parent.stat().st_dev
        number = f"{os.major(device)}:{os.minor(device)}".encode()
        rows = Path("/proc/self/mountinfo").read_bytes().splitlines()
    except OSError:
        return False
    for row in rows:
        fields, _, filesystem = row.partition(b" - ")
        if fields.split()[2:3] != [number]:
            continue
        tail = filesystem.split()
        if len(tail) >= 3 and (
            tail[0] == b"drvfs"
            or (
                tail[0] == b"9p"
                and any(
                    option.split(b";", 1)[0] == b"aname=drvfs" for option in tail[2].split(b",")
                )
            )
        ):
            return True
    return False
