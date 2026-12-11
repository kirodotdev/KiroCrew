"""A suite file the batch cannot read after a run counts as a changed suite.

``run_batch`` fingerprints the case suite before the batch and after every run; a run
that changed it is VOID and the batch stops. A file the fingerprint cannot read after a
run (made unreadable, or gone between the listing and the read) is a change too: it must
not end the batch with a traceback and leave that run's verdict on disk.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from kiro_crew.eval import tasks
from kiro_crew.eval.arms import ARMS

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="the tasks suite is POSIX only")


def _suite(root: Path) -> Path:
    suite = root / "suite"
    (suite / "cases").mkdir(parents=True)
    (suite / "cases" / "check.py").write_text("print('{}')\n")
    (suite / "cases" / "case.json").write_text("{}\n")
    return suite


@pytest.mark.parametrize("error", [PermissionError("denied"), FileNotFoundError("gone")])
def test_a_suite_file_unreadable_after_a_run_voids_that_run_and_stops(tmp_path, monkeypatch, error):
    suite = _suite(tmp_path)
    cases = [SimpleNamespace(id="c1", tier="simple"), SimpleNamespace(id="c2", tier="simple")]
    broken: list[bool] = []
    calls: list[str] = []
    real_read = Path.read_bytes

    def read_bytes(self: Path) -> bytes:
        if broken and self.name == "check.py":
            raise error
        return real_read(self)

    def run_one(case, arm, index, eval_root, out_dir, suite_dir, model, env):
        calls.append(case.id)
        broken.append(True)  # the run left the grader unreadable
        return {"run_id": f"r{len(calls)}", "verdict": "PASSED", "reason": ""}

    monkeypatch.setattr(tasks, "run_one", run_one)
    monkeypatch.setattr(Path, "read_bytes", read_bytes)
    crashed: OSError | None = None
    records: list = []
    try:
        records = tasks.run_batch(
            cases, [ARMS["codex"]], 1, tmp_path, tmp_path / "out", suite, "", {}
        )
    except OSError as exc:
        crashed = exc
    assert crashed is None
    assert calls == ["c1"]
    assert (records[0]["verdict"], records[0]["reason"]) == (
        "VOID",
        "audit: the case suite changed during this run",
    )
    saved = json.loads((tmp_path / "out" / "runs" / "r1" / "result.json").read_text())
    assert saved["verdict"] == "VOID"


def test_an_unchanged_suite_lets_every_run_go_on(tmp_path, monkeypatch):
    suite = _suite(tmp_path)
    cases = [SimpleNamespace(id="c1", tier="simple"), SimpleNamespace(id="c2", tier="simple")]
    calls: list[str] = []

    def run_one(case, arm, index, eval_root, out_dir, suite_dir, model, env):
        calls.append(case.id)
        return {"run_id": f"r{len(calls)}", "verdict": "PASSED", "reason": ""}

    monkeypatch.setattr(tasks, "run_one", run_one)
    records = tasks.run_batch(cases, [ARMS["codex"]], 1, tmp_path, tmp_path / "out", suite, "", {})
    assert calls == ["c1", "c2"]
    assert [r["verdict"] for r in records] == ["PASSED", "PASSED"]
