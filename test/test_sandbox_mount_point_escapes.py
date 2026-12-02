"""A ``mountinfo`` mount point decodes the one escape form the kernel writes, and nothing else.

The kernel writes an escape in a mount point as a backslash and three octal digits naming
one byte. :func:`kiro_crew.sandbox_launcher_program._unescape_mount_point` turns each of
those back into its byte and keeps every other backslash as written, so a field holding
text the kernel never writes decodes without raising, the same way wherever it sits.
"""

from __future__ import annotations

import itertools
import re

import pytest

from kiro_crew.sandbox_launcher_program import _unescape_mount_point


def _one_byte_escapes_decoded(field: bytes) -> bytes:
    """*field* with each backslash and three octal digits up to ``\\377`` decoded."""
    return re.sub(rb"\\([0-3][0-7]{2})", lambda match: bytes([int(match.group(1), 8)]), field)


def test_every_byte_written_as_an_escape_decodes_to_that_byte():
    for value in range(256):
        assert _unescape_mount_point(b"/a\\%03ob" % value) == b"/a" + bytes([value]) + b"b"


@pytest.mark.parametrize(
    "field",
    [
        pytest.param(b"/a\\089", id="a-digit-that-is-not-octal"),
        pytest.param(b"/a\\193", id="a-nine-after-octal-digits"),
        pytest.param(b"/a\\400", id="the-first-value-past-one-byte"),
        pytest.param(b"/a\\777", id="the-largest-three-digit-value"),
        pytest.param(b"/a\\04", id="two-digits-ending-the-field"),
        pytest.param(b"/a\\0", id="one-digit-ending-the-field"),
        pytest.param(b"/a\\", id="a-backslash-ending-the-field"),
        pytest.param(b"/a\\x", id="a-letter-after-the-backslash"),
        pytest.param(b"/a\\04x", id="two-digits-then-a-letter"),
    ],
)
def test_a_backslash_that_starts_no_one_byte_escape_is_kept_as_written(field):
    assert _unescape_mount_point(field) == field


def test_escapes_on_both_sides_of_a_malformed_one_still_decode():
    assert _unescape_mount_point(b"/a\\040\\089\\134") == b"/a \\089\\"


def test_every_short_field_decodes_its_one_byte_escapes_and_keeps_the_rest():
    alphabet = b"\\034789x"
    for length in range(1, 6):
        for combination in itertools.product(alphabet, repeat=length):
            field = bytes(combination)
            assert _unescape_mount_point(field) == _one_byte_escapes_decoded(field), field
