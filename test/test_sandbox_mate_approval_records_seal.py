"""The Bot records that gate an approval are sealed read-only for every sandboxed child.

``mates/revoked-approvals.json`` holds the approvals the owner took away from a Bot's
worker, and ``mates/migrated.json`` a moved Bot's held limits. A child that rewrote
either one would make those calls stop asking a person, and the tool gate never sees a
shell's own file write, so only the OS seal keeps them. These tests pin that every
``mates/`` state leaf is either sealed or named here with the reason it gates no
approval, that both backends seal the revoked-approvals record in every tier, and that
its writer keeps the inode a running Linux sandbox has bound read-only.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from sandbox_governance_mask_helpers import _no_host_ssh_probe  # noqa: F401
from sandbox_governance_mask_helpers import _POSIX_ONLY

from kiro_crew import atomic_write, mate_approval_revocations, member_records, sandbox, sandbox_plan
from kiro_crew.security import paths_lists

_MODES = ("standard", "cc", "strict")

#: ``mates/`` state leaves that gate no approval, each with why it needs no OS seal.
_NOT_APPROVAL_GATING = {
    # Which instance wrote each Bot file: decides which instance may replace a file.
    "owners.json",
    # Listed for the tool gate only; nothing in the gateway reads it.
    "tool-access.json",
}


def _revoked_record() -> str:
    return os.path.normpath(str(mate_approval_revocations._path()))


def _journal() -> Path:
    return Path(_revoked_record()).with_name("revoked-approvals.next.json")


def test_every_mate_state_leaf_is_sealed_or_gates_no_approval() -> None:
    """A new ``mates/`` record that gates an approval must join the seal, not slip past it."""
    leaves = {os.path.basename(leaf) for leaf in paths_lists._KIRO_MATE_STATE_LEAVES}
    sealed = {os.path.basename(t) for t in sandbox._resolved_mate_ledger_targets()}

    assert _journal().name in sealed
    assert sealed <= leaves
    assert leaves - sealed == _NOT_APPROVAL_GATING


def test_the_resolver_names_the_record_the_worker_reads() -> None:
    assert _revoked_record() in sandbox._resolved_mate_ledger_targets()


@_POSIX_ONLY
@pytest.mark.parametrize("mode", _MODES)
def test_linux_seals_the_revoked_approvals_record_read_only(mode: str) -> None:
    plan = sandbox._spawn_plan(sandbox_plan.BACKEND_NAMESPACE, mode)
    record = _revoked_record()
    journal = str(_journal())
    assert journal in plan.readonly
    assert journal not in plan.sensitive_dirs and journal not in plan.sensitive_files

    assert record in plan.readonly, f"the record is writable through the {mode} sandbox"
    assert record not in plan.sensitive_dirs and record not in plan.sensitive_files


@pytest.mark.parametrize("mode", _MODES)
def test_macos_denies_writes_to_the_revoked_approvals_record(mode: str) -> None:
    profile = sandbox._build_seatbelt_profile(mode)
    record = _revoked_record()
    journal = str(_journal())
    assert f'(deny file-write* (literal "{journal}"))' in profile
    assert f'(deny file-read* (subpath "{journal}"))' not in profile

    assert f'(deny file-write* (literal "{record}"))' in profile
    assert f'(deny file-read* (subpath "{record}"))' not in profile


@_POSIX_ONLY
def test_an_absent_record_is_created_empty_and_later_saves_keep_its_inode() -> None:
    """A bind needs a file, and the owner can revoke after a sandbox started; a save
    that renamed over the bound file would leave the new one writable inside it."""
    record = _revoked_record()
    assert not os.path.lexists(record)

    assert record in sandbox._materialize_mate_ledger()
    with open(record, "rb") as fh:
        assert fh.read() == b"{}\n"
    assert os.stat(record).st_mode & 0o777 == 0o600
    assert mate_approval_revocations.revoked("bot1") == []
    inode = os.stat(record).st_ino

    mate_approval_revocations.record("bot1", ["@notes/delete_all"], [])

    assert os.stat(record).st_ino == inode
    assert mate_approval_revocations.revoked("bot1") == ["@notes/delete_all"]
    spec = {"allowedTools": ["@notes/delete_all"]}
    assert mate_approval_revocations.strip(spec, mate_approval_revocations.revoked("bot1")) == {
        "allowedTools": []
    }


def test_a_cut_off_save_recovers_and_repairs_the_same_inode() -> None:
    mate_approval_revocations.record("bot1", ["@notes/delete"], [])
    primary = Path(_revoked_record())
    journal = _journal()
    inodes = (primary.stat().st_ino, journal.stat().st_ino)
    data = {"bot1": ["@notes/delete"], "bot2": ["@notes/edit"]}
    journal.write_text(json.dumps({"journal": 1, "record": data}), encoding="utf-8")
    primary.write_text("", encoding="utf-8")

    assert mate_approval_revocations.revoked("bot2") == ["@notes/edit"]
    assert primary.read_bytes() == b""
    mate_approval_revocations.record("bot1", ["@notes/send"], [])
    data["bot1"].append("@notes/send")
    assert json.loads(primary.read_bytes()) == data
    assert json.loads(journal.read_bytes()) == {"journal": 1, "record": data}
    assert (primary.stat().st_ino, journal.stat().st_ino) == inodes


def test_recovered_primary_is_repaired_before_rewriting_journal(monkeypatch) -> None:
    mate_approval_revocations.record("bot1", ["@notes/edit"], [])
    primary = Path(_revoked_record())
    journal = _journal()
    primary.write_bytes(b"{")
    rewrite = atomic_write.rewrite_in_place
    events = []

    def observe(path, text, **kwargs):
        events.append((path, json.loads(text)))
        rewrite(path, text, **kwargs)

    monkeypatch.setattr(atomic_write, "rewrite_in_place", observe)
    monkeypatch.setattr(atomic_write, "fsync_dir", lambda path: events.append(("fsync_dir", path)))
    mate_approval_revocations.record("bot1", ["@notes/send"], [])
    edited = {"bot1": ["@notes/edit", "@notes/send"]}
    assert events == [
        (primary, {"bot1": ["@notes/edit"]}),
        ("fsync_dir", primary.parent),
        (journal, {"journal": 1, "record": edited}),
        ("fsync_dir", primary.parent),
        (primary, edited),
        ("fsync_dir", primary.parent),
    ]


def test_normal_save_keeps_the_sealed_journal_current(monkeypatch) -> None:
    sandbox._materialize_mate_ledger()
    journal = _journal()
    inode = journal.stat().st_ino
    rewrite = atomic_write.rewrite_in_place
    snapshots = []

    def observe(path, text, **kwargs):
        if path == Path(_revoked_record()):
            snapshots.append(json.loads(journal.read_bytes()))
        rewrite(path, text, **kwargs)

    monkeypatch.setattr(atomic_write, "rewrite_in_place", observe)
    mate_approval_revocations.record("bot1", ["@notes/edit"], [])
    primary = json.loads(Path(_revoked_record()).read_bytes())
    assert snapshots == [{"journal": 1, "record": primary}]
    assert json.loads(journal.read_bytes()) == snapshots[0]
    assert journal.stat().st_ino == inode


def test_gateway_reads_latest_revocation_after_a_cut_off_save(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(member_records, "data_home", lambda: tmp_path / "a")
    mate_approval_revocations.record("bot1", ["@notes/send"], [])
    with monkeypatch.context() as other:
        other.setattr(member_records, "data_home", lambda: tmp_path / "b")
        mate_approval_revocations.record("bot2", ["@notes/edit"], [])
    Path(_revoked_record()).write_bytes(b"")
    assert mate_approval_revocations.revoked("bot2") == ["@notes/edit"]


def test_record_creates_only_the_primary_and_journal_under_mates() -> None:
    mate_approval_revocations.record("bot1", ["@notes/edit"], [])
    primary = Path(_revoked_record())
    assert {p for p in primary.parent.rglob("*") if p.is_file()} == {primary, _journal()}


def test_placeholder_cannot_recover_an_unreadable_primary() -> None:
    sandbox._materialize_mate_ledger()
    assert _journal().read_bytes() == b"{}\n"
    Path(_revoked_record()).write_bytes(b"{")
    with pytest.raises(mate_approval_revocations.RevocationsUnreadable):
        mate_approval_revocations.revoked("bot1")
