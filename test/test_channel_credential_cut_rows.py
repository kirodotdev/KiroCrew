"""A channel message shortened on its way in is saved with no part of a credential.

Each test puts a credential across the point where one channel shortens an inbound
text, sends the message in at the channel's own entry point, lets the real code carry
it to the transcript row it saves, and reads that row the way a reader gets it:
redacted. Only the platform's API client, the model's session and (on Telegram and
Discord) the context builder are the tests' doubles.
``test_channel_credential_cut_text.py`` covers each cut on its own.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from chat_runner_coverage_helpers import _complete, _runner_state, _set_stream, _slot
from discord_helpers import _dispatcher as _discord_dispatcher
from slack_events_coverage_helpers import _make_orch
from slack_handler_helpers import FakeSessionManager
from telegram_helpers import _dispatcher as _telegram_dispatcher
from telegram_helpers import _drop_live_config_snapshot  # noqa: F401 -- autouse by import
from test_channel_host_owner_turn import (  # noqa: F401 -- the autouse fixture registers by import
    OWNER,
    _host_delivery,
    _message,
    _one_quick_turn,
    _turn_ended,
)
from test_interactions_shortcut import FakeOrch

from conftest import MockSlackClient
from kiro_crew.channel_host import deliver
from kiro_crew.config import live
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.context import ContextBuilder
from kiro_crew.dashboard import channel_slots
from kiro_crew.discord import transport_dispatch_interactions as dti
from kiro_crew.discord.client_gateway import DiscordInteraction, DiscordTargetMessage
from kiro_crew.discord.commands import MESSAGE_COMMAND_KEY
from kiro_crew.history import ConversationLog
from kiro_crew.security import redact
from kiro_crew.slack import events as ev
from kiro_crew.slack import events_block_text as ebt
from kiro_crew.slack import format as slack_format
from kiro_crew.slack import interactions
from kiro_crew.slack import interactions_modals as modals
from kiro_crew.telegram.client import TELEGRAM_MAX_TEXT, TelegramClient
from kiro_crew.telegram.transport import TelegramTransport
from kiro_crew.testing.synthetic_credentials import ALNUM, github_classic, synth
from kiro_crew.testing.wait import async_wait_until

_SECRET = github_classic()
#: How much of the credential the limit leaves on the kept side.
_KEPT = 24


def _across(limit: int, lead: str = "") -> str:
    """A text whose credential starts ``_KEPT`` characters before *limit*."""
    room = limit - _KEPT - len(lead)
    filler = ("word " * (room // 5 + 1))[: room - 1] + " "
    return lead + filler + _SECRET + " more words" * 200


def _clean(row: str) -> None:
    """*row* as its reader gets it holds no piece of the credential, from either end."""
    read = redact(row)
    assert "word" in read
    assert _SECRET[:10] not in read
    assert _SECRET[-10:] not in read


def _user_row(log: ConversationLog, key: str) -> str:
    [row] = [r for r in log.read_messages(key) if r.get("role") == "user"]
    return row["content"]


@pytest.mark.asyncio
async def test_a_telegram_reply_is_saved_with_no_part_of_a_credential(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    (tmp_path / "config.json").write_text("{}", encoding="utf-8")
    d, _cli, _sess = _telegram_dispatcher({7})
    live.reset_for_tests()
    live.watch().prime(KiroCrewConfig.load())
    log = ConversationLog(base_dir=tmp_path / "sessions")
    d.conv_log = log
    # The dashboard's live window is not the store read here.
    monkeypatch.setattr(channel_slots, "project_channel_turn_live", lambda *_a, **_k: None)
    person = {"id": 7, "is_bot": False, "first_name": "Ann", "username": "ann_dev"}
    update = {
        "message_id": 78,
        "date": 1_700_000_000,
        "chat": {"id": 7, "type": "private"},
        "from": person,
        "text": "what does this say",
        "reply_to_message": {
            "message_id": 77,
            "date": 1_700_000_000,
            "chat": {"id": 7, "type": "private"},
            "from": person,
            "text": _across(TELEGRAM_MAX_TEXT),
        },
    }
    transport = TelegramTransport(
        TelegramClient.__new__(TelegramClient), allowed_user_ids=[7], dispatch=d.handle_message
    )
    await transport.receive(TelegramClient._build_inbound(update))
    _clean(_user_row(log, d._session_key(("direct", "7"))))


@pytest.mark.asyncio
async def test_a_discord_quoted_message_is_saved_with_no_part_of_a_credential(
    tmp_path: Path,
) -> None:
    d, _cli, _sess = _discord_dispatcher({"u1"})
    log = ConversationLog(base_dir=tmp_path / "sessions")
    d.conv_log = log
    target = DiscordTargetMessage(
        message_id="9990001", author_id="4440001", text=_across(dti._QUOTE_MAX_CHARS)
    )
    await d.on_interaction(
        DiscordInteraction(
            interaction_id="i1",
            interaction_token="tok",
            channel_id="c1",
            user_id="u1",
            message_id="",
            guild_id="",
            kind=2,
            command_name=MESSAGE_COMMAND_KEY,
            command_type=3,
            target=target,
        )
    )
    _clean(_user_row(log, d.current_session_key("u1")))


@pytest.mark.asyncio
@pytest.mark.parametrize("field", ["text", "user_name"])
async def test_a_channel_host_message_is_saved_with_no_part_of_a_credential(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, field: str
) -> None:
    state, client = _runner_state(tmp_path)
    slot = _slot()
    _set_stream(client, [_complete()])
    limit = deliver._TEXT_MAX if field == "text" else deliver.NAME_MAX
    async with _host_delivery(monkeypatch, tmp_path, state, slot) as host_deliver:
        assert await host_deliver(_message(OWNER, **{field: _across(limit)})) is True
        await _turn_ended(slot)
    [row] = [m for m in slot.messages if m.get("role") == "user"]
    _clean(row["content"])


def _saved_user_rows(base: Path) -> list[str]:
    """Every user row any transcript under *base* holds. A last line with no end is still
    being written, on another thread."""
    rows = []
    for path in sorted(base.rglob("*.jsonl")):
        for line in path.read_text(encoding="utf-8").splitlines(keepends=True):
            if not line.endswith("\n"):
                continue
            row = json.loads(line)
            if row.get("role") == "user":
                rows.append(row["content"])
    return rows


async def _the_saved_user_row(base: Path) -> str:
    """The one user row the Slack turn, run as a task of its own, saves under *base*."""
    await async_wait_until(
        lambda: _saved_user_rows(base), describe=lambda: f"no user row under {base}"
    )
    [row] = _saved_user_rows(base)
    return row


#: Other credentials ahead of the cut. Redacted, each is 16 characters shorter, so the
#: part a plain cut at 3000 leaves falls inside the 2500 the modal keeps.
_OTHER_KEYS = " ".join(github_classic(seed=n) for n in range(2, 40)) + " "


def _slack_orch(tmp_path: Path) -> Any:

    orch = FakeOrch(callback="fwd")
    orch.slack = MockSlackClient()
    orch.sessions = FakeSessionManager()
    orch.ctx_builder = ContextBuilder()
    orch.conv_log = ConversationLog(base_dir=tmp_path / "sessions")
    orch.cron_svc = orch.consolidator = orch.subagent_mgr = orch.task_runner = None
    return orch


@pytest.mark.asyncio
async def test_a_forwarded_slack_message_is_saved_with_no_part_of_a_credential(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    orch = _slack_orch(tmp_path)
    monkeypatch.setattr(interactions, "_orch", orch)
    monkeypatch.setattr(interactions, "is_allowed_user", lambda _u: True)
    opened: list[dict] = []

    async def _views_open(_trigger: str, view: dict) -> None:
        opened.append(view)

    orch.slack.views_open = _views_open
    await modals._handle_message_shortcut(
        {
            "callback_id": "fwd",
            "trigger_id": "t1",
            "user": {"id": "U1"},
            "channel": {"id": "C1"},
            "message": {"text": _across(3000, _OTHER_KEYS), "ts": "1.2", "user": "U2"},
        }
    )
    [view] = opened
    await modals._handle_shortcut_submission(
        {
            "user": {"id": "U1"},
            "team": {"id": "T1"},
            "view": {
                "callback_id": "fwd",
                "private_metadata": view["private_metadata"],
                "state": {"values": {}},
            },
        }
    )
    _clean(await _the_saved_user_row(tmp_path / "sessions"))


@pytest.mark.asyncio
async def test_a_trusted_slack_bots_attachment_is_saved_with_no_part_of_a_credential(
    tmp_path: Path,
) -> None:

    orch = _make_orch()
    orch._cfg.slack.trusted_bot_ids = {"B_TRUSTED"}
    orch.slack = MockSlackClient()
    orch.sessions = FakeSessionManager()
    orch.ctx_builder = ContextBuilder()
    orch.conv_log = ConversationLog(base_dir=tmp_path / "sessions")
    event = {
        "type": "message",
        "subtype": "bot_message",
        "bot_id": "B_TRUSTED",
        "channel": "D1",
        "channel_type": "im",
        "ts": "171.1",
        "team": "T1",
        "text": "",
        "attachments": [{"fallback": _across(ebt._MAX_RECOVERED_TEXT_CHARS)}],
    }
    await ev._route_message(orch, event, ev.SeenCache(), from_trusted_bot=True)
    _clean(await _the_saved_user_row(tmp_path / "sessions"))


@pytest.mark.asyncio
async def test_a_forwarded_slack_files_name_is_saved_with_no_part_of_a_credential(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ev, "is_allowed_user", lambda _u: True)
    orch = _make_orch()
    orch.slack = MockSlackClient()
    orch.sessions = FakeSessionManager()
    orch.ctx_builder = ContextBuilder()
    orch.conv_log = ConversationLog(base_dir=tmp_path / "sessions")
    name = _across(slack_format._MAX_FILE_FIELD_CHARS)
    event = {
        "type": "message",
        "user": "U_OWNER",
        "channel": "D1",
        "channel_type": "im",
        "ts": "172.1",
        "team": "T1",
        "text": "",
        "attachments": [{"is_share": True, "files": [{"name": name}]}],
    }
    await ev._route_message(orch, event, ev.SeenCache())
    row = await _the_saved_user_row(tmp_path / "sessions")
    assert "[file 1/1] name=word" in row
    _clean(row)


_KEY_BEGIN = "-----BEGIN RSA " "PRIVATE KEY-----"
_KEY_END = "-----END RSA " "PRIVATE KEY-----"
#: About the size of an 8192-bit RSA private key.
_KEY_BODY = "\n".join(synth(64, ALNUM, seed) for seed in range(100))


def _lead(length: int) -> str:
    return ("word " * (length // 5 + 1))[: length - 1] + " "


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "text",
    [
        _lead(ebt._MAX_RECOVERED_TEXT_CHARS - 24) + github_classic() + " more" * 3000,
        _lead(ebt._MAX_RECOVERED_TEXT_CHARS - 200)
        + f"{_KEY_BEGIN}\n{_KEY_BODY}\n{_KEY_END}"
        + " more" * 3000,
        _lead(ebt._MAX_RECOVERED_TEXT_CHARS - 200) + f"{_KEY_BEGIN}\n{_KEY_BODY * 2}",
        # Earlier credentials shrink when redacted, so a cut on the redacted text
        # would reach a credential this far past the budget.
        (github_classic(seed=5) + " word ") * 500
        + _lead(ebt._MAX_RECOVERED_TEXT_CHARS + 8192 - 24 - 46 * 500)
        + github_classic()
        + " more" * 3000,
    ],
    ids=["token", "long_key", "key_with_no_end", "after_many"],
)
async def test_a_slack_bots_block_text_is_saved_with_no_part_of_a_credential(
    tmp_path: Path, text: str
) -> None:
    orch = _make_orch()
    orch._cfg.slack.trusted_bot_ids = {"B_TRUSTED"}
    orch.slack = MockSlackClient()
    orch.sessions = FakeSessionManager()
    orch.ctx_builder = ContextBuilder()
    orch.conv_log = ConversationLog(base_dir=tmp_path / "sessions")
    section = {"type": "section", "text": {"type": "mrkdwn", "text": text}}
    event = {
        "type": "message",
        "subtype": "bot_message",
        "bot_id": "B_TRUSTED",
        "channel": "D1",
        "channel_type": "im",
        "ts": "173.1",
        "team": "T1",
        "text": "",
        "attachments": [{"blocks": [section]}],
    }
    await ev._route_message(orch, event, ev.SeenCache(), from_trusted_bot=True)
    row = await _the_saved_user_row(tmp_path / "sessions")
    read = redact(row)
    assert "word " in read
    for secret in (github_classic(), _KEY_BODY):
        assert secret[:10] not in read
        assert secret[-10:] not in read
    for line in _KEY_BODY.splitlines():
        assert line[:12] not in read
