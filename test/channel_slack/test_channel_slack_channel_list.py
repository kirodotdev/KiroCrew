"""The Slack server's channel list (``kirocrew_channel_slack.channel_list``) over HTTP.

The server is the real one (``create_server``) on loopback, with the fake Slack
(``scripts/channel_slack/fake_slack.py``) as its Slack; the caller is the host's own
client (``McpHttpClient``) with each of the three keys.
"""

from __future__ import annotations

import json
import sys
import threading
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from slack_sdk.errors import SlackApiError

from kiro_crew.channel_host.mcp_http import ChannelServerError, McpHttpClient
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, wait_until
from kirocrew_channel_kit.guard import Guard, Keys
from kirocrew_channel_kit.harness import fill_schemas
from kirocrew_channel_slack import channel_list, private_line
from kirocrew_channel_slack.server import create_server

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts" / "channel_slack"))
from fake_slack import BOT_USER, FakeSlack, serve  # noqa: E402

pytestmark = pytest.mark.xdist_group("slack_channel_list_server")


@dataclass
class Running:
    fake: FakeSlack
    url: str


def _serve(mcp: Any) -> tuple[Any, threading.Thread, str]:
    import uvicorn

    app = mcp.streamable_http_app(host="127.0.0.1")
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=0, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    wait_until(lambda: server.started, describe=lambda: "server did not start")
    port = server.servers[0].sockets[0].getsockname()[1]
    return server, thread, f"http://127.0.0.1:{port}/mcp"


def _stop(server: Any, thread: threading.Thread, monkeypatch: pytest.MonkeyPatch) -> None:
    from sse_starlette.sse import AppStatus

    monkeypatch.setattr(AppStatus, "should_exit", True)
    server.should_exit = True
    thread.join(FALLBACK_TIMEOUT_SECS)


def _env(tmp_path: Path, fake: FakeSlack, ui: bool = True) -> dict[str, str]:
    env = {
        "SLACK_API_BASE": fake.base + "/api/",
        "SLACK_BOT_TOKEN": "xoxb-fake",
        "SLACK_BOT_USER_ID": BOT_USER,
        "CHANNEL_STATE_DIR": str(tmp_path / "state"),
        "CHANNEL_ACTION_KEYS": json.dumps({"act": "momo"}),
        "CHANNEL_EVENT_KEYS": json.dumps({"ev": "momo"}),
        "CHANNEL_ALLOW_SENDERS": json.dumps({"momo": ["alice"]}),
    }
    if ui:
        env["CHANNEL_UI_KEYS"] = json.dumps({"ui": "crew-api"})
    return env


def _running(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ui: bool) -> Iterator[Running]:
    fake = FakeSlack("xoxb-fake")
    # A short hold on the fake's stand-in for Socket Mode, so the server stops at once.
    monkeypatch.setattr(fake, "poll", lambda offset, timeout: FakeSlack.poll(fake, offset, 0.2))
    srv = serve(fake)
    server, thread, url = _serve(create_server(_env(tmp_path, fake, ui)))
    try:
        yield Running(fake, url)
    finally:
        _stop(server, thread, monkeypatch)
        srv.shutdown()
        srv.server_close()


@pytest.fixture
def slack(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Running]:
    yield from _running(tmp_path, monkeypatch, ui=True)


@pytest.fixture
def slack_no_ui(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Running]:
    yield from _running(tmp_path, monkeypatch, ui=False)


async def _call(url: str, key: str, tool: str = channel_list.TOOL) -> dict[str, Any]:
    async with McpHttpClient(url, key) as client:
        return await client.call_tool(tool, {}, timeout=FALLBACK_TIMEOUT_SECS)


async def _tools(url: str, key: str) -> set[str]:
    async with McpHttpClient(url, key) as client:
        listed = await client.request("tools/list", {}, FALLBACK_TIMEOUT_SECS)
    return {t["name"] for t in listed.get("tools", [])}


def _channel(cid: str, name: str, member: bool = True, private: bool = False) -> dict[str, Any]:
    return {
        "id": cid,
        "name": name,
        "is_private": private,
        "members": [BOT_USER] if member else ["alice"],
    }


@pytest.mark.asyncio
async def test_the_ui_key_lists_every_page_of_public_channels_the_bot_is_in(
    slack: Running, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(channel_list, "PAGE_LIMIT", 2)
    slack.fake.channels = [
        _channel("C3", "zeta"),
        _channel("C1", "alpha"),
        _channel("G1", "secret", private=True),
        _channel("C9", "not-in", member=False),
        _channel("C2", "Beta"),
        _channel("C4", "gamma"),
        _channel("C5", "delta"),
    ]
    got = await _call(slack.url, "ui")
    assert got == {
        "channels": [
            {"id": "C1", "name": "alpha"},
            {"id": "C2", "name": "Beta"},
            {"id": "C5", "name": "delta"},
            {"id": "C4", "name": "gamma"},
            {"id": "C3", "name": "zeta"},
        ],
        "complete": True,
        "private_listed": False,
    }


@pytest.mark.asyncio
async def test_no_public_channel_is_an_empty_complete_list(slack: Running) -> None:
    slack.fake.channels = [_channel("G1", "secret", private=True)]
    assert await _call(slack.url, "ui") == {
        "channels": [],
        "complete": True,
        "private_listed": False,
    }


@pytest.mark.asyncio
async def test_a_list_past_the_page_cap_says_it_is_not_complete(
    slack: Running, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(channel_list, "PAGE_LIMIT", 1)
    monkeypatch.setattr(channel_list, "MAX_PAGES", 2)
    slack.fake.channels = [_channel(f"C{n}", f"c{n}") for n in range(3)]
    got = await _call(slack.url, "ui")
    assert [c["id"] for c in got["channels"]] == ["C0", "C1"]
    assert got["complete"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("error", "reason"),
    [
        ("missing_scope", "missing_permission"),
        ("token_revoked", "signed_out"),
        ("internal_error", "slack_error"),
    ],
)
async def test_a_slack_error_is_a_reason_code_never_slack_text(
    slack: Running, error: str, reason: str
) -> None:
    slack.fake.channels = [_channel("C1", "alpha")]
    slack.fake.fail["users.conversations"] = error
    got = await _call(slack.url, "ui")
    assert got == {"reason": reason}


@pytest.mark.asyncio
async def test_the_list_tool_is_only_the_ui_keys(slack: Running) -> None:
    # Neither a bot's action key nor its events key sees or calls it.
    for key in ("act", "ev"):
        assert channel_list.TOOL not in await _tools(slack.url, key)
        with pytest.raises(ChannelServerError):
            await _call(slack.url, key)
    # The UI key sees it alone: no model tool, no harness tool.
    assert await _tools(slack.url, "ui") == {channel_list.TOOL, private_line.TOOL}
    for tool in ("send_message", "read_history", "set_posting"):
        with pytest.raises(ChannelServerError, match="no tool"):
            await _call(slack.url, "ui", tool)


@pytest.mark.asyncio
async def test_the_ui_key_does_not_reach_the_events_extension(slack: Running) -> None:
    async with McpHttpClient(slack.url, "ui") as client:
        with pytest.raises(ChannelServerError):
            await client.request("events/list", {}, FALLBACK_TIMEOUT_SECS)
    async with McpHttpClient(slack.url, "ev") as client:
        listed = await client.request("events/list", {}, FALLBACK_TIMEOUT_SECS)
    assert listed.get("events")


@pytest.mark.asyncio
async def test_a_server_without_ui_keys_takes_no_ui_caller(slack_no_ui: Running) -> None:
    slack_no_ui.fake.channels = [_channel("C1", "alpha")]
    with pytest.raises(ChannelServerError, match="not allowed"):
        await _call(slack_no_ui.url, "ui")
    assert channel_list.TOOL not in await _tools(slack_no_ui.url, "act")


def test_over_the_relay_the_answer_is_relay_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    import anyio

    fake = FakeSlack("xoxb-fake")
    fake.channels = [_channel("C1", "alpha")]
    srv = serve(fake)
    server, thread, url = _serve(_mini(fake, relay=True))
    try:
        assert anyio.run(_call, url, "ui") == {"reason": "relay_mode"}
        # Nothing was asked of Slack.
        assert fake.calls == []
    finally:
        _stop(server, thread, monkeypatch)
        srv.shutdown()
        srv.server_close()


def _mini(fake: FakeSlack, relay: bool = False, posture: Any = None, now: Any = None) -> Any:
    """The tool alone behind the real Guard, on the fake Slack."""
    import time

    from mcp.server.mcpserver import MCPServer
    from slack_sdk.web import WebClient

    keys = Keys({"act": "momo"}, {"ev": "momo"}, {"ui": "crew-api"})
    schemas: dict[str, tuple[str, frozenset[str]]] = {}
    mcp: MCPServer[Any] = MCPServer("t", middleware=[Guard(keys, schemas)])
    client = WebClient(token="xoxb-fake", base_url=fake.base + "/api/")
    channel_list.register(mcp, keys, client, relay, posture, now or time.monotonic)
    fill_schemas(mcp, schemas)
    return mcp


def _list_with(monkeypatch: pytest.MonkeyPatch, channels: list, **mini: Any) -> dict[str, Any]:
    """One UI read of *channels* through :func:`_mini`."""
    import anyio

    fake = FakeSlack("xoxb-fake")
    fake.channels = channels
    srv = serve(fake)
    server, thread, url = _serve(_mini(fake, **mini))
    try:
        return dict(anyio.run(_call, url, "ui"))
    finally:
        _stop(server, thread, monkeypatch)
        srv.shutdown()
        srv.server_close()


THREE = [_channel("C1", "alpha"), _channel("C2", "beta"), _channel("C3", "gamma")]
#: Gate programs the kit's PostureGate runs (argv + ``--serve``), one answer a line.
REFUSES_C2 = (
    "import json, sys\n"
    "for line in sys.stdin:\n"
    "    ids = json.loads(line)['ids']\n"
    "    print(json.dumps({'ok': ids.get('allowed_channel_ids') != 'C2'}), flush=True)\n"
)
GARBAGE = "import sys\nfor line in sys.stdin:\n    print('not json', flush=True)\n"
NOT_A_BOOL = "import sys\nfor line in sys.stdin:\n    print('{\"ok\": 1}', flush=True)\n"
DIES = "import sys\nsys.exit(0)\n"


def _gate(tmp_path: Path, program: str) -> Any:
    from kirocrew_channel_kit.posture import PostureGate

    script = tmp_path / "gate.py"
    script.write_text(program, encoding="utf-8")
    return PostureGate({"argv": [sys.executable, str(script)], "env": {}})


def _close(gate: Any) -> None:
    if gate._proc is not None:
        gate._proc.kill()
        gate._proc.wait()


def test_a_channel_the_policy_really_refuses_is_left_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    gate = _gate(tmp_path, REFUSES_C2)
    try:
        got = _list_with(monkeypatch, THREE, posture=gate)
    finally:
        _close(gate)
    assert [c["id"] for c in got["channels"]] == ["C1", "C3"]
    assert got["complete"] is True


@pytest.mark.parametrize(
    "program", [DIES, GARBAGE, NOT_A_BOOL], ids=["dies", "garbage", "not-a-bool"]
)
def test_a_gate_with_no_answer_fails_the_read_never_an_empty_list(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, program: str
) -> None:
    gate = _gate(tmp_path, program)
    try:
        got = _list_with(monkeypatch, THREE, posture=gate)
        # The gate's own yes-or-no for every other caller is unchanged: not a yes.
        assert gate.permits({"allowed_channel_ids": "C1"}) is False
        assert gate.answer({"allowed_channel_ids": "C1"}) is None
    finally:
        _close(gate)
    assert got == {"reason": "server_error"}


def test_the_gate_answers_yes_no_or_nothing(tmp_path: Path) -> None:
    from kirocrew_channel_kit.posture import PostureGate

    gate = _gate(tmp_path, REFUSES_C2)
    try:
        assert gate.conversation_answer("C1") is True
        assert gate.conversation_answer("C2") is False
        assert gate.conversation("C2") is False
    finally:
        _close(gate)
    assert PostureGate(None).answer({"allowed_channel_ids": "C1"}) is None


class _Clock:
    """A clock that moves only when a test says so."""

    def __init__(self) -> None:
        self.t = 0.0

    def __call__(self) -> float:
        return self.t


def test_at_the_limit_only_checked_channels_come_back_not_complete(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = _Clock()

    class _SlowGate:
        def conversation_answer(self, conversation: str) -> bool:
            # The first question takes the whole read's time.
            clock.t += channel_list.READ_LIMIT_S
            return True

    got = _list_with(monkeypatch, THREE, posture=_SlowGate(), now=clock)
    assert got["channels"] == [{"id": "C1", "name": "alpha"}]
    assert got["complete"] is False


def test_nothing_found_out_before_the_limit_is_timed_out(monkeypatch: pytest.MonkeyPatch) -> None:
    clock = _Clock()

    class _SlowGate:
        def conversation_answer(self, conversation: str) -> bool:
            clock.t += channel_list.READ_LIMIT_S
            return False

    got = _list_with(monkeypatch, THREE, posture=_SlowGate(), now=clock)
    assert got == {"reason": "timed_out"}


def test_the_limits_leave_the_check_room_inside_the_hosts_call() -> None:
    from slack_sdk.http_retry.builtin_handlers import RateLimitErrorRetryHandler
    from slack_sdk.web import WebClient

    read = channel_list.reader(WebClient(token="t", base_url="http://127.0.0.1:9/api/"))
    assert not any(isinstance(h, RateLimitErrorRetryHandler) for h in read.retry_handlers)
    assert read.timeout == channel_list.PAGE_TIMEOUT_S
    # A page started at the last moment, at its slowest, still leaves the check its time,
    # and the whole read ends before ui_call's 30 s.
    last_start = channel_list.READ_LIMIT_S - channel_list.FILTER_S - channel_list.PAGE_WORST_S
    assert last_start > 0
    assert channel_list.READ_LIMIT_S < 30


def test_no_page_starts_after_the_last_start() -> None:
    clock = [0.0]

    class _Slow:
        def users_conversations(self, **kw: Any) -> Any:
            # This page ends past the last start.
            clock[0] += 11.0
            return {
                "channels": [{"id": "C1", "name": "a"}],
                "response_metadata": {"next_cursor": "1"},
            }

    got = channel_list.joined_channels(_Slow(), lambda: clock[0], 10.0)  # type: ignore[arg-type]
    assert got == {
        "channels": [{"id": "C1", "name": "a"}],
        "complete": False,
        "private_listed": False,
    }


class _Raising:
    def __init__(self, exc: Exception) -> None:
        self.exc = exc

    def users_conversations(self, **kw: Any) -> Any:
        raise self.exc


def test_slack_not_answering_is_unreachable() -> None:
    got = channel_list.joined_channels(_Raising(TimeoutError()))  # type: ignore[arg-type]
    assert got == {"reason": "slack_unreachable"}


def test_a_429_is_rate_limited() -> None:
    response = type("R", (), {"status_code": 429, "get": lambda self, k, d=None: "ratelimited"})()
    exc = SlackApiError("slack said no: xoxb-secret", response)
    got = channel_list.joined_channels(_Raising(exc))  # type: ignore[arg-type]
    assert got == {"reason": "rate_limited"}


def test_every_reason_the_server_gives_is_one_the_route_knows() -> None:
    from kiro_crew.dashboard.handlers.bot_channel_list import ERRORS, TOOL

    assert channel_list.REASONS <= set(ERRORS)
    assert TOOL == channel_list.TOOL


def test_a_slack_row_with_no_id_is_a_slack_error() -> None:
    class _Odd:
        def users_conversations(self, **kw: Any) -> Any:
            return {"channels": [{"id": "C1", "name": "a"}, {"name": "no id"}]}

    assert channel_list.joined_channels(_Odd()) == {"reason": "slack_error"}  # type: ignore[arg-type]
