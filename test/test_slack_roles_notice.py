"""The owner's one notice about roles, and the three Slack doors that send it.

Everyone already on the shared list is a guest when roles arrive, so the first turn a
Slack message opens with people on the list sends the owner one Slack DM. It is sent
once per data home and never while nobody is on the list. The same doors hand the
turn's builder the Slack sender, which is what gives a Slack-driven turn its role line
and block; the linked door is covered in ``test_slack_linked_sender_label.py``.

Every name and id below is made up.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any
from unittest.mock import AsyncMock

import pytest
from slack_transport_dispatch_helpers import (
    _MSG_TS,
    RecordingSlackClient,
    ScriptedProvider,
    _CapturingCtxBuilder,
    _CapturingSessions,
    make_event,
)
from test_slack_handler_more_coverage import FakeProvider, FakeSessions, _RecordingBuilder

from conftest import MockSlackClient
from kiro_crew.acp.types import EVENT_COMPLETE, EVENT_TEXT_CHUNK, AcpEvent
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.config.paths import config_dir
from kiro_crew.slack import handler, roles_notice, shared_access, transport_dispatch
from kiro_crew.slack.handler import handle_message
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, finished

pytestmark = [pytest.mark.asyncio, pytest.mark.usefixtures("ample_host_free_memory")]

OWNER = "U0OWNER001"
ANA = "U0ANA00001"
SAM = "U0SAM00002"


def _share_with(monkeypatch: pytest.MonkeyPatch, *ids: str, enabled: bool = True) -> KiroCrewConfig:
    cfg = KiroCrewConfig()
    cfg.slack.shared_access.enabled = enabled
    cfg.slack.shared_access.user_ids = list(ids)
    monkeypatch.setattr(handler, "_owner_id", OWNER)
    monkeypatch.setattr(handler, "_orch_cfg", cfg)
    return cfg


def _client() -> Any:
    return AsyncMock(open_dm=AsyncMock(return_value="D0OWNERDM1"))


def _record() -> dict[str, Any] | None:
    path = config_dir() / roles_notice.NOTICE_RELPATH
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


class TestTheNotice:
    async def test_notice_attempts_do_not_survive_test_boundaries(self, monkeypatch):
        from conftest_resets_slack_role_files import _fresh_slack_role_file_warnings

        for _ in range(2):
            roles_notice._tried.add("previous-test-home")
            guard = _fresh_slack_role_file_warnings(monkeypatch)
            try:
                next(guard)
                assert roles_notice._tried == set()
                roles_notice._tried.add("current-test-home")
            finally:
                guard.close()
            assert roles_notice._tried == set()

    async def test_the_owner_is_told_once_what_changed_and_what_to_do_first(self, monkeypatch):
        _share_with(monkeypatch, ANA, SAM)
        slack = _client()

        await roles_notice.send_if_due(slack)
        await roles_notice.send_if_due(slack)
        await roles_notice.send_if_due(_client())

        slack.open_dm.assert_awaited_once_with(OWNER)
        slack.post_message.assert_awaited_once_with("D0OWNERDM1", roles_notice.NOTICE_TEXT)
        assert _record() == {"version": 1, "sent": True}

    async def test_the_notice_names_the_two_steps_in_order(self):
        text = roles_notice.NOTICE_TEXT

        assert "everyone on your list starts as a guest" in text
        name_step = text.index(
            "1. Give each person a name: Settings > Messaging Channels > Slack > Share Slack access."
        )
        move_step = text.index("2. Then tell me in this DM: move my permission lessons\n")
        assert name_step < move_step

    @pytest.mark.parametrize(
        "listed",
        [{"ids": ()}, {"ids": (ANA, SAM), "enabled": False}],
        ids=["empty list", "sharing off"],
    )
    async def test_an_owner_who_shares_with_nobody_gets_no_notice(self, monkeypatch, listed):
        _share_with(monkeypatch, *listed["ids"], enabled=listed.get("enabled", True))
        slack = _client()

        await roles_notice.send_if_due(slack)

        slack.open_dm.assert_not_awaited()
        slack.post_message.assert_not_awaited()
        assert _record() is None

    @pytest.mark.parametrize(
        "failure",
        [{"side_effect": RuntimeError("slack is down")}, {"return_value": ""}],
        ids=["the call raises", "the post is muted"],
    )
    async def test_a_dm_slack_did_not_take_is_tried_again_on_the_next_start(
        self, monkeypatch, failure
    ):
        _share_with(monkeypatch, SAM)
        down = _client()
        down.post_message.configure_mock(**failure)

        await roles_notice.send_if_due(down)
        await roles_notice.send_if_due(down)
        # One try per start: a Slack call that keeps failing is not made on every turn.
        assert down.post_message.await_count == 1 and _record() is None

        monkeypatch.setattr(roles_notice, "_tried", set())  # the gateway starts again
        slack = _client()
        await roles_notice.send_if_due(slack)
        slack.post_message.assert_awaited_once()
        assert _record() == {"version": 1, "sent": True}

    @pytest.mark.parametrize("hung", ["open_dm", "post_message"])
    async def test_a_slack_call_that_never_answers_does_not_hold_the_turn(self, monkeypatch, hung):
        _share_with(monkeypatch, SAM)
        # Tolerant of a tree without the bound, so such a tree fails on the hang below.
        monkeypatch.setattr(roles_notice, "_SEND_TIMEOUT_SECS", 0, raising=False)
        never = asyncio.Event()

        async def _no_answer(*_args: Any) -> str:
            await never.wait()
            return ""

        down = _client()
        getattr(down, hung).side_effect = _no_answer

        await finished(roles_notice.send_if_due(down), "the notice")
        assert _record() is None

        monkeypatch.setattr(roles_notice, "_tried", set())  # the gateway starts again
        monkeypatch.setattr(roles_notice, "_SEND_TIMEOUT_SECS", FALLBACK_TIMEOUT_SECS)
        slack = _client()
        await roles_notice.send_if_due(slack)
        slack.post_message.assert_awaited_once()
        assert _record() == {"version": 1, "sent": True}

    async def test_a_record_that_cannot_be_written_does_not_send_the_dm_on_every_turn(
        self, monkeypatch
    ):
        from kiro_crew.slack import people

        _share_with(monkeypatch, SAM)
        monkeypatch.setattr(people, "update_record", lambda *_a: people.WRITE_FAILED)
        slack = _client()

        for _ in range(3):
            await roles_notice.send_if_due(slack)

        slack.post_message.assert_awaited_once()

    async def test_a_record_that_cannot_be_read_sends_nothing(self, monkeypatch):
        _share_with(monkeypatch, SAM)
        path = config_dir() / roles_notice.NOTICE_RELPATH
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{not json", encoding="utf-8")
        slack = _client()

        await roles_notice.send_if_due(slack)

        slack.post_message.assert_not_awaited()
        assert path.read_text(encoding="utf-8") == "{not json"

    async def test_two_turns_at_once_send_one_notice(self, monkeypatch):
        _share_with(monkeypatch, SAM)
        slack = _client()

        await finished(
            asyncio.gather(roles_notice.send_if_due(slack), roles_notice.send_if_due(slack)),
            "both sends",
        )

        slack.post_message.assert_awaited_once()

    @pytest.mark.parametrize("owner", ["", None])
    async def test_no_owner_id_or_no_client_sends_nothing(self, monkeypatch, owner):
        _share_with(monkeypatch, SAM)
        monkeypatch.setattr(handler, "_owner_id", owner)
        slack = _client()

        await roles_notice.send_if_due(slack)
        monkeypatch.setattr(handler, "_owner_id", OWNER)
        await roles_notice.send_if_due(None)

        slack.post_message.assert_not_awaited()
        assert _record() is None


class TestThePlainSlackDoors:
    """Both plain Slack turns hand the builder their sender and send the notice."""

    def _prep_transport(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(transport_dispatch, "_get_default_agent", lambda: "kirocrew")
        monkeypatch.setattr(
            transport_dispatch, "_hydrate_thread_overrides", AsyncMock(return_value=None)
        )
        monkeypatch.setattr(transport_dispatch, "_hydrate_conv_flags", lambda *a, **k: None)
        monkeypatch.setattr(transport_dispatch, "_thread_agents", {})

    async def _transport_turn(
        self, slack: Any, builder: Any, ts: str = _MSG_TS, sender: str = OWNER
    ) -> None:
        provider = ScriptedProvider(
            [make_event(EVENT_TEXT_CHUNK, text="hi"), make_event(EVENT_COMPLETE)]
        )
        await transport_dispatch.handle_message_transport(
            slack=slack,
            sessions=_CapturingSessions(provider),
            channel="C1",
            text="hi",
            thread_ts=None,
            msg_ts=ts,
            user_id=sender,
            context_builder=builder,
            conversation_log=None,
            user_display_name="Joe Example" if sender == OWNER else "Sam Example",
        )

    async def _native_turn(
        self, slack: Any, builder: Any, ts: str = "m1", sender: str = OWNER
    ) -> None:
        sessions = FakeSessions(FakeProvider([AcpEvent(kind=EVENT_TEXT_CHUNK, text="ok")]))
        await handle_message(slack, sessions, "C1", "go", None, ts, sender, context_builder=builder)

    async def test_the_transport_door_passes_the_sender_and_sends_the_notice_once(
        self, monkeypatch
    ):
        self._prep_transport(monkeypatch)
        cfg = _share_with(monkeypatch, ANA, SAM)
        await shared_access.prime(cfg, SAM, owner_id=OWNER)
        slack, builder = RecordingSlackClient(), _CapturingCtxBuilder()

        await self._transport_turn(slack, builder)
        assert builder.captured["slack_sender"] == OWNER
        assert builder.captured["user_display_name"] == "Joe Example"
        # The id handed on is the message's own sender, not the owner's.
        await self._transport_turn(slack, builder, ts="1700000001.000100", sender=SAM)
        assert builder.captured["slack_sender"] == SAM
        assert builder.captured["user_display_name"] == "Sam Example"

        notices = [
            kw for method, kw in slack.transcript if kw.get("text") == roles_notice.NOTICE_TEXT
        ]
        assert len(notices) == 1 and notices[0]["channel"] == "D-FAKE"
        assert ("open_dm", {"user_id": OWNER}) in slack.transcript

    async def test_the_native_door_passes_the_sender_and_sends_the_notice_once(self, monkeypatch):
        cfg = _share_with(monkeypatch, ANA, SAM)
        await shared_access.prime(cfg, SAM, owner_id=OWNER)
        slack, builder = MockSlackClient(), _RecordingBuilder()

        await self._native_turn(slack, builder)
        # The id handed on is the message's own sender, not the owner's.
        await self._native_turn(slack, builder, ts="m2", sender=SAM)

        assert [call["slack_sender"] for call in builder.build_calls] == [OWNER, SAM]
        notices = [kw for kind, kw in slack.actions if kw.get("text") == roles_notice.NOTICE_TEXT]
        assert len(notices) == 1 and notices[0]["channel"] == f"D{OWNER}"

    async def test_with_nobody_on_the_list_neither_door_sends_a_notice(self, monkeypatch):
        self._prep_transport(monkeypatch)
        _share_with(monkeypatch)
        recording, mock = RecordingSlackClient(), MockSlackClient()

        await self._transport_turn(recording, _CapturingCtxBuilder())
        await self._native_turn(mock, _RecordingBuilder())

        assert not [m for m, _ in recording.transcript if m == "open_dm"]
        assert not [kind for kind, _ in mock.actions if kind == "open_dm"]
        assert _record() is None
