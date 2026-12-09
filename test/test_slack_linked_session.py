# SPDX-License-Identifier: Apache-2.0
"""A Slack-linked session keeps the work ledger and carries a prompt rule instead.

The ledger gate no longer refuses a session whose replies reach Slack, whatever the
conversation (channel, thread, group DM or DM). The guard is a rule in every turn's
guidance: no local machine content in a reply. Discord, Telegram and every other
channel keep their containment, and so do the session-control gates (create, send).
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request
from chat_test_helpers import _make_state

from kiro_crew import agent
from kiro_crew import context as ctx
from kiro_crew.context_assembly import turn
from kiro_crew.dashboard import session_control as sc
from kiro_crew.dashboard.chat_utils import slot_history_key
from kiro_crew.dashboard.handlers import work_ledger as ledger_routes
from kiro_crew.dashboard.handlers import work_ledger_caller
from kiro_crew.messaging.link import ChannelLink
from kiro_crew.mrkdwn_title import is_slack_linked_slot
from kiro_crew.session_map import SessionMap

RULE = agent._SLACK_LINKED_LOCAL_CONTENT_RULE
RULE_WORDS = "Never put local machine content in a reply"
THREAD_TS = "1786300000.000100"


def _flat(text: str) -> str:
    return " ".join(text.split())


@pytest.fixture(autouse=True)
def _enabled(monkeypatch):
    monkeypatch.setattr(sc, "session_control_enabled", lambda: True)


@pytest.fixture
def open_ledger_gate(monkeypatch):
    async def _recognized(*a, **k):
        return None

    monkeypatch.setattr(ledger_routes, "_recognize_session", _recognized)
    monkeypatch.setattr(ledger_routes, "_is_restricted_session", lambda *a: False)


def _state(tmp_path, monkeypatch):
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    monkeypatch.setattr("kiro_crew.session_map.config_dir", lambda: tmp_path)
    state = _make_state(tmp_path)
    state.push_slots_update = MagicMock()
    store = SessionMap()
    for name in (
        "set_slack_link",
        "get_slack_link",
        "clear_slack_link",
        "set_mirror_link",
        "get_mirror_link",
        "clear_mirror_link",
        "batched_save",
    ):
        setattr(state.sessions, name, getattr(store, name))
    state.sessions.get_origin_link = MagicMock(return_value=None)
    return state


def _gate(state, sk: str):
    app = web.Application()
    app["state"] = state
    request = make_mocked_request("GET", "/api/work-ledger", app=app, headers={"X-Session-Key": sk})
    request["internal_auth"] = True
    return asyncio.run(ledger_routes._caller_key(request, "work_ledger_read"))


def _linked(state, name: str, channel: str):
    """A dashboard tab linked to a Slack thread, as the Connect row writes it."""
    slot = state.get_or_create_slot(name)
    state.sessions.set_slack_link(slot_history_key(slot), THREAD_TS, channel)
    return slot


# ── the ledger gate ──


@pytest.mark.parametrize(
    "channel",
    ["C0PEOPLE", "G0GROUPDM", "D0OWNERIM", "D0SOMEONEELSE"],
    ids=["channel-thread", "group-dm", "dm", "someone-elses-dm"],
)
def test_a_slack_linked_dashboard_session_keeps_the_ledger_whatever_the_conversation(
    tmp_path, monkeypatch, open_ledger_gate, channel
):
    state = _state(tmp_path, monkeypatch)
    caller = _linked(state, "chat-conductor", channel)
    sk = slot_history_key(caller)

    key, refusal = _gate(state, sk)
    assert refusal is None
    assert key == caller.key
    why, _slot, admission, via_code_channel = work_ledger_caller.caller_admission_with_route(
        state, sk
    )
    assert why == ""
    assert admission is not None
    assert via_code_channel is False
    # The re-check after a read the routes await across agrees.
    assert work_ledger_caller.contained_channel_caller(state, sk) == ""


def test_a_slack_born_session_keeps_the_ledger(tmp_path, monkeypatch, open_ledger_gate):
    state = _state(tmp_path, monkeypatch)
    link = f"slack:{THREAD_TS}"
    caller = state.get_or_create_slot("slack_born", linked_session_key=link, channel_origin=True)

    _key, refusal = _gate(state, slot_history_key(caller))
    assert refusal is None


def test_a_slack_linked_session_is_still_refused_session_control(tmp_path, monkeypatch):
    """Only the ledger changed: a Slack-linked caller still may not create or drive sessions."""
    state = _state(tmp_path, monkeypatch)
    caller = _linked(state, "chat-conductor", "C0PEOPLE")
    state.get_or_create_slot("chat-peer")

    assert sc.owner_dm_refusal(state, caller) != ""
    with pytest.raises(sc.SessionControlError) as exc:
        asyncio.run(sc.create_session(state, caller_session_key=slot_history_key(caller)))
    assert exc.value.code == "mirrored_caller"
    with pytest.raises(sc.SessionControlError) as exc:
        sc.authorize_target(
            state,
            caller_session_key=slot_history_key(caller),
            target="chat-peer",
            operation="send",
        )
    assert exc.value.code == "mirrored_caller"


def test_a_session_that_also_mirrors_to_another_channel_stays_refused(
    tmp_path, monkeypatch, open_ledger_gate
):
    state = _state(tmp_path, monkeypatch)
    caller = state.get_or_create_slot("chat-conductor")
    sk = slot_history_key(caller)
    state.sessions.set_mirror_link(sk, ChannelLink("discord", channel_id="dm-1"))
    state.sessions.set_slack_link(sk, THREAD_TS, "C0PEOPLE")

    _key, refusal = _gate(state, sk)
    assert refusal is not None and refusal.status == 403
    assert work_ledger_caller.contained_channel_caller(state, sk) != ""


def test_a_discord_channel_session_stays_refused(tmp_path, monkeypatch, open_ledger_gate):
    state = _state(tmp_path, monkeypatch)
    caller = state.get_or_create_slot(
        "discord_room", linked_session_key="discord:kirocrew:group:42:gen1", channel_origin=True
    )

    _key, refusal = _gate(state, slot_history_key(caller))
    assert refusal is not None and refusal.status == 403


def test_an_unattended_tab_linked_to_slack_stays_refused(tmp_path, monkeypatch, open_ledger_gate):
    state = _state(tmp_path, monkeypatch)
    cron = state.get_or_create_slot("cron-job-1", linked_session_key="cron:job-1")
    state.sessions.set_slack_link(slot_history_key(cron), THREAD_TS, "C0PEOPLE")

    verdict = sc.judge_owner_dm(state, cron)
    assert verdict.slack_only is False


def test_a_retarget_to_another_channel_after_admission_is_judged_at_the_next_call(
    tmp_path, monkeypatch, open_ledger_gate
):
    state = _state(tmp_path, monkeypatch)
    caller = _linked(state, "chat-conductor", "C0PEOPLE")
    sk = slot_history_key(caller)
    assert work_ledger_caller.contained_channel_caller(state, sk) == ""

    state.sessions.set_mirror_link(sk, ChannelLink("telegram", channel_id="55"))
    assert work_ledger_caller.contained_channel_caller(state, sk) != ""
    state.sessions.clear_mirror_link(sk)
    assert work_ledger_caller.contained_channel_caller(state, sk) == ""


# ── the prompt rule ──


def _guidance(monkeypatch, **kwargs) -> str:
    monkeypatch.setattr(
        ctx.live,
        "snapshot",
        lambda: SimpleNamespace(
            dashboard=SimpleNamespace(feature_previews={}, dynamic_dashboard_cards=False)
        ),
    )
    return _flat(
        "".join(
            turn.interactive_guidance(
                session_key="dashboard:chat-1", agent=None, minimal_context=False, **kwargs
            )
        )
    )


def test_the_rule_names_what_stays_out_of_a_reply():
    flat = _flat(RULE)
    assert RULE_WORDS in flat
    for item in (
        "work-ledger items",
        "file paths",
        "file contents",
        "worker transcripts",
        "tokens",
    ):
        assert item in flat
    assert "Summarise status" in flat


@pytest.mark.parametrize("interactive", [True, False])
def test_a_slack_linked_turn_carries_the_rule_and_others_do_not(monkeypatch, interactive):
    assert RULE_WORDS in _guidance(monkeypatch, interactive=interactive, slack_linked=True)
    assert RULE_WORDS not in _guidance(monkeypatch, interactive=interactive)


def test_the_assembled_turn_message_carries_the_rule(tmp_path, opened, monkeypatch):
    from kiro_crew.context import ContextBuilder
    from kiro_crew.memory import MemoryStore
    from kiro_crew.skills import SkillsLoader

    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    builder = ContextBuilder(
        memory=MemoryStore(workspace=tmp_path / "ws"),
        skills=opened(SkillsLoader(skills_path=tmp_path / "skills", install_builtins=False)),
    )

    def _build(**kwargs) -> str:
        message, _hook = builder.build_message(
            "check the board", False, "dashboard:chat-1", **kwargs
        )
        return _flat(message)

    assert RULE_WORDS in _build(slack_linked=True)
    assert RULE_WORDS not in _build()


@pytest.mark.parametrize(
    ("setup", "expected"),
    [
        ("plain", False),
        ("slack_flag", True),
        ("slack_key", True),
        ("discord_key", False),
    ],
)
def test_which_slots_count_as_slack_linked(setup, expected):
    slot = SimpleNamespace(key="chat-1", linked_session_key="", _slack_linked=False)
    if setup == "slack_flag":
        slot._slack_linked = True
    elif setup == "slack_key":
        slot.linked_session_key = f"slack:{THREAD_TS}"
    elif setup == "discord_key":
        slot.linked_session_key = "discord:kirocrew:direct:42:gen1"
    assert is_slack_linked_slot(slot) is expected


@pytest.mark.asyncio
@pytest.mark.parametrize("linked", [True, False])
async def test_a_slot_turn_asks_the_slack_link(tmp_path, monkeypatch, linked):
    """The dashboard turn reads the slot's Slack link, so the rule follows the session."""
    from chat_test_helpers import drain_background_tasks, pin_kiro_cli_harness

    from kiro_crew.context import ContextBuilder
    from kiro_crew.dashboard import chat_runner as cr
    from kiro_crew.memory import MemoryStore
    from kiro_crew.providers.base import EVENT_COMPLETE, EVENT_TEXT_CHUNK, LLMEvent
    from kiro_crew.skills import SkillsLoader

    pin_kiro_cli_harness()
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    state = _make_state(tmp_path)
    state.broadcast_ws = MagicMock()
    state.push_slots_update = MagicMock()
    state.consolidator = None
    state._hook_store = None
    state._yolo = False
    builder = ContextBuilder(
        memory=MemoryStore(workspace=tmp_path / "workspace"),
        skills=SkillsLoader(skills_path=tmp_path / "skills", install_builtins=False),
    )
    builder.build_message = MagicMock(return_value=("hi", None))
    builder.ensure_store = AsyncMock(return_value=object())
    state.context_builder = builder
    slot = state.get_or_create_slot("s1")
    slot._slack_linked = linked

    async def _stream(_msg):
        yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="Done.")
        yield LLMEvent(kind=EVENT_COMPLETE)

    client = MagicMock()
    client.context_usage_pct = MagicMock(return_value=10.0)
    client.stream = client.stream_command = _stream
    client.shutdown = AsyncMock()
    monkeypatch.setattr(cr, "title_then_refresh", AsyncMock())
    monkeypatch.setattr(cr, "generate_session_summary", AsyncMock())
    state.sessions.get_or_create = AsyncMock(return_value=(client, True, False))
    state.sessions.consume_replay_suppression = MagicMock(return_value=False)
    state.sessions.consume_needs_reinjection = MagicMock(return_value=False)
    state.sessions.record_failure = AsyncMock()

    await asyncio.wait_for(cr._run_chat(state, slot, "hi"), 30)
    await asyncio.wait_for(drain_background_tasks(state), 30)

    assert builder.build_message.call_args.kwargs.get("slack_linked", False) is linked
