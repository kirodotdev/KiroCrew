"""A Slack reply sent by ``slack/no_stream_reply.py`` carries no live broadcast ping.

Model-authored text can hold ``<!channel>``, ``<!here>``, ``<!everyone>`` or a
user-group ping ``<!subteam^ID>``, put there by a web page, a tool result or a
thread message the model read. Every send in this module (the placeholder seal and
its refused-edit post, the table edit and its continuation, an overflow part, a
whole reply posted as text or as ``markdown`` blocks) breaks each one with a
zero-width space, in the message ``text`` and in the block alike, so Slack shows it
and notifies no one. The cron path already does this through the shared display
sink.

Left alone on purpose: user mentions ``<@U...>`` (an owner decision; replies tag
people), ``user@host``, links and every other ``<!`` form. The streamed reply
(``slack/renderer.py``) and the native turn path are not this module's and stay
open (issue #59745).
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest
from slack_sdk.errors import SlackApiError

from kiro_crew.slack import no_stream_reply
from kiro_crew.testing.synthetic_credentials import github_classic

_ZW = "\u200b"
_PINGS = "Heads up <!channel> <!here> <!everyone> <!here|here> <!subteam^S0ADMINS|admins> <!Channel> done"
_DEFANGED = (
    f"Heads up <{_ZW}!channel> <{_ZW}!here> <{_ZW}!everyone> <{_ZW}!here|here> "
    f"<{_ZW}!subteam^S0ADMINS|admins> <{_ZW}!Channel> done"
)
_LIVE = ("<!channel", "<!here", "<!everyone", "<!subteam", "<!Channel")
_LEGIT = (
    "Ask <@U0OWNER> about it, mail ops@example.com, see <https://example.com/x|the doc>, "
    "due <!date^1700000000^{date}|today>, match `(?<!channel)Id` and `<!here` alone."
    "\n\n```\n<!DOCTYPE html>\n```"
)


def _slack() -> MagicMock:
    slack = MagicMock()
    slack.post_message = AsyncMock(return_value="m-ts")
    slack.post_blocks = AsyncMock(return_value="b-ts")
    slack.update_message = AsyncMock(return_value=None)
    return slack


def _sent(slack: MagicMock) -> list[str]:
    """Every string handed to Slack: message text and each block's text."""
    out: list[str] = []
    for call in slack.post_message.await_args_list:
        out.append(call.args[1])
    for call in slack.post_blocks.await_args_list:
        out.extend(b["text"] for b in call.args[1])
        out.append(call.args[2])
    for call in slack.update_message.await_args_list:
        out.append(call.args[2])
        out.extend(b["text"] for b in call.args[3])
    return out


def _assert_defanged(slack: MagicMock) -> list[str]:
    sent = _sent(slack)
    assert sent, "nothing was sent"
    for body in sent:
        assert not any(live in body for live in _LIVE), body
    return sent


def _refused() -> SlackApiError:
    return SlackApiError("edit_window_closed", {"ok": False, "error": "edit_window_closed"})


@pytest.mark.asyncio
async def test_seal_placeholder_defangs_text_and_block() -> None:
    slack = _slack()
    await no_stream_reply.seal_placeholder(slack, "C1", "1.1", _PINGS, "1.0")
    (call,) = slack.update_message.await_args_list
    assert call.args[2] == _DEFANGED
    assert call.args[3] == [{"type": "markdown", "text": _DEFANGED}]


@pytest.mark.asyncio
async def test_a_refused_seal_posts_the_defanged_reply() -> None:
    slack = _slack()
    slack.update_message = AsyncMock(side_effect=_refused())
    await no_stream_reply.seal_placeholder(slack, "C1", "1.1", _PINGS, "1.0")
    (call,) = slack.post_blocks.await_args_list
    assert call.args[1] == [{"type": "markdown", "text": _DEFANGED}]
    assert call.args[2] == _DEFANGED


@pytest.mark.asyncio
async def test_post_markdown_and_continuation_defang() -> None:
    slack = _slack()
    await no_stream_reply.post_markdown(slack, "C1", _PINGS, "1.0")
    assert await no_stream_reply.post_continuation(slack, "C1", _PINGS, "1.0", index=1)
    assert _assert_defanged(slack).count(_DEFANGED) == 4


@pytest.mark.asyncio
async def test_edit_into_markdown_defangs_the_edit_and_the_rest() -> None:
    slack = _slack()
    assert await no_stream_reply.edit_into_markdown(slack, "C1", "1.1", [_PINGS, _PINGS], "1.0")
    assert slack.update_message.await_count == 1
    assert slack.post_blocks.await_count == 1
    assert set(_assert_defanged(slack)) == {_DEFANGED}


@pytest.mark.asyncio
async def test_post_reply_text_defangs_a_text_reply() -> None:
    slack = _slack()
    await no_stream_reply.post_reply_text(slack, "C1", _PINGS, "1.0")
    assert slack.post_message.await_count == 1
    assert _DEFANGED in _assert_defanged(slack)[0]


@pytest.mark.asyncio
async def test_post_reply_text_defangs_a_table_reply() -> None:
    slack = _slack()
    reply = f"{_PINGS}\n\n| Region | Zone |\n|---|---|\n| eu-west-1 | <!here> |"
    await no_stream_reply.post_reply_text(slack, "C1", reply, "1.0")
    assert slack.post_blocks.await_count >= 1
    sent = _assert_defanged(slack)
    assert any(f"<{_ZW}!here>" in body for body in sent)


@pytest.mark.asyncio
async def test_a_credential_is_redacted_before_the_defang() -> None:
    secret = github_classic(seed=71)
    slack = _slack()
    await no_stream_reply.post_reply_text(slack, "C1", f"key {secret} <!here>", "1.0")
    (body,) = _assert_defanged(slack)
    assert secret not in body
    assert f"<{_ZW}!here>" in body


@pytest.mark.asyncio
async def test_user_mentions_links_and_other_angle_forms_are_unchanged() -> None:
    # The same text through every send site arrives byte for byte as written.
    slack = _slack()
    await no_stream_reply.seal_placeholder(slack, "C1", "1.1", _LEGIT, "1.0")
    await no_stream_reply.post_markdown(slack, "C1", _LEGIT, "1.0")
    await no_stream_reply.edit_into_markdown(slack, "C1", "1.1", [_LEGIT, _LEGIT], "1.0")
    assert set(_sent(slack)) == {_LEGIT}
    assert _ZW not in "".join(_sent(slack))

    plain = _slack()
    await no_stream_reply.post_reply_text(plain, "C1", _LEGIT, "1.0")
    (body,) = _sent(plain)
    assert _ZW not in body
    for kept in (
        "(?<!channel)Id",
        "<@U0OWNER>",
        "ops@example.com",
        "<!date^1700000000^{date}|today>",
        "<!DOCTYPE html>",
    ):
        assert kept in body


@pytest.mark.asyncio
@pytest.mark.parametrize("filler", range(150, 230, 7))
async def test_a_defanged_text_part_stays_within_the_callers_limit(filler: int) -> None:
    # Each defanged ping is one character longer; a part rendered right at the
    # limit must be cut again rather than posted over it.
    limit = 200
    body = ("<!here> " * 6) + ("word " * filler)
    slack = _slack()
    await no_stream_reply.post_reply_text(slack, "C1", body, "1.0", limit=limit)
    sent = _assert_defanged(slack)
    assert max(len(part) for part in sent) <= limit
    assert "".join(sent).count(f"<{_ZW}!here>") == 6


def test_the_defang_is_idempotent() -> None:
    once = no_stream_reply._defang_broadcast(_PINGS)
    assert once == _DEFANGED
    assert no_stream_reply._defang_broadcast(once) == once
