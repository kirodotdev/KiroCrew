"""Bot messaging's real SEP-3415 answers over HTTP, checked against the official schema.

The server runs as its own process (``python -m kirocrew_channel_bot_messaging``) and
is spoken to on the protocol era the Events extension needs. Every answer comes off
the wire, so a shape the SDK or the server gets wrong fails here. The schema is the
pinned copy of ``schema/beta/schema.json`` from ``modelcontextprotocol/ext-events``
(``test/fixtures/mcp_events_schema/``).
"""

from __future__ import annotations

import json
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import jsonschema
import pytest
from test_channel_bot_messaging_e2e import ENVELOPE, Mcp, _channel, _start, _stop

from kiro_crew.channel_host.auto_detect import advertises_events
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS
from kirocrew_channel_kit.events import PAGE

pytestmark = pytest.mark.xdist_group("bot_messaging_server")

SCHEMA = json.loads(
    (Path(__file__).parents[1] / "fixtures" / "mcp_events_schema" / "schema.json").read_text(
        encoding="utf-8"
    )
)
EVENTS = "io.modelcontextprotocol/events"
TYPED = {"message.posted", "reaction.added", "member.changed"}


def _check(value: Any, name: str) -> None:
    """*value* against the schema's ``$defs[name]``."""
    jsonschema.validate(value, {"$ref": f"#/$defs/{name}", "$defs": SCHEMA["$defs"]})


@pytest.fixture(scope="module")
def server(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    proc, url = _start(tmp_path_factory.mktemp("bot_messaging_events"))
    try:
        yield url
    finally:
        _stop(proc)


def _stream(
    client: Mcp, params: dict[str, Any], until: Any, timeout_s: float = FALLBACK_TIMEOUT_SECS
) -> list[dict[str, Any]]:
    """The messages of one ``events/stream``, read until *until(messages)* or its end."""
    client.n += 1
    body = {
        "jsonrpc": "2.0",
        "id": client.n,
        "method": "events/stream",
        "params": {**params, "_meta": ENVELOPE},
    }
    got: list[dict[str, Any]] = []
    headers = client.modern_headers("events/stream", params)
    end = time.monotonic() + timeout_s
    with client.http.stream("POST", client.url, json=body, headers=headers, timeout=timeout_s) as r:
        assert r.headers["content-type"].startswith("text/event-stream")
        for line in r.iter_lines():
            if line.startswith("data:"):
                got.append(json.loads(line[5:]))
                if until(got) or "id" in got[-1]:
                    break
            assert time.monotonic() < end, f"stream did not finish: {got}"
    return got


def _post(ui: Mcp, conversation: str, text: str) -> None:
    ui.invoke("post_as_person", person="zezhen", conversation=conversation, text=text)


def test_only_the_events_key_is_offered_the_extension(server: str) -> None:
    def caps(key: str) -> dict[str, Any]:
        return dict(Mcp(server, key).modern("server/discover", {})["result"]["capabilities"])

    assert caps("ev-momo")["extensions"][EVENTS] == {}
    for key in ("act-momo", "ui-key", "nobody"):
        # What the auto events probe and a harness with its own events read.
        assert not advertises_events(caps(key))
        for method, params in (
            ("events/list", {}),
            ("events/poll", {"name": "message.received", "cursor": "0"}),
            ("events/stream", {"name": "message.received", "cursor": "0"}),
        ):
            answer = Mcp(server, key).modern(method, params)
            assert answer["error"]["code"] == -32024, (key, method, answer)
            _check(answer["error"], "ForbiddenError")


def test_events_list_names_real_event_types_with_their_schemas(server: str) -> None:
    answer = Mcp(server, "ev-momo").modern("events/list", {})
    _check(answer, "ListEventsResultResponse")
    types = {t["name"]: t for t in answer["result"]["events"]}
    # No Stop button here, so no message.stop.
    assert set(types) == TYPED | {"message.received"}
    for t in types.values():
        assert t["delivery"] == ["poll", "push"]
        assert t["inputSchema"]["additionalProperties"] is False
        jsonschema.Draft202012Validator.check_schema(t["payloadSchema"])


def test_a_poll_answers_the_schema_and_each_event_its_payload_schema(server: str) -> None:
    ui = _channel(server, "ev-poll")
    _post(ui, "ev-poll", "hello")
    ev = Mcp(server, "ev-momo")
    payload = {
        t["name"]: t["payloadSchema"] for t in ev.modern("events/list", {})["result"]["events"]
    }
    answer = ev.modern("events/poll", {"name": "message.posted", "cursor": "0", "maxEvents": PAGE})
    _check(answer, "PollEventsResultResponse")
    result = answer["result"]
    assert "hello" in [e["data"]["text"] for e in result["events"]]
    for e in result["events"]:
        assert "cursor" not in e  # a poll carries the cursor at the answer's level
        jsonschema.validate(e["data"], payload[e["name"]])
    # ``null`` is "from now": no events, and the position now.
    now = ev.modern("events/poll", {"name": "message.posted", "cursor": None})["result"]
    assert now["events"] == [] and int(now["cursor"]) >= int(result["cursor"])


@pytest.mark.parametrize(
    ("params", "code"),
    [
        ({"name": "nothing.here", "cursor": "0"}, -32023),
        ({"name": "message.posted", "cursor": "abc"}, -32602),
        ({"name": "message.posted", "cursor": "0", "arguments": {"x": 1}}, -32602),
        ({"name": "message.posted", "cursor": "0", "maxAgeMs": -1}, -32602),
        ({"name": "message.posted", "cursor": "0", "maxEvents": 0}, -32602),
        ({"name": "message.posted", "cursor": "0", "heartbeatMs": 0}, -32602),
        ({"name": "message.posted", "cursor": "0", "arguments": None}, -32602),
    ],
)
def test_a_wrong_poll_gets_the_spec_s_error(server: str, params: dict[str, Any], code: int) -> None:
    for method in ("events/poll", "events/stream"):
        answer = Mcp(server, "ev-momo").modern(method, params)
        assert answer["error"]["code"] == code, (method, answer)
        if code == -32023:
            _check(answer["error"], "NotFoundError")
            assert answer["error"]["data"] == {"kind": "event"}


def test_a_whole_number_written_as_a_float_is_accepted(server: str) -> None:
    params = {"name": "message.posted", "cursor": None, "maxAgeMs": 500.0, "maxEvents": 2.0}
    answer = Mcp(server, "ev-momo").modern("events/poll", params)
    _check(answer, "PollEventsResultResponse")


def test_mcp_name_must_match_the_event_name(server: str) -> None:
    ev = Mcp(server, "ev-momo")
    params = {"name": "message.posted", "cursor": "0"}
    for name in ("message.received", None):
        headers = ev.modern_headers("events/poll", params)
        if name is None:
            del headers["Mcp-Name"]
        else:
            headers["Mcp-Name"] = name
        body = {"jsonrpc": "2.0", "id": 1, "method": "events/poll"}
        r = ev.http.post(
            ev.url, json={**body, "params": {**params, "_meta": ENVELOPE}}, headers=headers
        )
        assert r.status_code == 400
        assert r.json()["error"]["code"] == -32020


def test_truncated_says_when_delivery_starts_past_the_cursor_sent(server: str) -> None:
    ui = _channel(server, "ev-trunc")
    _post(ui, "ev-trunc", "one")
    ev = Mcp(server, "ev-rusty")
    first = ev.modern("events/poll", {"name": "reaction.added", "cursor": "0"})["result"]
    # Acked up to that cursor; a client that lost it and sends 0 starts past it.
    ack = ev.modern("events/poll", {"name": "reaction.added", "cursor": first["cursor"]})
    assert ack["result"]["truncated"] is False
    lost = ev.modern("events/poll", {"name": "reaction.added", "cursor": "0"})["result"]
    assert lost["truncated"] is True and lost["events"] == []
    # maxAgeMs moves the start past every row older than it.
    old = ev.modern("events/poll", {"name": "message.posted", "cursor": "0", "maxAgeMs": 0})[
        "result"
    ]
    assert old["truncated"] is True and old["events"] == []


def test_a_stream_pushes_each_event_then_ends_after_one_page(server: str) -> None:
    ui = _channel(server, "ev-push")
    ev = Mcp(server, "ev-momo")
    start = ev.modern("events/poll", {"name": "message.posted", "cursor": None})["result"]
    for n in range(PAGE + 1):
        _post(ui, "ev-push", f"m{n}")
    got = _stream(ev, {"name": "message.posted", "cursor": start["cursor"]}, lambda m: False)
    active, *events, final = got
    _check(active, "EventsActiveNotification")
    assert active["params"]["truncated"] is False
    assert [e["params"]["data"]["text"] for e in events] == [f"m{n}" for n in range(PAGE)]
    for e in events:
        _check(e, "EventNotification")
        assert e["params"]["_meta"]["io.modelcontextprotocol/subscriptionId"] == final["id"]
    _check(final, "StreamEventsResultResponse")
    # The next open, from the last cursor stored, brings the rest.
    rest = _stream(
        ev,
        {"name": "message.posted", "cursor": events[-1]["params"]["cursor"]},
        lambda m: len(m) == 2,
    )
    assert rest[1]["params"]["data"]["text"] == f"m{PAGE}"


def test_a_quiet_stream_sends_heartbeats_with_its_cursor(server: str) -> None:
    ev = Mcp(server, "ev-nova")
    start = ev.modern("events/poll", {"name": "message.posted", "cursor": None})["result"]
    got = _stream(
        ev,
        {"name": "message.posted", "cursor": start["cursor"], "heartbeatMs": 1_000},
        lambda m: any(x.get("method") == "notifications/events/heartbeat" for x in m),
    )
    assert got[0]["params"]["heartbeatMs"] == 1_000
    beat = got[-1]
    _check(beat, "EventsHeartbeatNotification")
    assert int(beat["params"]["cursor"]) >= int(start["cursor"])


def test_the_events_poll_tool_is_gone(server: str) -> None:
    tools = {t["name"] for t in Mcp(server, "ev-momo").tool_list()}
    assert tools == {"set_posting"}
