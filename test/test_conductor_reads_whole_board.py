"""A busy conductor still acts on a stale item or a report it never answered.

A wake names only the item it is about, so the turns the conductor does get (a
heartbeat, a patrol wake, a worker's report) tell it to read the whole open board
and act on those rows in that turn, with its own chat history as evidence.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from kiro_crew import crewmate_prompts, member_goals
from kiro_crew.agent_parts import spec_prompts
from kiro_crew.dashboard import goal_reminder, mate_thread_wakes
from kiro_crew.mcp_tools.control_parts import schemas


def _flat(text: str) -> str:
    return " ".join(text.split())


def _record() -> dict[str, Any]:
    rec = member_goals.empty_record()
    rec["goals"] = [{"id": "g1", "text": "Ship it"}]
    rec["schedules"] = {"heartbeat": True}
    return rec


def test_the_patrol_rule_no_longer_promises_an_ordinary_cycle() -> None:
    watch = _flat(spec_prompts._LEDGER_CONDUCTOR_RULES["patrol_watch"])
    assert "on an ordinary cycle rather than as a wake" not in watch
    assert "a quiet cycle brings you no turn" not in watch
    assert "A wake names only the item it is about" in watch
    # The gateway's wake timing is not the prompt's to state: it can change under it.
    for timing in ("once per episode", "ONCE", "starts that run again"):
        assert timing not in watch, timing
    assert "reads the whole open board" in watch


def test_a_done_wake_still_reads_the_whole_board() -> None:
    skill = (
        Path(spec_prompts.__file__).resolve().parent.parent / "builtin_skills" / "goal-conductor"
    )
    for doc in (skill / "SKILL.md", skill / "references" / "patrol-statuses.md"):
        text = _flat(doc.read_text(encoding="utf-8"))
        assert "straight to step 3" not in text, doc
        assert "whole board" in text, doc


def test_every_board_read_reads_open_items_and_fetches_the_omitted_ones() -> None:
    skill = (
        Path(spec_prompts.__file__).resolve().parent.parent / "builtin_skills" / "goal-conductor"
    )
    texts = {
        "act_by_status": spec_prompts._LEDGER_CONDUCTOR_RULES["act_by_status"],
        "worker_report.board": crewmate_prompts.text("worker_report.board"),
        "heartbeat": goal_reminder._HEARTBEAT_WORKERS_LEDGER,
        "SKILL.md": (skill / "SKILL.md").read_text(encoding="utf-8"),
        "patrol-statuses.md": (skill / "references" / "patrol-statuses.md").read_text(
            encoding="utf-8"
        ),
    }
    for name, text in texts.items():
        flat = _flat(text).replace("`", "")
        assert "state=open" in flat, name
        assert "omitted_items" in flat, name


def test_an_item_without_a_pull_request_can_still_be_ruled() -> None:
    rules = _flat(spec_prompts._LEDGER_CONDUCTOR_RULES["act_by_status"])
    assert "read its pull request live when it has one" in rules
    assert "pull request when it has one" in _flat(goal_reminder._HEARTBEAT_WORKERS_LEDGER)


def test_a_refused_worker_read_does_not_stop_the_ruling() -> None:
    rules = _flat(spec_prompts._LEDGER_CONDUCTOR_RULES["act_by_status"])
    assert "when that read is refused, as in a code channel" in rules


def test_a_stall_wake_is_not_promised_within_seconds() -> None:
    watch = _flat(spec_prompts._LEDGER_CONDUCTOR_RULES["patrol_watch"])
    schema = _flat(json.dumps(schemas.schemas()))
    for text in (watch, schema):
        assert "went silent (a" not in text
        assert "when a patrol check finds it stale" in text


def test_act_by_status_gives_a_stale_or_unanswered_row_an_action() -> None:
    rules = _flat(spec_prompts._LEDGER_CONDUCTOR_RULES["act_by_status"])
    assert "Read the ledger first, every cycle" in rules
    bullet = rules[rules.index("A `stale` row") :]
    for words in ("THIS turn", "session_read_message", "search_chat_history", "action=decide"):
        assert words in bullet, words
    # An escalated ask or a person's hold is answered for now, not re-asked: the
    # compact row's ``awaits_person`` is what tells it from an unanswered report.
    assert "`awaits_person: true`" in bullet and "`awaits_person: false`" in bullet
    assert "leave that item alone until the person speaks" in bullet
    assert "idle worker" not in bullet


def test_the_history_search_is_for_a_stale_item_and_the_retro_and_may_be_skipped() -> None:
    """The search is not auto-approved for a conductor, so the prompt asks for it
    only when chasing a stale item or writing the daily retro, and says to go on
    from the ledger when it would wait on an approval nobody is there to give."""
    bullet = _flat(spec_prompts._LEDGER_CONDUCTOR_RULES["act_by_status"])
    bullet = bullet[bullet.index("A `stale` row") :]
    search = bullet.index("search_chat_history")
    assert "For a `stale` item you chase" in bullet[:search]
    assert "Before you rule, read" in bullet and bullet.index("Before you rule") < search
    assert "would need an approval and nobody is there to give it, skip it" in bullet
    handoff = _flat(goal_reminder._HEARTBEAT_WORKERS_LEDGER)
    assert "for a stale item also your own past turns about it (search_chat_history)" in handoff
    assert "skipped when it would need an approval nobody is there to give" in handoff
    retro = _flat(goal_reminder._RETRO_REVIEW)
    assert "would need an approval nobody is there to give, review from the ledger alone" in retro


def test_every_board_sweep_tells_an_ask_from_an_unanswered_report() -> None:
    skill = (
        Path(spec_prompts.__file__).resolve().parent.parent / "builtin_skills" / "goal-conductor"
    )
    texts = {
        "act_by_status": spec_prompts._LEDGER_CONDUCTOR_RULES["act_by_status"],
        "worker_report.board": crewmate_prompts.text("worker_report.board"),
        "heartbeat": goal_reminder._HEARTBEAT_WORKERS_LEDGER,
        "patrol-statuses.md": (skill / "references" / "patrol-statuses.md").read_text(
            encoding="utf-8"
        ),
        "ledger-fields.md": (skill / "references" / "ledger-fields.md").read_text(encoding="utf-8"),
    }
    for name, text in texts.items():
        assert "awaits_person" in text, name


def test_a_ledger_heartbeat_reads_the_board_before_it_may_end_quietly() -> None:
    prompt = goal_reminder.heartbeat_prompt(_record(), has_session_tools=True, ledger=True)
    quiet = goal_reminder._HEARTBEAT_QUIET_END_LEDGER.strip()
    assert quiet in prompt
    assert goal_reminder._HEARTBEAT_QUIET_END.strip() not in prompt
    # The silent end stays first, before the wake's own work.
    assert prompt.index(quiet) < prompt.index("This is your heartbeat")
    handoff = _flat(goal_reminder._HEARTBEAT_WORKERS_LEDGER)
    assert handoff.startswith("First read your whole open work ledger (")
    assert "search_chat_history" in handoff


def test_a_heartbeat_without_a_ledger_keeps_its_wording() -> None:
    prompt = goal_reminder.heartbeat_prompt(_record(), has_session_tools=True, ledger=False)
    assert goal_reminder._HEARTBEAT_QUIET_END.strip() in prompt
    assert "work ledger can move forward" not in prompt
    assert "First read your whole open work ledger" not in prompt


def test_a_worker_report_sends_a_ledger_bot_to_its_whole_board(monkeypatch) -> None:
    from kiro_crew import member_mate_tools

    monkeypatch.setattr(member_mate_tools, "member_has_ledger_tools", lambda _m: True)
    monkeypatch.setattr(goal_reminder, "member_has_session_tools", lambda _m: True)
    line = mate_thread_wakes.board_line("Atlas")
    assert line == crewmate_prompts.text("worker_report.board")
    assert "compact=true" in line
    assert mate_thread_wakes.board_line("Atlas", True) == line
    # A session that withheld the dispatch mount was never taught the patrol rule.
    assert mate_thread_wakes.board_line("Atlas", False) == ""
    monkeypatch.setattr(goal_reminder, "member_has_session_tools", lambda _m: False)
    assert mate_thread_wakes.board_line("Atlas") == ""
    monkeypatch.setattr(member_mate_tools, "member_has_ledger_tools", lambda _m: False)
    assert mate_thread_wakes.board_line("Atlas", True) == ""
    assert mate_thread_wakes.board_line("", True) == ""

    def boom(_m: str) -> bool:
        raise RuntimeError("config unreadable")

    monkeypatch.setattr(member_mate_tools, "member_has_ledger_tools", boom)
    assert mate_thread_wakes.board_line("Atlas") == ""
