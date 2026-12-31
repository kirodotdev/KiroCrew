"""A child's stderr tail is published only when neither spelling carries a secret.

The ring buffer stores one entry per stderr line, so a secret a harness
wrapped across two lines comes back with the join separator inside it, and a
token format (one contiguous run with its checksum) does not match either half.
"""

from __future__ import annotations

from collections import deque
from unittest.mock import AsyncMock, MagicMock

import pytest

from kiro_crew.acp.client import AcpClient, AcpError
from kiro_crew.acp.stderr_tail import STDERR_TAIL_MAX_CHARS, STDERR_WITHHELD, safe_stderr_tail
from kiro_crew.testing.synthetic_credentials import github_classic

# A synthetic GitHub token with a valid checksum and no label the redactor
# anchors on, wrapped across two lines: neither half is a token, only the
# rejoined run is.
_KEY = github_classic(seed=51)
_WRAPPED = ["auth failed key=" + _KEY[:18], _KEY[18:] + " rejected"]


@pytest.mark.parametrize("sep", ["; ", " | ", "\n"])
def test_a_secret_wrapped_across_two_lines_is_withheld(sep):
    out = safe_stderr_tail(_WRAPPED, sep)
    assert out == STDERR_WITHHELD
    assert _KEY[:18] not in out
    assert _KEY[18:] not in out


@pytest.mark.parametrize("sep", ["; ", " | ", "\n"])
@pytest.mark.parametrize(
    "lines",
    [
        ["auth failed key=" + _KEY[:18], "    " + _KEY[18:] + " rejected"],
        ["auth failed key=" + _KEY[:18] + "  ", _KEY[18:] + " rejected"],
        ["auth failed key=" + _KEY[:18] + " ", "\t" + _KEY[18:] + " rejected"],
    ],
    ids=["indented-continuation", "trailing-space", "both"],
)
def test_a_secret_wrapped_with_whitespace_at_the_break_is_withheld(lines, sep):
    assert safe_stderr_tail(lines, sep) == STDERR_WITHHELD


def test_a_contiguous_secret_is_withheld_too():
    assert safe_stderr_tail([f"token {_KEY} rejected"], "; ") == STDERR_WITHHELD


def test_a_clean_tail_is_published_as_joined():
    lines = ["warming up", "Error: failed to create sandbox dir"]
    assert safe_stderr_tail(lines, "; ") == "warming up; Error: failed to create sandbox dir"


def test_nothing_to_publish_is_empty():
    assert safe_stderr_tail([], "; ") == ""
    assert safe_stderr_tail(["", "  "], "") == ""


def test_a_secret_straddling_the_cut_is_withheld():
    """The check runs before the cut, so a fragment past the window cannot leak."""
    line = f"token {_KEY} rejected"
    # Sized so the last STDERR_TAIL_MAX_CHARS characters start 10 characters
    # into the key: the window alone holds a 30-character run no pattern knows.
    rest = ("lorem ipsum " * 400)[: STDERR_TAIL_MAX_CHARS + len("token ") + 10 - len(line) - 2]
    lines = [line, rest]
    window = "; ".join(lines)[-STDERR_TAIL_MAX_CHARS:]
    assert window.startswith(_KEY[10:])
    assert safe_stderr_tail(lines, "; ") == STDERR_WITHHELD


def test_the_tail_is_bounded_and_keeps_the_end():
    lines = ["lorem ipsum dolor sit amet" for _ in range(200)] + ["the verdict"]
    out = safe_stderr_tail(lines, "; ")
    assert len(out) <= STDERR_TAIL_MAX_CHARS
    assert out.endswith("the verdict")


@pytest.mark.asyncio
async def test_process_exit_error_does_not_publish_a_wrapped_secret():
    client = AcpClient()
    client._cancelled = False
    client._buffer = MagicMock()
    client._buffer.__bool__ = lambda s: False
    client._process = MagicMock()
    client._process.returncode = 1
    client._process.stdout = MagicMock()
    client._process.stdout.readline = AsyncMock(return_value=b"")
    client._stderr_lines = deque(_WRAPPED, maxlen=20)
    client._stderr_task = MagicMock()
    client._stderr_task.done.return_value = True

    with pytest.raises(AcpError, match="ACP process exited") as exc_info:
        await client._read_message(timeout=1.0)

    message = str(exc_info.value)
    assert STDERR_WITHHELD in message
    assert _KEY[:18] not in message
    assert _KEY[18:] not in message


def test_join_redacting_wrapped_redacts_the_key_and_keeps_the_lines_around_it():
    from kiro_crew.acp.stderr_tail import join_redacting_wrapped

    joined = join_redacting_wrapped(["starting", *_WRAPPED, "exiting"])
    assert _KEY[:18] not in joined
    assert _KEY[18:] not in joined
    lines = joined.split("\n")
    assert lines[0] == "starting"
    assert lines[-2].endswith(" rejected")
    assert lines[-1] == "exiting"
    assert join_redacting_wrapped(["a", "b c"]) == "a\nb c"
    assert join_redacting_wrapped([]) == ""


def test_join_redacting_wrapped_masks_a_key_wrapped_over_three_lines():
    from kiro_crew.acp.stderr_tail import join_redacting_wrapped

    key = "aB3dE5fG7hJ9kL1mN2pQ4rS6tU8vW0xY2zA4bC6d"
    pieces = [key[:13], key[13:26], key[26:]]
    lines = ["secret_access_key=" + pieces[0], pieces[1], pieces[2] + " no space left on device"]
    joined = join_redacting_wrapped(lines)
    for piece in pieces:
        assert piece not in joined
    assert joined.count("\n") == 2
    assert joined.endswith(" no space left on device")


@pytest.mark.parametrize("long_last_line", [False, True], ids=["short", "long-last-line"])
def test_join_redacting_wrapped_masks_a_key_wrapped_over_four_lines_after_a_diagnostic(
    long_last_line,
):
    """The diagnostic glues onto the label in the whole reading; the window from
    the label's own line reads all four pieces, also when the last line is too long
    for a run of lines from there to fit a window."""
    from kiro_crew.acp.stderr_tail import _WRAP_WINDOW_CHARS, join_redacting_wrapped

    key = "aB3dE5fG7hJ9kL1mN2pQ4rS6tU8vW0xY2zA4bC6d"
    pieces = [key[i : i + 10] for i in range(0, 40, 10)]
    after = " rejected"
    if long_last_line:
        after += " " + "x" * (2 * _WRAP_WINDOW_CHARS)
    lines = ["diag42", "secret_access_key=" + pieces[0], *pieces[1:3], pieces[3] + after]
    joined = join_redacting_wrapped(lines)
    for piece in pieces:
        assert piece not in joined
    assert joined.split("\n")[0] == "diag42"
    assert joined.endswith(after)


def test_join_redacting_wrapped_masks_a_key_that_ends_its_line_before_a_word():
    """The next line glues onto the key's last piece in any reading that runs on
    past it; the run of lines that stops at the key's own break reads it whole."""
    from kiro_crew.acp.stderr_tail import join_redacting_wrapped

    key = "aB3dE5fG7hJ9kL1mN2pQ4rS6tU8vW0xY2zA4bC6d"
    after = "sandbox initialization failed: Operation not permitted"
    lines = ["secret_access_key=" + key[:18], key[18:], after, "Error: Failed to spawn"]
    joined = join_redacting_wrapped(lines)
    assert key[:18] not in joined
    assert key[18:] not in joined
    assert joined.split("\n")[2:] == [after, "Error: Failed to spawn"]


@pytest.mark.parametrize(
    "mark",
    [
        "",
        "\x1b[0m",
        "\u200b",
        "\x07",
        "\x9b1;31m",
        "\x1bP1$r\x1b\\",
        "\x1b_Gf=100;AAAA\x1b\\",
    ],
    ids=[
        "plain",
        "ansi-reset",
        "zero-width-space",
        "bel",
        "eight-bit-csi-with-separator",
        "dcs-string",
        "apc-string",
    ],
)
@pytest.mark.parametrize("label", ["api_key=", "Authorization: Bearer "], ids=["api-key", "bearer"])
def test_join_redacting_wrapped_leaves_the_line_after_an_unwrapped_key_whole(label, mark):
    """A key that ends its line, or is followed there only by characters a reader does
    not see, is already whole: the next line's first word is not read as part of it."""
    from kiro_crew.acp.stderr_tail import join_redacting_wrapped
    from kiro_crew.acp.transport_errors import registration_throttle_line
    from kiro_crew.security import redact

    key = "aB3dE5fG7hJ9kL1mN2pQ4rS6tU8vW0xY2zA4bC6dQQ"
    lines = [label + key + mark, "registration failed HTTP 429"]
    assert join_redacting_wrapped(lines) == redact("\n".join(lines))
    assert join_redacting_wrapped(lines).split("\n")[1] == lines[1]
    assert registration_throttle_line(join_redacting_wrapped(lines)) is not None


@pytest.mark.parametrize(
    "code",
    [
        ("\x1b[3", "1m"),
        ("\x1b]0;ti", "tle\r"),
        ("\x1bP1$", "r\r"),
        ("\x1b_Gf", "=100\r"),
        ("\x9d0;ti", "tle\x07"),
        ("\x1bP1$r", "\x1b\u200b\\"),
    ],
    ids=[
        "sgr",
        "osc-string",
        "dcs-string",
        "apc-string",
        "eight-bit-osc",
        "dcs-string-zero-width-space-in-terminator",
    ],
)
def test_join_redacting_wrapped_keeps_the_line_after_a_label_a_split_code_ends(code):
    """A control code the wrap splits joins its two lines' text where a reader reads past
    it, so a label after that code is not read as opening its line: the next line's first
    word is not read as its value."""
    from kiro_crew.acp.stderr_tail import join_redacting_wrapped
    from kiro_crew.acp.transport_errors import registration_throttle_line
    from kiro_crew.security import redact

    head, tail = code
    lines = ["note " + head, tail + "api_key=", "registration failed HTTP 429"]
    joined = join_redacting_wrapped(lines)
    assert joined == redact("\n".join(lines))
    assert joined.split("\n")[2] == lines[2]
    assert registration_throttle_line(joined) is not None


@pytest.mark.parametrize("long_last_line", [False, True], ids=["short", "long-last-line"])
@pytest.mark.parametrize("bare", ["api_key=", "token:"])
def test_join_redacting_wrapped_masks_a_wrapped_key_after_a_bare_label_line(bare, long_last_line):
    """A bare label line makes the next line's half key read as a value that ends at
    its break. That is not the key shown whole, so the key's tail is masked as well,
    and the throttle words after it keep their line. Also when the key's last line
    is too long for a run of lines from the key's own line to fit a window."""
    from kiro_crew.acp.stderr_tail import _WRAP_WINDOW_CHARS, join_redacting_wrapped
    from kiro_crew.acp.transport_errors import registration_throttle_line
    from kiro_crew.testing.synthetic_credentials import aws_secret

    key = aws_secret()
    after = " Dynamic registration failed: HTTP 429 Too Many Requests"
    if long_last_line:
        after += " " + "x" * (2 * _WRAP_WINDOW_CHARS)
    lines = [bare, "secret_access_key=" + key[:18], key[18:] + after]
    joined = join_redacting_wrapped(lines)
    for at in range(len(key) - 3):
        assert key[at : at + 4] not in joined
    assert joined.count("\n") == 2
    assert joined.endswith(after)
    assert registration_throttle_line(joined) is not None


def _signed_token(pad: int, seed: int) -> tuple[str, str, str]:
    """``(token, header, payload)`` of a synthetic RS256 JWT with a *pad*-character claim."""
    import base64
    import json

    from kiro_crew.testing.synthetic_credentials import synth

    def b64url(obj: dict[str, object]) -> str:
        raw = json.dumps(obj, separators=(",", ":")).encode()
        return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()

    head = b64url({"alg": "RS256", "typ": "JWT"})
    body = b64url({"sub": "user-1", "pad": synth(pad, seed=seed)})
    return f"{head}.{body}.{synth(342, seed=seed + 1)}", head, body


def test_join_redacting_wrapped_leaves_no_suffix_of_a_token_a_window_cut():
    """A token starting a line longer than two windows, after a line so long that
    the window around the earlier break ends inside the token: that window masks
    only the token's head, and no unrecognisable tail of it is left behind."""
    from kiro_crew.acp.stderr_tail import _WRAP_WINDOW_CHARS, join_redacting_wrapped
    from kiro_crew.security import redact

    token, head, body = _signed_token(1400, seed=7)
    cut = len(head) + len(body) + 2 + 100
    filler = ("lorem ipsum " * (_WRAP_WINDOW_CHARS // 12))[: _WRAP_WINDOW_CHARS - cut - 1] + ":"
    tail = " no space left on device " + "x" * (2 * _WRAP_WINDOW_CHARS)
    lines = ["error:", filler, token + tail]
    # The window around the first break ends inside the signature, so it still
    # reads a whole JWT shape and masks only that head of the token.
    assert _WRAP_WINDOW_CHARS - len(lines[1]) == cut < len(token)
    published = redact(join_redacting_wrapped(lines))
    assert token[-60:] not in published
    assert "no space left on device" in published


def test_join_redacting_wrapped_masks_a_long_signed_token_wrapped_over_two_lines():
    """A signed web token of thousands of characters wrapped far from its start:
    a window holds the longest token of a format with a length limit, so no piece
    of it is left on either line and the cause after it keeps its line."""
    from kiro_crew.acp.stderr_tail import _WRAP_WINDOW_CHARS, join_redacting_wrapped
    from kiro_crew.security import redact
    from kiro_crew.security.redaction_structured.table import TABLE

    token, _head, _body = _signed_token(3060, seed=9)
    cut = 2600
    lines = ["error: " + token[:cut], token[cut:] + " no space left on device"]
    published = redact(join_redacting_wrapped(lines))
    for at in (0, cut - 80, cut - 40, cut, cut + 40, len(token) - 40):
        assert token[at : at + 40] not in published
    assert published.count("\n") == 1
    assert published.endswith(" no space left on device")
    longest = max(
        *(row.max_total for row in TABLE.formats),
        *(row.max_total for row in TABLE.jose),
        *(row.max_block for row in TABLE.armour),
    )
    assert _WRAP_WINDOW_CHARS >= longest


@pytest.mark.parametrize(
    "decoration",
    [("\x1b[31m", "\x1b[0m"), ("", "\u200b" * 8)],
    ids=["colour-code-per-character", "zero-width-run-per-character"],
)
def test_join_redacting_wrapped_masks_a_long_token_decorated_character_by_character(decoration):
    """A long signed web token with every character decorated by what a reader does not
    see, wrapped across two lines: as written it is longer than any window, so the
    windows are counted in the characters each reading of the redaction shows."""
    from kiro_crew.acp.stderr_tail import _WRAP_WINDOW_CHARS, join_redacting_wrapped
    from kiro_crew.security import redact

    before, after = decoration
    token, _head, _body = _signed_token(3060, seed=11)
    cut = 2600

    def decorated(text: str) -> str:
        return "".join(before + c + after for c in text)

    assert len(decorated(token)) > 2 * _WRAP_WINDOW_CHARS
    lines = [
        "error: " + decorated(token[:cut]),
        decorated(token[cut:]) + " no space left on device",
    ]
    published = redact(join_redacting_wrapped(lines))
    undecorated = published.replace(before, "").replace(after, "")
    for at in (0, cut - 80, cut - 40, cut, cut + 40, len(token) - 40):
        assert token[at : at + 40] not in undecorated
    assert published.count("\n") == 1
    assert published.endswith(" no space left on device")


@pytest.mark.parametrize("mark", ["\x1b[0m", "\u200b"], ids=["ansi-reset", "zero-width-space"])
def test_join_redacting_wrapped_leaves_no_suffix_of_a_token_a_hidden_character_splits(mark):
    """A token on the line after a break with a character a reader does not see
    inside it: the head the break-free reading finds is masked together with the
    whole token the redaction finds, so its suffix is not left behind."""
    from kiro_crew.acp.stderr_tail import join_redacting_wrapped
    from kiro_crew.security import redact
    from kiro_crew.testing.synthetic_credentials import SAMPLE_SLACK_BOT_TOKEN as token

    lines = ["error:", token[:15] + mark + token[15:] + " no space left on device"]
    published = redact(join_redacting_wrapped(lines))
    assert token[:15] not in published
    assert token[15:] not in published
    assert published.endswith(" no space left on device")


@pytest.mark.parametrize("mark", ["\x1b[0m", "\u200b"], ids=["ansi-reset", "zero-width-space"])
def test_join_redacting_wrapped_masks_a_wrapped_token_a_hidden_character_splits(mark):
    """A token wrapped across two lines with a character a reader does not see in
    its first piece: the windows are read past it as the redaction reads a text,
    so no piece of the token is left on either line."""
    from kiro_crew.acp.stderr_tail import join_redacting_wrapped
    from kiro_crew.security import redact

    lines = ["error: " + _KEY[:10] + mark + _KEY[10:18], _KEY[18:] + " no space left on device"]
    published = redact(join_redacting_wrapped(lines))
    for piece in (_KEY[:10], _KEY[10:18], _KEY[18:]):
        assert piece not in published
    assert published.count("\n") == 1
    assert published.endswith(" no space left on device")


@pytest.mark.parametrize(
    "mark", ["\u200b", "\xad", "\ufeff"], ids=["zero-width-space", "soft-hyphen", "byte-order-mark"]
)
def test_join_redacting_wrapped_masks_a_wrapped_key_after_a_code_a_hidden_character_splits(mark):
    """A key wrapped after a label that follows a colour code with a character a reader
    does not see inside it: no reading the redaction applies shows the label's first
    piece as a whole key, so no piece of the key is left on either line."""
    from kiro_crew.acp.stderr_tail import join_redacting_wrapped
    from kiro_crew.security import redact

    lines = [
        "error: \x1b[3" + mark + "1mapi_key=" + _KEY[:18],
        _KEY[18:] + " registration failed HTTP 429",
    ]
    published = redact(join_redacting_wrapped(lines))
    for piece in (_KEY[:18], _KEY[18:], *(_KEY[at : at + 8] for at in (0, 10, 18, 26, 32))):
        assert piece not in published
    assert published.count("\n") == 1
    assert published.endswith("registration failed HTTP 429")


@pytest.mark.parametrize(
    ("lead", "head", "tail"),
    [
        ("\x1b", "\x1b[", "31m"),
        ("\x1b", "\x1b[3", "1m"),
        ("\x9b", "\x1b[1;", "31m"),
        ("\x1b]0;", "\x1b]0;ti", "tle\x07"),
    ],
    ids=["lone-escape", "lone-escape-code-split-in-parameter", "lone-eight-bit-csi", "open-osc"],
)
def test_join_redacting_wrapped_masks_a_wrapped_key_whose_first_line_ends_inside_a_code(
    lead, head, tail
):
    """A key wrapped inside a control code the wrap splits, after a label a lone or open
    code hides from a terminal: the first line's own text masks nothing in any reading,
    so no piece of the key is left on either line."""
    from kiro_crew.acp.stderr_tail import join_redacting_wrapped
    from kiro_crew.security import redact

    lines = [
        "error: " + lead + "api_key=" + _KEY[:10] + head,
        tail + _KEY[10:] + " registration failed HTTP 429",
    ]
    published = redact(join_redacting_wrapped(lines))
    for piece in (_KEY[:10], _KEY[10:], *(_KEY[at : at + 8] for at in (0, 10, 18, 26, 32))):
        assert piece not in published
    assert published.count("\n") == 1
    assert published.endswith("registration failed HTTP 429")


def test_join_redacting_wrapped_never_merges_the_lines_of_two_separate_secrets():
    """Evidence split over two lines must stay split: a per-line signature such as
    the registration throttle needs both of its words on ONE line."""
    from kiro_crew.acp.stderr_tail import join_redacting_wrapped
    from kiro_crew.acp.transport_errors import registration_throttle_line

    lines = [
        "Dynamic registration failed " + github_classic(seed=52),
        "HTTP 429 Too Many Requests " + github_classic(seed=53),
    ]
    joined = join_redacting_wrapped(lines)
    assert joined.count("\n") == 1
    assert registration_throttle_line(joined) is None


def test_shown_line_quotes_the_shown_line_at_the_classified_position():
    """Classified on the lines as written, quoted from the join: the label a bare
    line ends does not cost the next line its verdict, and a wrapped key's half
    stays out of the quoted line."""
    from kiro_crew.acp.stderr_tail import join_redacting_wrapped, shown_line
    from kiro_crew.acp.transport_errors import registration_throttle_line

    lines = ["api_key=", "registration failed HTTP 429"]
    classified = "\n".join(lines)
    line = registration_throttle_line(classified)
    assert line == "registration failed HTTP 429"
    shown = join_redacting_wrapped(lines)
    assert shown_line(classified, shown, line) == shown.splitlines()[1].strip()
    lines = [_WRAPPED[0], _WRAPPED[1] + "  "]
    quoted = shown_line("\n".join(lines), join_redacting_wrapped(lines), lines[1].strip())
    assert quoted.endswith(" rejected")
    assert _KEY[18:] not in quoted
    assert shown_line("a\nb", "a\nB", "c") == STDERR_WITHHELD


def test_shown_line_withholds_when_a_pem_block_changes_the_line_count():
    """The redaction masks a multi-line block whole, so a position past it names a
    different line: the verdict stands and nothing of the shown text is quoted."""
    from kiro_crew.acp.stderr_tail import join_redacting_wrapped, shown_line
    from kiro_crew.testing.synthetic_credentials import B64, synth

    body = [synth(64, B64, seed) for seed in (5, 6)]
    pem = ["-----BEGIN " "PRIVATE KEY-----", *body, "-----END " "PRIVATE KEY-----"]
    lines = [*pem, "registration failed HTTP 429"]
    shown = join_redacting_wrapped(lines)
    assert shown.count("\n") < len(lines) - 1
    assert shown_line("\n".join(lines), shown, lines[-1]) == STDERR_WITHHELD
