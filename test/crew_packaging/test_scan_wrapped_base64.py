"""The bundle scan refuses a line-wrapped base64 credential as it refuses its one-run form.

Where the repo's redactor imports, which is every normal install, ``scan_text`` reads an
encoded credential through that redactor. It read base64 one run at a time, so a credential
that crossed a line break was in no run. Every value here is fake.
"""

from __future__ import annotations

import base64
import random
import sys
import textwrap

import pytest

from kiro_crew.testing.synthetic_credentials import (
    SAMPLE_AWS_SECRET,
    SAMPLE_SLACK_BOT_TOKEN,
    github_classic,
)

from .test_producer import load_build

SHAPES = [(width, line_break) for width in (76, 64) for line_break in ("\n", "\r\n")]
SHAPE_IDS = ["mime76_lf", "mime76_crlf", "pem64_lf", "pem64_crlf"]
FILLER = "filler words only, nothing real in this fixture. " * 3
# Fake kind -> (value, whether the redactor must read its one-run base64 as a credential).
# The last two are the redactor's own call today (a placeholder, a public key line): the
# wrapped form only has to answer as the one-run form does.
KINDS = {
    "aws_secret_label": ("aws_secret_access_key=" + SAMPLE_AWS_SECRET, True),
    "slack_bot_token": (SAMPLE_SLACK_BOT_TOKEN, True),
    "github_token": (github_classic(seed=47), True),
    "aws_docs_key_id": ("AKIA" + "IOSFODNN7" + "EXAMPLE", False),
    "ssh_public_key": ("ssh-rsa " + "AAAAB3NzaC1yc2EAAAADAQABAAABAQC7fake", False),
}
# The swap that takes the redactor away, as a build without ``kiro_crew.security`` runs.
_NO_REDACTOR = (
    "    _CANONICAL_REDACTOR: Callable[[str], tuple[str, list[str]]] | None = redact_credentials",
    "    _CANONICAL_REDACTOR = None",
)


def _run(fake: str, width: int = 76, pad: int = 0) -> str:
    """Base64 of a note whose fake value is cut three characters in by a *width* wrap."""
    note = f"{FILLER[: width * 3 // 4 * 2 - 4]} {fake} {FILLER}"
    return base64.b64encode((note + "." * (-len(note) % 3 + pad)).encode()).decode()


def _wrapped(run: str, width: int = 76, line_break: str = "\n") -> str:
    return line_break.join(textwrap.wrap(run, width))


@pytest.mark.parametrize(("width", "line_break"), SHAPES, ids=SHAPE_IDS)
def test_a_wrapped_block_answers_as_its_one_run_form(width: int, line_break: str) -> None:
    scan = load_build().scan_text
    for kind, (fake, refused) in KINDS.items():
        run = _run(fake, width)
        wrapped = _wrapped(run, width, line_break)
        assert not any(scan(line, "t") for line in wrapped.split(line_break)), kind
        one_run = bool(scan(run, "t"))
        assert one_run or not refused, kind
        assert bool(scan(wrapped, "t")) is one_run, kind
        in_a_skill = f"# Notes\n\n{wrapped}\n\nSee the runbook.\n"
        assert bool(scan(in_a_skill, "skills/a/SKILL.md")) is one_run, kind


def test_the_text_around_a_block_and_a_long_block() -> None:
    scan = load_build().scan_text
    fake = KINDS["github_token"][0]
    block = _wrapped(_run(fake))
    long_run = base64.b64encode((FILLER * 400 + f"{'':21}{fake} " + FILLER).encode()).decode()
    assert len(long_run) > 70_000 and scan(long_run, "t")
    for text in (
        f"plain-id-123\n{block}",  # a block under a clean line
        f"{block}\n0",  # an exit status under a block that needs no padding
        f"{'x' * 81}\n{block}",  # a wider line above
        _wrapped(_run(fake, pad=1)),  # a padded last line
        _wrapped(_run(fake, 60), 60),  # `base64 -w 60`
        _wrapped(long_run),  # over a thousand lines, the value near the end
    ):
        assert scan(text, "t"), text[:60]
    assert all(leak.kind == "repo-redactor" for leak in scan(block, "t"))
    # The redactor reads a run from 24 characters, so a joined run keeps no floor of 40.
    short = base64.b64encode(b"db_password=FakeValue01xyz.").decode()
    assert len(short) == 36 and scan(short, "t")
    for width in (20, 16, 12):
        assert scan(_wrapped(short, width), "t"), width
    # What ends a single run ends a block: a blank line, or other text between the lines.
    for line_break in ("\n\n", " \n"):
        assert not scan(_wrapped(_run(fake), 76, line_break), "t")


def test_a_clean_bundle_text_is_still_clean() -> None:
    scan = load_build().scan_text
    rng = random.Random(57771)
    clean_text = base64.b64encode((FILLER * 40).encode()).decode()
    clean_binary = base64.b64encode(rng.randbytes(6000)).decode()
    texts = [
        "\n".join(f"{rng.getrandbits(160):040x}" for _ in range(40)),  # a column of hashes
        "\n".join(textwrap.wrap(FILLER * 10, 72)),  # wrapped prose
        f"# Encoding\nUse base64 for binary payloads.\n\n{_wrapped(clean_text)}\n",
        _wrapped(base64.b64encode((FILLER * 600).encode()).decode()),  # over 100 KB
    ]
    for body in (clean_text, clean_binary):
        texts += [body, *(_wrapped(body, *shape) for shape in SHAPES)]
    for text in texts:
        assert scan(text, "t") == [], text[:60]


def test_words_a_line_break_apart_cost_no_redactor_call(monkeypatch: pytest.MonkeyPatch) -> None:
    """A table or a list joins the last word of each line to the first of the next. Those
    joins are under the scan's floor for a base64 run, so only the whole text is read."""
    mod = load_build()
    owner = sys.modules[mod.scan_text.__module__]
    read: list[int] = []
    redactor = owner._CANONICAL_REDACTOR
    monkeypatch.setattr(
        owner, "_CANONICAL_REDACTOR", lambda text: read.append(len(text)) or redactor(text)
    )
    for table in (
        "\n".join(f"item{row},completed" for row in range(500)),
        "\n".join("0 1" for _ in range(500)),
        "# FAQ\nStore hours are 9 to 6.\nRun `make release` and check the output.\n",
    ):
        read.clear()
        assert mod.scan_text(table, "t") == []
        assert read == [len(table)]


def test_the_standalone_fallback_keeps_its_own_decode_pass() -> None:
    """Without ``kiro_crew.security`` the reader cannot be imported, so the fallback's own
    decode pass is untouched: it refuses the one-run form, and a wrapped text does not
    make it reach for the reader."""
    scan = load_build(mutate=_NO_REDACTOR).scan_text
    run = _run(KINDS["github_token"][0])
    assert any(leak.kind == "encoded-github-token" for leak in scan(run, "t"))
    assert all(leak.kind != "repo-redactor" for leak in scan(_wrapped(run), "t"))
