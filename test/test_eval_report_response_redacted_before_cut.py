"""``kirocrew eval``: a failed turn's ``Response:`` line is redacted before it is cut.

``format_results`` prints the first 200 characters of a failed turn's response. The
whole response is redacted first and cut second, as the assertion label one screen
above it is, so a credential that lies across character 200 prints none of itself.
The line goes to the terminal and into ``eval_results/eval_<ts>.md``.

A response that holds no credential, no terminal control and no carriage return
prints exactly the line it printed when the cut came first: ``_as_before`` below is
that older order, kept here as the reference the plain cases are compared against.
"""

from __future__ import annotations

import random
from pathlib import Path

import pytest

from kiro_crew.cli_commands_eval import write_eval_artifacts
from kiro_crew.eval.runner import ScenarioResult, SessionResult, TurnResult, format_results
from kiro_crew.eval.scenario import Assertion, AssertionType
from kiro_crew.security import redact_credentials, redact_exfiltration_urls
from kiro_crew.testing.synthetic_credentials import github_classic

CUT = 200
PREFIX = "     Response: "
TAG = "[REDACTED: credential]"
TOKEN = github_classic(seed=62)


def _report(response: str) -> str:
    """The report of one scenario whose only turn failed with *response*."""
    turn = TurnResult(
        user_message="q",
        agent_response=response,
        assertion_results=[(Assertion(type=AssertionType.CONTAINS, value="never"), False)],
    )
    return format_results(
        [ScenarioResult(name="s", sessions=[SessionResult(name="s1", turns=[turn])])]
    )


def _response_line(report: str) -> str:
    """What the report prints after ``Response:``. Split on the newline alone: the
    line may hold a character ``str.splitlines`` would also break at."""
    found = [line for line in report.split("\n") if line.startswith(PREFIX)]
    assert len(found) == 1, found
    return found[0][len(PREFIX) :]


def _printed(response: str) -> str:
    return _response_line(_report(response))


def _as_before(response: str) -> str:
    """The line as it was printed when the cut came before the redaction."""
    snippet = response[:CUT].replace("\n", " ")
    snippet, _ = redact_exfiltration_urls(snippet)
    snippet, _ = redact_credentials(snippet)
    return snippet


def _around(pad: int) -> str:
    """A response whose token starts at index ``pad + 1``."""
    return "x" * pad + " " + TOKEN + " end"


# ── A credential across the cut ──


@pytest.mark.parametrize("pad", [160, 170, 180, 190, 195, 198])
def test_a_token_across_the_cut_prints_none_of_itself(pad: int) -> None:
    line = _printed(_around(pad))
    assert line == ("x" * pad + " " + TAG + " end")[:CUT]
    assert TOKEN[:3] not in line


def test_a_cut_inside_the_redaction_tag_prints_the_tag_cut_short() -> None:
    assert _printed(_around(185)) == "x" * 185 + " [REDACTED: cre"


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
    line = _printed(response)
    assert line == ("x" * pad + " " + url.replace(TOKEN, TAG) + " end")[:CUT]
    assert TOKEN[:5] not in line


# ── A credential that does not cross the cut ──


def test_a_token_wholly_before_the_cut_is_redacted_and_the_cut_counts_what_is_printed() -> None:
    response = "x" * 20 + " " + TOKEN + " " + "y" * 300
    assert _printed(response) == ("x" * 20 + " " + TAG + " " + "y" * 300)[:CUT]


def test_a_token_that_ends_at_the_cut_is_redacted_and_the_text_after_it_shows() -> None:
    response = _around(CUT - 1 - len(TOKEN))
    assert response[:CUT].endswith(TOKEN)
    assert _printed(response) == "x" * 159 + " " + TAG + " end"


@pytest.mark.parametrize("pad", [199, 230])
def test_a_token_wholly_after_the_cut_leaves_the_line_as_it_was(pad: int) -> None:
    response = _around(pad)
    assert _printed(response) == _as_before(response) == response[:CUT]


# ── Terminal controls and a carriage return are taken out, as on the label line ──


@pytest.mark.parametrize(
    ("response", "printed"),
    [
        ("first\rsecond", "firstsecond"),
        ("first\r\nsecond", "first second"),
        ("\x1b[31mred\x1b[0m plain", "red plain"),
        ("\x1b]0;title\x07after", "after"),
        ("a\x07b\x00c", "abc"),
        ("a\x0bb\x0cc", "abc"),
        ("a\x7fb\x85c\x9bd", "abcd"),
        ("a\udc9bb", "ab"),
    ],
    ids=["cr", "crlf", "csi", "osc", "bel-nul", "vt-ff", "del-c1", "lone-surrogate"],
)
def test_a_terminal_control_or_carriage_return_is_not_printed(response: str, printed: str) -> None:
    assert _printed(response) == printed


@pytest.mark.parametrize("split", ["\r", "\x00"], ids=["cr", "nul"])
def test_a_token_split_by_a_dropped_character_is_redacted_as_rendered(split: str) -> None:
    response = "x " + TOKEN[:20] + split + TOKEN[20:] + " y"
    assert _printed(response) == f"x {TAG} y"


# ── A plain response prints the line it always did ──

_PLAIN = {
    "empty": "",
    "short": "The answer is 4.",
    "two-lines": "The answer is 4.\nDone.",
    "blank-lines": "para one\n\npara two\n\n\npara three",
    "only-newlines": "\n" * 300,
    "newline-at-199": "x" * 199 + "\n" + "y" * 50,
    "tab-alone": "\t",
    "tabs": "col1\tcol2\tcol3 " * 30,
    "cjk": "这是一个很长的回答。" * 40 + "\n第二行",
    "emoji": "ok 🙂👍🏽 👨\u200d👩\u200d👧 🇯🇵 done\n" * 20,
    "emoji-at-the-cut": "x" * 198 + "👨\u200d👩\u200d👧 tail",
    "combining-marks": "e\u0301 a\u0308 n\u0303 o\u0302\u0323 " * 40,
    "non-breaking-space": "a\u00a0b\u202fc " * 60,
    "line-separators": "line\u2028sep\u2029para " * 30,
    "zero-width": "a\u200bb\u200dc\ufeffd " * 40,
    "long-no-spaces": "a" * 5000,
    "long-alnum-no-spaces": "aB3dE5gH7" * 600,
    "markdown-fences": "Here:\n\n```python\ndef f(x):\n    return x + 1\n```\n\n~~~\nraw\n~~~\n"
    * 6,
    "fence-at-the-cut": "x" * 197 + "```\ncode\n```",
    "json": '{"a": 1, "b": [true, null, "s"], "c": {"d": "e"}}\n' * 10,
    "url-without-a-credential": "see https://example.com/docs?page=2#top for more\n" * 8,
    "literal-escapes": 'it\'s "quoted" \\n and \\x0a stay as typed\n' * 8,
    "exactly-200": "y" * CUT,
    "one-past-the-cut": "y" * (CUT + 1),
    "past-the-terminal-line-cap": ("w" * 60 + "\n") * 40,
}


@pytest.mark.parametrize("response", list(_PLAIN.values()), ids=list(_PLAIN))
def test_a_plain_response_prints_the_line_it_always_did(response: str) -> None:
    line = _printed(response)
    assert line == _as_before(response)
    assert line == response[:CUT].replace("\n", " ")


_WORDS = (
    "the answer is 4 . , : ; ! ? ( ) - _ / = + * # > ` ``` ~~~ | [ ] { } \" ' \\ "
    "file.py 2026-12-24 12:30 50% a&b $x @you résumé 你好 回答 かな 한글 🙂 👍🏽 e\u0301"
).split(" ") + [" ", " ", "  ", "\n", "\n", "\n\n", "\t", "\u00a0", "\u2028", "\u200d"]


def test_generated_plain_responses_print_the_line_they_always_did(
    seeded_rng: random.Random,
) -> None:
    """Text made of ordinary words, marks, newlines and tabs: no credential can form."""
    for _ in range(300):
        count = int(seeded_rng.random() * 160)
        response = "".join(
            _WORDS[int(seeded_rng.random() * len(_WORDS))]
            + (" " if seeded_rng.random() < 0.6 else "")
            for _ in range(count)
        )
        line = _printed(response)
        assert line == _as_before(response), ascii(response)
        assert line == response[:CUT].replace("\n", " "), ascii(response)


# ── The saved report carries the same line ──


def test_the_saved_report_holds_the_redacted_line(tmp_path: Path) -> None:
    report = _report(_around(180))
    md_path, _ = write_eval_artifacts(tmp_path, "20261224_000000", report, {})
    saved = md_path.read_text(encoding="utf-8")
    assert _response_line(saved) == _response_line(report) == "x" * 180 + " [REDACTED: credenti"
    assert TOKEN[:3] not in saved
