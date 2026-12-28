"""The notification bridge's ``MessagingTransport`` sink (RFC phase B2).

Each transport in ``TRANSPORT_SINKS`` is driven end to end through the real bus,
the dispatcher and the proactive owner-DM leg on its REAL transport class, with
only the platform client faked: a routed critical note lands as a redacted owner
DM with a ``completed`` record. A transport that is not connected, cannot send
proactively, or names no single owner is an audited skip; a refused send is an
audited error.
"""

from __future__ import annotations

from collections.abc import Callable
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from real_dashboard_state import (  # noqa: F401
    _settle_real_dashboard_states,
    real_dashboard_state,
)
from redaction_structured_cases import github_classic

from kiro_crew.constants import CHANNEL_OWNER_DM_NAMESPACES
from kiro_crew.dashboard.handlers import messaging
from kiro_crew.messaging.approval import INPUT_HIDDEN
from kiro_crew.notifications import bridge_approval_note as approval_note
from kiro_crew.notifications import bridge_transport
from kiro_crew.notifications.bridge_transport import (
    APPROVAL_PROMPT,
    CODES_LINE,
    QUESTION_PROMPT,
    REPLY_TRANSPORTS,
    TRANSPORT_SINKS,
    TransportBridgeSink,
    render_reply_text,
    render_transport_text,
)
from kiro_crew.notifications.bus import NotificationPayload
from kiro_crew.security.soft_confirm import HIGH_RISK_LINE

#: A synthetic GitHub classic token (valid checksum) the redactor removes.
_SECRET = github_classic(seed=103)


def _discord(owners: list[str]) -> tuple[Any, AsyncMock]:
    from kiro_crew.discord.transport import DiscordTransport

    client = MagicMock()
    client.create_dm_channel = AsyncMock(return_value="999000111222333444")
    client.send_message = AsyncMock(return_value="1")
    return DiscordTransport(client, allowed_user_ids=owners), client.send_message


def _telegram(owners: list[str]) -> tuple[Any, AsyncMock]:
    from kiro_crew.telegram.transport import TelegramTransport

    client = MagicMock()
    client.send_message = AsyncMock(return_value=7)
    return TelegramTransport(client, allowed_user_ids=[int(o) for o in owners]), client.send_message


def _webex(owners: list[str]) -> tuple[Any, AsyncMock]:
    from kiro_crew.webex.transport import WebexTransport

    client = MagicMock()
    client.send_message = AsyncMock(return_value="m-1")
    return WebexTransport(client, allowed_emails=owners), client.send_message


def _feishu(owners: list[str]) -> tuple[Any, AsyncMock]:
    from kiro_crew.feishu.transport import FeishuTransport

    client = MagicMock()
    client.send_new = AsyncMock(return_value=True)
    return FeishuTransport(client, allowed_open_ids=owners), client.send_new


#: transport id -> (build the real transport with these owners, one owner id).
_TRANSPORTS: dict[str, tuple[Callable[[list[str]], tuple[Any, AsyncMock]], str]] = {
    "discord": (_discord, "424242424242424242"),
    "telegram": (_telegram, "123"),
    "webex": (_webex, "owner@example.invalid"),
    "feishu": (_feishu, "ou_owner1"),
}


class _Sel:
    def __init__(self) -> None:
        self.deliveries: list[dict[str, Any]] = []

    def log_tool_invocation(self, **kw: Any) -> None:
        self.deliveries.append(kw)

    def __getattr__(self, name: str) -> Callable[..., None]:
        return lambda **kw: None


@pytest.fixture()
def sel_log(monkeypatch) -> _Sel:
    log = _Sel()
    monkeypatch.setattr("kiro_crew.sel.sel", lambda: log)
    monkeypatch.setattr("kiro_crew.dashboard.chat_runner.sel", lambda: log)
    return log


def _routed_state(tmp_path, monkeypatch, transport_id: str, transport: Any = None):
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    monkeypatch.setattr("kiro_crew.notifications.settings.config_dir", lambda: tmp_path)
    state = real_dashboard_state(tmp_path)
    if transport is not None:
        state.register_channel_transport(transport)
    state.notification_channel_settings.update("system.cron", deliver_to=[transport_id])
    return state


def _push(state, **fields: Any) -> None:
    state.notification_bus.push(
        NotificationPayload(
            source="system",
            channel="system.cron",
            title=fields.get("title", "Job failed"),
            body=fields.get("body", "details"),
            priority="critical",
        )
    )


def test_every_bridge_transport_but_slack_has_a_test_row():
    assert set(TRANSPORT_SINKS) == set(_TRANSPORTS)


def test_every_registered_transport_can_name_its_owner():
    """A channel that folds learned peers into its targets would DM a stranger."""
    assert set(TRANSPORT_SINKS) <= set(CHANNEL_OWNER_DM_NAMESPACES)


@pytest.mark.asyncio
@pytest.mark.parametrize("transport_id", sorted(_TRANSPORTS))
async def test_a_channel_that_cannot_name_its_owner_is_an_audited_skip(
    tmp_path, monkeypatch, sel_log, transport_id
):
    build, owner = _TRANSPORTS[transport_id]
    transport, send = build([owner])
    monkeypatch.setattr(bridge_transport, "CHANNEL_OWNER_DM_NAMESPACES", ())
    state = _routed_state(tmp_path, monkeypatch, transport_id, transport)
    _push(state)
    await state.notification_bridge.drain()
    send.assert_not_awaited()
    bridged = [d for d in sel_log.deliveries if d.get("tool_kind") == "notification_bridge"]
    assert [(d["outcome"], d["error"]) for d in bridged] == [
        ("skipped", f"{transport_id} cannot name its owner")
    ]


@pytest.mark.parametrize("transport_id", sorted(_TRANSPORTS))
def test_the_state_registers_a_sink_for_each_transport(tmp_path, monkeypatch, transport_id):
    state = _routed_state(tmp_path, monkeypatch, transport_id)
    sink = state.notification_bridge._sinks[transport_id]
    assert isinstance(sink, TransportBridgeSink)


@pytest.mark.asyncio
@pytest.mark.parametrize("transport_id", sorted(_TRANSPORTS))
async def test_a_routed_critical_note_lands_as_a_redacted_owner_dm(
    tmp_path, monkeypatch, sel_log, transport_id
):
    build, owner = _TRANSPORTS[transport_id]
    transport, send = build([owner])
    state = _routed_state(tmp_path, monkeypatch, transport_id, transport)
    _push(state, title=f"key {_SECRET}")
    await state.notification_bridge.drain()

    send.assert_awaited_once()
    text = " ".join(str(arg) for arg in send.await_args.args)
    assert _SECRET not in text and "[REDACTED" in text
    assert "details" in text
    bridged = [d for d in sel_log.deliveries if d.get("tool_kind") == "notification_bridge"]
    assert [d["outcome"] for d in bridged] == ["completed"]
    assert bridged[0]["downstream_service"] == transport_id


@pytest.mark.asyncio
async def test_a_pending_approval_reaches_the_feishu_owner_once_without_a_reply_prompt(
    tmp_path, monkeypatch, sel_log
):
    """Feishu is read-only: it tells the owner an approval waits; the dashboard answers it."""
    build, owner = _TRANSPORTS["feishu"]
    transport, send = build([owner])
    state = _routed_state(tmp_path, monkeypatch, "feishu", transport)
    state.notification_channel_settings.update("system.approval", deliver_to=["feishu"])
    cfg = SimpleNamespace(dashboard=SimpleNamespace(feature_previews={approval_note.PREVIEW: True}))
    approval_note.publish_pending_approval(
        state,
        cfg,
        slot_key="dashboard:chat-1",
        session_key="dashboard:chat-1",
        request_id="7",
        tool_title="execute_bash",
        session_title="Release notes",
        action_token="token-7",
        approval_detail="make deploy",
    )
    await state.notification_bridge.drain()

    send.assert_awaited_once()
    receive_id_type, receive_id, text = send.await_args.args
    assert (receive_id_type, receive_id) == ("open_id", owner)
    assert "is waiting for approval in Release notes" in text
    assert "Reply" not in text and "make deploy" not in text
    bridged = [d for d in sel_log.deliveries if d.get("tool_kind") == "notification_bridge"]
    assert [d["outcome"] for d in bridged] == ["completed"]


@pytest.mark.asyncio
@pytest.mark.parametrize("transport_id", sorted(_TRANSPORTS))
async def test_a_transport_that_is_not_connected_is_an_audited_skip(
    tmp_path, monkeypatch, sel_log, transport_id
):
    state = _routed_state(tmp_path, monkeypatch, transport_id)
    _push(state)
    await state.notification_bridge.drain()
    bridged = [d for d in sel_log.deliveries if d.get("tool_kind") == "notification_bridge"]
    assert [d["outcome"] for d in bridged] == ["skipped"]


@pytest.mark.asyncio
@pytest.mark.parametrize("transport_id", sorted(_TRANSPORTS))
async def test_no_single_owner_is_an_audited_skip(tmp_path, monkeypatch, sel_log, transport_id):
    build, owner = _TRANSPORTS[transport_id]
    # Two allow-listed people: the leg refuses to guess which one is the owner.
    transport, send = build([owner, owner[:-1] + "9"])
    state = _routed_state(tmp_path, monkeypatch, transport_id, transport)
    _push(state)
    await state.notification_bridge.drain()
    send.assert_not_awaited()
    bridged = [d for d in sel_log.deliveries if d.get("tool_kind") == "notification_bridge"]
    assert [d["outcome"] for d in bridged] == ["skipped"]


@pytest.mark.asyncio
@pytest.mark.parametrize("transport_id", sorted(_TRANSPORTS))
async def test_no_proactive_send_is_an_audited_skip(tmp_path, monkeypatch, sel_log, transport_id):
    build, owner = _TRANSPORTS[transport_id]
    transport, send = build([owner])
    monkeypatch.setattr(transport.capabilities, "supports_proactive_send", False)
    state = _routed_state(tmp_path, monkeypatch, transport_id, transport)
    _push(state)
    await state.notification_bridge.drain()
    send.assert_not_awaited()
    bridged = [d for d in sel_log.deliveries if d.get("tool_kind") == "notification_bridge"]
    assert [d["outcome"] for d in bridged] == ["skipped"]


@pytest.mark.asyncio
@pytest.mark.parametrize("transport_id", sorted(_TRANSPORTS))
async def test_a_refused_send_is_an_audited_error(tmp_path, monkeypatch, sel_log, transport_id):
    build, owner = _TRANSPORTS[transport_id]
    transport, _ = build([owner])
    monkeypatch.setattr(
        messaging,
        "_deliver_channel_dm",
        AsyncMock(return_value=(False, "channel_not_permitted", "denied")),
    )
    state = _routed_state(tmp_path, monkeypatch, transport_id, transport)
    _push(state)
    await state.notification_bridge.drain()
    bridged = [d for d in sel_log.deliveries if d.get("tool_kind") == "notification_bridge"]
    assert [(d["outcome"], d["error"]) for d in bridged] == [("error", "RuntimeError")]


class TestRender:
    def test_critical_note_is_marked_and_carries_its_link(self):
        text = render_transport_text(
            {"priority": "critical", "title": "Job failed", "body": "details", "url": "/chat/a"}
        )
        assert text.split("\n") == ["Critical: **Job failed**", "details", "/chat/a"]

    def test_default_note_has_no_marker_and_skips_empty_fields(self):
        assert render_transport_text({"priority": "default", "title": "t"}) == "**t**"


#: Approval input a code fence cannot show as the tool gets it, by what hides it.
_HIDDEN_INPUTS = {
    "bidi-override": "cp notes.txt /srv/out/report\u202eexe.txt\u202c",
    "zero-width-space": "rm -rf build\u200b/",
    "zero-width-joiner-emoji": "echo \U0001f468\u200d\U0001f4bb",
    "behind-a-colour-escape": "\x1b[31mcat\x1b[0m a\u2066b",
    "control-character": "printf a\x07b",
    # Whitespace to ``str.split``: collapsing first would show each as a space.
    "carriage-return": "cat a\rb",
    "form-feed": "cat 'a\x0cb'",
    "unit-separator": "rm a\x1fb",
}

#: The host's high-risk line as the prompt's hand-off joins it above the input.
_RISK = f"{HIGH_RISK_LINE} It deletes the bucket."


class TestReplyTextHiddenInput:
    """A bridged approval hides input the native cards hide, and keeps its prompt."""

    @pytest.mark.parametrize("transport", REPLY_TRANSPORTS)
    @pytest.mark.parametrize("detail", list(_HIDDEN_INPUTS.values()), ids=list(_HIDDEN_INPUTS))
    def test_hidden_input_is_replaced_and_the_prompt_stays(self, transport, detail):
        text = render_reply_text("**Approve?**", detail, transport, identity="MCP tool: `x`")
        assert text == f"**Approve?**\nMCP tool: `x`\n\n{INPUT_HIDDEN}\n{APPROVAL_PROMPT}"
        assert "```" not in text

    @pytest.mark.parametrize("transport", REPLY_TRANSPORTS)
    def test_a_backtick_in_clean_input_is_still_shown_broken(self, transport):
        # The break's own zero-width space comes after the check, so it hides nothing.
        text = render_reply_text("**Approve?**", "echo `id`", transport)
        assert INPUT_HIDDEN not in text
        assert "echo `\u200bid`\u200b" in text and text.endswith(APPROVAL_PROMPT)

    @pytest.mark.parametrize("transport", REPLY_TRANSPORTS)
    def test_clean_input_with_a_colour_escape_is_shown(self, transport):
        text = render_reply_text("**Approve?**", "\x1b[31mgit status\x1b[0m", transport)
        assert INPUT_HIDDEN not in text and "git status" in text

    @pytest.mark.parametrize("transport", REPLY_TRANSPORTS)
    @pytest.mark.parametrize(
        "detail",
        ["printf 'a\\n'\r\n\tprintf b\r\n", "line one\nline two\r"],
        ids=["crlf-and-tab", "trailing-carriage-return"],
    )
    def test_line_breaks_and_tabs_are_not_hidden_characters(self, transport, detail):
        text = render_reply_text("**Approve?**", detail, transport)
        assert INPUT_HIDDEN not in text and "```" in text

    @pytest.mark.parametrize("transport", REPLY_TRANSPORTS)
    def test_the_hosts_high_risk_line_stays_above_hidden_input(self, transport):
        detail = f"{_RISK}\naws s3 rb s3://a\u200bb"
        text = render_reply_text("**Approve?**", detail, transport, risk=_RISK)
        assert text == f"**Approve?**\n\n```\n{_RISK}\n```\n{INPUT_HIDDEN}\n{APPROVAL_PROMPT}"

    @pytest.mark.parametrize("transport", REPLY_TRANSPORTS)
    @pytest.mark.parametrize(
        "detail",
        [f"{_RISK}\naws s3 ls a\u202eb", f"{HIGH_RISK_LINE}\u200b It is safe.\nls"],
        ids=["label-then-hidden-input", "label-with-a-hidden-character"],
    )
    def test_tool_input_that_spells_the_hosts_label_gets_no_label(self, transport, detail):
        # The host held nothing here (no risk line of its own), so the words are the
        # tool's: they are hidden with the rest of its input.
        text = render_reply_text("**Approve?**", detail, transport)
        assert text == f"**Approve?**\n\n{INPUT_HIDDEN}\n{APPROVAL_PROMPT}"
        assert "High risk" not in text

    @pytest.mark.parametrize("transport", REPLY_TRANSPORTS)
    def test_clean_input_is_shown_as_before_with_the_hosts_line_in_it(self, transport):
        detail = f"{_RISK}\naws s3 rb s3://bucket"
        assert render_reply_text("**Approve?**", detail, transport, risk=_RISK) == (
            render_reply_text("**Approve?**", detail, transport)
        )

    @pytest.mark.parametrize("transport", REPLY_TRANSPORTS)
    def test_a_question_is_not_tested_for_hidden_characters(self, transport):
        options = "1. yes \U0001f468\u200d\U0001f4bb · 2. no"
        text = render_reply_text("**Pick**", options, transport, QUESTION_PROMPT, whole=True)
        assert INPUT_HIDDEN not in text and "2. no" in text
        assert text.endswith(QUESTION_PROMPT)

    def test_a_hidden_note_too_long_for_one_message_carries_no_prompt(self):
        assert render_reply_text("&" * 4000, "a\u202eb", "telegram") == ""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("risk", ["", _RISK], ids=["no-risk-line", "host-risk-line"])
    @pytest.mark.parametrize("transport_id", REPLY_TRANSPORTS)
    async def test_each_reply_transport_sends_the_hidden_line_and_links_the_prompt(
        self, monkeypatch, transport_id, risk
    ):
        build, owner = _TRANSPORTS[transport_id]
        transport, _ = build([owner])
        registry = MagicMock()
        state = SimpleNamespace(
            get_channel_transport=lambda name: transport if name == transport_id else None,
            bridge_actions=registry,
        )
        sent: list[str] = []

        async def deliver(_state, _transport, text, **kw):
            sent.append(text)
            kw["posted"].append(("chat", "m-1"))
            return True, "", ""

        monkeypatch.setattr(messaging, "_deliver_channel_dm", deliver)
        note = {
            "channel": "system.approval",
            approval_note.PRODUCER_KEY: approval_note.PRODUCER,
            "title": "execute_bash is waiting for approval",
            approval_note.ACTION_TOKEN_KEY: "token-1",
            approval_note.APPROVAL_DETAIL_KEY: _STILL_HIDDEN["mark-inside-a-key"],
        }
        if risk:
            note[approval_note.APPROVAL_RISK_KEY] = risk
        await TransportBridgeSink(state, transport_id).deliver(note)
        [text] = sent
        assert INPUT_HIDDEN in text and text.endswith(APPROVAL_PROMPT)
        assert (HIGH_RISK_LINE in text) == bool(risk)
        assert "\u200b" not in text and "echo" not in text and CODES_LINE not in text
        registry.link_message.assert_called_once_with(transport_id, "chat:m-1", "token-1")


#: Hidden approval input and the fence a bridged reply shows for it: each hidden
#: character as its code, a typed ``[`` that opens a code's text as ``[U+005B]``.
_CODED_INPUTS = {
    "bidi-override": (
        _HIDDEN_INPUTS["bidi-override"],
        "cp notes.txt /srv/out/report[U+202E]exe.txt[U+202C]",
    ),
    "zero-width-joiner-emoji": (
        "git commit -m 'ship it \U0001f468\u200d\U0001f4bb'",
        "git commit -m 'ship it \U0001f468[U+200D]\U0001f4bb'",
    ),
    "soft-hyphen": ("echo 'co\u00adoperate'", "echo 'co[U+00AD]operate'"),
    "byte-order-mark": ('{"content": "\ufeffhello"}', '{"content": "[U+FEFF]hello"}'),
    "right-to-left-mark": (
        "echo '\u200f\u05e9\u05dc\u05d5\u05dd\u200f'",
        "echo '[U+200F]\u05e9\u05dc\u05d5\u05dd[U+200F]'",
    ),
    "behind-a-colour-escape": (_HIDDEN_INPUTS["behind-a-colour-escape"], "cat a[U+2066]b"),
    "carriage-return": (_HIDDEN_INPUTS["carriage-return"], "cat a[U+000D]b"),
    "crlf-file-with-a-mark": ("a\u200b\r\nb\r", "a[U+200B] b"),
    "typed-code": ("rm -rf ~/[U+00AD]*\u00ad", "rm -rf ~/[U+005B]U+00AD]*[U+00AD]"),
    "backtick": ("echo `a\u200c`", "echo `\u200ba[U+200C]`\u200b"),
}

#: Hidden approval input a bridged reply keeps hidden: a later pass treats the coded
#: text and the same input without its hidden characters differently.
_STILL_HIDDEN = {
    "mark-inside-a-key": f"echo {_SECRET[:12]}\u200b{_SECRET[12:]}",
    "mark-inside-a-label": "pass\u200cword=abcdef",
    "mark-makes-a-value-long-enough": "password=ab\u200ccde",
    "only-hidden-characters": "\u200b\u2060",
}


def _approval(detail: str, **extra: Any) -> dict[str, Any]:
    return {
        "channel": "system.approval",
        approval_note.PRODUCER_KEY: approval_note.PRODUCER,
        "title": "execute_bash is waiting for approval",
        approval_note.ACTION_TOKEN_KEY: "token-1",
        approval_note.APPROVAL_DETAIL_KEY: detail,
        **extra,
    }


class TestCodedReply:
    """Hidden input is shown with codes only when the leg would send it as its twin."""

    @staticmethod
    async def _sent(monkeypatch, transport_id: str, note: dict[str, Any]) -> tuple[str, MagicMock]:
        build, owner = _TRANSPORTS[transport_id]
        transport, _ = build([owner])
        registry = MagicMock()
        state = SimpleNamespace(
            get_channel_transport=lambda name: transport if name == transport_id else None,
            bridge_actions=registry,
        )
        sent: list[str] = []

        async def deliver(_state, _transport, text, **kw):
            sent.append(text)
            kw["posted"].append(("chat", "m-1"))
            return True, "", ""

        monkeypatch.setattr(messaging, "_deliver_channel_dm", deliver)
        await TransportBridgeSink(state, transport_id).deliver(note)
        [text] = sent
        return text, registry

    @pytest.mark.asyncio
    @pytest.mark.parametrize("transport_id", REPLY_TRANSPORTS)
    @pytest.mark.parametrize("case", list(_CODED_INPUTS.values()), ids=list(_CODED_INPUTS))
    async def test_hidden_input_is_shown_with_codes_and_the_prompt_links(
        self, monkeypatch, transport_id, case
    ):
        detail, fence = case
        text, registry = await self._sent(monkeypatch, transport_id, _approval(detail))
        assert text == (
            f"**execute_bash is waiting for approval**\n\n```\n{fence}\n```\n"
            f"{CODES_LINE}\n{APPROVAL_PROMPT}"
        )
        registry.link_message.assert_called_once_with(transport_id, "chat:m-1", "token-1")

    @pytest.mark.asyncio
    @pytest.mark.parametrize("transport_id", REPLY_TRANSPORTS)
    @pytest.mark.parametrize("detail", list(_STILL_HIDDEN.values()), ids=list(_STILL_HIDDEN))
    async def test_input_a_later_pass_would_treat_differently_stays_hidden(
        self, monkeypatch, transport_id, detail
    ):
        text, _ = await self._sent(monkeypatch, transport_id, _approval(detail))
        assert text == render_reply_text(
            "**execute_bash is waiting for approval**", detail, transport_id
        )
        assert INPUT_HIDDEN in text and CODES_LINE not in text

    @pytest.mark.asyncio
    @pytest.mark.parametrize("transport_id", REPLY_TRANSPORTS)
    async def test_a_value_only_the_legs_own_redactor_masks_stays_hidden(
        self, monkeypatch, transport_id
    ):
        def companion(text: str) -> str:
            return text.replace("corp-abcd12", "[REDACTED: credential]")

        detail = "echo corp-ab\u200ccd12"
        shown, _ = await self._sent(monkeypatch, transport_id, _approval(detail))
        assert "```\necho corp-ab[U+200C]cd12\n```" in shown
        monkeypatch.setattr("kiro_crew.platform.context.redact_via_context", companion)
        text, _ = await self._sent(monkeypatch, transport_id, _approval(detail))
        assert INPUT_HIDDEN in text and "corp" not in text

    @pytest.mark.asyncio
    @pytest.mark.parametrize("transport_id", REPLY_TRANSPORTS)
    async def test_the_hosts_risk_line_is_kept_with_coded_input(self, monkeypatch, transport_id):
        joined = _approval(
            f"{_RISK}\naws s3 rb s3://a\u200bb", **{approval_note.APPROVAL_RISK_KEY: _RISK}
        )
        text, _ = await self._sent(monkeypatch, transport_id, joined)
        assert f"```\n{_RISK} aws s3 rb s3://a[U+200B]b\n```\n{CODES_LINE}" in text
        apart = _approval("aws s3 rb s3://a\u200bb", **{approval_note.APPROVAL_RISK_KEY: _RISK})
        text, _ = await self._sent(monkeypatch, transport_id, apart)
        assert f"```\n{_RISK}\n```\n{INPUT_HIDDEN}" in text and "s3://" not in text

    @pytest.mark.asyncio
    async def test_a_coded_note_too_long_for_one_message_stays_hidden(self, monkeypatch):
        # The cut would show less of the coded text than of the same input without marks.
        detail = "echo " + "a\u200b" * 300
        text, _ = await self._sent(monkeypatch, "discord", _approval(detail))
        assert INPUT_HIDDEN in text and CODES_LINE not in text

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "transport_id, refused",
        [("telegram", False), ("telegram", True), ("discord", False), ("webex", False)],
        ids=["telegram", "telegram-html-refused", "discord", "webex"],
    )
    async def test_the_wire_forms_are_what_the_leg_hands_the_client(
        self, tmp_path, monkeypatch, sel_log, transport_id, refused
    ):
        # The twin rule compares these forms: a pass the leg gains must show up here.
        build, owner = _TRANSPORTS[transport_id]
        transport, send = build([owner])

        def refuse_html(*_a: Any, **kw: Any) -> int | None:
            if kw.get("parse_mode"):
                kw["err_out"]["error_code"] = 400
            return None if kw.get("parse_mode") else 7

        send.side_effect = refuse_html if refused else None
        state = _routed_state(tmp_path, monkeypatch, transport_id, transport)
        fence = f"echo [a](b) `x` & <b> {_SECRET} [U+200B]"
        texts = [
            f"**Approve?** dev@example.com <!here>\n\n```\n{fence}\n```\n{CODES_LINE}\n{APPROVAL_PROMPT}",
            "Pick one.\n[OPTIONS: yes | no]\n<!-- keep-visible -->",
            "word " * 2000,
        ]
        for text in texts:
            send.reset_mock()
            await messaging._deliver_channel_dm(
                state, transport_id, text, caller_session="", markdown=True
            )
            forms = bridge_transport._wire_forms(text, transport_id, transport.capabilities)
            sent = [call.args[1] for call in send.call_args_list]
            if text == texts[-1]:
                assert forms == [] and len(sent) > 1
            else:
                assert sent == (forms[::-1] if refused else forms[-1:])

    def test_a_drawn_code_reads_back_to_the_character(self):
        detail = "\x1b[31ma\x1b[0m [U+202E]\u202e[\u200bU+0041]\r\nb\rc\r"
        coded, twin = bridge_transport._coded_input(detail)
        read_back = bridge_transport._CODE_RE.sub(lambda m: chr(int(m[1], 16)), coded)
        assert read_back == "a [U+202E]\u202e[\u200bU+0041]\nb\rc"
        assert coded == "a [U+005B]U+202E][U+202E][[U+200B]U+0041]\nb[U+000D]c"
        assert twin == "a [U+202E][U+0041]\nbc"
