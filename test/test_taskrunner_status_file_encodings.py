"""A step's status file is read for what it says in any encoding JSON allows.

Windows PowerShell 5.1 writes text files with a byte-order mark: ``>`` and
``Out-File`` write UTF-16LE with a BOM, ``Set-Content -Encoding UTF8`` writes UTF-8
with a BOM. ``json.loads`` on the bytes reads UTF-8, UTF-16 and UTF-32, with or
without a BOM (it detects the encoding from the first bytes, RFC 8259 section 8.1).
A step that reported ``"ok"`` that way must pass, and one that reported
``"failed"`` must fail with its own reason, not with "is not valid JSON".

Pure logic: the bytes are written directly, so the test counts the same on every OS.
"""

from __future__ import annotations

import codecs
import json
from pathlib import Path

import pytest

from kiro_crew.task_status_file import declared_failure

_ENCODINGS = {
    "utf-8-bom": lambda text: codecs.BOM_UTF8 + text.encode("utf-8"),
    "utf-16le-bom": lambda text: codecs.BOM_UTF16_LE + text.encode("utf-16-le"),
    "utf-16be-bom": lambda text: codecs.BOM_UTF16_BE + text.encode("utf-16-be"),
    "utf-16le": lambda text: text.encode("utf-16-le"),
    "utf-32le-bom": lambda text: codecs.BOM_UTF32_LE + text.encode("utf-32-le"),
    "utf-32be": lambda text: text.encode("utf-32-be"),
}


@pytest.mark.parametrize("encoding", sorted(_ENCODINGS))
def test_a_passing_report_lets_the_step_pass(tmp_path: Path, encoding: str) -> None:
    (tmp_path / "s.json").write_bytes(_ENCODINGS[encoding](json.dumps({"status": "ok"})))

    got = declared_failure(tmp_path, "s.json")

    assert got == "", f"a {encoding} report of status ok failed the step: {got!r}"


@pytest.mark.parametrize("encoding", sorted(_ENCODINGS))
def test_a_failed_report_fails_with_its_own_reason(tmp_path: Path, encoding: str) -> None:
    doc = {"status": "failed", "reason": "401 Unauthorized"}
    (tmp_path / "s.json").write_bytes(_ENCODINGS[encoding](json.dumps(doc)))

    got = declared_failure(tmp_path, "s.json")

    assert (
        got == "The step reported failure in s.json: 401 Unauthorized"
    ), f"a {encoding} failure report was misread: {got!r}"


@pytest.mark.parametrize(
    "data",
    [b"\xff\xfe\x00not json at all", b'{"status": "ok", "x": "\xff"}'],
    ids=["not-json-after-a-utf-16-bom", "invalid-utf-8-inside-json"],
)
def test_bytes_that_are_not_json_still_fail_the_step(tmp_path: Path, data: bytes) -> None:
    (tmp_path / "s.json").write_bytes(data)

    assert "is not valid JSON" in declared_failure(tmp_path, "s.json")
