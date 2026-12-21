"""A no-stream Slack reply's continuation parts: a 429 is retried, a lost part is marked.

``SlackRenderer._render_fallback`` seals part 0 into the placeholder and posts the
rest back to back, faster than Slack's per-channel ``chat.postMessage`` limit. A
part Slack refuses must not leave a silent hole while the later parts post: the
reply would read as complete.
"""

from __future__ import annotations

import asyncio
import logging
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from slack_sdk.errors import SlackApiError

from kiro_crew.slack.renderer import SlackRenderer

#: The notice a lost part leaves (Telegram's wording); spelled out so the test reads the copy.
LOST_PART_NOTICE = "Part of this reply may not have been delivered."

PARTS = ["part-0", "part-1", "part-2", "part-3"]


def _rate_limited(retry_after: str | None = "1") -> SlackApiError:
    resp = MagicMock()
    resp.status_code = 429
    resp.headers = {"Retry-After": retry_after} if retry_after is not None else {}
    return SlackApiError(message="ratelimited", response=resp)


class _FakeSlack:
    """Seals the placeholder; ``post_blocks`` raises the scripted failures per text, in turn."""

    def __init__(self, failures: dict[str, list[BaseException]] | None = None):
        self.failures = {text: list(excs) for text, excs in (failures or {}).items()}
        self.posts: list[str] = []
        self.attempts: list[str] = []

    async def update_message(self, channel, ts, text="", blocks=None):
        return None

    async def post_blocks(self, channel, blocks, text, thread_ts=None, **kw):
        self.attempts.append(text)
        pending = self.failures.get(text)
        if pending:
            raise pending.pop(0)
        self.posts.append(text)
        return f"ts-{len(self.posts)}"


def _render(slack: _FakeSlack) -> tuple[SlackRenderer, AsyncMock]:
    renderer = SlackRenderer(slack, "C1", "t1", reactions_enabled=False)
    renderer._stream_ts = "ts-placeholder"

    async def _split(text: str, *, reserve: int = 0) -> list[str]:
        return list(PARTS)

    renderer._split_for_slack = _split  # type: ignore[method-assign]
    sleep = AsyncMock()
    # The fallback awaits nothing else, so patching the module-wide sleep records
    # exactly the retry's wait.
    with patch("asyncio.sleep", sleep):  # flake-ok: records the requested wait, reads no clock
        asyncio.run(renderer._render_fallback("".join(PARTS)))
    return renderer, sleep


def test_a_rate_limited_middle_part_waits_retry_after_and_lands_in_order():
    slack = _FakeSlack({"part-2": [_rate_limited("1")]})
    renderer, sleep = _render(slack)
    assert slack.posts == ["part-1", "part-2", "part-3"]
    sleep.assert_awaited_once_with(1.0)
    assert renderer._delivered == "".join(PARTS)


def test_a_retry_after_past_the_cap_waits_the_cap():
    slack = _FakeSlack({"part-1": [_rate_limited("600")]})
    _, sleep = _render(slack)
    sleep.assert_awaited_once_with(30.0)
    assert slack.posts == ["part-1", "part-2", "part-3"]


def test_a_429_with_no_retry_after_waits_one_second():
    slack = _FakeSlack({"part-1": [_rate_limited(None)]})
    _, sleep = _render(slack)
    sleep.assert_awaited_once_with(1.0)


def test_a_part_refused_twice_leaves_the_notice_in_its_place(caplog):
    slack = _FakeSlack({"part-2": [_rate_limited(), _rate_limited()]})
    with caplog.at_level(logging.WARNING, logger="kiro_crew.slack.no_stream_reply"):
        renderer, sleep = _render(slack)
    assert slack.posts == ["part-1", LOST_PART_NOTICE, "part-3"]
    assert slack.attempts.count("part-2") == 2
    # The retry's wait, then the same wait again before the notice.
    assert sleep.await_count == 2
    assert "part-2" not in renderer._delivered
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert any("part 2" in r.getMessage() and "C1" in r.getMessage() for r in warnings)
    assert not any("part-2" in r.getMessage() for r in warnings), "the log names no text"


def test_a_notice_refused_by_a_429_waits_retry_after_and_lands():
    slack = _FakeSlack(
        {"part-2": [_rate_limited("2"), _rate_limited("2")], LOST_PART_NOTICE: [_rate_limited("3")]}
    )
    _, sleep = _render(slack)
    assert slack.posts == ["part-1", LOST_PART_NOTICE, "part-3"]
    assert slack.attempts.count(LOST_PART_NOTICE) == 2
    assert [c.args[0] for c in sleep.await_args_list] == [2.0, 2.0, 3.0]


def test_a_notice_that_still_fails_is_logged_at_warning(caplog):
    slack = _FakeSlack(
        {
            "part-1": [RuntimeError("channel_not_found")],
            LOST_PART_NOTICE: [_rate_limited(), _rate_limited()],
        }
    )
    with caplog.at_level(logging.WARNING, logger="kiro_crew.slack.no_stream_reply"):
        _, sleep = _render(slack)
    assert slack.posts == ["part-2", "part-3"]
    sleep.assert_awaited_once_with(1.0)
    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert any("lost-part notice for part 1" in m and "C1" in m for m in warnings)


def test_a_non_429_failure_is_not_retried_and_leaves_the_notice():
    slack = _FakeSlack({"part-1": [RuntimeError("channel_not_found")]})
    _, sleep = _render(slack)
    assert slack.attempts.count("part-1") == 1
    sleep.assert_not_awaited()
    assert slack.posts == [LOST_PART_NOTICE, "part-2", "part-3"]


def test_a_reply_with_no_refusal_posts_exactly_as_before():
    slack = _FakeSlack()
    renderer, sleep = _render(slack)
    assert slack.posts == ["part-1", "part-2", "part-3"]
    sleep.assert_not_awaited()
    assert renderer._delivered == "".join(PARTS)


@pytest.mark.parametrize("cancel_on", ["first", "retry"])
def test_a_cancellation_is_not_swallowed(cancel_on):
    failures: list[BaseException] = (
        [asyncio.CancelledError()]
        if cancel_on == "first"
        else [_rate_limited(), asyncio.CancelledError()]
    )
    slack = _FakeSlack({"part-1": failures})
    with pytest.raises(asyncio.CancelledError):
        _render(slack)
    assert LOST_PART_NOTICE not in slack.posts
