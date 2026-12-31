"""Regression tests for whole-string UI overlay slug validation in AppManifest."""

from __future__ import annotations

from app_manifest_helpers import _valid_manifest

from kiro_crew.apps.manifest import AppManifest


def test_overlay_validation_rejects_trailing_newlines() -> None:
    clean = AppManifest.from_dict(
        _valid_manifest(
            ui={"overlays": [{"id": "quick-search-overlay", "replaces": "quick-search"}]}
        )
    )
    assert clean.validate() == []

    bad_id = AppManifest.from_dict(
        _valid_manifest(
            ui={"overlays": [{"id": "quick-search-overlay\n", "replaces": "quick-search"}]}
        )
    )
    assert any("ui overlay id must be kebab-case:" in err for err in bad_id.validate())

    bad_replaces = AppManifest.from_dict(
        _valid_manifest(
            ui={"overlays": [{"id": "quick-search-overlay", "replaces": "quick-search\n"}]}
        )
    )
    assert any("replaces must be kebab-case:" in err for err in bad_replaces.validate())
