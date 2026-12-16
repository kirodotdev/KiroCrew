"""An upgraded install that stores ``memory.lesson_origin_gate: "off"`` is told so.

Builds before 0.16 wrote every default into ``config.json``, so an install that
upgrades to a build where the default is ``enforce`` keeps the old ``off`` with
bytes nobody chose. ``off`` is also the gate's documented rollback, so the registry
row only reports it: the startup notice, ``kirocrew config defaults`` and ``doctor``
name it until the operator answers, and nothing rewrites it.
"""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

import pytest
from test_cli_config_defaults import _args, _run

from kiro_crew.config import loader as L
from kiro_crew.config import superseded_defaults as SD
from kiro_crew.config.memory_sections import MemoryConfig

KEY = "memory.lesson_origin_gate"


def _config(stamp: str) -> dict:
    return {
        "meta": {"lastTouchedVersion": stamp, "lastTouchedAt": "2026-12-01T00:00:00+00:00"},
        "memory": {"lesson_origin_gate": "off"},
    }


@pytest.fixture
def home(tmp_path: Path) -> Path:
    d = tmp_path / "crew"
    d.mkdir()
    (d / "config.json").write_text(json.dumps(_config("0.15.0")), encoding="utf-8")
    return d


def _on_disk(home: Path) -> dict:
    return json.loads((home / "config.json").read_text(encoding="utf-8"))


def test_the_row_is_report_only_and_ends_at_the_live_default():
    row = next(e for e in SD.SUPERSEDED_DEFAULTS if e.dotted_key == KEY)
    assert (row.old_default, row.new_default, row.auto_adopt) == ("off", "enforce", False)
    assert MemoryConfig().lesson_origin_gate == row.new_default


def test_an_upgraded_off_is_reported():
    drifted = [e.dotted_key for e in SD.superseded_default_drift(_config("0.15.0"), acked={})]
    assert drifted == [KEY]


@pytest.mark.parametrize("stored", ["enforce", "shadow"])
def test_a_stored_enforce_or_shadow_is_not_reported(stored):
    data = _config("0.15.0")
    data["memory"]["lesson_origin_gate"] = stored
    assert SD.superseded_default_drift(data, acked={}) == []


def test_the_gateway_restamp_does_not_end_the_report(home, monkeypatch):
    """Every gateway start restamps ``config.json``; the unanswered off stays reported."""
    monkeypatch.setattr(L, "config_path", lambda: home / "config.json")
    monkeypatch.setattr(L, "config_dir", lambda: home)
    monkeypatch.setattr(L, "config_local_path", lambda: home / "config.local.json")
    L._invalidate_config_cache()

    assert L.refresh_config_meta_stamp() is True
    stored = _on_disk(home)
    assert stored["meta"]["lastTouchedVersion"] != "0.15.0"
    assert stored["memory"]["lesson_origin_gate"] == "off"
    assert [e.dotted_key for e in SD.superseded_default_drift(stored, acked={})] == [KEY]


def test_config_defaults_lists_it_and_keep_silences_it_without_a_rewrite(home, capsys):
    _run(_args(), home)
    out = capsys.readouterr().out
    assert KEY in out and '"enforce"' in out and "#48470" in out

    _run(_args(keys=[KEY], keep=True), home)
    capsys.readouterr()

    stored = _on_disk(home)
    assert stored["memory"]["lesson_origin_gate"] == "off"
    with patch("kiro_crew.config.loader.config_dir", return_value=home):
        assert SD.acked_superseded() == {KEY: "off"}
        assert SD.superseded_default_drift(stored) == []
