"""A work-ledger purge that fails part-way must leave a store the next sweep lists.

``purge_conductor`` keeps the header and breadcrumb when any content survives, so the
store stays nameable. The item records must survive with it: a header whose
``items/<id>.json`` records are all gone while an event log is left behind is the
shape the census reads as a conductor that never created an item, which the sweep
keeps at any age and never lists again. The operator would see one "could not
delete" error, re-run the command, and be told there is nothing to clean, while the
store stays on disk for good and the board reads as a live, empty conductor.

One ``Path.unlink`` refusal stands in for a Windows sharing violation or a POSIX
permission error on a single file, so the test runs the same on every platform.
"""

from __future__ import annotations

import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path

import pytest
import work_ledger_helpers

from kiro_crew import ledger_sweep as sweep
from kiro_crew import work_ledger as wl

# The shared fixture, bound here by name so pytest registers it for this module.
_isolated_home = work_ledger_helpers._isolated_home

CONDUCTOR = "chat-9-conductor"
AGE_DAYS = 90.0


def _aged() -> float:
    return time.time() - AGE_DAYS * 86400.0


def _backdate(path: Path) -> None:
    stamp = _aged()
    os.utime(path, (stamp, stamp))


def _finished_board(items: int) -> tuple[Path, list[str]]:
    """A conductor whose *items* items are all accepted and idle for ``AGE_DAYS``."""
    wl.ensure_conductor(CONDUCTOR, goal="drive the fleet")
    ids = []
    for n in range(items):
        result = wl.apply_conductor_action(
            CONDUCTOR, "create", title=f"task {n}", acceptance={"kind": "human_approval"}
        )
        item_id = str(result["item"].item_id)
        wl.apply_conductor_action(CONDUCTOR, "verdict", item_id=item_id, verdict="pass")
        wl.apply_conductor_action(CONDUCTOR, "close", item_id=item_id, state="accepted")
        path = wl.item_path(CONDUCTOR, item_id)
        record = json.loads(path.read_text(encoding="utf-8"))
        record["closed_at"] = datetime.fromtimestamp(_aged(), tz=timezone.utc).isoformat(
            timespec="seconds"
        )
        path.write_text(json.dumps(record), encoding="utf-8")
        ids.append(item_id)
    directory = wl.conductor_dir(CONDUCTOR)
    _backdate(directory / "conductor.json")
    for entry in (directory / "items").iterdir():
        if not entry.name.endswith(".lock"):
            _backdate(entry)
    return directory, ids


@pytest.mark.parametrize("items", [1, 3])
@pytest.mark.parametrize("refused", ["event-log", "store-marker"])
def test_a_failed_purge_that_leaves_other_content_is_listed_again(monkeypatch, items, refused):
    directory, ids = _finished_board(items)
    if refused == "event-log":
        held = directory / "items" / f"{ids[-1]}.jsonl"
    else:
        held = directory / "stray.marker"
        held.write_text("x", encoding="utf-8")
        _backdate(held)
    assert held.exists()
    report = sweep.scan()
    assert [c.store for c in report.removable] == [directory.name]

    real_unlink = Path.unlink

    def _refuse_held_file(self, *args, **kwargs):
        if self.name == held.name:
            raise PermissionError(32, "sharing violation")
        return real_unlink(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", _refuse_held_file)
    result = sweep.purge(report)
    monkeypatch.setattr(Path, "unlink", real_unlink)

    # The purge says it could not delete the store, and the store is still there,
    # with every item record it held.
    assert [c.store for c in result.failed] == [directory.name]
    assert directory.is_dir()
    assert sorted(p.name for p in (directory / "items").glob("*.json")) == sorted(
        f"{item_id}.json" for item_id in ids
    )

    # So the next dry run must still list it: the retry the error line implies.
    again = sweep.scan()
    listed = [c.store for c in again.candidates]
    assert listed == [directory.name], (
        f"a store the purge failed to delete must be listed again; the sweep listed "
        f"{listed} and left {again.kept} alone, with "
        f"{len(wl.list_work_items(CONDUCTOR))} of {items} item records still on disk"
    )

    # And the retry, with nothing refusing any more, removes it.
    retried = sweep.purge(again)
    assert [c.store for c in retried.removed] == [directory.name]
    assert not directory.exists()
