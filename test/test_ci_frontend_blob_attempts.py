"""Frontend Coverage Merge reads each shard's newest attempt only.

A `--failed` re-run uploads the re-run shard's blob while the failed attempt's
blob stays in the run. These tests run the merge job's selection step on such a
download, and pin the names the upload and the download agree on.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

ROOT = Path(__file__).resolve().parents[1]
CI = ROOT / ".github" / "workflows" / "ci.yml"

# The step is bash on a Linux runner. On Windows, `bash` is often the WSL
# launcher, which gets neither these paths nor this env.
needs_bash = pytest.mark.skipif(
    sys.platform == "win32" or shutil.which("bash") is None,
    reason="the step runs under bash on a Linux runner",
)


def _step(job: str, name: str) -> dict:
    steps = yaml.safe_load(CI.read_text(encoding="utf-8"))["jobs"][job]["steps"]
    return next(step for step in steps if step.get("name") == name)


def test_each_shard_uploads_its_blob_under_its_attempt() -> None:
    upload = _step("frontend-test", "Upload shard blob report")
    assert upload["with"]["name"] == "frontend-blob-${{ matrix.shard }}-${{ github.run_attempt }}"
    download = _step("frontend-coverage-merge", "Download shard blob reports")
    keep = _step("frontend-coverage-merge", "Keep each shard's newest attempt")
    assert download["with"]["pattern"] == "frontend-blob-*"
    assert download["with"]["path"] == keep["env"]["BLOBS"]
    assert "merge-multiple" not in download["with"]


@needs_bash
def test_the_merge_reads_only_each_shards_newest_attempt(tmp_path: Path) -> None:
    # Shard 2 failed in attempt 1 and passed on the re-run (run 50433637761);
    # shard 4's attempt 10 must win over attempt 2 by number, not by text.
    blobs = tmp_path / "blobs"
    for shard, attempt in [(1, 1), (2, 1), (2, 2), (3, 1), (4, 2), (4, 10)]:
        folder = blobs / f"frontend-blob-{shard}-{attempt}"
        folder.mkdir(parents=True)
        (folder / f"blob-{shard}-4.json").write_text(f"attempt {attempt}", encoding="utf-8")
    reports = tmp_path / "website" / ".vitest-reports"
    keep = _step("frontend-coverage-merge", "Keep each shard's newest attempt")
    subprocess.run(
        ["bash", "-e", "-c", keep["run"]],
        cwd=tmp_path,
        env=dict(os.environ, BLOBS=str(blobs), REPORTS=str(reports)),
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=FALLBACK_TIMEOUT_SECS,
    )
    merged = {path.name: path.read_text(encoding="utf-8") for path in reports.iterdir()}
    assert merged == {
        "blob-1-4.json": "attempt 1",
        "blob-2-4.json": "attempt 2",
        "blob-3-4.json": "attempt 1",
        "blob-4-4.json": "attempt 10",
    }
