"""``scripts/sync-to-remote.sh`` moves the loop digest record with the loop store.

The gateway arms only the ``autonudge.json`` rows whose digest
``.vault/autonudge-row-digests.json`` holds, so a store copied to another host
without its record would load every loop held there. These tests run the script's
``--dry-run`` against a synthetic home and read the remote commands it prints.
"""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from kiro_crew.testing.wait import default_timeout

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "sync-to-remote.sh"
RECORD = "autonudge-row-digests.json"

pytestmark = pytest.mark.skipif(
    os.name == "nt" or shutil.which("bash") is None,
    reason="requires a POSIX bash",
)


def _dry_run(home: Path) -> list[str]:
    proc = subprocess.run(
        ["bash", str(SCRIPT), "--dry-run"],
        env={**os.environ, "HOME": str(home)},
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=default_timeout(),
    )
    return [line.strip() for line in proc.stdout.splitlines()]


def _crew(home: Path) -> Path:
    crew = home / ".kiro" / "crew"
    crew.mkdir(parents=True)
    (crew / "autonudge.json").write_text('{"loops": []}\n', encoding="utf-8")
    return crew


def test_a_copied_store_takes_its_digest_record_along(tmp_path: Path) -> None:
    crew = _crew(tmp_path)
    (crew / ".vault").mkdir(mode=0o700)
    (crew / ".vault" / RECORD).write_text("{}\n", encoding="utf-8")

    lines = _dry_run(tmp_path)

    assert "[dry-run] ssh <no-host> mkdir -p -m 700 ~/.kiro/crew/.vault" in lines
    assert f"[dry-run] scp -q {crew / '.vault' / RECORD} <no-host>:~/.kiro/crew/.vault/" in lines
    assert not any("rm -f" in line and RECORD in line for line in lines)


def test_a_copied_store_without_a_local_record_clears_the_remote_one(tmp_path: Path) -> None:
    _crew(tmp_path)

    lines = _dry_run(tmp_path)

    assert f"[dry-run] ssh <no-host> rm -f ~/.kiro/crew/.vault/{RECORD}" in lines
    assert not any("scp" in line and RECORD in line for line in lines)
