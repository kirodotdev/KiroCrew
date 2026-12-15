"""A file shared in a Slack Connect conversation reaches the agent, not a "no download URL" line.

Slack sends a file posted in a Slack Connect conversation as a bare reference: the
entry holds the file's id and ``"file_access": "check_file_info"`` and no name,
type or download URL, and the app is expected to call ``files.info`` for the rest.
The message route read only the entry itself, so the person's file was named
``unknown`` with no URL, never downloaded, and a voice memo among them was never
transcribed. These tests route whole messages through the real Slack message route
with a fake Slack client that answers ``files.info`` and serves the bytes.
"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from slack_sdk.errors import SlackApiError

from kiro_crew.config.loader import ACTIVATION_ALWAYS, KiroCrewConfig, MessagingConfig
from kiro_crew.slack import events as ev
from kiro_crew.slack.client import RealSlackClient

_PNG = b"\x89PNG\r\n\x1a\n\x00pixels"

#: The entry Slack sends for a file in a Slack Connect conversation.
_REFERENCE = {
    "id": "F123ABC456",
    "mode": "file_access",
    "file_access": "check_file_info",
    "created": 0,
    "timestamp": 0,
    "user": "",
}

_DETAILS = {
    "F123ABC456": {
        "id": "F123ABC456",
        "name": "notes.txt",
        "mimetype": "text/plain",
        "filetype": "txt",
        "size": 21,
        "url_private_download": "https://files.slack.com/files-pri/T1-F123ABC456/notes.txt",
    },
    "F777": {
        "id": "F777",
        "name": "photo.png",
        "mimetype": "image/png",
        "filetype": "png",
        "size": len(_PNG),
        "url_private_download": "https://files.slack.com/files-pri/T1-F777/photo.png",
    },
    "F888": {
        "id": "F888",
        "name": "memo.webm",
        "mimetype": "audio/webm",
        "filetype": "webm",
        "size": 9,
        "url_private_download": "https://files.slack.com/files-pri/T1-F888/memo.webm",
    },
}

_BODIES = {
    "notes.txt": b"the budget is final",
    "photo.png": _PNG,
    "memo.webm": b"webm-bytes",
}


def _orch() -> tuple[MagicMock, list[str]]:
    orch = MagicMock()
    orch._cfg = KiroCrewConfig(
        slack_channels={},
        slack_dm_activation=ACTIVATION_ALWAYS,
        messaging=MessagingConfig(use_transport=False),
    )
    orch.slack_command = "kirocrew"
    orch._owner_id = "U_OWNER"
    orch._allowed_users = {"U_OWNER"}
    orch._tracking_channels = set()
    orch._open_channels = set()
    orch._approval_mode = ""
    orch.channel_history = MagicMock()
    orch.channel_history._user_names = {}
    orch.sessions = AsyncMock()
    orch.sessions.enqueue = MagicMock(return_value=False)
    orch.sessions.is_busy = MagicMock(return_value=False)
    orch.sessions.is_cancelled = MagicMock(return_value=False)
    orch.sessions.has_session = MagicMock(return_value=False)
    orch.sessions.get_session_for_thread = MagicMock(return_value=None)
    orch.sessions.dequeue = MagicMock(return_value=None)
    orch.ctx_builder = None
    orch.cron_svc = None
    orch.conv_log = None
    orch.consolidator = None
    orch.subagent_mgr = None
    orch.task_runner = None
    orch.dashboard_state = None
    orch._handler_tasks = set()
    orch._session_tasks = {}
    orch._pending_queue = {}

    downloaded: list[str] = []
    slack = AsyncMock()
    slack.record_channel_team = MagicMock()
    slack.get_user_info = AsyncMock(return_value={})

    async def _file_info(file_id: str) -> dict:
        return dict(_DETAILS.get(file_id, {}))

    async def _download(url: str, dest: str) -> None:
        downloaded.append(url)
        name = url.rsplit("/", 1)[-1]
        with open(dest, "wb") as fh:
            fh.write(_BODIES[name])

    slack.file_info = AsyncMock(side_effect=_file_info)
    slack.download_file = AsyncMock(side_effect=_download)
    orch.slack = slack
    return orch, downloaded


async def _drain(orch: MagicMock) -> None:
    await asyncio.sleep(0)
    tasks = [t for t in (*orch._handler_tasks, *ev._bg_tasks) if not t.done()]
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)


async def _route(orch: MagicMock, files: list[dict], *, text: str = "") -> str:
    """Route one message carrying *files*; the prompt text the turn would get."""
    event = {
        "user": "U_OWNER",
        "channel": "D1",
        "text": text,
        "ts": "100.0",
        "team": "T1",
        "files": files,
    }
    with patch("kiro_crew.slack.events.is_allowed_user", return_value=True):
        with patch("kiro_crew.slack.events.stt_available", return_value=True):
            with patch(
                "kiro_crew.slack.events._transcribe_with_reaction",
                new_callable=AsyncMock,
                side_effect=lambda _slack, _ch, _ts, _orch, fs: [
                    f"transcript of {f['name']}"
                    for f in fs
                    if f.get("mimetype", "").startswith("audio/")
                ],
            ):
                with patch(
                    "kiro_crew.slack.events.handle_message", new_callable=AsyncMock
                ) as handle:
                    await ev._route_message(orch, event, ev.SeenCache())
                    await _drain(orch)
    handle.assert_awaited()
    return str(handle.await_args[0][3])


@pytest.mark.asyncio
async def test_a_text_file_shared_in_slack_connect_reaches_the_turn() -> None:
    orch, downloaded = _orch()

    body = await _route(orch, [dict(_REFERENCE)], text="please read this")

    assert downloaded == [_DETAILS["F123ABC456"]["url_private_download"]]
    assert "[File: notes.txt]" in body
    assert "the budget is final" in body
    assert "no download URL" not in body


@pytest.mark.asyncio
async def test_a_reference_beside_a_whole_entry_gives_both_files() -> None:
    orch, downloaded = _orch()
    whole = dict(_DETAILS["F777"])
    reference = dict(_REFERENCE, id="F123ABC456")

    body = await _route(orch, [whole, reference], text="two files")

    assert sorted(downloaded) == sorted(
        [whole["url_private_download"], _DETAILS["F123ABC456"]["url_private_download"]]
    )
    assert "the budget is final" in body
    assert "no download URL" not in body
    assert any(line.endswith(".png") for line in body.splitlines())


@pytest.mark.asyncio
async def test_a_whole_entry_never_asks_slack_for_its_details() -> None:
    orch, _downloaded = _orch()

    await _route(orch, [dict(_DETAILS["F777"])], text="a picture")

    orch.slack.file_info.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_voice_memo_shared_in_slack_connect_is_transcribed() -> None:
    orch, _downloaded = _orch()

    body = await _route(orch, [dict(_REFERENCE, id="F888")])

    assert "transcript of memo.webm" in body


@pytest.mark.asyncio
@pytest.mark.parametrize("error", ["file_not_found", "missing_scope"])
async def test_a_reference_slack_will_not_describe_still_reports_the_file(error: str) -> None:
    orch, downloaded = _orch()
    orch.slack.file_info = AsyncMock(
        side_effect=SlackApiError("refused", {"ok": False, "error": error})
    )

    body = await _route(orch, [dict(_REFERENCE)], text="please read this")

    assert downloaded == []
    assert "no download URL" in body


@pytest.mark.asyncio
async def test_the_real_client_reads_the_file_entry_from_files_info() -> None:
    web = MagicMock()
    web.files_info = AsyncMock(return_value={"ok": True, "file": dict(_DETAILS["F777"])})
    client = RealSlackClient("xoxb-not-a-real-token")
    client._web = web

    assert await client.file_info("F777") == _DETAILS["F777"]
    web.files_info.assert_awaited_once_with(file="F777")

    web.files_info = AsyncMock(return_value={"ok": True})
    assert await client.file_info("F777") == {}


@pytest.mark.asyncio
async def test_references_past_the_per_message_cap_are_not_looked_up() -> None:
    from kiro_crew.slack.files import _LIMITS, resolve_file_references

    cap = _LIMITS.max_attachments
    slack = AsyncMock()
    slack.file_info = AsyncMock(side_effect=lambda file_id: {"id": file_id, "name": "x"})
    references = [dict(_REFERENCE, id=f"F{i}") for i in range(cap + 2)]

    resolved = await resolve_file_references(slack, references)

    assert slack.file_info.await_count == cap
    assert [f.get("name") for f in resolved] == ["x"] * cap + [None, None]
