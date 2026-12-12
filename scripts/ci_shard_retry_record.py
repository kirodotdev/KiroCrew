"""The shard retry's record: one JSON line per retried test.

`scripts/ci_shard_retry.py` writes it in a Linux or Windows backend shard and
prints it on a Windows shard's job summary page;
`scripts/ci_shard_retry_ledger.py` reads the copies the shards upload
(`linux-shard-retry-<group>`, `windows-shard-retry-<group>`) for the nightly
test-selection ledger. All three go through these functions, so a field the
writer changes is the field both readers see. Standard library only: the
ledger's runner has no pytest.

A row holds ``nodeid`` (the plain id), ``first_failure``, ``outcome``,
``shard`` and ``head_sha``. ``outcome`` is ``passed`` for a flaky pass and
``failed`` for a test that did not pass its retry; a line with no ``outcome``
is a flaky pass, as every line was before the field existed.
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from pathlib import Path
from typing import Any

# The file a shard writes, and the one member of the artifact it uploads.
NAME = "ci-shard-retry.jsonl"
PASSED_ON_RETRY = "passed"
FAILED_AGAIN = "failed"


def row(
    nodeid: str, first_failure: str, passed: bool, shard: str | None, head_sha: str | None
) -> dict[str, Any]:
    """One retried test's row."""
    return {
        "nodeid": nodeid,
        "first_failure": first_failure,
        "outcome": PASSED_ON_RETRY if passed else FAILED_AGAIN,
        "shard": shard or None,
        "head_sha": head_sha or None,
    }


def append(path: Path, rows: Iterable[dict[str, Any]]) -> None:
    """Add `rows` to the record at `path`, one sorted JSON object per line; raises `OSError`."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        for one in rows:
            handle.write(json.dumps(one, sort_keys=True) + "\n")


def parse(text: str) -> list[dict[str, Any]]:
    """The rows of a record's text; a malformed line or an unknown outcome gives no row.

    A line nested too deep to parse is malformed too: the ledger reads records a
    pull request's own run uploaded, so no line may end the read.
    """
    rows = []
    for line in text.splitlines():
        try:
            one = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if not isinstance(one, dict) or not isinstance(one.get("nodeid"), str):
            continue
        one.setdefault("outcome", PASSED_ON_RETRY)
        if one["outcome"] in (PASSED_ON_RETRY, FAILED_AGAIN):
            rows.append(one)
    return rows


def read(path: Path) -> list[dict[str, Any]]:
    """The record's rows; a missing file gives none."""
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return []
    return parse(text)
