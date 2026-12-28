"""A linked artifact saved while another program holds its file (writer: busy) stays linked."""

from __future__ import annotations

import json
import logging
import os
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from kiro_crew import artifacts_source_link as source_link
from kiro_crew import hooks
from kiro_crew.artifacts import ArtifactStore


class _Holder:
    """Answers ``"busy"`` from the writer engine while ``held``, else writes."""

    def __init__(self, real) -> None:
        self.real = real
        self.held = False

    def __call__(self, raw, content, within_root=None, **kwargs):
        if self.held:
            return "busy"
        return self.real(raw, content, within_root=within_root, **kwargs)


@pytest.fixture
def holder(monkeypatch) -> _Holder:
    fake = _Holder(hooks._pinned_replace)
    monkeypatch.setattr(hooks, "_pinned_replace", fake)
    return fake


def _age(path: Path, seconds: float = 100) -> None:
    """Back-date *path*'s write time so its stamp is settled (older than a FAT tick)."""
    old = time.time_ns() - int(seconds * 1e9)
    os.utime(path, ns=(old, old))


@pytest.fixture
def linked(tmp_path: Path) -> tuple[ArtifactStore, Path]:
    """A store rooted in ``tmp_path``, whose data home allows a file beside it."""
    store = ArtifactStore(root=tmp_path / "artifacts")
    src = tmp_path / "proj" / "doc.md"
    src.parent.mkdir(parents=True)
    src.write_text("# original", encoding="utf-8")
    _age(src)
    art = store.create(name="doc", content="# original", slug="doc", source_path=str(src))
    assert art.source_copy_only is False
    return store, src


def test_a_held_save_keeps_the_link_and_the_next_save_mirrors(linked, holder, caplog) -> None:
    store, src = linked
    holder.held = True
    with caplog.at_level(logging.INFO, logger="kiro_crew.artifacts"):
        art = store.update("doc", content="# edited while held\n")
    assert art.source_copy_only is False
    assert art.source_mirror_pending != ""
    assert src.read_text(encoding="utf-8") == "# original"
    assert "refused by the descriptor-pinned write gate" not in caplog.text
    assert "source_copy_only" not in caplog.text
    # The save is served while the file is held, and a fresh store still tracks it.
    assert store.get("doc").content == "# edited while held\n"
    fresh = ArtifactStore(root=store.root)
    assert fresh.get("doc").source_copy_only is False
    assert fresh.get("doc").source_mirror_pending != ""

    holder.held = False
    art = store.update("doc", content="# second save\n")
    assert src.read_text(encoding="utf-8") == "# second save\n"
    assert art.source_copy_only is False
    assert art.source_mirror_pending == ""
    assert ArtifactStore(root=store.root).get("doc").source_mirror_pending == ""
    # The file is live again: an outside edit shows in the artifact.
    src.write_text("# edited outside", encoding="utf-8")
    assert store.get("doc").content == "# edited outside"


def test_a_read_after_the_hold_ends_writes_the_pending_save(linked, holder) -> None:
    store, src = linked
    holder.held = True
    store.update("doc", content="# edited while held\n")
    # Still held: the read retries, keeps the save pending and serves it.
    art = store.get("doc")
    assert art.content == "# edited while held\n"
    assert art.source_mirror_pending != ""

    holder.held = False
    art = store.get("doc")
    assert art.content == "# edited while held\n"
    assert art.source_mirror_pending == ""
    assert src.read_text(encoding="utf-8") == "# edited while held\n"
    fresh = ArtifactStore(root=store.root)
    assert fresh.get("doc").source_mirror_pending == ""
    src.write_text("# edited outside", encoding="utf-8")
    assert fresh.get("doc").content == "# edited outside"


def test_a_read_retry_mirrors_the_exact_save_with_a_bounded_write(linked, holder) -> None:
    store, src = linked
    holder.held = True
    store.update("doc", content="# crlf\r\nline\r\n")
    assert store.get("doc").content == "# crlf\r\nline\r\n"  # still held
    holder.held, real, seen = False, holder.real, {}
    holder.real = lambda raw, content, **kw: seen.update(kw) or real(raw, content, **kw)
    store.get("doc")
    assert src.read_bytes() == b"# crlf\r\nline\r\n"
    assert seen["max_bytes"] is not None


def _left_by_the_old_writer(store: ArtifactStore, saved: str) -> None:
    """Make the held save one a store that did not yet write text as given left.

    That store wrote each "\\n" as "\\r\\n" on Windows, and put no as-given mark
    beside the stamp.
    """
    adir = store.root / "doc"
    (adir / "current.html").write_bytes(saved.replace("\n", "\r\n").encode("utf-8"))
    meta = json.loads((adir / "meta.json").read_text(encoding="utf-8"))
    assert meta["source_mirror_pending"]
    meta.pop("source_mirror_pending_as_given", None)
    (adir / "meta.json").write_text(json.dumps(meta), encoding="utf-8")


def _record(store: ArtifactStore) -> dict:
    return json.loads((store.root / "doc" / "meta.json").read_text(encoding="utf-8"))


def _make_versions_unwritable(store: ArtifactStore, monkeypatch) -> None:
    """Refuse a write into versions/, through the text writer and the byte copy alike."""
    for name in ("_write_text", "_write_bytes"):
        real = getattr(store, name)

        def _refuse(path: Path, data, real=real) -> None:
            if path.parent.name == "versions":
                raise OSError("versions/ is not writable")
            real(path, data)

        monkeypatch.setattr(store, name, _refuse)


_CR_SAVES = pytest.mark.parametrize(
    "saved",
    [
        pytest.param("# crlf\r\nline\r\n", id="crlf"),
        pytest.param("# mixed\r\nline\n", id="mixed"),
    ],
)


@pytest.mark.parametrize(
    "saved",
    [
        pytest.param("# crlf\r\nline\r\n", id="crlf"),
        pytest.param("# lf\nline\n", id="lf"),
        pytest.param("# mixed\r\nline\n", id="mixed"),
    ],
)
@pytest.mark.parametrize("writer", ["as-given", "old-windows"])
@pytest.mark.parametrize("retry", ["read", "snapshot"])
def test_a_held_save_on_windows_mirrors_the_text_saved(
    linked, holder, monkeypatch, retry, writer, saved
) -> None:
    store, src = linked
    monkeypatch.setattr("os.linesep", "\r\n")
    holder.held = True
    store.update("doc", content=saved)
    adir = store.root / "doc"
    if writer == "old-windows":
        _left_by_the_old_writer(store, saved)
    held = store.get("doc")
    assert held.content == saved  # still held: served as saved
    assert "source_mirror_pending_as_given" not in held.to_dict()
    holder.held = False
    if retry == "read":
        store.get("doc")
    else:
        store.update("doc", snapshot=True)
    assert src.read_bytes() == saved.encode("utf-8")
    assert "source_mirror_pending_as_given" not in (adir / "meta.json").read_text(encoding="utf-8")


@_CR_SAVES
def test_a_failed_snapshot_of_an_old_held_save_keeps_its_line_endings(
    linked, holder, monkeypatch, saved
) -> None:
    store, src = linked
    monkeypatch.setattr("os.linesep", "\r\n")
    holder.held = True
    store.update("doc", content=saved)
    _left_by_the_old_writer(store, saved)
    _make_versions_unwritable(store, monkeypatch)
    with pytest.raises(OSError, match="not writable"):
        store.update("doc", snapshot=True)
    assert store.get("doc").content == saved  # still held: served as saved
    holder.held = False
    store.get("doc")
    assert src.read_bytes() == saved.encode("utf-8")


@_CR_SAVES
@pytest.mark.parametrize("fails", ["record", "version"])
def test_a_failed_save_over_an_old_held_save_keeps_its_line_endings(
    linked, holder, monkeypatch, fails, saved
) -> None:
    store, src = linked
    monkeypatch.setattr("os.linesep", "\r\n")
    holder.held = True
    store.update("doc", content="# the old save\r\n")
    _left_by_the_old_writer(store, "# the old save\r\n")
    if fails == "record":
        real_write_meta = ArtifactStore._write_meta

        def _refuse_the_save_record(self, art):
            # The token rotation before the content write carries no content.
            if art.content is not None:
                raise OSError("meta.json is not writable")
            real_write_meta(self, art)

        monkeypatch.setattr(ArtifactStore, "_write_meta", _refuse_the_save_record)
    else:
        _make_versions_unwritable(store, monkeypatch)
    with pytest.raises(OSError, match="not writable"):
        store.update("doc", content=saved, snapshot=fails == "version")
    if fails == "record":
        monkeypatch.setattr(ArtifactStore, "_write_meta", real_write_meta)
    assert store.get("doc").content == saved  # still held: served as saved
    holder.held = False
    store.get("doc")
    assert src.read_bytes() == saved.encode("utf-8")


@_CR_SAVES
def test_a_save_over_an_old_held_save_is_stored_the_old_way(
    linked, holder, monkeypatch, saved
) -> None:
    store, src = linked
    monkeypatch.setattr("os.linesep", "\r\n")
    holder.held = True
    store.update("doc", content="# the old save\r\n")
    _left_by_the_old_writer(store, "# the old save\r\n")
    store.update("doc", content=saved)
    # Still held, and the record still says the old way: so are the bytes.
    assert _record(store)["source_mirror_pending"]
    assert "source_mirror_pending_as_given" not in _record(store)
    current = store.root / "doc" / "current.html"
    assert current.read_bytes() == saved.replace("\n", "\r\n").encode("utf-8")
    assert store.get("doc").content == saved
    holder.held = False
    art = store.update("doc", snapshot=True)
    assert src.read_bytes() == saved.encode("utf-8")
    # The version reads back as any snapshot of the save does: one break per line.
    assert store.get("doc", version=art.version).content == saved.replace("\r\n", "\n")
    # And the file, which now holds the save, matches it.
    assert store.get("doc").live_dirty is False


@_CR_SAVES
def test_a_save_this_store_holds_is_marked_beside_its_bytes_as_given(
    linked, holder, monkeypatch, saved
) -> None:
    store, src = linked
    monkeypatch.setattr("os.linesep", "\r\n")
    holder.held = True
    store.update("doc", content=saved)
    current = store.root / "doc" / "current.html"

    def _marked_beside_the_save() -> None:
        assert _record(store)["source_mirror_pending"]
        assert _record(store)["source_mirror_pending_as_given"] is True
        assert current.read_bytes() == saved.encode("utf-8")

    _marked_beside_the_save()
    _make_versions_unwritable(store, monkeypatch)
    with pytest.raises(OSError, match="not writable"):
        store.update("doc", snapshot=True)
    _marked_beside_the_save()
    assert store.get("doc").content == saved
    holder.held = False
    store.get("doc")
    assert src.read_bytes() == saved.encode("utf-8")


@_CR_SAVES
def test_a_failed_draft_rescue_over_an_old_held_save_keeps_its_line_endings(
    linked, holder, monkeypatch, saved
) -> None:
    store, src = linked
    monkeypatch.setattr("os.linesep", "\r\n")
    holder.held = True
    store.update("doc", content="")
    _left_by_the_old_writer(store, "")
    real_write_meta = ArtifactStore._write_meta

    def _refuse_the_draft_record(self, art):
        if art.content is not None:
            raise OSError("meta.json is not writable")
        real_write_meta(self, art)

    monkeypatch.setattr(ArtifactStore, "_write_meta", _refuse_the_draft_record)
    with pytest.raises(OSError, match="not writable"):
        store.settle_blank("doc", untitled_name="doc", draft=saved)
    monkeypatch.setattr(ArtifactStore, "_write_meta", real_write_meta)
    assert store.get("doc").content == saved  # still held: served as saved
    holder.held = False
    store.get("doc")
    assert src.read_bytes() == saved.encode("utf-8")


@pytest.mark.parametrize("edit", ["# the holder's own edit, longer", ""])
@pytest.mark.parametrize("retry", ["read", "save"])
def test_an_edit_the_holder_saved_is_never_written_over(linked, holder, retry, edit) -> None:
    store, src = linked
    holder.held = True
    store.update("doc", content="# edited while held\n")
    holder.held = False
    # The program that held the file saved its own change before letting go.
    src.write_text(edit, encoding="utf-8")
    if retry == "read":
        art = store.get("doc")
    else:
        art = store.update("doc", content="# a later save\n")
    assert src.read_text(encoding="utf-8") == edit
    assert art.source_copy_only is True
    assert art.source_mirror_pending == ""
    assert ArtifactStore(root=store.root).get("doc").source_copy_only is True
    assert store.get("doc").content != edit


def test_a_read_while_still_held_does_not_rewrite_the_record(linked, holder) -> None:
    store, _src = linked
    holder.held = True
    store.update("doc", content="# edited while held\n")
    meta = store.root / "doc" / "meta.json"
    before = meta.read_bytes()
    store.get("doc")
    assert meta.read_bytes() == before


@pytest.mark.parametrize("saved", ["# edited while held\n", ""])
def test_a_failed_record_write_still_serves_the_read(linked, holder, monkeypatch, saved) -> None:
    store, src = linked
    holder.held = True
    store.update("doc", content=saved)
    holder.held = False

    real_write_meta = ArtifactStore._write_meta
    refusing = [True]

    def _refuse(self, art):
        if refusing[0]:
            raise OSError("read-only data directory")
        real_write_meta(self, art)

    monkeypatch.setattr(ArtifactStore, "_write_meta", _refuse)
    assert store.get("doc").content == saved
    assert src.read_text(encoding="utf-8") == saved
    # The stale stamp on disk does not read the store's own write as an outside edit.
    refusing[0] = False
    art = ArtifactStore(root=store.root).update("doc", content="# next save\n")
    assert art.source_copy_only is False
    assert art.source_mirror_pending == ""
    assert src.read_text(encoding="utf-8") == "# next save\n"


def test_a_holder_save_during_the_busy_attempt_is_never_written_over(linked, holder) -> None:
    store, src = linked

    def _busy_after_the_holder_saves(*_a, **_k):
        src.write_text("# the holder saved mid-attempt, longer", encoding="utf-8")
        return "busy"

    holder.real, real = _busy_after_the_holder_saves, holder.real
    store.update("doc", content="# edited while held\n")
    holder.real = real
    art = store.get("doc")
    assert src.read_text(encoding="utf-8") == "# the holder saved mid-attempt, longer"
    assert art.source_copy_only is True


@pytest.mark.parametrize("recovered", [False, True])
def test_a_holder_save_during_the_retry_write_is_never_written_over(linked, holder, recovered):
    store, src = linked
    holder.held = True
    store.update("doc", content="# edited while held\n")
    holder.held, real = False, holder.real
    if recovered:  # an earlier retry wrote the save, then failed to record it
        src.write_bytes(b"# edited while held\n")  # the store's bytes: no CRLF

    def _holder_saves_then_write(raw, content, **kwargs):
        src.write_text("# the holder saved mid-write", encoding="utf-8")
        return real(raw, content, **kwargs)

    holder.real = _holder_saves_then_write
    art = store.get("doc")
    assert src.read_text(encoding="utf-8") == "# the holder saved mid-write"
    assert art.source_copy_only is True


def test_a_refusal_on_the_retry_still_demotes(linked, holder, monkeypatch) -> None:
    store, src = linked
    holder.held = True
    store.update("doc", content="# edited while held\n")
    monkeypatch.setattr(hooks, "_pinned_replace", lambda *a, **k: "refused")
    art = store.get("doc")
    assert art.source_copy_only is True
    assert art.source_mirror_pending == ""
    assert art.content == "# edited while held\n"
    assert ArtifactStore(root=store.root).get("doc").source_copy_only is True
    assert src.read_text(encoding="utf-8") == "# original"


def test_a_retry_on_a_file_past_the_size_cap_demotes_instead_of_raising(
    linked, holder, monkeypatch
) -> None:
    store, src = linked
    holder.held = True
    store.update("doc", content="# edited while held\n")
    holder.held = False

    def too_large(raw, *args, max_bytes=None, **kwargs):
        raise hooks.FileTooLargeError("over the cap", size=max_bytes)

    # The retry reads the file under the cap; past it the read raises
    # FileTooLargeError, which must read as a refusal, not escape get/update.
    monkeypatch.setattr(hooks, "safe_read_file_bytes_nolink", too_large)
    art = store.get("doc")
    assert art.source_copy_only is True
    assert art.source_mirror_pending == ""
    assert art.content == "# edited while held\n"
    assert src.read_text(encoding="utf-8") == "# original"
    assert store.update("doc", content="# later\n").source_copy_only is True


def test_a_snapshot_of_a_pending_save_captures_and_mirrors_it(linked, holder) -> None:
    store, src = linked
    holder.held = True
    store.update("doc", content="# edited while held\n")
    holder.held = False
    art = store.update("doc", snapshot=True)
    assert art.source_mirror_pending == ""
    assert src.read_text(encoding="utf-8") == "# edited while held\n"
    assert store.get("doc", version=art.version).content == "# edited while held\n"


def test_relocate_clears_a_pending_mirror(linked, holder, tmp_path: Path) -> None:
    store, _src = linked
    holder.held = True
    store.update("doc", content="# edited while held\n")
    other = tmp_path / "proj" / "other.md"
    other.write_text("# other", encoding="utf-8")
    art = store.relocate("doc", str(other))
    assert art.source_mirror_pending == ""
    assert store.get("doc").content == "# other"


def _hold_an_old_save(store: ArtifactStore, holder: _Holder, monkeypatch, saved: str) -> None:
    """Hold *saved* over a save an earlier store left held, so it is stored that store's way."""
    monkeypatch.setattr("os.linesep", "\r\n")
    holder.held = True
    store.update("doc", content="# the old save\r\n")
    _left_by_the_old_writer(store, "# the old save\r\n")
    store.update("doc", content=saved)


def _the_copy_holds(store: ArtifactStore, saved: str) -> None:
    """The artifact's own copy holds *saved* as given, and reads with one break per line."""
    assert (store.root / "doc" / "current.html").read_bytes() == saved.encode("utf-8")
    assert store.get("doc").content == saved.replace("\r\n", "\n")


@_CR_SAVES
@pytest.mark.parametrize("retry", ["read", "save"])
def test_an_old_held_save_the_holder_edit_demotes_keeps_single_breaks(
    linked, holder, monkeypatch, retry, saved
) -> None:
    store, src = linked
    _hold_an_old_save(store, holder, monkeypatch, saved)
    holder.held = False
    src.write_text("# the holder's own edit, longer", encoding="utf-8")
    art = store.get("doc") if retry == "read" else store.update("doc", content=saved)
    assert art.source_copy_only is True
    assert "source_mirror_pending" not in _record(store)
    _the_copy_holds(store, saved)


@_CR_SAVES
@pytest.mark.parametrize("after", ["unlinked", "file-missing"])
@pytest.mark.parametrize("retry", ["read", "save"])
def test_an_old_held_save_mirrored_at_last_leaves_a_copy_with_single_breaks(
    linked, holder, monkeypatch, retry, after, saved
) -> None:
    store, src = linked
    _hold_an_old_save(store, holder, monkeypatch, saved)
    holder.held = False
    art = store.get("doc") if retry == "read" else store.update("doc", content=saved)
    assert art.source_mirror_pending == ""
    assert src.read_bytes() == saved.encode("utf-8")
    if after == "unlinked":
        store.relocate("doc", "")
    else:
        src.unlink()
    _the_copy_holds(store, saved)


@_CR_SAVES
@pytest.mark.parametrize("to", ["", "other.md"])
def test_relocating_an_old_held_save_leaves_its_copy_as_given(
    linked, holder, monkeypatch, tmp_path: Path, to, saved
) -> None:
    store, _src = linked
    _hold_an_old_save(store, holder, monkeypatch, saved)
    other = tmp_path / "proj" / to
    if to:
        other.write_text("# other", encoding="utf-8")
    store.relocate("doc", str(other) if to else "")
    assert "source_mirror_pending" not in _record(store)
    if to:
        other.unlink()  # the copy is what a read falls back to
    _the_copy_holds(store, saved)


def test_a_failed_rewrite_of_an_ended_hold_still_serves_the_read(
    linked, holder, monkeypatch, caplog
) -> None:
    store, src = linked
    _hold_an_old_save(store, holder, monkeypatch, "# crlf\r\nline\r\n")
    holder.held = False
    src.write_text("# the holder's own edit, longer", encoding="utf-8")
    real_write_text = store._write_text

    def _refuse_the_copy(path: Path, text: str) -> None:
        if path.name == "current.html":
            raise OSError("current.html is not writable")
        real_write_text(path, text)

    monkeypatch.setattr(store, "_write_text", _refuse_the_copy)
    with caplog.at_level(logging.WARNING, logger="kiro_crew.artifacts"):
        art = store.get("doc")
    assert art.source_copy_only is True
    assert "could not rewrite its copy as given" in caplog.text
    # The record names no hold, so no read takes the bytes for an earlier-form save.
    assert "source_mirror_pending" not in _record(store)


_TICK_START_NS = 1_700_000_000_000_000_000  # an even second


@pytest.fixture
def same_tick(monkeypatch) -> None:
    """Pin the clock half a second after ``_TICK_START_NS``, inside one FAT tick."""
    now = _TICK_START_NS + 500_000_000
    monkeypatch.setattr(source_link, "time", SimpleNamespace(time_ns=lambda: now), raising=False)


def _write_in_the_tick(path: Path, text: str) -> None:
    path.write_text(text, encoding="utf-8")
    os.utime(path, ns=(_TICK_START_NS, _TICK_START_NS))


def test_a_same_size_edit_in_the_same_write_time_tick_is_never_written_over(
    linked, holder, same_tick
):
    """FAT keeps a 2 s write-time tick: a same-size edit leaves ``mtime_ns:size`` as it was."""
    store, src = linked
    _write_in_the_tick(src, "# text v1 abcd")
    holder.held = True
    store.update("doc", content="# saved in Kiro\n")
    holder.held = False
    _write_in_the_tick(src, "# text v2 wxyz")  # the stamp reads as it did
    art = store.get("doc")
    assert src.read_text(encoding="utf-8") == "# text v2 wxyz"
    assert art.source_copy_only is True


def test_an_unchanged_file_in_the_tick_gets_the_held_save(linked, holder, same_tick):
    store, src = linked
    _write_in_the_tick(src, "# text v1 abcd")
    holder.held = True
    art = store.update("doc", content="# saved in Kiro\n")
    assert "!" in art.source_mirror_pending
    holder.held = False
    assert store.get("doc").source_copy_only is False
    assert src.read_text(encoding="utf-8") == "# saved in Kiro\n"


def test_a_same_tick_edit_of_malformed_utf8_bytes_is_never_written_over(linked, holder, same_tick):
    """Two edits that decode alike (both as U+FFFD) are still two edits."""
    store, src = linked
    src.write_bytes(b"# caf\xe9 ")
    os.utime(src, ns=(_TICK_START_NS, _TICK_START_NS))
    holder.held = True
    store.update("doc", content="# saved in Kiro\n")
    holder.held = False
    src.write_bytes(b"# caf\xe8 ")
    os.utime(src, ns=(_TICK_START_NS, _TICK_START_NS))
    art = store.get("doc")
    assert src.read_bytes() == b"# caf\xe8 "
    assert art.source_copy_only is True


def test_a_second_held_save_keeps_the_digest_of_the_file_it_verified(linked, holder, same_tick):
    store, src = linked
    _write_in_the_tick(src, "# text v1 abcd")
    holder.held = True
    store.update("doc", content="# saved B\n")
    src.write_text("# saved B\n", encoding="utf-8")  # the holder wrote B itself, still held
    os.utime(src, ns=(_TICK_START_NS, _TICK_START_NS))
    art = store.update("doc", content="# saved C\n")
    assert art.source_copy_only is False
    holder.held = False
    assert store.get("doc").source_copy_only is False
    assert src.read_text(encoding="utf-8") == "# saved C\n"


def test_an_unreadable_held_file_in_the_tick_keeps_the_save_pending(
    linked, holder, same_tick, monkeypatch
):
    store, src = linked
    _write_in_the_tick(src, "# text v1 abcd")
    monkeypatch.setattr(source_link, "_try_read_source_bytes", lambda *_a, **_k: None)
    holder.held = True
    art = store.update("doc", content="# saved in Kiro\n")
    pending = art.source_mirror_pending
    monkeypatch.setattr("kiro_crew.platform_compat.file_held_open_elsewhere", lambda _p: True)
    art = store.get("doc")
    assert art.source_copy_only is False
    assert art.source_mirror_pending == pending


def test_an_unchanged_settled_file_still_gets_the_held_save(linked, holder):
    store, src = linked
    holder.held = True
    art = store.update("doc", content="# saved in Kiro\n")
    assert "!" not in art.source_mirror_pending
    holder.held = False
    assert store.get("doc").source_copy_only is False
    assert src.read_text(encoding="utf-8") == "# saved in Kiro\n"
