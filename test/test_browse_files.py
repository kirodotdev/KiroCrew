"""Tests for ``GET /api/browse-files`` — activity-panel file browser.

Mirrors test_browse_dirs.py but covers the additional ``files`` array,
dirs-first sorting, build-artifact skip set, hidden-file filtering, and the
realpath-based symlink check that closes the symlink-bypass for sensitive
paths (added).
"""

from __future__ import annotations

import os
import threading
from unittest.mock import MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from dashboard_owner_helpers import as_owner

from conftest import requires_symlinks
from kiro_crew.dashboard.handlers import api_browse_files
from kiro_crew.dashboard.handlers.files import _browse_files_sync


def _make_app() -> web.Application:
    app = web.Application()
    app.router.add_get("/api/browse-files", api_browse_files)
    return as_owner(app)


@pytest.fixture()
def mock_sel():
    with patch("kiro_crew.dashboard.handlers.sel") as m:
        m.return_value = MagicMock()
        yield m.return_value


class TestBrowseFiles:
    @pytest.mark.asyncio
    async def test_default_path_is_home(self, tmp_path, mock_sel):
        (tmp_path / "projects").mkdir()
        (tmp_path / "notes.md").write_text("x")
        with patch("os.path.expanduser", side_effect=lambda p: p.replace("~", str(tmp_path))):
            async with TestClient(TestServer(_make_app())) as client:
                resp = await client.get("/api/browse-files")
                data = await resp.json()
                assert data["path"] == str(tmp_path)
                assert "dirs" in data and "files" in data
                # File appears in files, directory appears in dirs.
                assert any(f["name"] == "notes.md" for f in data["files"])
                assert any(d["name"] == "projects" for d in data["dirs"])

    @pytest.mark.asyncio
    async def test_lists_files_alongside_dirs(self, tmp_path, mock_sel):
        (tmp_path / "alpha").mkdir()
        (tmp_path / "readme.md").write_text("hello")
        (tmp_path / "code.py").write_text("pass")
        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.get("/api/browse-files", params={"path": str(tmp_path)})
            data = await resp.json()
            file_names = {f["name"] for f in data["files"]}
            dir_names = {d["name"] for d in data["dirs"]}
            assert file_names == {"readme.md", "code.py"}
            assert dir_names == {"alpha"}

    @pytest.mark.asyncio
    async def test_dirs_first_then_alphabetical(self, tmp_path, mock_sel):
        (tmp_path / "zzz_file.txt").write_text("x")
        (tmp_path / "aaa_dir").mkdir()
        (tmp_path / "mango").mkdir()
        (tmp_path / "apple_file.txt").write_text("x")
        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.get("/api/browse-files", params={"path": str(tmp_path)})
            data = await resp.json()
            # dirs listed first, then files; each group sorted case-insensitively.
            dir_names = [d["name"] for d in data["dirs"]]
            file_names = [f["name"] for f in data["files"]]
            assert dir_names == ["aaa_dir", "mango"]
            assert file_names == ["apple_file.txt", "zzz_file.txt"]

    @pytest.mark.asyncio
    async def test_hidden_files_skipped_but_dot_dirs_listed(self, tmp_path, mock_sel):
        # Dot-directories are listed; dot-files stay hidden.
        (tmp_path / ".worktrees").mkdir()
        (tmp_path / ".git").mkdir()
        (tmp_path / ".pytest_cache").mkdir()
        (tmp_path / ".hidden.txt").write_text("x")
        (tmp_path / "visible.txt").write_text("y")
        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.get("/api/browse-files", params={"path": str(tmp_path)})
            data = await resp.json()
            file_names = {f["name"] for f in data["files"]}
            dir_names = {d["name"] for d in data["dirs"]}
            assert file_names == {"visible.txt"}
            assert dir_names == {".worktrees"}

    @pytest.mark.asyncio
    async def test_hidden_param_lists_dot_files(self, tmp_path, mock_sel):
        # The Files panel's "Show hidden files" toggle: ``hidden=1`` lists
        # dot-files such as .env. The skip set still applies to directories.
        (tmp_path / ".git").mkdir()
        (tmp_path / ".env").write_text("K=v")
        (tmp_path / "visible.txt").write_text("y")
        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.get(
                "/api/browse-files", params={"path": str(tmp_path), "hidden": "1"}
            )
            data = await resp.json()
            assert {f["name"] for f in data["files"]} == {".env", "visible.txt"}
            assert {d["name"] for d in data["dirs"]} == set()

    @pytest.mark.asyncio
    @requires_symlinks
    async def test_hidden_param_keeps_the_sensitive_fence(self, tmp_path, mock_sel):
        # A dot-file link into a credential store stays out with the toggle on.
        secret_target = tmp_path / "secret_target.ini"
        secret_target.write_text("x")
        os.symlink(secret_target, tmp_path / ".creds")
        (tmp_path / ".env").write_text("K=v")

        def is_sens(p: str) -> bool:
            return os.path.realpath(p) == str(secret_target)

        with patch(
            "kiro_crew.dashboard.handlers.files.is_sensitive_canonical_path",
            side_effect=is_sens,
        ):
            async with TestClient(TestServer(_make_app())) as client:
                resp = await client.get(
                    "/api/browse-files", params={"path": str(tmp_path), "hidden": "1"}
                )
                data = await resp.json()
                assert {f["name"] for f in data["files"]} == {".env"}

    @pytest.mark.asyncio
    @requires_symlinks
    async def test_dot_dir_linked_to_a_sensitive_path_filtered(self, tmp_path, mock_sel):
        secret = tmp_path / "secret_store"
        secret.mkdir()
        os.symlink(secret, tmp_path / ".creds", target_is_directory=True)

        def is_sens(p: str) -> bool:
            return os.path.realpath(p) == os.path.realpath(secret)

        with patch(
            "kiro_crew.dashboard.handlers.files.is_sensitive_canonical_path", side_effect=is_sens
        ):
            async with TestClient(TestServer(_make_app())) as client:
                resp = await client.get("/api/browse-files", params={"path": str(tmp_path)})
                data = await resp.json()
        assert {d["name"] for d in data["dirs"]} == set()

    @pytest.mark.asyncio
    async def test_build_artifact_dirs_skipped(self, tmp_path, mock_sel):
        for d in ["node_modules", "__pycache__", ".cache", "build", "dist", ".next", ".kirocrew"]:
            (tmp_path / d).mkdir()
        (tmp_path / "src").mkdir()
        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.get("/api/browse-files", params={"path": str(tmp_path)})
            data = await resp.json()
            assert {d["name"] for d in data["dirs"]} == {"src"}

    @pytest.mark.asyncio
    async def test_invalid_path_returns_400(self, mock_sel):
        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.get("/api/browse-files?path=/nonexistent_xyz_browse_files")
            assert resp.status == 400

    @pytest.mark.asyncio
    async def test_drive_root_reports_empty_parent_on_windows(self, tmp_path, mock_sel):
        # Same contract as /api/browse-dirs: a Windows drive root has no directory
        # above it, so the parent is "" rather than the root itself.
        from kiro_crew import platform_compat

        with (
            patch.object(platform_compat, "IS_WINDOWS", True),
            patch(
                "kiro_crew.dashboard.handlers.files._resolve_search_root",
                return_value=("C:\\", True),
            ),
            patch("kiro_crew.dashboard.handlers.files._browse_files_sync", return_value=([], [])),
        ):
            async with TestClient(TestServer(_make_app())) as client:
                resp = await client.get("/api/browse-files?path=C:%5C")
                assert resp.status == 200
                data = await resp.json()
        assert data["path"] == "C:\\"
        assert data["parent"] == ""

    @pytest.mark.asyncio
    async def test_returns_parent(self, tmp_path, mock_sel):
        child = tmp_path / "child"
        child.mkdir()
        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.get("/api/browse-files", params={"path": str(child)})
            data = await resp.json()
            assert data["parent"] == str(tmp_path)

    @pytest.mark.asyncio
    async def test_sensitive_base_path_returns_403(self, tmp_path, mock_sel):
        # is_sensitive_path should reject the base path and never list contents.
        (tmp_path / "secret.txt").write_text("AKIA...")
        with patch("kiro_crew.dashboard.handlers.files.is_sensitive_path", return_value=True):
            async with TestClient(TestServer(_make_app())) as client:
                resp = await client.get("/api/browse-files", params={"path": str(tmp_path)})
                assert resp.status == 403

    @pytest.mark.asyncio
    async def test_sensitive_base_path_403_names_its_cause(self, tmp_path, mock_sel):
        # `access_denied` is the code the shared classifier already reads, so without it a
        # refusal degraded to the generic retryable copy — the defect on the listing arm.
        with patch("kiro_crew.dashboard.handlers.files.is_sensitive_path", return_value=True):
            async with TestClient(TestServer(_make_app())) as client:
                resp = await client.get("/api/browse-files", params={"path": str(tmp_path)})
                assert (await resp.json())["code"] == "access_denied"

    @pytest.mark.asyncio
    async def test_invalid_path_400_names_its_cause(self, mock_sel):
        # The panel keys its notice on `code`, never on the status or the human string, so a
        # refusal that names no cause renders as a RETRYABLE failure and offers a dead Refresh.
        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.get("/api/browse-files?path=/nonexistent_xyz_browse_files")
            assert (await resp.json())["code"] == "not_a_directory"

    @pytest.mark.asyncio
    @requires_symlinks
    async def test_symlink_to_sensitive_path_filtered(self, tmp_path, mock_sel):
        """Symlink in a benign dir pointing at ~/.aws must not leak through.

        Pre-fix, the sensitivity check ran on entry.path (the link itself), not
        the realpath, so a symlink named ``creds`` pointing at ``~/.aws/credentials``
        would surface in the listing. This test pins the realpath fix.
        """
        secret_target = tmp_path / "secret_target.ini"
        secret_target.write_text("aws_access_key_id=AKIAIOSFODNN7EXAMPLE")
        link = tmp_path / "credentials_link"
        os.symlink(secret_target, link)
        # Mark only the secret_target as sensitive — realpath resolution
        # should bubble the sensitivity onto the link.

        def is_sens(p: str) -> bool:
            return os.path.realpath(p) == str(secret_target)

        with patch(
            "kiro_crew.dashboard.handlers.files.is_sensitive_canonical_path",
            side_effect=is_sens,
        ):
            async with TestClient(TestServer(_make_app())) as client:
                resp = await client.get("/api/browse-files", params={"path": str(tmp_path)})
                data = await resp.json()
                names = {f["name"] for f in data["files"]} | {d["name"] for d in data["dirs"]}
                assert "credentials_link" not in names
                assert "secret_target.ini" not in names

    @pytest.mark.asyncio
    async def test_permission_error_returns_empty_lists(self, tmp_path, mock_sel):
        restricted = tmp_path / "restricted"
        restricted.mkdir()
        restricted.chmod(0o000)
        try:
            async with TestClient(TestServer(_make_app())) as client:
                resp = await client.get("/api/browse-files", params={"path": str(restricted)})
                data = await resp.json()
                assert data["dirs"] == []
                assert data["files"] == []
        finally:
            restricted.chmod(0o755)

    @pytest.mark.asyncio
    async def test_entries_include_mtime(self, tmp_path, mock_sel):
        """Each dir and file entry carries an integer mtime so the activity
        panel can offer a sort-by-date option."""
        (tmp_path / "alpha").mkdir()
        (tmp_path / "readme.md").write_text("hello")
        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.get("/api/browse-files", params={"path": str(tmp_path)})
            data = await resp.json()
            for entry in data["dirs"] + data["files"]:
                assert "mtime" in entry, entry
                assert isinstance(entry["mtime"], int)
                assert entry["mtime"] > 0

    @pytest.mark.asyncio
    async def test_entry_unstattable_mtime_degrades_to_zero(self, tmp_path, mock_sel):
        """A scandir entry whose stat() raises OSError (file removed mid-scan,
        permission race, broken symlink under follow_symlinks=True) still
        appears in the listing with mtime == 0; the directory listing must
        degrade gracefully rather than 500. Pins the OSError->mtime=0 contract
        that the happy-path test_entries_include_mtime does not exercise.
        """
        target = tmp_path / "racey.md"
        target.write_text("x")

        class _OSErrorEntry:
            name = "racey.md"
            path = str(target)

            def is_dir(self, follow_symlinks: bool = True) -> bool:
                return False

            def is_file(self, follow_symlinks: bool = True) -> bool:
                return True

            def stat(self, follow_symlinks: bool = True):
                raise OSError("stat raced (entry removed mid-scan)")

        with patch(
            "kiro_crew.dashboard.handlers.files.os.scandir",
            return_value=[_OSErrorEntry()],
        ):
            async with TestClient(TestServer(_make_app())) as client:
                resp = await client.get("/api/browse-files", params={"path": str(tmp_path)})
                # The unstattable entry must not break the whole listing.
                assert resp.status == 200
                data = await resp.json()
                entry = next(e for e in data["files"] if e["name"] == "racey.md")
                assert entry["mtime"] == 0

    @pytest.mark.asyncio
    async def test_unreadable_sibling_does_not_collapse_listing(self, tmp_path, mock_sel):
        """A child raising PermissionError on is_dir() (a TCC-protected dir,
        a permission-denied entry) is skipped while healthy siblings still
        list. The sort key stats every child, so an unguarded key empties
        the whole response instead of dropping one entry."""
        (tmp_path / "alpha").mkdir()
        (tmp_path / "readme.md").write_text("hello")

        class _Entry:
            def __init__(self, name, isdir):
                self.name = name
                self.path = str(tmp_path / name)
                self._isdir = isdir

            def is_dir(self, follow_symlinks: bool = True) -> bool:
                if self.name == "docker":
                    raise PermissionError(1, "Operation not permitted")
                return self._isdir

            def is_file(self, follow_symlinks: bool = True) -> bool:
                if self.name == "docker":
                    raise PermissionError(1, "Operation not permitted")
                return not self._isdir

            def stat(self, follow_symlinks: bool = True):
                return os.stat(self.path)

        entries = [_Entry("alpha", True), _Entry("docker", True), _Entry("readme.md", False)]
        with patch(
            "kiro_crew.dashboard.handlers.files.os.scandir",
            return_value=entries,
        ):
            async with TestClient(TestServer(_make_app())) as client:
                resp = await client.get("/api/browse-files", params={"path": str(tmp_path)})
                assert resp.status == 200
                data = await resp.json()
                assert {d["name"] for d in data["dirs"]} == {"alpha"}
                assert {f["name"] for f in data["files"]} == {"readme.md"}

    @pytest.mark.asyncio
    async def test_unclassifiable_sibling_is_skipped(self, tmp_path, mock_sel):
        """A child whose is_dir() answers False but is_file() raises is
        skipped rather than aborting the loop and dropping the healthy
        file that sorts after it."""
        (tmp_path / "alpha").mkdir()
        (tmp_path / "readme.md").write_text("hello")

        class _Entry:
            def __init__(self, name, isdir):
                self.name = name
                self.path = str(tmp_path / name)
                self._isdir = isdir

            def is_dir(self, follow_symlinks: bool = True) -> bool:
                return self._isdir

            def is_file(self, follow_symlinks: bool = True) -> bool:
                if self.name == "aardvark":
                    raise PermissionError(1, "Operation not permitted")
                return not self._isdir

            def stat(self, follow_symlinks: bool = True):
                return os.stat(self.path)

        entries = [_Entry("alpha", True), _Entry("aardvark", False), _Entry("readme.md", False)]
        with patch(
            "kiro_crew.dashboard.handlers.files.os.scandir",
            return_value=entries,
        ):
            async with TestClient(TestServer(_make_app())) as client:
                resp = await client.get("/api/browse-files", params={"path": str(tmp_path)})
                assert resp.status == 200
                data = await resp.json()
                assert {d["name"] for d in data["dirs"]} == {"alpha"}
                assert {f["name"] for f in data["files"]} == {"readme.md"}

    @pytest.mark.asyncio
    async def test_scan_does_not_run_on_the_event_loop(self, tmp_path, mock_sel):
        """The walk must execute off the loop thread — see the sibling dirs test."""
        (tmp_path / "alpha").mkdir()
        (tmp_path / "readme.md").write_text("hello")
        loop_thread = threading.get_ident()
        ran_on: list[int] = []

        def spy(base: str, skip: set[str], show_hidden: bool) -> tuple[list[dict], list[dict]]:
            ran_on.append(threading.get_ident())
            return _browse_files_sync(base, skip, show_hidden)

        with patch("kiro_crew.dashboard.handlers.files._browse_files_sync", spy):
            async with TestClient(TestServer(_make_app())) as client:
                resp = await client.get("/api/browse-files", params={"path": str(tmp_path)})
                assert resp.status == 200
                data = await resp.json()
                assert {d["name"] for d in data["dirs"]} == {"alpha"}
                assert {f["name"] for f in data["files"]} == {"readme.md"}
        assert ran_on, "the scan helper was never called"
        assert ran_on[0] != loop_thread


def _clock(monkeypatch, *reads: float, step: float | None = None) -> None:
    """Drive the listing's clock: the given reads in order, or *step* apart.

    Past the given reads the clock stays at the last one, so a test that gave too
    few never sees the clock run back.
    """
    from kiro_crew.dashboard.handlers import files

    queue = list(reads)
    now = {"t": reads[-1] if reads else 0.0}

    def monotonic() -> float:
        if queue:
            return queue.pop(0)
        value = now["t"]
        now["t"] += step if step is not None else 0.0
        return value

    monkeypatch.setattr(files, "_walk_monotonic", monotonic)


class TestTheListingDeadline:
    """A listing stops at its deadline instead of holding a transfer worker to the end."""

    def test_files_listing_stops_at_the_deadline(self, tmp_path, monkeypatch):
        for name in ("a.txt", "b.txt", "c.txt"):
            (tmp_path / name).write_text("x")
        # Deadline set at 0, three entries read by 3 s, the first one kept at 4 s,
        # the second reached at 11 s, past the 10 s deadline.
        _clock(monkeypatch, 0, 1, 2, 3, 4, 11, 12)

        dirs, files = _browse_files_sync(str(tmp_path), set(), bounded=True)

        assert [f["name"] for f in files] == ["a.txt"]
        assert getattr(files, "truncated", False) and getattr(dirs, "truncated", False)

    def test_a_listing_still_reading_the_folder_at_the_deadline_stops_there(
        self, tmp_path, monkeypatch
    ):
        for name in ("a.txt", "b.txt", "c.txt"):
            (tmp_path / name).write_text("x")
        # The second entry is read at 11 s: nothing more is read, sorted or kept.
        _clock(monkeypatch, 0, 1, 11)

        dirs, files = _browse_files_sync(str(tmp_path), set(), bounded=True)

        assert files == [] and dirs == []
        assert getattr(files, "truncated", False) and getattr(dirs, "truncated", False)

    def test_dirs_listing_stops_at_the_deadline(self, tmp_path, monkeypatch):
        from kiro_crew.dashboard.handlers.files import _browse_dirs_sync

        for name in ("a", "b", "c"):
            (tmp_path / name).mkdir()
        _clock(monkeypatch, 0, 1, 2, 3, 4, 11, 12)

        dirs = _browse_dirs_sync(str(tmp_path), set(), bounded=True)

        assert [d["name"] for d in dirs] == ["a"]
        assert getattr(dirs, "truncated", False)

    def test_a_listing_inside_the_deadline_is_whole(self, tmp_path, monkeypatch):
        for name in ("a.txt", "b.txt"):
            (tmp_path / name).write_text("x")
        _clock(monkeypatch, step=0.001)

        dirs, files = _browse_files_sync(str(tmp_path), set(), bounded=True)

        assert [f["name"] for f in files] == ["a.txt", "b.txt"]
        assert not getattr(files, "truncated", False)

    @pytest.mark.asyncio
    async def test_the_reply_says_it_stopped_early(self, tmp_path, mock_sel, monkeypatch):
        for name in ("a.txt", "b.txt"):
            (tmp_path / name).write_text("x")
        _clock(monkeypatch, 0, 1, 2, 3, 11)
        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.get(
                "/api/browse-files", params={"path": str(tmp_path), "deadline": "1"}
            )
            data = await resp.json()
        assert data["truncated"] is True
        assert [f["name"] for f in data["files"]] == ["a.txt"]

    def test_a_caller_that_did_not_ask_gets_the_whole_listing(self, tmp_path, monkeypatch):
        """An app or API caller may wait longer than the dashboard: no deadline for it."""
        for name in ("a.txt", "b.txt", "c.txt"):
            (tmp_path / name).write_text("x")
        _clock(monkeypatch, step=6.0)

        dirs, files = _browse_files_sync(str(tmp_path), set())

        assert [f["name"] for f in files] == ["a.txt", "b.txt", "c.txt"]
        assert not getattr(files, "truncated", False)

    @pytest.mark.asyncio
    async def test_the_route_without_deadline_lists_everything(
        self, tmp_path, mock_sel, monkeypatch
    ):
        for name in ("a.txt", "b.txt"):
            (tmp_path / name).write_text("x")
        _clock(monkeypatch, step=6.0)
        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.get("/api/browse-files", params={"path": str(tmp_path)})
            data = await resp.json()
        assert "truncated" not in data
        assert [f["name"] for f in data["files"]] == ["a.txt", "b.txt"]

    @pytest.mark.asyncio
    async def test_a_whole_reply_has_no_truncated_key(self, tmp_path, mock_sel):
        (tmp_path / "a.txt").write_text("x")
        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.get("/api/browse-files", params={"path": str(tmp_path)})
            data = await resp.json()
        assert "truncated" not in data
