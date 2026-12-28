"""``stream_frames``: the meaning of each ``events/stream`` message, shared by both clients.

Every frame here is first checked against the pinned official schema, so the reader is
tested on real SEP-3415 shapes.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import jsonschema
import pytest

from kiro_crew.channel_host import stream_frames as sf

SCHEMA = json.loads(
    (Path(__file__).parent / "fixtures" / "mcp_events_schema" / "schema.json").read_text(
        encoding="utf-8"
    )
)
META = {"_meta": {sf.SUBSCRIPTION_ID: 7}}


def _checked(message: dict[str, Any], definition: str) -> dict[str, Any]:
    jsonschema.validate(message, {"$ref": f"#/$defs/{definition}", "$defs": SCHEMA["$defs"]})
    return message


def _note(method: str, **params: Any) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "method": method, "params": {**params, **META}}


def test_each_frame_kind_reads_as_the_spec_means_it() -> None:
    active = sf.read_frame(
        _checked(
            _note("notifications/events/active", cursor="c0", truncated=True, heartbeatMs=1000),
            "EventsActiveNotification",
        )
    )
    assert (active.kind, active.cursor, active.truncated, active.heartbeat_ms) == (
        sf.ACTIVE,
        "c0",
        True,
        1000,
    )
    assert active.subscription == 7
    occurrence = {"eventId": "e1", "name": "x", "timestamp": "2026-12-26T00:00:00Z", "data": {}}
    event = sf.read_frame(
        _checked(
            _note("notifications/events/event", **occurrence, cursor="c1"), "EventNotification"
        )
    )
    assert event.kind == sf.EVENT and event.cursor == "c1"
    assert event.event == {**occurrence, "cursor": "c1"}
    beat = sf.read_frame(
        _checked(
            _note("notifications/events/heartbeat", cursor="c2"), "EventsHeartbeatNotification"
        )
    )
    assert (beat.kind, beat.cursor) == (sf.HEARTBEAT, "c2")
    error = {"code": -32024, "message": "Forbidden"}
    ended = sf.read_frame(
        _checked(
            _note("notifications/events/terminated", error=error), "EventsTerminatedNotification"
        )
    )
    assert (ended.kind, ended.error) == (sf.TERMINATED, error)
    final = {"jsonrpc": "2.0", "id": 7, "result": {"resultType": "complete", **META}}
    assert sf.read_frame(_checked(final, "StreamEventsResultResponse")).kind == sf.END
    failed = sf.read_frame({"jsonrpc": "2.0", "id": 7, "error": error})
    assert (failed.kind, failed.error) == (sf.END, error)


@pytest.mark.parametrize(
    "message",
    [None, [], {"jsonrpc": "2.0", "method": "notifications/progress", "params": {}}],
)
def test_anything_else_is_other(message: object) -> None:
    assert sf.read_frame(message).kind == sf.OTHER


@pytest.mark.parametrize("cursor", [None, "", "x" * 4097, "a\nb"])
def test_a_cursor_no_client_may_keep_reads_as_none(cursor: object) -> None:
    frame = sf.read_frame(_note("notifications/events/heartbeat", cursor=cursor))
    assert frame.kind == sf.HEARTBEAT and frame.cursor is None


def test_nothing_later_on_a_stream_is_saved_once_an_event_was_not_stored() -> None:
    position = sf.StreamPosition()
    beat = sf.read_frame(_note("notifications/events/heartbeat", cursor="c2"))
    assert position.may_save(beat)
    position.not_stored()
    assert not position.may_save(beat)
    assert sf.idle_bound_secs(1000) == 3.0
