"""A chat's schedules obey the ``capabilities.cron`` gate ``cron_add`` and a cron fire obey.

Refused when set, and again at each fire, by an operator's policy or by the profile of the
chat's surface. The ceiling and the profiles are real (``_install`` and the profiles folder
``_isolate`` makes); the chat is a recorder, as in ``test_schedules_on_by_default.py``.
"""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from governance_chokepoints_helpers import _isolate  # noqa: F401
from governance_chokepoints_helpers import _install

from kiro_crew.channel_host import inbox_worker, wake_receiver
from kiro_crew.platform import governance_profiles as gp
from kiro_crew.scheduling import chat_wakes, default_store
from kiro_crew.scheduling.chat_wakes import Conversation
from kiro_crew.testing.wait import default_timeout

CHAT = Conversation("tab-1", "dashboard_tab-1", "2026-12-26T00:00:00")
ENTRY = default_store.DEFAULT_ENTRY
_OPEN: dict[str, Any] = {"version": 1, "boot": {"fail_closed": True}}
_CRON_OFF: dict[str, Any] = {**_OPEN, "capabilities": {"cron": {"enabled": False}}}


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr("kiro_crew.dashboard.token_secret.get_persisted_secret", lambda: b"k" * 32)
    monkeypatch.setattr("kiro_crew.config.paths.data_home", lambda: tmp_path)
    monkeypatch.delenv(default_store.OFF_ENV, raising=False)
    return tmp_path


@pytest.fixture
def taken(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    seen: list[str] = []

    async def receive(orch: Any, name: str, key: str, audited: Any, message: Any, **kw: Any):
        seen.append(message.delivery_id)
        return None

    monkeypatch.setattr(inbox_worker, "_receive", receive)
    return seen


def _profile(surface: str) -> None:
    body = {
        "name": f"no-cron-{surface}",
        "bind": {"type": "surface", "id": surface},
        "capabilities": {"cron": {"enabled": False}},
    }
    (gp._PROFILES_DIR / f"{surface}.json").write_text(json.dumps(body))
    gp.reset_store()


async def _started() -> Any:
    orch = SimpleNamespace(
        dashboard_state=SimpleNamespace(get_slot=lambda _key: None, notify=lambda *a, **k: None)
    )
    await wake_receiver.start_chat_wakes(orch, dict(ENTRY), lazy=True)
    return orch._wakes


@pytest.mark.asyncio
async def test_a_policy_that_forbids_cron_refuses_a_schedule(home: Path, taken: list[str]) -> None:
    _install(_CRON_OFF)
    wakes = await _started()
    try:
        with pytest.raises(ValueError, match="governance policy"):
            await wakes.schedule(CHAT, "check", {"at_ts": time.time() + 600}, follows=True)
        # Refused before anything is made.
        assert wakes.cron is None and not (home / "channel-host").exists()
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_the_chat_profile_that_forbids_cron_refuses_a_schedule(
    home: Path, taken: list[str]
) -> None:
    _install(_OPEN)
    _profile("dashboard")
    wakes = await _started()
    try:
        with pytest.raises(ValueError, match="governance policy"):
            await wakes.schedule(CHAT, "check", {"at_ts": time.time() + 600}, follows=True)
        assert wakes.cron is None
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_the_cron_profile_refuses_the_fire_as_it_refuses_a_cron_job(
    home: Path, taken: list[str]
) -> None:
    """A profile on the cron surface lets the chat set it, and stops each fire, as for a job
    of ``cron_add``."""
    _install(_OPEN)
    _profile("cron")
    wakes = await _started()
    try:
        made = await wakes.schedule(CHAT, "check", {"at_ts": time.time() + 600}, follows=True)
        job = wakes.cron.get_job(made["id"])
        await asyncio.wait_for(wakes._fire(job), default_timeout())
        assert taken == [] and job.fire_time_denied is True
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_a_policy_that_changes_while_a_schedule_waits_holds_it_then_lets_it_go(
    home: Path, taken: list[str]
) -> None:
    _install(_OPEN)
    wakes = await _started()
    try:
        made = await wakes.schedule(
            CHAT, "check", {"cron_expr": "0 9 * * *", "timezone": "UTC"}, follows=True
        )
        job = wakes.cron.get_job(made["id"])
        _install(_CRON_OFF)
        await asyncio.wait_for(wakes._fire(job), default_timeout())
        assert taken == []
        assert job.fire_time_denied is True and "governance" in (job.last_error or "")
        # Kept: the next fire after the policy opens again wakes the chat.
        assert [row["id"] for row in await wakes.list(CHAT)] == [made["id"]]
        _install(_OPEN)
        job.fire_time_denied = False  # the engine resets it at the start of each run
        await asyncio.wait_for(wakes._fire(job), default_timeout())
        assert len(taken) == 1
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_a_chat_born_in_a_slack_thread_is_judged_on_its_slack_session(
    home: Path, taken: list[str]
) -> None:
    """The profile of the session the chat's turns run on decides, at set and at fire."""
    _install(_OPEN)
    wakes = await _started()
    state = wakes._orch.dashboard_state
    state.sessions = SimpleNamespace(
        channel_key_for_stem=lambda stem: "slack:1700000000.000100" if stem == CHAT.history else ""
    )
    try:
        assert await chat_wakes.session_key_of(state, CHAT) == "slack:1700000000.000100"
        made = await wakes.schedule(CHAT, "check", {"at_ts": time.time() + 600}, follows=True)
        job = wakes.cron.get_job(made["id"])
        _profile("slack")
        await asyncio.wait_for(wakes._fire(job), default_timeout())
        assert taken == [] and job.fire_time_denied is True
        with pytest.raises(ValueError, match="governance policy"):
            await wakes.schedule(CHAT, "again", {"at_ts": time.time() + 600}, follows=True)
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_a_permitted_schedule_is_audited(
    home: Path, taken: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    decisions: list[dict[str, Any]] = []
    recorder = SimpleNamespace(log_governance_decision=lambda **kw: decisions.append(kw))
    monkeypatch.setattr("kiro_crew.sel.sel", lambda: recorder)
    _install(_OPEN)
    wakes = await _started()
    try:
        made = await wakes.schedule(CHAT, "check", {"at_ts": time.time() + 600}, follows=True)
        await asyncio.wait_for(wakes._fire(wakes.cron.get_job(made["id"])), default_timeout())
    finally:
        await wakes.stop()
    allowed = [
        (d["session_key"], d["tool_name"])
        for d in decisions
        if d.get("scope") == "capabilities.cron" and d.get("outcome") == "allowed"
    ]
    assert ("dashboard:tab-1", "schedule") in allowed
    assert ("dashboard:tab-1", "schedule_fire") in allowed


def _closed_state(rows: dict[str, tuple[dict[str, Any], bool]]) -> Any:
    return SimpleNamespace(
        get_slot=lambda _key: None,
        sessions=SimpleNamespace(channel_key_for_stem=lambda _stem: ""),
        conversation_log=SimpleNamespace(get_metadata_status=lambda key: rows.get(key, ({}, True))),
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("saved_as", ["slack_1700000000.000200", "1700000000.000200"])
async def test_a_closed_slack_chat_with_no_session_map_entry_uses_its_transcripts_link(
    home: Path, taken: list[str], saved_as: str
) -> None:
    """The link the transcript keeps decides when the session map has forgotten it, under
    either name a Slack thread is saved as, and only for the transcript the chat began."""
    born = "2026-12-26T00:00:00"
    slack = Conversation("tab-2", "slack_1700000000.000200", born)
    link = "slack:1700000000.000200"
    ours = {saved_as: ({"linked_session_key": link, "created_at": born}, True)}
    assert await chat_wakes.session_key_of(_closed_state(ours), slack) == link
    other = {saved_as: ({"linked_session_key": link, "created_at": "2026-12-27T00:00:00"}, True)}
    assert await chat_wakes.session_key_of(_closed_state(other), slack) == "dashboard:tab-2"
    # A link that names another transcript is not taken.
    mine = {CHAT.history: ({"linked_session_key": link, "created_at": CHAT.born}, True)}
    assert await chat_wakes.session_key_of(_closed_state(mine), CHAT) == "dashboard:tab-1"


@pytest.mark.asyncio
async def test_a_fire_waits_while_the_chats_transcript_cannot_be_read(
    home: Path, taken: list[str]
) -> None:
    _install(_OPEN)
    wakes = await _started()
    try:
        made = await wakes.schedule(CHAT, "check", {"at_ts": time.time() + 600}, follows=True)
        job = wakes.cron.get_job(made["id"])
        wakes._orch.dashboard_state = _closed_state({CHAT.history: ({}, False)})
        await asyncio.wait_for(wakes._fire(job), default_timeout())
        assert taken == [] and job.run_never_started is True and not job.fire_time_denied
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_an_open_tab_is_judged_on_the_session_its_turns_run_on(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The open tab's own session decides, and only the tab of this conversation counts:
    a tab of the same name that now shows another one is passed over."""
    tab = SimpleNamespace(key=CHAT.tab)
    shown = {"now": CHAT}
    monkeypatch.setattr(chat_wakes, "conversation_of", lambda slot: shown["now"])
    # Through the facade, which writes every owner that holds the name.
    monkeypatch.setattr(
        "kiro_crew.dashboard.chat_utils.effective_session_key",
        lambda slot: "slack:1700000000.000300",
    )
    state = _closed_state({})
    state.get_slot = lambda key: tab if key == CHAT.tab else None
    assert chat_wakes.chat_session_key(state, CHAT) == "slack:1700000000.000300"
    shown["now"] = Conversation(CHAT.tab, CHAT.history, "2026-12-27T00:00:00")
    assert chat_wakes.chat_session_key(state, CHAT) == ""
    assert await chat_wakes.session_key_of(state, CHAT) == "dashboard:tab-1"


@pytest.mark.asyncio
async def test_a_schedule_sets_nothing_while_the_chats_transcript_cannot_be_read(
    home: Path, taken: list[str]
) -> None:
    _install(_OPEN)
    wakes = await _started()
    wakes._orch.dashboard_state = _closed_state({CHAT.history: ({}, False)})
    try:
        with pytest.raises(ValueError, match="cannot be read now. Nothing was set"):
            await wakes.schedule(CHAT, "check", {"at_ts": time.time() + 600}, follows=True)
        assert wakes.cron is None
    finally:
        await wakes.stop()


@pytest.mark.asyncio
async def test_a_refusal_and_a_permit_are_audited_under_one_tool_name(
    home: Path, taken: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    decisions: list[dict[str, Any]] = []
    recorder = SimpleNamespace(log_governance_decision=lambda **kw: decisions.append(kw))
    monkeypatch.setattr("kiro_crew.sel.sel", lambda: recorder)
    _install(_CRON_OFF)
    assert chat_wakes.governance_refusal("dashboard:tab-1")
    _install(_OPEN)
    assert chat_wakes.governance_refusal("dashboard:tab-1") is None
    named = {(d.get("outcome"), d.get("tool_name")) for d in decisions}
    assert ("denied", "schedule") in named and ("allowed", "schedule") in named
    assert not any(d.get("tool_name") == "cron_add" for d in decisions)
