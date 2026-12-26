"""The events shim on a push stream with a server's per-frame MAC (``shim.frame_mac``).

A fake connection plays the server, so each frame can be forged, replayed, reordered
or relabelled. What the shim hands ``deliver`` is the check: a frame not proven this
stream's next one from the start that holds the secret is never acted on.
"""

from __future__ import annotations

import contextlib
import os
import stat
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest

from kiro_crew.channel_host import shim
from kiro_crew.channel_host.settings import BotSpec, ServerSpec, speaks_events

SECRET = b"s" * shim.SECRET_BYTES
EVENT = "notifications/events/event"
ACTIVE = "notifications/events/active"


def _occurrence(n: int, kind: str = "message", read: int = 1, live: bool = True) -> dict[str, Any]:
    return {
        "eventId": f"slack:default:{n}",
        "name": "message.received",
        "timestamp": "2026-12-26T00:00:00Z",
        "data": {
            "channel_type": "slack",
            "conversation_id": "C1",
            "message_id": f"{n}.0",
            "user_id": "alice",
            "text": f"m{n}",
            "kind": kind,
        },
        "cursor": str(n),
        "_meta": {
            shim.LIVE_META: live,
            shim.WORKSPACE_META: "T1",
            shim.READ_META: read,
            "io.modelcontextprotocol/subscriptionId": 1,
        },
    }


def _signed(nonce: str, frames: list[tuple[str, dict[str, Any]]]) -> list[dict[str, Any]]:
    """Each ``(method, params)`` as the server sends it: its MAC over its own number."""
    out = []
    for n, (method, params) in enumerate(frames, 1):
        mac = shim.frame_mac(SECRET, nonce, n, method, params)
        body = {**params, "_meta": {**params.get("_meta", {}), shim.MAC_META: mac}}
        out.append({"jsonrpc": "2.0", "method": method, "params": body})
    return out


class FakeServer:
    """One ``events/stream``: *build(nonce)* makes its messages for the nonce sent."""

    def __init__(self, build: Any) -> None:
        self.build = build
        self.opened: list[dict[str, Any]] = []

    @contextlib.asynccontextmanager
    async def stream(self, method: str, params: dict[str, Any], idle: Any) -> AsyncIterator[Any]:
        self.opened.append(params)
        nonce = (params.get("_meta") or {}).get(shim.NONCE_META, "")

        async def frames() -> AsyncIterator[dict[str, Any]]:
            for message in self.build(nonce):
                yield message

        yield frames()


def _shim(tmp_path: Path, got: list[dict[str, Any]], secret: bytes = SECRET) -> shim.EventsShim:
    async def deliver(event: dict[str, Any]) -> bool:
        got.append(event)
        return True

    return shim.EventsShim(
        "slack",
        "momo",
        lambda: "",
        "ev",
        shim.CursorStore(tmp_path / "c.json"),
        deliver,
        proof=lambda: (1, secret),
        push=True,
    )


def _active() -> tuple[str, dict[str, Any]]:
    return ACTIVE, {"cursor": "0", "truncated": False, "heartbeatMs": 15_000, "_meta": {}}


@pytest.mark.asyncio
async def test_signed_frames_are_believed_and_the_nonce_is_sent(tmp_path: Path) -> None:
    got: list[dict[str, Any]] = []
    server = FakeServer(lambda nonce: _signed(nonce, [_active(), (EVENT, _occurrence(1))]))
    host = _shim(tmp_path, got)
    assert await host._stream(server) is True
    assert len(server.opened[0]["_meta"][shim.NONCE_META]) == 32
    (event,) = got
    assert (event["data"]["live"], event["data"]["workspace"]) == ("true", "T1")
    assert event["vouched"]() is True


def _forged(nonce: str) -> list[dict[str, Any]]:
    frames = _signed(nonce, [_active(), (EVENT, _occurrence(1))])
    frames[1]["params"]["data"]["text"] = "changed"
    return frames


def _replayed(nonce: str) -> list[dict[str, Any]]:
    # A frame signed for another stream (another nonce).
    return _signed(nonce, [_active()]) + _signed("0" * 32, [_active(), (EVENT, _occurrence(1))])[1:]


def _reordered(nonce: str) -> list[dict[str, Any]]:
    a, b, c = _signed(nonce, [_active(), (EVENT, _occurrence(1)), (EVENT, _occurrence(2))])
    return [a, c, b]


def _relabelled(nonce: str) -> list[dict[str, Any]]:
    # A heartbeat's MAC on an event frame: the method is under the MAC.
    beat = ("notifications/events/heartbeat", {"cursor": "1", "_meta": {}})
    a, b = _signed(nonce, [_active(), beat])
    return [a, {**b, "method": EVENT, "params": {**_occurrence(1), "_meta": b["params"]["_meta"]}}]


def _unsigned(nonce: str) -> list[dict[str, Any]]:
    frames = _signed(nonce, [_active(), (EVENT, _occurrence(1))])
    del frames[1]["params"]["_meta"][shim.MAC_META]
    return frames


def _claimed_in_meta(nonce: str) -> list[dict[str, Any]]:
    # A key the MAC covers, added after the server signed.
    frames = _signed(nonce, [_active(), (EVENT, _occurrence(1, live=False))])
    frames[1]["params"]["_meta"][shim.LIVE_META] = True
    return frames


@pytest.mark.parametrize(
    "build", [_forged, _replayed, _reordered, _relabelled, _unsigned, _claimed_in_meta]
)
@pytest.mark.asyncio
async def test_a_frame_that_fails_its_mac_ends_the_stream_before_it_is_taken(
    tmp_path: Path, build: Any
) -> None:
    got: list[dict[str, Any]] = []
    host = _shim(tmp_path, got)
    with pytest.raises(shim.ChannelServerError, match="failed its MAC"):
        await host._stream(FakeServer(build))
    assert [e["data"]["text"] for e in got] in ([], ["m1"])
    assert all(e["data"]["text"] != "changed" for e in got)
    # Nothing past the first good frame was saved, so the next open asks again.
    assert host.cursors.load("momo") in ("0", "1")


@pytest.mark.asyncio
async def test_a_server_that_handed_no_secret_is_believed_nothing(tmp_path: Path) -> None:
    """The Rust build hands none: no nonce is sent, no MAC asked, live stays false."""
    got: list[dict[str, Any]] = []
    frames = [
        {"jsonrpc": "2.0", "method": m, "params": p}
        for m, p in (_active(), (EVENT, _occurrence(1)))
    ]
    server = FakeServer(lambda nonce: frames)
    host = _shim(tmp_path, got, secret=b"")
    assert await host._stream(server) is True
    assert shim.NONCE_META not in (server.opened[0].get("_meta") or {})
    (event,) = got
    assert (event["data"]["live"], event["data"]["workspace"], event["vouched"]) == (
        "false",
        "",
        None,
    )


@pytest.mark.asyncio
async def test_a_stop_behind_a_message_of_the_same_read_stops_nothing(tmp_path: Path) -> None:
    """One read of the server's queue is one page, as a poll answer was: a Stop on it
    behind a message was pressed before that message's turn began. A Stop of a later
    read is delivered."""
    got: list[dict[str, Any]] = []
    frames = [
        _active(),
        (EVENT, _occurrence(1, read=1)),
        (EVENT, _occurrence(2, kind="stop", read=1, live=False)),
        (EVENT, _occurrence(3, kind="stop", read=2, live=False)),
    ]
    host = _shim(tmp_path, got)
    assert await host._stream(FakeServer(lambda nonce: _signed(nonce, frames))) is True
    assert [e["eventId"] for e in got] == ["slack:default:1", "slack:default:3"]
    assert host.cursors.load("momo") == "3"


@pytest.mark.asyncio
async def test_held_stops_on_a_push_server_are_its_message_stop_poll(tmp_path: Path) -> None:
    asked: list[tuple[str, dict[str, Any]]] = []
    stop = {k: v for k, v in _occurrence(4, kind="stop").items() if k != "cursor"}
    stop["name"] = shim.STOP_QUERY
    # What a record read back from the state file may claim.
    stop["data"].update(live="true", workspace="T0PLANTED")

    class Client:
        async def request(self, method: str, params: dict[str, Any], timeout: float) -> Any:
            asked.append((method, params))
            return {"events": [stop], "cursor": "4", "hasMore": False}

    got: list[dict[str, Any]] = []
    host = _shim(tmp_path, got)
    host.cursor = "2"
    await host._answer_held_stops(Client())
    # From the held cursor, no nonce: a Stop is never believed.
    assert asked == [("events/poll", {"name": "message.stop", "arguments": {}, "cursor": "2"})]
    (event,) = got
    assert event["data"]["live"] == "false" and event["vouched"] is None
    assert event["data"]["workspace"] == ""
    assert host.cursor == "2"


def _spec(command: tuple[str, ...], env: dict[str, str] | None = None) -> ServerSpec:
    return ServerSpec("slack", command, env or {}, "default", (BotSpec("momo", "s", ("alice",)),))


def test_the_host_streams_the_python_slack_server_and_polls_the_rust_build(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kirocrew_channel_slack import __main__ as launcher

    python = ("/usr/bin/python3", "-P", "-m", "kirocrew_channel_slack")
    rust = {"SLACK_RUST_SERVER": "1"}
    binary = tmp_path / "kirocrew-channel-slack"
    monkeypatch.setattr(launcher, "BUNDLED_BINARY", binary)
    assert speaks_events(_spec(python))
    # Asked for, but not in this build: the module runs Python.
    assert speaks_events(_spec(python, rust))
    binary.write_bytes(b"#!/bin/sh\n")
    binary.chmod(binary.stat().st_mode | stat.S_IXUSR)
    # The module execs the Rust build, which serves the tool path until it moves.
    assert speaks_events(_spec(python, rust)) is (os.name != "posix")
    assert not speaks_events(_spec((str(binary),)))
    assert not speaks_events(_spec(("/usr/bin/python3", "kirocrew_channel_slack")))
    pushed = ServerSpec("bot_messaging", python, {}, "default", (), push_events=True)
    assert speaks_events(pushed)


@pytest.mark.parametrize(
    "path",
    [
        ("eventId",),
        ("name",),
        ("timestamp",),
        ("cursor",),
        ("data", "user_id"),
        ("data", "conversation_id"),
        ("data", "text"),
        ("data", "message_id"),
        ("data", "kind"),
        ("_meta", shim.LIVE_META),
        ("_meta", shim.WORKSPACE_META),
        ("_meta", shim.READ_META),
    ],
)
@pytest.mark.asyncio
async def test_the_mac_covers_every_part_of_an_event_frame(
    tmp_path: Path, path: tuple[str, ...]
) -> None:
    """Only ``_meta`` keys outside the server's own ``io.kirocrew/`` ones are left out
    of the MAC (the SDK adds them after signing); any other change fails it."""

    def changed(nonce: str) -> list[dict[str, Any]]:
        frames = _signed(nonce, [_active(), (EVENT, _occurrence(1, live=False))])
        where = frames[1]["params"]
        for key in path[:-1]:
            where = where[key]
        where[path[-1]] = True if path[-1] == shim.LIVE_META else "changed"
        return frames

    got: list[dict[str, Any]] = []
    host = _shim(tmp_path, got)
    with pytest.raises(shim.ChannelServerError, match="failed its MAC"):
        await host._stream(FakeServer(changed))
    assert got == []


@pytest.mark.asyncio
async def test_an_envelope_key_the_sdk_adds_after_signing_still_passes(tmp_path: Path) -> None:
    def enveloped(nonce: str) -> list[dict[str, Any]]:
        frames = _signed(nonce, [_active(), (EVENT, _occurrence(1))])
        frames[1]["params"]["_meta"]["io.modelcontextprotocol/serverInfo"] = {"name": "x"}
        return frames

    got: list[dict[str, Any]] = []
    assert await _shim(tmp_path, got)._stream(FakeServer(enveloped)) is True
    assert [e["data"]["live"] for e in got] == ["true"]


class QueueServer:
    """A server's queue: a stream from a cursor brings every event after it (one read),
    and the Stop side query its Stop presses after the cursor, acking nothing."""

    def __init__(self, events: list[dict[str, Any]]) -> None:
        self.events = events

    def after(self, cursor: str) -> list[dict[str, Any]]:
        return [e for e in self.events if int(e["cursor"]) > int(cursor)]

    @contextlib.asynccontextmanager
    async def stream(self, method: str, params: dict[str, Any], idle: Any) -> AsyncIterator[Any]:
        nonce = (params.get("_meta") or {}).get(shim.NONCE_META, "")
        frames = [_active()] + [
            (EVENT, {**e, "_meta": dict(e["_meta"])}) for e in self.after(params["cursor"])
        ]

        async def gen() -> AsyncIterator[dict[str, Any]]:
            for message in _signed(nonce, frames):
                yield message

        yield gen()

    async def request(self, method: str, params: dict[str, Any], timeout: float) -> Any:
        stops = [e for e in self.after(params["cursor"]) if e["data"]["kind"] == "stop"]
        out = [
            {**{k: v for k, v in e.items() if k != "cursor"}, "name": shim.STOP_QUERY}
            for e in stops
        ]
        return {
            "events": out,
            "cursor": stops[-1]["cursor"] if stops else params["cursor"],
            "hasMore": False,
        }


def _stopping_shim(tmp_path: Path, took: list[str], held: list[bool]) -> shim.EventsShim:
    async def deliver(event: dict[str, Any]) -> bool:
        if event["data"]["kind"] != "stop" and held[0]:
            return False
        took.append(event["eventId"])
        return True

    return shim.EventsShim(
        "slack",
        "momo",
        lambda: "",
        "ev",
        shim.CursorStore(tmp_path / "c.json"),
        deliver,
        proof=lambda: (1, SECRET),
        push=True,
    )


def _held_then_stop() -> QueueServer:
    return QueueServer([_occurrence(1, read=1), _occurrence(2, kind="stop", read=1, live=False)])


@pytest.mark.asyncio
async def test_a_stop_answered_while_held_is_not_answered_again_by_a_new_shim(
    tmp_path: Path,
) -> None:
    """One Stop press stops at most the turn it was pressed for: a shim that replaces
    the one that answered it (a chat rebound, a gateway restart) does not answer it
    again, while the message is still held or once it is taken."""
    took: list[str] = []
    held = [True]
    server = _held_then_stop()
    first = _stopping_shim(tmp_path, took, held)
    assert await first._stream(server) is False
    await first._answer_held_stops(server)
    assert took == ["slack:default:2"]
    # Replaced while the message is still held: the press is not answered again.
    second = _stopping_shim(tmp_path, took, held)
    await second._load_answered()  # as ``run`` starts
    assert await second._stream(server) is False
    await second._answer_held_stops(server)
    assert took == ["slack:default:2"]
    held[0] = False
    third = _stopping_shim(tmp_path, took, held)
    await third._load_answered()
    assert await third._stream(server) is True
    assert took == ["slack:default:2", "slack:default:1"]
    assert third.cursors.load("momo") == "2"


@pytest.mark.asyncio
async def test_a_stop_answered_while_held_is_saved_past_once_the_message_is_taken(
    tmp_path: Path,
) -> None:
    """The server restarts after the held Stop was answered, then the message is taken:
    the cursor is saved past the Stop, so no later open brings it again."""
    took: list[str] = []
    held = [True]
    host = _stopping_shim(tmp_path, took, held)
    assert await host._stream(_held_then_stop()) is False
    await host._answer_held_stops(_held_then_stop())
    held[0] = False
    # A new start of the server: the same queue, read back from its state file.
    assert await host._stream(_held_then_stop()) is True
    assert took == ["slack:default:2", "slack:default:1"]
    assert host.cursors.load("momo") == "2"
    # The answered list is not what keeps it from coming again: the cursor is.
    (tmp_path / "c.stops.json").unlink()
    later = _stopping_shim(tmp_path, took, held)
    await later._load_answered()
    assert await later._stream(_held_then_stop()) is True
    assert took == ["slack:default:2", "slack:default:1"]
