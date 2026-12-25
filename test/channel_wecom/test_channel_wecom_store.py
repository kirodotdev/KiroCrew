"""The WeCom server's file store: its per-file and total caps, and what it hands out."""

from __future__ import annotations

from pathlib import Path

import pytest

from kirocrew_channel_wecom.store import MediaStore, StoreError


def test_the_store_caps_each_file_and_the_whole(tmp_path: Path) -> None:
    store = MediaStore(tmp_path / "media", per_file=10, total=15, now=lambda: 100.0)
    store.put("m1-0", b"0123456789", {"conversation": "u:alice", "name": "a.txt"})
    with pytest.raises(StoreError, match="larger than 10"):
        store.put("m2-0", b"x" * 11, {})
    with pytest.raises(StoreError, match="full"):
        store.put("m3-0", b"x" * 6, {})
    meta, data = store.get("m1-0") or ({}, b"")
    assert data == b"0123456789" and meta["conversation"] == "u:alice"


def test_an_id_never_names_a_path_and_an_old_file_is_gone(tmp_path: Path) -> None:
    clock = [100.0]
    store = MediaStore(tmp_path / "media", per_file=10, keep_s=50, now=lambda: clock[0])
    store.put("../../etc/x", b"data", {})
    assert sorted(p.parent for p in (tmp_path / "media").iterdir()) == [tmp_path / "media"] * 2
    clock[0] = 151.0
    assert store.get("../../etc/x") is None
    store.sweep()
    assert list((tmp_path / "media").iterdir()) == []


def test_a_sweep_removes_what_a_crash_left(tmp_path: Path) -> None:
    folder = tmp_path / "media"
    store = MediaStore(folder, per_file=10, now=lambda: 100.0)
    store.put("m1-0", b"kept", {})
    # A payload whose record a crash never wrote, and a staged half.
    (folder / "deadbeef.bin").write_bytes(b"orphan")
    (folder / "deadbeef.bin.0123.part").write_bytes(b"half")
    store.sweep()
    assert sorted(p.suffix for p in folder.iterdir()) == [".bin", ".json"]
    assert store.get("m1-0") is not None
