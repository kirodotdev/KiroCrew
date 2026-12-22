"""Both knowledge embedders see ``config.local.json`` merged over ``config.json``.

``_create_embedder`` (the gateway's ingest embedder) and ``_get_knowledge_search`` (the MCP
server's search embedder) each read ``config.json`` and merge ``config.local.json`` over
that document, the overlay's keys winning, as the loader merges the two files. Each test
writes made-up files into the per-test data home and calls the real functions: no process,
no network.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Callable

import pytest

from kiro_crew import mcp_core
from kiro_crew.atomic_write import replace_with_retry
from kiro_crew.config.loader import _config_fingerprint, config_dir
from kiro_crew.dashboard.handlers import knowledge_lifecycle as kl
from kiro_crew.knowledge.embedder import InProcessEmbedder
from kiro_crew.testing.wait import wait_until

BASE = {"embed_content_budget": 1111, "embed_timeout_secs": 7}
OVERLAY = {"embed_content_budget": 1234, "embed_timeout_secs": 9}
BROKEN = '{"knowledge": {"embed_'
BOM = "\ufeff"


@pytest.fixture(autouse=True)
def _fresh_search_cache(_floor_monkeypatch):
    _floor_monkeypatch.setattr(mcp_core, "_KNOWLEDGE_CACHE", None)


def _text(knowledge: object) -> str:
    return json.dumps({"knowledge": knowledge})


def _put(name: str, text: str) -> Path:
    path = config_dir() / name
    path.write_text(text, encoding="utf-8")
    return path


def _write(name: str, knowledge: object) -> Path:
    return _put(name, _text(knowledge))


def _paths() -> tuple[Path, Path]:
    db_path = config_dir() / "workspace" / "knowledge" / "knowledge.db"
    db_path.parent.mkdir(parents=True, exist_ok=True)
    return db_path, config_dir() / "config.json"


def _tuning(embedder: object) -> tuple[float, int]:
    return embedder.timeout_secs, embedder.content_budget  # type: ignore[attr-defined]


def _ingest_embedder() -> tuple[float, int]:
    return _tuning(kl._create_embedder(None))


def _search_embedder() -> tuple[float, int]:
    db_path, cfg_path = _paths()
    store, embedder = mcp_core._get_knowledge_search(db_path, cfg_path)
    store.close()
    return _tuning(embedder)


def _defaults() -> tuple[float, int]:
    return _tuning(InProcessEmbedder())


EMBEDDER_READERS = pytest.mark.parametrize(
    "reader", [_ingest_embedder, _search_embedder], ids=["create_embedder", "get_knowledge_search"]
)


@EMBEDDER_READERS
def test_overlay_only_values_reach_the_embedder(reader):
    _write("config.local.json", OVERLAY)
    assert reader() == (9, 1234)


@EMBEDDER_READERS
def test_overlay_wins_when_both_files_set_a_value(reader):
    _write("config.json", BASE)
    _write("config.local.json", OVERLAY)
    assert reader() == (9, 1234)


@EMBEDDER_READERS
def test_a_key_the_overlay_leaves_out_keeps_the_base_value(reader):
    _write("config.json", BASE)
    _write("config.local.json", {"embed_content_budget": 1234})
    assert reader() == (7, 1234)


def test_overlay_edit_alone_rebuilds_the_cached_search_embedder():
    overlay = _write("config.local.json", {"embed_content_budget": 1111})
    assert _search_embedder()[1] == 1111
    before = overlay.stat()
    _write("config.local.json", {"embed_content_budget": 2222})
    os.utime(overlay, ns=(before.st_atime_ns, before.st_mtime_ns + 10_000_000_000))
    after = overlay.stat()
    assert after.st_size == before.st_size and after.st_mtime_ns != before.st_mtime_ns
    assert _search_embedder()[1] == 2222


def test_the_search_signature_reads_both_config_files_as_the_loaders_fingerprint_does():
    db_path, cfg_path = _paths()
    _write("config.json", BASE)
    assert mcp_core._knowledge_db_signature(db_path, cfg_path)[2:] == _config_fingerprint()
    _write("config.local.json", OVERLAY)
    assert mcp_core._knowledge_db_signature(db_path, cfg_path)[2:] == _config_fingerprint()


def _budget_after_a_quiet_edit(edit: Callable[[Path, os.stat_result], None]) -> int:
    """The search budget once *edit* changed a cached overlay and left its size and
    modification time as they were."""
    overlay = _write("config.local.json", {"embed_content_budget": 1111})
    assert _search_embedder()[1] == 1111
    before = overlay.stat()
    edit(overlay, before)
    after = overlay.stat()
    assert (after.st_size, after.st_mtime_ns) == (before.st_size, before.st_mtime_ns)
    return _search_embedder()[1]


def test_a_replace_that_keeps_size_and_time_rebuilds_the_cached_search_embedder():
    def replace(overlay: Path, before: os.stat_result) -> None:
        fresh = overlay.with_name("config.local.json.new")
        fresh.write_text(_text({"embed_content_budget": 2222}), encoding="utf-8")
        os.utime(fresh, ns=(before.st_atime_ns, before.st_mtime_ns))
        replace_with_retry(fresh, overlay)

    assert _budget_after_a_quiet_edit(replace) == 2222


@pytest.mark.skipif(sys.platform == "win32", reason="st_ctime_ns is the creation time there")
def test_a_rewrite_in_place_that_keeps_size_and_time_rebuilds_the_cached_search_embedder():
    def rewrite(overlay: Path, before: os.stat_result) -> None:
        def on_a_later_tick() -> bool:
            # File times tick coarsely: rewrite until the change time has moved.
            overlay.write_text(_text({"embed_content_budget": 2222}), encoding="utf-8")
            os.utime(overlay, ns=(before.st_atime_ns, before.st_mtime_ns))
            return overlay.stat().st_ctime_ns != before.st_ctime_ns

        wait_until(on_a_later_tick)

    assert _budget_after_a_quiet_edit(rewrite) == 2222


@pytest.mark.parametrize(
    ("base", "overlay", "expected"),
    [
        pytest.param(_text(BASE), _text(None), None, id="overlay-block-is-null"),
        pytest.param(_text(BASE), _text("made-up text"), None, id="overlay-block-is-text"),
        pytest.param('["made-up"]', _text(OVERLAY), (9, 1234), id="base-is-not-an-object"),
        pytest.param(BROKEN, _text(OVERLAY), (9, 1234), id="base-does-not-parse"),
        pytest.param(_text(BASE), BROKEN, (7, 1111), id="overlay-does-not-parse"),
        pytest.param(_text(BASE), '["made-up"]', (7, 1111), id="overlay-is-not-an-object"),
        pytest.param(BOM + _text(BASE), BOM + _text(OVERLAY), (9, 1234), id="byte-order-marks"),
    ],
)
def test_both_embedders_read_the_same_tuning(base, overlay, expected):
    """Search scores a query only against vectors of its own embedding signature, which
    folds in the budget, so the two embedders must read one answer from the same files.
    ``None`` stands for the built-in defaults: an overlay block that is not an object
    replaces the base block, as the loader merges the two documents."""
    _put("config.json", base)
    _put("config.local.json", overlay)
    want = _defaults() if expected is None else expected
    assert _ingest_embedder() == want
    assert _search_embedder() == want


@EMBEDDER_READERS
def test_control_base_only_value(reader):
    _write("config.json", OVERLAY)
    assert reader() == (9, 1234)


@EMBEDDER_READERS
def test_control_no_config_file_reads_the_defaults(reader):
    assert not (config_dir() / "config.json").exists()
    assert not (config_dir() / "config.local.json").exists()
    assert reader() == _defaults()
