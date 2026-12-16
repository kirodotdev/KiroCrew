"""A spec write deny on Windows covers a name that differs only in non-ASCII case.

NTFS opens one file for ``Notes-Ä.txt`` and ``notes-ä.txt``, so a deny on one must
refuse a write to the other even when neither exists yet. The allow side keeps its
ASCII-only fold. Read the Windows way through the matcher's ``windows`` keyword, so
this runs on any OS and touches no file.
"""

from __future__ import annotations

import functools

import pytest

from kiro_crew.platform import allowed_paths as ap
from kiro_crew.platform import spec_denied_gate


def _entries(*raw: str) -> list[str]:
    out = [ap.anchor(ap.parse(e, windows=True), "", "", windows=True) for e in raw]
    assert None not in out
    return [e for e in out if e is not None]


@pytest.mark.parametrize(
    ("deny", "target"),
    [
        ("C:/proj/Notes-Ä.txt", r"C:\proj\notes-ä.txt"),
        ("C:/proj/Notes-Ä.txt", r"C:\proj\NOTES-Ä.TXT"),
        ("C:/proj/ΑΡΧΕΙΑ/**", r"C:\proj\αρχεια\new.txt"),
        ("C:/proj/plain.txt", r"C:\proj\PLAIN.TXT"),
    ],
)
def test_a_windows_deny_covers_a_non_ascii_case_variant(deny, target):
    assert ap.deny_covered(_entries(deny), target, windows=True)


@pytest.mark.parametrize(
    ("deny", "target"),
    [
        ("C:/proj/plain.txt", r"C:\proj\other.txt"),
        ("C:/proj/Notes-Ä.txt", r"C:\proj\notes-a.txt"),
        # NTFS upper-cases ``ſ`` to ASCII ``S`` and keeps ``ß`` as one letter.
        ("C:/proj/sample.txt", r"C:\proj\ſample.txt"),
        ("C:/proj/ss.txt", r"C:\proj\ß.txt"),
        ("C:/proj/i.txt", r"C:\proj\ı.txt"),
    ],
)
def test_a_windows_deny_leaves_other_names_clear(deny, target):
    assert not ap.deny_covered(_entries(deny), target, windows=True)


def test_posix_and_the_allow_side_keep_exact_case():
    assert not ap.deny_covered(["/proj/Notes-Ä.txt"], "/proj/notes-ä.txt", windows=False)
    entries = _entries("C:/proj/Notes-Ä.txt")
    assert not ap.covered(entries, r"C:\proj\notes-ä.txt", windows=True)
    assert ap.to_glob_path(r"C:\Ä", windows=True) == "c:/Ä"


def test_the_write_deny_check_uses_the_deny_fold(monkeypatch, tmp_path):
    windows_deny = functools.partial(ap.deny_covered, windows=True)
    monkeypatch.setattr(ap, "deny_covered", windows_deny)
    deny = ap.to_glob_path(str(tmp_path / "Notes-Ä.txt"), windows=True)

    missing = str(tmp_path / "notes-ä.txt")
    assert spec_denied_gate._path_denied(missing, [deny], str(tmp_path)) is True
    other = str(tmp_path / "other.txt")
    assert spec_denied_gate._path_denied(other, [deny], str(tmp_path)) is False
