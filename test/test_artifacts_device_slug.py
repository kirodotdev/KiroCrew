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
    # Plant an artifact stored before the gate existed.
    monkeypatch.setattr(artifacts_disk, "WINDOWS_DEVICE_STEMS", frozenset())
    store.create(name="t", content="<p>x</p>", slug="con", kind="html")
    monkeypatch.setattr(artifacts_disk, "WINDOWS_DEVICE_STEMS", WINDOWS_DEVICE_STEMS)

    assert store.get_meta("con").slug == "con"
    store.delete("con")
    with pytest.raises(ArtifactNotFoundError):
        store.get_meta("con")


def test_ordinary_explicit_slug_still_works(store: ArtifactStore) -> None:
    assert store.create(name="t", content="<p>x</p>", slug="nul-x", kind="html").slug == "nul-x"
