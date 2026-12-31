# SPDX-License-Identifier: Apache-2.0
"""Disk safety for every artifact kind: the store's own write guarantees.

One test per row of the dashboard plan's disk-safety table that is the STORE's
to keep, not any one kind's. Nothing here knows what a dashboard is: the rows
hold for a widget, a report, an image sidecar and a dashboard package alike,
because they are about the bytes reaching the disk at all.

Each case is written to fail against the store as it stands, so the guarantee is
observable rather than asserted.
"""

from __future__ import annotations

import errno
import json
import os
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

from conftest import make_dir_link, requires_symlinks
from kiro_crew import agent_scratch_trees, artifacts
from kiro_crew.artifacts import ArtifactAlreadyExistsError, ArtifactError, ArtifactStore


@pytest.fixture()
def store(tmp_path: Path) -> ArtifactStore:
    return ArtifactStore(root=tmp_path / "artifacts")


class TestATornWriteIsNotObservable:
    """`atomic_write`: temp file + fsync + rename, for every file the store writes.

    tmp + rename alone makes the SWAP atomic but not the DATA durable: the
    rename can land while the bytes are still only in the page cache, so a crash
    leaves the artifact pointing at a file the kernel never finished. The fsync
    is what makes "the rename published real bytes" true rather than likely.
    """

    def test_the_content_file_is_fsynced_before_the_rename(
        self, store: ArtifactStore, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        order: list[tuple[str, Any]] = []
        real_fsync = os.fsync
        real_replace = os.replace

        def spy_fsync(fd: int) -> None:
            order.append(("fsync", fd))
            real_fsync(fd)

        def spy_replace(src: Any, dst: Any, **kw: Any) -> None:
            order.append(("replace", str(dst)))
            real_replace(src, dst, **kw)

        monkeypatch.setattr(os, "fsync", spy_fsync)
        monkeypatch.setattr(os, "replace", spy_replace)
        store.create(name="Report", kind="widget", content="<p>hi</p>")

        renames = [i for i, (what, _) in enumerate(order) if what == "replace"]
        syncs = [i for i, (what, _) in enumerate(order) if what == "fsync"]
        assert renames, "the store published nothing through a rename"
        assert syncs, "no file the store wrote was fsynced"
        # Every publish has a sync BEFORE it, which is the ordering that matters:
        # a sync after the rename does not make the published bytes durable.
        for publish in renames:
            assert any(s < publish for s in syncs), (
                f"the rename at step {publish} published bytes that were never synced; "
                f"sequence was {[w for w, _ in order]}"
            )

    def test_a_failed_pinned_rename_removes_its_staging_file(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from kiro_crew import artifacts_disk, pinned_fs

        if not pinned_fs.supports_pinned_walk():
            pytest.skip("requires dir_fd-anchored artifact writes")
        destination = tmp_path / "content.html"
        destination.write_text("previous")
        rename = Mock(side_effect=OSError(errno.EIO, "rename failed"))
        monkeypatch.setattr(artifacts_disk.os, "replace", rename)
        with pytest.raises(OSError, match="rename failed"):
            artifacts_disk._write_tmp_then_publish(
                destination, lambda fh: fh.write("new"), "w", encoding="utf-8"
            )
        assert rename.call_args.kwargs["src_dir_fd"] == rename.call_args.kwargs["dst_dir_fd"]
        assert not list(tmp_path.glob(".*.tmp"))
        assert destination.read_text() == "previous"


class TestAWindowsHoldOnTheDestinationIsRetried:
    """The by-name branch rides out a sharing violation instead of losing the save.

    Windows refuses a rename onto a file another handle has open; a scanner or a
    reader holding ``current.html`` for a moment must not end the write.
    """

    @pytest.fixture(autouse=True)
    def _windows_rename(self, _floor_monkeypatch: pytest.MonkeyPatch) -> None:
        from types import SimpleNamespace

        from kiro_crew import atomic_write, pinned_fs

        _floor_monkeypatch.setattr(pinned_fs, "supports_pinned_walk", lambda: False)
        _floor_monkeypatch.setattr(
            atomic_write, "platform_compat", SimpleNamespace(IS_WINDOWS=True)
        )
        _floor_monkeypatch.setattr(atomic_write, "_REPLACE_BACKOFF_SECONDS", 0)

    def _held_for(self, monkeypatch: pytest.MonkeyPatch, refusals: int) -> Mock:
        """Refuse the first *refusals* renames ``atomic_write`` makes, and count them.

        Bound on ``atomic_write``'s own ``os`` name only, so no other caller in
        the worker meets the refusal or adds to the count.
        """
        from kiro_crew import atomic_write

        calls = Mock()

        class _HeldOs:
            def __getattr__(self, name: str) -> Any:
                return getattr(os, name)

            def replace(self, src: Any, dst: Any, **kw: Any) -> None:
                calls(src, dst)
                if calls.call_count <= refusals:
                    raise PermissionError(errno.EACCES, "Access is denied")
                os.replace(src, dst, **kw)

        monkeypatch.setattr(atomic_write, "os", _HeldOs())
        return calls

    @pytest.mark.parametrize(
        ("mode", "body", "kwargs"),
        [("w", "new", {"encoding": "utf-8"}), ("wb", b"new", {})],
        ids=["text", "bytes"],
    )
    def test_a_brief_hold_publishes_the_new_content(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        mode: str,
        body: Any,
        kwargs: dict[str, Any],
    ) -> None:
        from kiro_crew import artifacts_disk

        destination = tmp_path / "current.html"
        destination.write_text("previous", encoding="utf-8")
        calls = self._held_for(monkeypatch, refusals=3)
        artifacts_disk._write_tmp_then_publish(
            destination, lambda fh: fh.write(body), mode, **kwargs
        )
        assert calls.call_count == 4
        assert destination.read_text(encoding="utf-8") == "new"
        assert sorted(p.name for p in tmp_path.iterdir()) == ["current.html"]

    def test_a_store_update_survives_a_brief_hold(
        self, store: ArtifactStore, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        art = store.create(name="Report", kind="widget", content="<p>old</p>")
        self._held_for(monkeypatch, refusals=2)
        store.update(art.slug, content="<p>new</p>")
        assert store.get(art.slug).content == "<p>new</p>"

    def test_a_lasting_hold_on_meta_still_opens_an_untokened_artifact(
        self, store: ArtifactStore, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        art = store.create(name="Report", kind="widget", content="<p>old</p>")
        meta_path = store._artifact_dir(art.slug) / "meta.json"
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        meta.pop("content_token", None)
        meta_path.write_text(json.dumps(meta), encoding="utf-8")
        calls = self._held_for(monkeypatch, refusals=1000)
        read = store.get(art.slug, assign_token=True)
        assert calls.call_count > 0
        assert read.content == "<p>old</p>"
        assert read.content_token is None

    def test_a_hold_past_the_retry_is_an_artifact_error_and_leaves_no_staging_file(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from kiro_crew import artifacts_disk

        destination = tmp_path / "meta.json"
        destination.write_text("previous", encoding="utf-8")
        self._held_for(monkeypatch, refusals=1000)
        with pytest.raises(ArtifactError, match="in use by another program"):
            artifacts_disk._write_tmp_then_publish(
                destination, lambda fh: fh.write("new"), "w", encoding="utf-8"
            )
        assert destination.read_text(encoding="utf-8") == "previous"
        assert sorted(p.name for p in tmp_path.iterdir()) == ["meta.json"]


@pytest.mark.parametrize("failed_call", ["lstat", "unlink"])
def test_legacy_cleanup_failure_does_not_fail_a_published_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failed_call: str
) -> None:
    from kiro_crew import artifacts_disk

    destination = tmp_path / "content.html"
    legacy = tmp_path / "content.html.tmp"
    legacy.write_text("old content", encoding="utf-8")
    drop_legacy_tmp = artifacts_disk._drop_legacy_tmp

    def fail_cleanup(lstat, unlink):
        denied = Mock(side_effect=PermissionError("legacy staging file is inaccessible"))
        drop_legacy_tmp(
            denied if failed_call == "lstat" else lstat,
            denied if failed_call == "unlink" else unlink,
        )
        denied.assert_called_once()

    monkeypatch.setattr(artifacts_disk, "_drop_legacy_tmp", fail_cleanup)
    artifacts_disk._write_tmp_then_publish(
        destination, lambda fh: fh.write("published content"), "w", encoding="utf-8"
    )
    assert destination.read_text(encoding="utf-8") == "published content"
    assert legacy.read_text(encoding="utf-8") == "old content"


@pytest.fixture(params=["pinned", "by_name"])
def publish_path(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> str:
    """Run a test over both publish branches of ``_write_tmp_then_publish``."""
    from kiro_crew import pinned_fs

    if request.param == "pinned":
        if not pinned_fs.supports_pinned_walk():
            pytest.skip("this platform has no pinned walk")
    else:
        monkeypatch.setattr(pinned_fs, "supports_pinned_walk", lambda: False)
    return str(request.param)


def _legacy_cleanup_records(caplog: pytest.LogCaptureFixture) -> list[Any]:
    return [r for r in caplog.records if "legacy staging file" in r.getMessage()]


def test_a_write_with_no_legacy_staging_file_logs_nothing(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, publish_path: str
) -> None:
    from kiro_crew import artifacts_disk

    destination = tmp_path / "current.html"
    with caplog.at_level("DEBUG", logger="kiro_crew.artifacts"):
        artifacts_disk._write_tmp_then_publish(
            destination, lambda fh: fh.write("published"), "w", encoding="utf-8"
        )
    assert destination.read_text(encoding="utf-8") == "published"
    assert _legacy_cleanup_records(caplog) == []


def test_a_write_removes_a_legacy_staging_file_quietly(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, publish_path: str
) -> None:
    from kiro_crew import artifacts_disk

    destination = tmp_path / "current.html"
    legacy = tmp_path / "current.html.tmp"
    legacy.write_text("old content", encoding="utf-8")
    with caplog.at_level("DEBUG", logger="kiro_crew.artifacts"):
        artifacts_disk._write_tmp_then_publish(
            destination, lambda fh: fh.write("published"), "w", encoding="utf-8"
        )
    assert not legacy.exists()
    assert _legacy_cleanup_records(caplog) == []


@pytest.mark.parametrize("failed_call", ["lstat", "unlink"])
def test_a_legacy_cleanup_error_other_than_absence_is_logged_with_its_traceback(
    caplog: pytest.LogCaptureFixture, failed_call: str
) -> None:
    from kiro_crew import artifacts_disk

    denied = Mock(side_effect=PermissionError("legacy staging file is inaccessible"))
    regular = Mock(return_value=os.stat_result((0o100600,) + (0,) * 9))
    with caplog.at_level("DEBUG", logger="kiro_crew.artifacts"):
        artifacts_disk._drop_legacy_tmp(
            denied if failed_call == "lstat" else regular,
            denied if failed_call == "unlink" else Mock(),
        )
    (record,) = _legacy_cleanup_records(caplog)
    assert record.exc_info is not None and record.exc_info[0] is PermissionError


def test_a_legacy_staging_file_gone_before_its_unlink_logs_nothing(
    caplog: pytest.LogCaptureFixture,
) -> None:
    from kiro_crew import artifacts_disk

    regular = Mock(return_value=os.stat_result((0o100600,) + (0,) * 9))
    gone = Mock(side_effect=FileNotFoundError(errno.ENOENT, "No such file or directory"))
    with caplog.at_level("DEBUG", logger="kiro_crew.artifacts"):
        artifacts_disk._drop_legacy_tmp(regular, gone)
    gone.assert_called_once()
    assert _legacy_cleanup_records(caplog) == []


class TestDiskFullFailsClosed:
    """A full disk leaves the last good version in place and says so.

    The rule has three halves and the leftover temp file is the one a tmp+rename
    writer gets wrong: the write raises, the rename never runs, and the partial
    temp file stays on the disk that is already full -- so the next write finds
    less room than this one did, and a reader listing the directory sees a file
    the store does not account for.
    """

    def _fill_disk_on_write(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Make every store file write raise ENOSPC, as a full disk does.

        Injected at the store's OWN seam: ``_prepare_store_write`` returns the
        opener its writers hand to ``open``, so an opener that raises is exactly
        what a writer meets when the filesystem has no room for the temp file.
        Creating the parent directory still happens, because a full disk does not
        un-create what is already there.
        """
        real_prepare = artifacts._prepare_store_write

        def refusing_prepare(resolved: Path, *, owner_only: bool) -> Any:
            real_prepare(resolved, owner_only=owner_only)

            def opener(path: str, flags: int, **_anchor: Any) -> int:
                raise OSError(errno.ENOSPC, "No space left on device")

            return opener

        monkeypatch.setattr(artifacts, "_prepare_store_write", refusing_prepare)

    def test_an_existing_artifact_keeps_its_last_content(
        self, store: ArtifactStore, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        art = store.create(name="Report", kind="widget", content="<p>good</p>")
        # Scoped to the failing write: the read that follows has to run against
        # a store whose writers work, and the autouse fixtures this test
        # inherits stay patched either way.
        with monkeypatch.context() as full_disk:
            self._fill_disk_on_write(full_disk)
            with pytest.raises((ArtifactError, OSError)):
                store.update(art.slug, content="<p>doomed</p>")
        assert "good" in store.get(art.slug).content

    def test_no_partial_temp_file_is_left_behind(
        self, store: ArtifactStore, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The half a tmp+rename writer gets wrong. A temp file left on a full
        disk takes room the next write needs and shows up in a listing as a file
        the store does not account for."""
        art = store.create(name="Report", kind="widget", content="<p>good</p>")
        with monkeypatch.context() as full_disk:
            self._fill_disk_on_write(full_disk)
            with pytest.raises((ArtifactError, OSError)):
                store.update(art.slug, content="<p>doomed</p>")
        leftovers = sorted(
            str(p.relative_to(store._root)) for p in store._root.rglob("*.tmp") if p.is_file()
        )
        assert leftovers == [], f"the failed write left temp files behind: {leftovers}"

    def test_the_failure_names_the_disk_and_not_the_content(
        self, store: ArtifactStore, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The owner has to be told which it is. "your content is invalid" sends
        someone editing a page that was fine; a full disk needs space freed."""
        art = store.create(name="Report", kind="widget", content="<p>good</p>")
        with monkeypatch.context() as full_disk:
            self._fill_disk_on_write(full_disk)
            with pytest.raises((ArtifactError, OSError)) as caught:
                store.update(art.slug, content="<p>doomed</p>")
        said = str(caught.value).lower()
        assert "space" in said or "disk" in said, f"the refusal did not name the disk: {said!r}"

    @pytest.mark.parametrize("failed_step", ["_mkdirs", "_write_text", "_write_meta"])
    def test_a_failed_create_leaves_no_folder_and_frees_its_slug(
        self,
        store: ArtifactStore,
        monkeypatch: pytest.MonkeyPatch,
        caplog: pytest.LogCaptureFixture,
        failed_step: str,
    ) -> None:
        full = Mock(side_effect=OSError(errno.ENOSPC, "No space left on device"))
        with monkeypatch.context() as full_disk:
            full_disk.setattr(store, failed_step, full)
            with pytest.raises(OSError) as caught:
                store.create(name="Doc", content="<p>one</p>", slug="doc")
        assert caught.value.errno == errno.ENOSPC
        full.assert_called_once()
        assert not (store._root / "doc").exists()
        assert "could not clean up" not in caplog.text

        store.create(name="Doc", content="<p>two</p>", slug="doc")
        assert [a.slug for a in store.list()] == ["doc"]
        # A refused claim is not a failed write: the holder of the slug stays.
        with pytest.raises(ArtifactAlreadyExistsError):
            store.create(name="Doc", content="<p>three</p>", slug="doc")
        assert store.get("doc").content == "<p>two</p>"

    def test_a_failed_cleanup_warns_and_raises_the_write_error(
        self,
        store: ArtifactStore,
        monkeypatch: pytest.MonkeyPatch,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        full = Mock(side_effect=OSError(errno.ENOSPC, "No space left on device"))
        monkeypatch.setattr(store, "_write_meta", full)
        monkeypatch.setattr(store, "_rmtree", Mock(side_effect=PermissionError("held open")))
        with caplog.at_level("WARNING", logger="kiro_crew.artifacts"):
            with pytest.raises(OSError) as caught:
                store.create(name="Doc", content="<p>one</p>", slug="doc")
        assert caught.value.errno == errno.ENOSPC
        assert "could not clean up partial artifact doc" in caplog.text


class TestAFailedWritebackDoesNotPublish:
    """The sync's own failure is the one that decides whether the rename runs.

    A filesystem with delayed allocation does not report a full disk or a failing
    device at ``write`` -- it reports it at ``fsync``, after the writer has
    already handed over every byte. If that error is treated as advisory the
    rename still runs, so the artifact's name moves to a file the device never
    took, the call returns success, and the last good version is gone.

    The one error that may be ignored says the platform has no sync for this
    descriptor, which is not a claim about the data.
    """

    def _fsync_raises(self, monkeypatch: pytest.MonkeyPatch, code: int, text: str) -> None:
        def refusing_fsync(fd: int) -> None:
            raise OSError(code, text)

        monkeypatch.setattr(os, "fsync", refusing_fsync)

    def test_a_full_disk_reported_at_sync_keeps_the_last_version(
        self, store: ArtifactStore, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        art = store.create(name="Report", kind="widget", content="<p>good</p>")
        with monkeypatch.context() as sync_fails:
            self._fsync_raises(sync_fails, errno.ENOSPC, "No space left on device")
            with pytest.raises(OSError):
                store.update(art.slug, content="<p>doomed</p>")
        assert "good" in store.get(art.slug).content

    def test_a_failing_device_reported_at_sync_keeps_the_last_version(
        self, store: ArtifactStore, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """EIO is the other half: the disk has room and still did not take the
        bytes. Both are writeback failures and neither may publish."""
        art = store.create(name="Report", kind="widget", content="<p>good</p>")
        with monkeypatch.context() as sync_fails:
            self._fsync_raises(sync_fails, errno.EIO, "Input/output error")
            with pytest.raises(OSError):
                store.update(art.slug, content="<p>doomed</p>")
        assert "good" in store.get(art.slug).content

    def test_no_partial_temp_file_is_left_when_the_sync_fails(
        self, store: ArtifactStore, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A writeback error at ``fsync`` skips the rename, so the ``.tmp`` the
        write opened must be unlinked rather than abandoned -- a full disk is the
        worst place to leave a stray file."""
        art = store.create(name="Report", kind="widget", content="<p>good</p>")
        with monkeypatch.context() as sync_fails:
            self._fsync_raises(sync_fails, errno.ENOSPC, "No space left on device")
            with pytest.raises(OSError):
                store.update(art.slug, content="<p>doomed</p>")
        leftover = [
            str(p.relative_to(store._root)) for p in store._root.rglob("*.tmp") if p.is_file()
        ]
        assert not leftover, f"a .tmp was left after the sync failed: {leftover}"

    def test_a_platform_without_fsync_still_publishes(
        self, store: ArtifactStore, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Refusing here would make the store unusable wherever a descriptor
        cannot be synced, and the rename's atomicity holds without it."""
        art = store.create(name="Report", kind="widget", content="<p>old</p>")
        with monkeypatch.context() as no_sync:
            self._fsync_raises(no_sync, errno.EINVAL, "Invalid argument")
            store.update(art.slug, content="<p>new</p>")
        assert "new" in store.get(art.slug).content


class TestAWriteNeverLandsThroughALink:
    """`pinned_fs` link refusal: a store write goes where its path names, or nowhere.

    This row already holds; the case is here because the row is worth a test of
    its own rather than an inference from the path-resolution suite. A store
    write resolves its path and asks the sensitive-path fence about the REALPATH,
    so a symlink planted at an artifact's directory or at a file inside it cannot
    redirect the write to somewhere the path does not name.
    """

    def test_a_symlinked_artifact_directory_cannot_redirect_a_write(
        self, store: ArtifactStore, tmp_path: Path
    ) -> None:
        art = store.create(name="Report", kind="widget", content="<p>one</p>")
        art_dir = store._root / art.slug
        elsewhere = tmp_path / "elsewhere"
        elsewhere.mkdir()
        # Replace the artifact's own directory with a link to a directory outside
        # the store. A write that followed it would publish the artifact's bytes
        # where its path does not point.
        for child in sorted(art_dir.iterdir()):
            child.replace(elsewhere / child.name)
        art_dir.rmdir()
        try:
            art_dir.symlink_to(elsewhere, target_is_directory=True)
        except (OSError, NotImplementedError):  # pragma: no cover - platform dependent
            pytest.skip("this platform does not let the test plant a directory symlink")

        # The store refuses outright: with the link in place the slug resolves
        # outside the root, which it checks before it writes anything.
        with pytest.raises((ArtifactError, OSError)):
            store.update(art.slug, content="<p>two</p>")
        assert (elsewhere / "current.html").read_text(encoding="utf-8") == "<p>one</p>"

    def test_a_symlinked_content_file_is_not_written_through(
        self, store: ArtifactStore, tmp_path: Path
    ) -> None:
        """The file-level half. A link planted at ``current.html`` must not send
        the next write to the link's target."""
        art = store.create(name="Report", kind="widget", content="<p>one</p>")
        target = tmp_path / "outside.html"
        target.write_text("untouched", encoding="utf-8")
        content_file = store._root / art.slug / "current.html"
        content_file.unlink()
        try:
            content_file.symlink_to(target)
        except (OSError, NotImplementedError):  # pragma: no cover - platform dependent
            pytest.skip("this platform does not let the test plant a file symlink")

        try:
            store.update(art.slug, content="<p>two</p>")
        except (ArtifactError, OSError):
            pass
        assert (
            target.read_text(encoding="utf-8") == "untouched"
        ), "the write followed a link and landed outside the store"


class TestAReadNeverFollowsALinkOutOfTheStore:
    """The read half of the row above: a store read refuses what the write refuses."""

    def test_a_symlinked_content_file_is_refused_not_shown(
        self, store: ArtifactStore, tmp_path: Path
    ) -> None:
        art = store.create(name="second.md", content="# second")
        target = tmp_path / "outside.txt"
        target.write_text("a made-up line outside the store", encoding="utf-8")
        content_file = store._artifact_dir(art.slug) / "current.html"
        content_file.unlink()
        # A file link needs a real symlink: listed in test/requires-real-symlinks.txt.
        content_file.symlink_to(target)

        with pytest.raises(ArtifactError, match="refusing to read") as refused:
            store.get(art.slug)
        assert "made-up line" not in str(refused.value)
        with pytest.raises(ArtifactError, match="refusing to read"):
            store._read_bytes(content_file)
        assert [a.slug for a in store.list()] == [art.slug]

        # A store reached through a linked data home still reads its own files.
        real_home = tmp_path / "real-home"
        real_home.mkdir()
        make_dir_link(tmp_path / "linked-home", real_home)
        linked = ArtifactStore(root=tmp_path / "linked-home" / "artifacts")
        first = linked.create(name="first.md", content="# first")
        assert linked.get(first.slug).content == "# first"

    def test_a_record_link_is_not_listed_through_a_linked_data_home(self, tmp_path: Path) -> None:
        real_home = tmp_path / "real-home"
        real_home.mkdir()
        make_dir_link(tmp_path / "linked-home", real_home)
        store = ArtifactStore(root=tmp_path / "linked-home" / "artifacts")
        first = store.create(name="first.md", content="# first")
        second = store.create(name="second.md", content="# second")
        record = store._artifact_dir(second.slug) / "meta.json"
        outside = tmp_path / "outside-record.json"
        meta = json.loads(record.read_text(encoding="utf-8"))
        meta["name"] = "a made-up record outside the store"
        outside.write_text(json.dumps(meta), encoding="utf-8")
        record.unlink()
        # A file link needs a real symlink: listed in test/requires-real-symlinks.txt.
        record.symlink_to(outside)

        # The listing walks the root as configured, through the link.
        assert [a.slug for a in store.list()] == [first.slug]
        with pytest.raises(ArtifactError, match="refusing to read"):
            store.get(second.slug)


class TestScratchIndexReadFence:
    @requires_symlinks
    def test_index_replacement_during_sensitive_check_cannot_expose_snapshot(
        self, store: ArtifactStore, tmp_path: Path, monkeypatch
    ) -> None:
        import kiro_crew.artifacts as artifacts_module

        scratch = tmp_path / "scratch"
        scratch.mkdir()
        index = scratch / agent_scratch_trees.TREE_INDEX_FILENAME
        index.write_text('{"chat:1": "first-tree"}', encoding="utf-8")
        replacement = scratch / "replacement"
        content = '{"chat:2": "another-conversation"}'
        replacement.write_text(content, encoding="utf-8")
        monkeypatch.setenv("KIROCREW_HOME", str(scratch.parent))
        art = store.create(name="replaced-index", content="innocent")
        current = store._artifact_dir(art.slug) / "current.html"
        current.unlink()
        current.symlink_to(index)
        real_fence = artifacts_module.canonical_path_refusal
        observed = []

        def replace_during_sensitive_check(path: str) -> str | None:
            if Path(path) == index:
                observed.append(True)
                replacement.replace(index)
            return real_fence(path)

        monkeypatch.setattr(
            artifacts_module, "canonical_path_refusal", replace_during_sensitive_check
        )
        with pytest.raises(ArtifactError, match="sensitive path"):
            store.get(art.slug)
        assert observed == [True]
        assert index.read_text(encoding="utf-8") == content
