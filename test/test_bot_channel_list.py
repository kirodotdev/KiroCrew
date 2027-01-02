"""The public Slack channels a Bot's connection is in (``/api/members/{slug}/channels/slack/joined``).

The route resolves the Bot to its own Slack entry and asks that entry's server
through the host's UI key (``channel_host.boot.ui_call``, stood in for here); the
server side is ``test/channel_slack/test_channel_slack_channel_list.py``.
"""

from __future__ import annotations

import sys
from unittest.mock import AsyncMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from kiro_crew import bot_channels
from kiro_crew.channel_host import boot
from kiro_crew.channel_host.mcp_http import ChannelServerError, ChannelServerUnreachable
from kiro_crew.channel_host.settings import entry_fingerprint
from kiro_crew.config.loader import KiroCrewAgentConfig, KiroCrewConfig

MOMO = "momo"
OTHER = "nina"
URL = f"/api/members/{MOMO}/channels/slack/joined?member={MOMO}"
LISTED = {
    "channels": [{"id": "C1", "name": "general"}],
    "complete": True,
    "private_listed": False,
}


def _entry(slug: str) -> dict:
    parsed = bot_channels.parse_request(
        "slack",
        {
            "tokens": {"bot_token": "xoxb-t", "app_token": "xapp-t"},
            "allow_senders": ["W0177LYHHB9"],
        },
        creating=True,
    )
    return bot_channels.build_entry(
        "slack", slug, slug, parsed, now=5.0, rev="r1", current=None, python=sys.executable
    )


def _cfg(servers: dict) -> KiroCrewConfig:
    cfg = KiroCrewConfig.load()
    cfg.agents = {
        MOMO: KiroCrewAgentConfig(kiro_agent="kirocrew", description="Momo"),
        OTHER: KiroCrewAgentConfig(kiro_agent="kirocrew", description="Nina"),
    }
    cfg.channel_servers.servers = servers
    return cfg


def _app() -> web.Application:
    from kiro_crew.dashboard.handlers import bot_channel_list

    @web.middleware
    async def _auth(request: web.Request, handler):
        if "app" not in request:
            request["app"] = ""
        return await handler(request)

    app = web.Application(middlewares=[_auth])
    bot_channel_list.register(app)
    return app


HANDLER = "kiro_crew.dashboard.handlers.bot_channel_list"


async def _get(
    *,
    owner: bool = True,
    servers: dict | None = None,
    call: AsyncMock | None = None,
    denied: frozenset[str] = frozenset(),
    url: str = URL,
    applied: dict | None = None,
    permitted: bool = True,
    audit: list | None = None,
    gate: AsyncMock | None = None,
) -> tuple[int, dict]:
    def answer(*_args, **_kw):
        return None if owner else web.json_response({"error": "owner only"}, status=403)

    servers = {"slack-momo": _entry(MOMO)} if servers is None else servers
    cfg = _cfg(servers)
    if applied is None:
        applied = {name: entry_fingerprint(raw) for name, raw in servers.items()}
    rows = [] if audit is None else audit
    with (
        patch(
            "kiro_crew.dashboard.handlers.bot_channels.require_owner_dashboard_request",
            new=gate or AsyncMock(side_effect=answer),
        ),
        patch.object(KiroCrewConfig, "load", return_value=cfg),
        patch.object(boot, "_ui_call", call),
        patch.object(boot, "host_denied", denied),
        patch.object(boot, "host_entries", applied),
        patch(f"{HANDLER}._slack_permitted", return_value=permitted),
        patch(
            f"{HANDLER}._audit",
            side_effect=lambda req, res, out, err="": rows.append((res, out, err)),
        ),
    ):
        async with TestClient(TestServer(_app())) as client:
            response = await client.get(url)
            return response.status, await response.json()


@pytest.mark.asyncio
async def test_the_owner_gets_the_channels_of_the_bots_own_connection() -> None:
    call = AsyncMock(return_value=LISTED)
    servers = {"slack-momo": _entry(MOMO), "slack-nina": _entry(OTHER)}
    status, body = await _get(servers=servers, call=call)
    assert status == 200
    assert body == LISTED
    call.assert_awaited_once_with("slack-momo", "list_joined_channels", {})


@pytest.mark.asyncio
async def test_a_request_cannot_name_another_server() -> None:
    call = AsyncMock(return_value=LISTED)
    servers = {"slack-momo": _entry(MOMO), "slack-nina": _entry(OTHER)}
    await _get(servers=servers, call=call, url=URL + "&server=slack-nina")
    call.assert_awaited_once_with("slack-momo", "list_joined_channels", {})


@pytest.mark.asyncio
async def test_a_non_owner_is_refused_and_nothing_is_asked() -> None:
    call = AsyncMock(return_value=LISTED)
    status, _ = await _get(owner=False, call=call)
    assert status == 403
    call.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_bot_with_no_slack_connection_is_404() -> None:
    call = AsyncMock(return_value=LISTED)
    status, body = await _get(servers={"slack-nina": _entry(OTHER)}, call=call)
    assert (status, body["code"]) == (404, "no_slack_connection")
    call.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_denied_connection_is_not_asked() -> None:
    call = AsyncMock(return_value=LISTED)
    status, body = await _get(call=call, denied=frozenset({"slack-momo"}))
    assert (status, body["code"]) == (409, "denied")
    call.assert_not_awaited()


@pytest.mark.asyncio
async def test_no_host_running_is_a_reason_code() -> None:
    status, body = await _get(call=None)
    assert (status, body["code"]) == (409, "host_not_running")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("raised", "code"),
    [
        (OSError("channel server 'slack-momo' is not running"), "server_stopped"),
        # Its process died and the host has not noticed yet: the port refuses.
        (ChannelServerUnreachable("ClientConnectorError"), "server_stopped"),
        (ChannelServerError("xoxb-leak and raw text"), "server_error"),
    ],
)
async def test_a_stopped_or_failing_server_is_a_reason_code(raised: Exception, code: str) -> None:
    status, body = await _get(call=AsyncMock(side_effect=raised))
    assert body["code"] == code
    assert status in (409, 502)
    assert "xoxb" not in str(body) and "channels" not in body


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "reason",
    [
        "relay_mode",
        "missing_permission",
        "signed_out",
        "rate_limited",
        "slack_error",
        "slack_unreachable",
        "timed_out",
        "server_error",
    ],
)
async def test_the_servers_reason_is_passed_on_never_an_empty_list(reason: str) -> None:
    status, body = await _get(call=AsyncMock(return_value={"reason": reason}))
    assert body["code"] == reason
    assert status in (409, 502)
    assert "channels" not in body


@pytest.mark.asyncio
async def test_an_unknown_reason_is_a_server_error() -> None:
    status, body = await _get(call=AsyncMock(return_value={"reason": "Slack said <b>no</b>"}))
    assert (status, body["code"]) == (502, "server_error")
    assert "Slack said" not in str(body)


@pytest.mark.asyncio
async def test_boot_ui_call_needs_a_running_host() -> None:
    with patch.object(boot, "_ui_call", None), pytest.raises(RuntimeError):
        await boot.ui_call("slack-momo", "list_joined_channels", {})


@pytest.mark.asyncio
async def test_boot_ui_call_is_set_while_a_host_runs_and_cleared_after(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    from test_channel_host_apply import OWNER
    from test_channel_host_apply import _entry as host_entry
    from test_channel_host_apply import _running_host

    assert boot._ui_call is None
    async with _running_host(monkeypatch, tmp_path, {"slack-momo": host_entry([OWNER])}):
        assert boot._ui_call is not None
    assert boot._ui_call is None


@pytest.mark.asyncio
async def test_the_gate_is_the_connection_reads_own() -> None:
    gate = AsyncMock(return_value=None)
    await _get(call=AsyncMock(return_value=LISTED), gate=gate)
    # The sibling GET /api/members/{slug}/channels asks the same, in the same words.
    assert gate.await_args.args[1:] == ("members.channels.read",)
    assert gate.await_args.kwargs == {}


@pytest.mark.asyncio
async def test_no_host_is_host_not_running_not_a_changed_entry() -> None:
    call = AsyncMock(return_value=LISTED)
    status, body = await _get(call=call, applied={})
    assert (status, body["code"]) == (409, "host_not_running")
    call.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_change_the_host_does_not_run_yet_is_not_asked() -> None:
    call = AsyncMock(return_value=LISTED)
    status, body = await _get(call=call, applied={"slack-momo": "an older entry"})
    assert (status, body["code"]) == (409, "restart_needed")
    call.assert_not_awaited()


@pytest.mark.asyncio
async def test_slack_denied_by_the_policy_now_is_not_asked() -> None:
    call = AsyncMock(return_value=LISTED)
    status, body = await _get(call=call, permitted=False)
    assert (status, body["code"]) == (409, "denied")
    call.assert_not_awaited()


@pytest.mark.asyncio
async def test_each_read_is_audited_without_its_channels() -> None:
    rows: list = []
    await _get(call=AsyncMock(return_value=LISTED), audit=rows)
    await _get(call=AsyncMock(return_value={"reason": "signed_out"}), audit=rows)
    await _get(call=AsyncMock(), applied={"slack-momo": "an older entry"}, audit=rows)
    await _get(call=AsyncMock(), servers={"slack-nina": _entry(OTHER)}, audit=rows)
    assert rows == [
        ("momo/slack-momo", "success", ""),
        ("momo/slack-momo", "failed", "signed_out"),
        ("momo/slack-momo", "failed", "restart_needed"),
        ("momo/", "failed", "no_slack_connection"),
    ]
    assert "general" not in str(rows) and "C1" not in str(rows)


@pytest.mark.parametrize("permitted", [True, False])
def test_the_policy_is_asked_as_the_start_gate_asks_but_writes_no_start_row(
    permitted: bool,
) -> None:
    from types import SimpleNamespace

    from kiro_crew.dashboard.handlers import bot_channel_list
    from kiro_crew.platform.governance_profiles import HOST_SESSION_KEY

    decision = SimpleNamespace(permitted=permitted)
    with (
        patch(
            "kiro_crew.platform.governance_profiles.governance_permits", return_value=decision
        ) as asked,
        patch(
            "kiro_crew.slack.gateway_runtime.channel_lifecycle._channel_transport_permitted"
        ) as start_gate,
    ):
        assert bot_channel_list._slack_permitted() is permitted
    asked.assert_called_once_with(
        "channels", "slack", session_key=HOST_SESSION_KEY, fail_closed=True
    )
    start_gate.assert_not_called()


def test_a_policy_that_cannot_be_read_refuses() -> None:
    from kiro_crew.dashboard.handlers import bot_channel_list

    with patch(
        "kiro_crew.platform.governance_profiles.governance_permits", side_effect=RuntimeError
    ):
        assert bot_channel_list._slack_permitted() is False


def test_with_no_channels_policy_slack_is_permitted() -> None:
    from kiro_crew.dashboard.handlers import bot_channel_list

    assert bot_channel_list._slack_permitted() is True


@pytest.mark.asyncio
async def test_a_policy_deny_still_writes_the_reads_own_row() -> None:
    rows: list = []
    await _get(call=AsyncMock(return_value=LISTED), permitted=False, audit=rows)
    assert rows == [("momo/slack-momo", "failed", "denied")]


@pytest.mark.asyncio
@pytest.mark.parametrize("channels", ["C1", [{"name": "no id"}], [{"id": ""}], ["C1"]])
async def test_an_answer_it_cannot_read_is_a_server_error_not_fewer_channels(channels) -> None:
    answer = {"channels": channels, "complete": True, "private_listed": False}
    status, body = await _get(call=AsyncMock(return_value=answer))
    assert (status, body["code"]) == (502, "server_error")
