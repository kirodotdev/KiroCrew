"""A prompt row's description: front matter first, then the first ``#`` line outside code.

A ``#`` line inside a closed front-matter block (a YAML comment, the closing
fence's own trailing text included) or inside a fenced or indented code block
(a shell or Python comment) is not a heading, so it must not become the
description ``GET /api/prompts`` lists for the prompt. A block that never closes
is not front matter, so its lines read as text. Inside a list item, indentation
counts from the item's text, so a heading there is still a heading; a ``#`` line in
raw HTML still describes, as before, and so does ``#hashtag`` text, while a
``# comment`` line four columns into a paragraph does not.
"""

from __future__ import annotations

import asyncio
import json

import pytest
from prompts_helpers import _isolate_home  # noqa: F401
from prompts_helpers import _no_turn_tail  # noqa: F401
from prompts_helpers import mock_sel_fixture  # noqa: F401
from prompts_helpers import _list_request, _user_prompt

from kiro_crew.dashboard.handlers import api_prompts, prompts
from kiro_crew.dashboard.handlers.prompts import _description_from_text

FENCE = "`" * 3
LONG_FENCE = "`" * 4

CASES = {
    # A plain prompt with no heading: a code comment must not describe it.
    "fast-tests": (
        "Run the fast test suite and summarise the failures.\n\n"
        f"{FENCE}bash\n# fast suite only\npytest -q -m 'not slow'\n{FENCE}\n",
        "",
    ),
    # A tilde fence before the first real heading.
    "deploy": (
        "~~~python\n# setup the client\nimport boto3\n~~~\n\n## Deploy steps\n",
        "Deploy steps",
    ),
    # A YAML comment in the front matter, no description field.
    "review": (
        "---\n# owner: platform team\nname: review\n---\n# Review the open PR\n",
        "Review the open PR",
    ),
    # A comment in an indented code block.
    "summarise": ("Summarise the log below.\n\n    # not a heading\n    tail -n 50 app.log\n", ""),
}


@pytest.mark.usefixtures("mock_sel")
def test_listing_description_ignores_comment_lines(tmp_path):
    for name, (content, _want) in CASES.items():
        _user_prompt(tmp_path, name, content)

    rows = json.loads(asyncio.run(api_prompts(_list_request())).body)
    got = {r["name"]: r["description"] for r in rows if r["source"] == "global"}

    assert got == {name: want for name, (_c, want) in CASES.items()}


@pytest.mark.usefixtures("mock_sel")
def test_real_headings_and_front_matter_still_describe(tmp_path):
    _user_prompt(tmp_path, "a", "---\ndescription: From front matter\n---\n# Heading\n")
    _user_prompt(tmp_path, "b", "Intro line.\n\n# First heading\n\n# Second\n")
    _user_prompt(tmp_path, "c", "---\r\nname: c\r\n---\r\n## CRLF heading\r\n")
    _user_prompt(tmp_path, "d", "---\nname: d\n--- # end of front matter\n# Real heading\n")

    rows = json.loads(asyncio.run(api_prompts(_list_request())).body)
    got = {r["name"]: r["description"] for r in rows if r["source"] == "global"}

    assert got == {
        "a": "From front matter",
        "b": "First heading",
        "c": "CRLF heading",
        "d": "Real heading",
    }


@pytest.mark.parametrize(
    ("text", "want"),
    [
        pytest.param(
            "---\nname: x\n--- # end of front matter\n# Real\n",
            "Real",
            id="closer-trailing-comment",
        ),
        pytest.param(
            "---\n# only a comment\n---\nNo heading here.\n", "", id="comment-only-front-matter"
        ),
        pytest.param("---\nname: x\n---", "", id="front-matter-only"),
        pytest.param("---\n# c\n", "c", id="front-matter-never-closed"),
        pytest.param(
            f"{LONG_FENCE}\n{FENCE}\n# inner\n{FENCE}\n{LONG_FENCE}\n# After\n",
            "After",
            id="longer-outer-fence",
        ),
        pytest.param(
            f"{FENCE}\n{FENCE}bash\n# still code\n{FENCE}\n# Real\n",
            "Real",
            id="info-string-does-not-close",
        ),
        pytest.param(f"{FENCE}\n# code\n{FENCE} \t\n# Real\n", "Real", id="closer-trailing-blanks"),
        pytest.param(
            f"~~~\n# code\n{FENCE}\n# still code\n~~~\n# Real\n",
            "Real",
            id="tilde-fence-ignores-backticks",
        ),
        pytest.param(f"{FENCE}\n# in code\n", "", id="unclosed-fence"),
        pytest.param(f"{FENCE}sh\n# a\n{FENCE}\n    # b\n\t# c\n", "", id="only-code"),
        pytest.param("\t# tab-indented code\n# Real\n", "Real", id="tab-indented-code"),
        pytest.param("   # Three spaces\n", "Three spaces", id="three-space-heading"),
        pytest.param(f"{FENCE}a`b\n# Heading\n", "Heading", id="backtick-in-info-is-not-a-fence"),
        pytest.param("#hashtag\n# Real\n", "hashtag", id="hashtag-kept"),
        pytest.param("#\n# Real\n", "", id="empty-heading-stops"),
        pytest.param("# Review the PR ##\n", "Review the PR ##", id="closing-sequence-kept"),
        pytest.param("Plain text.\n\n# First\n", "First", id="no-front-matter"),
        pytest.param("---\r\nname: x\r\n--- # c\r\n# Real\r\n", "Real", id="crlf-closer-comment"),
        pytest.param(f"{FENCE}\r\n# code\r\n{FENCE}\r\n# Real\r\n", "Real", id="crlf-fence"),
        # A lone \r ends a line too, so a fence closes on it and a heading follows.
        pytest.param("~~~\r~~~\r# Real\r", "Real", id="lone-cr-fence"),
        pytest.param("---\nname: x\n---\r# Real\r", "Real", id="lone-cr-after-closer"),
        pytest.param("Intro\f# Form feed\n", "Form feed", id="form-feed-break"),
        # Inside a list item, indentation counts from the item's text (CommonMark 5.2).
        pytest.param("- step\n\n    # In an item\n", "In an item", id="heading-in-list-item"),
        pytest.param("1. step\n    # In an item\n", "In an item", id="heading-in-ordered-item"),
        pytest.param(
            "- a\n  - b\n\n      # In an item\n", "In an item", id="heading-in-nested-item"
        ),
        pytest.param("- a\nlazy\n    # In an item\n", "In an item", id="heading-after-lazy-line"),
        pytest.param(f"- a\n  {FENCE}\n  code\n\n# Real\n", "Real", id="item-ends-its-fence"),
        pytest.param(
            f"1. Run:\n    {FENCE}sh\n    # c\n    {FENCE}\n# Real\n", "Real", id="fence-in-item"
        ),
        pytest.param("- step\n\n      # c\n# Real\n", "Real", id="indented-code-in-item"),
        pytest.param(f"- a\n  - b\n    - c\n{FENCE}\n# c\n{FENCE}\n# R\n", "R", id="list-3-deep"),
        pytest.param("- a\n\nb\n    # c\n# Real\n", "Real", id="blank-line-ends-item"),
        # A paragraph's deeper ``# `` line is no heading; a ``#`` line in raw HTML reads as before.
        pytest.param(
            "Run this:\n    # setup the client\n# Real\n", "Real", id="paragraph-continuation"
        ),
        pytest.param('<img src="logo.png">\n# Deploy helper\n', "Deploy helper", id="html-line"),
        # Only spaces and tabs indent, so a line of other white space is text.
        pytest.param(
            "<!-- -->\n\xa0\n    # deep\n# Real\n", "Real", id="nbsp-line-opens-paragraph"
        ),
        pytest.param(f"{FENCE}\n{FENCE}\n\xa0# u\n", "u", id="nbsp-before-hash"),
    ],
)
def test_description_is_the_first_heading_or_hashtag_outside_code(text, want):
    assert _description_from_text(text) == want


def test_past_the_parsed_head_every_hash_line_counts(monkeypatch):
    """Only the head of a long body is parsed, so the cost stays bounded."""
    monkeypatch.setattr(prompts, "_STRUCTURE_CHARS", 40)
    code = f"{FENCE}\n# in the head\n" + "x\n" * 20
    assert _description_from_text(code + "# past the head\n") == "past the head"
    assert _description_from_text(code[:30] + f"{FENCE}\n") == ""
    # A line the cut runs through is past the head too.
    crossing = f"{FENCE}\n{FENCE}\n" + "x" * 21 + "\n> - item\n"  # 39 characters
    assert _description_from_text(crossing + "\xa0# u\n") == "u"
    # Only whole lines are parsed: "==" cut short of its "x" would underline the line above.
    monkeypatch.setattr(prompts, "_STRUCTURE_CHARS", 19)
    assert _description_from_text("Run:\n    # setup\n==x\n# Real\n") == "Real"


def test_the_parser_is_shared_with_its_rule_caches_filled():
    """A rule cache markdown-it fills on first use reads as empty to another thread, which spins."""
    prompts._code_parser.cache_clear()
    parser = prompts._code_parser()
    assert parser.core.ruler.__cache__ and parser.block.ruler.__cache__
