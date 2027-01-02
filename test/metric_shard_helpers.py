"""Read the shards the local metric exporter wrote, for tests.

The exporter writes ``metrics-YYYY-MM-DD-<pid>.jsonl.gz``, one gzip member per
line. These read them with the stdlib alone, so a test of the writer does not
lean on the dashboard's own reader.
"""

from __future__ import annotations

import gzip
from pathlib import Path


def shard_paths(directory: Path) -> list[Path]:
    """The exporter's shards under *directory*, sorted by name."""
    return sorted(Path(directory).glob("metrics-*.jsonl.gz"))


def shard_lines(shard: Path) -> list[str]:
    """One shard's lines: every member decompressed, then split."""
    return gzip.decompress(shard.read_bytes()).decode("utf-8").splitlines()


def all_lines(directory: Path) -> list[str]:
    """Every line of every shard under *directory*, shard by shard."""
    return [line for shard in shard_paths(directory) for line in shard_lines(shard)]
