"""Removing a teammate or revoking an SSM invite is on disk, folder entry too, once it returns.

Each test counts ``os.fsync`` by the identity of the synced file or folder, so a
write that returns before its data and its rename are durable is caught.
"""

from __future__ import annotations

import os
import stat
from pathlib import Path
from typing import Iterator

import pytest

from kiro_crew import platform_compat
from kiro_crew.dashboard import tailnet_live_allowlist
from kiro_crew.shared_crew import access_set, ssm_invites
from kiro_crew.shared_crew import tailscale_invite_store as store


@pytest.fixture
def stores(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[None]:
    monkeypatch.setattr(store, "root", lambda: tmp_path / "tailscale")
    monkeypatch.setattr(ssm_invites, "root", lambda: tmp_path / "ssm")
    tailnet_live_allowlist.reset_for_tests()
    access_set.reset_for_tests()
    yield
    tailnet_live_allowlist.reset_for_tests()
    access_set.reset_for_tests()


def _count_syncs(monkeypatch: pytest.MonkeyPatch) -> list[tuple[bool, int, int]]:
    real_fsync = os.fsync
    synced: list[tuple[bool, int, int]] = []

    def _fsync(fd: int) -> None:
        st = os.fstat(fd)
        synced.append((stat.S_ISDIR(st.st_mode), st.st_dev, st.st_ino))
        real_fsync(fd)

    monkeypatch.setattr(os, "fsync", _fsync)
    return synced


def _assert_on_disk(synced: list[tuple[bool, int, int]], path: Path) -> None:
    written, folder = path.stat(), path.parent.stat()
    assert (False, written.st_dev, written.st_ino) in synced
    if not platform_compat.IS_WINDOWS:  # Windows has no directory to sync.
        assert (True, folder.st_dev, folder.st_ino) in synced


def test_a_revoked_ssm_invite_is_on_disk_when_revoke_returns(
    stores: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    invite_id, credential = ssm_invites.create("guest")
    synced = _count_syncs(monkeypatch)
    assert ssm_invites.revoke(invite_id) is True
    _assert_on_disk(synced, ssm_invites.root() / ssm_invites.STATE_FILE)
    assert ssm_invites.verify(credential) is None


def test_a_login_dropped_from_the_seed_is_on_disk_when_the_drop_returns(
    stores: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    access_set.install(("ann@example.com",), owner_login="owner@example.com")
    synced = _count_syncs(monkeypatch)
    access_set.drop_from_seed("ann@example.com")
    _assert_on_disk(synced, store.root() / access_set.ACCESS_FILE)
    assert access_set.view()["seeded"] == []


def test_a_removed_member_is_on_disk_when_the_state_save_returns(
    stores: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    store.update_state(lambda s: s["members"].update(u1={"login": "ann@example.com"}))
    synced = _count_syncs(monkeypatch)
    store.update_state(lambda s: s["members"]["u1"].update(removed=True))
    _assert_on_disk(synced, store.root() / store.STATE_FILE)
    assert store.load_state()["members"]["u1"]["removed"] is True
