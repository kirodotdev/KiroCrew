"""The Slack server's real SEP-3415 answers over HTTP, and the host's events shim on them.

The server is the real one (``create_server``) on loopback HTTP, with the fake Slack
(``scripts/channel_slack/fake_slack.py``) as its Slack and a secret it vouches under,
as a start the host made hands it. Answers are checked against the pinned schema
(``test/fixtures/mcp_events_schema/``); the host side is the real
:class:`~kiro_crew.channel_host.shim.EventsShim` over its own HTTP client.
"""

from __future__ import annotations

import asyncio
import json
import secrets
import sys
import threading
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
import jsonschema
import pytest

from kiro_crew.channel_host import shim
from kiro_crew.channel_host.auto_detect import advertises_events
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, async_wait_until, wait_until
from kirocrew_channel_slack.events import LIVE_META, WORKSPACE_META
from kirocrew_channel_slack.server import create_server

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts" / "channel_slack"))
from fake_slack import TEAM, FakeSlack, serve  # noqa: E402

pytestmark = pytest.mark.xdist_group("slack_events_server")

SCHEMA = json.loads(
    (Path(__file__).parents[1] / "fixtures" / "mcp_events_schema" / "schema.json").read_text(
        encoding="utf-8"
    )
)
MODERN = "2026-07-28"
ENVELOPE = {
    "io.modelcontextprotocol/protocolVersion": MODERN,
    "io.modelcontextprotocol/clientCapabilities": {
        "extensions": {"io.modelcontextprotocol/events": {}}
    },
    "io.modelcontextprotocol/clientInfo": {"name": "test", "version": "1"},
}
SECRET = secrets.token_bytes(shim.SECRET_BYTES)


def _check(value: Any, name: str) -> None:
    jsonschema.validate(value, {"$ref": f"#/$defs/{name}", "$defs": SCHEMA["$defs"]})


@dataclass
class Running:
    fake: FakeSlack
    url: str
    inbox: Any


def _serve(mcp: Any) -> tuple[Any, threading.Thread, str]:
    """*mcp* on a loopback port of its own, in a thread with its own loop."""
    import uvicorn

    app = mcp.streamable_http_app(host="127.0.0.1")
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=0, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    wait_until(lambda: server.started, describe=lambda: "server did not start")
    port = server.servers[0].sockets[0].getsockname()[1]
    return server, thread, f"http://127.0.0.1:{port}/mcp"


@pytest.fixture
def slack(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Running]:
    from kirocrew_channel_slack import server as slack_server

    fake = FakeSlack("xoxb-fake")
    # A short hold on the fake's stand-in for Socket Mode, so the server stops at once.
    monkeypatch.setattr(fake, "poll", lambda offset, timeout: FakeSlack.poll(fake, offset, 0.2))
    srv = serve(fake)
    built: list[Any] = []

    class Seen(slack_server.Inbox):  # type: ignore[name-defined]
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, **kwargs)
            built.append(self)

    monkeypatch.setattr(slack_server, "Inbox", Seen)
    mcp = create_server(
        {
            "SLACK_API_BASE": fake.base + "/api/",
            "SLACK_BOT_TOKEN": "xoxb-fake",
            "SLACK_BOT_USER_ID": "UBOT",
            "CHANNEL_STATE_DIR": str(tmp_path / "state"),
            "CHANNEL_ACTION_KEYS": json.dumps({"act": "momo"}),
            "CHANNEL_EVENT_KEYS": json.dumps({"ev": "momo"}),
            "CHANNEL_ALLOW_SENDERS": json.dumps({"momo": ["alice"]}),
        },
        SECRET,
    )
    server, thread, url = _serve(mcp)
    try:
        yield Running(fake, url, built[0])
    finally:
        from sse_starlette.sse import AppStatus

        # What uvicorn's signal handler records, which an open stream reads to end.
        monkeypatch.setattr(AppStatus, "should_exit", True)
        server.should_exit = True
        thread.join(FALLBACK_TIMEOUT_SECS)
        srv.shutdown()
        srv.server_close()


def _headers(key: str, method: str, params: dict[str, Any]) -> dict[str, str]:
    headers = {
        "Authorization": f"Bearer {key}",
        "Accept": "application/json, text/event-stream",
        "Content-Type": "application/json",
        "MCP-Protocol-Version": MODERN,
        "Mcp-Method": method,
    }
    if "name" in params:
        headers["Mcp-Name"] = str(params["name"])
    return headers


def _body(method: str, params: dict[str, Any]) -> dict[str, Any]:
    meta = {**(params.get("_meta") or {}), **ENVELOPE}
    return {"jsonrpc": "2.0", "id": 7, "method": method, "params": {**params, "_meta": meta}}


def _modern(url: str, key: str, method: str, params: dict[str, Any]) -> dict[str, Any]:
    r = httpx.post(
        url,
        json=_body(method, params),
        headers=_headers(key, method, params),
        timeout=FALLBACK_TIMEOUT_SECS,
    )
    if r.headers.get("content-type", "").startswith("application/json"):
        return dict(r.json())
    for line in r.text.splitlines():
        if line.startswith("data:"):
            return dict(json.loads(line[5:]))
    raise AssertionError(r.text[:200])


def _stream(url: str, params: dict[str, Any], until: Any) -> list[dict[str, Any]]:
    got: list[dict[str, Any]] = []
    with httpx.stream(
        "POST",
        url,
        json=_body("events/stream", params),
        headers=_headers("ev", "events/stream", params),
        timeout=FALLBACK_TIMEOUT_SECS,
    ) as r:
        for line in r.iter_lines():
            if line.startswith("data:"):
                got.append(json.loads(line[5:]))
                if until(got) or "id" in got[-1]:
                    break
    return got


def _human(run: Running, text: str, thread: str | None = None, user: str = "alice") -> None:
    run.fake.post("C1", user, text, thread)


def _queued(run: Running, n: int) -> None:
    wait_until(lambda: len(run.inbox.events) >= n, describe=lambda: "not queued")


async def _queued_async(run: Running, n: int) -> None:
    await async_wait_until(lambda: len(run.inbox.events) >= n)


def test_only_the_events_key_is_offered_the_extension(slack: Running) -> None:
    def caps(key: str) -> dict[str, Any]:
        return dict(_modern(slack.url, key, "server/discover", {})["result"]["capabilities"])

    assert advertises_events(caps("ev"))
    for key in ("act", "nobody"):
        assert not advertises_events(caps(key))
        for method, params in (
            ("events/list", {}),
            ("events/poll", {"name": "message.received", "cursor": "0"}),
            ("events/poll", {"name": "message.stop", "cursor": "0"}),
            ("events/stream", {"name": "message.received", "cursor": "0"}),
        ):
            answer = _modern(slack.url, key, method, params)
            assert answer["error"]["code"] == -32024, (key, method, answer)
            _check(answer["error"], "ForbiddenError")


def test_events_list_names_the_message_and_the_stop_query(slack: Running) -> None:
    answer = _modern(slack.url, "ev", "events/list", {})
    _check(answer, "ListEventsResultResponse")
    types = {t["name"]: t for t in answer["result"]["events"]}
    assert types["message.received"]["delivery"] == ["poll", "push"]
    # The Stop side query is asked while a message is held: by poll only.
    assert types["message.stop"]["delivery"] == ["poll"]
    for t in types.values():
        assert t["inputSchema"]["additionalProperties"] is False
        jsonschema.Draft202012Validator.check_schema(t["payloadSchema"])
    assert "events_poll" not in json.dumps(answer)
    stream = _modern(slack.url, "ev", "events/stream", {"name": "message.stop", "cursor": "0"})
    assert stream["error"]["code"] == -32026
    _check(stream["error"], "UnsupportedError")


def test_a_poll_carries_live_and_workspace_in_meta_and_a_mac_for_a_nonce(
    slack: Running,
) -> None:
    _human(slack, "hello")
    _queued(slack, 1)
    payload = {
        t["name"]: t["payloadSchema"]
        for t in _modern(slack.url, "ev", "events/list", {})["result"]["events"]
    }
    nonce = secrets.token_hex(16)
    params = {"name": "message.received", "cursor": "0", "_meta": {shim.NONCE_META: nonce}}
    answer = _modern(slack.url, "ev", "events/poll", params)
    _check(answer, "PollEventsResultResponse")
    result = answer["result"]
    (event,) = result["events"]
    jsonschema.validate(event["data"], payload["message.received"])
    assert event["_meta"][LIVE_META] is True and event["_meta"][WORKSPACE_META] == TEAM
    assert "live" not in event["data"] and "workspace" not in event["data"]
    mac = result["_meta"][shim.MAC_META]
    assert mac == shim.frame_mac(SECRET, nonce, 0, "events/poll", result)
    # No nonce, no MAC: nothing in the answer is vouched for.
    plain = _modern(slack.url, "ev", "events/poll", {"name": "message.received", "cursor": "0"})
    assert shim.MAC_META not in (plain["result"].get("_meta") or {})


def test_every_stream_frame_carries_a_mac_over_its_number(slack: Running) -> None:
    _human(slack, "one")
    _human(slack, "two")
    _queued(slack, 2)
    nonce = secrets.token_hex(16)
    params = {
        "name": "message.received",
        "cursor": "0",
        "heartbeatMs": 1_000,
        "_meta": {shim.NONCE_META: nonce},
    }
    got = _stream(
        slack.url,
        params,
        lambda m: any(x.get("method") == "notifications/events/heartbeat" for x in m),
    )
    active, one, two, beat = got
    _check(active, "EventsActiveNotification")
    _check(one, "EventNotification")
    _check(beat, "EventsHeartbeatNotification")
    for n, frame in enumerate(got, 1):
        meta = frame["params"]["_meta"]
        assert meta[shim.MAC_META] == shim.frame_mac(
            SECRET, nonce, n, frame["method"], frame["params"]
        )
        # Its number is in the MAC: the same frame in another place fails.
        assert meta[shim.MAC_META] != shim.frame_mac(
            SECRET, nonce, n + 1, frame["method"], frame["params"]
        )
    assert [f["params"]["data"]["text"] for f in (one, two)] == ["one", "two"]
    # A Stop pressed live is not marked live on the message stream either.
    slack.fake.stop("C1", "alice", "1.0")
    await_stop = _stream(
        slack.url,
        {**params, "cursor": two["params"]["cursor"]},
        lambda m: any(x.get("method") == "notifications/events/event" for x in m),
    )
    stop = next(f for f in await_stop if f.get("method") == "notifications/events/event")
    assert stop["params"]["data"]["kind"] == "stop"
    assert stop["params"]["_meta"][LIVE_META] is False
    # One read of the queue brought both: one page.
    assert one["params"]["_meta"][shim.READ_META] == two["params"]["_meta"][shim.READ_META]
    assert one["params"]["_meta"][LIVE_META] is True


def test_the_stop_query_returns_stop_presses_and_acks_nothing(slack: Running) -> None:
    _human(slack, "work on this")
    _queued(slack, 1)
    slack.fake.stop("C1", "alice", "1.0")
    slack.fake.stop("C1", "mallory", "1.0")  # a sender the bot does not hear
    _queued(slack, 2)
    before = (dict(slack.inbox.acked), [e["eventId"] for e in slack.inbox.events])
    last = slack.inbox.events[-1]["cursor"]
    for cursor in ("0", last):
        answer = _modern(slack.url, "ev", "events/poll", {"name": "message.stop", "cursor": cursor})
        _check(answer, "PollEventsResultResponse")
        result = answer["result"]
        if cursor == "0":
            (stop,) = result["events"]
            assert stop["name"] == "message.stop" and stop["data"]["kind"] == "stop"
            assert stop["_meta"][LIVE_META] is False  # a Stop is never the owner's
            assert result["cursor"] == last
        else:
            assert result["events"] == [] and result["cursor"] == last
    # Nothing left the queue and no floor moved, even for a cursor past the message.
    assert (dict(slack.inbox.acked), [e["eventId"] for e in slack.inbox.events]) == before


def _host_shim(
    run: Running,
    tmp_path: Path,
    deliver: shim.Deliver,
    start: list[int],
    secret: bytes = SECRET,
) -> shim.EventsShim:
    return shim.EventsShim(
        "slack",
        "momo",
        lambda: run.url,
        "ev",
        shim.CursorStore(tmp_path / "cursors.json"),
        deliver,
        proof=lambda: (start[0], secret),
        push=True,
    )


@pytest.mark.asyncio
async def test_the_host_believes_a_live_message_only_from_the_start_that_vouched(
    slack: Running, tmp_path: Path
) -> None:
    got: list[dict[str, Any]] = []

    async def deliver(event: dict[str, Any]) -> bool:
        got.append(event)
        return True

    start = [1]
    host = _host_shim(slack, tmp_path, deliver, start)
    task = asyncio.create_task(host.run())
    try:
        _human(slack, "hi")
        await async_wait_until(lambda: len(got) == 1)
        (event,) = got
        assert event["data"]["live"] == "true" and event["data"]["workspace"] == TEAM
        assert event["vouched"]() is True
        start[0] = 2  # the host saw that start exit
        assert event["vouched"]() is False
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
async def test_a_host_with_another_secret_believes_nothing_and_delivers_nothing(
    slack: Running, tmp_path: Path
) -> None:
    """A server that answers under a secret the host was not handed (another process
    on the port): every frame fails the MAC, so the stream ends before any is taken."""
    got: list[dict[str, Any]] = []

    async def deliver(event: dict[str, Any]) -> bool:
        got.append(event)
        return True

    host = _host_shim(slack, tmp_path, deliver, [1], secret=b"x" * shim.SECRET_BYTES)
    _human(slack, "hi")
    await _queued_async(slack, 1)
    async with host._connect() as client:
        with pytest.raises(shim.ChannelServerError, match="failed its MAC"):
            await host._stream(client)
    assert got == []
    assert host.cursors.load("momo") == "0"


@pytest.mark.asyncio
async def test_a_stop_is_answered_while_a_message_is_held_and_acks_nothing(
    slack: Running, tmp_path: Path
) -> None:
    got: list[str] = []
    busy = [True]

    async def deliver(event: dict[str, Any]) -> bool:
        if event["data"]["kind"] != "stop" and busy[0]:
            return False  # the session runs a turn: the message waits
        got.append(event["data"]["kind"])
        return True

    host = _host_shim(slack, tmp_path, deliver, [1])
    task = asyncio.create_task(host.run())
    try:
        _human(slack, "next task")
        await _queued_async(slack, 1)
        slack.fake.stop("C1", "alice", "1.0")
        await async_wait_until(lambda: got == ["stop"])
        # The held message stays queued: the Stop query acked nothing.
        assert [e["data"]["kind"] for e in slack.inbox.events] == ["message", "stop"]
        busy[0] = False
        await async_wait_until(lambda: got == ["stop", "message"])
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


def test_a_stream_reads_whole_pages_so_a_message_and_its_stop_share_a_read() -> None:
    """A message and a Stop queued behind it, arriving as the 50th and 51st event of a
    stream, come in one read (``io.kirocrew/read``), as one poll page answers them, so
    the host does not let that Stop end the turn the message starts."""
    from types import SimpleNamespace

    import anyio

    from kirocrew_channel_kit.events import PAGE, ChannelEvents, _SubParams

    def occ(n: int, kind: str = "message") -> dict[str, Any]:
        return {
            "eventId": f"e{n}",
            "name": "message.received",
            "timestamp": "2026-12-26T00:00:00Z",
            "data": {"kind": kind, "text": f"m{n}"},
            "cursor": str(n),
        }

    queue = [occ(n) for n in range(1, PAGE)]
    late = [occ(PAGE), occ(PAGE + 1, "stop")]
    asked: list[int] = []

    class Source:
        def event_types(self) -> list[dict[str, Any]]:
            return [{"name": "message.received"}]

        def known(self, name: str) -> bool:
            return True

        def ack(self, bot: str, name: str, cursor: int) -> None:
            pass

        def start(self, bot: str, name: str, cursor: int, oldest: Any) -> tuple[int, bool]:
            return cursor, False

        def head(self) -> int:
            return 0

        def page(self, bot: str, name: str, after: int, limit: int) -> tuple[list[Any], int]:
            asked.append(limit)
            rows = [e for e in queue if int(e["cursor"]) > after][:limit]
            if not rows and late:
                queue.extend(late)  # both land together, after the first read
                late.clear()
            return rows, int(rows[-1]["cursor"]) if rows else after

        async def wait(self, timeout: float) -> None:
            await anyio.sleep(0)

    sent: list[dict[str, Any]] = []

    class Out:
        async def notify(self, method: str, params: dict[str, Any]) -> None:
            sent.append({"method": method, "params": params})

    ctx = SimpleNamespace(
        request_id=1, request=None, headers=None, session=SimpleNamespace(_request_outbound=Out())
    )
    events = ChannelEvents(Source(), lambda c: "momo")
    anyio.run(events._stream, ctx, _SubParams(name="message.received", cursor="0"))
    frames = [f["params"] for f in sent if f["method"] == "notifications/events/event"]
    assert [f["eventId"] for f in frames[-2:]] == [f"e{PAGE}", f"e{PAGE + 1}"]
    assert frames[-2]["_meta"]["io.kirocrew/read"] == frames[-1]["_meta"]["io.kirocrew/read"]
    assert set(asked) == {PAGE}


def test_a_failed_save_takes_back_the_overflow_cursor_with_the_page(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A page past the cap whose save fails is taken back whole, the overflow cursor
    too: nothing was dropped, so no stream may start past a message still queued."""
    import anyio

    from kirocrew_channel_kit import inbox as kit_inbox
    from kirocrew_channel_slack.events import InboxSource

    monkeypatch.setattr(kit_inbox, "MAX_PENDING", 2)
    pages = [
        [
            {
                "update_id": n,
                "message": {
                    "message_id": f"m{n}",
                    "conversation": "C1",
                    "user": "alice",
                    "text": f"t{n}",
                    "ts": 0,
                },
            }
            for n in (1, 2, 3)
        ]
    ]

    async def fetch(offset: int) -> list[dict[str, Any]]:
        return pages.pop() if pages else []

    failed = anyio.Event()

    def log(event: str, /, **fields: Any) -> None:
        if event == "inbox_save_failed":  # logged once the page was taken back
            failed.set()

    box = kit_inbox.Inbox("slack", "main", fetch, {"momo": ["alice"]}, tmp_path / "i.json", log=log)
    saves = [OSError("disk full")]

    def save() -> None:
        if saves:
            raise saves.pop()

    monkeypatch.setattr(box, "_save", save)
    seen: list[int] = []

    async def run() -> None:
        async with anyio.create_task_group() as tg:
            tg.start_soon(box.run)
            with anyio.fail_after(FALLBACK_TIMEOUT_SECS):
                await failed.wait()
            seen.append(box.overflowed)
            tg.cancel_scope.cancel()

    anyio.run(run)
    assert seen == [0]
    assert InboxSource(box, "T1").start("momo", "message.received", 0, None) == (0, False)
