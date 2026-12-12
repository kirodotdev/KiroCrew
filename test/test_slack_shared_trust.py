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
    monkeypatch.setattr(events_queue, "is_yolo_mode", lambda: yolo)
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
    with caplog.at_level(logging.ERROR):
        built = _build_shared_access(raw)
        _build_shared_access(raw)
    assert built.trust == "prompt"
    assert built.trust_by_user == {FRIEND: "prompt", PAL: "owner"}  # a typo never widens
    text = [r.getMessage() for r in caplog.records]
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


def _chat_turn(monkeypatch, *, refuse=False):
    """Run ``run_shared_chat_turn`` with the tool-less seam stubbed; returns what it built."""
    seen: dict = {"acquire": {}, "posts": []}

    async def _acquire(sessions, key, **kw):
        seen["acquire"] = {"key": key, **kw}
        return (MagicMock(), True, False), SimpleNamespace(stop_gen=0)

    class _Driver:
        def __init__(self, client, renderer, **kw):
            seen["driver"] = kw
            self.completion_observed = True

        async def run(self, message):
            seen["message"] = message
            return "ok"

    async def _unavailable(*a, **k):
        if refuse:
            raise shared_chat_turn.ToollessTurnUnavailable("no tool-less spec")

    monkeypatch.setattr("kiro_crew.agent_sdk.spec_hooks.acquire_with_token", _acquire)
    monkeypatch.setattr(shared_chat_turn, "TurnDriver", _Driver)
    monkeypatch.setattr(shared_chat_turn, "_read_spec", AsyncMock(return_value=True))
    monkeypatch.setattr(shared_chat_turn, "_work_dir", AsyncMock(return_value="/scratch/x"))
    monkeypatch.setattr(shared_chat_turn, "_guest_spec_repair_count", lambda: 0)
    monkeypatch.setattr(shared_chat_turn, "_refuse_before_spawn_unless_toolless", lambda *a: None)
    monkeypatch.setattr(shared_chat_turn, "_refuse_unless_toolless", _unavailable)
    monkeypatch.setattr(shared_chat_turn, "session_store_for_turn", AsyncMock(return_value="s"))

    async def _embed(fn, *a, **k):
        seen["build"] = k
        return "PROMPT", None

    monkeypatch.setattr(shared_chat_turn, "run_in_embed_pool", _embed)
    renderer = MagicMock(
        on_turn_start=AsyncMock(), release_held_text=AsyncMock(), close=AsyncMock()
    )
    renderer.turn_finalized = False
    monkeypatch.setattr(shared_chat_turn, "SlackRenderer", MagicMock(return_value=renderer))
    slack = MagicMock(post_message=AsyncMock())
    sessions = MagicMock()
    asyncio.run(
        shared_chat_turn.run_shared_chat_turn(
            slack,
            sessions,
            "C1",
            "hi",
            None,
            KEY_TS,
            FRIEND,
            context_builder=SimpleNamespace(build_message=lambda *a, **k: None),
        )
    )
    return seen, slack, sessions


def test_a_chat_turn_runs_the_toolless_agent_with_minimal_context(monkeypatch):
    seen, slack, sessions = _chat_turn(monkeypatch)
    acquire = seen["acquire"]
    assert acquire["key"] == shared_chat_turn.chat_session_key(FRIEND, "C1", KEY_TS)
    assert acquire["agent"] == "kirocrew-guest" and acquire["crew_agent"] == ""
    assert acquire["cwd"] == "/scratch/x"
    kw = seen["driver"]
    assert kw["deny_all_tools"] is True and kw["decider"] is None
    assert kw["approval_mode"] == APPROVAL_INTERACTIVE
    assert not kw.get("auto_approve_session") and not kw.get("auto_approve_tool")
    assert seen["build"]["minimal_context"] is True and seen["build"]["blocks_reads"] is True
    sessions.release.assert_called_once()


def test_a_chat_turn_that_cannot_be_toolless_answers_with_the_note_and_runs_nothing(monkeypatch):
    seen, slack, sessions = _chat_turn(monkeypatch, refuse=True)
    assert "driver" not in seen
    note = slack.post_message.await_args.args[1]
    assert "Ask its owner" in note
    sessions.release.assert_called_once()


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
def test_a_dashboard_linked_thread_refuses_only_a_chat_user(monkeypatch, level, routed):
    from unittest.mock import patch

    from kiro_crew.slack.shared_access import SHARED_LINKED_REFUSED_TEXT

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
    told = [c.args[1] for c in slack.post_message.await_args_list]
    if routed:
        assert outcome is not handler.LinkedRoute.REFUSED and SHARED_LINKED_REFUSED_TEXT not in told
    else:
        assert outcome is handler.LinkedRoute.REFUSED and told == [SHARED_LINKED_REFUSED_TEXT]


def test_the_native_path_tells_a_chat_user_and_runs_nothing(monkeypatch):
    from kiro_crew.slack.shared_access import SHARED_CHAT_UNSERVED_TEXT

    _install(monkeypatch, trust="chat")
    slack = MagicMock(post_message=AsyncMock())
    assert asyncio.run(shared_chat_turn.refused_on_native_path(slack, "C1", KEY_TS, FRIEND))
    slack.post_message.assert_awaited_once_with("C1", SHARED_CHAT_UNSERVED_TEXT, KEY_TS)
    _install(monkeypatch, trust="prompt")
    assert not asyncio.run(shared_chat_turn.refused_on_native_path(slack, "C1", KEY_TS, FRIEND))
    assert not asyncio.run(shared_chat_turn.refused_on_native_path(slack, "C1", KEY_TS, OWNER))


def test_every_native_entry_refuses_a_chat_user_before_anything_runs(monkeypatch):
    _install(monkeypatch, trust="chat")
    slack = MagicMock(post_message=AsyncMock())
    sessions = MagicMock()
    asyncio.run(handler.handle_message(slack, sessions, "C1", "run ls", None, KEY_TS, FRIEND))
    slack.post_message.assert_awaited_once()
    assert "chat-only" in slack.post_message.await_args.args[1]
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

    import kiro_crew.config.loader_document as loader_document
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
    assert opener_admitted(conductor, FRIEND) is admitted
