"""``kirocrew eval``: a credential across the cut of a failed turn's ``Response:`` line.

``format_results`` cuts a failed turn's response to 200 characters and redacts the cut
line. That line is compared with the redaction of the whole response read as one line;
where the two first differ, the line ends in a tag. ``_as_before`` below is the cut line.
"""

from __future__ import annotations

import base64
import random
import re
from pathlib import Path

import pytest

from kiro_crew.cli_commands_eval import write_eval_artifacts
from kiro_crew.eval.runner import ScenarioResult, SessionResult, TurnResult, format_results
from kiro_crew.eval.scenario import Assertion, AssertionType
from kiro_crew.security import (
    CREDENTIAL_REDACTION_TAGS,
    redact,
    redact_credentials,
    redact_exfiltration_urls,
)
from kiro_crew.security.redaction_structured.checks import base62_crc32
from kiro_crew.security.redaction_structured.table import TABLE
from kiro_crew.testing.synthetic_credentials import ALNUM, B64, github_classic

CUT, PREFIX = 200, "     Response: "
TAG = CREDENTIAL_REDACTION_TAGS[0]
TOKEN, OTHER_TOKEN = github_classic(seed=62), github_classic(seed=63)
#: Every label the redactor reads as a known key, with the value shape its row asks for.
KEYS = [(key, row.gate) for row in TABLE.known_keys for key in row.keys]
#: What may stand before a key at a line start, and between the key and its value.
LEADS = ["", "  ", "- ", "* ", "export ", "set ", "declare ", "+", "-", " "]
SEPARATORS = [": ", "=", " = "]
#: One of each credential shape: ``{count class}`` is a run to draw, ``{name}`` a built piece.
SHAPES = (
    "{gh} | github_pat_{60} | glpat-{20u} | sk_live_{24} | SG.{22u}.{43u} | sk-proj-{40u} | "
    "sk-ant-{40u} | npm_{36} | pypi-{40u} | dop_v1_{64} | GOCSPX-{28u} | xoxb-{12d}-{24} | "
    "{9d}:{35u} | M{25u}.{6u}.{30u} | AKIA{16A} | {jwt} | {enc} | {encgh} | token={600} | "
    "Authorization: Bearer {40} | aws_secret_access_key={40b} | password=Hx7{21} | "
    "api_key: {32} | {begin}\n{pem}\n{end} | "
    "https://user:{gh}@example.com/repo.git | postgres://admin:{20}@db.example.com/x | "
    "https://example.com/api?token={40}&page=2 | https://example.com/api?key={gh}&page=2 | "
    "https://bucket.s3.amazonaws.com/o?X-Amz-Signature={64h}&x=1 | "
    "https://e.co/?sig={begin}\n{pem}\n{end}"
).split(" | ")
CLASSES = dict(zip("udAbh", (ALNUM + "-_", "0123456789", ALNUM[26:], B64, "0123456789abcdef")))


def _report(response: str) -> str:
    """The report of one scenario whose only turn failed with *response*."""
    failed = [(Assertion(type=AssertionType.CONTAINS, value="never"), False)]
    turn = TurnResult(user_message="q", agent_response=response, assertion_results=failed)
    sessions = [SessionResult(name="s1", turns=[turn])]
    return format_results([ScenarioResult(name="s", sessions=sessions)])


def _printed(response: str) -> str:
    """What the report prints after ``Response:`` (``splitlines`` breaks at more than a newline)."""
    found = [line for line in _report(response).split("\n") if line.startswith(PREFIX)]
    assert len(found) == 1, found
    return found[0][len(PREFIX) :]


def _as_before(response: str) -> str:
    """The line as it was printed when the cut line was all that was read."""
    snippet = response[:CUT].replace("\n", " ")
    snippet, _ = redact_exfiltration_urls(snippet)
    snippet, _ = redact_credentials(snippet)
    return snippet


def _holds(response: str, secrets: list[str]) -> bool:
    """The line is the line as before, or a shorter start of it plus one tag; and no
    character before the cut of a secret the one-line reading hides is printed."""
    before, line, flat = _as_before(response), _printed(response), response.replace("\n", " ")
    tag = next((t for t in CREDENTIAL_REDACTION_TAGS if line.endswith(t)), "")
    kept = line.removesuffix(tag) if line != before else line
    assert line == before or (tag and len(kept) < len(before) and before.startswith(kept))
    whole = redact(flat)
    for secret in (s.replace("\n", " ") for s in secrets):
        part = secret[: max(0, CUT - flat.index(secret))]
        start = len(before) - len(part) if before.endswith(part) else len(before)
        if part and secret not in whole and part[:4] not in whole:
            assert len(kept) <= start and (len(part) < 4 or part[:4] not in kept), ascii(response)
    return line != before


def _draw(rng: random.Random, count: int, alphabet: str = ALNUM) -> str:
    return "".join(alphabet[int(rng.random() * len(alphabet))] for _ in range(count))


def _fill(shape: str, rng: random.Random, secrets: list[str]) -> str:
    """*shape* with each run drawn and each named piece built, each added to *secrets*."""
    body = _draw(rng, 30)
    token = "ghp_" + body + base62_crc32(body)
    named = {
        "gh": token,
        "jwt": base64.b64encode(b'{"alg":"HS256","typ":"JWT"}').decode().rstrip("=")
        + f".{_draw(rng, 60)}.{_draw(rng, 43)}",
        "enc": base64.b64encode(("password=" + _draw(rng, 24)).encode()).decode(),
        "encgh": base64.b64encode(token.encode()).decode(),
        "pem": "\n".join(_draw(rng, 64, B64) for _ in range(4)),
        "begin": "-----BEGIN RSA " "PRIVATE KEY-----",
        "end": "-----END RSA " "PRIVATE KEY-----",
    }

    def piece(m: re.Match[str]) -> str:
        secrets.append(named[m[3]] if m[3] else _draw(rng, int(m[1]), CLASSES.get(m[2], ALNUM)))
        return secrets[-1]

    return re.sub(r"\{(\d+)(\w?)\}|\{(\w+)\}", piece, shape)


def _value(gate: str, rng: random.Random) -> str:
    """A value of the shape a known-key row's gate takes."""
    if gate == "secret_literal":
        return "Hx7" + _draw(rng, 21)
    return _draw(rng, 40 if gate == "aws_secret_40" else 120, B64)


def _behind(head: str, field: str, at: int) -> str:
    """*head*, filler, then *field* on its own line, ending just before index *at*."""
    return head + "x" * (at - len(head) - len(field) - 1) + "\n" + field


@pytest.mark.parametrize("pad", [160, 170, 180, 185, 190, 195, 198])
def test_a_token_across_the_cut_prints_none_of_itself(pad: int) -> None:
    assert _printed("x" * pad + " " + TOKEN + " end") == "x" * pad + " " + TAG


@pytest.mark.parametrize(
    "url",
    [f"https://example.com/api?key={TOKEN}&page=2", f"https://user:{TOKEN}@example.com/repo.git"],
    ids=["query-value", "userinfo-password"],
)
@pytest.mark.parametrize("before_cut", [5, 15, 30])
def test_a_credential_in_a_url_across_the_cut_prints_none_of_itself(
    url: str, before_cut: int
) -> None:
    pad = CUT - 1 - url.index(TOKEN) - before_cut
    response = "x" * pad + " " + url + " end"
    assert response[:CUT].endswith(TOKEN[:before_cut])
    assert _printed(response) == "x" * pad + " " + url[: url.index(TOKEN)] + TAG


@pytest.mark.parametrize("block", ["RSA", "OPENSSH", "EC"])
def test_a_key_block_behind_a_url_value_prints_none_of_its_body(
    block: str, seeded_rng: random.Random
) -> None:
    lead = f"https://e.co/?sig=-----BEGIN {block} PRIVATE KEY-----\n"
    filler, body = "x" * (180 - len(lead)), _draw(seeded_rng, 64, B64)
    response = filler + lead + body + f"\n-----END {block} PRIVATE KEY-----"
    assert _printed(response) == filler + f"https://e.co/?sig={TAG} {block} PRIVATE KEY----- {TAG}"


@pytest.mark.parametrize("part", [0.1, 0.5, 0.9])
@pytest.mark.parametrize("shape", range(len(SHAPES)))
def test_every_credential_shape_across_the_cut_prints_what_both_readings_print(
    shape: int, part: float, seeded_rng: random.Random
) -> None:
    secrets: list[str] = []
    credential = _fill(SHAPES[shape], seeded_rng, secrets)
    before_cut = max(1, min(int(len(credential) * part), CUT - 1))
    _holds("x" * (CUT - before_cut - 1) + " " + credential + " end", secrets)


@pytest.mark.parametrize("at", [199, 200, 201])
@pytest.mark.parametrize(("key", "gate"), KEYS, ids=[key for key, _ in KEYS])
def test_a_known_key_on_its_own_line_behind_other_tokens_stays_past_the_cut(
    key: str, gate: str, at: int, seeded_rng: random.Random
) -> None:
    value, nth = _value(gate, seeded_rng), KEYS.index((key, gate))
    field = LEADS[nth % len(LEADS)] + key + SEPARATORS[nth % len(SEPARATORS)]
    head = "note " + TOKEN + (" and " + OTHER_TOKEN if nth % 2 else "") + " "
    response = _behind(head, field, at) + value + "\nend"
    assert response.index(value) == at
    before, line = _as_before(response), _printed(response)
    # At 199 the cut line holds the value's first character: it stays, or a tag replaces it.
    assert line == before if at >= CUT else line in (before, before[:-1] + TAG)
    assert value[:5] not in line


@pytest.mark.parametrize("before_cut", [3, 12, 25])
@pytest.mark.parametrize("value_start", ["a/", "Hx7q%", "`: "])
@pytest.mark.parametrize(("key", "gate"), KEYS[::6], ids=[key for key, _ in KEYS[::6]])
def test_a_token_inside_the_value_of_a_key_on_its_own_line_ends_the_line(
    key: str, gate: str, value_start: str, before_cut: int
) -> None:
    field = key + ": " + value_start
    response = "x" * (CUT - before_cut - len(field) - 1) + "\n" + field + TOKEN + " end"
    before = _as_before(response)
    assert before.endswith(field + TOKEN[:before_cut])
    assert _printed(response) == before[: len(before) - before_cut] + TAG


def test_no_text_from_past_the_cut_moves_in_behind_a_token() -> None:
    head, past = "note " + TOKEN + " ", "NEXT-PART-OF-THE-ANSWER and more"
    line = _printed(head + "x" * (CUT - len(head)) + past)
    assert line == "note " + TAG + " " + "x" * (CUT - len(head))
    assert past[:4] not in line and TOKEN[:4] not in line


@pytest.mark.parametrize(
    ("response", "printed"),
    [
        ("x" * 20 + " " + TOKEN + " " + "y" * 300, "x" * 20 + " " + TAG + " " + "y" * 138),
        ("x" * 159 + " " + TOKEN + " end", "x" * 159 + " " + TAG),
        ("x" * 199 + " " + TOKEN + " end", "x" * 199 + " "),
        ("x" * 230 + " " + TOKEN + " end", "x" * 200),
    ],
    ids=["before-the-cut", "ends-at-the-cut", "starts-at-the-cut", "after-the-cut"],
)
def test_a_token_the_cut_does_not_split_prints_the_line_it_always_did(
    response: str, printed: str
) -> None:
    assert _printed(response) == _as_before(response) == printed


def test_generated_responses_print_a_start_of_the_line_they_always_did(
    seeded_rng: random.Random,
) -> None:
    rng, shorter = seeded_rng, 0
    for _ in range(400):
        parts, secrets = ["x" * int(rng.random() * 150) + " "], []
        for _ in range(1 + int(rng.random() * 4)):
            credential = _fill(SHAPES[int(rng.random() * len(SHAPES))], rng, secrets)
            join = [" ", "\n", " (", ' "', "="][int(rng.random() * 5)]
            parts += ["some plain words here", join, credential, " ", "x" * int(rng.random() * 90)]
        shorter += _holds("".join(parts) + " end", secrets)
    assert shorter


_PLAIN = {
    "empty": "",
    "two-lines": "The answer is 4.\nDone.",
    "newline-at-199": "x" * 199 + "\n" + "y" * 50,
    "tab-alone": "\t",
    "cjk": "这是一个很长的回答。" * 40 + "\n第二行",
    "emoji-at-the-cut": "x" * 198 + "👨\u200d👩\u200d👧 tail",
    "combining-marks": "e\u0301 a\u0308 n\u0303 o\u0302\u0323 " * 40,
    "non-breaking-space": "a\u00a0b\u202fc " * 60,
    "long-alnum-no-spaces": "aB3dE5gH7" * 600,
    "markdown-fences": "Here:\n\n```python\ndef f(x):\n    return x + 1\n```\n\n~~~\nraw\n" * 6,
    "carriage-returns": "first\r\nsecond\rthird " * 20,
    "colour-codes": "\x1b[31mred\x1b[0m plain " * 20,
}
_WORDS = (
    "the answer is 4 . , : ; ! ? ( ) - _ / = + * # > ` ``` ~~~ | [ ] { } \" ' \\ "
    "file.py 2026-12-24 12:30 50% a&b $x @you résumé 你好 回答 かな 한글 🙂 👍🏽 e\u0301"
).split(" ") + [" ", " ", "  ", "\n", "\n", "\n\n", "\t", "\u00a0", "\u2028", "\u200d"]


@pytest.mark.parametrize("response", list(_PLAIN.values()), ids=list(_PLAIN))
def test_a_plain_response_prints_the_line_it_always_did(response: str) -> None:
    assert _printed(response) == _as_before(response) == response[:CUT].replace("\n", " ")


def test_generated_plain_responses_print_the_line_they_always_did(
    seeded_rng: random.Random,
) -> None:
    """Text made of ordinary words, marks, newlines and tabs: no credential can form."""
    for _ in range(300):
        response = "".join(
            _WORDS[int(seeded_rng.random() * len(_WORDS))]
            + (" " if seeded_rng.random() < 0.6 else "")
            for _ in range(int(seeded_rng.random() * 160))
        )
        line = _printed(response)
        assert line == _as_before(response) == response[:CUT].replace("\n", " "), ascii(response)


def test_the_saved_report_holds_the_redacted_line(tmp_path: Path) -> None:
    report = _report("x" * 180 + " " + TOKEN + "\rtail")
    md_path, _ = write_eval_artifacts(tmp_path, "20261224_000000", report, {})
    saved = md_path.read_bytes()
    assert (PREFIX + "x" * 180 + " " + TAG).encode() in saved
    assert TOKEN[:3].encode() not in saved and b"tail" not in saved
