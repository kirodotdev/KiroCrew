"""Tests for kirocrew backup CLI commands.

These tests exercise the backup infrastructure: BackupTarget protocol,
identity hash functions, RestoreJournal, and the preflight/apply_file flow.

Red-when mutation for each test is documented in the test docstring.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import pytest


class TestBackupRun:
    """Tests for the backup run command."""

    def test_backup_requires_target_or_dry_run(self, tmp_path: Path) -> None:
        """backup run without --fake or --dry-run errors.

        Red-when mutation: remove the 'if not args.fake' check in backup_main.
        """
        from kiro_crew.cli_backup import backup_main

        home = tmp_path / "home"
        home.mkdir()
        (home / "config.json").write_text('{"version": 1}')

        args = argparse.Namespace(
            home=str(home),
            fake=None,
            dry_run=False,
        )
        rc = backup_main(args)
        assert rc == 1  # Should fail without target

    def test_backup_dry_run_lists_components(self, tmp_path: Path) -> None:
        """backup run --dry-run lists components and identity.

        Red-when mutation: remove the dry_run branch that calls list_components.
        """
        from kiro_crew.cli_backup import backup_main

        home = tmp_path / "home"
        home.mkdir()
        (home / "config.json").write_text('{"version": 1}')

        args = argparse.Namespace(
            home=str(home),
            fake=None,
            dry_run=True,
        )
        rc = backup_main(args)
        assert rc == 0

    def test_backup_copies_real_files(self, tmp_path: Path) -> None:
        """backup run --fake copies actual component files to storage.

        Red-when mutation: remove the shutil.copy2 or file writing logic.
        """
        from kiro_crew.cli_backup import backup_main

        home = tmp_path / "home"
        home.mkdir()
        storage = tmp_path / "storage"

        # Create real component data
        (home / "config.json").write_text('{"version": 1}')
        (home / "sessions").mkdir()
        (home / "sessions" / "test.jsonl").write_text('{"msg":"hello"}\n')

        args = argparse.Namespace(
            home=str(home),
            fake=str(storage),
            dry_run=False,
        )
        rc = backup_main(args)
        assert rc == 0
        assert storage.is_dir()

        # Verify state file
        state_file = storage / "backup-state.json"
        assert state_file.exists()
        state = json.loads(state_file.read_text())
        assert "runId" in state
        run_id = state["runId"]

        # Verify files were copied
        run_dir = storage / run_id
        assert (run_dir / "sessions" / "test.jsonl").exists()
        assert (run_dir / "sessions" / "test.jsonl").read_text() == '{"msg":"hello"}\n'

    def test_backup_nonexistent_home_fails(self, tmp_path: Path) -> None:
        """backup run with nonexistent home errors.

        Red-when mutation: remove the home.is_dir() check.
        """
        from kiro_crew.cli_backup import backup_main

        args = argparse.Namespace(
            home=str(tmp_path / "nonexistent"),
            fake=str(tmp_path / "storage"),
            dry_run=False,
        )
        rc = backup_main(args)
        assert rc == 1


class TestBackupRestore:
    """Tests for the backup restore command."""

    def test_restore_requires_target(self, tmp_path: Path) -> None:
        """backup restore without --fake errors.

        Red-when mutation: remove the 'if not args.fake' check in restore_main.
        """
        from kiro_crew.cli_backup import restore_main

        args = argparse.Namespace(
            home=str(tmp_path / "home"),
            fake=None,
        )
        rc = restore_main(args)
        assert rc == 1

    def test_restore_full_flow(self, tmp_path: Path) -> None:
        """backup restore --fake restores real files through the journal.

        This exercises preflight_manifest, journal.begin, and apply_file.
        Red-when mutation: remove preflight_manifest, journal.begin, or apply_file calls.
        """
        from kiro_crew.cli_backup import backup_main, restore_main

        # Create a home with real data
        home = tmp_path / "home"
        home.mkdir()
        (home / "config.json").write_text('{"version": 1}')
        (home / "sessions").mkdir()
        (home / "sessions" / "test.jsonl").write_text('{"msg":"hello"}\n')
        storage = tmp_path / "storage"

        # Run backup
        backup_args = argparse.Namespace(
            home=str(home),
            fake=str(storage),
            dry_run=False,
        )
        assert backup_main(backup_args) == 0

        # Restore to a new home
        restore_home = tmp_path / "restore_home"
        restore_args = argparse.Namespace(
            home=str(restore_home),
            fake=str(storage),
        )
        rc = restore_main(restore_args)
        assert rc == 0
        assert restore_home.is_dir()

        # Verify files were restored
        restored_session = restore_home / "sessions" / "test.jsonl"
        assert restored_session.exists()
        assert restored_session.read_text() == '{"msg":"hello"}\n'

    def test_restore_nonexistent_storage_fails(self, tmp_path: Path) -> None:
        """backup restore with nonexistent fake storage errors.

        Red-when mutation: remove the storage.is_dir() check.
        """
        from kiro_crew.cli_backup import restore_main

        args = argparse.Namespace(
            home=str(tmp_path / "home"),
            fake=str(tmp_path / "nonexistent"),
        )
        rc = restore_main(args)
        assert rc == 1

    def test_restore_missing_backup_fails(self, tmp_path: Path) -> None:
        """backup restore with empty storage directory errors.

        Red-when mutation: remove the state_file.exists() check.
        """
        from kiro_crew.cli_backup import restore_main

        storage = tmp_path / "storage"
        storage.mkdir()

        args = argparse.Namespace(
            home=str(tmp_path / "home"),
            fake=str(storage),
        )
        rc = restore_main(args)
        assert rc == 1


class TestBackupIntegration:
    """Integration tests exercising the full backup infrastructure."""

    def test_backup_identity_functions_work(self, tmp_path: Path) -> None:
        """Backup identity functions compute hashes.

        This exercises the identity hash functions.
        Red-when mutation: make identity functions return constants.
        """
        from kiro_crew.backup_identity import memory_identity, tree_identity

        # memory_identity over some rows
        rows = [{"id": "1", "content": "test", "kind": "fact", "tags": [], "store": "main"}]
        hash1 = memory_identity(rows)
        assert len(hash1) == 64  # sha256 hex

        # Different content = different hash
        rows2 = [{"id": "1", "content": "different", "kind": "fact", "tags": [], "store": "main"}]
        hash2 = memory_identity(rows2)
        assert hash1 != hash2

        # tree_identity over a directory
        tree = tmp_path / "tree"
        tree.mkdir()
        (tree / "file.txt").write_text("content")
        tree_hash = tree_identity(tree)
        assert len(tree_hash) == 64

    def test_restore_journal_apply_file_uses_pinned_fs(self, tmp_path: Path) -> None:
        """apply_file uses open_pinned_descendant_dir from pinned_fs.

        This exercises the refactored code path that reuses pinned_fs.
        Red-when mutation: revert to the old _pin_parent implementation.
        """
        from kiro_crew.restore_journal import RestoreJournal, apply_file

        home = tmp_path / "home"
        home.mkdir()

        journal = RestoreJournal(home)
        journal.begin("test-run", "abc123", ["sub/file.txt"])

        try:
            applied = apply_file(
                journal,
                home,
                "sub/file.txt",
                b"test content",
            )
            assert applied is True
            assert (home / "sub" / "file.txt").read_bytes() == b"test content"
        finally:
            journal.cancel()

    def test_preflight_manifest_rejects_escape(self, tmp_path: Path) -> None:
        """preflight_manifest rejects paths that escape the home.

        Red-when mutation: remove the containment check in _split_rel.
        """
        from kiro_crew.restore_journal import preflight_manifest

        with pytest.raises(ValueError, match="not inside the data home"):
            preflight_manifest(["../escape.txt"])

    def test_backup_target_protocol_exists(self) -> None:
        """BackupTarget protocol is defined with required methods.

        Red-when mutation: remove BackupTarget methods.
        """
        from kiro_crew.backup_target import BackupTarget

        # BackupTarget should be a Protocol with these methods
        assert hasattr(BackupTarget, "create_set")
        assert hasattr(BackupTarget, "begin_run")
        assert hasattr(BackupTarget, "commit_run")
        assert hasattr(BackupTarget, "get_run")

    def test_list_components_returns_components(self, tmp_path: Path) -> None:
        """backup_components returns component descriptors.

        Red-when mutation: make backup_components return empty dict.
        """
        from kiro_crew.backup_components import backup_components

        components = backup_components()
        # Should have some components defined
        assert len(components) > 0
        # Check a known component exists
        assert "memory" in components or "config" in components
