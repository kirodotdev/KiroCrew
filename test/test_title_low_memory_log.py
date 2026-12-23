"""An automatic title not generated because host memory is critical logs plain lines.

Each test drives the real memory gate (only the free-memory reading is forced), so the
refusal is the one production raises, and asserts no record carries a traceback.
"""

from __future__ import annotations

import logging

import pytest
from title_refresh_helpers import _fake_state, _titled_slot

import kiro_crew.resource_status as resource_status
from kiro_crew.dashboard import chat_title
from kiro_crew.dashboard.state import _ChatSlot
from kiro_crew.history import HUMAN_TURN_META_KEY
from kiro_crew.messaging import auto_title


@pytest.fixture(autouse=True)
def _critical_memory(_floor_monkeypatch, caplog):
    _floor_monkeypatch.setattr(resource_status, "_read_available_gb", lambda: 0.5)
    caplog.set_level(logging.WARNING, logger="kiro_crew")


def _assert_one_plain_line(caplog, prefix: str) -> None:
    """The title loggers wrote one record a default ``gateway.log`` keeps, with no traceback."""
    names = (chat_title.logger.name, auto_title.logger.name)
    [line] = [r for r in caplog.records if r.name in names and r.levelno >= logging.WARNING]
    assert line.getMessage().startswith(prefix)
    assert "memory is critical" in line.getMessage()
    assert "\n" not in line.getMessage()
    assert line.exc_info is None


@pytest.mark.asyncio
async def test_a_postponed_first_title_is_one_plain_line_and_stays_retryable(caplog) -> None:
    slot = _ChatSlot("chat-1-1")
    slot.messages = [{"role": "user", "content": "plan the database failover drill"}]

    await chat_title._maybe_auto_title(_fake_state(slot), slot)

    _assert_one_plain_line(caplog, "Auto-title: postponed for slot chat-1-1: ")
    assert slot._titled is False
    assert slot._title_in_flight is False


@pytest.mark.asyncio
async def test_a_skipped_refresh_is_one_plain_line(caplog) -> None:
    slot = _titled_slot(chat_title._TITLE_REFRESH_MILESTONES[0])

    await chat_title.maybe_refresh_title(_fake_state(slot), slot)

    _assert_one_plain_line(caplog, "Title refresh: skipped for slot chat-1-1: ")
    assert slot.title == "Initial auto title"
    assert slot._title_in_flight is False


@pytest.mark.asyncio
async def test_a_skipped_fork_title_is_one_plain_line(caplog) -> None:
    slot = _titled_slot(1)
    slot.messages[0]["meta"] = {HUMAN_TURN_META_KEY: True}

    await chat_title.refresh_forked_title(_fake_state(slot), slot)

    _assert_one_plain_line(caplog, "Fork title: skipped for slot chat-1-1: ")
    assert slot.title == "Initial auto title"
    assert slot._title_in_flight is False


@pytest.mark.asyncio
async def test_a_postponed_channel_title_is_one_plain_line_and_releases_the_claim(caplog) -> None:
    key = "telegram:kirocrew:direct:4242"
    auto_title.reset()
    try:
        assert auto_title.try_claim(key)
        pin = await auto_title.pin_record(None, key)
        title = await auto_title.maybe_auto_title(
            None, None, key, "question", "answer", pin=pin, source="telegram"
        )
        assert title == ""
        assert auto_title.is_titled(key) is False
    finally:
        auto_title.reset()

    _assert_one_plain_line(caplog, f"auto-title postponed for {key}: ")
