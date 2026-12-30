"""A project change that did not land is told to the chat and to its agent.

``set_project`` answers "requested" and is applied after the tool has returned, so a
refusal there (a background job runs, a bad path, a failed save) reached only the stored
output of the tool row. The agent told the person that the chat had moved and ran the next
request in the old folder. The chat now shows a notice, and the next turn's prompt starts
with fixed host words for it, which repeat no path. These run the real applier on a real slot.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from chat_slot_switch_atomicity_helpers import _mock_state

from kiro_crew.agent_sdk import background_tasks as bt
from kiro_crew.dashboard import refused_request
from kiro_crew.dashboard import session_directive_apply as sda
from kiro_crew.dashboard import state as dashboard_state
from kiro_crew.dashboard.chat_turn.queue_drain import read_tab_notices
from kiro_crew.dashboard.state import _ChatSlot
from kiro_crew.dashboard.transcript_binding import arm_project_reset
from kiro_crew.members import forget_crewmate_worker_session, note_crewmate_worker_session
from kiro_crew.providers.acp import AcpProvider

_KEY = "dashboard:test"
_SID = "sid-a"


@pytest.fixture
def notices(monkeypatch) -> list[str]:
    shown: list[str] = []

    def _show(_state: Any, _slot: Any, role: str, text: str, *_a: Any, **_k: Any) -> None:
        assert role == "notice"
        shown.append(text)

    monkeypatch.setattr(dashboard_state, "append_and_surface", _show)
    return shown


def _chat(project: str, key: str = "test") -> tuple[_ChatSlot, MagicMock]:
    slot = _ChatSlot(key)
    slot.project = project
    provider = MagicMock(spec=AcpProvider)
    provider.session_id = _SID
    state = _mock_state(slot, provider=provider)
    state.sessions.aprepare_cwd_clear = AsyncMock()
    state.sessions.aflush = AsyncMock()
    return slot, state


async def _ask(state: Any, slot: _ChatSlot, args: dict[str, Any], kind: str = "set_project") -> str:
    return await sda.apply_session_directive(
        state, slot, f"dashboard:{slot.key}", kind, args, producer_is_user_facing=True
    )


def _run_a_job() -> None:
    bt.STORE.upsert(_SID, bt.BACKEND_KAS, "job-1", status=bt.STATUS_RUNNING)
    bt.STORE.bind(_SID, _KEY, None)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("case", "why", "told"),
    [
        ("job", "1 background job(s) run in this chat", "needs full paths"),
        ("job-clear", "1 background job(s) run in this chat", "needs full paths"),
        ("no-folder", "not a directory", "cannot be used as a project"),
        ("sensitive", "access denied", "cannot be used as a project"),
        ("unsaved-clear", "a restart may reopen the old", "The project was cleared, but"),
        ("unprepared-clear", "nothing changed", "could not be saved, so nothing"),
        ("broken", "boom", "An error stopped it"),
    ],
)
async def test_every_refusal_is_shown_and_starts_the_next_turn(
    tmp_path, notices, monkeypatch, case, why, told
):
    shop, blog = tmp_path / "shop", tmp_path / "blog"
    shop.mkdir()
    blog.mkdir()
    slot, state = _chat(str(shop))
    args: dict[str, Any] = {"project": str(blog)}
    if case.startswith("job"):
        _run_a_job()
    if case.endswith("clear"):
        args = {"clear": True}
    if case == "no-folder":
        args = {"project": str(tmp_path / "gone")}
    elif case == "sensitive":
        monkeypatch.setattr("kiro_crew.security.sensitive_path_refusal", lambda _path: "secret")
    elif case == "unsaved-clear":
        state.sessions.aflush.side_effect = OSError("disk full")
    elif case == "unprepared-clear":
        state.sessions.aprepare_cwd_clear.side_effect = OSError("disk full")
    elif case == "broken":
        monkeypatch.setattr(sda, "_set_project", AsyncMock(side_effect=RuntimeError("boom")))

    await _ask(state, slot, args)

    assert slot.project == ("" if case == "unsaved-clear" else str(shop))
    (notice,) = notices
    assert notice.startswith(sda.PROJECT_FAILURE_NOTICE_PREFIX) and why in notice
    assert "Error: " not in notice
    (line,) = slot._pending_subagent_failures
    assert told in line and "\n" not in line
    assert "set_project request in an earlier turn did not go through" in line
    assert str(tmp_path) not in line and "boom" not in line, "the agent's line repeats a value"
    assert not slot._pending_context


@pytest.mark.asyncio
async def test_a_change_that_lands_tells_nothing_more(tmp_path, notices):
    slot, state = _chat("")
    await _ask(state, slot, {"project": str(tmp_path)})
    assert slot.project == str(tmp_path)
    assert notices == []
    assert not slot._pending_subagent_failures


@pytest.mark.asyncio
@pytest.mark.parametrize("by", ["agent", "person"])
async def test_a_change_that_lands_later_takes_the_earlier_refusal_back(tmp_path, notices, by):
    slot, state = _chat("")
    slot._pending_subagent_failures.append("[other]")
    for _ in range(2):
        await _ask(state, slot, {"project": str(tmp_path / "gone")})
    assert len(slot._pending_subagent_failures) == 2, "one line for one kind"
    if by == "agent":
        await _ask(state, slot, {"project": str(tmp_path)})
    else:
        arm_project_reset(state, slot, _KEY)
    assert slot._pending_subagent_failures == ["[other]"]


@pytest.mark.asyncio
async def test_a_refused_loop_in_a_plain_chat_reaches_its_agent_too(notices, monkeypatch):
    slot, state = _chat("")
    refused = AsyncMock(side_effect=sda._DirectiveDenied("this chat cannot host a loop"))
    monkeypatch.setattr(sda, "_monitor_start", refused)
    await _ask(state, slot, {"message": "watch it", "idle_secs": 600}, "monitor_start")
    assert len(notices) == 1
    (line,) = slot._pending_subagent_failures
    assert "monitor_start request in an earlier turn did not go through" in line
    assert "cannot host a loop" not in line


@pytest.mark.asyncio
@pytest.mark.parametrize("where", ["plain", "bot", "bots-worker", "linked-slack", "scheduled-job"])
async def test_no_agent_is_told_that_the_person_knows(tmp_path, notices, where):
    """A Bot's chat hides the notice row, a Slack thread gets none, and nobody reads the rest."""
    key = {"bot": "member-builder", "bots-worker": "chat-worker-1"}.get(where, "test")
    slot, state = _chat("", key=key)
    slot._slack_linked = where == "linked-slack"
    session_key = "cron:j1" if where == "scheduled-job" else f"dashboard:{key}"
    if where == "bots-worker":
        note_crewmate_worker_session(slot.key, "mem-builder")
    try:
        await sda.apply_session_directive(
            state,
            slot,
            session_key,
            "set_project",
            {"project": str(tmp_path / "gone")},
            producer_is_user_facing=where != "scheduled-job",
        )
    finally:
        forget_crewmate_worker_session(slot.key)
    waiting = [item["content"] for item in slot._queue]
    in_prompt = list(slot._pending_subagent_failures)
    assert (len(waiting), len(in_prompt)) == ((1, 0) if where.startswith("bot") else (0, 1))
    (line,) = waiting + in_prompt
    assert len(notices) == 1 and str(tmp_path) not in line
    why = "No person started" if where == "scheduled-job" else "cannot be used as a project"
    assert why in line and "notice" not in line.removeprefix("[Automation notice] ")
    assert "The person may not have seen this, so say it" in line


@pytest.mark.asyncio
async def test_each_refused_loop_stays_told_when_a_later_one_lands(notices, monkeypatch):
    slot, state = _chat("")
    refused = AsyncMock(side_effect=sda._DirectiveDenied("this chat cannot host a loop"))
    monkeypatch.setattr(sda, "_monitor_start", refused)
    for _ in range(2):
        await _ask(state, slot, {"message": "watch it", "idle_secs": 600}, "monitor_start")
    monkeypatch.setattr(sda, "_monitor_start", AsyncMock(return_value="Loop started."))
    await _ask(state, slot, {"message": "watch it", "idle_secs": 600}, "monitor_start")
    assert len(slot._pending_subagent_failures) == 2, "a loop that landed arms neither other one"


@pytest.mark.asyncio
async def test_a_channel_turn_reads_its_notices_once_when_one_is_taken_back(
    tmp_path, notices, monkeypatch
):
    slot, state = _chat("")
    slot._pending_subagent_failures.append("[other]")
    await _ask(state, slot, {"project": str(tmp_path / "gone")})
    slot._pending_subagent_failures.append("[later]")
    monkeypatch.setitem(read_tab_notices.__globals__, "_displaying_slot", lambda *_: slot)
    _told, settle = read_tab_notices(state, "slack:1") or ([], None)
    assert settle is not None
    refused_request.forget(slot, "set_project")
    settle(True)
    assert slot._pending_subagent_failures == []


@pytest.mark.asyncio
async def test_a_channel_turn_settles_only_the_lines_it_read(notices, monkeypatch):
    slot, state = _chat("")
    refused = AsyncMock(side_effect=sda._DirectiveDenied("this chat cannot host a loop"))
    monkeypatch.setattr(sda, "_monitor_start", refused)
    for _ in range(2):
        await _ask(state, slot, {"message": "watch it", "idle_secs": 600}, "monitor_start")
    monkeypatch.setitem(read_tab_notices.__globals__, "_displaying_slot", lambda *_: slot)
    _told, settle = read_tab_notices(state, "slack:1") or ([], None)
    assert settle is not None
    slot._pending_subagent_failures.clear()  # a turn in the tab read them first
    await _ask(state, slot, {"message": "watch it", "idle_secs": 600}, "monitor_start")
    settle(True)
    assert len(slot._pending_subagent_failures) == 1, "the third refusal is still unread"
