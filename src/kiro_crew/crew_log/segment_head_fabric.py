"""The top of a segment, read in blocks of its own size. Loads only on.

The framer (:mod:`kiro_crew.jsonl_util`) reads a file in blocks of a mebibyte, which suits
a walk and not a look at line 1. It asks a handle that offers only lines for one line at a
time, with the same framing and the same bytes.
"""

from __future__ import annotations

from io import BufferedReader
from types import SimpleNamespace
from typing import Any

#: One block: a header and most first entries fit it. A longer line takes the blocks it
#: needs, and the framer's cap (``MAX_ENTRY_BYTES``) ends it.
HEAD_BYTES = 4096


def head_lines(source: BufferedReader) -> Any:
    """*source*, just opened, as a handle that offers only its lines."""
    return SimpleNamespace(readline=BufferedReader(source.raw, HEAD_BYTES).readline)
