"""Crew11 Dashboard JS extraction: packaged resource and byte-stable host patch.

Replaces historical 0.9.2 hashes with resource, label-data, syntax and App ownership invariants.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import pytest
from importlib.resources import files
from pathlib import Path

from kiro_byo.host import model_labels as crew11_model_labels


_LABELS = {"kiro-byo-type:tiga:sky": {
    "full": "Tiga · Sky", "type": "Sky", "group": "形态",
}}
def test_legacy_dashboard_js_is_separate_packaged_resource():
    asset = files("kiro_byo").joinpath("assets", "crew11_model_labels.js")
    template = asset.read_text(encoding="utf-8")
    assert template.count("__LABELS__") == 1
    assert template.count("__GAIA_PICKER_DESCRIPTIONS__") == 1
    assert template.count("__PROVIDER_GROUPS__") == 1
    assert template.count("__CLIENT_LATENCY__") == 1
    assert "<script" not in template and "</script>" not in template
    assert len(template.splitlines()) > 1000


def _assert_script_contract(script, labels, assets):
    # Compare every literal segment against the owned resource, not a hash of
    # the 0.9.2 implementation. Substituted data must round-trip independently.
    template = assets.joinpath("crew11_model_labels.js").read_text(encoding="utf-8")
    body = script.removeprefix('  <script id="kiro-byo-crew11-model-labels">\n').removesuffix('  </script>\n')
    assert script == '  <script id="kiro-byo-crew11-model-labels">\n' + body + '  </script>\n'
    assert "</script>" not in body.lower()
    raw = re.search(r"var LABELS = (.*);", body).group(1)
    assert json.loads(raw) == labels
    picker = re.search(r"var GAIA_PICKER_DESCRIPTIONS = (.*);", body).group(1)
    assert json.loads(picker) == crew11_model_labels.gaia_picker_descriptions()
    expected = {"__LABELS__": raw, "__GAIA_PICKER_DESCRIPTIONS__": picker,
                "__PROVIDER_GROUPS__": assets.joinpath("crew11_provider_groups.js").read_text(encoding="utf-8"),
                "__CLIENT_LATENCY__": assets.joinpath("crew11_ui_timing.js").read_text(encoding="utf-8")}
    pieces = re.split(r"(__LABELS__|__GAIA_PICKER_DESCRIPTIONS__|__PROVIDER_GROUPS__|__CLIENT_LATENCY__)", template)
    assert body == "".join(expected.get(piece, piece) for piece in pieces)
    if shutil.which("node"):
        subprocess.run(["node", "--check", "-"], input=body, text=True, check=True, capture_output=True)


def test_dashboard_patch_preserves_resource_and_label_contract():
    assets = files("kiro_byo").joinpath("assets")
    for labels in ({}, _LABELS, {"evil": {"full": "</script><script>__CLIENT_LATENCY__ & __PROVIDER_GROUPS__"}}):
        script = crew11_model_labels._script(labels)
        _assert_script_contract(script, labels, assets)
        block = crew11_model_labels.block(labels)
        assert block.count(crew11_model_labels.START) == block.count(crew11_model_labels.END) == 1
        assert block.count(script) == 1


def test_explicit_app_resource_path_uses_same_template(tmp_path):
    assets = Path(__file__).resolve().parents[1] / "src" / "kiro_byo" / "assets"
    asset = assets / "crew11_ui_timing.js"
    assert crew11_model_labels._script(_LABELS, timing_asset=asset) == crew11_model_labels._script(_LABELS)
    assert crew11_model_labels.block(_LABELS, timing_asset=asset) == crew11_model_labels.block(_LABELS)
    for name in ("crew11_model_labels.js", "crew11_provider_groups.js", "crew11_ui_timing.js"):
        (tmp_path / name).write_bytes((assets / name).read_bytes())
    custom = tmp_path / asset.name
    custom.write_text(custom.read_text(encoding="utf-8") + "\n/* app-owned timing marker */\n", encoding="utf-8")
    script = crew11_model_labels._script(_LABELS, timing_asset=custom)
    assert "app-owned timing marker" in script
    _assert_script_contract(script, _LABELS, tmp_path)
