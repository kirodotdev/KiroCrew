"""Discord DM: words typed mid-turn wait behind the person's own queued entry.

A file always takes the queue path on Discord (``_session/steer`` carries text only).
A question typed right after it must queue behind it, not steer into the running turn,
so the drain answers the file and the words in one turn, in the order sent; the same
holds behind a ``!queue`` message. With nothing queued, an explicit ``!steer``, a
second file, a server thread or a ``unified`` key (whose queue can hold other people's
messages) decide as before.
"""

from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import AsyncMock

import pytest
from discord_helpers import _drop_live_config_snapshot  # noqa: F401
from discord_helpers import FakeProvider, _dispatcher, _Ev

from kiro_crew.acp.types import EVENT_COMPLETE, EVENT_TEXT_CHUNK
from kiro_crew.discord.transport import DiscordInboundMessage
from kiro_crew.messaging import auto_title
from kiro_crew.messaging.link import DM_SCOPE_UNIFIED
from kiro_crew.testing.wait import await_until

_URL = "https://cdn.discordapp.com/attachments/1/2/screenshot.png"
_PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
_FILE = {"filename": "screenshot.png", "content_type": "image/png", "size": len(_PNG), "url": _URL}
_QUESTION = "what's wrong in this screenshot?"


def _msg(text: str, mid: str, *, file: bool = False, thread: str | None = None) -> Any:
    return DiscordInboundMessage(
        channel_type="discord",
        user_id="u1",
        conversation_id=thread or "c1",
        text=text,
        thread_id=thread,
        message_id=mid,
        attachments=[dict(_FILE)] if file else [],
    )


def _run(monkeypatch: Any, sends: list[tuple[str, bool]], *, drain: bool = False, **kw: Any):
    """Hold a first turn open, send each ``(text, has_file)`` into it, then end it.

    Returns the provider, the client, the queued ``(text, file count)`` entries and
    every prompt the provider received.
    """
    monkeypatch.setattr(auto_title, "try_claim", lambda _key: False)
    thread = kw.pop("thread", None)
    d, cli, sess = _dispatcher({"u1"}, **kw)
    cli.attachment_bodies[_URL] = _PNG
    provider = sess._gp = FakeProvider()
    started, finish = asyncio.Event(), asyncio.Event()
    prompts: list[str] = []

    async def _held(message: str) -> Any:
        prompts.append(message)
        provider.active_turn = True
        started.set()
        await finish.wait()
        yield _Ev(EVENT_TEXT_CHUNK, text="ok")
        provider.active_turn = False
        yield _Ev(EVENT_COMPLETE, stop_reason="end_turn")

    async def _acquire(key: str, **_kw: Any) -> Any:
        sess._busy = True
        return provider, True, False

    def _release(key: str) -> None:
        sess._busy = False

    provider.stream = _held  # type: ignore[method-assign]
    sess.get_or_create = _acquire  # type: ignore[method-assign]
    sess.release = _release  # type: ignore[method-assign]
    if not drain:
        d._drain_queue = AsyncMock()  # type: ignore[method-assign]

    async def _go() -> None:
        first = _msg("refactor the parser", "m1", thread=thread)
        turn = asyncio.create_task(d.handle_message(first))
        await await_until(started, what="the first turn streaming")
        for i, (text, file) in enumerate(sends, start=2):
            await d.handle_message(_msg(text, f"m{i}", file=file, thread=thread))
        finish.set()
        await await_until(turn, what="the first turn and any drain ending")

    asyncio.run(_go())
    queued = [(t, len(q.get("attachments") or [])) for _ts, t, q in sess.queued]
    return provider, cli, queued, prompts


@pytest.mark.parametrize(
    ("first", "follow_up", "queued_first"),
    [
        (("", True), _QUESTION, ("", 1)),
        (("!queue update the changelog", False), "and bump it", ("update the changelog", 0)),
    ],
    ids=["after-a-file", "after-a-queue-message"],
)
def test_a_dm_follow_up_queues_behind_the_earlier_entry(
    monkeypatch: Any, first: tuple[str, bool], follow_up: str, queued_first: tuple[str, int]
) -> None:
    provider, cli, queued, _prompts = _run(monkeypatch, [first, (follow_up, False)])

    # On main the follow-up was steered into the running turn with the steer ack,
    # ahead of the entry it refers to.
    assert provider.steered == []
    assert cli.reactions == []
    assert queued == [queued_first, (follow_up, 0)]


def test_the_drain_answers_the_file_and_the_words_in_one_turn(monkeypatch: Any) -> None:
    provider, cli, _queued, prompts = _run(
        monkeypatch, [("", True), (_QUESTION, False)], drain=True
    )

    assert len(prompts) == 2
    assert _QUESTION in prompts[1] and "[Image " in prompts[1]
    assert provider.steered == []
    assert cli.attachment_downloads == [_URL]


_THREAD = {"allowed_threads": {"t1"}, "thread": "t1"}


@pytest.mark.parametrize(
    ("sends", "steered", "queued", "kw"),
    [
        ([("keep the tests green", False)], ["keep the tests green"], [], {}),
        ([("", True), ("!steer stop now", False)], ["stop now"], [("", 1)], {}),
        ([("", True), ("and this one", True)], [], [("", 1), ("and this one", 1)], {}),
        ([("", True), (_QUESTION, False)], [_QUESTION], [("", 1)], _THREAD),
        ([("", True), (_QUESTION, False)], [_QUESTION], [("", 1)], {"dm_scope": DM_SCOPE_UNIFIED}),
    ],
    ids=["nothing-queued", "explicit-steer", "second-file", "server-thread", "unified-key"],
)
def test_other_kinds_decide_as_before(
    monkeypatch: Any, sends: list, steered: list, queued: list, kw: dict
) -> None:
    provider, _cli, got, _prompts = _run(monkeypatch, sends, **dict(kw))

    assert provider.steered == steered
    assert got == queued
