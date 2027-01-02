"""What the tests of the backend test jobs share: their shards, and how a process ends."""

from __future__ import annotations

import json
import re
from pathlib import Path

_COUNT = re.compile(r"\$\{\{ needs\.changes\.outputs\.(windows_)?shard_count \|\| (\d+) \}\}")


def full_run_shards(job: dict) -> list[int]:
    """Every shard number of *job*; its matrix and its count must name the same ones."""
    prefix, count = _COUNT.fullmatch(job["env"]["SHARD_COUNT"]).groups("")
    shards = list(range(1, int(count) + 1))
    assert job["strategy"]["matrix"]["group"] == (
        f"${{{{ fromJSON(needs.changes.outputs.{prefix}shard_groups || '{json.dumps(shards)}') }}}}"
    )
    return shards


def ended(pid: int) -> bool:
    """Whether a process is gone; one that nobody waited for stays in the table as a zombie."""
    try:
        stat = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
    except OSError:
        return True
    return stat.rpartition(")")[2].split()[0] == "Z"
