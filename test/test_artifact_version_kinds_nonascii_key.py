"""A non-ASCII-digit key in ``version_kinds`` must not break trimming on update."""

from __future__ import annotations

import json

from kiro_crew.artifacts import MAX_VERSIONS, ArtifactStore


def test_update_trims_version_kinds_with_superscript_digit_key(tmp_path):
    store = ArtifactStore(root=tmp_path / "artifacts")
    store.create(name="Kinds", content="<p>v1</p>", slug="kinds")
    meta = store._artifact_dir("kinds") / "meta.json"
    raw = json.loads(meta.read_text(encoding="utf-8"))
    raw["version_kinds"] = {str(i): "html" for i in range(1, MAX_VERSIONS + 5)}
    raw["version_kinds"]["\u00b2"] = "html"
    meta.write_text(json.dumps(raw), encoding="utf-8")
    art = store.update("kinds", content="<p>v2</p>")
    assert "\u00b2" not in art.version_kinds


def test_update_drops_an_oversized_version_kinds_key_instead_of_raising(tmp_path):
    store = ArtifactStore(root=tmp_path / "artifacts")
    store.create(name="Kinds", content="<p>v1</p>", slug="kinds")
    meta = store._artifact_dir("kinds") / "meta.json"
    raw = json.loads(meta.read_text(encoding="utf-8"))
    raw["version_kinds"] = {str(i): "html" for i in range(1, MAX_VERSIONS + 5)}
    raw["version_kinds"]["9" * 5000] = "html"
    meta.write_text(json.dumps(raw), encoding="utf-8")
    art = store.update("kinds", content="<p>v2</p>")
    assert "9" * 5000 not in art.version_kinds
