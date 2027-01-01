"""E2E: snapshot to a fakefiles BackupTarget, then restore on a clean home.

Red-first: this test must fail on main where BackupTarget integration does not exist.
Named mutation: skip the journal apply -> the test fails.
"""

from __future__ import annotations

import hashlib
import json
import tarfile
from io import BytesIO
from pathlib import Path

import pytest
from fakefiles.fakefiles_server import FakeFiles

from kiro_crew.restore_journal import RestoreJournal, apply_file


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


@pytest.fixture
def source_home(tmp_path: Path) -> Path:
    """A minimal data home with a config file to back up."""
    import sqlite3

    home = tmp_path / "source_home"
    home.mkdir()
    (home / "config.json").write_text('{"test": "value"}')
    # Create a real SQLite database
    db_path = home / "memory.db"
    conn = sqlite3.connect(str(db_path))
    conn.execute("CREATE TABLE test (id INTEGER PRIMARY KEY, value TEXT)")
    conn.execute("INSERT INTO test VALUES (1, 'test_data')")
    conn.commit()
    conn.close()
    return home


@pytest.fixture
def target_home(tmp_path: Path) -> Path:
    """A clean data home for restore."""
    home = tmp_path / "target_home"
    home.mkdir()
    return home


@pytest.fixture
def fakefiles() -> FakeFiles:
    """An in-memory BackupTarget for testing."""
    return FakeFiles()


def test_snapshot_to_backup_target_then_restore(
    source_home: Path,
    target_home: Path,
    fakefiles: FakeFiles,
    tmp_path: Path,
) -> None:
    """Snapshot uploads to BackupTarget; restore retrieves and applies via RestoreJournal.

    This test fails on main where _build_snapshot has no backup_target parameter.
    """
    from kiro_crew.snapshot_build import _build_snapshot

    install_id = "test-install-001"
    out_dir = tmp_path / "out"
    out_dir.mkdir()

    # Snapshot to the BackupTarget
    _build_snapshot(
        source_home,
        out_dir,
        "kirocrew-snapshot-test",
        backup_target=fakefiles,
        install_id=install_id,
    )

    # Verify the backup was created
    assert len(fakefiles.sets) == 1
    set_id = list(fakefiles.sets.keys())[0]
    bset = fakefiles.sets[set_id]
    assert bset.head_run_id is not None
    run = bset.runs[bset.head_run_id]
    assert run.manifest is not None

    # Retrieve the manifest to find the tarball sha
    manifest_data = json.loads(run.manifest.decode())
    tarball_sha = manifest_data["tarball_sha256"]

    # Download the tarball pack
    tarball_bytes = bset.packs[tarball_sha]

    # Extract the tarball to a staging area
    staging = tmp_path / "staging"
    staging.mkdir()
    with tarfile.open(fileobj=BytesIO(tarball_bytes), mode="r:gz") as tar:
        tar.extractall(staging, filter="data")

    # Find the snapshot root
    snap_dirs = [d for d in staging.iterdir() if d.is_dir() and d.name.startswith("kirocrew-")]
    assert len(snap_dirs) == 1
    snap = snap_dirs[0]

    # Restore using RestoreJournal
    journal = RestoreJournal(target_home)
    run_id = "restore-run-001"
    manifest_sha = _sha(run.manifest)

    # Get the file list from the extracted snapshot
    files_to_restore = []
    for f in snap.rglob("*"):
        if f.is_file():
            rel = str(f.relative_to(snap))
            # Skip MANIFEST.json itself
            if rel != "MANIFEST.json":
                files_to_restore.append(rel)

    journal.begin(run_id, manifest_sha, names=files_to_restore)

    # Apply each file through the journal
    for rel in files_to_restore:
        src_file = snap / rel
        data = src_file.read_bytes()
        applied = apply_file(journal, target_home, rel, data)
        assert applied, f"File {rel} should have been applied"

    journal.mark_complete()

    # Verify restore
    assert (target_home / "config.json").exists()
    assert json.loads((target_home / "config.json").read_text()) == {"test": "value"}
    assert (target_home / "memory.db").exists()


def test_restore_without_journal_apply_fails_mutation(
    source_home: Path,
    target_home: Path,
    fakefiles: FakeFiles,
    tmp_path: Path,
) -> None:
    """Named mutation: if we skip journal.apply_file, files are not restored.

    This test documents that the journal is the correct restore mechanism.
    """
    from kiro_crew.snapshot_build import _build_snapshot

    install_id = "test-install-002"
    out_dir = tmp_path / "out"
    out_dir.mkdir()

    # Snapshot to the BackupTarget
    _build_snapshot(
        source_home,
        out_dir,
        "kirocrew-snapshot-test",
        backup_target=fakefiles,
        install_id=install_id,
    )

    set_id = list(fakefiles.sets.keys())[0]
    bset = fakefiles.sets[set_id]
    run = bset.runs[bset.head_run_id]
    manifest_data = json.loads(run.manifest.decode())
    tarball_sha = manifest_data["tarball_sha256"]
    tarball_bytes = bset.packs[tarball_sha]

    staging = tmp_path / "staging"
    staging.mkdir()
    with tarfile.open(fileobj=BytesIO(tarball_bytes), mode="r:gz") as tar:
        tar.extractall(staging, filter="data")

    snap = [d for d in staging.iterdir() if d.is_dir() and d.name.startswith("kirocrew-")][0]
    assert snap.exists(), "Snapshot was extracted"  # mutation: we have the files but skip apply

    # Create journal but SKIP the apply_file calls (the mutation)
    journal = RestoreJournal(target_home)
    journal.begin("restore-run-002", _sha(run.manifest), names=["config.json", "memory.db"])
    # Intentionally skip: apply_file(journal, target_home, ...)
    journal.mark_complete()

    # Without apply_file, files should NOT exist
    assert not (target_home / "config.json").exists(), "config.json should NOT exist without apply"
    assert not (target_home / "memory.db").exists(), "memory.db should NOT exist without apply"


def test_backup_target_required_install_id(
    source_home: Path,
    fakefiles: FakeFiles,
    tmp_path: Path,
) -> None:
    """Calling _build_snapshot with backup_target but no install_id raises ValueError."""
    from kiro_crew.snapshot_build import _build_snapshot

    out_dir = tmp_path / "out"
    out_dir.mkdir()

    with pytest.raises(ValueError, match="install_id is required"):
        _build_snapshot(
            source_home,
            out_dir,
            "kirocrew-snapshot-test",
            backup_target=fakefiles,
            # install_id intentionally omitted
        )
