"""A relay Bot's Slack server shows no message before the gateway's workspace gate passed.

With ``slack.transport: relay`` the server keeps its own inbox and journal across a
restart. What it reads back from them waits, with every newer message, until the
gateway's door has answered an ``events.poll``: the door answers one only once its
workspace gate has passed. A message that waits is parked, never dropped.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import aiohttp
import anyio
import pytest
from slack_sdk.web import WebClient
from test_channel_host_slack_relay import TEAM, _entry, _event, _Relay

from kiro_crew.channel_host.slack_relay import NOT_ADMITTED, BotRelay
from kiro_crew.testing.wait import async_wait_until
from kirocrew_channel_kit.events import ChannelEvents, _SubParams
from kirocrew_channel_kit.inbox import Inbox
from kirocrew_channel_slack import relay_feed
from kirocrew_channel_slack.events import LIVE_META
from kirocrew_channel_slack.relay_feed import RelayFeed

ALLOW = {"momo": ["U0OWNER"]}
Poll = Callable[..., Awaitable[dict[str, Any]]]


async def _parked(inbox: Inbox) -> None:
    """Returns once one poll waits on *inbox*'s queue: the poll has run up to its wait."""
    await async_wait_until(lambda: inbox.changed.statistics().tasks_waiting == 1)


def _ids(page: dict[str, Any]) -> list[str]:
    return [e["data"]["message_id"] for e in page["events"]]


def _bare_feed(state: Path, start_seq: int = 0) -> RelayFeed:
    async def call(method: str, **body: Any) -> dict[str, Any]:
        raise AssertionError("not polled here")

    # Name lookups go to a closed loopback port, never to slack.com.
    web = WebClient(base_url="http://127.0.0.1:9/api/")
    feed = RelayFeed(call, web, "UBOT", state / "socket-journal.jsonl", start_seq, team_id=TEAM)
    feed._with_names = lambda message, **kw: message  # type: ignore[method-assign]
    return feed


async def _earlier_run(gateway: Path, state: Path) -> None:
    """What a run that stopped left behind: ``1.1`` in the server's inbox, ``2.2`` in its
    journal only (taken, the inbox not yet saved), both past the gateway's own journal."""
    relay = BotRelay([_entry("slack-momo", ["C0MOMO"])], gateway, client=_Relay)
    await relay.take("events_api", _event("C0MOMO", ts="1.1"), "C0MOMO")
    await relay.take("events_api", _event("C0MOMO", ts="2.2"), "C0MOMO")
    first, second = relay.journals["slack-momo"].rows
    state.mkdir()
    feed = _bare_feed(state)
    await asyncio.to_thread(feed.take_updates, [first])
    inbox = Inbox("slack", "default", feed.fetch, ALLOW, state / "inbox.json")
    run = asyncio.create_task(inbox.run())
    try:
        await async_wait_until(lambda: inbox.fetched == 1)
    finally:
        run.cancel()
        await asyncio.gather(run, return_exceptions=True)
    await asyncio.to_thread(feed.take_updates, [second])
    saved = json.loads((state / "inbox.json").read_bytes())
    assert saved["fetched"] == 1 and len(saved["pending"]) == 1


def _quick_feed(monkeypatch: pytest.MonkeyPatch, long_poll: bool = False) -> list[float]:
    """The feed's waits cut out: a retry at once and, unless *long_poll*, no long poll,
    so the feed asks the door again at once and a stop never waits one out. Returns
    the retry waits it asked for, one for each poll the door refused or did not answer."""
    retries: list[float] = []

    async def retry(seconds: float) -> None:
        retries.append(seconds)
        await asyncio.sleep(0)

    if not long_poll:
        monkeypatch.setattr(relay_feed, "POLL_WAIT_S", 0)
    monkeypatch.setattr(
        relay_feed, "anyio", SimpleNamespace(to_thread=anyio.to_thread, sleep=retry)
    )
    return retries


@contextlib.asynccontextmanager
async def _server(
    monkeypatch: pytest.MonkeyPatch, relay: BotRelay, state: Path
) -> AsyncIterator[tuple[Poll, Inbox]]:
    """The real server on *state*, started as the host starts it, behind *relay*'s door.

    Yields the events shim's poll, ``poll(cursor, wait_ms, name)``, and the server's inbox.
    """
    from kirocrew_channel_kit.posture import PostureGate
    from kirocrew_channel_slack import server

    built: list[Inbox] = []

    class Seen(Inbox):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, **kwargs)
            built.append(self)

    monkeypatch.setattr(server, "Inbox", Seen)
    monkeypatch.setattr(PostureGate, "admit_account", lambda self, ids: True)
    monkeypatch.setattr(PostureGate, "exit_when_account_revoked", lambda self: None)
    env = {
        "CHANNEL_REAL": "1",
        "CHANNEL_TYPE": "slack",
        **relay.env_for("slack-momo"),
        "CHANNEL_STATE_DIR": str(state),
        "CHANNEL_EVENT_KEYS": json.dumps({"ev": "momo"}),
        "CHANNEL_ALLOW_SENDERS": json.dumps(ALLOW),
    }
    # Off the loop: its auth.test is a blocking call to the door this loop serves.
    mcp = await asyncio.to_thread(server.create_server, env)
    shim = SimpleNamespace(headers={"authorization": "Bearer ev"})
    events = next(e for e in mcp._extensions if isinstance(e, ChannelEvents))

    async def poll(
        cursor: int = 0, wait_ms: int = 0, name: str = "message.received"
    ) -> dict[str, Any]:
        """One ``events/poll``, asked again until it has events or *wait_ms* passed,
        as the host's push stream waits; ``live`` lists each event's ``_meta`` mark."""
        end = asyncio.get_running_loop().time() + wait_ms / 1000
        params = _SubParams(name=name, cursor=str(cursor))
        while True:
            out = dict(await events._poll(shim, params))
            left = end - asyncio.get_running_loop().time()
            if out["events"] or left <= 0:
                break
            await events._source.wait(left)
        out["live"] = [e["_meta"][LIVE_META] for e in out["events"]]
        return out

    try:
        async with mcp.settings.lifespan(mcp):
            yield poll, built[0]
    except BaseExceptionGroup as group:
        # The lifespan's task group wraps what the test raised inside it: hand a
        # failed assertion back as itself.
        if len(group.exceptions) != 1:
            raise
        raise group.exceptions[0] from None


def _saved(state: Path) -> dict[str, Any]:
    return dict(json.loads((state / "inbox.json").read_bytes()))


@pytest.mark.asyncio
@pytest.mark.parametrize("initial", [None, False])
async def test_restored_rows_start_no_turn_before_the_workspace_gate_passed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, initial: bool | None
) -> None:
    """The issue's case: a restart with a backlog in the inbox, in the journal and at
    the gateway, while the gate has not run (None) or refuses the workspace (False)."""
    gateway, state = tmp_path / "gw", tmp_path / "state"
    await _earlier_run(gateway, state)
    retries = _quick_feed(monkeypatch)
    verdict: list[bool | None] = [initial]

    async def admitted(channel: str) -> bool | None:
        return verdict[0]

    # The gateway restarted too: its journal is read back, then one new message comes.
    relay = BotRelay([_entry("slack-momo", ["C0MOMO"])], gateway, client=_Relay, admitted=admitted)
    await relay.take("events_api", _event("C0MOMO", ts="3.3"), "C0MOMO")
    await relay.start()
    try:
        async with _server(monkeypatch, relay, state) as (poll, inbox):
            # The door refused two polls, and the journal's row reached the queue.
            await async_wait_until(lambda: len(retries) >= 2)
            await async_wait_until(lambda: _saved(state)["fetched"] == 2, off_loop=True)
            page = await poll()
            assert page["events"] == [] and page["cursor"] == "0" and page["hasMore"] is False
            assert (await poll(name="message.stop"))["events"] == []
            # Parked, not dropped: both are still in the state file.
            assert len(_saved(state)["pending"]) == 2
            # A poll that waits is answered when the gate passes, not before.
            waiting = asyncio.create_task(poll(wait_ms=60_000))
            await _parked(inbox)
            assert not waiting.done()
            verdict[0] = True
            page = await asyncio.wait_for(waiting, 30)
            assert _ids(page) == ["1.1", "2.2"] and page["live"] == [False, False]
            # Then the gateway's own row, taken in its current run.
            page = await poll(cursor=int(page["cursor"]), wait_ms=30_000)
            assert _ids(page) == ["3.3"] and page["live"] == [True]
    finally:
        await relay.stop()


@pytest.mark.asyncio
async def test_a_gate_that_is_slow_to_answer_holds_the_queue_until_it_does(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    gateway, state = tmp_path / "gw", tmp_path / "state"
    await _earlier_run(gateway, state)
    _quick_feed(monkeypatch)
    asked, answer = asyncio.Event(), asyncio.Event()

    async def admitted(channel: str) -> bool | None:
        asked.set()
        await answer.wait()
        return True

    relay = BotRelay([_entry("slack-momo", ["C0MOMO"])], gateway, client=_Relay, admitted=admitted)
    await relay.start()
    try:
        async with _server(monkeypatch, relay, state) as (poll, inbox):
            try:
                await asyncio.wait_for(asked.wait(), 30)
                await async_wait_until(lambda: _saved(state)["fetched"] == 2, off_loop=True)
                assert (await poll())["events"] == []
            finally:
                answer.set()
            assert _ids(await poll(wait_ms=30_000)) == ["1.1", "2.2"]
    finally:
        await relay.stop()


@pytest.mark.asyncio
async def test_a_verdict_that_turns_holds_the_queue_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    gateway, state = tmp_path / "gw", tmp_path / "state"
    await _earlier_run(gateway, state)
    _quick_feed(monkeypatch)
    verdict: list[bool | None] = [True]

    async def admitted(channel: str) -> bool | None:
        return verdict[0]

    relay = BotRelay([_entry("slack-momo", ["C0MOMO"])], gateway, client=_Relay, admitted=admitted)
    await relay.start()
    try:
        async with _server(monkeypatch, relay, state) as (poll, inbox):

            async def shown() -> list[str]:
                return _ids(await poll())

            async def is_held() -> bool:
                return await shown() == []

            async def is_shown() -> bool:
                return await shown() == ["1.1", "2.2"]

            # Not acked (cursor 0), so both stay in the queue for the next poll.
            await async_wait_until(is_shown)
            for turned in (False, None):
                verdict[0] = turned
                await async_wait_until(is_held)
                assert len(_saved(state)["pending"]) == 2
                verdict[0] = True
                await async_wait_until(is_shown)
    finally:
        await relay.stop()


@pytest.mark.asyncio
async def test_the_feed_reads_the_verdict_from_each_poll_s_answer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The door refuses, cannot be reached, answers, drops, answers again."""
    retries = _quick_feed(monkeypatch, long_poll=True)
    verdicts: list[bool] = []
    waits: list[float] = []
    parked, release = asyncio.Event(), asyncio.Event()
    script: list[Any] = [
        RuntimeError(f"slack events.poll: {NOT_ADMITTED}"),
        ConnectionRefusedError("the door is down"),
        {"ok": True, "updates": []},
        TimeoutError("no answer"),
        {"ok": True},
    ]

    async def call(method: str, **body: Any) -> dict[str, Any]:
        assert method == "events.poll"
        waits.append(body["timeout_s"])
        if not script:
            parked.set()
            await release.wait()
            return {"ok": True}
        step = script.pop(0)
        if isinstance(step, Exception):
            raise step
        return dict(step)

    web = WebClient(base_url="http://127.0.0.1:9/api/")
    feed = RelayFeed(call, web, "UBOT", tmp_path / "journal.jsonl", 0, admit=verdicts.append)
    pump = asyncio.create_task(feed.pump())
    try:
        await asyncio.wait_for(parked.wait(), 30)
        assert verdicts == [False, False, True, False, True]
        # No wait until the door has answered; a long poll only after a yes.
        long = relay_feed.POLL_WAIT_S
        assert long > 0 and waits == [0, 0, 0, long, 0, long]
        assert retries == [1.0, 1.0, 1.0]
    finally:
        pump.cancel()
        release.set()
        await asyncio.gather(pump, return_exceptions=True)


@pytest.mark.asyncio
async def test_a_server_that_claims_no_channel_is_never_answered(tmp_path: Path) -> None:
    """An empty conversation list claims nothing, so no gate can pass for that server."""
    asked: list[str] = []

    async def admitted(channel: str) -> bool | None:
        asked.append(channel)
        return True

    relay = BotRelay([_entry("slack-momo", [])], tmp_path, client=_Relay, admitted=admitted)
    await relay.start()
    try:
        headers = {"Authorization": f"Bearer {relay.keys['slack-momo']}"}
        async with aiohttp.ClientSession() as http:
            body = {"offset": 1, "timeout_s": 0}
            async with http.post(relay.url + "events.poll", json=body, headers=headers) as r:
                assert await r.json() == {"ok": False, "error": NOT_ADMITTED}
        assert asked == []
    finally:
        await relay.stop()


def _restored(tmp_path: Path, allow: dict[str, list[str]], **kw: Any) -> Inbox:
    async def no_fetch(offset: int) -> list[dict[str, Any]]:
        return []

    rows = [
        {
            "update_id": n,
            "message": {
                "user": "U0OWNER",
                "conversation": "C0MOMO",
                "message_id": f"{n}.0",
                "text": "hi",
                "ts": f"{n}.0",
                "kind": kind,
            },
        }
        for n, kind in ((1, "message"), (2, "stop"))
    ]
    first = Inbox("slack", "default", no_fetch, ALLOW, tmp_path / "inbox.json")
    first.events = [first._event(u) for u in rows]
    first.fetched = 2
    first._save()
    return Inbox("slack", "default", no_fetch, allow, tmp_path / "inbox.json", **kw)


@pytest.mark.asyncio
async def test_a_held_inbox_shows_nothing_and_keeps_every_event(tmp_path: Path) -> None:
    logs: list[tuple[str, dict[str, Any]]] = []
    inbox = _restored(tmp_path, ALLOW, held=True, log=lambda event, **kw: logs.append((event, kw)))
    saved = (tmp_path / "inbox.json").read_bytes()
    assert inbox.visible("momo", 0) == ([], 0) and inbox.stops("momo", 0) == []
    page = await inbox.poll("momo", 0, 0)
    assert (page["events"], page["cursor"], page["hasMore"]) == ([], "0", False)
    # A no is not news while held; the events stay as they were saved.
    inbox.admit(False)
    assert len(inbox.events) == 2 and (tmp_path / "inbox.json").read_bytes() == saved
    assert logs == []
    waiting = asyncio.create_task(inbox.poll("momo", 0, 60))
    await _parked(inbox)
    assert not waiting.done()
    inbox.admit(True)
    page = await asyncio.wait_for(waiting, 30)
    assert [e["cursor"] for e in page["events"]] == ["1", "2"]
    assert [e["cursor"] for e in inbox.stops("momo", 0)] == ["2"]
    inbox.admit(True)
    inbox.admit(False)
    assert inbox.visible("momo", 0) == ([], 0) and inbox.stops("momo", 0) == []
    assert logs == [("inbox_released", {"pending": 2}), ("inbox_held", {"pending": 2})]


@pytest.mark.asyncio
async def test_a_released_inbox_still_shows_a_bot_only_the_senders_it_lists(
    tmp_path: Path,
) -> None:
    """The gate adds a wait and takes no check away: an empty sender list hears no one."""
    inbox = _restored(tmp_path, {"momo": []}, held=True)
    inbox.admit(True)
    assert (await inbox.poll("momo", 0, 0))["events"] == []
    assert inbox.stops("momo", 0) == []


@pytest.mark.asyncio
async def test_socket_mode_s_inbox_is_not_held(tmp_path: Path) -> None:
    """Only the relay holds: any other inbox shows a restored event at once, as before."""
    inbox = _restored(tmp_path, ALLOW)
    assert inbox.held is False
    assert [e["cursor"] for e in (await inbox.poll("momo", 0, 0))["events"]] == ["1", "2"]


def test_only_a_relay_server_starts_with_its_inbox_held(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kirocrew_channel_kit.posture import PostureGate
    from kirocrew_channel_slack import server, socket_feed

    built: list[tuple[bool, Any]] = []

    class Seen(Inbox):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, **kwargs)
            built.append((self.held, self))

    def auth_test(self: WebClient, **_k: Any) -> Any:
        return SimpleNamespace(
            get={"user_id": "UBOT", "team_id": TEAM}.get, headers={"x-oauth-scopes": ""}
        )

    feeds: list[Any] = []

    class Feed(relay_feed.RelayFeed):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, **kwargs)
            feeds.append(self)

    monkeypatch.setattr(server, "Inbox", Seen)
    monkeypatch.setattr(relay_feed, "RelayFeed", Feed)
    monkeypatch.setattr(socket_feed, "SocketModeClient", lambda *a, **k: SimpleNamespace())
    monkeypatch.setattr(PostureGate, "admit_account", lambda self, ids: True)
    monkeypatch.setattr(PostureGate, "exit_when_account_revoked", lambda self: None)
    monkeypatch.setattr(WebClient, "auth_test", auth_test)
    real = {"CHANNEL_REAL": "1", "CHANNEL_TYPE": "slack"}
    door = {"CHANNEL_SLACK_RELAY_URL": "http://127.0.0.1:9/api/", "CHANNEL_SLACK_RELAY_KEY": "k"}
    server.create_server({**real, **door, "CHANNEL_STATE_DIR": str(tmp_path / "relay")})
    # The relay feed's verdict goes to that inbox.
    assert built[0][0] is True and feeds[0].admit == built[0][1].admit
    tokens = {"SLACK_BOT_TOKEN": "xoxb-own", "SLACK_APP_TOKEN": "xapp-own"}
    server.create_server({**real, **tokens, "CHANNEL_STATE_DIR": str(tmp_path / "socket")})
    server.create_server({"SLACK_API_BASE": "http://127.0.0.1:9/api/", "SLACK_BOT_TOKEN": "x"})
    assert [held for held, _inbox in built] == [True, False, False]
