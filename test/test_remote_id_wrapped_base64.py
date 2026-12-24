"""A provider id that holds a line-wrapped base64 block answers as its one-run form.

``_id_embeds_hard_credential`` judges an id by the hard-credential floor alone. It read
base64 one run at a time, so a credential that crossed a line break was in no run. Every
value here is fake.
"""

from __future__ import annotations

import base64
import random
import textwrap

import pytest

from kiro_crew.dashboard.handlers.artifacts_parts.record_serialization import (
    _REMOTE_ID_CRED_TAG,
    _id_embeds_hard_credential,
    _redact_remote_response,
)
from kiro_crew.testing.synthetic_credentials import (
    SAMPLE_AWS_SECRET,
    SAMPLE_SLACK_BOT_TOKEN,
    github_classic,
)

SHAPES = [(width, line_break) for width in (76, 64) for line_break in ("\n", "\r\n")]
SHAPE_IDS = ["mime76_lf", "mime76_crlf", "pem64_lf", "pem64_crlf"]
FILLER = "filler words only, nothing real in this fixture. " * 3
# Fake kind -> (value, whether the hard floor reads it). The floor is narrower than the
# request-refusal patterns on purpose: an id must survive unless it holds one of these.
KINDS = {
    "aws_key_id": ("AKIA" + "IOSFODNN7" + "EXAMPLE", True),
    "aws_secret_label": ("aws_secret_access_key=" + SAMPLE_AWS_SECRET, True),
    "ssh_public_key": ("ssh-rsa " + "AAAAB3NzaC1yc2EAAAADAQABAAABAQC7fake", True),
    "slack_bot_token": (SAMPLE_SLACK_BOT_TOKEN, True),
    "github_token": (github_classic(seed=47), False),
}


def _run(fake: str, width: int = 76, pad: int = 0) -> str:
    """Base64 of a note whose fake value is cut three characters in by a *width* wrap.

    A line of *width* columns holds ``width * 3 // 4`` bytes, so the value starts three
    bytes before the second line break. *pad* bytes past whole triples give `=` padding.
    """
    note = f"{FILLER[: width * 3 // 4 * 2 - 4]} {fake} {FILLER}"
    return base64.b64encode((note + "." * (-len(note) % 3 + pad)).encode()).decode()


def _wrapped(run: str, width: int = 76, line_break: str = "\n") -> str:
    lines = textwrap.wrap(run, width)
    assert not any(map(_id_embeds_hard_credential, lines)), "one line reads alone"
    return line_break.join(lines)


def _shown(value: str) -> str:
    """The id as the dashboard gets it from a provider's response."""
    return _redact_remote_response({"artifacts": [{"external_id": value}]})["artifacts"][0][
        "external_id"
    ]


@pytest.mark.parametrize(("width", "line_break"), SHAPES, ids=SHAPE_IDS)
@pytest.mark.parametrize("kind", KINDS)
def test_a_wrapped_id_answers_as_its_one_run_form(kind: str, width: int, line_break: str) -> None:
    fake, hard = KINDS[kind]
    run = _run(fake, width)
    wrapped = _wrapped(run, width, line_break)
    assert _id_embeds_hard_credential(run) is hard
    assert _id_embeds_hard_credential(wrapped) is hard
    assert _shown(run) == (_REMOTE_ID_CRED_TAG if hard else run)
    assert _shown(wrapped) == (_REMOTE_ID_CRED_TAG if hard else wrapped)


def test_the_text_around_a_block_and_a_long_block() -> None:
    fake = KINDS["slack_bot_token"][0]
    block = _wrapped(_run(fake))
    long_run = base64.b64encode((FILLER * 400 + f"{'':21}{fake} " + FILLER).encode()).decode()
    assert len(long_run) > 70_000 and _id_embeds_hard_credential(long_run)
    for value in (
        f"plain-id-123\n{block}",  # a block under a clean id
        f"{block}\nplain-id-123",  # a clean id under a block
        f"{block}\n0",  # an exit status under a block that needs no padding
        f"{'x' * 81}\n{block}",  # a wider line above
        _wrapped(_run(fake, pad=1)),  # a padded last line
        _wrapped(_run(fake, 60), 60),  # `base64 -w 60`
        _wrapped(long_run),  # over a thousand lines, the value near the end
    ):
        assert _shown(value) == _REMOTE_ID_CRED_TAG, value[:60]
    # What ends a single run ends a block: a blank line, or other text between the lines.
    for line_break in ("\n\n", " \n"):
        apart = _wrapped(_run(fake), 76, line_break)
        assert _shown(apart) == apart


def test_a_clean_id_is_left_as_it_is() -> None:
    rng = random.Random(57771)
    clean_text = base64.b64encode((FILLER * 40).encode()).decode()
    clean_binary = base64.b64encode(rng.randbytes(6000)).decode()
    values = [
        "3f2b8c1e-9a4d-4e7b-b1c2-5d6e7f8091a2",
        f"sha256:{rng.getrandbits(256):064x}",
        base64.urlsafe_b64encode(rng.randbytes(48)).decode(),
        "\n".join(f"{rng.getrandbits(160):040x}" for _ in range(40)),  # a column of hashes
        f"plain-id-123\n{_wrapped(clean_text)}",
        _wrapped(base64.b64encode((FILLER * 1700).encode()).decode()),  # over 100 KB
    ]
    for body in (clean_text, clean_binary):
        values += [body, *(_wrapped(body, *shape) for shape in SHAPES)]
    for value in values:
        assert not _id_embeds_hard_credential(value), value[:60]
        assert _shown(value) == value


def test_what_the_id_check_does_not_read_as_one_run_it_does_not_read_wrapped() -> None:
    """The id check decodes base64 only, and only a run of 40 characters or more."""
    in_hex = f"{FILLER[:89]} {KINDS['slack_bot_token'][0]} {FILLER}".encode().hex()
    short = base64.b64encode((KINDS["aws_key_id"][0] + ".").encode()).decode()
    assert len(short) == 28
    for run, width in ((in_hex, 60), (short, 16)):
        assert not _id_embeds_hard_credential(run)
        assert not _id_embeds_hard_credential(_wrapped(run, width))
