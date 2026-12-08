"""A hosted feature-video manifest's release, ids, names and digests are judged whole.

``_RELEASE_RE``, ``_SAFE_BASENAME_RE`` and ``_SHA256_RE`` end in ``$``, which also
matches just before a final newline, so every check of one uses ``fullmatch``.
"""

from __future__ import annotations

import pytest
from feature_videos_hosted_helpers import _CLIP_SHA, _document, _entry

from kiro_crew import feature_videos_manifest as manifest_mod

NEWLINE = chr(10)


def _entry_ids(doc: dict) -> list[str]:
    parsed = manifest_mod.parse_manifest(doc)
    assert parsed is not None
    return [entry.id for entry in parsed.entries]


def test_the_well_formed_document_keeps_its_entry() -> None:
    assert _entry_ids(_document()) == ["hosted-clip"]


def test_a_release_with_a_trailing_newline_rejects_the_manifest() -> None:
    assert manifest_mod.parse_manifest(_document(release="0.6.0" + NEWLINE)) is None


def test_a_release_with_a_trailing_newline_names_no_cache_folder() -> None:
    assert manifest_mod.release_dir("0.6.0").name == "0.6.0"
    with pytest.raises(ValueError, match="unsafe release folder name"):
        manifest_mod.release_dir("0.6.0" + NEWLINE)


@pytest.mark.parametrize(
    "overrides",
    [
        {"id": "hosted-clip" + NEWLINE},
        {"sha256": _CLIP_SHA + NEWLINE},
        {"poster_sha256": _CLIP_SHA + NEWLINE},
    ],
)
def test_an_entry_value_with_a_trailing_newline_drops_the_entry(overrides: dict) -> None:
    assert _entry_ids(_document(entries=[_entry(**overrides)])) == []


def test_a_media_name_with_a_trailing_newline_is_not_safe() -> None:
    assert manifest_mod.is_safe_media_name("hosted-clip.mp4")
    assert not manifest_mod.is_safe_media_name("hosted-clip.mp4" + NEWLINE)
