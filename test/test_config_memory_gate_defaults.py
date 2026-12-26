"""An upgraded install that stores ``"off"`` for a memory gate that now defaults to ``enforce``.

Older builds wrote every default into ``config.json``, so an install that upgrades keeps
the old ``off`` with bytes nobody chose. ``off`` is also each gate's documented rollback,
so the registry rows only report it: the startup notice, ``kirocrew config defaults`` and
``doctor`` name it until the operator answers, and nothing rewrites it.
"""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

import pytest
from test_cli_config_defaults import _args, _run

from kiro_crew.config import superseded_defaults as SD
from kiro_crew.config.memory_sections import MemoryConfig

KEYS = (
    "memory.fact_origin_gate",
    "memory.member_lesson_dedup",
    "memory.kind_routing",
    "memory.lesson_fold",
    "memory.rule_authority_order",
    "memory.relevance_rule",
)


def _config(key: str, stored: str) -> dict:
    return {
        "meta": {"lastTouchedVersion": "0.15.0", "lastTouchedAt": "2026-12-01T00:00:00+00:00"},
        "memory": {key.split(".")[1]: stored},
    }


@pytest.fixture
def home(tmp_path: Path) -> Path:
    d = tmp_path / "crew"
    d.mkdir()
    (d / "config.json").write_text(json.dumps(_config(KEYS[0], "off")), encoding="utf-8")
    return d


@pytest.mark.parametrize("key", KEYS)
def test_the_row_is_report_only_and_ends_at_the_live_default(key):
    rows = {e.dotted_key: e for e in SD.SUPERSEDED_DEFAULTS}
    assert key in rows
    row = rows[key]
    assert (row.old_default, row.new_default, row.auto_adopt) == ("off", "enforce", False)
    assert getattr(MemoryConfig(), key.split(".")[1]) == row.new_default
    assert row.applies is None and row.note


@pytest.mark.parametrize("key", KEYS)
def test_an_upgraded_off_is_reported(key):
    drifted = [e.dotted_key for e in SD.superseded_default_drift(_config(key, "off"), acked={})]
    assert drifted == [key]


@pytest.mark.parametrize("stored", ["enforce", "shadow"])
@pytest.mark.parametrize("key", KEYS)
def test_a_stored_enforce_or_shadow_is_not_reported(key, stored):
    assert SD.superseded_default_drift(_config(key, stored), acked={}) == []


def test_config_defaults_lists_both_and_keep_silences_one_without_a_rewrite(home, capsys):
    data = _config(KEYS[0], "off")
    data["memory"]["member_lesson_dedup"] = "off"
    (home / "config.json").write_text(json.dumps(data), encoding="utf-8")

    _run(_args(), home)
    out = capsys.readouterr().out
    assert all(key in out for key in KEYS[:2]) and "#53167" in out

    _run(_args(keys=[KEYS[1]], keep=True), home)
    capsys.readouterr()

    stored = json.loads((home / "config.json").read_text(encoding="utf-8"))
    assert stored["memory"]["member_lesson_dedup"] == "off"
    with patch("kiro_crew.config.loader.config_dir", return_value=home):
        assert SD.acked_superseded() == {KEYS[1]: "off"}
        assert [e.dotted_key for e in SD.superseded_default_drift(stored)] == [KEYS[0]]
