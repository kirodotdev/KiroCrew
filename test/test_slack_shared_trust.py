"""Slack shared users' trust level: ``slack.shared_access.trust`` and ``trust_by_user``.

``owner`` runs a listed user's turn under the owner's approval mode, ``prompt`` (the
default) asks for every call and the shared user answers, ``chat`` runs no tools.
The transport tests run the real ``handle_message_transport`` and feed the kwargs it
builds into a real ``TurnDriver`` whose provider asks for one tool; the native tests
drive ``_answer_permission_request``.
"""

from __future__ import annotations

import asyncio
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.config.section_builders import _build_shared_access, _build_slack_config
from kiro_crew.config.sections_slack import (
    DEFAULT_SHARED_TRUST,
    SlackSharedAccessConfig,
    shared_trust_problems,
)
from kiro_crew.hooks import TOOL_AUTO_APPROVE
from kiro_crew.messaging import session_trust
from kiro_crew.messaging.driver import APPROVAL_AUTO, APPROVAL_INTERACTIVE, TurnDriver
from kiro_crew.messaging.renderer import Renderer
from kiro_crew.messaging.transport import TransportCapabilities
from kiro_crew.providers.base import EVENT_COMPLETE, EVENT_PERMISSION_REQUEST, LLMEvent
from kiro_crew.slack import (
    events_queue,
    handler,
    shared_access,
    shared_chat_turn,
    thread_trust,
    transport_dispatch,
)

OWNER = "UOWNER0001"
FRIEND = "UFRIEND001"
PAL = "UPAL000001"
BOT = "B0TRUSTED01"
KEY_TS = "1700000000.000100"


class _Quiet(Renderer):
    async def on_text_chunk(self, text):
        pass

    async def on_done(self, stop_reason=""):
        pass

    async def on_thinking(self, text):
        pass

    async def on_tool_call(self, tool_call_id, title, tool_kind="", tool_purpose=""):
        pass

    async def on_tool_result(self, tool_call_id, tool_status):
        pass

    async def on_compaction(self, pct):
        pass

    async def on_prompt_choice(
        self, options, request_id, tool_title="", tool_purpose="", tool_input=""
    ):
        pass


class _Prov:
    """Asks for one ``execute_bash`` and records the answer."""

    def __init__(self):
        self.approved, self.rejected = [], []

    async def stream(self, message):
        yield LLMEvent(
            kind=EVENT_PERMISSION_REQUEST,
            title="Run: ls",
            request_id="r1",
            tool_kind="execute",
            child_calls_marked=True,
        )
        yield LLMEvent(kind=EVENT_COMPLETE, stop_reason="end_turn")

    async def approve_tool(self, request_id, *, always=False):
        self.approved.append(request_id)
        return True

    async def reject_tool(self, request_id):
        self.rejected.append(request_id)


def _cfg(**shared) -> KiroCrewConfig:
    cfg = KiroCrewConfig()
    cfg.slack = _build_slack_config(
        {"shared_access": {"enabled": True, "user_ids": [FRIEND, PAL], **shared}}
    )
    return cfg


def _install(mp, **shared) -> None:
    mp.setattr(session_trust, "_trusted_sessions", {})
    mp.setattr(session_trust, "trust_permitted", lambda: True)
    mp.setattr(handler, "_owner_id", OWNER)
    mp.setattr(handler, "_orch_cfg", _cfg(**shared))
    shared_access.install(None)
    for user in (FRIEND, PAL):
        asyncio.run(shared_access.prime_shared_user(user))


@pytest.fixture(autouse=True)
def _env(_floor_monkeypatch):
    _install(_floor_monkeypatch)
    yield
    shared_access.reset()


def _mode(mode: str, yolo: bool) -> str:
    orch = SimpleNamespace(
        _approval_mode=None, _cfg=SimpleNamespace(agent=SimpleNamespace(approval_mode=mode))
    )
    return events_queue._resolve_approval_mode(orch)


def _run(monkeypatch, sender, *, mode="auto", yolo=False, owner_trust=False, own_trust=False):
    """``(approved, prompts, driver kwargs)`` for *sender*'s ``execute_bash`` request."""
    from slack_transport_dispatch_helpers import (
        _MSG_TS,
        RecordingSlackClient,
        ScriptedProvider,
        _CapturingSessions,
    )

    from kiro_crew.messaging import driver as driver_module

    monkeypatch.setattr(transport_dispatch, "_get_default_agent", lambda: "kirocrew")
    monkeypatch.setattr(transport_dispatch, "_hydrate_thread_overrides", AsyncMock())
    monkeypatch.setattr(transport_dispatch, "_hydrate_conv_flags", lambda *a, **k: None)
    monkeypatch.setattr(transport_dispatch, "_thread_agents", {})
    monkeypatch.setattr(driver_module, "sel", lambda: MagicMock())
    monkeypatch.setattr("kiro_crew.slack.events.is_yolo_mode", lambda: yolo)
    monkeypatch.setattr(thread_trust, "sender_trusted", lambda *a, **k: own_trust)
    prov = _Prov()
    prompts: list = []
    seen: dict = {}

    async def _ask(event):
        prompts.append(event.request_id)
        return False

    class _Driver:
        def __init__(self, _client, _renderer, **kw):
            seen["kw"] = dict(kw)
            kw["decider"] = _ask if kw.get("decider") is not None else None
            self._real = TurnDriver(prov, _Quiet(TransportCapabilities()), **kw)
            self.completion_observed = True

        async def run(self, message):
            return await self._real.run(message)

        def __getattr__(self, name):
            return getattr(self._real, name)

    if owner_trust:
        session_trust.add_trusted_session("slack:" + KEY_TS)
    monkeypatch.setattr(transport_dispatch, "TurnDriver", _Driver)
    asyncio.run(
        transport_dispatch.handle_message_transport(
            slack=RecordingSlackClient(),
            sessions=_CapturingSessions(ScriptedProvider([])),
            channel="C1",
            text="run ls",
            thread_ts=None,
            msg_ts=_MSG_TS,
            user_id=sender,
            context_builder=None,
            conversation_log=None,
            approval_mode=_mode(mode, yolo),
        )
    )
    return prov.approved, prompts, seen["kw"]


# ── The level and its default ──


def test_the_default_level_is_prompt():
    assert DEFAULT_SHARED_TRUST == "prompt"
    assert SlackSharedAccessConfig().trust == "prompt"
    assert _build_shared_access({"enabled": True}).trust == "prompt"
    assert shared_access.trust_level(_cfg(), FRIEND) == "prompt"


def test_a_per_user_entry_overrides_the_default_for_that_user_only():
    cfg = _cfg(trust="prompt", trust_by_user={FRIEND: "owner", PAL: "chat"})
    assert shared_access.trust_level(cfg, FRIEND) == "owner"
    assert shared_access.trust_level(cfg, PAL) == "chat"
    cfg = _cfg(trust="owner", trust_by_user={FRIEND: "chat"})
    assert shared_access.trust_level(cfg, FRIEND) == "chat"
    assert shared_access.trust_level(cfg, PAL) == "owner"


def test_the_owner_and_a_stranger_have_no_level():
    from kiro_crew.slack.handler_runtime.access import shared_trust_of

    assert shared_trust_of(OWNER) is None
    assert shared_trust_of("UNOBODY001") is None
    assert shared_trust_of(FRIEND) == "prompt"


# ── Validation ──


def test_a_bad_level_reads_as_prompt_and_is_reported_once(caplog):
    raw = {
        "enabled": True,
        "user_ids": [FRIEND],
        "trust": "yolo",
        "trust_by_user": {FRIEND: "root", PAL: "owner", "not-an-id": "owner"},
    }
    with caplog.at_level(logging.ERROR, logger="kiro_crew.config.loader"):
        built = _build_shared_access(raw)
        _build_shared_access(raw)
    assert built.trust == "prompt"
    assert built.trust_by_user == {FRIEND: "prompt", PAL: "owner"}  # a typo never widens
    text = [r.getMessage() for r in caplog.records if r.name == "kiro_crew.config.loader"]
    assert len(text) == 4  # trust, FRIEND level, 'not-an-id', PAL not listed; twice read, once said
    assert any("trust is 'yolo'" in t and "owner, prompt, chat" in t for t in text)
    assert any(f"[{FRIEND}] is 'root'" in t for t in text)
    assert any("'not-an-id'" in t and "member id" in t for t in text)
    assert any(PAL in t and "not on slack.shared_access.user_ids" in t for t in text)


def test_a_clean_section_reports_nothing():
    raw = {"user_ids": [FRIEND], "trust": "chat", "trust_by_user": {FRIEND: "owner"}}
    assert shared_trust_problems(raw) == []
    assert shared_trust_problems({}) == []
    assert shared_trust_problems("x") == []
    assert shared_trust_problems({"trust_by_user": ["a"]})  # not a mapping


# ── Transport path: level x approval mode ──

#: approval mode setting, owner /yolo
_MODES = {
    "auto": ("auto", False),
    "yolo": ("interactive", True),
    "interactive": ("interactive", False),
}


@pytest.mark.parametrize("name", list(_MODES))
def test_owner_level_runs_under_the_owners_mode(monkeypatch, name):
    mode, yolo = _MODES[name]
    _install(monkeypatch, trust="owner")
    approved, prompts, _kw = _run(monkeypatch, FRIEND, mode=mode, yolo=yolo)
    assert (approved, prompts) == ((["r1"], []) if name != "interactive" else ([], ["r1"]))


@pytest.mark.parametrize("name", list(_MODES))
def test_prompt_level_asks_under_every_mode(monkeypatch, name):
    mode, yolo = _MODES[name]
    approved, prompts, kw = _run(monkeypatch, FRIEND, mode=mode, yolo=yolo)
    assert (approved, prompts) == ([], ["r1"])
    assert kw["approval_mode"] == APPROVAL_INTERACTIVE
    assert kw["auto_approve_tool"] is None  # the sub-agent spawn rung asks too
    assert "deny_all_tools" not in kw


@pytest.mark.parametrize("level", ["owner", "prompt"])
@pytest.mark.parametrize("name", list(_MODES))
def test_the_owners_session_trust_never_covers_a_shared_user(monkeypatch, level, name):
    mode, yolo = _MODES[name]
    _install(monkeypatch, trust=level)
    approved, prompts, _kw = _run(monkeypatch, FRIEND, mode="interactive", owner_trust=True)
    assert (approved, prompts) == ([], ["r1"])


@pytest.mark.parametrize("level", ["owner", "prompt"])
@pytest.mark.parametrize("name", list(_MODES))
def test_their_own_trust_covers_their_own_thread_at_both_levels(monkeypatch, level, name):
    mode, yolo = _MODES[name]
    _install(monkeypatch, trust=level)
    approved, prompts, _kw = _run(monkeypatch, FRIEND, mode="interactive", own_trust=True)
    assert (approved, prompts) == (["r1"], [])


def test_the_override_decides_per_user(monkeypatch):
    _install(monkeypatch, trust="prompt", trust_by_user={FRIEND: "owner"})
    assert _run(monkeypatch, FRIEND, mode="auto")[:2] == (["r1"], [])
    assert _run(monkeypatch, PAL, mode="auto")[:2] == ([], ["r1"])
    _install(monkeypatch, trust="owner", trust_by_user={FRIEND: "prompt"})
    assert _run(monkeypatch, FRIEND, mode="auto")[:2] == ([], ["r1"])
    assert _run(monkeypatch, PAL, mode="auto")[:2] == (["r1"], [])


def test_the_owner_is_unchanged_whatever_the_policy(monkeypatch):
    approved, prompts, kw = _run(monkeypatch, OWNER, mode="auto")
    assert (approved, prompts) == (["r1"], []) and kw["approval_mode"] == APPROVAL_AUTO


def test_a_trusted_bot_keeps_riding_the_owners_grants(monkeypatch):
    approved, _prompts, _kw = _run(monkeypatch, BOT, mode="interactive", yolo=True)
    assert approved == ["r1"]
    approved, _prompts, _kw = _run(monkeypatch, BOT, mode="interactive", owner_trust=True)
    assert approved == ["r1"]


# ── The chat level ──


def test_chat_level_hands_the_turn_to_the_toolless_path_and_never_builds_the_owners(monkeypatch):
    from slack_transport_dispatch_helpers import (
        _MSG_TS,
        RecordingSlackClient,
        ScriptedProvider,
        _CapturingSessions,
    )

    _install(monkeypatch, trust="owner", trust_by_user={FRIEND: "chat"})
    chat, driver = AsyncMock(), MagicMock()
    monkeypatch.setattr(transport_dispatch, "run_shared_chat_turn", chat)
    monkeypatch.setattr(transport_dispatch, "TurnDriver", driver)
    asyncio.run(
        transport_dispatch.handle_message_transport(
            slack=RecordingSlackClient(),
            sessions=_CapturingSessions(ScriptedProvider([])),
            channel="C1",
            text="hello",
            thread_ts=None,
            msg_ts=_MSG_TS,
            user_id=FRIEND,
            approval_mode=APPROVAL_AUTO,
        )
    )
    chat.assert_awaited_once()
    driver.assert_not_called()


def test_a_chat_session_is_the_users_own_and_outside_the_slack_namespace():
    key = shared_chat_turn.chat_session_key(FRIEND, "C1", KEY_TS)
    assert key != "slack:" + KEY_TS and not key.startswith("slack:")
    assert key != shared_chat_turn.chat_session_key(PAL, "C1", KEY_TS)


def test_a_chat_turn_goes_through_the_toolless_channel_pipeline(monkeypatch):
    seen: list = []

    async def _drive(turn, *, sessions, ctx_builder):
        seen.append(turn)

    monkeypatch.setattr(shared_chat_turn, "drive_turn", _drive)
    monkeypatch.setattr(shared_chat_turn, "SlackRenderer", MagicMock())
    asyncio.run(
        shared_chat_turn.run_shared_chat_turn(
            MagicMock(), MagicMock(), "C1", "hi", None, KEY_TS, FRIEND, context_builder=None
        )
    )
    (turn,) = seen
    assert turn.session_key == shared_chat_turn.chat_session_key(FRIEND, "C1", KEY_TS)
    assert turn.agent == "kirocrew-guest"
    assert turn.deny_all_tools is True and turn.minimal_context is True
    assert turn.approval_mode == APPROVAL_INTERACTIVE and turn.decider is None
    assert turn.auto_approve_session is None and turn.honor_auto_approve is False


# ── Native ladder (review-mode channels) ──


def _event(**kw) -> LLMEvent:
    return LLMEvent(
        kind=EVENT_PERMISSION_REQUEST,
        title="Run: ls",
        request_id="r1",
        tool_kind="execute",
        child_calls_marked=True,
        **kw,
    )


def _native(monkeypatch, sender, *, mode, yolo=False, hook_auto=False, own_trust=False):
    import test_slack_ladder_held_bot_limit as ladder

    from kiro_crew import mate_held_rules

    monkeypatch.setattr(mate_held_rules, "held_for", lambda *a, **k: [])
    monkeypatch.setattr(handler, "sel", MagicMock())
    prompt = AsyncMock(return_value=False)
    monkeypatch.setattr(handler, "_request_approval", prompt)
    monkeypatch.setattr(handler, "is_yolo_mode", lambda: yolo)
    monkeypatch.setattr(handler, "_should_auto_approve_spawn", lambda cb, ev: False)
    monkeypatch.setattr(thread_trust, "holds_grant", lambda *a, **k: own_trust)
    monkeypatch.setattr(thread_trust, "sender_trusted", lambda *a, **k: own_trust)
    builder = None
    if hook_auto:
        verdict = SimpleNamespace(action=TOOL_AUTO_APPROVE, reason="", tier="")
        builder = SimpleNamespace(hooks=SimpleNamespace(on_tool_call=lambda *a, **k: verdict))
        monkeypatch.setattr(handler, "run_in_tool_gate_pool", AsyncMock(return_value=verdict))
        monkeypatch.setattr(handler.name_grant, "refusal_for_event", AsyncMock(return_value=None))
    client = MagicMock()
    client.approve_tool = AsyncMock(return_value=True)
    client.reject_tool = AsyncMock()
    turn = ladder._turn(mode, builder)
    turn.user_id = sender
    turn.sessions = MagicMock()
    asyncio.run(handler._answer_permission_request(turn, client, _event()))
    return client.approve_tool.await_count == 1, prompt.await_count == 1


@pytest.mark.parametrize(
    "mode, yolo, hook_auto",
    [
        (APPROVAL_AUTO, False, False),
        (APPROVAL_INTERACTIVE, True, False),
        (APPROVAL_INTERACTIVE, False, True),
    ],
    ids=["auto", "yolo", "hook auto-approve"],
)
def test_native_prompt_level_asks_where_the_owner_level_does_not(
    monkeypatch, mode, yolo, hook_auto
):
    _install(monkeypatch, trust="owner")
    assert _native(monkeypatch, FRIEND, mode=mode, yolo=yolo, hook_auto=hook_auto) == (
        True,
        False,
    )
    _install(monkeypatch, trust="prompt")
    assert _native(monkeypatch, FRIEND, mode=mode, yolo=yolo, hook_auto=hook_auto) == (
        False,
        True,
    )


def test_native_their_own_trust_still_covers_the_prompt_level(monkeypatch):
    assert _native(monkeypatch, FRIEND, mode=APPROVAL_AUTO, own_trust=True) == (True, False)


def test_native_owner_and_the_override(monkeypatch):
    assert _native(monkeypatch, OWNER, mode=APPROVAL_AUTO) == (True, False)
    _install(monkeypatch, trust="prompt", trust_by_user={PAL: "owner"})
    assert _native(monkeypatch, PAL, mode=APPROVAL_AUTO) == (True, False)
    assert _native(monkeypatch, FRIEND, mode=APPROVAL_AUTO) == (False, True)


# ── Sessions with their own approval settings: closed to the chat level only ──


@pytest.mark.parametrize("level, opens", [("owner", True), ("prompt", True), ("chat", False)])
def test_a_chat_user_opens_no_code_channel_or_conductor_thread(monkeypatch, level, opens):
    from kiro_crew.slack import conductor_thread
    from kiro_crew.slack.code_channels.shared_refusal import opener_of_request

    _install(monkeypatch, trust=level)
    assert opener_of_request(FRIEND) == (FRIEND if opens else None)
    assert conductor_thread.opener_for(FRIEND) == (FRIEND if opens else "")
    assert opener_of_request(OWNER) == "" and conductor_thread.opener_for(OWNER) == ""


@pytest.mark.parametrize("level, routed", [("owner", True), ("prompt", True), ("chat", False)])
def test_a_linked_thread_sends_a_chat_user_to_their_own_turn(monkeypatch, level, routed):
    from unittest.mock import patch

    _install(monkeypatch, trust=level)
    slot = MagicMock(key="slot1", linked_session_key="dash:1", _queue=[], running=True)
    slot.queue_append = MagicMock(return_value="q1")
    ds = MagicMock(get_linked_slot=MagicMock(return_value=slot), _background_tasks=set())
    slack = MagicMock(post_message=AsyncMock(), post_blocks=AsyncMock())
    with (
        patch.object(handler, "_dashboard_state", ds),
        patch.object(handler, "shared_user_refused_for_session", AsyncMock(return_value=False)),
        patch("kiro_crew.slack.code_channels.routing.shared_user_refused_in", return_value=False),
        patch(
            "kiro_crew.slack.code_channels.routing.shared_user_refused_unbound",
            AsyncMock(return_value=False),
        ),
        patch("kiro_crew.dashboard.chat._run_chat", AsyncMock()),
    ):
        outcome = asyncio.run(
            handler.route_linked_thread("hello", "slack:t1", FRIEND, "C1", slack, "t1")
        )
    if routed:
        assert outcome is handler.LinkedRoute.ROUTED
    else:
        # Not refused: the thread stays open, the message takes the tool-less turn.
        assert outcome is handler.LinkedRoute.UNROUTED
        slack.post_message.assert_not_awaited()


def _served(monkeypatch, user, *, review):
    ran: list = []

    async def _chat(*a, **k):
        ran.append(a)

    monkeypatch.setattr(shared_chat_turn, "run_shared_chat_turn", _chat)
    slack = MagicMock(post_message=AsyncMock())
    served = asyncio.run(
        shared_chat_turn.served_as_chat_user(
            slack, MagicMock(), "C1", "hi", None, KEY_TS, user, review=review
        )
    )
    return served, ran, slack


def test_the_native_path_hands_a_chat_user_to_the_toolless_turn(monkeypatch):
    from kiro_crew.slack.shared_access import SHARED_CHAT_UNSERVED_TEXT

    _install(monkeypatch, trust="chat")
    served, ran, slack = _served(monkeypatch, FRIEND, review=False)
    assert served and len(ran) == 1 and not slack.post_message.await_count
    # A review-mode channel holds replies for the owner; the tool-less turn does not.
    served, ran, slack = _served(monkeypatch, FRIEND, review=True)
    assert served and ran == []
    slack.post_message.assert_awaited_once_with("C1", SHARED_CHAT_UNSERVED_TEXT, KEY_TS)
    _install(monkeypatch, trust="prompt")
    assert _served(monkeypatch, FRIEND, review=False)[:2] == (False, [])
    assert _served(monkeypatch, OWNER, review=False)[:2] == (False, [])


def test_every_native_entry_hands_a_chat_user_off_before_anything_runs(monkeypatch):
    _install(monkeypatch, trust="chat")
    chat = AsyncMock()
    monkeypatch.setattr(shared_chat_turn, "run_shared_chat_turn", chat)
    sessions = MagicMock()
    asyncio.run(handler.handle_message(MagicMock(), sessions, "C1", "pick A", None, KEY_TS, FRIEND))
    chat.assert_awaited_once()
    sessions.get_or_create.assert_not_called()


def test_native_chat_level_asks_too_if_it_is_ever_reached(monkeypatch):
    _install(monkeypatch, trust="chat")
    assert _native(monkeypatch, FRIEND, mode=APPROVAL_AUTO, yolo=True) == (False, True)


def test_a_settings_write_keeps_the_trust_keys(monkeypatch):
    from kiro_crew.dashboard import slack_shared_access

    doc = {
        "slack": {
            "shared_access": {
                "enabled": True,
                "user_ids": [FRIEND],
                "trust": "chat",
                "trust_by_user": {FRIEND: "owner"},
            }
        }
    }
    seen: dict = {}

    def _locked(path, mutate=None, **_k):
        seen["doc"] = mutate(doc)

    async def _run_write(fn, *a, **k):
        return fn(*a, **k)

    import kiro_crew.config.loader as loader_document  # the facade: it writes every holder
    import kiro_crew.dashboard.chat_utils_awaits as awaits
    import kiro_crew.dashboard.handlers.core as core

    monkeypatch.setattr(loader_document, "update_config_locked", _locked)
    monkeypatch.setattr(awaits, "run_config_write", _run_write)
    monkeypatch.setattr(core, "_hot_apply_after_write", AsyncMock())
    asyncio.run(slack_shared_access._commit(lambda section: section["user_ids"].append(PAL)))
    section = seen["doc"]["slack"]["shared_access"]
    assert section["trust"] == "chat" and section["trust_by_user"] == {FRIEND: "owner"}
    assert section["user_ids"] == [FRIEND, PAL]


@pytest.mark.parametrize("level, admitted", [("owner", True), ("prompt", True), ("chat", False)])
def test_a_code_channels_opener_at_chat_level_drives_nothing(monkeypatch, level, admitted):
    from kiro_crew.slack.code_channels.shared_refusal import opener_admitted

    _install(monkeypatch, trust=level)
    monkeypatch.setattr(shared_access, "still_confirmed", lambda *a, **k: True)
    channel = SimpleNamespace(opener=FRIEND, thread=False, channel_wide=False)
    conductor = SimpleNamespace(opener=PAL, thread=True, channel_wide=False)
    assert opener_admitted(channel, FRIEND) is admitted
    # A Conductor thread admits every shared user, chat included.
    assert opener_admitted(conductor, FRIEND) is True


def test_a_chat_user_never_claims_a_channel_bot_or_conductor(monkeypatch):
    from kiro_crew.slack import channel_handler

    _install(monkeypatch, trust="chat")
    may_claim, claim = AsyncMock(return_value=True), AsyncMock(return_value=False)
    monkeypatch.setattr(channel_handler, "may_claim", may_claim)
    monkeypatch.setattr(channel_handler, "claim", claim)
    slack = MagicMock(post_message=AsyncMock())
    outcome = asyncio.run(
        handler.route_linked_thread("hello", "slack:t1", FRIEND, "C1", slack, "t1")
    )
    assert outcome is handler.LinkedRoute.UNROUTED
    may_claim.assert_not_awaited()
    claim.assert_not_awaited()
    slack.post_message.assert_not_awaited()


def test_a_withdrawn_channel_starts_no_chat_turn(monkeypatch):
    _install(monkeypatch, trust="chat")
    chat = AsyncMock()
    monkeypatch.setattr(shared_chat_turn, "run_shared_chat_turn", chat)
    monkeypatch.setattr(handler, "channel_refusal", lambda *a, **k: "withdrawn")
    asyncio.run(handler.handle_message(MagicMock(), MagicMock(), "C1", "hi", None, KEY_TS, FRIEND))
    chat.assert_not_awaited()


def test_thread_follow_admits_a_reply_in_a_chat_users_own_session(monkeypatch):
    from kiro_crew.slack import events_inbound

    key = shared_chat_turn.chat_session_key(FRIEND, "C1", KEY_TS)
    sessions = MagicMock(get_session_for_thread=MagicMock(return_value=None))
    sessions.has_session = lambda k: k == key
    orch = SimpleNamespace(sessions=sessions, conv_log=None)
    monkeypatch.setattr("kiro_crew.slack.events.sel", lambda: MagicMock())  # the facade

    def _admits(sender):
        return events_inbound._thread_follow_admits(
            orch,
            thread_follow=True,
            activation="mention",
            thread_ts=KEY_TS,
            text="and then?",
            sender_id=sender,
            channel="C1",
        )

    assert _admits(FRIEND)
    assert not _admits(PAL)  # another person's reply is not theirs to follow


def test_a_chat_turn_reads_the_live_slack_settings_and_keeps_its_spool_route(monkeypatch):
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.messaging.inbound_spool import InboundRoute

    cfg = _cfg()
    cfg.slack.reactions_enabled = False
    cfg.slack.show_thinking = False
    # The gateway's live config, never a load on the event loop.
    monkeypatch.setattr(handler, "_orch_cfg", cfg)
    monkeypatch.setattr(
        KiroCrewConfig, "load", classmethod(lambda cls, *a, **k: pytest.fail("loaded"))
    )
    renderer = MagicMock()
    monkeypatch.setattr(shared_chat_turn, "SlackRenderer", renderer)
    seen: list = []

    async def _drive(turn, *, sessions, ctx_builder):
        seen.append(turn)

    monkeypatch.setattr(shared_chat_turn, "drive_turn", _drive)
    route = InboundRoute(conversation_id="C1", text="hi", user_id=FRIEND, thread_id=KEY_TS)
    asyncio.run(
        shared_chat_turn.run_shared_chat_turn(
            MagicMock(), MagicMock(), "C1", "hi", None, KEY_TS, FRIEND, inbound_route=route
        )
    )
    kw = renderer.call_args.kwargs
    assert kw["reactions_enabled"] is False and kw["show_thinking"] is False
    assert seen[0].inbound_route is route


@pytest.mark.parametrize("level, held", [("owner", False), ("prompt", True), ("chat", True)])
def test_native_soft_confirm_holds_a_call_under_yolo_below_owner(monkeypatch, level, held):
    from kiro_crew import person_ask

    _install(monkeypatch, trust=level)
    asked: list = []

    async def _held(event, *, soft_confirm=False):
        asked.append(soft_confirm)
        return []

    monkeypatch.setattr(person_ask, "held_phrases", _held)
    _native(monkeypatch, FRIEND, mode=APPROVAL_INTERACTIVE, yolo=True)
    assert asked == [held]


def test_transport_holds_a_soft_confirm_call_under_yolo_at_prompt(monkeypatch):
    monkeypatch.setattr(transport_dispatch, "is_yolo_mode", lambda: True)
    _, _, kw = _run(monkeypatch, FRIEND, mode="interactive", yolo=True)
    assert kw["soft_confirm_yolo"]() is False
    # The owner's YOLO does not answer the call either: it asks.
    assert kw["auto_approve_session"]() is False
    _install(monkeypatch, trust="owner")
    _, _, kw = _run(monkeypatch, FRIEND, mode="interactive", yolo=True)
    assert kw["soft_confirm_yolo"]() is True  # the owner's own YOLO read


def test_a_flat_dm_chat_user_keeps_one_session_and_answers_at_the_root(monkeypatch):
    seen: list = []

    async def _drive(turn, *, sessions, ctx_builder):
        seen.append(turn.session_key)

    renderer = MagicMock()
    monkeypatch.setattr(shared_chat_turn, "drive_turn", _drive)
    monkeypatch.setattr(shared_chat_turn, "SlackRenderer", renderer)
    for ts in ("1.1", "2.2"):
        asyncio.run(
            shared_chat_turn.run_shared_chat_turn(
                MagicMock(), MagicMock(), "D1", "hi", None, ts, FRIEND, flat_dm=True
            )
        )
    assert seen[0] == seen[1] == shared_chat_turn.chat_session_key(FRIEND, "D1", "dm")
    assert renderer.call_args.args[2] is None  # posted at the DM root


def test_a_queued_chat_message_in_a_review_channel_reads_the_channels_activation(monkeypatch):
    """A queued message passes no activation; the review channel's own still holds it."""
    from kiro_crew.slack.shared_access import SHARED_CHAT_UNSERVED_TEXT

    _install(monkeypatch, trust="chat")
    from kiro_crew.config.loader_config import ChannelConfig
    from kiro_crew.config.sections_slack import ACTIVATION_REVIEW

    cfg = _cfg(trust="chat")
    cfg.slack_channels = {"C1": ChannelConfig(activation=ACTIVATION_REVIEW)}
    monkeypatch.setattr(handler, "_orch_cfg", cfg)
    chat = AsyncMock()
    monkeypatch.setattr(shared_chat_turn, "run_shared_chat_turn", chat)
    slack = MagicMock(post_message=AsyncMock())
    asyncio.run(handler.handle_message(slack, MagicMock(), "C1", "hi", None, KEY_TS, FRIEND))
    chat.assert_not_awaited()
    slack.post_message.assert_awaited_once_with("C1", SHARED_CHAT_UNSERVED_TEXT, KEY_TS)


def test_the_native_path_refuses_a_chat_users_command_before_the_hand_off(monkeypatch):
    from kiro_crew.slack.shared_access import SHARED_OWNER_ONLY_TEXT

    _install(monkeypatch, trust="chat")
    chat = AsyncMock()
    monkeypatch.setattr(shared_chat_turn, "run_shared_chat_turn", chat)
    monkeypatch.setattr(handler, "sel", MagicMock())
    slack = MagicMock(post_message=AsyncMock())
    asyncio.run(handler.handle_message(slack, MagicMock(), "C1", "/model x", None, KEY_TS, FRIEND))
    chat.assert_not_awaited()
    slack.post_message.assert_awaited_once_with("C1", SHARED_OWNER_ONLY_TEXT, KEY_TS)


def test_a_chat_turn_carries_the_threads_no_persistence_setting(monkeypatch):
    _install(monkeypatch, trust="chat")
    chat = AsyncMock()
    monkeypatch.setattr(shared_chat_turn, "run_shared_chat_turn", chat)
    monkeypatch.setattr(handler, "_is_slack_restricted", lambda key: True)
    asyncio.run(handler.handle_message(MagicMock(), MagicMock(), "C1", "hi", None, KEY_TS, FRIEND))
    assert chat.await_args.kwargs["inbound_restricted"] is True
    renderer = MagicMock()
    monkeypatch.setattr(shared_chat_turn, "SlackRenderer", renderer)
    seen: list = []

    async def _drive(turn, *, sessions, ctx_builder):
        seen.append(turn)

    monkeypatch.setattr(shared_chat_turn, "drive_turn", _drive)
    monkeypatch.setattr(shared_chat_turn, "run_shared_chat_turn", _real_chat_turn)
    asyncio.run(
        shared_chat_turn.run_shared_chat_turn(
            MagicMock(), MagicMock(), "C1", "hi", None, KEY_TS, FRIEND, inbound_restricted=True
        )
    )
    assert seen[0].inbound_restricted is True


_real_chat_turn = shared_chat_turn.run_shared_chat_turn


def test_removing_a_shared_user_drops_their_trust_override():
    from kiro_crew.dashboard.slack_shared_access import drop_shared_user

    section = {
        "user_ids": [FRIEND, PAL],
        "trust": "prompt",
        "trust_by_user": {FRIEND: "owner", PAL: "chat"},
    }
    drop_shared_user(section, FRIEND)
    assert section == {"user_ids": [PAL], "trust": "prompt", "trust_by_user": {PAL: "chat"}}
    drop_shared_user(section, "UNOBODY001")
    assert section["trust_by_user"] == {PAL: "chat"}


def test_removing_a_shared_user_drops_an_override_written_with_spaces():
    from kiro_crew.dashboard.slack_shared_access import drop_shared_user

    section = {"user_ids": [FRIEND], "trust_by_user": {f" {FRIEND} ": "owner", PAL: "chat"}}
    drop_shared_user(section, FRIEND)
    assert section["trust_by_user"] == {PAL: "chat"}


@pytest.mark.parametrize(
    "level, asker, refused",
    [
        ("chat", None, True),
        ("chat", "dashboard:owner-chat", True),
        ("chat", f"slack-chat:{FRIEND}:C1:{KEY_TS}", False),
        ("prompt", None, False),
    ],
)
def test_a_chat_user_cannot_spend_another_sessions_question(monkeypatch, level, asker, refused):
    from kiro_crew.slack import interactions_options

    _install(monkeypatch, trust=level)
    told = AsyncMock()
    monkeypatch.setattr(interactions_options, "_tell_user", told)
    monkeypatch.setattr(interactions_options, "sel", MagicMock())
    out = asyncio.run(
        interactions_options._chat_user_answer_refused("C1", FRIEND, KEY_TS, "options", asker)
    )
    assert out is refused
    assert told.await_count == (1 if refused else 0)


def test_a_guest_turns_options_carry_its_own_session_as_the_asker(monkeypatch):
    from kiro_crew.slack.outbound import decode_options_token

    monkeypatch.setattr(handler, "_orch_cfg", _cfg())
    built: list = []

    class _Renderer:
        def __init__(self, *a, **k) -> None:
            self.stamp_options = None
            built.append(self)

    monkeypatch.setattr(shared_chat_turn, "SlackRenderer", _Renderer)
    monkeypatch.setattr(shared_chat_turn, "drive_turn", AsyncMock())
    asyncio.run(
        _real_chat_turn(MagicMock(), MagicMock(), "C1", "hi", None, KEY_TS, FRIEND, flat_dm=True)
    )
    token = asyncio.run(built[0].stamp_options("raw"))
    asker = decode_options_token(token)
    assert asker is not None
    assert asker[0] == shared_chat_turn.chat_session_key(FRIEND, "C1", "dm")
    assert shared_chat_turn.owns_chat_session(FRIEND, asker[0])
    assert not shared_chat_turn.owns_chat_session(PAL, asker[0])


@pytest.mark.parametrize("thread, flat", [("dm", True), (KEY_TS, False)])
def test_an_answer_to_a_guest_card_goes_back_to_the_session_that_asked(monkeypatch, thread, flat):
    _install(monkeypatch, trust="chat")
    chat = AsyncMock()
    monkeypatch.setattr(shared_chat_turn, "run_shared_chat_turn", chat)
    asker = shared_chat_turn.chat_session_key(FRIEND, "C1", thread)
    served = asyncio.run(
        shared_chat_turn.served_as_chat_user(
            MagicMock(),
            MagicMock(),
            "C1",
            "A",
            KEY_TS,
            KEY_TS,
            FRIEND,
            review=False,
            asker_key=asker,
        )
    )
    assert served and chat.await_args.kwargs["flat_dm"] is flat


@pytest.mark.parametrize("level", ["chat", "prompt"])
def test_a_chat_users_stop_ends_their_own_guest_session(monkeypatch, level):
    from kiro_crew.slack import events

    _install(monkeypatch, trust=level)
    key = events._chat_user_stop_key(FRIEND, "C1", KEY_TS, flat=False)
    flat = events._chat_user_stop_key(FRIEND, "D1", "slack:D1", flat=True)
    if level == "chat":
        assert key == shared_chat_turn.chat_session_key(FRIEND, "C1", KEY_TS)
        assert flat == shared_chat_turn.chat_session_key(FRIEND, "D1", "dm")
    else:
        assert (key, flat) == (KEY_TS, "slack:D1")
    assert events._chat_user_stop_key(OWNER, "C1", KEY_TS, flat=False) == KEY_TS


@pytest.mark.parametrize("clicker", [PAL, OWNER], ids=["another shared user", "the owner"])
def test_nobody_else_answers_a_guests_card(monkeypatch, clicker):
    from kiro_crew.slack import interactions_options

    _install(monkeypatch, trust="prompt")
    told = AsyncMock()
    monkeypatch.setattr(interactions_options, "_tell_user", told)
    monkeypatch.setattr(interactions_options, "sel", MagicMock())
    guest = shared_chat_turn.chat_session_key(FRIEND, "C1", KEY_TS)
    refused = asyncio.run(
        interactions_options._chat_user_answer_refused("C1", clicker, KEY_TS, "options", guest)
    )
    assert refused is True and told.await_count == 1
    # A card from any other session is left to the checks it always had.
    assert not asyncio.run(
        interactions_options._chat_user_answer_refused(
            "C1", clicker, KEY_TS, "options", "dashboard:x"
        )
    )


def test_a_chat_users_click_on_the_owners_action_card_spends_nothing(monkeypatch):
    from kiro_crew.slack import interactions_options

    _install(monkeypatch, trust="chat")
    monkeypatch.setattr(
        interactions_options, "_orch", SimpleNamespace(dashboard_state=None, slack=None)
    )
    monkeypatch.setattr(
        interactions_options, "_shared_answer_refused", AsyncMock(return_value=False)
    )
    monkeypatch.setattr(
        interactions_options, "_shared_destination_refused", AsyncMock(return_value=False)
    )
    told = AsyncMock()
    monkeypatch.setattr(interactions_options, "_tell_user", told)
    monkeypatch.setattr(interactions_options, "sel", MagicMock())
    client = AsyncMock()
    monkeypatch.setattr(interactions_options, "client_after_reconnect", client)
    asyncio.run(
        interactions_options._route_action_to_session(
            "C1", "9.9", KEY_TS, FRIEND, "T1", "Deploy", "{}", "action", "a1", []
        )
    )
    told.assert_awaited_once()
    client.assert_not_awaited()
