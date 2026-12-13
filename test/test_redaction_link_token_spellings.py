"""The link-token shape is masked in the spellings a reader still reads as the token.

The token is built here from a seeded test key and made-up claims (never a minted
one): ``base64url(payload).base64url(HMAC-SHA256)``, a 43-character signature, the shape
``dashboard.token_auth.generate_token`` writes. Out of scope, and covered where it
belongs: a command that re-encodes or sends the token itself (``test_exfil_*``, the
exfiltration URL layer). Redaction masks what is shown; it is not an exfiltration boundary.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import random
import re

import pytest

from kiro_crew.security.redaction import redact_credentials
from kiro_crew.security.text_redaction import StreamRedactor

_SEED = 51428
_KEY = random.Random(_SEED).randbytes(32)


def _b64u(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def _token(n: int = 0) -> str:
    """The ``n``-th test token; the same ``n`` gives the same token on every run."""
    claims = {
        "sub": "u",
        "exp": 1799999999.123456,
        "session_exp": 1800003599.123456,
        "iat": 1799999699.123456,
        "nonce": random.Random(_SEED + n).randbytes(8).hex(),
        "gen": 0,
        "fam_v": 1,
    }
    payload = _b64u(json.dumps(claims).encode())
    return payload + "." + _b64u(hmac.new(_KEY, payload.encode(), hashlib.sha256).digest())


TOKEN = _token()
assert TOKEN.startswith("eyJ") and len(TOKEN.split(".")[1]) == 43


def _wide(text: str) -> str:
    return "".join(chr(ord(c) + 0xFEE0) if "!" <= c <= "~" else c for c in text)


def _bold_head(text: str) -> str:
    """The first five lowercase letters as math-bold small letters (NFKC reads them as ASCII)."""
    out, n = [], 0
    for c in text:
        if c.islower() and n < 5:
            out.append(chr(0x1D41A + ord(c) - 97))
            n += 1
        else:
            out.append(c)
    return "".join(out)


def _leaks(shown: str, spelling: str) -> bool:
    """Whether a 24-character piece of the spelling (blanks and joins dropped) is still shown."""
    drop = re.compile(r"[\s\\\"'+\u200b]")
    spelled, kept = drop.sub("", spelling), drop.sub("", shown)
    # Every 24-character window, the last one included.
    return any(spelled[i : i + 24] in kept for i in range(max(1, len(spelled) - 23)))


_SPELLINGS = {
    "plain": TOKEN,
    "zero_width_inside": TOKEN[:50] + "\u200b" + TOKEN[50:],
    "fullwidth_all": _wide(TOKEN),
    "fullwidth_head": _wide(TOKEN[:10]) + TOKEN[10:],
    "fullwidth_dot": TOKEN.replace(".", "\uff0e"),
    "fullwidth_signature": TOKEN.split(".")[0] + "." + _wide(TOKEN.split(".")[1]),
    "math_bold_head": _bold_head(TOKEN),
    "line_break": TOKEN[:60] + "\n" + TOKEN[60:],
    "crlf": TOKEN[:60] + "\r\n" + TOKEN[60:],
    "backslash_continuation": TOKEN[:60] + "\\\n" + TOKEN[60:],
    "blank": TOKEN[:60] + " " + TOKEN[60:],
    "wrapped_at_76": "\n".join(TOKEN[i : i + 76] for i in range(0, len(TOKEN), 76)),
    "wrapped_in_signature": TOKEN[:-20] + "\n" + TOKEN[-20:],
    "string_concatenation": '"' + TOKEN[:80] + '" + "' + TOKEN[80:] + '"',
    "base64": base64.b64encode(TOKEN.encode()).decode(),
    "base64url": base64.urlsafe_b64encode(TOKEN.encode()).decode(),
    "hex": TOKEN.encode().hex(),
    "hex_upper": TOKEN.encode().hex().upper(),
    "percent_all": "".join(f"%{b:02X}" for b in TOKEN.encode()),
    "percent_dot": TOKEN.replace(".", "%2E"),
}

# Spellings the redaction does NOT mask and is not meant to: each needs a reader that
# decodes, reverses or reassembles on purpose, which is the exfiltration layer's work.
_OUT_OF_SCOPE = {
    "blank_separated_hex_bytes": " ".join(f"{b:02x}" for b in TOKEN.encode()),
    # A break longer than the joined reading's span bound (8,192) is not a wrap.
    "split_past_the_joined_span": TOKEN[:60] + "\n" * 8193 + TOKEN[60:],
    # NFKC reads only eyJ-anchored token runs, not arbitrary folded header values.
    "fullwidth_bearer_without_eyj": "Authorization: Bearer " + _wide("aB7" * 200),
}
# A reversed or dash-grouped token is masked today, but by the bare-secret entropy pass,
# not by the token shape, so this change neither adds nor promises it.


@pytest.mark.parametrize("name", sorted(_SPELLINGS))
def test_a_spelling_of_the_token_is_masked_whole(name):
    spelling = _SPELLINGS[name]
    shown, warnings = redact_credentials(f"result: {spelling} end")
    assert warnings
    assert "[REDACTED" in shown
    assert not _leaks(shown, spelling)
    assert shown.endswith(" end")


@pytest.mark.parametrize("name", sorted(_SPELLINGS))
@pytest.mark.parametrize("size", [1, 7, 64, 512])
def test_a_spelling_streamed_in_chunks_is_masked(name, size):
    spelling = _SPELLINGS[name]
    stream, shown = StreamRedactor(), ""
    text = f"result: {spelling} end\n"
    for i in range(0, len(text), size):
        shown += stream.feed(text[i : i + size])
    shown += stream.flush()
    assert "[REDACTED" in shown
    assert not _leaks(shown, spelling)


def test_the_wrapped_spelling_is_masked_in_a_whole_segment():
    for name in ("line_break", "wrapped_at_76", "string_concatenation"):
        shown, _ = redact_credentials(f"a\n{_SPELLINGS[name]}\nb")
        assert not _leaks(shown, _SPELLINGS[name])


@pytest.mark.parametrize("name", sorted(_OUT_OF_SCOPE))
def test_documented_out_of_scope_spellings_are_not_claimed(name):
    """Pins today's behaviour so a change that starts masking one is a deliberate edit."""
    shown, _ = redact_credentials(f"result: {_OUT_OF_SCOPE[name]} end")
    assert _leaks(shown, _OUT_OF_SCOPE[name])


@pytest.mark.parametrize(
    "text",
    [
        "Ｈｅｌｌｏ ｗｏｒｌｄ, ｔｈｉｓ ｉｓ ｆｕｌｌｗｉｄｔｈ ｐｒｏｓｅ.",
        "日本語の文章。Ｒｅａｄｍｅ ｆｉｌｅ ｉｓ ｈｅｒｅ。",
        "𝐛𝐨𝐥𝐝 text and ﬁne ﬂow with ligatures, ℌ and ² and ①.",
        "eyJ is the base64url of a JSON object start; see the RFC.",
        "keyJson.get(raw) and eyJsonSerializerConfigurationFactoryBuilder.deserialize()",
        "line one\nline two\nline three " + "word " * 80,
        '"eyJ" + "x" and "abc" + "def"',
        "a" * 120 + "\n" + "b" * 60,
        "eyJ" + "a" * 100 + " . " + "b" * 43,
        "eyJ" + "a" * 100 + ".\n" + "b" * 42 + "\nnext line",
        "deadbeef " * 20 + "0123456789abcdef" * 4,
        "a1b2c3d4e5f6a7b8c9d0e1f2a3b4c5d6e7f8a9b0c1d2e3f4a5b6c7d8e9f0a1b2",
        "git 59f11994d70b3cd73121199ac1d901f20ebae4a0 and sha256 "
        + hashlib.sha256(b"x").hexdigest(),
    ],
    ids=range(13),
)
def test_ordinary_text_is_left_alone(text):
    assert redact_credentials(text) == (text, [])


def test_a_signature_of_the_wrong_length_is_not_joined():
    text = TOKEN[:60] + "\n" + TOKEN[60:] + "x"
    assert redact_credentials(text)[0] == text


def test_many_eyj_words_cost_a_bounded_amount():
    text = ("eyJ" * 5000 + " ") * 40
    assert redact_credentials(text)[0] == text


@pytest.mark.parametrize(
    "prefix",
    ["eyJ " * 256, "eyJ! " * 256, "eyJ "],
    ids=["joined-decoys", "invalid-decoys", "overlap"],
)
def test_decoys_cannot_exhaust_the_joined_token_scan(prefix, monkeypatch):
    from kiro_crew.security.redaction_structured import readings

    candidate = readings._candidate
    calls = 0

    def counted(*args, **kwargs):
        nonlocal calls
        calls += 1
        return candidate(*args, **kwargs)

    monkeypatch.setattr(readings, "_candidate", counted)
    spelling = _SPELLINGS["line_break"]
    shown, warnings = redact_credentials(prefix + spelling)
    # Each anchor is scanned once per reading that holds it.
    assert 0 < calls <= prefix.count("eyJ") + 1
    assert warnings
    assert "[REDACTED" in shown
    assert not _leaks(shown, spelling)


def _jwt(n: int = 0) -> str:
    """A three-segment token: header, then the link-token shape as payload and signature."""
    return _b64u(json.dumps({"alg": "HS256", "typ": "JWT"}).encode()) + "." + _token(n)


def test_many_bearer_lines_are_each_masked_and_the_text_kept():
    tokens = [_jwt(n) for n in range(129)]
    text = "\n".join(f"call {i}: Authorization: Bearer {t} ok" for i, t in enumerate(tokens))
    shown, warnings = redact_credentials(text)
    assert "unavailable" not in shown
    assert len(warnings) >= len(tokens)
    assert not any(t.split(".")[2] in shown for t in tokens)
    assert all(f"call {i}: Authorization: Bearer " in shown for i in range(129))
    assert shown.count(" ok") == 129


def test_many_base64_json_lines_with_a_dot_stay_unchanged():
    # Each line's scan reads on past its dot into the next line's head.
    lines = [_b64u(json.dumps({"i": i, "v": "x" * 80}).encode()) + ".txt" for i in range(300)]
    text = "\n".join(lines)
    assert redact_credentials(text) == (text, [])


def test_an_eyj_word_before_long_prose_keeps_the_prose_in_a_stream():
    text = "eyJ " + "word " * 600 + "\nnext line ok\n"
    stream, shown = StreamRedactor(), ""
    for i in range(0, len(text), 7):
        shown += stream.feed(text[i : i + 7])
    shown += stream.flush()
    assert shown == text


# Each anchor's scan ends at the separator before the next one.
_SPENDING_DECOYS = "eyJ " * 1500 + "\n"


def test_decoys_before_a_split_token_are_kept_and_the_token_masked():
    spelling = _SPELLINGS["line_break"]
    shown, warnings = redact_credentials("keep this\n" + _SPENDING_DECOYS + spelling + " end")
    assert shown.startswith("keep this\n" + _SPENDING_DECOYS)
    assert "unavailable" not in shown and shown.endswith(" end")
    assert warnings
    assert not _leaks(shown, spelling)


def test_past_an_overlapping_candidate_only_its_own_stretch_is_replaced():
    # The signature of the first candidate starts a second one that ends past it.
    first = "eyJ" + "a" * 100 + ".eyJ" + "b" * 20 + "\n" + "c" * 20
    shown, warnings = redact_credentials(
        "keep this\n" + first + "\n" + "d" * 60 + "." + "e" * 43 + " end\nThe build passed."
    )
    assert shown == (
        "keep this\neyJ" + "a" * 100 + ".[REDACTED: redaction unavailable] end\nThe build passed."
    )
    assert warnings


def test_a_split_token_after_an_overlapping_candidate_is_masked():
    first = "eyJ" + "a" * 100 + ".eyJ" + "b" * 20 + "\n" + "c" * 20
    spelling = _SPELLINGS["line_break"]
    text = first + "\n" + "d" * 60 + "." + "e" * 43 + " then " + spelling + " end"
    shown, _ = redact_credentials(text)
    assert not _leaks(shown, spelling)
    assert " then " in shown and shown.endswith(" end")


def _over_long(after: str) -> str:
    from kiro_crew.security.redaction_structured.readings import _MAX_SPAN

    return "start eyJ" + " " * (_MAX_SPAN + 808) + after


@pytest.mark.parametrize("size", [1, 64, 512])
def test_a_stream_keeps_the_text_after_an_over_long_candidate(size):
    # A candidate past its span bound is no token: the whole text keeps it, and so does
    # the stream.
    text = _over_long("\nThe build passed...\nMore unrelated output here.\n")
    assert redact_credentials(text) == (text, [])
    assert _stream(text, size) == text


@pytest.mark.parametrize("size", [7, 64, 512])
def test_a_split_token_after_an_over_long_candidate_never_streams(size):
    spelling = _SPELLINGS["line_break"]
    text = _over_long("\nnext: " + spelling + " end\n")
    shown = _stream(text, size)
    assert shown == redact_credentials(text)[0]
    assert "[REDACTED" in shown and shown.endswith(" end\n")
    assert not _leaks(shown, spelling)


@pytest.mark.parametrize("size", [7, 64, 512])
def test_a_token_glued_to_an_over_long_candidate_never_streams(size):
    wrapped = "\n".join(TOKEN[i : i + 64] for i in range(0, len(TOKEN), 64))
    text = _over_long("\n" + wrapped + "\nok\n")
    shown = _stream(text, size)
    assert shown == redact_credentials(text)[0]
    assert "[REDACTED" in shown and shown.endswith("\nok\n")
    assert not _leaks(shown, wrapped)


@pytest.mark.parametrize("size", [None, 64, 512])
def test_prose_between_an_over_long_candidate_and_a_long_folded_run_is_kept(size):
    # The joined candidate expires; only the overlong folded run is withheld.
    prefix = "eyJ" + " " * 9000 + "The build passed."
    text = prefix + _wide("eyJ" + "a" * 9000) + "\n"
    assert redact_credentials(text) == (text, [])
    assert _stream(text, size or len(text)) == prefix + "[REDACTED: redaction unavailable]\n"


def _split_past_the_span(gap: int) -> str:
    # The last eight signature characters on a line of their own.
    return TOKEN[:60] + "\n" * gap + TOKEN[60:-8] + "\n" + TOKEN[-8:] + "\n"


@pytest.mark.parametrize("size", [7, 64, 512])
def test_a_token_split_inside_the_span_streams_no_signature_piece(size):
    from kiro_crew.security.redaction_structured.readings import _MAX_SPAN

    text = _split_past_the_span(_MAX_SPAN - len(TOKEN) - 16)
    signature = TOKEN.split(".")[1]
    shown = _stream(text, size)
    assert shown == redact_credentials(text)[0]
    assert "[REDACTED" in shown
    assert not _leaks(shown, text)
    assert signature[-8:] not in shown


@pytest.mark.parametrize("size", [7, 64, 512])
def test_a_token_split_past_the_span_streams_as_the_whole_text_shows_it(size):
    # Neither reading joins it (``_OUT_OF_SCOPE``); the stream adds no reading of its own.
    from kiro_crew.security.redaction_structured.readings import _MAX_SPAN

    text = _split_past_the_span(_MAX_SPAN + 1)
    stream, shown = StreamRedactor(), ""
    for i in range(0, len(text), size):
        shown += stream.feed(text[i : i + size])
        assert len(stream.held) <= _MAX_SPAN + size
    shown += stream.flush()
    assert shown == redact_credentials(text)[0]


def _base64_json_lines() -> str:
    lines = [
        _b64u(json.dumps({"event": "login", "user": f"u{i}", "ok": True}).encode())
        for i in range(50)
    ]
    return "Events.\n" + "\n".join(lines) + "\n"


def _stream(text: str, size: int) -> str:
    stream, shown = StreamRedactor(), ""
    for i in range(0, len(text), size):
        shown += stream.feed(text[i : i + size])
    return shown + stream.flush()


def test_lines_that_each_start_an_anchor_stay_unchanged():
    text = _base64_json_lines()
    assert redact_credentials(text) == (text, [])


@pytest.mark.parametrize("size", [1, 64, 512])
def test_lines_that_each_start_an_anchor_stream_unchanged(size):
    text = _base64_json_lines()
    assert _stream(text, size) == text


@pytest.mark.parametrize("size", [1, 64, 512])
def test_an_eyj_word_before_long_indented_prose_streams_unchanged(size):
    words = ("lorem", "ipsum", "dolor", "sit", "amet", "consectetur", "adipiscing", "elit")
    prose = "".join(f"\n{' ' * 24}{words[i % len(words)]}" for i in range(1600))
    text = "eyJ" + prose + "\nend\n"
    assert sum(c.isalpha() for c in prose) > 9000
    assert _stream(text, size) == text


@pytest.mark.parametrize("size", [7, 64, 512])
def test_spending_decoys_before_a_split_token_never_stream_it(size):
    spelling = _SPELLINGS["line_break"]
    text = _SPENDING_DECOYS + spelling + " end\n"
    stream, shown = StreamRedactor(), ""
    for i in range(0, len(text), size):
        shown += stream.feed(text[i : i + size])
    shown += stream.flush()
    assert "[REDACTED" in shown
    assert not _leaks(shown, spelling)


def test_many_short_eyj_words_without_a_dot_stay_unchanged():
    text = "eyJ " * 1000
    assert redact_credentials(text) == (text, [])


@pytest.mark.parametrize("size", [7, 64, 512])
def test_an_over_long_joined_candidate_streams_as_the_whole_text_shows_it(size):
    # A joined candidate past its span bound is no token; its text stays as written.
    from kiro_crew.security.redaction_structured.readings import _MAX_SPAN

    spelling = TOKEN[:60] + "\n" * (_MAX_SPAN + 1) + TOKEN[60:]
    stream, shown = StreamRedactor(), ""
    for i in range(0, len(spelling), size):
        shown += stream.feed(spelling[i : i + size])
        assert len(stream.held) <= _MAX_SPAN + size
    assert not stream.discarding
    shown += stream.flush()
    assert shown == redact_credentials(spelling)[0]
    assert stream.feed("The build passed.\n") + stream.flush() == "The build passed.\n"


@pytest.mark.parametrize("fold", [_wide, _bold_head], ids=["fullwidth", "math-bold"])
@pytest.mark.parametrize("size", [1, 7, 64, 512])
def test_long_nfkc_token_stream_never_releases_a_piece(fold, size):
    claims = {
        "sub": "u",
        "exp": 1800000000,
        "session_exp": 1800003600,
        "iat": 1799999700,
        "nonce": "test-only",
        "gen": 0,
        "fam_v": 1,
        "pad": "",
    }
    claims["pad"] = "x" * (374 - len(json.dumps(claims).encode()))
    payload = _b64u(json.dumps(claims).encode())
    token = payload + "." + _b64u(hmac.new(b"test-only", payload.encode(), hashlib.sha256).digest())
    assert len(token) == 543
    spelling = fold(token)
    text = f"result: {spelling} end\n"
    assert not _leaks(redact_credentials(text)[0], spelling)
    shown = _stream(text, size)
    assert shown == "result: [REDACTED: credential] end\n"
    assert not _leaks(shown, spelling)


@pytest.mark.parametrize("size", [1, 7, 64, 512])
@pytest.mark.parametrize(
    "text",
    ["日本語の文章。" * 100, "Ｈｅｌｌｏ ｗｏｒｌｄ。" * 100, "Ａ" * 600 + "。"],
    ids=["cjk", "fullwidth-prose", "fullwidth-run"],
)
def test_nfkc_prose_streams_unchanged(text, size):
    assert _stream(text, size) == text


@pytest.mark.parametrize("size", [7, 64, 512])
@pytest.mark.parametrize(
    "ending", [" rest of segment\n", "。日本語の文章。", "，Ｈｅｌｌｏ ｗｏｒｌｄ。"]
)
def test_nfkc_stream_masks_only_the_run_at_the_span_bound(size, ending):
    from kiro_crew.security.redaction_structured.readings import _MAX_SPAN

    spelling = _wide("eyJ" + "a" * (_MAX_SPAN + 1))
    stream, shown = StreamRedactor(), ""
    text = "keep this\n" + spelling + ending
    for i in range(0, len(text), size):
        shown += stream.feed(text[i : i + size])
        assert len(stream.held) <= _MAX_SPAN + size
    shown += stream.flush()
    assert shown == "keep this\n[REDACTED: redaction unavailable]" + ending
    assert not _leaks(shown, spelling)
    assert not stream.discarding


class _CountingNormalize:
    """``unicodedata`` with its ``normalize`` calls counted."""

    def __init__(self) -> None:
        import unicodedata

        self.calls = 0
        self._normalize = unicodedata.normalize

    def normalize(self, form: str, text: str) -> str:
        self.calls += 1
        return self._normalize(form, text)


def test_a_folded_run_fed_one_character_at_a_time_folds_each_character_once(monkeypatch):
    from kiro_crew.security.redaction_structured import readings

    letters = _wide("abcdefghijklmnopqrstuvwxyz")
    text = "x " + _wide("eyJ") + "".join(letters[i % 26] for i in range(2000)) + "\n"
    counting = _CountingNormalize()
    readings._fold.cache_clear()
    monkeypatch.setattr(readings, "unicodedata", counting)
    shown = _stream(text, 1)
    readings._fold.cache_clear()
    assert shown == text
    # One fold per distinct character, not one per character per feed.
    assert counting.calls <= len(set(text))


@pytest.mark.parametrize("size", [64, 512])
def test_a_stream_withholds_a_long_hex_run_of_text_with_no_credential(size):
    # A stream holds a hex run whose head decodes to text for up to 4096 digits while
    # the whole text may still mask it, and withholds a longer one; the whole text,
    # which reads the run to its end and finds no credential, keeps it.
    short = ("plain words " * 170).encode().hex()[:4096]
    long = ("plain words " * 220).encode().hex()
    assert len(long) > 4096
    for run, kept in ((short, True), (long, False)):
        text = f"log: {run} end\n"
        assert redact_credentials(text) == (text, [])
        shown = _stream(text, size)
        if kept:
            assert shown == text
        else:
            assert shown == "log: [REDACTED: encoded credential] end\n"


@pytest.mark.parametrize("claim_size", [2500, 6000])
@pytest.mark.parametrize("size", [7, 64, 512])
def test_a_long_fullwidth_jwt_never_streams_a_plain_piece(claim_size, size):
    header = _b64u(json.dumps({"alg": "HS256", "typ": "JWT"}).encode())
    payload = _b64u(json.dumps({"pad": "x" * claim_size}).encode())
    body = header + "." + payload
    token = body + "." + _b64u(hmac.new(_KEY, body.encode(), hashlib.sha256).digest())
    spelling = _wide(token)
    text = f"result: {spelling} end\n"
    whole = redact_credentials(text)[0]
    assert "[REDACTED" in whole
    assert not _leaks(whole, spelling)
    shown = _stream(text, size)
    assert "[REDACTED" in shown
    assert not _leaks(shown, token)
    assert not _leaks(shown, spelling)
    assert shown.startswith("result: ") and shown.endswith(" end\n")


@pytest.mark.parametrize("size", [1, 7, 64, 512])
def test_non_eyj_fullwidth_bearer_is_outside_the_nfkc_reading(size):
    text = _OUT_OF_SCOPE["fullwidth_bearer_without_eyj"]
    assert redact_credentials(text) == (text, [])
    assert _stream(text, size) == text


def test_dot_delimited_folded_anchors_cost_linear_work():
    from kiro_crew.security.redaction_structured import readings

    text = "\uff45\uff59\uff2a\uff0e" * 262144
    examined = 0

    class CountedText(str):
        def __getitem__(self, key):
            nonlocal examined
            examined += len(range(*key.indices(len(self)))) if isinstance(key, slice) else 1
            # Fail before copying a quadratic volume of suffixes.
            assert examined <= 8 * len(text)
            return super().__getitem__(key)

    candidates = list(readings.nfkc_candidates(CountedText(text)))
    assert candidates == [(0, readings._MAX_SPAN)]
    assert examined <= 8 * len(text)


@pytest.mark.parametrize("size", [7, 64, 512])
@pytest.mark.parametrize("ending", ["STATUS=ok\n", "=STATUS=ok\n", "==STATUS=ok\n"])
def test_hex_overflow_stops_before_non_hex_text_and_padding(size, ending):
    text = "log: " + ("plain words " * 220).encode().hex() + ending
    assert redact_credentials(text) == (text, [])
    assert _stream(text, size) == "log: [REDACTED: encoded credential]" + ending


@pytest.mark.parametrize("size", [64, 512])
def test_base64_text_with_a_hex_alphabet_head_keeps_its_own_discard(size):
    # aCBB decodes as base64 to "h A", but its hex decode is not text.
    text = "log: " + "aCBB" * 1400 + "ZGVm= end\n"
    assert _stream(text, size) == "log: [REDACTED: encoded credential] end\n"


@pytest.mark.parametrize("size", [64, 512, 20000])
def test_text_after_an_over_long_folded_run_in_the_same_chunk_is_shown(size):
    # The drop takes the folded run only, not the rest of the chunk it ends in.
    from kiro_crew.security.redaction_structured.readings import _MAX_SPAN

    text = _wide("eyJ" + "a" * (_MAX_SPAN + 8)) + "\nDEPLOYMENT FAILED\n"
    stream, shown = StreamRedactor(), ""
    for i in range(0, len(text), size):
        shown += stream.feed(text[i : i + size])
    shown += stream.flush()
    assert shown == "[REDACTED: redaction unavailable]\nDEPLOYMENT FAILED\n"
    assert not stream.discarding
