"""A Bot with a work ledger reviews how it worked in its Daily Goal Reminder.

The review reads the ledger and the Bot's own chat history, which reaches past its
context window, and saves one lesson per real mistake with learn_add, or lists the
lessons in its message when its chat has no learn_add. Only a ledger Bot gets it.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest
from guide_route_helpers import FakeState
from member_goals_helpers import (  # noqa: F401 -- the autouse fixtures register by import
    ORDINARY,
    _owner_ok,
    _quiet_sel,
    _seed,
    _slug,
    _thread,
)

from kiro_crew import member_goals
from kiro_crew.dashboard import goal_reminder, mate_welcome


def _flat(text: str) -> str:
    return " ".join(text.split())


def _record() -> dict[str, Any]:
    rec = member_goals.empty_record()
    rec["goals"] = [{"id": "g1", "text": "Ship it"}]
    rec["schedules"] = {"heartbeat": True}
    return rec


def test_the_daily_reminder_carries_the_review_only_with_a_ledger() -> None:
    with_ledger = goal_reminder.reminder_prompt(_record(), "daily", retro=True, open_items=3)
    assert "Open items on your work ledger right now: 3." in with_ledger
    review = goal_reminder.daily_retro(True)
    assert review in with_ledger
    # The review comes before the reminder sends the Bot on to its next task.
    assert with_ledger.index(review) < with_ledger.index("next task")
    retro = _flat(review)
    for words in (
        "search_chat_history",
        "learn_add",
        "told the user that was wrong",
        "Write no text while you review",
        "your one message in this thread",
    ):
        assert words in retro, words
    without = goal_reminder.reminder_prompt(_record(), "daily")
    assert "Then review how you worked" not in without
    assert "Open items on your work ledger" not in without
    # An unreadable ledger states no count, and the review still runs.
    unread = goal_reminder.reminder_prompt(_record(), "daily", retro=True, open_items=None)
    assert review in unread
    assert "Open items on your work ledger" not in unread
    assert "right now: 0." in goal_reminder.reminder_prompt(
        _record(), "daily", retro=True, open_items=0
    )


def test_without_learn_add_the_review_lists_its_lessons_in_the_message() -> None:
    listed = goal_reminder.reminder_prompt(_record(), "daily", retro=True, learn=False)
    assert goal_reminder.daily_retro(False) in listed
    assert "learn_add" not in listed
    assert goal_reminder.RETRO_LIST in listed
    assert goal_reminder.RETRO_LEARN not in listed
    saved = goal_reminder.reminder_prompt(_record(), "daily", retro=True, learn=True)
    assert goal_reminder.RETRO_LEARN in saved
    assert goal_reminder.RETRO_LIST not in saved


def test_member_has_learn_tool_reads_the_chats_own_spec(monkeypatch) -> None:
    from kiro_crew import member_mate_tools
    from kiro_crew.config import loader

    spec: dict[str, Any] = {
        "mcpServers": {"kirocrew-core": {"command": "x"}},
        "tools": ["@kirocrew-core/learn_add"],
    }
    cfg = SimpleNamespace(agents={"Atlas": SimpleNamespace(kiro_agent="", workspace="")})
    monkeypatch.setattr(loader.KiroCrewConfig, "load", staticmethod(lambda: cfg))
    monkeypatch.setattr(member_mate_tools, "_chat_spec", lambda _b: spec)
    assert member_mate_tools.member_has_learn_tool("Atlas") is True
    spec["excludedTools"] = ["@kirocrew-core/learn_add"]
    assert member_mate_tools.member_has_learn_tool("Atlas") is False
    del spec["excludedTools"]
    spec["tools"] = ["@kirocrew-core/search_chat_history"]
    assert member_mate_tools.member_has_learn_tool("Atlas") is False
    assert member_mate_tools.member_has_learn_tool("Nobody") is False

    def unreadable(_b: Any) -> dict:
        raise OSError("gone")

    monkeypatch.setattr(member_mate_tools, "_chat_spec", unreadable)
    assert member_mate_tools.member_has_learn_tool("Atlas") is False


@pytest.mark.parametrize(
    "where, entry, withheld",
    [
        ("disabledTools", "learn_*", True),
        ("disabledTools", "learn_add", True),
        ("disabledTools", "memory_*", False),
        ("excludedTools", "@kirocrew-core/learn_*", True),
        ("excludedTools", "@kirocrew-core/learn_add", True),
        ("excludedTools", "@kirocrew-core/memory_*", False),
        ("excludedTools", "@kirocrew-core", True),
    ],
)
def test_a_withholding_list_entry_is_a_glob(where: str, entry: str, withheld: bool) -> None:
    from kiro_crew import member_mate_tools

    server: dict[str, Any] = {"command": "x"}
    spec: dict[str, Any] = {"mcpServers": {"kirocrew-core": server}, "tools": ["@kirocrew-core"]}
    if where == "disabledTools":
        server["disabledTools"] = [entry]
    else:
        spec["excludedTools"] = [entry]
    selected = member_mate_tools.spec_selects_tool(spec, "kirocrew-core", "learn_add")
    assert selected is not withheld


def test_the_weekly_report_does_not_carry_the_daily_review() -> None:
    weekly = goal_reminder.reminder_prompt(_record(), "weekly", retro=True, open_items=3)
    assert "Then review how you worked" not in weekly


def test_open_item_count_counts_the_open_items_only(monkeypatch) -> None:
    from kiro_crew import work_ledger

    items = [SimpleNamespace(is_terminal=flag) for flag in (False, True, False)]
    monkeypatch.setattr(work_ledger, "list_work_items", lambda _key: items)
    assert goal_reminder.open_item_count("member-dm:x") == 2

    def unreadable(_key: str) -> list:
        raise OSError("gone")

    monkeypatch.setattr(work_ledger, "list_work_items", unreadable)
    assert goal_reminder.open_item_count("member-dm:x") is None


@pytest.mark.parametrize("learn", [True, False])
@pytest.mark.parametrize("page_tools", [True, False])
@pytest.mark.parametrize("ledger", [True, False])
def test_a_daily_reminder_fire_carries_the_review_only_for_a_ledger_bot(
    _floor_monkeypatch, ledger: bool, page_tools: bool, learn: bool
) -> None:
    from kiro_crew import member_mate_tools, session_ledger, work_ledger

    _seed()
    slug = _slug(ORDINARY)
    state = FakeState()
    slot = _thread(state, ORDINARY)
    slot.task = None
    slot._turn_user_sent = False
    member_goals.set_goal(slug, ORDINARY, "Keep docs current", by="user")
    member_goals.set_schedules(slug, ORDINARY, {"daily": True})
    items = [SimpleNamespace(is_terminal=False), SimpleNamespace(is_terminal=True)]
    _floor_monkeypatch.setattr(
        work_ledger,
        "list_work_items",
        lambda key: items if key == session_ledger.ledger_key(slot.key) else [],
    )
    _floor_monkeypatch.setattr(goal_reminder, "_page_tools_on", lambda: page_tools)
    _floor_monkeypatch.setattr(member_mate_tools, "member_has_ledger_tools", lambda _m: ledger)
    _floor_monkeypatch.setattr(member_mate_tools, "member_has_learn_tool", lambda _m: learn)
    sent: list[str] = []
    _floor_monkeypatch.setattr(
        mate_welcome, "dispatch_hidden_turn", lambda _s, _slot, prompt, **_k: sent.append(prompt)
    )

    class Job:
        managed_by = goal_reminder.managed_key(slug, "daily")

    assert asyncio.run(goal_reminder.fire(state, Job())) == "started"
    assert len(sent) == 1
    if ledger:
        assert "Open items on your work ledger right now: 1." in sent[0]
        review = goal_reminder.daily_retro(learn)
        assert review in sent[0]
        assert sent[0].index(review) < sent[0].index("next task")
        assert ("learn_add" in sent[0]) is learn
    else:
        assert "Then review how you worked" not in sent[0]
