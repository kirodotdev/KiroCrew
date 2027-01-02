"""The words a change card says in Slack and Discord after the owner acts on it:
its status line once a press has run, the private reply a refused press gets, and
Slack's confirm dialog on a card with a mention in it.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from kiro_crew.dashboard import change_card_channel
from kiro_crew.dashboard import change_card_channel_press as channel_press
from kiro_crew.dashboard.change_card_channel import CardLinks
from kiro_crew.messaging.cards import Platform, gateway_link, render
from kiro_crew.messaging.cards.limits import SLACK_LIMITS

CHAT = gateway_link("http://127.0.0.1:7777/chat?slot=s1", "Open in dashboard")
_UNDO = [{"method": "PATCH", "path": "/api/config/kirocrew", "body": {}}]


def _card(**extra: Any) -> dict[str, Any]:
    return {
        "id": "cc_texts1234567",
        "slot_key": "s1",
        "kind": "setting.change",
        "status": "pending",
        "title": "Change Response Verbosity",
        "changes": [{"label": "Response Verbosity", "before": "concise", "after": "full"}],
        "plan": {"apply": _UNDO, "undo": _UNDO},
        **extra,
    }


def _shown(card: dict[str, Any], platform: Platform) -> str:
    drawn = render(
        change_card_channel.card_spec(card, CardLinks(chat=CHAT), channel=platform.value), platform
    )
    if platform is Platform.SLACK:
        return json.dumps(drawn.blocks, ensure_ascii=False)
    return drawn.content


def _read(card: dict[str, Any], platform: Platform) -> str:
    """The card as its reader sees it: Discord's backslash escapes dropped."""
    shown = _shown(card, platform)
    return _discord_shows(shown) if platform is Platform.DISCORD else shown


@pytest.mark.parametrize("platform", [Platform.SLACK, Platform.DISCORD])
@pytest.mark.parametrize(
    "state,line",
    [
        ({"status": "undone"}, "Restored."),
        ({"status": "applying", "step_running": True}, "Running now."),
        ({"status": "failed"}, "Not applied."),
        ({"status": "partial"}, "Partly done. Finish or undo it in the dashboard."),
        ({"status": "cancelled"}, "Declined."),
    ],
)
def test_a_redrawn_card_says_what_the_press_did_in_the_dashboards_words(
    state: dict[str, Any], line: str, platform: Platform
) -> None:
    assert line in _shown(_card(**state), platform)


@pytest.mark.parametrize(
    "status,code,message,reply",
    [
        (404, "", "", channel_press.GONE_TEXT),
        (409, "card_expired", "", channel_press.GONE_TEXT),
        (409, "card_cancelled", "", channel_press.GONE_TEXT),
        (500, "", "", channel_press.FAILED_TEXT),
        (400, "bad_step", "The step was refused.", "The step was refused."),
    ],
)
def test_a_refused_press_gets_a_reply_that_says_why(
    status: int, code: str, message: str, reply: str
) -> None:
    assert channel_press._refusal_text(status, code, message) == reply


def test_the_gone_and_failed_replies_read_as_plain_sentences() -> None:
    assert channel_press.GONE_TEXT == "This proposal is no longer open."
    assert channel_press.FAILED_TEXT == (
        "The change did not go through. The card says what happened."
    )


def test_a_long_widening_card_with_a_mention_keeps_its_buttons_in_slack() -> None:
    # Slack's renderer defuses every "@" and "<!" with a zero-width space, so the
    # confirm text must fit the cap as sent, not as built.
    card = _card(
        title="Import the github server",
        risk="widen",
        changes=[
            {"label": f"Server {i}", "after": "runs npx -y @modelcontextprotocol/server-github"}
            for i in range(12)
        ],
    )
    blocks = render(
        change_card_channel.card_spec(card, CardLinks(), channel="slack"), Platform.SLACK
    ).blocks
    buttons = [e for b in blocks if b["type"] == "actions" for e in b["elements"]]
    assert [b["action_id"] for b in buttons] == [
        "kc_card_apply_r0_cc_texts1234567",
        "kc_card_decline_r0_cc_texts1234567",
    ]
    text = buttons[0]["confirm"]["text"]["text"]
    assert "@\u200bmodelcontextprotocol" in text
    assert len(text) <= SLACK_LIMITS.confirm_text
    assert text.endswith("\u2026\nThis lets bots do more without asking you.")


def test_a_widening_card_dense_with_mentions_still_names_itself_in_slacks_confirm() -> None:
    # Every "@" renders one character longer; the cut is the longest that fits as
    # sent, so a card full of mentions keeps its title and uses the room it has.
    card = _card(
        title="Import",
        risk="widen",
        changes=[{"label": f"Row {i}", "after": "@a" * 100} for i in range(5)],
    )
    blocks = render(
        change_card_channel.card_spec(card, CardLinks(), channel="slack"), Platform.SLACK
    ).blocks
    confirm = next(
        e for b in blocks if b["type"] == "actions" for e in b["elements"] if "confirm" in e
    )
    text = confirm["confirm"]["text"]["text"]
    assert text.startswith("Import\nRow 0: @\u200ba")
    assert SLACK_LIMITS.confirm_text - 2 <= len(text) <= SLACK_LIMITS.confirm_text
    assert text.endswith("\u2026\nThis lets bots do more without asking you.")


@pytest.mark.parametrize("platform", [Platform.SLACK, Platform.DISCORD], ids=lambda p: p.value)
def test_rows_left_to_the_dashboard_are_said_with_no_dashboard_link(platform) -> None:
    card = _card(
        kind="template.mcp_server",
        changes=[
            {"label": "Each tool", "after": "asks first"},
            {"label": "Launch", "after": "npx -y some-server", "detail": True},
        ],
    )
    drawn = render(
        change_card_channel.card_spec(card, CardLinks(), channel=platform.value), platform
    )
    shown = (
        json.dumps(drawn.blocks, ensure_ascii=False)
        if platform is Platform.SLACK
        else drawn.content
    )
    assert "npx -y some-server" not in shown
    assert "The dashboard shows more details." in shown


_GLOB = "npm run build -- --files **/dist/** --tag _beta_ `x` ~y~"


def _discord_shows(content: str) -> str:
    """Discord's content as a reader sees it: its backslash escapes dropped."""
    from kiro_crew.messaging.cards.render import _discord_unescape

    return _discord_unescape(content)


def test_a_rows_command_is_shown_as_written_in_slack() -> None:
    card = _card(kind="hook.create", changes=[{"label": "Command", "after": _GLOB}])
    blocks = render(
        change_card_channel.card_spec(card, CardLinks(), channel="slack"), Platform.SLACK
    ).blocks
    [row] = [b["text"] for b in blocks if b["type"] == "section" and "Command" in b["text"]["text"]]
    assert row == {"type": "plain_text", "text": f"Command: {_GLOB}", "emoji": False}


def test_a_rows_command_is_shown_as_written_in_discord() -> None:
    card = _card(kind="hook.create", changes=[{"label": "Command", "after": _GLOB}])
    content = render(
        change_card_channel.card_spec(card, CardLinks(), channel="discord"), Platform.DISCORD
    ).content
    assert r"\*\*/dist/\*\*" in content
    assert f"Command: {_GLOB}" in _discord_shows(content)


@pytest.mark.parametrize("platform", [Platform.SLACK, Platform.DISCORD], ids=lambda p: p.value)
def test_a_reason_and_a_title_with_markup_characters_are_shown_as_written(platform) -> None:
    card = _card(title="Add “**/dist/**” to Ignored paths", reason="Skip **/dist/** and _tmp_")
    drawn = render(
        change_card_channel.card_spec(card, CardLinks(), channel=platform.value), platform
    )
    if platform is Platform.SLACK:
        texts = [b["text"] for b in drawn.blocks if b["type"] == "section"]
        assert {"type": "plain_text", "text": card["title"], "emoji": False} in texts
        reason = f"Kiro Crew's reason: {card['reason']}"
        assert {"type": "plain_text", "text": reason, "emoji": False} in texts
    else:
        shown = _discord_shows(drawn.content)
        assert card["title"] in shown and card["reason"] in shown
        assert "**/dist/**" not in drawn.content


@pytest.mark.parametrize("platform", [Platform.SLACK, Platform.DISCORD], ids=lambda p: p.value)
def test_a_plain_title_stays_bold(platform) -> None:
    drawn = render(
        change_card_channel.card_spec(_card(), CardLinks(), channel=platform.value), platform
    )
    if platform is Platform.SLACK:
        assert drawn.blocks[0]["text"] == {"type": "mrkdwn", "text": "*Change Response Verbosity*"}
    else:
        assert drawn.content.startswith("**Change Response Verbosity**")


@pytest.mark.parametrize("platform", [Platform.SLACK, Platform.DISCORD], ids=lambda p: p.value)
def test_a_failed_steps_message_is_shown_as_written(platform) -> None:
    card = _card(status="failed", error={"message": "no match for **/dist/**"})
    drawn = render(
        change_card_channel.card_spec(card, CardLinks(), channel=platform.value), platform
    )
    shown = (
        json.dumps(drawn.blocks, ensure_ascii=False)
        if platform is Platform.SLACK
        else _discord_shows(drawn.content)
    )
    assert "Not applied. no match for **/dist/**" in shown
    if platform is Platform.DISCORD:
        assert "**/dist/**" not in drawn.content


_RESTART = (
    "This Bot's worker gets this MCP server through the gateway only after you restart "
    "the gateway (Settings \u2192 About \u2192 Restart gateway)."
)


@pytest.mark.parametrize("platform", [Platform.SLACK, Platform.DISCORD], ids=lambda p: p.value)
@pytest.mark.parametrize("status", ["applied", "partial"])
def test_a_change_the_gateway_serves_only_after_a_restart_says_so(platform, status) -> None:
    card = _card(status=status, gateway_restart_required=True)
    assert _RESTART in _read(card, platform)


@pytest.mark.parametrize("platform", [Platform.SLACK, Platform.DISCORD], ids=lambda p: p.value)
def test_the_restart_line_is_the_dashboards_own(platform) -> None:
    locale = Path(__file__).resolve().parents[1] / "website/src/i18n/locales/en.manual.json"
    words = json.loads(locale.read_text(encoding="utf-8"))
    assert words["components"]["changeCards"]["gateway_restart_required"] == _RESTART
    assert _RESTART not in _read(_card(status="applied"), platform)
    assert _RESTART not in _read(_card(status="failed", gateway_restart_required=True), platform)


def test_a_secret_page_on_an_ipv6_dashboard_is_linked_in_discord() -> None:
    url = "http://[::1]:7777/cards/cc_texts1234567/secret"
    link = gateway_link(url, "Enter the value")
    assert link is not None
    step = {"method": "POST", "path": "/api/secrets", "fill": [{"path": "value", "source": "user"}]}
    card = _card(kind="secret.save", changes=[], plan={"apply": [step]})
    spec = change_card_channel.card_spec(card, CardLinks(chat=CHAT, secret=link))
    content = render(spec, Platform.DISCORD).content
    assert f"[Enter the value]({url})" in content


@pytest.mark.parametrize(
    "url",
    ["http://[::1]:7777/a(b)", "http://[::1]:7777/a]b", "http://127.0.0.1:7777/a[b]"],
)
def test_a_bracket_outside_an_ipv6_host_still_cannot_be_a_discord_link(url) -> None:
    from kiro_crew.messaging.cards import CardError, Section, Text
    from kiro_crew.messaging.cards.spec import Card

    link = gateway_link(url, "Open")
    assert link is not None
    with pytest.raises(CardError):
        render(Card((Section(Text(("See ", link))),)), Platform.DISCORD)


def test_a_title_drawn_as_written_is_escaped_in_slacks_fallback_text() -> None:
    from kiro_crew.slack.change_card_actions import _fallback_text

    card = _card(title="Allow **/dist/** & <tmp>")
    blocks = render(
        change_card_channel.card_spec(card, CardLinks(), channel="slack"), Platform.SLACK
    ).blocks
    assert blocks[0]["text"]["type"] == "plain_text"
    assert _fallback_text(blocks) == "Allow **/dist/** &amp; &lt;tmp&gt;"


def test_a_log_line_names_a_card_by_its_id_and_nothing_else():
    assert change_card_channel._log_id({"id": "cc_Ab9-_z"}) == "cc_Ab9-_z"
    assert change_card_channel._log_id({"id": "cc_a\nforged line"}) == "cc_aforgedline"
    assert change_card_channel._log_id({}) == ""


@pytest.mark.parametrize(
    "extra", [{"widen": True}, {"risk": "widen"}], ids=["widen-flag", "widen-risk"]
)
def test_a_card_that_widens_has_no_apply_in_discord_and_links_to_the_dashboard(extra):
    card = _card(**extra)

    discord = change_card_channel.drawn(card, CardLinks(chat=CHAT), Platform.DISCORD)
    slack = change_card_channel.drawn(card, CardLinks(chat=CHAT), Platform.SLACK)

    assert discord is not None and slack is not None
    assert discord.ops == {"decline"}
    content = _discord_shows(discord.rendered.content)
    assert "This card lets bots do more, so the dashboard asks you to confirm it:" in content
    assert "Open in dashboard" in content
    # Slack's Apply carries its dialog, so the same card keeps it there.
    assert slack.ops == {"apply", "decline"}


def test_a_card_that_only_runs_code_keeps_one_press_apply_in_discord():
    card = _card(risk="code_exec")

    discord = change_card_channel.drawn(card, CardLinks(chat=CHAT), Platform.DISCORD)

    assert discord is not None and discord.ops == {"apply", "decline"}
    assert "dashboard asks you to confirm" not in discord.rendered.content
