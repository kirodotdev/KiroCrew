"""E2E: snapshot via snapshot_main, then restore via RestoreJournal.

Red-first: this test must fail on main where backup_target parameter does not exist.
Named mutation: skip the journal apply -> the test fails.
"""

from __future__ import annotations

import hashlib
import json
import tarfile
from io import BytesIO
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from fakefiles.fakefiles_server import FakeFiles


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
def fakefiles() -> "FakeFiles":
    """An in-memory BackupTarget for testing."""
    from fakefiles.fakefiles_server import FakeFiles

    return FakeFiles()


def test_snapshot_main_with_backup_target_then_restore(
    source_home: Path,
    target_home: Path,
    fakefiles: "FakeFiles",
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Snapshot via snapshot_main with backup_target uploads to BackupTarget.

    This test fails on main where snapshot_main has no backup_target parameter.
    """
    from kiro_crew.restore_journal import RestoreJournal, apply_file
    from kiro_crew.snapshot import snapshot_main

    install_id = "test-install-001"
    out_dir = tmp_path / "out"
    out_dir.mkdir()

    # Point snapshot_main at the test data home instead of the real one
    monkeypatch.setattr("kiro_crew.snapshot._mc_dir", lambda: source_home)

    # F15 fix: Add --allow-unpinned-staging for Windows compatibility
    # Call the real entry point with backup_target
    # This line fails on main because backup_target is not a parameter
    exit_code = snapshot_main(
        [str(out_dir), "--allow-unpinned-staging"],
        backup_target=fakefiles,
        install_id=install_id,
    )
    assert exit_code == 0, f"snapshot_main returned {exit_code}"

    # Verify the backup was created in fakefiles
    assert len(fakefiles.sets) == 1, "Expected one backup set"
    set_id = list(fakefiles.sets.keys())[0]
    bset = fakefiles.sets[set_id]
    assert bset.head_run_id is not None
    run = bset.runs[bset.head_run_id]
    assert run.manifest is not None

    # Retrieve the manifest to find the tarball sha
    manifest_data = json.loads(run.manifest.decode())
    tarball_sha = manifest_data["tarball_sha256"]

    # Download the tarball pack(s)
    # F4: Handle both single pack and multi-pack cases
    pack_shas = manifest_data.get("packs", [tarball_sha])
    tarball_bytes = b"".join(bset.packs[sha] for sha in pack_shas)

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
    # F16 fix: Use context manager pattern to ensure lock is released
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

    journal = RestoreJournal(target_home)
    try:
        journal.begin(run_id, manifest_sha, names=files_to_restore)

        # Apply each file through the journal
        for rel in files_to_restore:
            src_file = snap / rel
            data = src_file.read_bytes()
            applied = apply_file(journal, target_home, rel, data)
            assert applied, f"File {rel} should have been applied"

        journal.mark_complete()
    except Exception:
        journal.cancel()
        raise

    # Verify restore
    assert (target_home / "config.json").exists()
    assert json.loads((target_home / "config.json").read_text()) == {"test": "value"}
    assert (target_home / "memory.db").exists()


def test_restore_without_journal_apply_fails_mutation(
    source_home: Path,
    target_home: Path,
    fakefiles: "FakeFiles",
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Named mutation: if we skip journal.apply_file, files are not restored.

    F13 fix: mark_complete now refuses if expected files were not applied.
    """
    from kiro_crew.restore_journal import RestoreJournal
    from kiro_crew.snapshot import snapshot_main

    install_id = "test-install-002"
    out_dir = tmp_path / "out"
    out_dir.mkdir()

    monkeypatch.setattr("kiro_crew.snapshot._mc_dir", lambda: source_home)

    # F15 fix: Add --allow-unpinned-staging
    exit_code = snapshot_main(
        [str(out_dir), "--allow-unpinned-staging"],
        backup_target=fakefiles,
        install_id=install_id,
    )
    assert exit_code == 0

    set_id = list(fakefiles.sets.keys())[0]
    bset = fakefiles.sets[set_id]
    run = bset.runs[bset.head_run_id]
    manifest_data = json.loads(run.manifest.decode())
    tarball_sha = manifest_data["tarball_sha256"]
    pack_shas = manifest_data.get("packs", [tarball_sha])
    tarball_bytes = b"".join(bset.packs[sha] for sha in pack_shas)

    staging = tmp_path / "staging"
    staging.mkdir()
    with tarfile.open(fileobj=BytesIO(tarball_bytes), mode="r:gz") as tar:
        tar.extractall(staging, filter="data")

    snap = [d for d in staging.iterdir() if d.is_dir() and d.name.startswith("kirocrew-")][0]
    assert snap.exists(), "Snapshot was extracted"  # mutation: we have the files but skip apply

    # Create journal but SKIP the apply_file calls (the mutation)
    # F16 fix: Use try/finally to ensure lock release
    journal = RestoreJournal(target_home)
    try:
        journal.begin("restore-run-002", _sha(run.manifest), names=["config.json", "memory.db"])
        # Intentionally skip: apply_file(journal, target_home, ...)

        # F13 fix: mark_complete should now raise because files weren't applied
        with pytest.raises(ValueError, match="expected file.*not applied"):
            journal.mark_complete()
    finally:
        journal.cancel()

    # Without apply_file, files should NOT exist
    assert not (target_home / "config.json").exists(), "config.json should NOT exist without apply"
    assert not (target_home / "memory.db").exists(), "memory.db should NOT exist without apply"


def test_backup_target_required_install_id(
    source_home: Path,
    fakefiles: "FakeFiles",
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Calling snapshot_main with backup_target but no install_id raises ValueError."""
    from kiro_crew.snapshot import snapshot_main

    out_dir = tmp_path / "out"
    out_dir.mkdir()

    monkeypatch.setattr("kiro_crew.snapshot._mc_dir", lambda: source_home)

    with pytest.raises(ValueError, match="install_id is required"):
        snapshot_main(
            [str(out_dir), "--allow-unpinned-staging"],
            backup_target=fakefiles,
            # install_id intentionally omitted
        )


def test_the_run_manifest_sent_off_host_is_the_redacted_one(
    tmp_path: Path,
    fakefiles: "FakeFiles",
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With upload redaction on, the run manifest the target receives carries no credential.

    Red at ee06f69f: the writer sent the builder's unredacted manifest dict next to the
    redacted archive, so a credential scrubbed from the archive's MANIFEST.json still left
    the host in the run manifest.
    """
    from redaction_structured_cases import github_classic

    from kiro_crew import snapshot_redact
    from kiro_crew.snapshot import snapshot_main

    key = github_classic(seed=11)
    # The data home's path is recorded in MANIFEST.json (kirocrew_dir).
    home = tmp_path / f"home-{key}"
    home.mkdir()
    (home / "config.json").write_text('{"test": "value"}')
    monkeypatch.setattr("kiro_crew.snapshot._mc_dir", lambda: home)
    monkeypatch.setattr(snapshot_redact, "outbound_redaction_enabled", lambda: True)
    out_dir = tmp_path / "out"
    out_dir.mkdir()

    assert (
        snapshot_main(
            [str(out_dir), "--allow-unpinned-staging"],
            backup_target=fakefiles,
            install_id="test-install-redact",
        )
        == 0
    )

    bset = next(iter(fakefiles.sets.values()))
    run = bset.runs[bset.head_run_id]
    run_manifest = run.manifest.decode()
    archive = b"".join(bset.packs[sha] for sha in json.loads(run_manifest)["packs"])
    with tarfile.open(fileobj=BytesIO(archive), mode="r:gz") as tar:
        member = next(m for m in tar.getmembers() if m.name.endswith("/MANIFEST.json"))
        in_archive = tar.extractfile(member).read().decode()
    assert key not in in_archive, "precondition: the archive itself was redacted"
    assert key not in run_manifest
    assert json.loads(run_manifest)["manifest"] == json.loads(in_archive)
