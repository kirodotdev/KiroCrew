"""A content write never replaces a linked file larger than the store's read cap.

The live read of a linked file stops at ``MAX_CONTENT_BYTES``, so a file past it is
served as a prefix. A save, an agent's update, a revert, or a save after a relocate
built from that prefix would cut the end off the person's file, so each is refused
and the file is left byte-identical. Files at or under the cap save as before.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from artifacts_handlers_helpers import (  # noqa: F401 -- fixtures are requested by name
    _json_body,
    _request,
    isolated_store_fixture,
    patch_restricted_fixture,
)

from kiro_crew.artifacts import MAX_CONTENT_BYTES, ArtifactStore, ArtifactValidationError
from kiro_crew.dashboard.handlers.artifacts import (
    api_artifact_detail,
    api_artifact_relocate,
    api_artifact_update,
)
from kiro_crew.testing.links import make_dir_link

HEAD = b"# Title tpyo\n"
TAIL = b"THE END: the last section of the notes\n"


def _write_sized(path: Path, size: int) -> bytes:
    """Write a markdown file of exactly *size* bytes: HEAD, filler, TAIL."""
    filler = size - len(HEAD) - len(TAIL)
    data = HEAD + (b"f" * 79 + b"\n") * (filler // 80) + b"g" * (filler % 80) + TAIL
    assert len(data) == size
    path.write_bytes(data)
    return data


def _link(store: ArtifactStore, path: Path) -> None:
    store.create(
        name="Big notes",
        content=path.read_text(encoding="utf-8"),
        slug="notes",
        kind="markdown",
        source_path=str(path),
        source_root=str(path.parent),
    )


@pytest.fixture
def notes(isolated_store: ArtifactStore, tmp_path: Path) -> Path:
    """A linked markdown file, small when it was linked."""
    path = tmp_path / "notes" / "big-notes.md"
    path.parent.mkdir()
    _write_sized(path, 4096)
    _link(isolated_store, path)
    return path


def _assert_refused(exc: pytest.ExceptionInfo) -> None:
    assert str(MAX_CONTENT_BYTES) in str(exc.value)


class TestStoreRefusesOversizeMirror:
    def test_save_from_a_capped_read_is_refused(self, isolated_store, notes) -> None:
        before = _write_sized(notes, MAX_CONTENT_BYTES + 4 * 1024 * 1024)
        read = isolated_store.get("notes", assign_token=True)
        assert len(read.content.encode("utf-8")) == MAX_CONTENT_BYTES
        with pytest.raises(ArtifactValidationError) as exc:
            isolated_store.update("notes", content=read.content.replace("tpyo", "typo"))
        _assert_refused(exc)
        assert notes.read_bytes() == before

    def test_file_that_grew_after_the_read_is_refused(self, isolated_store, notes) -> None:
        read = isolated_store.get("notes", assign_token=True)
        before = _write_sized(notes, MAX_CONTENT_BYTES + 1)
        with pytest.raises(ArtifactValidationError) as exc:
            isolated_store.update("notes", content=read.content.replace("tpyo", "typo"))
        _assert_refused(exc)
        assert notes.read_bytes() == before
        # Nothing about the record moved either: the next read is the same file.
        assert isolated_store.get("notes").version == read.version

    def test_revert_to_a_capped_snapshot_is_refused(self, isolated_store, notes) -> None:
        _write_sized(notes, MAX_CONTENT_BYTES + 1024)
        snap = isolated_store.update("notes", snapshot=True)
        stored = isolated_store.get("notes", version=snap.version).content
        assert len(stored.encode("utf-8")) == MAX_CONTENT_BYTES
        before = _write_sized(notes, MAX_CONTENT_BYTES + 2048)
        with pytest.raises(ArtifactValidationError) as exc:
            isolated_store.update(
                "notes",
                content=stored,
                event_type="reverted",
                from_version=snap.version,
                snapshot=True,
            )
        _assert_refused(exc)
        assert notes.read_bytes() == before

    def test_save_after_relocate_onto_a_large_file_is_refused(
        self, isolated_store, notes, tmp_path
    ) -> None:
        big = tmp_path / "notes" / "big.md"
        before = _write_sized(big, MAX_CONTENT_BYTES + 1024 * 1024)
        isolated_store.relocate("notes", str(big), str(big.parent))
        read = isolated_store.get("notes", assign_token=True)
        with pytest.raises(ArtifactValidationError) as exc:
            isolated_store.update("notes", content=read.content.replace("tpyo", "typo"))
        _assert_refused(exc)
        assert big.read_bytes() == before

    @pytest.mark.parametrize("size", [MAX_CONTENT_BYTES, 4096])
    def test_file_at_or_under_the_cap_saves(self, isolated_store, notes, size) -> None:
        before = _write_sized(notes, size)
        read = isolated_store.get("notes", assign_token=True)
        isolated_store.update("notes", content=read.content.replace("tpyo", "typo"))
        assert notes.read_bytes() == before.replace(b"tpyo", b"typo")

    def test_file_that_shrank_back_under_the_cap_saves(self, isolated_store, notes) -> None:
        _write_sized(notes, MAX_CONTENT_BYTES + 1)
        with pytest.raises(ArtifactValidationError):
            isolated_store.update("notes", content="# Title typo\n")
        _write_sized(notes, 8192)
        isolated_store.update("notes", content="# Title typo\n")
        assert notes.read_bytes() == b"# Title typo\n"

    def test_copy_only_artifact_is_not_checked(self, isolated_store, tmp_path) -> None:
        path = tmp_path / "copy.md"
        before = _write_sized(path, MAX_CONTENT_BYTES + 1)
        isolated_store.create(
            name="Copy",
            content="# copy",
            slug="copy",
            kind="markdown",
            source_path=str(path),
            source_root=str(tmp_path),
            source_copy_only=True,
        )
        isolated_store.update("copy", content="# copy edited")
        assert isolated_store.get("copy").content == "# copy edited"
        assert path.read_bytes() == before

    def test_gone_source_file_keeps_the_save_in_the_store(self, isolated_store, notes) -> None:
        notes.unlink()
        isolated_store.update("notes", content="# kept")
        assert not notes.exists()
        assert isolated_store.get("notes").content == "# kept"


class TestRoutesRefuseOversize:
    @pytest.mark.asyncio
    async def test_patch_answers_the_refusal(self, isolated_store, patch_restricted, notes):
        before = _write_sized(notes, MAX_CONTENT_BYTES + 4 * 1024 * 1024)
        detail = _json_body(await api_artifact_detail(_request(match={"slug": "notes"})))
        resp = await api_artifact_update(
            _request(
                body={"content": detail["content"].replace("tpyo", "typo")},
                match={"slug": "notes"},
            )
        )
        assert resp.status == 400
        assert str(MAX_CONTENT_BYTES) in _json_body(resp)["error"]
        assert notes.read_bytes() == before

    @pytest.mark.asyncio
    async def test_relocate_onto_a_file_over_the_cap_is_refused(
        self, isolated_store, patch_restricted, notes, tmp_path
    ):
        big = tmp_path / "notes" / "big.md"
        _write_sized(big, MAX_CONTENT_BYTES + 1)
        resp = await api_artifact_relocate(
            _request(match={"slug": "notes"}, body={"source_path": str(big)})
        )
        assert resp.status == 400
        assert str(MAX_CONTENT_BYTES) in _json_body(resp)["error"]
        assert isolated_store.get("notes").source_path == str(notes)

    @pytest.mark.asyncio
    async def test_relocate_onto_a_file_at_the_cap_is_allowed(
        self, isolated_store, patch_restricted, notes, tmp_path
    ):
        at_cap = tmp_path / "notes" / "at-cap.md"
        _write_sized(at_cap, MAX_CONTENT_BYTES)
        resp = await api_artifact_relocate(
            _request(match={"slug": "notes"}, body={"source_path": str(at_cap)})
        )
        assert resp.status == 200, _json_body(resp)
        assert isolated_store.get("notes").source_path == str(at_cap.resolve())


def test_link_swapped_for_an_outside_file_is_not_measured(tmp_path: Path, monkeypatch) -> None:
    """A target outside the allowed roots is left to the write-back, which refuses it."""
    home = tmp_path / "home"
    (home / ".kiro" / "crew").mkdir(parents=True)
    monkeypatch.setattr("pathlib.Path.home", classmethod(lambda cls: home))
    store = ArtifactStore(root=home / ".kiro" / "crew" / "artifacts")
    folder = home / "notes"
    folder.mkdir()
    _write_sized(folder / "big-notes.md", 4096)
    _link(store, folder / "big-notes.md")
    outside = tmp_path / "outside"
    outside.mkdir()
    before = _write_sized(outside / "big-notes.md", MAX_CONTENT_BYTES + 1)
    (folder / "big-notes.md").unlink()
    folder.rmdir()
    make_dir_link(folder, outside)
    saved = store.update("notes", content="# kept in the store")
    assert (outside / "big-notes.md").read_bytes() == before
    assert saved.source_copy_only is True


def test_hard_linked_file_over_the_cap_keeps_the_save_as_a_copy(isolated_store, notes) -> None:
    """The write-back refuses a file with a second link, so the save demotes as on main."""
    before = _write_sized(notes, MAX_CONTENT_BYTES + 1)
    os.link(notes, notes.with_name("second-name.md"))
    saved = isolated_store.update("notes", content="# kept in the store")
    assert notes.read_bytes() == before
    assert saved.source_copy_only is True
    assert isolated_store.get("notes").content == "# kept in the store"


def test_pointer_refused_as_written_keeps_the_save_as_a_copy(
    isolated_store, notes, monkeypatch
) -> None:
    """A pointer the live reader and writer refuse as written (on Windows, a store under a
    profile folder held in its written spelling) is not measured, so the save demotes as
    on main."""
    from kiro_crew import artifacts_source_link, security

    def refusal(path_str, base_dir=None, *, pre_resolved=False, contains=False, handed=None):
        return "Blocked: access to sensitive path" if handed == str(notes) else None

    monkeypatch.setattr(artifacts_source_link, "as_written_refusal", refusal)
    monkeypatch.setattr(security, "as_written_refusal", refusal)
    before = _write_sized(notes, MAX_CONTENT_BYTES + 1)
    saved = isolated_store.update("notes", content="# kept in the store")
    assert notes.read_bytes() == before
    assert saved.source_copy_only is True


@pytest.mark.parametrize("held_at_second_save", [True, False])
def test_save_while_a_mirror_is_pending_keeps_a_copy_and_the_file_whole(
    isolated_store, notes, monkeypatch, held_at_second_save
) -> None:
    """A file another program held during a save, then grew past the cap: the next save is
    stored, and the pending mirror, once it runs, keeps it as a copy and the file whole."""
    from kiro_crew import hooks

    real, held = hooks._pinned_replace, [True]

    def holder(raw, content, within_root=None, **kwargs):
        return "busy" if held[0] else real(raw, content, within_root=within_root, **kwargs)

    monkeypatch.setattr(hooks, "_pinned_replace", holder)
    pending = isolated_store.update("notes", content="# first save while held\n")
    assert pending.source_mirror_pending != ""
    before = _write_sized(notes, MAX_CONTENT_BYTES + 1)
    held[0] = held_at_second_save
    isolated_store.update("notes", content="# second save\n")
    held[0] = False
    art = isolated_store.get("notes")
    assert notes.read_bytes() == before
    assert art.source_copy_only is True
    assert art.content == "# second save\n"


def test_read_only_file_over_the_cap_keeps_the_save_as_a_copy(isolated_store, notes) -> None:
    """The write-back cannot replace a read-only file, so the save demotes as on main."""
    before = _write_sized(notes, MAX_CONTENT_BYTES + 1)
    notes.chmod(0o400)
    try:
        if os.access(notes, os.W_OK):
            pytest.skip("this user can write a read-only file (root)")
        saved = isolated_store.update("notes", content="# kept in the store")
        assert notes.read_bytes() == before
        assert saved.source_copy_only is True
        assert isolated_store.get("notes").content == "# kept in the store"
    finally:
        notes.chmod(0o600)


@pytest.mark.asyncio
async def test_relocate_onto_a_read_only_file_over_the_cap_is_refused(
    isolated_store, patch_restricted, notes, tmp_path
):
    big = tmp_path / "notes" / "read-only.md"
    _write_sized(big, MAX_CONTENT_BYTES + 1)
    big.chmod(0o400)
    try:
        resp = await api_artifact_relocate(
            _request(match={"slug": "notes"}, body={"source_path": str(big)})
        )
        assert resp.status == 400
        assert str(MAX_CONTENT_BYTES) in _json_body(resp)["error"]
        assert isolated_store.get("notes").source_path == str(notes)
    finally:
        big.chmod(0o600)


def test_file_in_a_read_only_folder_over_the_cap_keeps_the_save_as_a_copy(
    isolated_store, notes
) -> None:
    """The write-back renames a new file into the folder, so a read-only folder demotes."""
    before = _write_sized(notes, MAX_CONTENT_BYTES + 1)
    notes.parent.chmod(0o555)
    try:
        if os.access(notes.parent, os.W_OK):
            pytest.skip("this user or platform can still write a read-only folder")
        saved = isolated_store.update("notes", content="# kept in the store")
        assert notes.read_bytes() == before
        assert saved.source_copy_only is True
        assert isolated_store.get("notes").content == "# kept in the store"
    finally:
        notes.parent.chmod(0o755)
