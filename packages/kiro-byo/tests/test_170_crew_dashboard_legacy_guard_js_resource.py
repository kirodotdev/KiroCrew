"""Frozen 0.7.3 Crew legacy guard rendering, before the JS resource split.

This old host contract is intentionally retained even though new installs use
Crew11's HTML guard injection path. A removed asset must fail closed.
"""
from __future__ import annotations

import hashlib
import json
from importlib.resources import files
from pathlib import Path
from unittest.mock import patch

import pytest

from kiro_byo.host import crew_dashboard_patch as guard
from kiro_byo.paths import use_app_home

_LABELS = {
    "kiro-byo-type:tiga:sky": {"full": "Tiga · Sky", "type": "Sky Type", "group": "形态"},
    "kiro-byo-type:dyna:miracle": {"full": "Dyna · Miracle", "type": "Miracle Type", "group": "形态"},
}
_BASELINE = {
    "empty": "fb95c808f15d52f9264f980049780a056cb0a4ecbd576e275fb731b1e14cc262",
    "labels": "3399f3507711bddc44c72a9b061a02925b35fee369618e5302827c4621962264",
    "block_empty": "f1a3501d4cc3db14ec02744099e8d7d39f5fb6ed3006d3dd6cd48af9cd76c08d",
    "block_labels": "d6b9a749fa1d1cec5091dbc4b3622fd69b90b5c61a85bab9c07a69e9445cf227",
}

def _sha(content: str) -> str:
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def test_legacy_guard_asset_is_a_separate_packaged_js_resource():
    template = files("kiro_byo").joinpath("assets", "crew_dashboard_model_labels.js").read_text(encoding="utf-8")
    assert len(template.splitlines()) >= 360
    assert '<script' not in template and '</script>' not in template
    for marker in ("__BYO_GUARD_PREFIX__", "__BYO_GUARD_LABELS__", "__BYO_GUARD_SEPARATOR__"):
        assert template.count(marker) == 1


def test_legacy_guard_renders_bit_for_bit_like_frozen_baseline(tmp_path: Path):
    # The guard's host captions are locale-resolved; the frozen baseline is the
    # zh-CN rendering. Pin the locale so the hash does not depend on the
    # developer machine's ambient UI preference.
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "providers.json").write_text(
        json.dumps({"preferences": {"ui_language": "zh-CN"}}), encoding="utf-8"
    )
    with use_app_home(tmp_path):
        assert _sha(guard._label_script({})) == _BASELINE["empty"]
        assert _sha(guard._label_script(_LABELS)) == _BASELINE["labels"]
        assert _sha(guard.guard_block({})) == _BASELINE["block_empty"]
        assert _sha(guard.guard_block(_LABELS)) == _BASELINE["block_labels"]


def test_missing_guard_asset_fails_closed(tmp_path: Path):
    with patch("importlib.resources.files", return_value=tmp_path):
        with pytest.raises(guard.DashboardPatchError, match="Dashboard guard resource unavailable"):
            guard._label_script(_LABELS)
