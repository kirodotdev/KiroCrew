"""An unpinned restore records a core file as reached only after its directories exist.

The cron store sits one directory down, so the restore makes that directory in the data
home and in the rollback copy before it touches the file. A failing mkdir must leave the
file out of the rollback ledger, or recovery would delete a live store this run never wrote.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from kiro_crew import pinned_fs, snapshot_restore
from kiro_crew.cron_service.store import _CRONS_FILE


def test_a_failing_mkdir_leaves_the_live_store_out_of_the_rollback_ledger(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mc, snap, backup = tmp_path / "home", tmp_path / "snap", tmp_path / "backup"
    for d in (mc, snap, backup):
        (d / _CRONS_FILE).parent.mkdir(parents=True)
    (mc / _CRONS_FILE).write_text(json.dumps({"jobs": [{"id": "live"}]}), encoding="utf-8")
    (snap / _CRONS_FILE).write_text(json.dumps({"jobs": [{"id": "new"}]}), encoding="utf-8")
    real_mkdir = Path.mkdir

    def failing_mkdir(self: Path, *args: object, **kwargs: object) -> None:
        if self == backup / Path(_CRONS_FILE).parent:
            raise OSError("no space left on device")
        real_mkdir(self, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(pinned_fs, "supports_pinned_tree_walk", lambda: False)
    monkeypatch.setattr(Path, "mkdir", failing_mkdir)
    installed: set[str] = set()

    with pytest.raises(OSError, match="no space"):
        snapshot_restore._backup_and_copy(
            mc, backup, snap, "crons", allow_unpinned=True, installed=installed
        )

    assert _CRONS_FILE not in installed
    assert json.loads((mc / _CRONS_FILE).read_text(encoding="utf-8"))["jobs"][0]["id"] == "live"
