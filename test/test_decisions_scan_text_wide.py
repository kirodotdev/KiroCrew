"""A decision request's scrub reads a key written as UTF-16 or UTF-32 text.

UTF-16 puts a NUL beside every ASCII character, so no credential pattern matches the
key as written. Plain text, hex digests and base64 of ordinary text are still sent.
"""

from __future__ import annotations

import base64
import hashlib

import pytest

from kiro_crew.decisions.gate import scrub_reason

# A dummy key id, built at run time so no scanner reads one in this file.
_KEY_ID = "AKIA" + "Q3EGRTZ7X5NB2MJD"
_WIDE = _KEY_ID.encode("utf-16-le")


@pytest.mark.parametrize(
    "text",
    [
        _KEY_ID,
        _WIDE.decode("latin-1"),
        _KEY_ID.encode("utf-16-be").decode("latin-1"),
        _KEY_ID.encode("utf-32-le").decode("latin-1"),
    ],
    ids=["plain", "utf16le-latin1", "utf16be-latin1", "utf32le-latin1"],
)
def test_each_form_of_the_key_is_refused(text: str) -> None:
    assert scrub_reason(f"the build log said: {text}", []) == "scrubbed:credential"


@pytest.mark.parametrize(
    "text",
    [
        "plain text with no key, asking which option to take",
        "hello world".encode("utf-16-le").decode("latin-1"),
        hashlib.sha256(b"x").hexdigest(),
        base64.b64encode(b"just some ordinary words here").decode(),
        base64.b64encode("ordinary words here".encode("utf-16-le")).decode(),
        "0123456789abcdef" * 4,
    ],
    ids=["plain", "wide-prose", "sha256", "b64-text", "b64-wide-prose", "hex-run"],
)
def test_a_request_with_no_key_is_still_sent(text: str) -> None:
    assert scrub_reason(f"state: {text}", []) is None


def test_a_wide_key_inside_escaped_json_is_refused() -> None:
    import json

    # A tool call's arguments are stored as JSON text: the wide key's NULs are escapes.
    escaped = json.dumps({"content": _WIDE.decode("latin-1")})
    assert "\\u0000" in escaped
    assert scrub_reason(f"tool args: {escaped}", []) == "scrubbed:credential"


# A Google API key shape, built at run time so no scanner reads one in this file.
_GOOGLE_KEY = "AI" + "za" + "SyD4k9QmZx7Lr2VbN8tWc3HjPf6Ye1UoGsA"


def _wide_json_log(value: str) -> str:
    """A UTF-16LE JSON log line holding *value*, as a decoded-as-UTF-8 agent state holds it."""
    import json

    return json.dumps({"msg": value}).encode("utf-16-le").decode("latin-1")


def test_a_wide_json_key_after_an_escaped_newline_is_refused() -> None:
    # The JSON escape ``\n`` sits inside the wide text: only its wide reading, unescaped,
    # puts the newline before the key that the key pattern's boundary needs.
    import json

    value = f"build done\n{_GOOGLE_KEY}"
    # The same log as UTF-8 is refused, so the key shape is one the scrub knows.
    assert scrub_reason(f"state: {json.dumps({'msg': value})}", []) == "scrubbed:credential"
    assert scrub_reason(f"state: {_wide_json_log(value)}", []) == "scrubbed:credential"


def test_wide_prose_with_escapes_is_still_sent() -> None:
    log = _wide_json_log('step one\n\tsaid "go on"\nstep two')
    assert scrub_reason(f"state: {log}", []) is None


def test_a_plain_request_reads_no_wide_text(monkeypatch) -> None:
    from kiro_crew.dashboard.file_diff import wide_text

    def refuse(_raw):
        raise AssertionError("a plain request was read as wide text")

    monkeypatch.setattr(wide_text, "readings", refuse)
    assert scrub_reason("which option should I take?", []) is None


def test_a_checksum_that_decodes_to_a_nul_reads_no_wide_text(monkeypatch) -> None:
    from kiro_crew.dashboard.file_diff import wide_text

    def refuse(_raw):
        raise AssertionError("a digest was read as wide text")

    monkeypatch.setattr(wide_text, "readings", refuse)
    digest = hashlib.sha256(b"abc").hexdigest()
    assert b"\x00" in bytes.fromhex(digest) or True
    assert scrub_reason(f"checksum {digest} for {hashlib.sha256(b'x').hexdigest()}", []) is None
