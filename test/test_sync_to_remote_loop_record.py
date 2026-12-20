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


def test_empty_mask_allows_legacy_sync_without_copying_credentials(tmp_path: Path) -> None:
    crew = _crew(tmp_path)
    (crew / "memory-generation").mkdir(mode=0o700)
    (crew / ".env").write_text("fixture only", encoding="utf-8")
    lines = _dry_run(tmp_path)
    assert any("scp config.json" in line for line in lines)
    assert not any(".env" in line or "memory-generation" in line for line in lines)


@pytest.mark.parametrize(
    "state", ["active", "pending", "unknown", "parent-link", "active-link", "pending-link"]
)
def test_dry_run_refuses_nonlegacy_source_before_transfers(tmp_path: Path, state: str) -> None:
    parent = _crew(tmp_path) / "memory-generation"
    if state == "parent-link":
        parent.symlink_to(tmp_path / "absent")
    else:
        parent.mkdir(mode=0o700)
        if state.endswith("-link"):
            (parent / state.split("-")[0]).symlink_to(tmp_path / "absent")
        else:
            (parent / state).mkdir(mode=0o700)
    proc = subprocess.run(
        ["bash", str(SCRIPT), "--dry-run"],
        env={**os.environ, "HOME": str(tmp_path)},
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=default_timeout(),
    )
    assert proc.returncode != 0
    assert "Cannot" in proc.stderr
    assert "mkdir -p" not in proc.stdout


def test_pending_destination_stops_at_local_ssh_standin(tmp_path: Path) -> None:
    # The only "ssh" available runs the preflight on a second synthetic home.
    # No network client or transfer program is on the script's PATH.
    local, remote, tools = (tmp_path / name for name in ("local", "remote", "tools"))
    (_crew(local) / "memory-generation").mkdir(mode=0o700)
    (_crew(remote) / "memory-generation/pending").mkdir(mode=0o700, parents=True)
    tools.mkdir()
    (tools / "python3").symlink_to(shutil.which("python3") or pytest.skip("needs python3"))
    ssh = tools / "ssh"
    ssh.write_text(
        '#!/bin/sh\n[ "$*" = "-T -o StrictHostKeyChecking=yes -o UpdateHostKeys=no '
        '-- fixture python3 -I -B -S -" ] || exit 17\n'
        'HOME="$DEST_HOME" exec python3 -I -B -S -\n',
        encoding="utf-8",
    )
    ssh.chmod(0o700)
    proc = subprocess.run(
        [shutil.which("bash") or pytest.skip("needs bash"), str(SCRIPT), "fixture"],
        env={"PATH": str(tools), "HOME": str(local), "DEST_HOME": str(remote)},
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=default_timeout(),
    )
    assert proc.returncode != 0
    assert "Cannot sync a nonempty memory-generation directory" in proc.stderr
    assert "No data synced" in proc.stderr
    assert "Memory databases" not in proc.stdout
