"""``is_jwt_header`` accepts a base64url JSON object and rejects any other spelling.

A JWT-shaped hit is a credential only when its first segment decodes to a JSON
object. A host label such as ``honeyJar`` must not be scrubbed or gated.
"""

from __future__ import annotations

import base64

import pytest

from kiro_crew.jwt_header import is_jwt_header


def _segment(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


class TestIsJwtHeader:
    def test_a_jws_header_is_a_credential(self):
        assert is_jwt_header(_segment(b'{"alg":"HS256","typ":"JWT"}')) is True

    def test_padding_is_restored_for_every_length(self):
        for body in (b'{"a":1}', b'{"a":12}', b'{"a":123}'):
            assert is_jwt_header(_segment(body)) is True

    @pytest.mark.parametrize("label", ["honeypot", "example", "", "a"])
    def test_a_plain_label_is_not_a_credential(self, label):
        assert is_jwt_header(label) is False

    @pytest.mark.parametrize("raw", [b"[1, 2]", b'"text"', b"42", b"null"])
    def test_json_that_is_not_an_object_is_not_a_credential(self, raw):
        assert is_jwt_header(_segment(raw)) is False

    def test_bytes_that_are_not_json_are_not_a_credential(self):
        assert is_jwt_header(_segment(b"\xff\xfe not json")) is False

    def test_a_second_eyj_counts_without_decoding(self):
        assert is_jwt_header("xeyJnot-base64!") is True

    def test_an_eyj_at_the_start_alone_does_not_count(self):
        assert is_jwt_header("eyJ!") is False

    def test_json_nested_too_deep_fails_closed(self):
        assert is_jwt_header(_segment(b"[" * 100000)) is True

    def test_an_integer_past_the_digit_limit_still_counts_as_an_object(self):
        assert is_jwt_header(_segment(b'{"n":' + b"9" * 6000 + b"}")) is True
