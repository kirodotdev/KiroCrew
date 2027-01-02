"""The guide catalog's readers of the UI index use the parse ``find_ui`` already holds.

A chat server's first ``find_ui`` loads the index (``ui_index_load.load_index``), then
its records ask the guide catalog, whose readers each parsed the same megabyte again.
They now take the held parse when it was read from the same file as it is now; the
answers must be the ones a fresh read gives.
"""

from __future__ import annotations

import json
import os

import pytest

from kiro_crew import guide_catalog, ui_index, ui_index_load

_READERS = (
    guide_catalog.ui_show_plans,
    guide_catalog.ui_build_manifest,
    guide_catalog.ui_find_routes,
    guide_catalog.ui_auto_tier,
)


def _answers() -> list[object]:
    for reader in _READERS:
        reader.cache_clear()
    guide_catalog._location_ids_cache.clear()
    return [*(reader() for reader in _READERS), guide_catalog._ui_find_index_facts()]


@pytest.fixture
def no_held_index(monkeypatch):
    monkeypatch.setitem(ui_index_load._cache, "key", None)
    monkeypatch.setitem(ui_index_load._cache, "index", None)
    yield
    for reader in _READERS:  # nothing a test read stays cached for the next one
        reader.cache_clear()
    guide_catalog._location_ids_cache.clear()


def _committed_parses(monkeypatch) -> list[str]:
    committed = guide_catalog._UI_INDEX_PATH.read_text(encoding="utf-8")
    parses: list[str] = []
    loads = json.loads

    def counted(text, *args, **kwargs):
        if text == committed:
            parses.append(text)
        return loads(text, *args, **kwargs)

    monkeypatch.setattr(guide_catalog.json, "loads", counted)
    return parses


def test_the_readers_answer_from_the_held_index_as_from_a_fresh_read(no_held_index, monkeypatch):
    fresh = _answers()
    index = ui_index.load_index(guide_catalog._UI_INDEX_PATH, auto_path=None)
    parses = _committed_parses(monkeypatch)
    held = _answers()
    assert held == fresh
    assert not parses
    assert guide_catalog._ui_index_payload() is index.raw


def test_an_index_changed_since_it_was_held_is_read_again(no_held_index, monkeypatch, tmp_path):
    target = tmp_path / "ui-index.generated.json"
    target.write_text(guide_catalog._UI_INDEX_PATH.read_text(encoding="utf-8"), encoding="utf-8")
    monkeypatch.setattr(guide_catalog, "_UI_INDEX_PATH", target)
    held = ui_index.load_index(target, auto_path=None)
    assert guide_catalog._ui_index_payload() is held.raw
    st = target.stat()
    os.utime(target, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000_000))
    assert target.stat().st_mtime_ns != st.st_mtime_ns
    parses = _committed_parses(monkeypatch)
    again = guide_catalog._ui_index_payload()
    assert again is not held.raw and len(parses) == 1
    assert "input_digest" not in again
    assert guide_catalog._ui_index_payload(digest=True)["input_digest"] == held.raw["input_digest"]


def test_no_held_index_reads_the_file(no_held_index, monkeypatch):
    parses = _committed_parses(monkeypatch)
    payload = guide_catalog._ui_index_payload()
    assert len(parses) == 1
    assert isinstance(payload, dict) and "locations" in payload
