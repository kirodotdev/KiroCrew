"""``_strip_yaml_frontmatter``: what an ``@`` mention of a prompt file sends to the model."""

from __future__ import annotations

import pytest

from kiro_crew.dashboard.chat_turn.prompt_assembly_frontmatter import _strip_yaml_frontmatter


@pytest.mark.parametrize(
    ("content", "body"),
    [
        ("---\ntitle: Release notes\n---\n\nWrite the notes.\n", "Write the notes.\n"),
        ("---\ntitle: Release notes\n...\nWrite the notes.", "Write the notes."),
        ("\ufeff---\r\ntitle: Release notes\r\n---\r\n\r\nWrite the notes.", "Write the notes."),
        ("---\ntitle: Release notes\n---junk\nWrite the notes.", "Write the notes."),
        ("---\ntitle: Release notes\n---\n", ""),
    ],
    ids=["dash-closer", "dot-closer", "bom-and-crlf", "closer-with-text", "no-body"],
)
def test_a_closed_frontmatter_block_is_stripped_down_to_the_body(content, body):
    assert _strip_yaml_frontmatter(content) == body


@pytest.mark.parametrize(
    "content",
    [
        "Write the notes.\n---\nnot frontmatter\n",
        "---\ntitle: Release notes\nWrite the notes, with no closer.\n",
        "",
    ],
    ids=["no-opener", "no-closer-keeps-everything", "empty"],
)
def test_content_without_a_closed_block_is_returned_unchanged(content):
    assert _strip_yaml_frontmatter(content) == content
