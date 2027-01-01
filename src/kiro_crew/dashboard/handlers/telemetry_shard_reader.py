"""Read local metric shard files into export cycles for ``telemetry``.

Moved out of ``telemetry.py`` to keep that file under its line cap; ``telemetry``
imports ``_iter_export_cycles`` back, and reads it through that name, so a test
that patches ``telemetry._iter_export_cycles`` still takes effect.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Iterator

from kiro_crew.jsonl_util import bounded_records
from kiro_crew.metrics import gzip_records


def _iter_export_cycles(
    shard_paths: list[Path], failed: list[Path] | None = None
) -> Iterator[tuple[dict[str, Any], str, str]]:
    """Yield ``(export cycle, shard day, shard pid)`` per parseable shard line.

    One JSONL line is one ``MetricsData.to_json()`` export cycle. Corruption is
    skipped at the narrowest scope that can still be salvaged: one unparseable
    line, or one shard that is unreadable / not valid UTF-8. Cycles already
    yielded from a shard that then fails mid-read are kept — a torn tail must not
    discard the cycles ahead of it. A shard that fails is added to *failed*.

    Canonical shard names are ``metrics-YYYY-MM-DD-<pid>[-rotated…].jsonl.gz``, one
    gzip member per line (``.jsonl`` plain lines from older builds); the PID scopes
    scalar samples to their owning process. A stem without one aggregates under ``""``.
    """
    for p in shard_paths:
        stem_parts = p.name.removesuffix(".gz").removesuffix(".jsonl").split("-")
        shard_day = "-".join(stem_parts[1:4])
        shard_pid = stem_parts[4] if len(stem_parts) > 4 and stem_parts[4].isdigit() else ""
        try:
            with p.open("rb") as fh:
                read = gzip_records.gzip_member_records if p.suffix == ".gz" else bounded_records
                for line in read(fh, p, label="telemetry"):
                    try:
                        obj = json.loads(line)
                    except (ValueError, RecursionError):  # past the nesting limit
                        continue
                    if not isinstance(obj, dict):
                        # ``NaN``, ``[1, 2]`` or a bare number parses but is no
                        # export cycle: skipped like an unparseable line.
                        continue
                    yield obj, shard_day, shard_pid
        except (OSError, UnicodeDecodeError):
            if failed is not None:
                failed.append(p)
