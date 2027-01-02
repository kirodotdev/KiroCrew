"""The WeCom server's file store, in its own memory: caps, age and order out."""

from __future__ import annotations

import pytest

from kirocrew_channel_wecom.store import KEEP_S, MemoryStore, StoreError


def test_the_store_caps_each_file_and_pushes_the_oldest_out() -> None:
    clock = [100.0]
    store = MemoryStore(per_file=10, total=15, now=lambda: clock[0])
    store.put("m1-0", b"0123456789", {"conversation": "u:alice", "name": "a.txt"})
    with pytest.raises(StoreError, match="larger than 10"):
        store.put("m2-0", b"x" * 11, {})
    meta, data = store.get("m1-0") or ({}, b"")
    assert data == b"0123456789" and meta["conversation"] == "u:alice"
    # Past the total, the oldest file goes first to make room.
    store.put("m3-0", b"y" * 6, {})
    assert store.get("m1-0") is None and store.get("m3-0") is not None
    assert store.used() == 6


def test_a_file_is_gone_24_hours_after_it_arrived() -> None:
    clock = [100.0]
    store = MemoryStore(per_file=10, now=lambda: clock[0])
    store.put("m1-0", b"abc", {})
    clock[0] += KEEP_S + 1
    assert store.get("m1-0") is None and store.used() == 0


def test_a_file_larger_than_the_whole_store_is_refused_and_evicts_nothing() -> None:
    store = MemoryStore(per_file=20, total=10, now=lambda: 100.0)
    store.put("m1-0", b"abc", {})
    with pytest.raises(StoreError, match="larger than 10"):
        store.put("m2-0", b"x" * 11, {})
    assert store.get("m1-0") is not None


def test_the_store_says_when_its_oldest_file_is_due() -> None:
    clock = [100.0]
    store = MemoryStore(per_file=10, now=lambda: clock[0])
    assert store.seconds_left() is None
    store.put("m1-0", b"abc", {})
    clock[0] += 60
    store.put("m2-0", b"def", {})
    assert store.seconds_left() == KEEP_S - 60
    # An idle server expires it at that time, without a read: the bytes are released.
    clock[0] += KEEP_S - 60
    store.expire()
    assert store.used() == 3 and store.get("m1-0") is None
