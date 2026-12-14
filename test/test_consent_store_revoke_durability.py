"""A revoke in each owner consent store is on disk before it returns.

Each store is rewritten by one writer, for grants and revokes alike. The file and
the folder entry that names it are both synced before the revoke is answered, so a
power loss right after cannot bring the revoked grant back at the next start.
"""

from __future__ import annotations

import os
import stat
import sys
from pathlib import Path

import pytest

from kiro_crew import aws_consent, platform_compat, skill_trust
from kiro_crew.dashboard import chat_tag_grants, token_secret
from kiro_crew.mcp_gateway import launch_approval


def _record_syncs(monkeypatch) -> list[tuple[bool, int, int]]:
    real_fsync = os.fsync
    synced: list[tuple[bool, int, int]] = []

    def _fsync(fd: int) -> None:
        st = os.fstat(fd)
        synced.append((stat.S_ISDIR(st.st_mode), st.st_dev, st.st_ino))
        real_fsync(fd)

    monkeypatch.setattr(os, "fsync", _fsync)
    return synced


def _assert_store_and_folder_synced(synced: list[tuple[bool, int, int]], store: Path) -> None:
    written, folder = store.stat(), store.parent.stat()
    assert (False, written.st_dev, written.st_ino) in synced
    if not platform_compat.IS_WINDOWS:  # Windows has no directory to sync.
        assert (True, folder.st_dev, folder.st_ino) in synced


def test_an_aws_consent_revoke_is_on_disk_when_it_returns(tmp_path, monkeypatch):
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    aws_consent.record_grant(
        aws_consent.SERVICE_POLLY,
        profile="",
        region="us-east-1",
        account="1234",
        arn="arn:aws:iam::1234:user/x",
        granted_at="2026-08-21T00:00:00+00:00",
    )
    synced = _record_syncs(monkeypatch)
    assert aws_consent.revoke(aws_consent.SERVICE_POLLY) is True
    assert aws_consent.read_grant(aws_consent.SERVICE_POLLY) is None
    _assert_store_and_folder_synced(synced, aws_consent.aws_consent_path())


@pytest.mark.skipif(
    not skill_trust.project_skill_traversal_supported(),
    reason="project skills require no-follow directory-descriptor traversal",
)
def test_a_project_skill_trust_revoke_is_on_disk_when_it_returns(tmp_path, monkeypatch):
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(skill_trust, "_cache", None)
    project = tmp_path / "proj"
    (project / ".kiro" / "skills").mkdir(parents=True)
    skill_trust.grant_project_trust(project)
    synced = _record_syncs(monkeypatch)
    assert skill_trust.revoke_project_trust(project) is True
    assert skill_trust.is_project_trusted(project) is False
    _assert_store_and_folder_synced(synced, skill_trust.store_path())


def test_an_mcp_launch_approval_revoke_is_on_disk_when_it_returns(tmp_path, monkeypatch):
    store = tmp_path / "launch-approvals" / "approvals.json"
    launch = launch_approval.ResolvedLaunch(
        launch_approval.launch_fingerprint(sys.executable, ["serve"], {}),
        sys.executable,
        ("serve",),
        frozenset({launch_approval.env_fingerprint({})}),
    )
    launch_approval.approve({"srv": [launch]}, path=store)
    synced = _record_syncs(monkeypatch)
    assert launch_approval.revoke(["srv"], path=store).approved
    assert not launch_approval.load_approvals(store).approved
    _assert_store_and_folder_synced(synced, store)


def test_a_chat_tag_grant_revoke_is_on_disk_when_it_returns(tmp_path, monkeypatch):
    monkeypatch.setattr(chat_tag_grants, "config_dir", lambda: tmp_path)
    monkeypatch.setattr(token_secret, "_get_secret", lambda: b"test-signing-key")
    monkeypatch.setattr(chat_tag_grants, "_cache", None)
    monkeypatch.setattr(chat_tag_grants, "_degraded", None)
    chat_tag_grants.mint_grant("aaaaaaaaaaaa", policy="add-only", status=False)
    assert chat_tag_grants.has_grant_row("aaaaaaaaaaaa")
    synced = _record_syncs(monkeypatch)
    chat_tag_grants.revoke_grant("aaaaaaaaaaaa")
    assert not chat_tag_grants.has_grant_row("aaaaaaaaaaaa")
    _assert_store_and_folder_synced(synced, chat_tag_grants._store_path())
