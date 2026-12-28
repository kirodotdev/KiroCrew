"""A new artifact may not claim a Windows device name as its slug.

Windows reports ``nul`` as present in every folder, so a store that only
checked ``exists()`` would call the slug taken. The claim refuses every
device stem on every platform, naming the reserved name, and an artifact
already stored under one stays readable and deletable.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from kiro_crew import artifacts_disk
from kiro_crew.artifacts import ArtifactNotFoundError, ArtifactStore, ArtifactValidationError
from kiro_crew.constants import WINDOWS_DEVICE_STEMS


@pytest.fixture
def store(tmp_path: Path) -> ArtifactStore:
    return ArtifactStore(root=tmp_path / "artifacts")


@pytest.mark.parametrize("stem", sorted(WINDOWS_DEVICE_STEMS))
def test_explicit_device_slug_is_refused_by_name(store: ArtifactStore, stem: str) -> None:
    with pytest.raises(ArtifactValidationError, match=rf"^invalid slug '{stem}': reserved Windows"):
        store.create(name="t", content="<p>x</p>", slug=stem, kind="html")
    with pytest.raises(ArtifactNotFoundError):
        store.get_meta(stem)


def test_existing_device_slug_stays_readable_and_deletable(
    store: ArtifactStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A portable slug stands in for a stored device name, so the planted
    # directory is real on every host; the reserved set then grows to cover it.
    store.create(name="t", content="<p>x</p>", slug="legacy", kind="html")
    monkeypatch.setattr(artifacts_disk, "WINDOWS_DEVICE_STEMS", WINDOWS_DEVICE_STEMS | {"legacy"})
    with pytest.raises(ArtifactValidationError, match=r"^invalid slug 'legacy': reserved"):
        store.create(name="t", content="<p>x</p>", slug="legacy", kind="html")

    assert store.get_meta("legacy").slug == "legacy"
    store.delete("legacy")
    with pytest.raises(ArtifactNotFoundError):
        store.get_meta("legacy")


def test_ordinary_explicit_slug_still_works(store: ArtifactStore) -> None:
    assert store.create(name="t", content="<p>x</p>", slug="nul-x", kind="html").slug == "nul-x"
