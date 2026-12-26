"""A Teams approval card shows its title and purpose as plain, bounded text.

The model-authored title and purpose went into markdown ``TextBlock``\\ s with
hidden characters kept and no bound, so a bidi override reordered the title,
``[a](b)`` rendered as a link and a 9000-character purpose pushed the buttons
out of view.
"""

from __future__ import annotations

import pytest
from test_teams_renderer import _FakeClient

from kiro_crew.teams import cards
from kiro_crew.teams.approvals import TeamsApprovalDecider
from kiro_crew.teams.cards import approval_card, resolved_card
from kiro_crew.teams.renderer import TeamsRenderer
from kiro_crew.teams.transport import TEAMS_CAPABILITIES
from kiro_crew.testing.synthetic_credentials import github_classic


def _body(**kw):
    args = {"title": "fs_read", "purpose": "read a file", "request_id": "7", "nonce": "n1"}
    return approval_card(**{**args, **kw})["content"]["body"]


def _run(block):
    assert block["type"] == "RichTextBlock", block
    (run,) = block["inlines"]
    return run


def _text(block):
    """What a block shows, whichever block type carries it."""
    if block["type"] == "RichTextBlock":
        return "".join(run["text"] for run in block["inlines"])
    return block["text"]


def test_title_is_a_plain_run_with_hidden_characters_dropped():
    run = _run(_body(title="rm\u202e x\u200b")[0])
    assert run["text"] == "Run `rm x`?"
    assert run["weight"] == "bolder"


def test_purpose_is_a_plain_run_and_capped_with_a_mark():
    run = _run(_body(purpose="p" * 9000)[1])
    assert len(run["text"]) == cards.PURPOSE_MAX_CHARS
    assert run["text"].endswith("…")


def test_markdown_in_title_and_purpose_is_not_rendered():
    body = _body(title="[a](https://e.example)", purpose="**bold** [x](https://e.example)")
    assert _run(body[0])["text"] == "Run `[a](https://e.example)`?"
    assert _run(body[1])["text"] == "**bold** [x](https://e.example)"


def test_resolved_card_title_is_a_plain_run_too():
    (block,) = resolved_card(title="[a](https://e.example)\u202e", outcome="approved")["content"][
        "body"
    ]
    assert _run(block)["text"] == "`[a](https://e.example)` — approved"


# Legit uses: unchanged.


def test_plain_title_and_purpose_show_the_same_words():
    body = _body()
    assert _text(body[0]) == "Run `fs_read`?"
    assert _text(body[1]) == "read a file"


def test_rtl_text_and_joiners_are_kept():
    purpose = "קרא קובץ \u200f and 👩\u200d💻 مرحبا\u200c"
    assert _text(_body(purpose=purpose)[1]) == purpose


def test_three_buttons_and_auto_approve_note_unchanged():
    card = approval_card(title="t", purpose="", request_id="7", nonce="n1")["content"]
    assert [a["title"] for a in card["actions"]] == ["Approve", "Approve + auto-approve", "Deny"]
    assert card["body"][-1]["text"].startswith("Auto-approve:")


def test_tool_input_and_identity_lines_unchanged():
    body = _body(identity="MCP tool: `srv` / `t`", tool_input="ls -la")
    assert body[1] == {"type": "TextBlock", "text": "MCP tool: `srv` / `t`", "wrap": True}
    assert body[3] == {
        "type": "RichTextBlock",
        "inlines": [{"type": "TextRun", "text": "ls -la", "fontType": "Monospace"}],
    }


def test_resolved_card_plain_title_shows_the_same_words():
    (block,) = resolved_card(title="fs_read", outcome="denied")["content"]["body"]
    assert _text(block) == "`fs_read` — denied"


@pytest.mark.asyncio
async def test_a_credential_split_by_a_dropped_character_is_redacted_on_the_card():
    secret = github_classic()
    client = _FakeClient()
    decider = TeamsApprovalDecider(session_key="teams:s1")
    renderer = TeamsRenderer(
        client, "conv-1", "https://smba.trafficmanager.net/", TEAMS_CAPABILITIES, decider=decider
    )
    try:
        await renderer.on_prompt_choice(
            [{"label": "yes"}],
            "rq",
            tool_title="email_send",
            tool_purpose=f"send {secret[:12]}\r{secret[12:]}",
        )
    finally:
        decider.discard_reservations()
    (card,) = client.cards
    assert secret not in str(card)


@pytest.mark.asyncio
async def test_purpose_is_redacted_before_the_display_cut():
    secret = github_classic()
    client = _FakeClient()
    decider = TeamsApprovalDecider(session_key="teams:s1")
    renderer = TeamsRenderer(
        client, "conv-1", "https://smba.trafficmanager.net/", TEAMS_CAPABILITIES, decider=decider
    )
    prefix = "read " * (cards.PURPOSE_MAX_CHARS // 5 - 4)
    try:
        await renderer.on_prompt_choice(
            [{"label": "yes"}],
            "rq",
            tool_title="\x1b[31mread\x1b[0m",
            tool_purpose=prefix + secret[:10] + "\r" + secret[10:],
        )
    finally:
        decider.discard_reservations()
    title, purpose, *_ = client.cards[0]["content"]["body"]
    assert secret[:10] not in _text(purpose)
    assert _text(purpose).startswith(prefix)
    assert _text(title) == "Run `read`?"


@pytest.mark.asyncio
async def test_settled_option_is_cleaned_before_display_redaction():
    secret = github_classic()
    client = _FakeClient()
    renderer = TeamsRenderer(
        client, "conv-1", "https://smba.trafficmanager.net/", TEAMS_CAPABILITIES
    )
    renderer._option_card_id = "card-1"
    await renderer.settle_options("label: " + secret[:10] + "\r" + secret[10:])
    text = _text(client.cards[0]["content"]["body"][0])
    assert "label: " in text and secret[:10] not in text
