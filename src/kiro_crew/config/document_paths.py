"""Canonical config paths for a supplied (stable) Crew data home that has a memory generation.

Only the base document participates in memory-generation publication. Never
infer a vault, runtime, overlay or other host-local path from its parent.

Callers use the functions of the same names in :mod:`kiro_crew.config.paths`, which
answer a home with no ``memory-generation`` directory themselves and import this
module only for a home that has one.
"""

from __future__ import annotations

import stat
from pathlib import Path


def base_config_path(home: Path) -> Path:
    from kiro_crew.memory_generation import memory_home

    root = memory_home(home)
    path = root / "config.json"
    if root != home:
        # A published generation is complete. An empty namespace stand-in, a
        # missing base or an alias is not an installation with default policy.
        try:
            info = path.lstat()
        except OSError as exc:
            raise RuntimeError("The restored base configuration is unavailable.") from exc
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_nlink != 1
            or bool(getattr(info, "st_reparse_tag", 0))
        ):
            raise RuntimeError("The restored base configuration is not a private regular file.")
    return path


def is_retired_base(path: Path) -> bool:
    from kiro_crew.config.paths import peek_data_home
    from kiro_crew.memory_generation import memory_home

    home = peek_data_home()
    if memory_home(home) == home:
        return False
    shadow = home / "config.json"
    return path == shadow or path.resolve() == shadow.resolve()
