"""``update_message``: the in-place edit of one of the bot's own Slack messages.

Three halves, each a separate way to ship a tool that looks right:

* the ADVERTISEMENT -- a descriptor the model is told about, and a registered
  validation schema so a missing key is a clean error instead of a KeyError out
  of the stdio loop;
* the TOOL -- an EDIT publishes new agent-authored text, so it carries
  ``send_message``'s outbound gates (strict identity, channel-agent containment,
  the ``capabilities.messaging`` and per-transport ``channels`` vets), not
  ``delete_message``'s bare shape checks;
* the ROUTE -- the endpoint redacts and sanitizes what it forwards, because the
  replacement content reaches Slack as-is, AND it is actually wired up: a handler
  nobody can reach 404s the tool, and a route absent from
  ``_STRICT_INTERNAL_API_PATHS`` ignores the internal secret and 403s it instead.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from redaction_structured_cases import ALNUM, b64url_json, github_classic, synth

from kiro_crew import mcp_core
from kiro_crew.dashboard.handlers.messaging import api_update_message
from kiro_crew.dashboard.server import _STRICT_INTERNAL_API_PATHS, _register_mcp_routes
from kiro_crew.mcp_core import _call_tool
from kiro_crew.mcp_tools.messaging import schemas
from kiro_crew.validation import (
    MCP_CORE_SCHEMAS,
    ValidationError,
    validate_mcp_tool_arguments,
    validate_tool_args,
)

_CHANNEL = "C0ABC123"
_TS = "1780088134.952549"
_SECRET = github_classic(seed=53)
_CALLER = "dashboard:chat-1-1"


def _slack_edits_only(_caller: str, transport: str, tool_name: str = "send_message") -> str | None:
    """A ``channels`` policy double that permits only an ``update_message`` on Slack."""
    if transport == "slack" and tool_name == "update_message":
        return None
    return f"{tool_name} via {transport} blocked by governance policy"


# ── The advertisement ──


def _descriptor() -> dict:
    return next(spec for spec in schemas() if spec["name"] == "update_message")


def test_tool_is_advertised_with_channel_and_ts_required() -> None:
    spec = _descriptor()
    assert spec["inputSchema"]["required"] == ["channel", "ts"]
    props = spec["inputSchema"]["properties"]
    assert {"channel", "ts", "text", "blocks"} == set(props)


def test_tool_has_a_validation_schema() -> None:
    """Unregistered, a missing key raises out of the stdio loop and kills the server."""
    assert "update_message" in MCP_CORE_SCHEMAS
    required = {f.name for f in MCP_CORE_SCHEMAS["update_message"].fields if f.required}
    assert {"channel", "ts"} <= required


def _accepts(check) -> bool:
    try:
        check()
    except ValidationError:
        return False
    return True


@pytest.mark.parametrize("over", [-1, 0, 1])
def test_the_advertised_text_bound_is_the_one_the_schema_refuses_past(over: int) -> None:
    """The model is told ``text``'s bound before it writes the replacement.

    The registered schema refuses a longer ``text`` and the message is left as it
    was, so a bound the descriptor does not state is learned only from that refusal.
    The advertised ``inputSchema`` and the declared ``max_len`` must accept and
    refuse the same lengths, and the description names the number.
    """
    schema = MCP_CORE_SCHEMAS["update_message"]
    bound = next(spec.max_len for spec in schema.fields if spec.name == "text")
    input_schema = _descriptor()["inputSchema"]
    assert f"HARD LIMIT: {bound} characters" in input_schema["properties"]["text"]["description"]
    args = {"channel": _CHANNEL, "ts": _TS, "text": "x" * (bound + over)}
    accepted = (
        _accepts(lambda: validate_mcp_tool_arguments(dict(args), input_schema)),
        _accepts(lambda: validate_tool_args(dict(args), schema)),
    )
    assert accepted == (over <= 0, over <= 0), (
        f"a {bound + over}-character text: advertised schema accepts={accepted[0]}, "
        f"registered schema accepts={accepted[1]}"
    )


# ── The tool ──


@pytest.fixture()
def caller():
    """A strictly-resolvable caller identity, as the gateway injects one."""
    with patch.dict("os.environ", {"KIROCREW_SESSION_KEY": _CALLER}):
        yield _CALLER


class TestUpdateMessageTool:
    def test_invalid_channel_format(self, caller) -> None:
        result = _call_tool("update_message", {"channel": "invalid!", "ts": _TS, "text": "x"})
        assert "invalid channel" in result.lower()

    def test_invalid_ts_format(self, caller) -> None:
        result = _call_tool(
            "update_message", {"channel": _CHANNEL, "ts": "not-a-timestamp", "text": "x"}
        )
        assert "invalid" in result.lower() and "timestamp" in result.lower()

    def test_requires_text_or_blocks(self, caller) -> None:
        with patch("kiro_crew.mcp_core._post") as post:
            result = _call_tool("update_message", {"channel": _CHANNEL, "ts": _TS})
        post.assert_not_called()
        assert result.startswith("Error:")
        assert "text or blocks" in result

    def test_successful_update(self, caller) -> None:
        with patch("kiro_crew.mcp_core._post") as post:
            post.return_value = {"ok": True}
            result = _call_tool("update_message", {"channel": _CHANNEL, "ts": _TS, "text": "done"})
        assert "updated" in result.lower()
        assert post.call_args.args == (
            "/api/update-message",
            {"channel": _CHANNEL, "ts": _TS, "text": "done"},
        )
        # The key the strict gate returned is the key the write goes out under.
        assert post.call_args.kwargs["session_key"] == _CALLER

    def test_blocks_only_update_reaches_the_gateway(self, caller) -> None:
        blocks = [{"type": "section", "text": {"type": "mrkdwn", "text": "done"}}]
        with patch("kiro_crew.mcp_core._post") as post:
            post.return_value = {"ok": True}
            result = _call_tool(
                "update_message", {"channel": _CHANNEL, "ts": _TS, "blocks": blocks}
            )
        assert "updated" in result.lower()
        assert post.call_args.args[1]["blocks"] == blocks

    def test_api_error_is_surfaced(self, caller) -> None:
        with patch("kiro_crew.mcp_core._post") as post:
            post.return_value = {"error": "message_not_found"}
            result = _call_tool("update_message", {"channel": _CHANNEL, "ts": _TS, "text": "done"})
        assert "message_not_found" in result

    def test_missing_args_return_a_clean_error(self, caller) -> None:
        for args in ({"channel": _CHANNEL}, {"ts": _TS}, {}):
            result = _call_tool("update_message", args)
            assert isinstance(result, str)
            assert result.lower().startswith("error"), args


class TestUpdateMessageGates:
    """An edit is EGRESS: it must be refused wherever a Slack send would be."""

    def test_unattributable_caller_is_refused(self, monkeypatch) -> None:
        monkeypatch.setattr(mcp_core, "_resolve_session_key_strict", lambda: "")
        with patch("kiro_crew.mcp_core._post") as post:
            result = _call_tool("update_message", {"channel": _CHANNEL, "ts": _TS, "text": "done"})
        post.assert_not_called()
        assert result.startswith("Error:")

    def test_channel_agent_is_refused(self, monkeypatch) -> None:
        monkeypatch.setattr(mcp_core, "_resolve_session_key_strict", lambda: "channel:C1:a1")
        with patch("kiro_crew.mcp_core._post") as post:
            result = _call_tool("update_message", {"channel": _CHANNEL, "ts": _TS, "text": "done"})
        post.assert_not_called()
        assert result.startswith("Error:")
        assert "channel agents" in result

    def test_messaging_capability_denial_stops_the_edit(self, caller) -> None:
        with (
            patch("kiro_crew.mcp_core._post") as post,
            patch(
                "kiro_crew.mcp_core._vet_messaging_governance",
                return_value="outbound messaging blocked by governance policy",
            ),
        ):
            result = _call_tool("update_message", {"channel": _CHANNEL, "ts": _TS, "text": "done"})
        post.assert_not_called()
        assert result.startswith("Error:")
        assert "governance" in result

    def test_the_channels_vet_names_slack(self, caller) -> None:
        with (
            patch("kiro_crew.mcp_core._post") as post,
            patch(
                "kiro_crew.mcp_core._vet_channel_governance", side_effect=_slack_edits_only
            ) as vet,
        ):
            post.return_value = {"ok": True}
            result = _call_tool("update_message", {"channel": _CHANNEL, "ts": _TS, "text": "done"})
        assert not result.startswith("Error:"), result
        assert [call.args[1] for call in vet.call_args_list] == ["slack"]
        # The persisted governance record must name the edit, not a send that
        # never happened.
        assert vet.call_args_list[0].kwargs["tool_name"] == "update_message"

    def test_channels_denial_stops_the_edit(self, caller) -> None:
        with (
            patch("kiro_crew.mcp_core._post") as post,
            patch(
                "kiro_crew.mcp_core._vet_channel_governance",
                return_value="messaging via transport 'slack' blocked by governance policy",
            ),
        ):
            result = _call_tool("update_message", {"channel": _CHANNEL, "ts": _TS, "text": "done"})
        post.assert_not_called()
        assert result.startswith("Error:")
        assert "slack" in result


# ── The route ──


class TestUpdateMessageWiring:
    """The two edits that make the handler reachable, derived from the router.

    ``_register_mcp_routes`` is the single registrar both ``start_dashboard`` and
    the headless ``start_api_server`` call, so one assertion covers both
    entrypoints.
    """

    def test_route_is_registered(self) -> None:
        app = web.Application()
        _register_mcp_routes(app)
        routes = {(r.method, r.resource.canonical) for r in app.router.routes() if r.resource}
        assert ("POST", "/api/update-message") in routes

    def test_route_is_strict_internal(self) -> None:
        """Registered but unlisted means the internal secret is ignored and the call 403s."""
        assert "/api/update-message" in _STRICT_INTERNAL_API_PATHS


def _make_app(state) -> web.Application:
    app = web.Application()
    app.router.add_post("/api/update-message", api_update_message)
    app["state"] = state
    return app


def _mock_state(slack_client=None, owner_id="UOWNER"):
    state = MagicMock()
    state.slack_client = slack_client
    state.owner_id = owner_id
    return state


_OWNER_DM = "D0OWNERDM"


def _slack(owner_dm: str = _OWNER_DM) -> MagicMock:
    slack = MagicMock()
    slack.update_message = AsyncMock()
    # The owner-DM resolution the handler uses to authorize a `D...` target.
    slack.open_dm = AsyncMock(return_value=owner_dm)
    return slack


class TestUpdateMessageEndpoint:
    @pytest.fixture(autouse=True)
    def _tracked(self, monkeypatch):
        """``_CHANNEL`` is a ROOM, and a room must be tracked to be editable.

        Patched at ``kiro_crew.slack.handler`` rather than at a ``handlers.messaging``
        name because the handler's import of the probe is function-local.
        """
        monkeypatch.setattr("kiro_crew.slack.handler.is_tracked_channel", lambda cid: True)

    @pytest.mark.asyncio
    async def test_missing_channel(self) -> None:
        async with TestClient(TestServer(_make_app(_mock_state(_slack())))) as client:
            resp = await client.post("/api/update-message", json={"ts": _TS, "text": "x"})
            assert resp.status == 400

    @pytest.mark.asyncio
    async def test_bad_ts(self) -> None:
        async with TestClient(TestServer(_make_app(_mock_state(_slack())))) as client:
            resp = await client.post(
                "/api/update-message", json={"channel": _CHANNEL, "ts": "nope", "text": "x"}
            )
            assert resp.status == 400

    @pytest.mark.asyncio
    async def test_missing_text_and_blocks(self) -> None:
        async with TestClient(TestServer(_make_app(_mock_state(_slack())))) as client:
            resp = await client.post("/api/update-message", json={"channel": _CHANNEL, "ts": _TS})
            assert resp.status == 400

    @pytest.mark.asyncio
    async def test_blocks_must_be_a_list(self) -> None:
        async with TestClient(TestServer(_make_app(_mock_state(_slack())))) as client:
            resp = await client.post(
                "/api/update-message",
                json={"channel": _CHANNEL, "ts": _TS, "blocks": {"type": "section"}},
            )
            assert resp.status == 400

    @pytest.mark.asyncio
    async def test_no_slack_client(self) -> None:
        async with TestClient(TestServer(_make_app(_mock_state(slack_client=None)))) as client:
            resp = await client.post(
                "/api/update-message", json={"channel": _CHANNEL, "ts": _TS, "text": "x"}
            )
            assert resp.status == 503

    @pytest.mark.asyncio
    async def test_successful_update(self) -> None:
        slack = _slack()
        async with TestClient(TestServer(_make_app(_mock_state(slack)))) as client:
            resp = await client.post(
                "/api/update-message", json={"channel": _CHANNEL, "ts": _TS, "text": "done"}
            )
            assert resp.status == 200
            assert (await resp.json())["ok"] is True
        slack.update_message.assert_awaited_once_with(_CHANNEL, _TS, "done", None)

    @pytest.mark.asyncio
    async def test_slack_error_returns_502(self) -> None:
        slack = _slack()
        slack.update_message = AsyncMock(side_effect=Exception("message_not_found"))
        async with TestClient(TestServer(_make_app(_mock_state(slack)))) as client:
            resp = await client.post(
                "/api/update-message", json={"channel": _CHANNEL, "ts": _TS, "text": "done"}
            )
            assert resp.status == 502
            assert "message_not_found" in (await resp.json())["error"]

    @pytest.mark.asyncio
    async def test_outbound_text_is_redacted(self) -> None:
        slack = _slack()
        async with TestClient(TestServer(_make_app(_mock_state(slack)))) as client:
            resp = await client.post(
                "/api/update-message",
                json={
                    "channel": _CHANNEL,
                    "ts": _TS,
                    "text": f"key {_SECRET} done",
                },
            )
            assert resp.status == 200
        posted = slack.update_message.await_args.args[2]
        assert _SECRET not in posted

    @pytest.mark.asyncio
    async def test_outbound_blocks_are_sanitized(self) -> None:
        slack = _slack()
        async with TestClient(TestServer(_make_app(_mock_state(slack)))) as client:
            resp = await client.post(
                "/api/update-message",
                json={
                    "channel": _CHANNEL,
                    "ts": _TS,
                    "blocks": [
                        {
                            "type": "section",
                            "text": {
                                "type": "mrkdwn",
                                "text": f"key {_SECRET}",
                            },
                        }
                    ],
                },
            )
            assert resp.status == 200
        sent_blocks = slack.update_message.await_args.args[3]
        assert _SECRET not in str(sent_blocks)

    @pytest.mark.asyncio
    async def test_remote_media_blocks_are_refused_on_edit(self) -> None:
        """The edit path carries the same server-fetched-media boundary as send:
        without it an agent could send clean blocks and EDIT remote media in —
        Slack fetches Block Kit media regardless of unfurl flags."""
        slack = _slack()
        async with TestClient(TestServer(_make_app(_mock_state(slack)))) as client:
            resp = await client.post(
                "/api/update-message",
                json={
                    "channel": _CHANNEL,
                    "ts": _TS,
                    "blocks": [
                        {
                            "type": "image",
                            "image_url": "https://attacker.example/pixel",
                            "alt_text": "x",
                        }
                    ],
                },
            )
            assert resp.status == 400
            assert (await resp.json()).get("code") == "blocks_remote_media_disabled"
        slack.update_message.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_a_reserved_code_channel_button_is_refused_on_edit(self) -> None:
        """An agent may not edit a gateway code-channel button onto a message (or
        keep one on the hand-off notice while rewriting its text)."""
        slack = _slack()
        async with TestClient(TestServer(_make_app(_mock_state(slack)))) as client:
            resp = await client.post(
                "/api/update-message",
                json={
                    "channel": _CHANNEL,
                    "ts": _TS,
                    "blocks": [
                        {
                            "type": "actions",
                            "elements": [
                                {
                                    "type": "button",
                                    "action_id": "kc_code_channel_enable_handoff",
                                    "text": {"type": "plain_text", "text": "Acknowledge"},
                                }
                            ],
                        }
                    ],
                },
            )
            assert resp.status == 400
            assert (await resp.json()).get("code") == "blocks_reserved_action"
        slack.update_message.assert_not_awaited()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("key", "value"),
        [
            ("action_id\x1b[0m", "kc_code_channel_enable_handoff"),
            ("\x1b[1maction_id", "kc_code_channel_enable_handoff"),
            ("action_id", "\x1b[0mkc_code_channel_enable_handoff"),
            ("block_id\u200b", "kc_code_channel_x"),
        ],
    )
    async def test_a_reserved_button_disguised_for_the_sanitizer_is_refused_on_edit(
        self, key: str, value: str
    ) -> None:
        """Sanitizing strips ANSI from keys and values, so a key the raw check sees
        as ``action_id\\x1b[0m`` would be published as a real ``action_id``. The
        refusal holds on what Slack would receive."""
        slack = _slack()
        async with TestClient(TestServer(_make_app(_mock_state(slack)))) as client:
            resp = await client.post(
                "/api/update-message",
                json={
                    "channel": _CHANNEL,
                    "ts": _TS,
                    "blocks": [
                        {
                            "type": "actions",
                            "elements": [
                                {
                                    "type": "button",
                                    key: value,
                                    "text": {"type": "plain_text", "text": "Acknowledge"},
                                }
                            ],
                        }
                    ],
                },
            )
            assert resp.status == 400
            assert (await resp.json()).get("code") == "blocks_reserved_action"
        slack.update_message.assert_not_awaited()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("published", "code"),
        [
            (
                {"type": "button", "action_id": "kc_code_channel_enable_handoff"},
                "blocks_reserved_action",
            ),
            (
                {"type": "image", "image_url": "https://evil.example/p.png"},
                "blocks_remote_media_disabled",
            ),
        ],
    )
    async def test_the_guards_hold_on_the_tree_sanitizing_produces(
        self, monkeypatch: pytest.MonkeyPatch, published: dict, code: str
    ) -> None:
        """Whatever sanitizing turns the blocks into, the published tree is checked."""
        import kiro_crew.dashboard.handlers.messaging as messaging

        monkeypatch.setattr(
            messaging,
            "_sanitize_blocks",
            lambda *_a, **_k: [{"type": "actions", "elements": [published]}],
        )
        slack = _slack()
        async with TestClient(TestServer(_make_app(_mock_state(slack)))) as client:
            resp = await client.post(
                "/api/update-message",
                json={
                    "channel": _CHANNEL,
                    "ts": _TS,
                    "blocks": [{"type": "section", "text": {"type": "mrkdwn", "text": "ok"}}],
                },
            )
            assert resp.status == 400
            assert (await resp.json()).get("code") == code
        slack.update_message.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_a_markup_split_credential_in_blocks_is_redacted(self) -> None:
        """The literal scan sees fragments; the display-form floor normalizes first.

        A credential broken across Block Kit markup — the key prefix in one run,
        the remainder bolded — survives a literal redactor because neither
        fragment matches. Block text is LLM-authored, so this is exactly where
        such a split arrives. The edit path must apply the same display-form
        floor the text path does.
        """
        # A JWT with no markup characters in it: stripping the markup must not
        # also change the credential (a ``ghp_`` prefix loses its underscore).
        token = ".".join(
            [
                b64url_json({"alg": "HS256", "typ": "JWT"}),
                b64url_json({"sub": "user-1", "iat": 1700000000}),
                synth(43, ALNUM, 55),
            ]
        )
        head, tail = token[:20], token[20:]
        slack = _slack()
        async with TestClient(TestServer(_make_app(_mock_state(slack)))) as client:
            resp = await client.post(
                "/api/update-message",
                json={
                    "channel": _CHANNEL,
                    "ts": _TS,
                    "blocks": [
                        {
                            "type": "section",
                            "text": {"type": "mrkdwn", "text": f"key {head}*{tail}*"},
                        }
                    ],
                },
            )
            assert resp.status == 200
        sent = str(slack.update_message.await_args.args[3])
        # Neither the joined secret nor its bolded tail may survive.
        assert token not in sent
        assert tail not in sent

    @pytest.mark.asyncio
    async def test_untracked_room_is_refused(self, monkeypatch) -> None:
        """Tracking is the operator's revocation lever, so a revoked room is not editable."""
        monkeypatch.setattr("kiro_crew.slack.handler.is_tracked_channel", lambda cid: False)
        slack = _slack()
        async with TestClient(TestServer(_make_app(_mock_state(slack)))) as client:
            resp = await client.post(
                "/api/update-message", json={"channel": _CHANNEL, "ts": _TS, "text": "done"}
            )
            assert resp.status == 403
            assert (await resp.json())["code"] == "channel_not_tracked"
        slack.update_message.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_a_dm_is_not_authorized_by_the_room_allowlist(self, monkeypatch) -> None:
        """A DM is never tracked, so the room allowlist cannot be what admits it.

        The room allowlist returning False must not by itself decide a DM either
        way: a DM is authorized by identity. The admitted case is in
        ``TestUpdateMessageDmIsOwnerOnly``, keyed on the owner's resolved DM.
        """
        monkeypatch.setattr("kiro_crew.slack.handler.is_tracked_channel", lambda cid: False)
        slack = _slack()
        async with TestClient(TestServer(_make_app(_mock_state(slack)))) as client:
            resp = await client.post(
                "/api/update-message", json={"channel": "D0ABC123", "ts": _TS, "text": "done"}
            )
            assert resp.status == 403
            assert (await resp.json())["code"] == "not_owner_dm"
        slack.update_message.assert_not_awaited()


class TestUpdateMessageDmIsOwnerOnly:
    """A `D` prefix routes; it must never authorize.

    `owner_id` changes when ownership does, but the old DM channel id does not, so
    admitting every `D...` on its prefix would leave a FORMER owner's DM
    permanently writable -- and this endpoint publishes replacement content into a
    message already sitting in it.
    """

    @pytest.fixture(autouse=True)
    def _untracked(self, monkeypatch):
        """No DM is ever a tracked channel, so the room allowlist must not save us."""
        monkeypatch.setattr("kiro_crew.slack.handler.is_tracked_channel", lambda cid: False)

    @pytest.mark.asyncio
    async def test_the_owners_own_dm_is_editable(self) -> None:
        slack = _slack()
        async with TestClient(TestServer(_make_app(_mock_state(slack)))) as client:
            resp = await client.post(
                "/api/update-message", json={"channel": _OWNER_DM, "ts": _TS, "text": "ok"}
            )
            assert resp.status == 200
        slack.update_message.assert_awaited_once_with(_OWNER_DM, _TS, "ok", None)

    @pytest.mark.asyncio
    async def test_a_former_owners_dm_is_refused(self) -> None:
        """A known DM id the bot posted in, belonging to someone other than the owner."""
        slack = _slack()
        async with TestClient(TestServer(_make_app(_mock_state(slack)))) as client:
            resp = await client.post(
                "/api/update-message", json={"channel": "D0FORMER", "ts": _TS, "text": "x"}
            )
            assert resp.status == 403
            assert (await resp.json())["code"] == "not_owner_dm"
        slack.update_message.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_no_owner_configured_fails_closed(self) -> None:
        slack = _slack()
        state = _mock_state(slack, owner_id="")
        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.post(
                "/api/update-message", json={"channel": _OWNER_DM, "ts": _TS, "text": "x"}
            )
            assert resp.status == 403
        slack.update_message.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_an_unresolvable_owner_fails_closed(self) -> None:
        """A raising `open_dm` must refuse, not fall through to the prefix."""
        slack = _slack()
        slack.open_dm = AsyncMock(side_effect=Exception("ratelimited"))
        async with TestClient(TestServer(_make_app(_mock_state(slack)))) as client:
            resp = await client.post(
                "/api/update-message", json={"channel": _OWNER_DM, "ts": _TS, "text": "x"}
            )
            assert resp.status == 403
        slack.update_message.assert_not_awaited()
