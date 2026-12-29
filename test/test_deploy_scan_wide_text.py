"""The pre-publish scan finds a credential in a UTF-16 or UTF-32 file.

Wide text read as UTF-8 keeps a NUL beside every character, so no credential
pattern matched it and the file published as clean. The scan now reads such a
file again as the wide text it is. UTF-8 files and binary files scan as before.
"""

from __future__ import annotations

import codecs
from pathlib import Path

import pytest

from kiro_crew.deploy.handlers import _scan_tree
from kiro_crew.deploy.scan import is_credential_finding
from kiro_crew.testing.synthetic_credentials import github_classic

_SECRET = f'<html><script>const k = "{github_classic()}";</script></html>\n'
_PLAIN = "<html><body><p>你好，世界 — hello é</p></body></html>\n"


def _wide(text: str) -> dict[str, bytes]:
    return {
        "utf16le-bom": codecs.BOM_UTF16_LE + text.encode("utf-16-le"),
        "utf16be-bom": codecs.BOM_UTF16_BE + text.encode("utf-16-be"),
        "utf16le": text.encode("utf-16-le"),
        "utf16be": text.encode("utf-16-be"),
        "utf32-bom": text.encode("utf-32"),
    }


def _scan(tmp_path: Path, data: bytes) -> tuple[list, list]:
    (tmp_path / "index.html").write_bytes(data)
    findings, _size = _scan_tree(tmp_path)
    return findings, [f for f in findings if is_credential_finding(f)]


@pytest.mark.parametrize("encoding", sorted(_wide(_SECRET)))
def test_a_credential_in_wide_text_is_found(tmp_path: Path, encoding: str) -> None:
    _findings, credentials = _scan(tmp_path, _wide(_SECRET)[encoding])
    assert credentials
    assert {f.line for f in credentials} == {1}


@pytest.mark.parametrize("encoding", sorted(_wide(_PLAIN)))
def test_wide_text_without_a_credential_stays_clean(tmp_path: Path, encoding: str) -> None:
    findings, _credentials = _scan(tmp_path, _wide(_PLAIN)[encoding])
    assert findings == []


@pytest.mark.parametrize(
    "data",
    [
        _SECRET.encode("utf-8"),
        codecs.BOM_UTF8 + _SECRET.encode("utf-8"),
        b"\x00" + _SECRET.encode("utf-8"),
    ],
)
def test_utf8_findings_are_unchanged(tmp_path: Path, data: bytes) -> None:
    findings, credentials = _scan(tmp_path, data)
    assert len(credentials) == len(findings) == 2


@pytest.mark.parametrize(
    "data",
    [
        _PLAIN.encode("utf-8"),
        b"",
        b"\x89PNG\r\n\x1a\n" + b"\x00" * 100 + b"IEND",
        b"\xff\xd8\xff\xe0" + b"\x00" * 50,
        b"\x00\x01\x00\x00" + bytes(range(256)) * 4,
        b"\x00\x00\x01\x00" + bytes(range(256)) * 4,
    ],
)
def test_utf8_and_binary_files_stay_clean(tmp_path: Path, data: bytes) -> None:
    findings, _credentials = _scan(tmp_path, data)
    assert findings == []
