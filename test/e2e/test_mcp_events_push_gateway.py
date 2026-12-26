"""Pushed MCP events (``events/stream``) on a real gateway: each event wakes the chat once,
across a ``kill -9`` of the server and of the gateway itself.

The setup of ``test_mcp_events_gateway.py`` (a real gateway on the packaged fake ACP
backend, one local MCP server routed through its MCP gateway, the stub claimed for the
chat's session), with ``fake_push_events_server.py`` as the server: it offers its event
type by push only, so a holder that could only poll could not subscribe at all. Every
frame the server wrote is then checked against the pinned official schema.

Gated like the other real-gateway modules (``docs/ci/e2e-gate.md``): ``KIROCREW_E2E``
lifts the skip, and the module runs with ``-n0``.
"""

from __future__ import annotations

import asyncio
import json
import os
import signal
from pathlib import Path

import jsonschema
import pytest
from e2e.test_crew_api_chat_list_events import _dash
from e2e.test_gateway_boot_matrix import _await_memory_recovery, _Client
from e2e.test_mcp_events_gateway import (
    _TEXT,
    AGENT,
    EVENT,
    SERVER,
    _attest,
    _booted,
    _call,
    _served,
    _settled,
    _state,
    _stub,
    _stub_entry,
    _wakes_in,
)
from fake_pool_mcp_server import recorded

from kiro_crew import platform_compat as pc
from kiro_crew.testing.fake_acp_backend import SLOW_HOLD_DIR_ENV, slow_hold_path, slow_hold_trigger
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, wait_until

pytestmark = [
    pytest.mark.skipif(
        not os.environ.get("KIROCREW_E2E"),
        reason="Boots a real gateway. Set KIROCREW_E2E=1 to run.",
    ),
    pytest.mark.skipif(pc.IS_WINDOWS, reason="claims resolve the peer's ancestry via SO_PEERCRED"),
]

SCHEMA = json.loads(
    (
        Path(__file__).resolve().parents[1] / "fixtures" / "mcp_events_schema" / "schema.json"
    ).read_text(encoding="utf-8")
)
_DEFS = {
    "notifications/events/active": "EventsActiveNotification",
    "notifications/events/event": "EventNotification",
    "notifications/events/heartbeat": "EventsHeartbeatNotification",
}


def _happen(events_file: Path, n: int) -> None:
    with events_file.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps({"eventId": f"e{n}", "topic": "a", "data": {"n": n}}) + "\n")


def _woken(gateway: object, chat: str, n: int, what: object) -> None:
    wait_until(
        lambda: _wakes_in(gateway, chat) >= n,  # type: ignore[arg-type]
        timeout=FALLBACK_TIMEOUT_SECS,
        # A read while the wake's own turn runs answers 409: read again.
        ignoring=(AssertionError,),
        describe=what,  # type: ignore[arg-type]
    )


@pytest.mark.timeout(900)
def test_each_pushed_event_wakes_the_chat_once_across_kills(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.dashboard.chat_utils_slots import session_key_for

    monkeypatch.setenv(SLOW_HOLD_DIR_ENV, str(tmp_path))
    events_file = tmp_path / "events.jsonl"
    events_file.write_text("")
    frames = tmp_path / "frames.jsonl"
    env = {"FAKE_POOL_PUSH": "1", "FAKE_PUSH_FRAME_LOG": str(frames)}
    loop = asyncio.new_event_loop()
    stub = None
    try:
        with _booted(events_file, env) as (handle, client):
            gateway = _served(handle, client)
            before = gateway._chat_ids()
            key = _dash(gateway, "POST", "/api/chat/slots", {"agent": AGENT})["key"]
            (chat,) = gateway._chat_ids() - before
            _dash(
                gateway,
                "POST",
                "/api/chat?ws=1",
                {"slot": key, "message": f"{slow_hold_trigger('subscribe')}\nplease hold"},
            )
            session_key = session_key_for(key, "")
            token = _attest(handle.home, session_key)
            stub = loop.run_until_complete(
                _stub(_stub_entry(handle.home), handle.home, session_key, token)
            )
            args = {"server": SERVER, "event": EVENT, "arguments": {"topic": "a"}, "text": _TEXT}
            body = {"op": "subscribe", **args, "tool": "subscribe", "args": args}
            said = wait_until(
                lambda: (lambda text: text if text.startswith("Subscribed.") else "")(
                    _call(handle, session_key, token, body)
                ),
                timeout=FALLBACK_TIMEOUT_SECS,
            )
            Path(slow_hold_path(str(tmp_path), "subscribe")).write_text("go")

            _happen(events_file, 1)
            _woken(gateway, chat, 1, lambda: f"no wake; {said!r}; " + _state(handle, gateway, chat))
            wait_until(lambda: _settled(handle.home, "1"), timeout=FALLBACK_TIMEOUT_SECS)

            # The server is killed mid-stream; the daemon starts it again.
            launches = recorded(events_file.with_suffix(".launches"))
            os.kill(int(launches[-1]), signal.SIGKILL)
            _happen(events_file, 2)
            _woken(gateway, chat, 2, lambda: "no wake after the server kill")
            wait_until(lambda: _settled(handle.home, "2"), timeout=FALLBACK_TIMEOUT_SECS)

            # The gateway itself is killed mid-stream and started again on its data home.
            os.kill(handle.proc.pid, signal.SIGKILL)
            handle = handle.restart()
            client = _Client(handle.port, handle.token)
            client.diagnostics = handle.diagnostics
            _await_memory_recovery(client)
            gateway = _served(handle, client)
            _happen(events_file, 3)
            _woken(gateway, chat, 3, lambda: "no wake after the gateway kill")
            wait_until(lambda: _settled(handle.home, "3"), timeout=FALLBACK_TIMEOUT_SECS)
            wakes = wait_until(
                lambda: _wakes_in(gateway, chat) or None,
                timeout=FALLBACK_TIMEOUT_SECS,
                ignoring=(AssertionError,),
            )
            assert wakes == 3
    finally:
        if stub is not None:
            loop.run_until_complete(stub.close())
        loop.close()
    events = 0
    for line in frames.read_text(encoding="utf-8").splitlines():
        frame = json.loads(line)
        name = _DEFS.get(frame.get("method"))
        if name is not None:
            jsonschema.validate(frame, {"$ref": f"#/$defs/{name}", "$defs": SCHEMA["$defs"]})
            events += frame["method"].endswith("/event")
    # Each event pushed at least once; a stream reopened after a kill may push one again,
    # and the chat still woke once for it.
    assert events >= 3
    print(json.dumps({"subscribe": said, "wakes": 3, "pushed_events": events}))
