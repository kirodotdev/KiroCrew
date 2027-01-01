## Problem / Motivation

**Goal:** Add the backup-target protocol, restore journal, identity hashes, component table, and the first CLI caller that Crew-side backup (#206) needs.

Backup/restore requires four foundations that don't exist yet: a storage-agnostic protocol (BackupTarget), crash-safe restore writes (RestoreJournal), content-identity hashes for dedup and verification, and metadata about what each component backs up. Per the First Principles rule "ship foundation with its first caller", this PR also adds the minimal CLI entry points that exercise the infrastructure.

## Why it matters

Without these, any backup implementation would be tightly coupled to one storage backend, vulnerable to half-written files on crash, unable to detect content drift, and missing the schema needed to enumerate backupable components.

## Not a goal

- Storage backend implementation (Kiro Files target comes in Phase 2)
- Full backup/restore flow (Phase 2)
- Incremental backup logic
- Server-side backup service

## What changed

Foundation-first design with first caller: these four modules define the contracts that all later backup code depends on, plus the minimal CLI commands that exercise them.

- **BackupTarget protocol** (`backup_target.py`): abstract interface for put/get/list/delete, 429 classifier for rate limits, backoff constants.
- **RestoreJournal** (`restore_journal.py`): atomic apply_file (temp, fsync, rename, journal), is_applied for rerun safety, crash recovery. Refactored to reuse `pinned_fs.open_pinned_descendant_dir`.
- **Identity hashes** (`backup_identity.py`): per-kind reducers over fields that survive restore, deterministic across backup/restore sides.
- **BackupComponent table** (`backup_components.py`): extends snapshot schema with backup metadata (kind, fenced, opt-in, never-ship paths).
- **Fakefiles test harness** (`test/fakefiles/`): in-process fake target so contract tests run against both fake and real servers.
- **CLI first caller** (`cli_backup.py`): `kirocrew backup run/restore/status` commands that exercise backup_components, RestoreJournal, and preflight_manifest. Placeholder implementations that demonstrate the infrastructure path for Phase 2.

## Backwards compatibility

Compatible: new modules, new CLI subcommand. No existing code changes behavior.

Removes nothing: all additions, no deletions.

## Tests

Tests across 5 test files:
- `test_backup_target_contract.py`: protocol compliance, 429 classification, backoff
- `test_restore_journal.py`: atomic writes, crash recovery, rerun safety
- `test_backup_identity.py`: hash determinism, per-kind reducers
- `test_backup_components.py`: component enumeration, metadata correctness
- `test_cli_backup.py`: CLI entry points exercise infrastructure

Red-first: first commit has test stubs that fail, second commit adds implementation that passes.

## Real-machine verification

N/A -- pure library code with no I/O beyond temp files. Contract tests use in-process fakefiles server; real-server E2E comes with Phase 2.

## Related Issues

Closes part of #206.

## Checklist

- [x] A Conventional Commits title (`feat|fix|docs|style|refactor|perf|test|chore|ci|build|revert: ...`); PR Hygiene does not count commits
- [x] Existing tests pass and new tests added for new functionality
- [x] Self-review completed; code follows project style guidelines
- [x] Documentation updated (if applicable)
- [x] No secrets, credentials, or internal references in the diff

## Contribution License Agreement

<!-- Contributions are accepted under the project's Apache-2.0 license; see
     the Licensing section of CONTRIBUTING.md. -->

