"""Gateway state writers never follow a link planted at a temp name.

Four writers publish state by writing a temp file beside the state file and
renaming it over the state name: the revoked-nonce store (logout), the token
revocation counter (``kirocrew logout``), workflow run checkpoints and the local
memory index (its ``current`` pointer). Those folders are
ones a sandboxed shell can write, so it can plant a symlink at a temp name the
writer would use. Each case here plants one at the writer's old fixed temp name,
pointing at a stand-in for a secret, and checks the write leaves that target
unchanged and publishes a regular file. Each legitimate use is pinned beside it.
"""

from __future__ import annotations

import json
import os
import stat
import sys
import time
from pathlib import Path

import pytest
from windows_sim import replace_sharing_violation

import kiro_crew.config.loader as loader
import kiro_crew.dashboard.revocation_gen as rg
from kiro_crew import atomic_write as aw
from kiro_crew import platform_compat
from kiro_crew.dashboard.token_auth_tokens import RevokedNonceStore
from kiro_crew.memory_index import local as local_mod
from kiro_crew.memory_index.contract import EmbeddingSpace, StoreRef
from kiro_crew.memory_index.local import LocalIndex
from kiro_crew.workflows.store import WorkflowRunStore

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="plants POSIX symlinks")

_SECRET = b"VAULT-CONTENTS-MUST-SURVIVE"


def _plant(link: Path, tmp_path: Path) -> Path:
    """Plant *link* as a symlink to a stand-in secret outside the folder; return the secret."""
    secret = tmp_path / "elsewhere" / "vault.enc"
    secret.parent.mkdir(parents=True, exist_ok=True)
    secret.write_bytes(_SECRET)
    link.parent.mkdir(parents=True, exist_ok=True)
    os.symlink(secret, link)
    return secret


def _assert_untouched(secret: Path, state: Path) -> None:
    assert secret.read_bytes() == _SECRET
    assert stat.S_ISREG(os.lstat(state).st_mode), f"{state.name} is not a regular file"


# -- revoked-nonce store (logout) ------------------------------------------


def test_logout_does_not_write_through_a_link_at_the_nonce_store_temp(tmp_path: Path) -> None:
    state = tmp_path / "home" / "revoked_nonces.json"
    secret = _plant(state.with_name(state.name + ".tmp"), tmp_path)

    assert RevokedNonceStore(state).revoke("nonce-a", time.time() + 3600) is True

    _assert_untouched(secret, state)


def test_a_logout_nonce_persists_and_survives_a_restart(tmp_path: Path) -> None:
    state = tmp_path / "home" / "revoked_nonces.json"

    assert RevokedNonceStore(state).revoke("nonce-b", time.time() + 3600) is True

    assert stat.S_IMODE(os.stat(state).st_mode) == 0o600
    assert RevokedNonceStore(state).is_revoked("nonce-b") is True


# -- revocation counter (kirocrew logout) ----------------------------------


@pytest.fixture
def counter_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(loader, "config_dir", lambda: home)
    monkeypatch.setattr(rg, "_gen", None)
    monkeypatch.setattr(rg, "_written", None)
    return home


def test_a_gen_bump_does_not_write_through_a_link_at_the_counter_temp(
    counter_home: Path, tmp_path: Path
) -> None:
    state = counter_home / rg._REVOCATION_FILE
    secret = _plant(state.with_name(state.name + ".tmp"), tmp_path)

    assert rg.bump_revocation_gen() == 1

    _assert_untouched(secret, state)


def test_a_gen_bump_persists_and_is_read_back(counter_home: Path, monkeypatch) -> None:
    assert rg.bump_revocation_gen() == 1
    assert rg.bump_revocation_gen() == 2

    monkeypatch.setattr(rg, "_gen", None)
    monkeypatch.setattr(rg, "_written", None)
    assert (counter_home / rg._REVOCATION_FILE).read_text(encoding="utf-8") == "2"
    assert rg.current_revocation_gen_or_none() == 2


# -- workflow run checkpoints ----------------------------------------------


def test_a_checkpoint_does_not_write_through_a_link_at_the_run_temp(tmp_path: Path) -> None:
    store = WorkflowRunStore(base_dir=tmp_path / "workflows")
    state = store.runs_dir / "wf_000201.json"
    secret = _plant(state.with_suffix(".json.tmp"), tmp_path)

    store.save("wf_000201", {"run_id": "wf_000201", "status": "done"})

    _assert_untouched(secret, state)
    assert json.loads(state.read_text(encoding="utf-8"))["status"] == "done"


def test_a_checkpoint_lands_owner_only(tmp_path: Path) -> None:
    store = WorkflowRunStore(base_dir=tmp_path / "workflows")

    store.save("wf_000202", {"run_id": "wf_000202", "status": "running"})

    state = store.runs_dir / "wf_000202.json"
    assert stat.S_IMODE(os.stat(state).st_mode) == 0o600
    assert store.load_all()[0]["status"] == "running"
    assert [p.name for p in store.runs_dir.iterdir()] == ["wf_000202.json"]


def test_a_checkpoint_on_the_event_loop_does_not_flush_to_disk(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Checkpoints run on the gateway's event loop; a flush there stalls chat turns.
    from kiro_crew.workflows import store as store_mod

    monkeypatch.setattr(store_mod, "on_event_loop", lambda: True)
    flushed: list[int] = []
    monkeypatch.setattr(aw.os, "fsync", flushed.append)
    store = WorkflowRunStore(base_dir=tmp_path / "workflows")
    state = store.runs_dir / "wf_000203.json"
    secret = _plant(state.with_suffix(".json.tmp"), tmp_path)

    store.save("wf_000203", {"run_id": "wf_000203", "status": "running"})

    assert flushed == []
    _assert_untouched(secret, state)
    assert stat.S_IMODE(os.stat(state).st_mode) == 0o600


def test_a_checkpoint_survives_a_windows_scanner_hold(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    monkeypatch.setattr(aw, "_REPLACE_BACKOFF_SECONDS", 0)
    store = WorkflowRunStore(base_dir=tmp_path / "workflows")

    with replace_sharing_violation(match="wf_000203.json", times=2) as sim:
        store.save("wf_000203", {"run_id": "wf_000203", "status": "done"})

    assert sim["n"] == 3
    state = store.runs_dir / "wf_000203.json"
    assert json.loads(state.read_text(encoding="utf-8"))["status"] == "done"
    assert [p.name for p in store.runs_dir.iterdir()] == ["wf_000203.json"]


# -- local memory index ----------------------------------------------------


class _FakeVectors:
    """Stands in for ``usearch.index.Index``: ``save`` writes BY NAME, as usearch does."""

    def __init__(self, **_kwargs: object) -> None:
        pass

    @staticmethod
    def restore(_path: str, view: bool = False) -> "_FakeVectors":
        return _FakeVectors()

    def save(self, path: str) -> None:
        with open(path, "wb") as handle:
            handle.write(b"FAKE-VECTORS")

    def __len__(self) -> int:
        return 0


@pytest.fixture
def index_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(local_mod, "_usearch", lambda: _FakeVectors)
    return tmp_path / "index"


def _open(root: Path) -> LocalIndex:
    index = LocalIndex()
    index.open(StoreRef("s", str(root)), EmbeddingSpace("s", 2), {})
    return index


def test_an_index_open_does_not_write_through_a_link_at_the_pointer_temp(
    index_root: Path, tmp_path: Path
) -> None:
    secret = _plant(index_root / "current.partial", tmp_path)

    _open(index_root).close()

    _assert_untouched(secret, index_root / "current")


def test_an_index_open_writes_the_pointer_and_reopens_the_same_generation(
    index_root: Path,
) -> None:
    first = _open(index_root)
    gen_path = first._gen.path if first._gen is not None else None
    first.close()

    assert gen_path is not None
    assert (index_root / "current").read_text(encoding="utf-8") == gen_path.name
    assert (gen_path / "vectors.usearch").read_bytes() == b"FAKE-VECTORS"
    second = _open(index_root)
    try:
        assert second._gen is not None and second._gen.path == gen_path
    finally:
        second.close()
    assert sorted(p.name for p in index_root.iterdir()) == ["current", gen_path.name]
