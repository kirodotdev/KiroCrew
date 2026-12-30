"""The bench's wait for the gateway's saved memory index (test/perf/tool_concurrency/index_wait.py)."""

from __future__ import annotations

import importlib.util

import pytest
from source_corpus import repo_root


def _index_wait():
    path = repo_root() / "test" / "perf" / "tool_concurrency" / "index_wait.py"
    spec = importlib.util.spec_from_file_location("tool_concurrency_index_wait", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_bench_goes_on_once_the_gateway_saved_its_index(tmp_path) -> None:
    index_dir = tmp_path / "memory.db.index"
    (index_dir / "gen-1").mkdir(parents=True)
    (index_dir / "gen-1" / "vectors.usearch").write_bytes(b"")
    (index_dir / "current").write_text("gen-1\n", encoding="utf-8")

    _index_wait().await_index_saved(index_dir, 1.0)


@pytest.mark.parametrize("state", ["no-index", "building"])
def test_an_index_the_gateway_never_saves_fails_the_bench(tmp_path, state) -> None:
    index_dir = tmp_path / "memory.db.index"
    if state == "building":
        (index_dir / "gen-1").mkdir(parents=True)
        (index_dir / "current").write_text("gen-1\n", encoding="utf-8")

    with pytest.raises(TimeoutError, match="saved no memory index"):
        _index_wait().await_index_saved(index_dir, 0.6)
