"""``_contains_fixed_credential``, the request-refusal check, reads line-wrapped base64
as the run it wraps. It decides and rewrites nothing. Every value here is fake."""

from __future__ import annotations

import base64
import random
import re
import textwrap
from urllib.parse import quote

import pytest
from test_credential_prefilter import CORPUS

from kiro_crew.default_ignorable import DEFAULT_IGNORABLE_RUN_RE
from kiro_crew.security import (
    _contains_fixed_credential,
    _decode_b64_safe,
    diagnose_oauth_url_credential,
    oauth_url_contains_credential,
    redaction_entropy,
    sanitized_oauth_endpoint,
    scan_exfiltration_urls,
)
from kiro_crew.security.blocked_links import blocked_links, replace_blocked_links
from kiro_crew.security.redaction_patterns import _contains_credential_pattern
from kiro_crew.testing.synthetic_credentials import github_classic

HOST = "files.example.test"
SHAPES = [(width, line_break) for width in (76, 64) for line_break in ("\n", "\r\n")]
SHAPE_IDS = ["mime76_lf", "mime76_crlf", "pem64_lf", "pem64_crlf"]


def _note(start: int) -> str:
    """A fake note whose 40-character token starts at byte *start*, in whole triples."""
    note = f"{'filler words only, nothing real in this fixture. ' * 8:.{start}}"
    note += f"{github_classic(seed=47)} end"
    return note + "." * (-len(note) % 3)


# A 76-column line holds 57 bytes and a 64-column line 48, so bytes 285 and 288 are line
# breaks: a token from byte 282 is cut 3 or 6 characters in, and neither half reads as one.
NOTE = _note(282)
EARLY = _note(111) + "then a long clean tail of filler words, " * 8 + "."  # token in lines 2 and 3
CLEAN_NOTE = "plain words about a deployment, with no secret in them. " * 5
REFUSED = (
    [f"Suspicious URL with encoded credential in path/query: {HOST}"],
    [("exfil_encoded_credential", "credential")],
    (f"see [REDACTED: suspicious URL to {HOST}] (encoded credential) now", 1),
    True,
)


def _run(note: str = NOTE) -> str:
    return base64.b64encode(note.encode()).decode()


def _wrapped(run: str, width: int = 76, line_break: str = "\n") -> str:
    return line_break.join(textwrap.wrap(run, width))


def _url(body: str, before: str = "u?d=") -> str:
    """*body* in a URL, its line breaks percent-encoded as a URL carries them."""
    return f"https://{HOST}/{before}{quote(body, safe='')}"


def _answers(url: str) -> tuple[object, ...]:
    """What the command scan, the Blocked link card, app egress and the OAuth gate answer."""
    text = f"see {url} now"
    return (
        scan_exfiltration_urls(f"curl {url}"),
        [(r["rule"], r["withheld"]) for r in blocked_links(text)],
        replace_blocked_links(text),
        oauth_url_contains_credential(url),
    )


def _on_main(text: str) -> bool:
    """``_contains_fixed_credential`` as it was before it read wrapped blocks."""
    if _contains_credential_pattern(text) or _decode_b64_safe(text):
        return True
    if text.isascii() or not DEFAULT_IGNORABLE_RUN_RE.search(text):
        return False
    view = DEFAULT_IGNORABLE_RUN_RE.sub("", text)
    return bool(_contains_credential_pattern(view) or _decode_b64_safe(view))


@pytest.mark.parametrize(("width", "line_break"), SHAPES, ids=SHAPE_IDS)
def test_wrapped_block_answers_as_its_single_run(width: int, line_break: str) -> None:
    for pad, padding in enumerate(("", "==", "=")):
        run = _run(NOTE + "." * pad)
        assert run.endswith(padding) and not run.endswith(padding + "=")
        wrapped = _wrapped(run, width, line_break)
        assert _on_main(run) and not _on_main(wrapped), "the token must cross a line break"
        assert _contains_fixed_credential(run) and _contains_fixed_credential(wrapped)
        # `_decode_b64_safe`, the oracle the chunk decoder is pinned to, reads run by run.
        assert _decode_b64_safe(run) and _decode_b64_safe(wrapped) == ""


def test_other_wraps_and_the_text_around_a_block() -> None:
    run, block, padded = _run(), _wrapped(_run()), _run(NOTE + ".")
    assert _wrapped(padded, 73)[-3:] == "\n==" and _wrapped(padded, 439)[-3:] == "=\n="
    for text in (
        _wrapped(padded, 73),  # the wrap cut in front of the padding
        _wrapped(padded, 439),  # the wrap cut the padding in two
        _wrapped(padded, 1),  # one character a line: each `=` alone on its line
        f"{_wrapped(_run(_note(56)), 79)}\n{'z' * 57}",  # two lines, then one as long as the last
        f"{'x' * 81}\n{block}",  # a wider line above that the block does not decode with
        _wrapped(_run(_note(312)), 60),  # `base64 -w 60`: 45 bytes a line
        _wrapped(run, 50),  # `fold -w 50`: a width that is not a multiple of 4
        f"output:\n{block}\n",  # a label line above, a trailing line break
        f"d={block}&next=1",  # a query value
        f"{block}\n0",  # an exit status under a block that needs no padding
        f"{block}\ndone",  # a word under it
        f"com/{block}",  # text glued in front, read as `com/<run>` is
        "\u200b".join(block),  # read without default-ignorable characters
    ):
        assert not _on_main(text) and _contains_fixed_credential(text), text[:60]
    assert _on_main(f"com/{run}")
    # What ends a single run ends a block: a blank line, other text, a lone CR, padding.
    for line_break in ("\n\n", " \n", "\r", "=\n"):
        assert not _contains_fixed_credential(_wrapped(run, 76, line_break)), line_break


def test_clean_wrapped_text_is_not_a_credential() -> None:
    rng = random.Random(57771)
    cases = [
        "\n".join(f"{rng.getrandbits(160):040x}" for _ in range(40)),  # a column of hashes
        "\n".join(textwrap.wrap(CLEAN_NOTE, 72)),
        "one\ntwo\nthree",
    ]
    for body in (CLEAN_NOTE.encode(), rng.randbytes(4096)):
        cases += [_wrapped(base64.b64encode(body).decode(), *shape) for shape in SHAPES]
    for text in cases:
        assert not _contains_fixed_credential(text), text[:60]


def test_text_with_no_line_break_answers_as_before(monkeypatch: pytest.MonkeyPatch) -> None:
    """The wrapped read is the only new one, and it is not reached without a line break."""
    monkeypatch.setattr(redaction_entropy, "_decode_b64_chunk", None)  # a call would raise
    flat = [text for text in CORPUS if "\n" not in text]
    answers = [_contains_fixed_credential(text) for text in flat]
    assert answers == [_on_main(text) for text in flat]
    assert len(flat) >= 100 and 10 <= sum(answers) < len(flat), "the corpus holds both answers"


def test_a_line_break_only_adds_what_the_joined_run_already_answers() -> None:
    """Over the corpus, and every two of its short texts a line break apart: no True is
    lost, and a new True is a text main reads as a credential with the break removed."""
    for text in CORPUS:
        assert _contains_fixed_credential(text) == _on_main(text), text[:60]
    short = [text for text in CORPUS if "\n" not in text and len(text) <= 200]
    gained = 0
    for line_break in ("\n", "\r\n"):
        for first in short:
            for second in short:
                text = f"{first}{line_break}{second}"
                was, now = _on_main(text), _contains_fixed_credential(text)
                assert now or not was, text[:120]
                if now and not was:
                    gained += 1
                    assert _on_main(first + second), text[:120]
    assert len(short) >= 100 and gained, "no pair of corpus texts forms a block"


def test_the_scan_is_linear_in_blocks_that_overlap(monkeypatch: pytest.MonkeyPatch) -> None:
    """A last line opens the next block, so a staircase of lines is the worst case: a
    line is in two blocks and a block is read at most four ways."""
    stairs = "\n".join("A" * width for width in range(400, 0, -1) for _ in range(2))
    sizes: list[int] = []
    real = redaction_entropy._decode_b64_chunk
    monkeypatch.setattr(
        redaction_entropy, "_decode_b64_chunk", lambda c: sizes.append(len(c)) or real(c)
    )
    assert not _contains_fixed_credential(stairs)
    assert len(sizes) > 400 and sum(sizes) <= 8 * len(stairs)
    # The line pattern selects what its counted spelling selects.
    counted = re.compile(r"[A-Za-z0-9+/]+={0,2}|={1,2}")
    for text in (*CORPUS, stairs, "=" * 9, "ab===\n=c=\r\n==d"):
        spans = [m.span() for m in redaction_entropy._B64_WRAP_LINE_RE.finditer(text)]
        assert spans == [m.span() for m in counted.finditer(text)], text[:60]


@pytest.mark.parametrize(("width", "line_break"), SHAPES, ids=SHAPE_IDS)
def test_url_callers_treat_the_wrapped_form_as_the_single_run(width: int, line_break: str) -> None:
    run = _run(NOTE + ".")  # padded, so the single run is percent-encoded too
    block = _wrapped(run, width, line_break)
    one, wrapped = _url(run), _url(block)
    assert "%0A" in wrapped and "\n" not in wrapped
    assert _answers(wrapped) == _answers(one) == REFUSED
    for url in (one, wrapped):
        # The Blocked link card: a credential rule, which an allowed host does not relax.
        (record,) = blocked_links(f"see {url} now", allowed_hosts=frozenset({HOST}))
        assert (record["rule"], record["withheld"]) == REFUSED[1][0]
        assert diagnose_oauth_url_credential(url).rule == "fixed_credential_decoded"
    # A path keeps the text glued in front of a block in its run, wrapped or not. `cb/`
    # leaves the run decodable. `u/` does not, on main and here, and the block is then
    # refused because its lines after the first decode to the token themselves.
    for before in ("cb/", "u/"):
        one, wrapped = _url(run, before), _url(block, before)
        assert bool(scan_exfiltration_urls(one)) is (before == "cb/")
        assert scan_exfiltration_urls(wrapped) == REFUSED[0]
        assert _on_main("".join(block.split(line_break)[1:]))
        assert sanitized_oauth_endpoint(wrapped) == sanitized_oauth_endpoint(one)
        assert oauth_url_contains_credential(wrapped) is oauth_url_contains_credential(one)


@pytest.mark.parametrize(("width", "line_break"), SHAPES, ids=SHAPE_IDS)
def test_text_behind_a_block_and_a_line_under_it(width: int, line_break: str) -> None:
    """Once a block is wrapped, text glued behind it and a line under it look alike, so
    it is refused wherever its one-run form is, and where its own lines hold the token."""
    for note in (NOTE, NOTE + "y" * 15, EARLY):  # a short last line, a full one at 76, six lines
        run = _run(note)
        block = _wrapped(run, width, line_break)
        # Glued and aligned, or a line under the block: main refuses the one-run form.
        for behind in ("/abc", f"{line_break}0", f"{line_break}done"):
            assert _on_main(f"com/{run}{behind}")
            assert _contains_fixed_credential(f"com/{block}{behind}")
            one, wrapped = (_url(body, "cb%2F") + quote(behind, safe="/") for body in (run, block))
            assert _answers(wrapped) == _answers(one) == REFUSED
            assert sanitized_oauth_endpoint(wrapped) == sanitized_oauth_endpoint(one)
            literal = [f"https://{HOST}/cb/{body}{behind}" for body in (run, block)]
            assert oauth_url_contains_credential(literal[1]) is True
            assert sanitized_oauth_endpoint(literal[1]) == sanitized_oauth_endpoint(literal[0])
        # Glued and not aligned: main cannot decode the one-run form. The block is
        # refused only when its lines before the last decode to the token themselves.
        own_lines = _on_main("com/" + "".join(block.split(line_break)[:-1]))
        assert not _on_main(f"com/{run}/x")
        assert _contains_fixed_credential(f"com/{block}/x") is own_lines
        one, wrapped = (_url(body, "cb%2F") + "/x" for body in (run, block))
        assert _answers(one)[:2] == ([], [])
        assert _answers(wrapped)[:2] == (REFUSED[:2] if own_lines else ([], []))
    assert own_lines, "the early token sits before the last line"


def test_oauth_callers_given_a_literal_line_break() -> None:
    """The OAuth gate takes one URL string, so a line break can reach it as written."""
    for body in (_run(), _wrapped(_run()), _wrapped(_run(), 64, "\r\n")):
        url = f"https://{HOST}/u?d={body}"
        assert oauth_url_contains_credential(url) is True
        assert diagnose_oauth_url_credential(url).rule == "fixed_credential_raw"
        assert sanitized_oauth_endpoint(url) == (HOST, "/u")


def test_clean_urls_and_text_are_left_as_they_were() -> None:
    clean = _wrapped(_run(CLEAN_NOTE))
    text = f"the build log, wrapped:\n{clean}\nend of log"
    assert not _contains_fixed_credential(text)
    assert scan_exfiltration_urls(text) == [] and blocked_links(text) == []
    assert replace_blocked_links(text) == (text, 0)
    # A clean wrapped block in a query is held by the query heuristic alone, as before:
    # no credential rule, the card keeps its actions, and an allowed host relaxes it.
    (record,) = blocked_links(_url(clean))
    assert record["rule"].startswith("exfil_query_") and record["withheld"] is None
    assert blocked_links(_url(clean), allowed_hosts=frozenset({HOST})) == []
    # An approved endpoint's state and PKCE values are high-entropy and stay unrefused.
    state = base64.urlsafe_b64encode(random.Random(1).randbytes(48)).decode().rstrip("=")
    challenge = base64.urlsafe_b64encode(random.Random(2).randbytes(32)).decode().rstrip("=")
    oauth = (
        "https://api.notion.com/v1/oauth/authorize?client_id=client123&response_type=code"
        f"&state={state}&code_challenge={challenge}&code_challenge_method=S256"
    )
    assert len(challenge) == 43 and not _contains_fixed_credential(oauth)
    assert diagnose_oauth_url_credential(oauth) is None
    assert oauth_url_contains_credential(oauth) is False
    assert sanitized_oauth_endpoint(oauth) == ("api.notion.com", "/v1/oauth/authorize")
