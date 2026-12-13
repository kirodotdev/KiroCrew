"""A logout survives a brief hold on the revoked-nonce file, and a failed write leaves no temp file.

On Windows a scanner or indexer holding the state file makes the final rename raise
``PermissionError``. ``RevokedNonceStore._persist`` renames through ``replace_with_retry`` so a
short hold is ridden out. When the rename still fails the nonce stays in memory, ``_persist``
reports it as not stored, and the temp file that held the denylist is removed.

The fakes sit on the modules' own ``os`` and ``time`` names, so no other thread in the worker sees
a patched stdlib.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

import pytest

from kiro_crew import atomic_write, platform_compat
from kiro_crew.dashboard import token_auth_tokens
from kiro_crew.dashboard.token_auth_tokens import RevokedNonceStore


class _Seam:
    """Delegates every attribute to *real* except the ones named in *over*."""

    def __init__(self, real, **over):
        self._real = real
        self._over = over

    def __getattr__(self, name):
        return self._over.get(name, getattr(self._real, name))


@pytest.fixture
def windows_rename(monkeypatch):
    """Pretend to be Windows for the retry gate; no real sleeping, no owner-only DACL call.

    Returns a setter for the rename the retry helper calls.
    """
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    monkeypatch.setattr(platform_compat, "restrict_to_owner", lambda _path: None)
    monkeypatch.setattr(atomic_write, "time", _Seam(time, sleep=lambda _s: None))

    def set_replace(fake):
        # Both modules, so the fake is reached whichever one performs the rename.
        for module in (atomic_write, token_auth_tokens):
            monkeypatch.setattr(module, "os", _Seam(os, replace=fake))

    return set_replace


def _held(_src, dst):
    raise PermissionError(13, "held by a scanner", str(dst))


def _store(tmp_path, path_type=Path):
    path = path_type(tmp_path) / "revoked.json"
    return RevokedNonceStore(state_path=path), path


def test_persist_rides_out_a_transient_sharing_violation(tmp_path, windows_rename):
    store, path = _store(tmp_path)
    calls = []

    def flaky(src, dst):
        calls.append(1)
        if len(calls) == 1:
            _held(src, dst)
        os.replace(src, dst)

    windows_rename(flaky)

    assert store.revoke("n1", time.time() + 60) is True
    assert len(calls) == 2
    assert [e["nonce"] for e in json.loads(path.read_text())["revoked_nonces"]] == ["n1"]
    assert not path.with_suffix(".json.tmp").exists()


def test_persist_failure_keeps_nonce_in_memory_and_removes_temp_file(tmp_path, windows_rename):
    store, path = _store(tmp_path)
    windows_rename(_held)

    assert store.revoke("n1", time.time() + 60) is False
    assert store.is_revoked("n1") is True
    assert not path.exists()
    assert not path.with_suffix(".json.tmp").exists()


def test_unlink_failure_does_not_mask_the_persist_failure(tmp_path, windows_rename):
    class HeldPath(type(Path())):
        def unlink(self, missing_ok=False):
            raise PermissionError(13, "tmp held too", str(self))

    store, _path = _store(tmp_path, HeldPath)
    windows_rename(_held)

    assert store.revoke("n1", time.time() + 60) is False
    assert store.is_revoked("n1") is True
