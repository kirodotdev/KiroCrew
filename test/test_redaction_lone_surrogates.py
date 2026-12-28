"""The credential pass reads text that holds lone surrogates.

Text decoded from bytes that are not UTF-8 (``errors="surrogateescape"``, the way
the file diff keeps a Latin-1 file's bytes) carries each such byte as a lone
surrogate. A detector that encodes its input strictly raises on one, and the pass
then fails closed: the whole text is replaced by the "redaction unavailable" tag,
so an ordinary line reads as a broken detector. Each case here is such a text
that holds no credential and must come back unchanged, or one that holds a
credential and must come back with only that credential masked.
"""

from __future__ import annotations

import pytest

from kiro_crew.security import redact
from kiro_crew.security.redaction_structured import encoded, identifiers
from kiro_crew.security.text_redaction import StreamRedactor
from kiro_crew.testing.synthetic_credentials import github_classic

#: Latin-1 sharp s and e-acute as ``surrogateescape`` reads them.
_SZ = "\udcdf"
_E = "\udce9"


@pytest.mark.parametrize(
    "text",
    [
        f"GET https://shop.example/s?stra{_SZ}e+nr=5 200",
        f"see https://example.com/a?code{_E}%41=zz end",
        f"https://example.com/a?q=caf{_E}%20au%20lait&page=2",
        f"path /caf{_E}%20%41%42%43%44%45%46%47%48 done",
    ],
)
def test_a_url_holding_a_lone_surrogate_passes_unchanged(text: str) -> None:
    assert redact(text) == text
    stream = StreamRedactor(redact)
    assert stream.feed(text) + stream.flush() == text


def test_a_credential_beside_a_lone_surrogate_in_a_url_is_still_masked() -> None:
    token = github_classic(seed=11)
    text = f"https://example.com/a?stra{_SZ}e+nr=5&access_token={token} end"
    out = redact(text)
    assert token not in out
    assert "redaction unavailable" not in out
    assert out.startswith(f"https://example.com/a?stra{_SZ}e+nr=5&access_token=")


def test_the_key_and_percent_decoders_take_a_lone_surrogate() -> None:
    assert identifiers._decoded_key(f"Stra{_SZ}e+Nr%41") == "stra\ufffd\ufffd\ufffde nra"
    assert identifiers._decoded_key("Access%5FToken") == "access_token"
    # No raise: the run is not text enough to scan, or decodes with the byte replaced.
    encoded._percent_decoded(f"caf{_E}%20%41%42%43%44%45%46%47%48")
    encoded._percent_decoded(f"%41%42%43%44%45%46%47%48{_E}")
