"""Tests for the tracked-channel history-readability probe.

Unreadable channel history produces a log warning and a dashboard notification.
Readable channels and transient failures stay silent.
"""

from __future__ import annotations

import asyncio
import gc
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import aiohttp
import pytest
from slack_sdk.errors import SlackApiError

from kiro_crew.slack import scope_probe
from kiro_crew.slack.client import RealSlackClient, SlackClientOps
from kiro_crew.slack.scope_probe import (
    UNREADABLE_ERRORS,
    log_probe_failure,
    warn_unreadable_tracked_channels,
)


class ProbeStubClient(SlackClientOps):
    """Minimal SlackClientOps stub with a scripted probe outcome per channel."""

    def __init__(self, outcomes: dict[str, str | None]):
        self._outcomes = outcomes
        self.probed: list[str] = []

    async def probe_channel_history(self, channel: str) -> str | None:
        self.probed.append(channel)
        return self._outcomes.get(channel)

    # Abstract members not exercised by the probe.
    async def post_message(self, channel, text, thread_ts=None):
        raise NotImplementedError

    async def post_blocks(self, channel, blocks, text, thread_ts=None):
        raise NotImplementedError

    async def update_message(self, channel, ts, text="", blocks=None):
        raise NotImplementedError

    async def delete_message(self, channel, ts):
        raise NotImplementedError

    async def add_reaction(self, channel, ts, emoji, raise_on_error=False):
        raise NotImplementedError

    async def remove_reaction(self, channel, ts, emoji, raise_on_error=False):
        raise NotImplementedError

    async def upload_file(self, channel, thread_ts, file, filename, title):
        raise NotImplementedError

    async def open_dm(self, user_id):
        raise NotImplementedError

    async def post_ephemeral(self, channel, user_id, text, blocks=None, thread_ts=None):
        raise NotImplementedError

    async def views_publish(self, user_id, view):
        raise NotImplementedError


class TestWarnUnreadableTrackedChannels:
    @pytest.mark.asyncio
    async def test_missing_scope_warns_and_notifies(self, caplog):
        slack = ProbeStubClient({"C_PRIV": "missing_scope"})
        notes: list[tuple] = []

        def notify(kind, title, body, **kwargs):
            notes.append((kind, title, body, kwargs))

        with caplog.at_level("WARNING", logger="kiro_crew.slack.scope_probe"):
            result = await warn_unreadable_tracked_channels(slack, {"C_PRIV"}, notify=notify)

        assert result == {"C_PRIV": "missing_scope"}
        assert any(
            "C_PRIV" in rec.getMessage() and "missing_scope" in rec.getMessage()
            for rec in caplog.records
        )
        assert len(notes) == 1
        kind, title, body, kwargs = notes[0]
        assert kind == "agent"
        assert "C_PRIV" in body
        for text in (caplog.text, body):
            assert "cannot read" in text and "history" in text
            assert "an @mention of the bot still arrives" in text
            assert "thread replies without an @mention do not arrive" in text
            assert "cannot read earlier messages" in text
            assert "will NOT be delivered" not in text
            assert "If the bot should read the whole private channel" in text
            assert "groups:history" in text and "message.groups" in text and "reinstall" in text
        assert kwargs["meta"] == {"channels": ["C_PRIV"]}
        assert kwargs["waits_on_person"] is True

    @pytest.mark.parametrize(
        "error, waits",
        [("missing_scope", True), ("not_allowed_token_type", True), ("feature_disabled", False)],
    )
    def test_a_capability_note_waits_only_for_what_the_person_can_give(self, error, waits):
        notify = MagicMock()
        scope_probe.capability_notifier(notify)("code_channels", error)
        assert notify.call_args.kwargs["waits_on_person"] is waits

    @pytest.mark.asyncio
    async def test_channel_not_found_warns(self, caplog):
        slack = ProbeStubClient({"C_GONE": "channel_not_found"})
        with caplog.at_level("WARNING", logger="kiro_crew.slack.scope_probe"):
            result = await warn_unreadable_tracked_channels(slack, {"C_GONE"})
        assert result == {"C_GONE": "channel_not_found"}
        assert "channel_not_found" in caplog.text
        assert "Check the channel ID" in caplog.text
        assert "invite the bot" in caplog.text
        assert "groups:history" not in caplog.text
        assert "message.groups" not in caplog.text
        assert "reinstall" not in caplog.text

    @pytest.mark.asyncio
    async def test_readable_channel_is_silent(self, caplog):
        slack = ProbeStubClient({"C_OK": None})
        notes: list[tuple] = []
        with caplog.at_level("WARNING", logger="kiro_crew.slack.scope_probe"):
            result = await warn_unreadable_tracked_channels(
                slack, {"C_OK"}, notify=lambda *a, **k: notes.append(a)
            )
        assert result == {}
        assert not notes
        assert not [
            r
            for r in caplog.records
            if r.name == "kiro_crew.slack.scope_probe" and r.levelname == "WARNING"
        ]

    @pytest.mark.asyncio
    async def test_non_definitive_error_codes_do_not_warn(self, caplog):
        # ratelimited / not_in_channel etc. are not proof of a stale grant.
        slack = ProbeStubClient({"C_RATE": "ratelimited", "C_MEM": "not_in_channel"})
        with caplog.at_level("WARNING", logger="kiro_crew.slack.scope_probe"):
            result = await warn_unreadable_tracked_channels(slack, {"C_RATE", "C_MEM"})
        assert result == {}
        assert not [
            r
            for r in caplog.records
            if r.name == "kiro_crew.slack.scope_probe" and r.levelname == "WARNING"
        ]

    @pytest.mark.asyncio
    async def test_mixed_set_probes_all_and_aggregates_one_note(self):
        slack = ProbeStubClient({"C_A": "missing_scope", "C_B": None, "C_C": "channel_not_found"})
        notes: list[tuple] = []
        result = await warn_unreadable_tracked_channels(
            slack,
            {"C_A", "C_B", "C_C", ""},  # empty id is skipped
            notify=lambda *a, **k: notes.append((a, k)),
        )
        assert sorted(slack.probed) == ["C_A", "C_B", "C_C"]
        assert result == {"C_A": "missing_scope", "C_C": "channel_not_found"}
        assert len(notes) == 1
        (_, title, body), kwargs = notes[0]
        assert title == "Slack: tracked channel(s) unreadable"
        assert kwargs["meta"] == {"channels": ["C_A", "C_C"]}
        assert body.count("groups:history") == body.count("invite the bot") == 1
        lines = body.splitlines()
        assert any(line.startswith("C_A:") and "groups:history" in line for line in lines)
        gone = next(line for line in lines if line.startswith("C_C:"))
        assert "Nothing arrives from a channel the bot has not joined" in gone
        assert "Check the channel ID" in gone and "invite the bot" in gone
        assert "groups:history" not in gone
        assert "message.groups" not in gone
        assert "reinstall" not in gone

    @pytest.mark.asyncio
    async def test_notify_failure_is_swallowed(self, caplog):
        slack = ProbeStubClient({"C_PRIV": "missing_scope"})

        def bad_notify(*a, **k):
            raise RuntimeError("bus down")

        # Must not raise — the probe is fire-and-forget.
        result = await warn_unreadable_tracked_channels(slack, {"C_PRIV"}, notify=bad_notify)
        assert result == {"C_PRIV": "missing_scope"}


class TestSlackClientOpsDefault:
    @pytest.mark.asyncio
    async def test_base_default_returns_none(self):
        from conftest import MockSlackClient

        client = MockSlackClient()
        assert await client.probe_channel_history("C1") is None


class TestRealSlackClientProbe:
    def _client(self, web) -> RealSlackClient:
        client = RealSlackClient.__new__(RealSlackClient)
        client._web = web
        return client

    @pytest.mark.asyncio
    async def test_readable_returns_none(self):
        web = AsyncMock()
        web.conversations_history = AsyncMock(return_value={"ok": True, "messages": []})
        client = self._client(web)
        assert await client.probe_channel_history("C1") is None
        web.conversations_history.assert_called_once_with(channel="C1", limit=1)

    @pytest.mark.asyncio
    async def test_missing_scope_returns_error_code(self):
        web = AsyncMock()
        web.conversations_history = AsyncMock(
            side_effect=SlackApiError("nope", {"ok": False, "error": "missing_scope"})
        )
        client = self._client(web)
        assert await client.probe_channel_history("C1") == "missing_scope"

    @pytest.mark.asyncio
    async def test_channel_not_found_returns_error_code(self):
        web = AsyncMock()
        web.conversations_history = AsyncMock(
            side_effect=SlackApiError("nope", {"ok": False, "error": "channel_not_found"})
        )
        client = self._client(web)
        assert await client.probe_channel_history("C1") == "channel_not_found"

    @pytest.mark.asyncio
    async def test_network_error_returns_none(self):
        web = AsyncMock()
        web.conversations_history = AsyncMock(side_effect=aiohttp.ClientError("boom"))
        client = self._client(web)
        assert await client.probe_channel_history("C1") is None

    @pytest.mark.asyncio
    async def test_timeout_returns_none(self):
        web = AsyncMock()
        web.conversations_history = AsyncMock(side_effect=asyncio.TimeoutError())
        client = self._client(web)
        assert await client.probe_channel_history("C1") is None


class TestInteractionsProbeHook:
    @pytest.mark.asyncio
    async def test_probe_helper_schedules_task(self, monkeypatch):
        from kiro_crew.slack import interactions

        slack = ProbeStubClient({"C_NEW": "missing_scope"})
        tasks: set = set()
        orch = SimpleNamespace(slack=slack, dashboard_state=None, _handler_tasks=tasks)
        monkeypatch.setattr(interactions, "_orch", orch)

        interactions._probe_tracked_channel_scope({"C_NEW"})
        assert len(tasks) == 1
        await asyncio.gather(*tasks)
        assert slack.probed == ["C_NEW"]

    @pytest.mark.asyncio
    async def test_probe_helper_noop_without_slack(self, monkeypatch):
        from kiro_crew.slack import interactions

        tasks: set = set()
        orch = SimpleNamespace(slack=None, dashboard_state=None, _handler_tasks=tasks)
        monkeypatch.setattr(interactions, "_orch", orch)
        interactions._probe_tracked_channel_scope({"C_NEW"})
        assert not tasks

    @pytest.mark.asyncio
    async def test_probe_helper_noop_on_empty_set(self, monkeypatch):
        from kiro_crew.slack import interactions

        tasks: set = set()
        orch = SimpleNamespace(
            slack=ProbeStubClient({}), dashboard_state=None, _handler_tasks=tasks
        )
        monkeypatch.setattr(interactions, "_orch", orch)
        interactions._probe_tracked_channel_scope(set())
        assert not tasks


class RaisingProbeClient(ProbeStubClient):
    """A client whose probe raises, as a non-awaitable mock does under test."""

    async def probe_channel_history(self, channel: str) -> str | None:
        raise TypeError("probe exploded")


async def _settle_and_collect(tasks: set) -> list[dict]:
    """Let the probe task finish, drop it, and return asyncio's unretrieved reports."""
    reports: list[dict] = []
    loop = asyncio.get_running_loop()
    previous = loop.get_exception_handler()
    loop.set_exception_handler(lambda _loop, ctx: reports.append(ctx))
    try:
        await asyncio.wait(set(tasks))
        await asyncio.sleep(0)  # run the done-callbacks
        gc.collect()
    finally:
        loop.set_exception_handler(previous)
    return reports


class TestProbeFailureIsRetrieved:
    """A raising probe is logged on the Slack logger, never left unretrieved."""

    @pytest.mark.asyncio
    async def test_gateway_boot_probe_failure_logs_and_does_not_leak(self, caplog):
        # The gateway boot site attaches exactly these two callbacks.
        tasks: set = set()
        task = asyncio.create_task(warn_unreadable_tracked_channels(RaisingProbeClient({}), {"C1"}))
        tasks.add(task)
        task.add_done_callback(tasks.discard)
        task.add_done_callback(log_probe_failure)
        del task
        with caplog.at_level(logging.WARNING, logger="kiro_crew.slack.scope_probe"):
            reports = await _settle_and_collect(tasks)
        assert reports == []
        assert not tasks
        [record] = [r for r in caplog.records if r.name == "kiro_crew.slack.scope_probe"]
        assert record.levelno == logging.WARNING
        assert isinstance(record.exc_info[1], TypeError)

    @pytest.mark.asyncio
    async def test_interactions_probe_failure_logs_and_does_not_leak(self, monkeypatch, caplog):
        from kiro_crew.slack import interactions

        tasks: set = set()
        orch = SimpleNamespace(
            slack=RaisingProbeClient({}), dashboard_state=None, _handler_tasks=tasks
        )
        monkeypatch.setattr(interactions, "_orch", orch)
        interactions._probe_tracked_channel_scope({"C_NEW"})
        with caplog.at_level(logging.WARNING, logger="kiro_crew.slack.scope_probe"):
            reports = await _settle_and_collect(tasks)
        assert reports == []
        assert not tasks
        [record] = [r for r in caplog.records if r.name == "kiro_crew.slack.scope_probe"]
        assert isinstance(record.exc_info[1], TypeError)

    @pytest.mark.asyncio
    async def test_cancelled_probe_is_silent(self, caplog):
        task = asyncio.create_task(asyncio.sleep(10))
        task.add_done_callback(log_probe_failure)
        task.cancel()
        with caplog.at_level(logging.WARNING, logger="kiro_crew.slack.scope_probe"):
            await asyncio.gather(task, return_exceptions=True)
            await asyncio.sleep(0)
        assert not [r for r in caplog.records if r.name == "kiro_crew.slack.scope_probe"]


def test_unreadable_errors_are_the_definitive_codes():
    # The contract the warning path is built on: only codes that prove the
    # grant cannot read the channel, never transient or membership errors.
    assert UNREADABLE_ERRORS == frozenset({"missing_scope", "channel_not_found"})
