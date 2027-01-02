"""The file snapshot store: whole sides of the file changes a turn record cuts.

``dashboard/file_diff/blob_store.py`` keeps each stored side as one file named by
its id under the data home's ``file-snapshots``. These tests pin what its
readers rely on: a side of any size reads back byte-equal, equal sides are stored
once, the directory stays within its budget by evicting the least recently used
side, a removed side reads as expired, a queued capture is waited for, and no
store call runs on an event loop.
"""

from __future__ import annotations

import gc
import hashlib
import os
import random
import threading
import weakref
from pathlib import Path

import pytest

from kiro_crew.dashboard.file_diff import blob_store, fingerprint
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

_MB = 1024 * 1024


@pytest.fixture()
def store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "file-snapshots"
    monkeypatch.setattr(blob_store, "store_dir", lambda: root)
    monkeypatch.setattr(blob_store, "budget_bytes", lambda: 64 * _MB)
    yield root
    assert blob_store.wait_idle(30)


def _text(size: int, seed: str) -> str:
    line = f"{seed} line of a large file\n"
    return (line * (size // len(line) + 1))[:size]


@pytest.mark.parametrize("size", [1 * _MB, 30 * _MB])
def test_a_side_of_any_size_reads_back_byte_equal(store: Path, size: int) -> None:
    text = _text(size, f"s{size}")
    blob_id = blob_store.put_text(text)
    assert blob_id == hashlib.sha256(text.encode()).hexdigest()
    path = blob_store.open_blob(blob_id)
    assert path is not None and path.read_bytes() == text.encode()


@pytest.mark.parametrize("size", [1 * _MB, 30 * _MB])
def test_a_queued_capture_stores_its_transform_whole(store: Path, size: int) -> None:
    text = _text(size, "cap") + "SECRET"
    blob_id = blob_store.queue_captured_text(text, lambda t: t.replace("SECRET", "[R]"))
    assert blob_id == blob_store.captured_text_id(text)
    path = blob_store.open_blob(blob_id)
    assert path is not None
    assert path.read_bytes() == (text[:-6] + "[R]").encode()


@pytest.mark.parametrize("raw", [False, True])
def test_an_idle_worker_releases_the_captured_text_and_transform(
    store: Path, monkeypatch: pytest.MonkeyPatch, raw: bool
) -> None:
    class CapturedText(str):
        pass

    text = CapturedText("captured side")

    def transform(value: str, captured: str = text) -> str:
        assert value is captured
        return value.upper()

    text_ref, transform_ref = weakref.ref(text), weakref.ref(transform)
    monkeypatch.setattr(blob_store, "credential_pass_bypassed", lambda: raw)
    blob_id = blob_store.queue_captured_text(text, transform)
    assert blob_id is not None
    del text, transform
    assert blob_store.wait_idle(FALLBACK_TIMEOUT_SECS), "capture queue did not become idle"
    gc.collect()
    assert text_ref() is None
    assert transform_ref() is None
    assert (store / blob_id).read_text(encoding="utf-8") == (
        "captured side" if raw else "CAPTURED SIDE"
    )


def test_a_queued_capture_keeps_the_callers_redaction_verdict(store: Path) -> None:
    # The worker thread has no context of its own. A capture queued where the
    # credential pass stands down (the owner's switch off) stores the text as
    # written, without running the transform at all (no scan, no rewrite), under
    # an id distinct from the redacted capture of the same text.
    from kiro_crew.security import redaction_switch

    calls: list[int] = []

    def transform(text: str) -> str:
        calls.append(len(text))
        return text.replace("SECRET", "[R]")

    text = _text(_MB, "ctx") + "SECRET"
    with redaction_switch.owner_view():
        raw_id = blob_store.queue_captured_text(text, transform)
        assert raw_id == blob_store.captured_text_id(text)
        assert blob_store.put_captured_text(text, transform) == raw_id
    assert blob_store.wait_idle(30)
    assert calls == []
    redacted_id = blob_store.queue_captured_text(text, transform)
    assert raw_id != redacted_id == blob_store.captured_text_id(text, raw=False)
    raw_path = blob_store.open_blob(raw_id)
    redacted_path = blob_store.open_blob(redacted_id)
    assert raw_path is not None and raw_path.read_bytes() == text.encode()
    assert redacted_path is not None and redacted_path.read_bytes().endswith(b"[R]")


def test_a_redacted_capture_stays_redacted_when_the_setting_changes_before_it_runs(
    store: Path,
) -> None:
    # The verdict was "redact" when the side was captured. If the owner turns the
    # switch off before the store's thread runs the transform, the bytes stored
    # under that id must still be redacted, or the id would hold raw text.
    from kiro_crew.security import redact, redaction_switch
    from kiro_crew.testing.synthetic_credentials import github_classic

    secret = github_classic(seed=911)
    text = _text(_MB, "flip") + f"token {secret}\n"
    with redaction_switch.owner_view():  # the pass would stand down here
        blob_id = blob_store.put_captured_text(text, redact, raw=False)
    assert blob_id == blob_store.captured_text_id(text, raw=False)
    path = blob_store.open_blob(blob_id)
    assert path is not None
    stored = path.read_bytes()
    assert secret.encode() not in stored and b"[REDACTED" in stored


def test_a_file_is_copied_by_stream_under_its_sha(
    store: Path, tmp_path: Path, seeded_rng: random.Random
) -> None:
    src = tmp_path / "big.bin"
    data = seeded_rng.randbytes(3 * _MB)
    src.write_bytes(data)
    blob_id = blob_store.put_file(src)
    assert blob_id == hashlib.sha256(data).hexdigest()
    path = blob_store.open_blob(blob_id)
    assert path is not None and path.read_bytes() == data


def test_a_symlinked_source_is_refused(store: Path, tmp_path: Path) -> None:
    real = tmp_path / "real"
    real.write_text("x", encoding="utf-8")
    link = tmp_path / "link"
    # A file link needs a real symlink: listed in test/requires-real-symlinks.txt.
    link.symlink_to(real)
    assert blob_store.put_file(link) is None


def test_equal_sides_are_stored_once_and_transformed_once(store: Path) -> None:
    calls: list[int] = []

    def transform(text: str) -> str:
        calls.append(len(text))
        return text.upper()

    text = _text(_MB, "dup")
    first = blob_store.put_captured_text(text, transform)
    second = blob_store.put_captured_text(text, transform)
    assert first == second
    assert blob_store.put_text("same") == blob_store.put_text("same")
    assert calls == [len(text)]
    assert sorted(p.name for p in store.iterdir()) == sorted({first, blob_store.put_text("same")})


def test_the_least_recently_used_side_is_evicted_to_fit_the_budget(
    store: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(blob_store, "budget_bytes", lambda: 3 * _MB)
    a, b, c = (blob_store.put_text(_text(_MB, name)) for name in "abc")
    assert a and b and c
    # Use times are set, never waited for: a was read last, b is the oldest.
    os.utime(store / a, (3000, 3000))
    os.utime(store / b, (1000, 1000))
    os.utime(store / c, (2000, 2000))
    d = blob_store.put_text(_text(_MB, "d"))
    assert d is not None
    assert sorted(p.name for p in store.iterdir()) == sorted([a, c, d])
    assert sum(p.stat().st_size for p in store.iterdir()) <= 3 * _MB


def test_an_older_side_that_cannot_be_removed_never_costs_the_side_just_stored(
    store: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Windows refuses to delete a blob a reader holds open."""
    monkeypatch.setattr(blob_store, "budget_bytes", lambda: 3 * _MB)
    held = blob_store.put_text(_text(2 * _MB, "held"))
    assert held
    os.utime(store / held, (1000, 1000))
    real_unlink = os.unlink

    def refuse_held(path: object, *args: object, **kwargs: object) -> None:
        if Path(str(path)).name == held:
            raise PermissionError(13, "held open by a reader", str(path))
        real_unlink(path, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(blob_store.os, "unlink", refuse_held)
    newer = blob_store.put_text(_text(2 * _MB, "newer"))
    assert newer is not None
    assert blob_store.open_blob(newer) is not None
    assert sorted(p.name for p in store.iterdir()) == sorted([held, newer])


def test_reading_a_side_makes_it_the_last_to_go(store: Path) -> None:
    a, b = blob_store.put_text(_text(_MB, "a")), blob_store.put_text(_text(_MB, "b"))
    assert a and b
    os.utime(store / a, (1000, 1000))
    os.utime(store / b, (2000, 2000))
    assert blob_store.open_blob(a) is not None
    assert blob_store.prune(_MB + 1) == _MB
    assert [p.name for p in store.iterdir()] == [a]


def test_a_side_larger_than_the_whole_budget_is_not_stored(
    store: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(blob_store, "budget_bytes", lambda: _MB)
    assert blob_store.put_text(_text(2 * _MB, "big")) is None
    assert blob_store.queue_captured_text(_text(2 * _MB, "big"), str) is None
    assert [p for p in store.iterdir()] == []


def test_a_lowered_budget_removes_the_copies_it_no_longer_allows(
    store: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    kept = blob_store.put_text(_text(_MB, "kept"))
    assert kept is not None and (store / kept).exists()
    monkeypatch.setattr(blob_store, "budget_bytes", lambda: 0)  # the setting `0` keeps nothing

    assert blob_store.queue_captured_text(_text(10, "next"), str) is None

    assert [p for p in store.iterdir()] == []
    assert blob_store.open_blob(kept) is None


def test_a_zero_budget_serves_and_keeps_no_copy_even_without_a_new_capture(
    store: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    kept = blob_store.put_text(_text(_MB, "kept"))
    assert kept is not None and blob_store.open_blob(kept) is not None
    monkeypatch.setattr(blob_store, "budget_bytes", lambda: 0)

    assert blob_store.open_blob(kept) is None

    assert [p for p in store.iterdir()] == []


def test_a_zero_budget_clears_a_zero_byte_copy_too(
    store: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    empty, big = blob_store.put_text(""), blob_store.put_text(_text(_MB, "big"))
    assert empty is not None and big is not None
    monkeypatch.setattr(blob_store, "budget_bytes", lambda: 0)

    assert blob_store.open_blob(big) is None

    assert [p for p in store.iterdir()] == []


def test_a_copy_built_while_the_budget_drops_to_zero_is_not_kept(
    store: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def lowering(text: str) -> str:
        monkeypatch.setattr(blob_store, "budget_bytes", lambda: 0)  # the owner turns storage off
        return text

    assert blob_store.put_captured_text(_text(_MB, "building"), lowering) is None

    assert [p for p in store.iterdir()] == []


def test_a_copy_that_reads_a_zero_budget_clears_the_older_copies_too(
    store: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A capture queued before the owner set ``0`` leaves nothing on disk when it runs."""
    older = blob_store.put_text(_text(_MB, "older"))
    assert older is not None and (store / older).exists()

    def lowering(text: str) -> str:
        monkeypatch.setattr(blob_store, "budget_bytes", lambda: 0)
        return text

    # The budget it was queued under still allows it; the one it is published under is 0.
    assert blob_store.put_captured_text(_text(10, "queued"), lowering, budget=64 * _MB) is None

    assert [p for p in store.iterdir()] == []


@pytest.mark.parametrize("stored", [False, True])  # a new copy, or one already on disk
def test_a_queued_capture_that_meets_a_zero_budget_clears_the_store(
    store: Path, monkeypatch: pytest.MonkeyPatch, stored: bool
) -> None:
    """The worker passes the live budget; at ``0`` neither return path may skip the purge."""
    older = blob_store.put_text(_text(_MB, "older"))
    text = _text(10, "queued")
    if stored:
        assert blob_store.put_captured_text(text, str) is not None
    assert older is not None and len(list(store.iterdir())) == 1 + stored
    monkeypatch.setattr(blob_store, "budget_bytes", lambda: 0)

    assert blob_store.put_captured_text(text, str, budget=0) is None

    assert [p for p in store.iterdir()] == []


def test_a_capture_id_is_keyed_so_it_fingerprints_no_text(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(fingerprint, "_KEY", b"k" * 32)  # a fixed key: the id is known
    text = "password = hunter2\n"
    plain = hashlib.sha256(
        blob_store._CAPTURE_TAG + b"redacted\0" + text.encode("utf-8")
    ).hexdigest()

    one = blob_store.captured_text_id(text, raw=False)

    assert one == blob_store.captured_text_id(text, raw=False)  # stable inside the process
    assert one != plain  # and not a hash anyone can recompute from a guess


def test_a_removed_side_reads_as_expired(store: Path) -> None:
    blob_id = blob_store.put_text("gone soon")
    assert blob_id is not None
    (store / blob_id).unlink()
    assert blob_store.open_blob(blob_id) is None


def test_only_a_plain_file_named_by_an_id_is_served(store: Path, tmp_path: Path) -> None:
    assert blob_store.open_blob("../etc/passwd") is None
    assert blob_store.open_blob("A" * 64) is None
    store.mkdir(parents=True, exist_ok=True)
    outside = tmp_path / "outside"
    outside.write_text("not a blob", encoding="utf-8")
    linked = "a" * 64
    # A file link needs a real symlink: listed in test/requires-real-symlinks.txt.
    (store / linked).symlink_to(outside)
    assert blob_store.open_blob(linked) is None
    aliased = "b" * 64
    os.link(outside, store / aliased)
    assert blob_store.open_blob(aliased) is None


def test_a_queued_capture_is_waited_for_and_a_full_queue_refuses(
    store: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(blob_store, "MAX_QUEUED_BYTES", 2 * _MB)
    release = threading.Event()

    def held(text: str) -> str:
        assert release.wait(30)
        return text

    first = blob_store.queue_captured_text(_text(_MB + 10, "first"), held)
    assert first is not None
    assert blob_store.queue_captured_text(_text(_MB, "second"), str) is None
    assert blob_store.open_blob(first, wait=0) is None
    release.set()
    path = blob_store.open_blob(first, wait=30)
    assert path is not None and path.stat().st_size == _MB + 10


@pytest.mark.asyncio
async def test_no_store_call_runs_on_the_event_loop(store: Path) -> None:
    for call in (
        lambda: blob_store.put_text("x"),
        lambda: blob_store.queue_captured_text("x", str),
        lambda: blob_store.open_blob("a" * 64),
        lambda: blob_store.prune(),
    ):
        with pytest.raises(RuntimeError, match="off the event loop"):
            call()


def test_a_crashed_writes_temp_file_is_cleared_by_a_prune(store: Path) -> None:
    store.mkdir(parents=True, exist_ok=True)
    stale = store / ".tmp-crashed"
    stale.write_bytes(b"half")
    os.utime(stale, (1000, 1000))
    fresh = store / ".tmp-writing"
    fresh.write_bytes(b"half")
    blob_store.prune()
    assert not stale.exists() and fresh.exists()
