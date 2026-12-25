from __future__ import annotations

import os
import stat
from pathlib import Path


def open_regular_record(path: Path, flags: int) -> int:
    named = os.lstat(path)
    reparse = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
    if stat.S_ISLNK(named.st_mode) or (getattr(named, "st_file_attributes", 0) & reparse):
        raise OSError(
            f"refusing to rewrite {path.name}: it is a link; replace it with a regular file"
        ) from None
    if not stat.S_ISREG(named.st_mode):  # a FIFO or device is never opened
        raise OSError(f"refusing to rewrite {path.name}: not a regular file") from None
    return os.open(path, flags)
