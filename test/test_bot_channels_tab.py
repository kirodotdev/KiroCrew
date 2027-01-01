"""The Channels tab's save rules (``bot_channels_tab`` Feature Preview).

While the preview is off a Slack save still needs a listed sender. While it is on a
connection may list nobody, and then hears nobody: no direct message and no channel
post gets through. Each page edit changes only the field it names. Spec:
channel-host.md, "The Bots page".
"""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import patch

import anyio
import pytest
from aiohttp.test_utils import TestClient, TestServer
from test_bot_channels import MOMO, OWNER, _app, _entry, _Patched, _request

from kiro_crew import bot_channels
from kiro_crew.channel_host.settings import parse_server
from kiro_crew.config.loader import config_path
from kirocrew_channel_kit.inbox import Inbox

ANA = "U0ANA0001"


def _tab_on(on: bool = True):
    """``preview_on`` with only ``bot_channels_tab`` forced to *on*."""
    from kiro_crew import edition_locks

    real = edition_locks.preview_on

    def answer(name: str, cfg: Any = None) -> bool:
        return on if name == "bot_channels_tab" else real(name, cfg)

    return patch.object(edition_locks, "preview_on", side_effect=answer)


def _nobody_entry() -> dict[str, Any]:
    parsed = bot_channels.parse_request(
        "slack", _request(allow_senders=[]), creating=True, senders_optional=True
    )
    return bot_channels.build_entry(
        "slack", MOMO, MOMO, parsed, now=5.0, rev="r1", senders_optional=True
    )


def _stored() -> dict[str, Any]:
    data = json.loads(config_path().read_text())
    return data["channel_servers"]["servers"]["slack-momo"]


class TestSaveRule:
    def test_with_the_preview_off_a_slack_save_still_needs_a_sender(self):
        with pytest.raises(bot_channels.ChannelRequestError) as caught:
            bot_channels.parse_request("slack", _request(allow_senders=[]), creating=True)
        assert caught.value.code == "missing_allow_senders"
        # The last sender taken out on an edit is refused too.
        first = _entry()
        parsed = bot_channels.parse_request(
            "slack", {"tokens": {}, "remove_senders": [OWNER]}, creating=False
        )
        with pytest.raises(bot_channels.ChannelRequestError) as caught:
            bot_channels.build_entry("slack", MOMO, MOMO, parsed, now=6.0, rev="r2", current=first)
        assert caught.value.code == "missing_allow_senders"

    def test_with_the_preview_on_a_slack_entry_may_list_nobody(self):
        entry = _nobody_entry()
        assert entry["bots"][MOMO]["allow_senders"] == []
        spec = parse_server("slack-momo", entry)
        assert spec is not None and spec.bots[0].allow_senders == ()

    @pytest.mark.parametrize("conversation", ["D0DM00001", "C0CHAN001"])
    def test_a_connection_that_lists_nobody_delivers_nothing(self, conversation):
        spec = parse_server("slack-momo", _nobody_entry())
        assert spec is not None
        bot = spec.bots[0]
        logged: list[tuple[str, dict[str, Any]]] = []
        pages = [
            [
                {
                    "update_id": 1,
                    "message": {"message_id": "m1", "conversation": conversation, "user": ANA},
                    "live": True,
                }
            ]
        ]

        async def fetch(_offset: int) -> list[dict[str, Any]]:
            if pages:
                return pages.pop(0)
            raise RuntimeError("end of the test feed")

        box = Inbox(
            "slack",
            "main",
            fetch,
            {bot.name: list(bot.allow_senders)},
            None,
            log=lambda event, **fields: logged.append((event, fields)),
        )
        with pytest.raises(RuntimeError, match="end of the test feed"):
            anyio.run(box.run)
        assert box.events == []
        assert ("dropped_sender", {"eventId": "slack:main:m1"}) in logged


class TestConversationEdits:
    def _edit(self, current: dict[str, Any], **body: Any) -> dict[str, Any]:
        parsed = bot_channels.parse_request("slack", {"tokens": {}, **body}, creating=False)
        return bot_channels.build_entry(
            "slack", MOMO, MOMO, parsed, now=6.0, rev="r2", current=current
        )

    def test_an_added_and_a_removed_channel_change_the_list_as_it_is_now(self):
        first = _entry(allow_conversations=["C0AAA", "C0BBB"])
        added = self._edit(first, add_conversations=["C0CCC"])
        assert added["bots"][MOMO]["allow_conversations"] == ["C0AAA", "C0BBB", "C0CCC"]
        removed = self._edit(added, remove_conversations=["C0AAA"])
        assert removed["bots"][MOMO]["allow_conversations"] == ["C0BBB", "C0CCC"]
        # The senders and tokens are what they were.
        assert removed["bots"][MOMO]["allow_senders"] == [OWNER]
        assert removed["env"] == first["env"]

    def test_a_hand_edited_id_with_spaces_is_removed_like_the_trimmed_one(self):
        first = _entry(allow_conversations=["C0AAA", "C0BBB"])
        first["bots"][MOMO]["allow_conversations"] = [" C0AAA ", "C0BBB"]
        removed = self._edit(first, remove_conversations=["C0AAA"])
        assert removed["bots"][MOMO]["allow_conversations"] == ["C0BBB"]

    def test_a_blank_stored_id_is_refused_never_read_as_every_channel(self):
        first = _entry(allow_conversations=["C0AAA"])
        first["bots"][MOMO]["allow_conversations"] = ["  "]
        with pytest.raises(bot_channels.ChannelRequestError) as caught:
            self._edit(first, remove_conversations=["C0AAA"])
        assert caught.value.code == "invalid_entry"

    def test_taking_out_the_last_channel_is_refused_since_empty_is_every_channel(self):
        first = _entry(allow_conversations=["C0AAA"])
        with pytest.raises(bot_channels.ChannelRequestError) as caught:
            self._edit(first, remove_conversations=["C0AAA"])
        assert caught.value.code == "last_conversation"

    def test_adding_a_channel_to_every_channel_narrows_to_it(self):
        first = _entry()
        assert "allow_conversations" not in first["bots"][MOMO]
        edit = self._edit(first, add_conversations=["C0AAA"])
        assert edit["bots"][MOMO]["allow_conversations"] == ["C0AAA"]

    def test_a_wecom_bot_takes_no_channel_edit(self):
        with pytest.raises(bot_channels.ChannelRequestError) as caught:
            bot_channels.parse_request(
                "wecom", {"tokens": {}, "add_conversations": ["C0AAA"]}, creating=False
            )
        assert caught.value.code == "invalid_allow_conversations"


class TestRoute:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("on", [True, False])
    async def test_a_new_slack_connection_with_nobody_listed_follows_the_preview(self, on):
        with _Patched(), _tab_on(on):
            async with TestClient(TestServer(_app())) as client:
                put = await client.put(
                    f"/api/members/{MOMO}/channels/slack",
                    json={"member": MOMO, "create": True, **_request(allow_senders=[])},
                )
                body = await put.json()
        if on:
            assert put.status == 200, body
            assert _stored()["bots"][MOMO]["allow_senders"] == []
        else:
            assert put.status == 400 and body["code"] == "missing_allow_senders"
            assert not config_path().exists()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("edit", "field", "value"),
        [
            ({"add_senders": [ANA]}, "allow_senders", [OWNER, ANA]),
            ({"remove_senders": [OWNER]}, "allow_senders", []),
            ({"add_conversations": ["C0CCC"]}, "allow_conversations", ["C0AAA", "C0BBB", "C0CCC"]),
            ({"remove_conversations": ["C0AAA"]}, "allow_conversations", ["C0BBB"]),
        ],
    )
    async def test_a_page_edit_changes_only_its_own_field(self, edit, field, value):
        with _Patched(), _tab_on():
            async with TestClient(TestServer(_app())) as client:
                put = await client.put(
                    f"/api/members/{MOMO}/channels/slack",
                    json={
                        "member": MOMO,
                        "create": True,
                        **_request(allow_conversations=["C0AAA", "C0BBB"], owner_id=OWNER),
                    },
                )
                assert put.status == 200, await put.json()
                before = _stored()
                put = await client.put(
                    f"/api/members/{MOMO}/channels/slack",
                    json={"member": MOMO, "entry": "slack-momo", "tokens": {}, **edit},
                )
                assert put.status == 200, await put.json()
                after = _stored()
        assert after["bots"][MOMO][field] == value
        # Nothing else moved: the other list, the owner id, the tokens, the command.
        for key in ("allow_senders", "allow_conversations", "owner_id"):
            if key != field:
                assert after["bots"][MOMO][key] == before["bots"][MOMO][key]
        assert after["env"] == before["env"] and after["command"] == before["command"]
