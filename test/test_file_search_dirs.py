"""Tests for directory results in FileIndex and /api/file-search.

Covers the folder @-mention feature: directory entries carry ``kind: "dir"``,
the ``kinds`` query param filters the result set, files outrank directories on
an otherwise equal score, and symlinked directories are resolved before the
sensitivity check.
"""

from __future__ import annotations

import os
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from dashboard_owner_helpers import as_owner

from kiro_crew.dashboard.file_index import FileIndex
from kiro_crew.dashboard.handlers import api_file_search
from kiro_crew.dashboard.handlers import files as files_mod


def _make_app(index=None) -> web.Application:
    app = web.Application()
    app.router.add_get("/api/file-search", api_file_search)
    state = MagicMock()
    state.file_indexes.ensure = AsyncMock(return_value=index)
    # A MagicMock attribute reads as a non-empty configured owner id, which no
    # caller can equal, so the owner gate would answer every row alike.
    state.owner_id = ""
    app["state"] = state
    return as_owner(app)


@pytest.fixture()
def mock_sel():
    with patch("kiro_crew.dashboard.handlers.sel") as m:
        m.return_value = MagicMock()
        yield m.return_value


def _populate(tmp_path):
    """Tree with directories and files sharing the "widget" stem."""
    (tmp_path / "widgets.py").write_text("x")
    wdir = tmp_path / "widgets"
    wdir.mkdir()
    (wdir / "button.py").write_text("y")
    nested = wdir / "widgetsinner"
    nested.mkdir()
    (nested / "leaf.py").write_text("z")
    # An empty directory: proof dirs are walked, not derived from file paths.
    (tmp_path / "widgetsempty").mkdir()
    # A dot-prefixed dir IS offered as a candidate: it must not be
    # descended into, but the directory itself is a valid @-mention target.
    (tmp_path / ".widgetshidden").mkdir()
    # Skip-listed dirs stay excluded from both descent and results -- including
    # the dot-prefixed skip-listed ones (.git, .cache, .venv), which the shared
    # _SKIP_DIRS names explicitly, since candidacy does not filter on a dot.
    nm = tmp_path / "node_modules"
    nm.mkdir()
    (nm / "widgetsdep").mkdir()
    (tmp_path / ".git").mkdir()
    (tmp_path / ".cache").mkdir()


def _scorer(q, name, rel):
    nl = name.lower()
    if q in nl:
        return 10.0
    if q in rel.lower():
        return 5.0
    return 0.0


class TestFileIndexDirs:
    @pytest.mark.asyncio
    async def test_index_includes_dir_entries(self, tmp_path):
        _populate(tmp_path)
        idx = FileIndex(str(tmp_path))
        await idx.build()
        try:
            results = idx.search("widgets", _scorer)
            by_name = {r["name"]: r for r in results}
            assert by_name["widgets"]["kind"] == "dir"
            assert by_name["widgets.py"]["kind"] == "file"
            # Directory entries report size 0 and a real mtime.
            assert by_name["widgets"]["size"] == 0
            assert by_name["widgets"]["mtime"] > 0
        finally:
            idx.stop()

    @pytest.mark.asyncio
    async def test_index_includes_empty_dir(self, tmp_path):
        """An empty dir has no files, so it can only appear if dirs are walked."""
        _populate(tmp_path)
        idx = FileIndex(str(tmp_path))
        await idx.build()
        try:
            names = {r["name"] for r in idx.search("widgetsempty", _scorer)}
            assert "widgetsempty" in names
        finally:
            idx.stop()

    @pytest.mark.asyncio
    async def test_index_kinds_filter(self, tmp_path):
        _populate(tmp_path)
        idx = FileIndex(str(tmp_path))
        await idx.build()
        try:
            dirs = idx.search("widgets", _scorer, 15, "dirs")
            assert dirs, "expected at least one directory hit"
            assert all(r["kind"] == "dir" for r in dirs)

            files = idx.search("widgets", _scorer, 15, "files")
            assert files, "expected at least one file hit"
            assert all(r["kind"] == "file" for r in files)

            both = {r["kind"] for r in idx.search("widgets", _scorer, 15, "all")}
            assert both == {"dir", "file"}
        finally:
            idx.stop()

    @pytest.mark.asyncio
    async def test_index_offers_dot_dirs_but_not_skip_dirs(self, tmp_path):
        """Dot-prefixed dirs ARE candidates; skip-listed dirs are not."""
        _populate(tmp_path)
        idx = FileIndex(str(tmp_path))
        await idx.build()
        try:
            names = {r["name"] for r in idx.search("widgets", _scorer, 50, "dirs")}
            assert ".widgetshidden" in names, "dot-prefixed dir must be offered as a candidate"
            assert "widgetsdep" not in names, "a dir inside node_modules is never descended into"
            assert "node_modules" not in names, "skip-listed dir must stay excluded from results"
        finally:
            idx.stop()

    @pytest.mark.asyncio
    async def test_index_dot_skip_dirs_are_not_offered(self, tmp_path):
        """A dot-prefixed SKIP-listed dir (.git, .cache) is never a candidate.

        Candidacy does not filter on a leading
        dot, so the shared _SKIP_DIRS must name .git/.cache/.venv explicitly --
        otherwise the indexed fast path would start offering them.
        """
        _populate(tmp_path)
        idx = FileIndex(str(tmp_path))
        await idx.build()
        try:
            for q in ("git", "cache"):
                names = {r["name"] for r in idx.search(q, _scorer, 50, "dirs")}
                assert f".{q}" not in names, f".{q} must never be offered as a candidate"
        finally:
            idx.stop()

    @pytest.mark.asyncio
    async def test_index_does_not_descend_into_dot_dirs(self, tmp_path):
        """A dot-dir is offered, but its CONTENTS are never walked."""
        hidden = tmp_path / ".secretcfg"
        hidden.mkdir()
        (hidden / "widgetsinside").mkdir()
        idx = FileIndex(str(tmp_path))
        await idx.build()
        try:
            names = {r["name"] for r in idx.search("widgets", _scorer, 50, "dirs")}
            assert ".secretcfg" not in names, "does not match query, not expected here"
            assert "widgetsinside" not in names, "must not descend into a dot-dir"
        finally:
            idx.stop()

    @pytest.mark.asyncio
    async def test_index_files_outrank_dirs_on_equal_score(self, tmp_path):
        """Equal score and equal name length: the file must sort first."""
        (tmp_path / "alpha").mkdir()
        (tmp_path / "alpha.x").write_text("x")

        def flat_scorer(q, name, rel):
            return 10.0 if q in name.lower() else 0.0

        idx = FileIndex(str(tmp_path))
        await idx.build()
        try:
            results = idx.search("alpha", flat_scorer)
            kinds = [r["kind"] for r in results]
            assert kinds[0] == "file", f"expected file first, got {results}"
        finally:
            idx.stop()

    @pytest.mark.asyncio
    async def test_index_dir_symlink_resolved_before_sensitive_check(self, tmp_path):
        """A symlink into a sensitive tree must be rejected on its real path."""
        _populate(tmp_path)
        link = tmp_path / "widgetslink"
        os.symlink(str(tmp_path / "widgets"), str(link))

        idx = FileIndex(str(tmp_path))
        real = os.path.realpath(str(link))

        def fake_sensitive(p):
            return os.path.realpath(p) == real

        with patch("kiro_crew.dashboard.file_index.is_sensitive_canonical_path", side_effect=fake_sensitive):
            entries, _ = idx._walk()
        names = {e[1] for e in entries if e[5] == "dir"}
        assert "widgetslink" not in names
        assert "widgets" not in names, "the symlink target shares the real path and must also be filtered"

    @pytest.mark.asyncio
    async def test_index_file_symlink_resolved_before_sensitive_check(self, tmp_path):
        """A symlinked FILE into a sensitive tree is rejected on its real path."""
        _populate(tmp_path)
        link = tmp_path / "widgetslink.py"
        os.symlink(str(tmp_path / "widgets.py"), str(link))

        idx = FileIndex(str(tmp_path))
        real = os.path.realpath(str(link))

        def fake_sensitive(p):
            return os.path.realpath(p) == real

        with patch("kiro_crew.dashboard.file_index.is_sensitive_canonical_path", side_effect=fake_sensitive):
            entries, _ = idx._walk()
        names = {e[1] for e in entries if e[5] == "file"}
        assert "widgetslink.py" not in names
        assert "widgets.py" not in names, "the symlink target shares the real path"


class TestApiFileSearchDirs:
    @pytest.mark.asyncio
    async def test_walk_fallback_returns_dirs(self, tmp_path, mock_sel):
        _populate(tmp_path)
        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.get(
                "/api/file-search", params={"q": "widgets", "project": str(tmp_path)}
            )
            assert resp.status == 200
            results = (await resp.json())["results"]
            by_name = {r["name"]: r for r in results}
            assert by_name["widgets"]["kind"] == "dir"
            assert by_name["widgets"]["size"] == 0
            assert by_name["widgets.py"]["kind"] == "file"

    @pytest.mark.asyncio
    async def test_walk_fallback_kinds_dirs_only(self, tmp_path, mock_sel):
        _populate(tmp_path)
        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.get(
                "/api/file-search",
                params={"q": "widgets", "kinds": "dirs", "project": str(tmp_path)},
            )
            results = (await resp.json())["results"]
            assert results
            assert all(r["kind"] == "dir" for r in results)

    @pytest.mark.asyncio
    async def test_walk_fallback_kinds_files_only(self, tmp_path, mock_sel):
        _populate(tmp_path)
        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.get(
                "/api/file-search",
                params={"q": "widgets", "kinds": "files", "project": str(tmp_path)},
            )
            results = (await resp.json())["results"]
            assert results
            assert all(r["kind"] == "file" for r in results)

    @pytest.mark.asyncio
    async def test_unknown_kinds_value_falls_back_to_all(self, tmp_path, mock_sel):
        _populate(tmp_path)
        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.get(
                "/api/file-search",
                params={"q": "widgets", "kinds": "bogus", "project": str(tmp_path)},
            )
            assert resp.status == 200
            kinds = {r["kind"] for r in (await resp.json())["results"]}
            assert kinds == {"dir", "file"}

    @pytest.mark.asyncio
    async def test_walk_fallback_offers_dot_dirs_but_not_skip_dirs(self, tmp_path, mock_sel):
        """The walk fallback offers dot-dirs but never skip-listed dirs."""
        _populate(tmp_path)
        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.get(
                "/api/file-search",
                params={"q": "widgets", "kinds": "dirs", "project": str(tmp_path)},
            )
            names = {r["name"] for r in (await resp.json())["results"]}
            assert ".widgetshidden" in names, "dot-prefixed dir must be offered as a candidate"
            assert "widgetsdep" not in names, "a dir inside node_modules is never descended into"
            assert "node_modules" not in names, "skip-listed dir must stay excluded from results"

    @pytest.mark.asyncio
    async def test_walk_fallback_dot_skip_dirs_are_not_offered(self, tmp_path, mock_sel):
        """The walk fallback never offers a dot-prefixed skip-listed dir.

        Same source of truth as the fast path (shared _SKIP_DIRS), so the two
        paths of this endpoint agree on .git/.cache/.venv.
        """
        _populate(tmp_path)
        async with TestClient(TestServer(_make_app())) as client:
            for q in ("git", "cache"):
                resp = await client.get(
                    "/api/file-search", params={"q": q, "kinds": "dirs", "project": str(tmp_path)}
                )
                names = {r["name"] for r in (await resp.json())["results"]}
                assert f".{q}" not in names, f".{q} must never be offered by the fallback"

    @pytest.mark.asyncio
    async def test_index_fast_path_forwards_kinds(self, tmp_path, mock_sel):
        """The fast path must pass the kinds param through to FileIndex.search."""
        _populate(tmp_path)
        idx = FileIndex(str(tmp_path))
        await idx.build()
        try:
            app = _make_app(index=idx)
            async with TestClient(TestServer(app)) as client:
                resp = await client.get(
                    "/api/file-search",
                    params={"q": "widgets", "kinds": "dirs", "project": str(tmp_path)},
                )
                data = await resp.json()
                assert data["root"] == os.path.realpath(str(tmp_path))
                assert data["results"]
                assert all(r["kind"] == "dir" for r in data["results"])
        finally:
            idx.stop()

    @pytest.mark.asyncio
    async def test_walk_fallback_file_symlink_resolved_before_sensitive_check(
        self, tmp_path, mock_sel
    ):
        """A symlinked FILE into a sensitive tree is rejected on its real path.

        The directory branch already resolved symlinks first; files must match so
        the two branches cannot disagree about what counts as sensitive.
        """
        _populate(tmp_path)
        link = tmp_path / "widgetslink.py"
        os.symlink(str(tmp_path / "widgets.py"), str(link))
        real = os.path.realpath(str(link))

        def fake_sensitive(p):
            return os.path.realpath(p) == real

        with patch(
            # api_file_search imports its walk gate locally from
            # kiro_crew.security, so the source module is the patch target.
            "kiro_crew.security.is_sensitive_canonical_path",
            side_effect=fake_sensitive,
        ):
            async with TestClient(TestServer(_make_app())) as client:
                resp = await client.get(
                    "/api/file-search",
                    params={"q": "widgets", "kinds": "files", "project": str(tmp_path)},
                )
                names = {r["name"] for r in (await resp.json())["results"]}
        assert "widgetslink.py" not in names
        assert "widgets.py" not in names, "the symlink target shares the real path"

    @pytest.mark.asyncio
    async def test_many_matching_dirs_do_not_starve_files(self, tmp_path, mock_sel):
        """Directories must not consume the whole candidate budget.

        A shared collection cap let a burst of matching directories fill it
        before any file was examined, so the best-scoring file was never even a
        candidate. The directories here score LOWER than the file, so a correct
        implementation returns the file regardless of ranking: the only way to
        lose it is to never collect it.
        """
        # max_collect is max_results * 10 = 150, so 400 matching directories
        # would exhaust it before the file was reached.
        for i in range(400):
            (tmp_path / f"zzz_widgets{i:03d}").mkdir()
        (tmp_path / "widgets.py").write_text("x")

        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.get(
                "/api/file-search", params={"q": "widgets", "project": str(tmp_path)}
            )
            results = (await resp.json())["results"]
        names = [r["name"] for r in results]
        assert "widgets.py" in names, "the file was crowded out by directory candidates"

    @pytest.mark.asyncio
    async def test_files_and_dirs_have_independent_scan_budgets(
            self, tmp_path, mock_sel, monkeypatch):
        """A file-heavy root must not starve the directory scan.

        A single shared scan counter let files spend the whole budget before any
        directory was examined, so directory search returned nothing even though
        it was enabled. Non-matching files are used so only the SCAN budget (not
        the candidate cap) is under test.

        Budgets patched DOWN (module-level exactly so tests can, per
        ``files.py``'s comment on ``_WALK_MAX_SCAN_SCOPED``) so a much smaller
        tree still exceeds them and exercises the same starvation path.
        """
        monkeypatch.setattr(files_mod, "_WALK_MAX_SCAN_SCOPED", 100)
        monkeypatch.setattr(files_mod, "_WALK_MAX_SCAN_UNSCOPED", 100)
        for i in range(200):
            (tmp_path / f"zz{i:04d}.py").write_text("x")
        (tmp_path / "widgets_dir").mkdir()

        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.get(
                "/api/file-search", params={"q": "widgets", "project": str(tmp_path)}
            )
            results = (await resp.json())["results"]
        names = [r["name"] for r in results]
        assert "widgets_dir" in names, "directory candidates were starved by the file scan"

    @pytest.mark.asyncio
    async def test_walk_stops_at_overall_scan_ceiling(self, tmp_path, mock_sel):
        """The walk must stop descending once the dirs-visited ceiling is hit.

        The per-kind budgets do not terminate the walk: on `kinds=all` the dir
        counter advances per directory NAME, so a deep tree with few dirs per
        level exhausts the file budget at level one while the dir half of the
        done-check stays false forever, and `os.walk` descends the whole tree.

        The tree must be DEEP AND NARROW. A wide tree does not reproduce it --
        the root's many directory names exhaust the dir budget immediately, which
        is why the flat 5,000-file budget test could not catch this.
        """
        cur = tmp_path
        levels = 30
        for d in range(levels):
            # A handful of files per level is enough to spend the (shrunk) file
            # budget; the bug is about depth, not file volume.
            for f in range(3):
                (cur / f"zz{d:02d}_{f}.py").write_text("x")
            cur = cur / f"n{d:02d}"
            cur.mkdir()

        real_walk = os.walk
        calls = {"n": 0}

        def counting_walk(*a, **kw):
            # Count yielded levels, not the call: os.walk is a generator, so this
            # measures how far the traversal actually got. Patched on the
            # handler's `os` -- patching os.scandir does nothing, since os.walk
            # bound it at import time.
            for item in real_walk(*a, **kw):
                calls["n"] += 1
                yield item

        with patch.object(files_mod, "_WALK_MAX_SCAN_SCOPED", 10_000), \
                patch.object(files_mod, "_WALK_MAX_DIRS_VISITED", 10), \
                patch.object(files_mod.os, "walk", counting_walk):
            async with TestClient(TestServer(_make_app())) as client:
                # Matches nothing, so no candidate cap can end the walk.
                resp = await client.get(
                    "/api/file-search", params={"q": "qqqnomatch", "project": str(tmp_path)}
                )
                assert resp.status == 200

        # The per-kind budget is left out of reach on purpose: a budget below the
        # level count would be exhausted by the directory names themselves and
        # mask the bug. So the ceiling (10) is the only thing that can stop the
        # walk. Unbounded, it descends all 31 levels.
        assert calls["n"] <= 12, (
            f"walk descended {calls['n']} directories of {levels + 1} -- the "
            "dirs-visited ceiling did not stop the traversal"
        )


class TestFileSearchWalkDeadline:
    """The file-search walk's wall-clock budget.

    The entry/dir ceilings (``_WALK_MAX_*``) bound how MANY filesystem calls the
    walk makes, not how LONG each one takes. On local disk a ceiling-reaching
    walk measured 4.20s worst, under the client's 15s deadline with ~3.6x
    headroom -- but that figure is local disk only. On an NFS/SSHFS-class mount
    each ``os.stat``/``scandir`` is a network round trip, so the same bounded
    number of calls can run many times longer and blow past the client bound,
    and its Retry re-enters the same bound, failing every attempt. The fix is a
    server-side wall-clock budget on the walk itself: it stops descending once
    the budget is spent and returns the partial set gathered so far.

    Worker-1 has no network mount, so these tests SIMULATE a slow store without
    sleeping: a fake monotonic clock is advanced one tick per directory
    ``os.walk`` yields, patched onto the module-level ``_walk_monotonic`` seam
    the walk reads (so only the walk's clock is faked, never the stdlib ``time``
    the event loop and other tests use). Driving the clock by yields instead of
    real elapsed time makes the deadline land on a CHOSEN yield, so the test does
    not depend on runner scheduling (tests-are-deterministic). The budget is
    patched DOWN to a few ticks; the production default is
    ``_WALK_TIME_BUDGET_SECS`` (10s).
    """

    @pytest.mark.asyncio
    async def test_a_slow_store_stops_the_walk_at_the_wall_clock_budget(
        self, tmp_path, mock_sel, monkeypatch
    ):
        """MEASUREMENT: the local-disk headroom does NOT hold on a slow store.

        Matches live BELOW the root (in nested directories), so collecting them
        requires descending. A slow store makes the per-directory latency sum
        past the walk budget before the deeper levels are reached: the walk stops
        early and never collects the deep matches. Without a time bound the walk
        descends the whole tree and finds them all. This test fails on main,
        where the walk has only count ceilings and no time bound.
        """
        # A root whose matches are all one level down: 6 subdirs, each holding a
        # matching dir. The walk yields the root first (no "widget" match there),
        # then must descend into each subdir to reach the matches.
        for parent in range(6):
            sub = tmp_path / f"sub{parent}"
            sub.mkdir()
            (sub / f"widget{parent}").mkdir()

        real_walk = files_mod.os.walk
        yields = {"n": 0}

        # A fake monotonic clock advanced one tick (1.0) per yielded directory,
        # NOT by real time. The walk reads it once to set its deadline (clock 0.0
        # -> deadline = budget below), then per directory; advancing the clock
        # inside the generator makes the deadline cross on a deterministic yield.
        clock = {"t": 0.0}

        def fake_monotonic() -> float:
            return clock["t"]

        def slow_walk(*a, **kw):
            for item in real_walk(*a, **kw):
                yields["n"] += 1
                clock["t"] += 1.0  # one "slow" directory worth of latency
                yield item

        # Budget 1.5 ticks: the root yield (clock 1.0, under 1.5) finds no match,
        # the first descent yield pushes the clock to 2.0 and the per-directory
        # deadline check stops the walk BEFORE the deeper matches are collected.
        # Dir/entry ceilings far above the tree size, so only time can stop it.
        with patch.object(files_mod, "_WALK_TIME_BUDGET_SECS", 1.5), \
                patch.object(files_mod, "_walk_monotonic", fake_monotonic), \
                patch.object(files_mod.os, "walk", slow_walk):
            async with TestClient(TestServer(_make_app())) as client:
                resp = await client.get(
                    "/api/file-search", params={"q": "widget", "project": str(tmp_path)}
                )
                assert resp.status == 200
                body = await resp.json()

        # The walk stopped on the budget: it consumed only the first couple of
        # os.walk yields, not the whole tree (7 directories: root + 6 subdirs).
        assert yields["n"] <= 2, (
            f"walk consumed {yields['n']} directory yields -- the wall-clock "
            "budget must stop it early, not let it drain the tree"
        )
        # And it therefore missed the deep matches a complete walk would return.
        assert len(body["results"]) < 6

    @pytest.mark.asyncio
    async def test_a_fast_store_walks_the_whole_tree(self, tmp_path, mock_sel, monkeypatch):
        """Control: with no artificial latency and the production-class budget, the
        same tree is walked in full and every nested match is returned."""
        for parent in range(6):
            sub = tmp_path / f"sub{parent}"
            sub.mkdir()
            (sub / f"widget{parent}").mkdir()

        with patch.object(files_mod, "_WALK_TIME_BUDGET_SECS", 10.0):
            async with TestClient(TestServer(_make_app())) as client:
                resp = await client.get(
                    "/api/file-search", params={"q": "widget", "project": str(tmp_path)}
                )
                assert resp.status == 200
                body = await resp.json()

        # The whole tree is walked, so every nested match is returned and the
        # response carries no truncation signal (there is no such field).
        assert len(body["results"]) == 6
        assert "truncated" not in body


def _populate_dot_dirs(tmp_path):
    """A project whose only ``tasks`` matches sit inside dot directories.

    Returns the project root. Only ``.kiro/specs`` and ``.kiro/steering``
    may be walked; every other ``tasks`` file here is in a directory that must
    stay closed, so finding one means the walk entered it.
    """
    project = tmp_path / "proj"
    spec = project / ".kiro" / "specs" / "login-flow"
    spec.mkdir(parents=True)
    (spec / "tasks.md").write_text("t")
    (spec / "requirements.md").write_text("r")
    steering = project / ".kiro" / "steering"
    steering.mkdir()
    (steering / "tasks-style.md").write_text("s")
    # Inside .kiro, but neither an opened child nor an opened child's content.
    settings = project / ".kiro" / "settings"
    settings.mkdir()
    (settings / "tasks-settings.md").write_text("x")
    (project / ".kiro" / "tasks-top.md").write_text("x")
    # Dot directories that stay closed.
    for closed in (".ssh", ".aws", ".vscode", ".github"):
        (project / closed).mkdir()
        (project / closed / f"tasks{closed}.md").write_text("x")
    (project / ".github" / "workflows").mkdir()
    (project / ".github" / "workflows" / "tasks-ci.yml").write_text("x")
    # A nested .git and a nested dot dir below an opened child stay closed too.
    (spec / ".git").mkdir()
    (spec / ".git" / "tasks-git.md").write_text("x")
    (spec / ".hidden").mkdir()
    (spec / ".hidden" / "tasks-hidden.md").write_text("x")
    return project


_OPENED_TASKS = {
    os.path.join(".kiro", "specs", "login-flow", "tasks.md"),
    os.path.join(".kiro", "steering", "tasks-style.md"),
}


def _assert_only_opened_dot_dirs_walked(rels):
    assert _OPENED_TASKS <= rels, f"expected the spec and steering files, got {sorted(rels)}"
    leaked = {r for r in rels if r.endswith((".md", ".yml")) and r not in _OPENED_TASKS}
    assert not leaked, f"a closed dot directory was walked: {sorted(leaked)}"


class TestOpenedDotDirs:
    """``.kiro/specs`` and ``.kiro/steering`` are walked; every other dot dir is not."""

    @pytest.mark.asyncio
    async def test_index_finds_spec_and_steering_files_only(self, tmp_path):
        project = _populate_dot_dirs(tmp_path)
        idx = FileIndex(str(project))
        await idx.build()
        try:
            rels = {os.path.relpath(r["path"], project) for r in idx.search("tasks", _scorer, 50, "files")}
        finally:
            idx.stop()
        _assert_only_opened_dot_dirs_walked(rels)

    @pytest.mark.asyncio
    async def test_walk_fallback_finds_spec_and_steering_files_only(self, tmp_path, mock_sel):
        project = _populate_dot_dirs(tmp_path)
        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.get(
                "/api/file-search",
                params={"q": "tasks", "kinds": "files", "limit": "50", "project": str(project)},
            )
            assert resp.status == 200
            rels = {os.path.relpath(r["path"], project) for r in (await resp.json())["results"]}
        _assert_only_opened_dot_dirs_walked(rels)

    @pytest.mark.asyncio
    async def test_index_offers_no_other_dir_inside_kiro(self, tmp_path):
        project = _populate_dot_dirs(tmp_path)
        idx = FileIndex(str(project))
        await idx.build()
        try:
            dirs = {os.path.relpath(e[0], project) for e in idx._entries if e[5] == "dir"}
        finally:
            idx.stop()
        assert os.path.join(".kiro", "specs") in dirs
        assert os.path.join(".kiro", "specs", "login-flow") in dirs
        assert os.path.join(".kiro", "settings") not in dirs
        assert os.path.join(".github", "workflows") not in dirs

    @pytest.mark.asyncio
    async def test_walk_fallback_offers_no_other_dir_inside_kiro(self, tmp_path, mock_sel):
        project = _populate_dot_dirs(tmp_path)
        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.get(
                "/api/file-search",
                params={"q": "settings", "kinds": "dirs", "project": str(project)},
            )
            rels = {os.path.relpath(r["path"], project) for r in (await resp.json())["results"]}
        assert os.path.join(".kiro", "settings") not in rels

    @pytest.mark.asyncio
    async def test_symlinked_specs_dir_does_not_escape_the_root(self, tmp_path, mock_sel):
        """A symlink at ``.kiro/specs``, or one below it, is never followed.

        The only symlink test of this class, so it alone is listed in
        ``test/requires-real-symlinks.txt``.
        """
        outside = tmp_path / "outside"
        (outside / "spec-a").mkdir(parents=True)
        (outside / "spec-a" / "tasks-outside.md").write_text("x")
        # The link IS .kiro/specs.
        linked_specs = tmp_path / "proj-a"
        (linked_specs / ".kiro").mkdir(parents=True)
        os.symlink(str(outside), str(linked_specs / ".kiro" / "specs"))
        # A real .kiro/specs holding a link to the outside tree.
        linked_child = tmp_path / "proj-b"
        (linked_child / ".kiro" / "specs" / "real").mkdir(parents=True)
        (linked_child / ".kiro" / "specs" / "real" / "tasks.md").write_text("t")
        os.symlink(str(outside), str(linked_child / ".kiro" / "specs" / "linked"))

        for project in (linked_specs, linked_child):
            idx = FileIndex(str(project))
            await idx.build()
            try:
                indexed = {r["name"] for r in idx.search("tasks", _scorer, 50, "files")}
            finally:
                idx.stop()
            async with TestClient(TestServer(_make_app())) as client:
                resp = await client.get(
                    "/api/file-search",
                    params={"q": "tasks", "kinds": "files", "project": str(project)},
                )
                walked = {r["name"] for r in (await resp.json())["results"]}
            assert "tasks-outside.md" not in indexed, f"the index followed a symlink out of {project}"
            assert "tasks-outside.md" not in walked, f"the walk fallback followed a symlink out of {project}"
        # The real spec next to the link is still found, so the walk did run.
        assert "tasks.md" in indexed and "tasks.md" in walked
