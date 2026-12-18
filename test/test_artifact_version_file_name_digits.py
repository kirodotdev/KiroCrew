"""Only ``v<ASCII digits>.html`` files in ``versions/`` count as stored versions."""

from __future__ import annotations

import pytest

from kiro_crew.artifacts import ArtifactStore


@pytest.mark.parametrize("name", ["v\u0663.html", "v\u00b2.html", "v3.html\n"])
def test_stray_lookalike_files_are_not_versions(tmp_path, name):
    store = ArtifactStore(root=tmp_path / "artifacts")
    store.create(name="Looks", content="<p>1</p>", slug="looks")
    versions = store._artifact_dir("looks") / "versions"
    versions.mkdir(exist_ok=True)
    (versions / name).write_text("<p>x</p>", encoding="utf-8")
    assert 3 not in store.list_versions("looks")
