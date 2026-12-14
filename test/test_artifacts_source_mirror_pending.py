"""A linked artifact saved while another program holds its file (writer: busy) stays linked."""

from __future__ import annotations

import logging
from pathlib import Path

import pytest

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


@pytest.fixture
def linked(tmp_path: Path) -> tuple[ArtifactStore, Path]:
    """A store rooted in ``tmp_path``, whose data home allows a file beside it."""
    store = ArtifactStore(root=tmp_path / "artifacts")
    src = tmp_path / "proj" / "doc.md"
    src.parent.mkdir(parents=True)
    src.write_text("# original", encoding="utf-8")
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
