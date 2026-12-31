"""A spec write deny on Windows covers a name that differs only in non-ASCII case.

NTFS opens one file for ``Notes-Ä.txt`` and ``notes-ä.txt``, so a deny on one must
refuse a write to the other even when neither exists yet. The allow side keeps its
ASCII-only fold. The matcher is read the Windows way through its ``windows``
keyword, so this runs on any OS; the targets are missing files under ``tmp_path``.
"""

from __future__ import annotations

import functools

import pytest

from kiro_crew.platform import allowed_paths as ap
from kiro_crew.platform import spec_denied_gate


@pytest.fixture
def windows_reading(monkeypatch):
    """The gate's matchers read the Windows way."""
    monkeypatch.setattr(ap, "covered", functools.partial(ap.covered, windows=True))
    deny = getattr(ap, "deny_covered", None)
    if deny is not None:
        monkeypatch.setattr(ap, "deny_covered", functools.partial(deny, windows=True))


def _denied(tmp_path, deny: str, target: str) -> bool | None:
    entry = ap.anchor(ap.parse(str(tmp_path / deny), windows=True), "", "", windows=True)
    assert entry is not None
    return spec_denied_gate._path_denied(str(tmp_path / target), [entry], str(tmp_path))


@pytest.mark.parametrize(
    ("deny", "target"),
    [
        ("Notes-Ä.txt", "notes-ä.txt"),
        ("Notes-Ä.txt", "NOTES-Ä.TXT"),
        ("ΑΡΧΕΙΑ/**", "αρχεια/new.txt"),
        ("plain.txt", "PLAIN.TXT"),
        # The full upper case of these is two letters; NTFS's simple one is one.
        ("\u1f88.txt", "\u1f80.txt"),
        ("\u1fb3.txt", "\u1fbc.txt"),
    ],
)
def test_a_windows_deny_covers_a_non_ascii_case_variant(windows_reading, tmp_path, deny, target):
    assert _denied(tmp_path, deny, target) is True


@pytest.mark.parametrize(
    ("deny", "target"),
    [
        ("plain.txt", "other.txt"),
        ("Notes-Ä.txt", "notes-a.txt"),
        # NTFS upper-cases ``ſ`` and ``ı`` to ASCII and keeps ``ß`` as one letter.
        ("sample.txt", "ſample.txt"),
        ("i.txt", "ı.txt"),
        ("ss.txt", "ß.txt"),
        # NTFS folds UTF-16 code units, so a surrogate pair keeps its case.
        ("\U00010400.txt", "\U00010428.txt"),
    ],
)
def test_a_windows_deny_leaves_other_names_clear(windows_reading, tmp_path, deny, target):
    assert _denied(tmp_path, deny, target) is False


def test_posix_deny_and_the_allow_side_keep_their_fold(tmp_path):
    assert _denied(tmp_path, "Notes-Ä.txt", "notes-ä.txt") is ap.ON_WINDOWS
    entry = ap.anchor(ap.parse("C:/proj/Notes-Ä.txt", windows=True), "", "", windows=True)
    assert entry == "c:/proj/notes-Ä.txt"
    assert not ap.covered([entry], r"C:\proj\notes-ä.txt", windows=True)
