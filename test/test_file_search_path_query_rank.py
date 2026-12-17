"""An ``@`` query that names a path ranks the file whose path holds it verbatim first.

A query holding a path separator (``src/app.py``, ``src/app``, ``src/``) names a
path: no file name holds the platform's separator, so such a query reaches no
name tier, and the ``\\`` scorer cases stand in for Windows paths. Its contiguous
match in a root-relative path takes the name-substring tier, which outranks
every scattered subsequence match, on both result paths (the walk fallback and
the index fast path). A query without a separator keeps the plain path tier
below every name tier, so a folder fragment such as ``cfg`` does not lift the
files of a ``cfg`` folder above an abbreviation hit like ``config.py``.
"""

from __future__ import annotations

import os
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from dashboard_owner_helpers import as_owner

from kiro_crew.dashboard.file_api.search import _fuzzy_score
from kiro_crew.dashboard.file_index import FileIndex
from kiro_crew.dashboard.handlers import api_file_search


def _make_app(index=None) -> web.Application:
    app = web.Application()
    app.router.add_get("/api/file-search", api_file_search)
    state = MagicMock()
    state.file_indexes.ensure = AsyncMock(return_value=index)
    state.owner_id = ""
    app["state"] = state
    return as_owner(app)


@pytest.fixture()
def mock_sel():
    with patch("kiro_crew.dashboard.handlers.sel") as m:
        m.return_value = MagicMock()
        yield m.return_value


def _tree(root):
    """``src/app.py`` plus files whose paths hold the queries below only scattered."""
    (root / "src").mkdir()
    (root / "src" / "app.py").write_text("x")
    for sub in ("api", "admin", "parts", "apps_old"):
        (root / "src" / sub).mkdir()
        (root / "src" / sub / "app.py").write_text("x")
    (root / "scripts" / "rc").mkdir(parents=True)
    (root / "scripts" / "rc" / "app.py").write_text("x")
    return str(root / "src" / "app.py")


# Typed with this platform's separator: a root-relative path uses ``os.sep``.
QUERIES = tuple(q.replace("/", os.sep) for q in ("src/app.py", "src/app", "src/"))


def _looser_rows_above(results, exact_path, query, root):
    """Rows ranked above *exact_path* whose relative path does NOT contain *query*."""
    paths = [r["path"] for r in results]
    assert exact_path in paths, f"exact file missing from {paths}"
    above = results[: paths.index(exact_path)]
    return [r["path"] for r in above if query not in os.path.relpath(r["path"], root).lower()]


@pytest.mark.parametrize(
    ("q", "exact_rel", "loose_rel"),
    [
        ("src/app.py", "src/app.py", "src/api/app.py"),
        ("src/app", "src/app.py", "src/api/app.py"),
        ("src\\app.py", "src\\app.py", "src\\api\\app.py"),
    ],
)
def test_scorer_ranks_a_path_substring_above_a_path_subsequence(q, exact_rel, loose_rel):
    exact = _fuzzy_score(q, "app.py", exact_rel)
    loose = _fuzzy_score(q, "app.py", loose_rel)
    assert loose > 0
    assert exact > loose, f"exact path scored {exact:.2f}, loose subsequence {loose:.2f}"


def test_a_long_name_on_the_typed_path_outranks_a_short_scattered_name():
    long_name = "a" * 60
    exact = _fuzzy_score("src/a", long_name, "src/" + long_name)
    loose = _fuzzy_score("src/a", "a", "src/x/a")
    assert exact > loose > 0, f"exact path scored {exact:.2f}, loose subsequence {loose:.2f}"


def test_a_single_token_folder_fragment_keeps_the_name_tiers_first():
    abbreviation = _fuzzy_score("cfg", "config.py", "config.py")
    folder = _fuzzy_score("cfg", "loader.py", "src/cfg/loader.py")
    assert (
        abbreviation > folder > 0
    ), f"config.py scored {abbreviation:.2f}, src/cfg/loader.py {folder:.2f}"


@pytest.mark.asyncio
@pytest.mark.parametrize("query", QUERIES)
async def test_walk_fallback_ranks_the_typed_path_first(tmp_path, mock_sel, query):
    exact = _tree(tmp_path)
    async with TestClient(TestServer(_make_app())) as client:
        resp = await client.get("/api/file-search", params={"q": query, "project": str(tmp_path)})
        results = (await resp.json())["results"]
    looser = _looser_rows_above(results, exact, query, str(tmp_path))
    assert looser == [], f"{len(looser)} looser rows ranked above the typed path: {looser}"


@pytest.mark.asyncio
@pytest.mark.parametrize("query", QUERIES)
async def test_index_fast_path_ranks_the_typed_path_first(tmp_path, mock_sel, query):
    exact = _tree(tmp_path)
    idx = FileIndex(os.path.realpath(str(tmp_path)))
    await idx.build()
    try:
        async with TestClient(TestServer(_make_app(idx))) as client:
            resp = await client.get(
                "/api/file-search", params={"q": query, "project": str(tmp_path)}
            )
            results = (await resp.json())["results"]
    finally:
        idx.stop()
    root = os.path.realpath(str(tmp_path))
    looser = _looser_rows_above(results, os.path.realpath(exact), query, root)
    assert looser == [], f"{len(looser)} looser rows ranked above the typed path: {looser}"
