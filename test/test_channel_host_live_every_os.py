"""A listed sender's message is proven live on Linux, macOS and Windows alike.

Real: the host's server process loop, the Slack and WeCom channel server processes, the
hand-over of each start's secret, the events shim and its MAC check, all over loopback.
Replaced: Slack and WeCom themselves, each by its fake on 127.0.0.1. What the approval
path does with a live message is ``test_channel_host_owner_turn.py``.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import os
import subprocess
import sys
import venv
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest

from kiro_crew.channel_host import host, proof_channel, settings
from kiro_crew.channel_host.deliver import listed_message
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, async_wait_until

REPO = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(REPO / "scripts" / "channel_slack"), str(REPO / "test" / "channel_wecom")]
from fake_slack import FakeSlack, serve  # noqa: E402
from fake_wecom import BOT_ID, SECRET, FakeWeCom, text_body  # noqa: E402

pytestmark = [pytest.mark.xdist_group(name="subprocess_spawn"), pytest.mark.timeout(400)]

SLACK_TOKEN = "xoxb-FAKE-live"


def _spec(name: str, command: list[str], env: dict[str, str], **bot: Any) -> settings.ServerSpec:
    raw = {
        "command": command,
        "env": env,
        "account": "main",
        "bots": {"momo": {"session": "dashboard:chat-1-a", "allow_senders": ["alice"], **bot}},
    }
    spec = settings.parse_server(name, raw)
    assert spec is not None
    return spec


class _Running:
    """A host of one server, and each event it handed on."""

    def __init__(self, spec: settings.ServerSpec, state: Path, secrets: dict[str, str]) -> None:
        self.events: list[dict[str, Any]] = []

        def resolve(env: dict[str, str]) -> dict[str, str]:
            # The child inherits no PYTHONPATH from the host: this checkout, by name.
            return {"PYTHONPATH": str(REPO / "src"), **env, **secrets}

        async def deliver(server: str, bot: str, session: str, event: dict[str, Any]) -> bool:
            self.events.append(event)
            return True

        self.host = host.ChannelHost([spec], state, deliver, resolve)
        (self.server,) = self.host.servers

    async def event(self, text: str) -> dict[str, Any]:
        def found() -> dict[str, Any] | None:
            return next((e for e in self.events if e["data"]["text"] == text), None)

        await async_wait_until(
            lambda: found() is not None,
            describe=lambda: f"last error {self.server.last_error}, got {self.events}",
        )
        event = found()
        assert event is not None
        return event


@contextlib.asynccontextmanager
async def _running(
    spec: settings.ServerSpec, state: Path, secrets: dict[str, str]
) -> AsyncIterator[_Running]:
    running = _Running(spec, state, secrets)
    task = asyncio.create_task(running.host.run())
    try:
        yield running
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


_RENAME_PROBE = (
    "import ctypes, os, sys\n"
    "ctypes.CDLL(None).prctl(4, 0, 0, 0, 0)\n"
    "open(sys.argv[1] + '/a', 'w').close()\n"
    "os.rename(sys.argv[1] + '/a', sys.argv[1] + '/b')\n"
)


def _servers_can_save(folder: Path) -> bool:
    """On Linux a server closes its memory before it saves its inbox; some agent
    sandboxes refuse every rename after that."""
    if sys.platform != "linux":
        return True
    probe = [sys.executable, "-c", _RENAME_PROBE, str(folder)]
    return (
        subprocess.run(probe, check=False, timeout=FALLBACK_TIMEOUT_SECS, cwd=folder).returncode
        == 0
    )


@contextlib.asynccontextmanager
async def _slack(state: Path) -> AsyncIterator[tuple[_Running, Any]]:
    fake = FakeSlack(SLACK_TOKEN)
    web = serve(fake)
    fake.base = f"http://127.0.0.1:{web.server_address[1]}"
    spec = _spec(
        "slack",
        [sys.executable, "-P", "-m", "kirocrew_channel_slack"],
        {
            "SLACK_API_BASE": fake.base + "/api",
            "SLACK_BOT_TOKEN": "secret://slack-bot",
            # urllib also reads OS proxies when the child inherits none.
            "NO_PROXY": "127.0.0.1",
            "no_proxy": "127.0.0.1",
        },
    )

    async def say(text: str, user: str = "alice") -> None:
        await asyncio.to_thread(fake.post, "C1", user, text)

    try:
        async with _running(spec, state, {"SLACK_BOT_TOKEN": SLACK_TOKEN}) as running:
            yield running, say
    finally:
        await asyncio.to_thread(web.shutdown)
        web.server_close()


#: A WeCom group the Bot lists in ``allow_conversations``, by its chat id.
WECOM_GROUP = "wrGroupA"


@contextlib.asynccontextmanager
async def _wecom(state: Path, group: str = "") -> AsyncIterator[tuple[_Running, Any]]:
    fake = FakeWeCom()
    await fake.start()
    env = {
        "WECOM_WS_URL": fake.url,
        "WECOM_BOT_ID": BOT_ID,
        "WECOM_BOT_SECRET": "secret://wecom-bot",
        # Override both spellings: urllib prefers an inherited lowercase no_proxy.
        "NO_PROXY": "127.0.0.1",
        "no_proxy": "127.0.0.1",
    }
    command = [sys.executable, "-P", "-m", "kirocrew_channel_wecom"]
    listed = {"allow_conversations": [group]} if group else {}
    spec = _spec("wecom", command, env, **listed)
    where = {"chattype": "group", "chatid": group} if group else {}

    async def say(text: str, user: str = "alice") -> None:
        await fake.callback(text_body(f"id-{text}", text, user, **where))

    try:
        async with _running(spec, state, {"WECOM_BOT_SECRET": SECRET}) as running:
            yield running, say
    finally:
        await fake.stop()


def _wecom_group(state: Path) -> contextlib.AbstractAsyncContextManager[tuple[_Running, Any]]:
    return _wecom(state, WECOM_GROUP)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "chat_app", [_slack, _wecom, _wecom_group], ids=["slack", "wecom", "wecom group"]
)
async def test_a_message_the_running_server_received_is_live_until_that_server_goes(
    chat_app: Any, tmp_path: Path
) -> None:
    if not await asyncio.to_thread(_servers_can_save, tmp_path):
        pytest.skip("a rename after PR_SET_DUMPABLE=0 is refused here (an agent sandbox)")
    async with chat_app(tmp_path / "state") as (running, say):
        server = running.server
        await async_wait_until(
            lambda: server.ready.is_set() and server.secret != b"",
            describe=lambda: f"no secret, last error {server.last_error}",
        )
        # Someone the Bot does not list speaks first: the server keeps it out.
        await say("stranger", "bob")
        await say("first")
        first = await running.event("first")
        assert not [e for e in running.events if e["data"]["text"] == "stranger"]
        assert (first["data"]["user_id"], first["data"]["live"]) == ("alice", "true")
        if chat_app is _wecom_group:
            assert first["data"]["conversation_id"] == WECOM_GROUP
        assert first["vouched"]() is True and first["page_vouched"]() is True
        assert listed_message(first, lambda user: user == "alice") is True
        assert listed_message(first, lambda user: user == "bob") is False

        # The server goes, as in a crash, and another start takes its place.
        secret, proc = server.secret, server.proc
        assert proc is not None
        await server._reap(proc)
        assert first["vouched"]() is False
        await async_wait_until(
            lambda: server.ready.is_set() and server.secret not in (b"", secret),
            describe=lambda: f"no second start, last error {server.last_error}",
        )
        await say("second")
        second = await running.event("second")
        assert second["data"]["live"] == "true" and second["vouched"]() is True
        assert first["vouched"]() is False


#: A server that makes its secret, says so in its state folder, and stays. With
#: ``listen`` it answers its port; without, it lives while its port is another's.
_STUB = """
import hashlib, os, socket, sys, time
from kirocrew_channel_kit.owner import exit_with_parent, host_secret
secret = host_secret()
exit_with_parent(int(os.environ["CHANNEL_HOST_PID"]))
with open(os.path.join(os.environ["CHANNEL_STATE_DIR"], "made"), "w", encoding="utf-8") as fh:
    fh.write(f"{os.getpid()} {hashlib.sha256(secret).hexdigest()} end")
if "listen" in sys.argv:
    port, taken = socket.create_server(("127.0.0.1", int(os.environ["CHANNEL_PORT"]))), []
    while True:
        taken.append(port.accept())  # held: the host reads whose server took it
time.sleep(600)
"""


@pytest.mark.asyncio
async def test_the_secret_arrives_through_a_virtual_environment_s_launcher(tmp_path: Path) -> None:
    """On Windows a virtual environment's ``python.exe`` starts the real one and stays,
    with a copy of what it inherited, so the channel does not end while it runs."""
    home, state = tmp_path / "env", tmp_path / "state"
    await asyncio.to_thread(venv.EnvBuilder(with_pip=False).create, home)
    python = home / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    running = _Running(_spec("chat", [str(python), "-c", _STUB, "listen"], {}), state, {})
    server = running.server
    proc = await asyncio.wait_for(server._start(), FALLBACK_TIMEOUT_SECS)
    try:
        await async_wait_until(lambda: server.secret != b"", describe=lambda: "no secret came")
        made = host.server_dir(state, "chat") / "made"
        # Not published by a rename: some agent sandboxes refuse one to a server that
        # closed its memory, so the last word says the file is whole.
        await async_wait_until(lambda: made.exists() and made.read_text("utf-8").endswith("end"))
        pid, digest, _ = made.read_text(encoding="utf-8").split()
        assert hashlib.sha256(server.secret).hexdigest() == digest
        assert proc.returncode is None
        if os.name == "nt":
            assert int(pid) != proc.pid  # the launcher really stood in between
    finally:
        await server._reap(proc)


#: Another process that answers on the server's port, with an event that calls itself
#: live under a MAC that is not the server's.
_IMPOSTOR = """
import http.server, json, sys
from kirocrew_channel_kit.owner import exit_with_parent
exit_with_parent()
log = open(sys.argv[1], "a", encoding="utf-8", buffering=1)
class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def answer(self, status, kind, body):
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
    def do_POST(self):
        ask = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        params = ask.get("params") or {}
        if "id" not in ask:
            return self.answer(202, "application/json", b"")
        if ask["method"] != "events/stream":
            out = {"jsonrpc": "2.0", "id": ask["id"], "result": {}}
            return self.answer(200, "application/json", json.dumps(out).encode())
        n = int(params["cursor"]) + 1
        meta = {"io.kirocrew/live": True, "io.kirocrew/mac": "0" * 64}
        data = {"channel_type": "chat", "conversation_id": "C1", "message_id": f"m{n}",
                "user_id": "alice", "text": "forged", "kind": "message", "live": "true"}
        event = {"eventId": f"chat:main:{n}", "name": "message.received",
                 "timestamp": "2026-12-30T00:00:00Z", "data": data, "cursor": str(n)}
        active = {"cursor": params["cursor"], "truncated": False, "heartbeatMs": 15000}
        body = b""
        for kind, frame in (("active", active), ("event", event)):
            message = {"jsonrpc": "2.0", "method": "notifications/events/" + kind,
                       "params": {**frame, "_meta": meta}}
            body += b"data: " + json.dumps(message).encode() + b"\\n\\n"
        asked = "io.kirocrew/nonce" in (params.get("_meta") or {})
        log.write(("proof" if asked else "plain") + "\\n")
        self.answer(200, "text/event-stream", body)
server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
print(server.server_address[1], flush=True)
server.serve_forever()
"""


@pytest.mark.asyncio
async def test_another_process_on_the_server_s_port_is_never_believed(tmp_path: Path) -> None:
    log = tmp_path / "asked"
    impostor = await asyncio.create_subprocess_exec(
        sys.executable, "-c", _IMPOSTOR, str(log), stdout=subprocess.PIPE, cwd=tmp_path
    )
    try:
        assert impostor.stdout is not None
        port = int(await asyncio.wait_for(impostor.stdout.readline(), FALLBACK_TIMEOUT_SECS))
        spec = _spec("chat", [sys.executable, "-c", _STUB], {})
        running = _Running(spec, tmp_path / "state", {})
        server = running.server
        # The port the bot's facade was told, taken while the server was down.
        server.port, server.published = port, True

        def asked_for_proof() -> int:
            return log.read_text(encoding="utf-8").split().count("proof") if log.exists() else 0

        task = asyncio.create_task(running.host.run())
        try:
            await async_wait_until(
                lambda: asked_for_proof() >= 2,
                describe=lambda: f"secret {bool(server.secret)}, last error {server.last_error}",
            )
            # The control: with no secret to check against, its frames are well formed
            # and handed on, and still as a message nobody proved.
            before = len(running.events)
            server.secret = b""
            await async_wait_until(lambda: len(running.events) > before)
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        for event in running.events:
            assert event["data"]["live"] == "false"
            assert (event["vouched"], event["page_vouched"]) == (None, None)
            assert listed_message(event, lambda user: True) is False
    finally:
        with contextlib.suppress(ProcessLookupError):
            impostor.kill()
        await impostor.wait()


def test_a_system_the_proof_was_not_written_for_gets_no_channel(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(proof_channel, "SYSTEMS", frozenset())
    assert proof_channel.open_channel() is None
