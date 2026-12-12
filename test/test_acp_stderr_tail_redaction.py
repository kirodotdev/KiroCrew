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


def test_join_redacting_wrapped_masks_a_key_wrapped_over_four_lines_after_a_diagnostic():
    """The diagnostic glues onto the label in the whole reading; the window from
    the label's own line reads all four pieces."""
    from kiro_crew.acp.stderr_tail import join_redacting_wrapped

    key = "aB3dE5fG7hJ9kL1mN2pQ4rS6tU8vW0xY2zA4bC6d"
    pieces = [key[i : i + 10] for i in range(0, 40, 10)]
    lines = ["diag42", "secret_access_key=" + pieces[0], *pieces[1:3], pieces[3] + " rejected"]
    joined = join_redacting_wrapped(lines)
    for piece in pieces:
        assert piece not in joined
    assert joined.split("\n")[0] == "diag42"
    assert joined.endswith(" rejected")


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


def test_join_redacting_wrapped_leaves_the_line_after_an_unwrapped_key_whole():
    from kiro_crew.acp.stderr_tail import join_redacting_wrapped
    from kiro_crew.acp.transport_errors import registration_throttle_line

    key = "aB3dE5fG7hJ9kL1mN2pQ4rS6tU8vW0xY2zA4bC6dQQ"
    lines = ["api_key=" + key, "registration failed HTTP 429"]
    assert join_redacting_wrapped(lines) == "\n".join(lines)
    assert registration_throttle_line(join_redacting_wrapped(lines)) is not None


def test_join_redacting_wrapped_leaves_no_suffix_of_a_token_a_window_cut():
    """A token longer than a window, starting a line longer than two: the window
    around the break masks its head, and the mask grows to the whole token the
    newline-joined reading finds, so no unrecognisable tail is left behind."""
    import base64
    import json

    from kiro_crew.acp.stderr_tail import join_redacting_wrapped
    from kiro_crew.security import redact
    from kiro_crew.testing.synthetic_credentials import synth

    def b64url(obj: dict[str, object]) -> str:
        raw = json.dumps(obj, separators=(",", ":")).encode()
        return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()

    head = b64url({"alg": "RS256", "typ": "JWT"})
    body = b64url({"sub": "user-1", "pad": synth(1400, seed=7)})
    token = f"{head}.{body}.{synth(342, seed=8)}"
    lines = ["error:", f"{token} no space left on device " + "x" * 2500]
    # The window around the break ends inside the signature, so it still reads a
    # whole JWT shape and masks only that head of the token.
    cut = 2048 - len(lines[0])
    assert len(head) + len(body) + 2 < cut < len(token)
    published = redact(join_redacting_wrapped(lines))
    assert token[-60:] not in published
    assert "no space left on device" in published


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
