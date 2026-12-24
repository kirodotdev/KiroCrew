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

from kiro_crew.security import redact_credentials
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
        textwrap.indent(block, "    "),  # a Markdown code block
        textwrap.indent(block, "\t"),
        f"- a list item\n\n{textwrap.indent(block, ' ' * 6)}\n",  # deeper, under a list item
    ):
        assert any(lk.snippet.startswith("Redacted base64-encoded") for lk in scan(text, "t"))
    # Not joined: a blank line inside an indented block, and a `> ` quote prefix.
    apart = textwrap.indent(block, "    ").replace("\n", "\n\n")
    assert not scan(apart, "t") and not scan(textwrap.indent(block, "> "), "t")
    # A GitHub token is a literal pattern; wrapped in base64 it is found by decoding.
    found = scan(block, "t")
    assert found and all(lk.snippet.startswith("Redacted base64-encoded cred") for lk in found)
    # The redactor reads a run from 24 characters, so a joined run keeps no floor of 40.
    short = base64.b64encode(b"db_password=FakeValue01xyz.").decode()
    assert len(short) == 36 and scan(short, "t")
    for width in (20, 16, 12):
        assert scan(_wrapped(short, width), "t"), width
    # Hex is read as on main: one run by the redactor, a wrapped block of it not at all.
    assert scan(fake.encode().hex(), "t") and not scan(_wrapped(fake.encode().hex(), 32), "t")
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


def _counted(monkeypatch: pytest.MonkeyPatch):
    """``scan_text`` of a fresh builder copy, and the length of each text its redactor gets."""
    mod = load_build()
    owner = sys.modules[mod.scan_text.__module__]
    read: list[int] = []
    redactor = owner._CANONICAL_REDACTOR
    monkeypatch.setattr(
        owner, "_CANONICAL_REDACTOR", lambda text: read.append(len(text)) or redactor(text)
    )
    return mod.scan_text, read


def test_words_a_line_break_apart_cost_no_redactor_call(monkeypatch: pytest.MonkeyPatch) -> None:
    """A table or a list joins the last word of each line to the first of the next, and
    in the URL-safe alphabet a name with ``_`` or ``-`` is a word too. Those joins are
    under the scan's floor for a base64 run, so only the whole text is read."""
    scan, read = _counted(monkeypatch)
    for table in (
        "\n".join(f"item{row},completed" for row in range(500)),
        "\n".join("0 1" for _ in range(500)),
        "# FAQ\nStore hours are 9 to 6.\nRun `make release` and check the output.\n",
        "user_id\norder_id\nis_active\n",  # snake_case names
        "dry-run\nno-cache\nlog-level\n",  # kebab-case names
        "README.md\nsetup.cfg\nmain_app.py\nrun-tests.sh\n",  # file names
        "- first-post\n- about-us\n- contact\n---\n",  # slugs in a list, and a rule
    ):
        read.clear()
        assert scan(table, "t") == []
        assert read == [len(table)], table[:40]
    # Longer names join into runs over the floor. They are read, and they are clean.
    long_names = "\n".join(f"configuration_setting_{n:02d}" for n in range(40))
    long_slugs = "\n".join(f"release-notes-for-version-{n:02d}" for n in range(40))
    # A joined run is left as hex only when ALL of it is hex: pair one is not read, pair two is.
    read.clear()
    assert scan("deadbeef" * 3 + "\n" + "cafebabe" * 3, "t") == []
    assert scan("deadbeef" * 3 + "\n" + "plainwordsplainwords1234", "t") == []
    assert read == [49, 49, 48]
    # Two labels that join into the spelling of a token are still two labels.
    glued = ("pypi-package\nmetadata-configuration\n", "npm_\nconfigurationsettingsvalue01\n")
    glued += ("AKIA" + "\n" + "QWERTYUIOPASDFGH\n",)  # the same in the standard alphabet
    for text in (long_names, long_slugs, *glued):
        assert scan(text, "t") == []


def test_a_wrapped_url_safe_block_answers_as_its_one_run_form(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The redactor decodes the URL-safe alphabet too (``basenc --base64url`` wraps at 76),
    so the scan reads a block in each alphabet. ``~``, ``>`` and ``?`` in the text are what
    put ``-`` and ``_`` into an encoding."""
    scan, read = _counted(monkeypatch)
    secret = "db_password=" + "Fake~Val>ue?01~xyz>Qq?Ww~Ee>Rr?Tt~Yy>Uu?Ii~Oo>Pp?"
    for shift in range(3):
        note = f"{FILLER[: 100 + shift]} {secret} {FILLER}"
        run = base64.urlsafe_b64encode((note + "." * (-len(note) % 3)).encode()).decode()
        lines = [run[at : at + 76] for at in range(0, len(run), 76)]
        assert set("-_") & set(run) and scan(run, "t") and not any(scan(ln, "t") for ln in lines)
        for line_break in ("\n", "\r\n"):
            assert scan(line_break.join(lines), "t"), shift
    # A block with neither `+/` nor `-_` is valid in both alphabets. Each of its runs,
    # the whole block and the block without its short last line, is read once.
    plain = base64.b64encode(b"plain words, nothing else here " * 6).decode()
    assert not set("+/-_") & set(plain)
    wrapped = _wrapped(plain)
    read.clear()
    assert scan(wrapped, "t") == []
    assert read == [len(wrapped), len(plain), len(plain) - len(plain) % 76]


def test_a_joined_run_counts_unless_its_only_finding_is_a_literal_pattern(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """For a joined run the scan drops the redactor's two literal warnings and keeps every
    other one, so the "unavailable" warning and a warning it does not know refuse."""
    owner = sys.modules[load_build().scan_text.__module__]
    url = "open https://host.example.test/?token=Xk9fQ2mP4nR7sT1v now"
    literal = redact_credentials(KINDS["github_token"][0])[1]  # the redactor's real forms
    literal += redact_credentials(url, token_param_prefixes=())[1]
    names = ["Redacted credential pattern", "Redacted token parameter value"]
    assert [form.split(" (")[0] for form in literal] == names
    clean = _wrapped(base64.b64encode((FILLER * 4).encode()).decode())
    redactor = owner._CANONICAL_REDACTOR
    unknown = ["Redaction unavailable: whole text replaced", "Some new warning (9 chars)"]
    cases = [([form], []) for form in literal] + [([form], [form]) for form in unknown]
    cases.append(([literal[0], unknown[0], literal[1]], [unknown[0]]))
    for said, kept in cases:
        # The whole text reads clean; only the read of a joined run answers *said*.
        monkeypatch.setattr(
            owner, "_CANONICAL_REDACTOR", lambda t: redactor(t) if "\n" in t else (t, said)
        )
        assert list(dict.fromkeys(lk.snippet for lk in owner.scan_text(clean, "t"))) == kept, said
