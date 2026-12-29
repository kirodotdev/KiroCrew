"""A file message and a text sent just after it reach the agent in the order they were sent.

Webex scans an uploaded file before it serves it, and the download waits for the scan,
so the file message spends seconds in ingestion. A person who sends a file and then
types "summarize it" must not have the text start its own turn first: the session is
free while the file downloads, so the text finds it idle, runs alone, and the file
arrives after the answer. The shared pipeline takes the session first and runs a
channel's attachment fetch afterwards (``prepare``), which is how Discord and Telegram
keep this order.
"""

from __future__ import annotations

import asyncio
from dataclasses import replace
from types import SimpleNamespace
from unittest import mock

import pytest
from webex_dispatch_helpers import (
    _EMAIL,
    FakeClient,
    FakeCtx,
    FakeProvider,
    FakeSessions,
    _cfg_group,
    _dispatcher,
    _inbound,
)

from kiro_crew.acp.types import EVENT_COMPLETE, AcpEvent
from kiro_crew.messaging.queue_drain import reset_drains
from kiro_crew.testing.wait import async_wait_until, await_until, finished
from kiro_crew.webex import transport_dispatch as webex_dispatch
from kiro_crew.webex.client import WebexInbound


@pytest.mark.asyncio
@pytest.mark.parametrize("follow_up", ["summarize it", "总结一下 🙂"])
async def test_a_text_sent_after_a_file_does_not_start_a_turn_before_the_file(
    monkeypatch: pytest.MonkeyPatch, follow_up: str
) -> None:
    started = asyncio.Event()
    scan_done = asyncio.Event()
    prompts: list[str] = []

    async def _ingest(_client, _inbound):
        started.set()
        await await_until(scan_done, what="the file's scan to finish")
        return SimpleNamespace(temp_paths=[], image_paths=[])

    async def _turn(turn, *, sessions, ctx_builder):
        # What the real pipeline does: take the session, run the channel's fetch
        # once the session exists, then send the prompt.
        sessions._busy = True
        try:
            prompt = turn.user_text
            prepare = getattr(turn, "prepare", None)
            if prepare is not None:
                prompt = await prepare(None, prompt)
            prompts.append(prompt)
        finally:
            sessions._busy = False

    monkeypatch.setattr(webex_dispatch, "process_webex_attachments", _ingest)
    monkeypatch.setattr(
        webex_dispatch, "append_attachment_context", lambda body, _i: f"{body} [file]"
    )
    provider = FakeProvider([AcpEvent(kind=EVENT_COMPLETE)])
    # The file's turn holds the session but has not sent its prompt yet, so there
    # is no reply in progress to fold a text into: the text is queued.
    provider.active_turn = False
    sessions = FakeSessions(provider)
    d = _dispatcher(sessions, FakeCtx(), FakeClient())

    try:
        with mock.patch("kiro_crew.webex.transport_dispatch.drive_turn", _turn):
            file_message = asyncio.create_task(
                d.handle_message(
                    replace(_inbound("here is the report"), file_urls=("https://x/f",))
                )
            )
            await await_until(started, what="the file fetch to start")
            text_message = asyncio.create_task(d.handle_message(_inbound(follow_up)))
            await async_wait_until(lambda: text_message.done() or bool(prompts))
            scan_done.set()
            await await_until(
                asyncio.gather(file_message, text_message), what="both messages to finish"
            )
    finally:
        # The queued text schedules a process-wide retry of the drain.
        reset_drains()

    assert prompts == ["here is the report [file]", follow_up]
    assert provider.steered == []


@pytest.mark.asyncio
async def test_a_second_attempt_reuses_the_files_it_fetched(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The pipeline replays a turn once after a transient compaction failure."""
    fetches: list[str] = []
    prompts: list[str] = []

    async def _ingest(_client, _inbound):
        fetches.append("fetch")
        return SimpleNamespace(temp_paths=[], image_paths=[])

    async def _turn(turn, *, sessions, ctx_builder):
        for _attempt in range(2):
            prompts.append(await turn.prepare(None, turn.user_text))

    monkeypatch.setattr(webex_dispatch, "process_webex_attachments", _ingest)
    monkeypatch.setattr(
        webex_dispatch, "append_attachment_context", lambda body, _i: f"{body} [file]"
    )
    sessions = FakeSessions(FakeProvider([AcpEvent(kind=EVENT_COMPLETE)]))
    d = _dispatcher(sessions, FakeCtx(), FakeClient())

    with mock.patch("kiro_crew.webex.transport_dispatch.drive_turn", _turn):
        await finished(
            d.handle_message(replace(_inbound("here is the report"), file_urls=("https://x/f",))),
            "the file message",
        )

    assert fetches == ["fetch"]
    assert prompts == ["here is the report [file]"] * 2


@pytest.mark.asyncio
@pytest.mark.parametrize("room_type", ["group", "direct"])
async def test_a_stop_during_the_file_fetch_sends_no_prompt(
    monkeypatch: pytest.MonkeyPatch, room_type: str
) -> None:
    """A Stop sent while the file downloads ends the turn before any prompt."""
    started = asyncio.Event()
    scan_done = asyncio.Event()
    fetches: list[str] = []

    async def _ingest(_client, _inbound):
        fetches.append("fetch")
        started.set()
        await await_until(scan_done, what="the file's scan to finish")
        return SimpleNamespace(temp_paths=[], image_paths=[])

    monkeypatch.setattr(webex_dispatch, "process_webex_attachments", _ingest)
    monkeypatch.setattr(
        webex_dispatch, "append_attachment_context", lambda body, _i: f"{body} [file]"
    )
    prompts: list[str] = []
    provider = FakeProvider([AcpEvent(kind=EVENT_COMPLETE)])
    real_stream = provider.stream

    def _stream(message: str, **kw):
        prompts.append(message)
        return real_stream(message)

    provider.stream = _stream
    sessions = FakeSessions(provider)
    stops = [0]
    sessions.stop_generation = lambda _key: stops[0]
    sessions.note_stop = lambda _key: stops.__setitem__(0, stops[0] + 1)
    client = FakeClient()
    d = _dispatcher(sessions, FakeCtx(), client, cfg=_cfg_group())

    def _message(text: str, **kw) -> WebexInbound:
        return WebexInbound(
            person_email=_EMAIL, room_id="SPACE1", text=text, room_type=room_type, **kw
        )

    file_message = asyncio.create_task(
        d.handle_message(_message("here is the report", file_urls=("https://x/f",)))
    )
    await await_until(started, what="the file fetch to start")
    await finished(d.handle_message(_message("/stop")), "the /stop message")
    scan_done.set()
    await await_until(file_message, what="the file message to finish")

    assert stops[0] == 1, "the Stop was recorded"
    assert fetches == ["fetch"]
    assert prompts == [], "the stopped message must not reach the agent"
    assert sessions.successes == []
