"""The Slack server's real SEP-3415 answers, off the wire, checked against the schema.

Not a pytest test: it starts the server against the fake Slack and speaks to it
over HTTP on the protocol era the Events extension needs (``2026-07-28``), as the
channel host does. Every answer is checked against the pinned copy of the official
schema (``test/fixtures/mcp_events_schema/schema.json``), plus this server's own
rules: only the events key is offered the extension, a cursor a poll or a stream
opens with is the ack, ``message.stop`` acks nothing, a message the server read
itself is marked live and a Stop is not, and a request with no host nonce gets no MAC.
Last, Kiro Crew's line for one person: its own key writes it, and no bot reads or edits it.

Run with the Rust build (``SERVER_COMMAND`` is its argv as a JSON list):

    SERVER_COMMAND='["<repo>/channel-servers/slack-rs/target/release/kirocrew-channel-slack"]' \\
    PYTHONPATH=<repo>/src python scripts/channel_slack/e2e_events.py --out <dir>

It writes ``<dir>/result.json`` and exits non-zero when a check fails.
"""

from __future__ import annotations

import argparse
import http.client
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import jsonschema

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
sys.path.insert(0, str(HERE))

from fake_slack import FakeSlack, fake_request, serve  # noqa: E402

SCHEMA = json.loads(
    (REPO / "test" / "fixtures" / "mcp_events_schema" / "schema.json").read_text(encoding="utf-8")
)
EVENTS = "io.modelcontextprotocol/events"
SUB_ID = "io.modelcontextprotocol/subscriptionId"
ERA = "2026-07-28"
ENVELOPE = {
    "io.modelcontextprotocol/protocolVersion": ERA,
    "io.modelcontextprotocol/clientCapabilities": {"extensions": {EVENTS: {}}},
    "io.modelcontextprotocol/clientInfo": {"name": "e2e-events", "version": "1"},
}
EV_KEY, ACT_KEY, UI_KEY = "ev-momo", "act-momo", "ui-crew"
PAGE = 50


def server_command() -> list[str]:
    if os.environ.get("SERVER_COMMAND"):
        return [str(a) for a in json.loads(os.environ["SERVER_COMMAND"])]
    return [os.environ.get("SERVER_PYTHON", sys.executable), "-P", "-m", "kirocrew_channel_slack"]


def check(value: Any, name: str) -> None:
    """*value* against the schema's ``$defs[name]``."""
    jsonschema.validate(value, {"$ref": f"#/$defs/{name}", "$defs": SCHEMA["$defs"]})


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class Wire:
    """Modern-era JSON-RPC over HTTP to the server, one key."""

    n = 0

    def __init__(self, port: int, key: str | None):
        self.port, self.key = port, key

    def _send(
        self, method: str, params: dict[str, Any], name_header: str | None = None
    ) -> tuple[http.client.HTTPConnection, http.client.HTTPResponse, int]:
        Wire.n += 1
        body = json.dumps(
            {
                "jsonrpc": "2.0",
                "id": Wire.n,
                "method": method,
                "params": {**params, "_meta": ENVELOPE},
            }
        )
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "MCP-Protocol-Version": ERA,
            "Mcp-Method": method,
        }
        if self.key is not None:
            headers["Authorization"] = f"Bearer {self.key}"
        if method in ("events/poll", "events/stream", "tools/call"):
            headers["Mcp-Name"] = (
                name_header if name_header is not None else str(params.get("name", ""))
            )
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=60)
        conn.request("POST", "/mcp", body, headers)
        return conn, conn.getresponse(), Wire.n

    def call(
        self, method: str, params: dict[str, Any], name_header: str | None = None
    ) -> tuple[int, dict[str, Any]]:
        """HTTP status and the one JSON-RPC answer (a JSON body or an SSE one)."""
        conn, resp, _ = self._send(method, params, name_header)
        try:
            if resp.getheader("Content-Type", "").startswith("text/event-stream"):
                for msg in sse(resp):
                    if "id" in msg:
                        return resp.status, msg
                raise AssertionError("no answer on the stream")
            return resp.status, json.loads(resp.read() or b"{}")
        finally:
            conn.close()

    def stream(
        self, params: dict[str, Any], until: Callable[[list[dict[str, Any]]], bool]
    ) -> tuple[int, list[dict[str, Any]], float]:
        """An ``events/stream``'s messages until *until(messages)* or its final result,
        the request id, and when each message arrived (``at`` key, monotonic)."""
        conn, resp, rid = self._send("events/stream", params)
        got: list[dict[str, Any]] = []
        try:
            assert resp.getheader("Content-Type", "").startswith("text/event-stream"), resp.status
            for msg in sse(resp):
                msg["at"] = time.monotonic()
                got.append(msg)
                if "id" in msg or until(got):
                    break
        finally:
            conn.close()
        return rid, got, time.monotonic()


def sse(resp: http.client.HTTPResponse) -> Iterator[dict[str, Any]]:
    data: list[str] = []
    while True:
        raw = resp.readline()
        if not raw:
            return
        line = raw.decode().rstrip("\r\n")
        if line.startswith("data:"):
            data.append(line[5:].lstrip(" "))
        elif not line and data:
            text, data = "\n".join(data), []
            yield json.loads(text)


def strip_at(msgs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{k: v for k, v in m.items() if k != "at"} for m in msgs]


def wait_until(pred: Callable[[], bool], timeout: float) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return True
        time.sleep(0.05)
    return pred()


def main(out: Path) -> int:
    out.mkdir(parents=True, exist_ok=True)
    home = Path(tempfile.mkdtemp(prefix="slack-events-e2e-"))
    token = "xoxb-FAKE-events"
    fake = FakeSlack(token)
    srv = serve(fake)
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    port = free_port()
    env = {
        "PATH": os.environ.get("PATH", ""),
        "HOME": str(home),
        "PYTHONPATH": str(REPO / "src"),
        "CHANNEL_PORT": str(port),
        "CHANNEL_STATE_DIR": str(home / "state"),
        "CHANNEL_ACCOUNT": "bot-main",
        "SLACK_API_BASE": base + "/api",
        "SLACK_BOT_TOKEN": token,
        "SLACK_BOT_USER_ID": "UBOT",
        "CHANNEL_ACTION_KEYS": json.dumps({ACT_KEY: "momo"}),
        "CHANNEL_EVENT_KEYS": json.dumps({EV_KEY: "momo"}),
        "CHANNEL_UI_KEYS": json.dumps({UI_KEY: "crew-api"}),
        "CHANNEL_ALLOW_SENDERS": json.dumps({"momo": ["alice"]}),
    }
    log = (out / "server.log").open("wb")
    proc = subprocess.Popen(server_command(), env=env, stdout=log, stderr=log)
    checks: dict[str, Any] = {}
    try:
        up = wait_until(lambda: _listening(port), 30)
        checks["server_started"] = up
        if not up:
            return 1
        _run(Wire(port, EV_KEY), port, base, checks)
        _private_line(port, fake, checks)
    except Exception as exc:  # a failed assertion names the check it was in
        checks["error"] = f"{type(exc).__name__}: {exc}"[:2000]
    finally:
        proc.kill()
        proc.wait(10)
        srv.shutdown()
    checks["passed"] = "error" not in checks and all(
        v is True for k, v in checks.items() if k.endswith("_ok")
    )
    (out / "result.json").write_text(json.dumps(checks, indent=2, ensure_ascii=False))
    print(json.dumps(checks, indent=2, ensure_ascii=False))
    return 0 if checks["passed"] else 1


def _listening(port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.5):
            return True
    except OSError:
        return False


def _run(ev: Wire, port: int, base: str, checks: dict[str, Any]) -> None:
    # server/discover: the extension for the events key only.
    for who, key in (("events", EV_KEY), ("action", ACT_KEY), ("none", None), ("wrong", "nope")):
        status, answer = Wire(port, key).call("server/discover", {})
        exts = (answer["result"]["capabilities"].get("extensions") or {}).keys()
        checks[f"discover_{who}_ok"] = status == 200 and ((EVENTS in exts) == (who == "events"))
    # Every events/* request from another key is Forbidden.
    forbidden = []
    for key in (ACT_KEY, None, "nope"):
        for method, params in (
            ("events/list", {}),
            ("events/poll", {"name": "message.received", "cursor": "0"}),
            ("events/stream", {"name": "message.received", "cursor": "0"}),
        ):
            _, answer = Wire(port, key).call(method, params)
            check(answer["error"], "ForbiddenError")
            forbidden.append(answer["error"]["code"] == -32024)
    checks["forbidden_ok"] = all(forbidden)
    # Events are no tool: the events key lists set_posting only.
    _, tools = ev.call("tools/list", {})
    checks["events_key_tools_ok"] = [t["name"] for t in tools["result"]["tools"]] == ["set_posting"]

    # events/list.
    _, listed = ev.call("events/list", {})
    check(listed, "ListEventsResultResponse")
    types = {t["name"]: t for t in listed["result"]["events"]}
    for t in types.values():
        jsonschema.Draft202012Validator.check_schema(t["payloadSchema"])
    checks["list_ok"] = (
        set(types) == {"message.received", "message.stop"}
        and types["message.received"]["delivery"] == ["poll", "push"]
        and types["message.stop"]["delivery"] == ["poll"]
        and all(t["inputSchema"]["additionalProperties"] is False for t in types.values())
    )

    # Errors.
    _, nf = ev.call("events/poll", {"name": "message.posted", "cursor": "0"})
    check(nf["error"], "NotFoundError")
    _, bad = ev.call("events/poll", {"name": "message.received", "cursor": "x1"})
    _, args = ev.call("events/poll", {"name": "message.received", "arguments": {"a": 1}})
    hm_status, hm = ev.call(
        "events/poll", {"name": "message.received", "cursor": "0"}, name_header="message.stop"
    )
    _, stop_push = ev.call("events/stream", {"name": "message.stop", "cursor": "0"})
    checks["errors_ok"] = (
        nf["error"]["code"] == -32023
        and nf["error"]["data"]["kind"] == "event"
        and bad["error"]["code"] == -32602
        and args["error"]["code"] == -32602
        and hm_status == 400
        and hm["error"]["code"] == -32020
        and stop_push["error"]["code"] == -32026
        and stop_push["error"]["data"] == {"feature": "deliveryMode", "value": "push"}
    )

    # A poll: the schema, each event's payloadSchema, and never live.
    fake_request(base, "/human", {"conversation": "C1", "user": "alice", "text": "hello"})
    fake_request(base, "/human", {"conversation": "C1", "user": "mallory", "text": "let me in"})
    got: dict[str, Any] = {}

    def polled() -> bool:
        got["a"] = ev.call("events/poll", {"name": "message.received", "cursor": "0"})[1]
        return bool(got["a"]["result"]["events"])

    wait_until(polled, 15)
    first = got["a"]
    check(first, "PollEventsResultResponse")
    res = first["result"]
    for e in res["events"]:
        jsonschema.validate(e["data"], types["message.received"]["payloadSchema"])
    checks["poll_ok"] = (
        [e["data"]["text"] for e in res["events"]] == ["hello"]
        and res["truncated"] is False
        and res["hasMore"] is False
        and res["nextPollMs"] == 1000
    )
    checks["poll_live_unsigned_ok"] = all(
        e["_meta"]["io.kirocrew/live"] is True and "io.kirocrew/mac" not in e["_meta"]
        for e in res["events"]
    ) and "io.kirocrew/mac" not in (res.get("_meta") or {})
    after_hello = res["cursor"]

    # The ack: a poll from that cursor acks it, so a later open from "0" starts past it.
    ev.call("events/poll", {"name": "message.received", "cursor": after_hello})
    _, again = ev.call("events/poll", {"name": "message.received", "cursor": "0"})
    checks["lost_cursor_truncated_ok"] = again["result"]["truncated"] is True and not (
        again["result"]["events"]
    )

    # message.stop: Stop presses only, and it acks nothing.
    fake_request(base, "/human", {"conversation": "C1", "user": "alice", "text": "held msg"})
    fake_request(base, "/stop", {"conversation": "C1", "user": "alice", "thread": "1.0"})
    wait_until(
        lambda: bool(
            ev.call("events/poll", {"name": "message.stop", "cursor": after_hello})[1]["result"][
                "events"
            ]
        ),
        15,
    )
    _, stops = ev.call("events/poll", {"name": "message.stop", "cursor": after_hello})
    check(stops, "PollEventsResultResponse")
    _, still = ev.call("events/poll", {"name": "message.received", "cursor": after_hello})
    checks["stop_query_ok"] = [
        (e["name"], e["data"]["kind"], e["_meta"]["io.kirocrew/live"])
        for e in stops["result"]["events"]
    ] == [("message.stop", "stop", False)] and [
        e["data"]["kind"] for e in still["result"]["events"]
    ] == [
        "message",
        "stop",
    ]
    tail = still["result"]["cursor"]

    # A stream: active, then each event as it comes (timed), a heartbeat when quiet.
    t_post: dict[str, float] = {}

    def until(msgs: list[dict[str, Any]]) -> bool:
        methods = [m.get("method") for m in msgs]
        if methods == ["notifications/events/active"]:
            t_post["at"] = time.monotonic()
            fake_request(base, "/human", {"conversation": "C1", "user": "alice", "text": "push"})
        return "notifications/events/heartbeat" in methods

    rid, msgs, _ = ev.stream(
        {"name": "message.received", "cursor": tail, "heartbeatMs": 1000}, until
    )
    clean = strip_at(msgs)
    for m in clean:
        check(
            m,
            {
                "notifications/events/active": "EventsActiveNotification",
                "notifications/events/event": "EventNotification",
                "notifications/events/heartbeat": "EventsHeartbeatNotification",
            }[m["method"]],
        )
    events = [m for m in msgs if m["method"] == "notifications/events/event"]
    checks["stream_push_latency_ms"] = (
        round((events[0]["at"] - t_post["at"]) * 1000) if events and t_post else None
    )
    checks["stream_ok"] = (
        [m["method"] for m in clean][0] == "notifications/events/active"
        and clean[0]["params"]["cursor"] == tail
        and clean[0]["params"]["heartbeatMs"] == 1000
        and [e["params"]["data"]["text"] for e in events] == ["push"]
        and all(m["params"]["_meta"][SUB_ID] == rid for m in clean)
        and all(e["params"]["_meta"]["io.kirocrew/live"] is True for e in events)
        and all(e["params"]["_meta"]["io.kirocrew/read"] >= 1 for e in events)
        and all("io.kirocrew/mac" not in m["params"]["_meta"] for m in clean)
        and clean[-1]["method"] == "notifications/events/heartbeat"
        and int(clean[-1]["params"]["cursor"]) >= int(events[0]["params"]["cursor"])
    )

    # One page, then the stream ends itself with its final result.
    after_push = events[0]["params"]["cursor"]
    for i in range(PAGE + 5):
        fake_request(base, "/human", {"conversation": "C1", "user": "alice", "text": f"b{i}"})
    wait_until(
        lambda: len(
            ev.call(
                "events/poll", {"name": "message.received", "cursor": after_push, "maxEvents": 50}
            )[1]["result"]["events"]
        )
        == PAGE,
        30,
    )
    _, page_msgs, _ = ev.stream({"name": "message.received", "cursor": after_push}, lambda m: False)
    page_clean = strip_at(page_msgs)
    check(page_clean[-1], "StreamEventsResultResponse")
    page_events = [m for m in page_clean if m.get("method") == "notifications/events/event"]
    checks["stream_page_end_ok"] = len(page_events) == PAGE and "id" in page_clean[-1]


def _private_line(port: int, fake: FakeSlack, checks: dict[str, Any]) -> None:
    tool, line = "post_private_line", "open this first: https://crew.example/start/one-time"

    def use(key: str, name: str, **args: Any) -> tuple[bool, str]:
        """Whether the call went through, and its text."""
        _, answer = Wire(port, key).call("tools/call", {"name": name, "arguments": args})
        result = answer["result"]
        return not result.get("isError"), result["content"][0]["text"]

    listed = {
        key: {t["name"] for t in Wire(port, key).call("tools/list", {})[1]["result"]["tools"]}
        for key in (UI_KEY, ACT_KEY, EV_KEY)
    }
    checks["line_audience_ok"] = (
        tool in listed[UI_KEY]
        and not listed[UI_KEY] & (listed[ACT_KEY] | listed[EV_KEY])
        and not any(use(key, tool, conversation="D1", text=line)[0] for key in (ACT_KEY, EV_KEY))
    )
    before = len(fake.messages)
    wrote = use(UI_KEY, tool, conversation="D1", text=line)[0]
    wrote = wrote and use(UI_KEY, tool, conversation="C1", user="alice", text=line)[0]
    nobody = use(UI_KEY, tool, conversation="C1", text=line)[0]
    posted = fake.messages[before:]
    checks["line_posted_ok"] = (
        wrote
        and not nobody
        and [(m["channel"], m["blocks"][0]["text"]["text"]) for m in posted] == [("D1", line)]
        and line not in posted[0]["text"]
        and fake.ephemeral == [{"channel": "C1", "user": "alice", "text": line}]
    )
    use(EV_KEY, "set_posting", allowed=True)
    # ``posted_blocks`` is the fake's own record; Slack answers no such key.
    read = [
        (m["text"], m["blocks"])
        for m in json.loads(use(ACT_KEY, "read_history", conversation="D1")[1])["messages"]
    ]
    mark = posted[0]["blocks"][0]["block_id"]
    sent = json.loads(use(ACT_KEY, "send_message", conversation="D1", text=f"about {mark}")[1])
    edited = {
        ts: use(ACT_KEY, "update_message", conversation="D1", message_id=ts, text="changed")[0]
        for ts in (posted[0]["ts"], sent["message_id"])
    }
    checks["line_kept_from_the_bot_ok"] = (
        read == [(posted[0]["text"], [])]
        and list(edited.values()) == [False, True]
        and posted[0]["blocks"][0]["text"]["text"] == line
    )


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    sys.exit(main(Path(ap.parse_args().out)))
