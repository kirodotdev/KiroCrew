"""The ownerless folders of the scratch root that the sweep keeps for good.

``agent_scratch.sweep_dead_scratch`` moves an ownerless folder of the default scratch
root into its quarantine only when the folder has a name ``allocate_scratch`` gives.
Any other name can be someone's own folder or clone, so the sweep never touches it,
and nothing else names it either. This section counts those folders, with their size
and the oldest last write, and deletes nothing.
"""

from __future__ import annotations

import os
import stat
import time
from pathlib import Path

from kiro_crew import cli_doctor


def _kept_unowned(root: Path) -> list[Path]:
    """The folders directly under *root* the sweep keeps for good: no owner record and
    not an allocator's name. None under a ``KIROCREW_SCRATCH_ROOT`` override, whose
    ownerless folders the sweep leaves alone whatever their names."""
    scratch = cli_doctor.agent_scratch
    if root != scratch.config_dir() / scratch._SUBDIR:
        return []
    try:
        with os.scandir(root) as entries:
            names = sorted(entry.name for entry in entries)
    except OSError:
        return []
    return [
        root / name
        for name in names
        if name not in (scratch.QUARANTINE_DIRNAME, scratch.RESCUE_TMP_DIRNAME)
        and not scratch._ALLOCATED_NAME.fullmatch(name)
        and scratch._is_plain_dir(root / name)
        and not os.path.lexists(root / name / scratch.OWNER_FILENAME)
    ]


def _size_and_last_write(folder: Path) -> tuple[int, float]:
    """The bytes of the regular files in *folder*'s tree and its newest mtime, read with
    ``lstat`` so no link or junction is followed. An entry that cannot be read (removed
    mid-walk, no permission) is left out."""
    compat = cli_doctor.platform_compat
    total = 0
    newest = 0.0
    stack = [folder]
    while stack:
        path = stack.pop()
        try:
            info = os.lstat(path)
        except OSError:
            continue
        newest = max(newest, info.st_mtime)
        if stat.S_ISREG(info.st_mode):
            total += info.st_size
        elif stat.S_ISDIR(info.st_mode) and not compat.lstat_is_name_surrogate(info):
            try:
                with os.scandir(path) as entries:
                    stack.extend(Path(entry.path) for entry in entries)
            except OSError:
                continue
    return total, newest


def _doctor_unowned_scratch() -> None:
    """Report the scratch root's ownerless folders that the sweep never removes.

    Advisory and read-only, and silent when there are none. Walked whole, as the
    sweep walks each of them for its idle reading on every pass.
    """
    root = cli_doctor.agent_scratch.scratch_root()
    # A folder removed since the listing reads nothing and is not counted.
    measured = [m for folder in _kept_unowned(root) if (m := _size_and_last_write(folder))[1]]
    if not measured:
        return
    total = sum(size for size, _ in measured)
    idle_days = max(0.0, time.time() - min(last for _, last in measured)) / 86400
    if total >= 1073741824:
        size_label = f"{total / 1073741824:.2f} GiB"
    else:
        size_label = f"{total / 1048576:.1f} MiB"
    print("\nUnowned scratch folders")
    print(f"  folders:     ⚠️  {len(measured)} with no owner record in {root}")
    print(f"  size:        {size_label}")
    print(f"  last write:  {idle_days:.1f} days ago, the oldest of them")
    print("               The scratch sweep keeps a folder with no owner record unless")
    print("               Kiro Crew's allocator named it: it may be your own folder or")
    print("               clone. Delete the ones you no longer need.")
