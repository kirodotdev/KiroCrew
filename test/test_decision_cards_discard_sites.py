"""Every path that drops a queued entry unread opens a decision card's answer again.

A decision card's answer queued behind a busy Bot keeps its card ``sending`` until
the answer's row is on disk (``decision_cards.settle_sending``, evidence only). A
path that removes the entry before any turn reads it writes no such row, so unless
it calls ``decision_cards_busy.reopen_discarded`` the card stays ``sending`` (not
listed, not answerable) until it expires. This file sorts every
``queue_remove_by_id`` call in the package: a new one fails here until it is placed.
"""

from __future__ import annotations

import ast
from pathlib import Path
from unittest.mock import MagicMock

import kiro_crew

PACKAGE = Path(kiro_crew.__file__).resolve().parent

#: Drops an entry unread, so it opens a card's answer again.
REOPENS = {
    ("dashboard/chat_api/prompt_queue.py", "api_chat_slot_queue_cancel"),
    ("dashboard/chat_turn/recovery.py", "_drop_queued_replay"),
    ("dashboard/chat_turn/steer_queue.py", "_drop_stale_admissions"),
    ("dashboard/decision_cards_busy.py", "drop_unread"),
    ("dashboard/responsive_chat.py", "withdraw_put_backs"),
}
#: Removes only entries of a kind no answer is queued as.
NEVER_AN_ANSWER = {
    # Takes back only the queued copy of a completion the running turn already read.
    ("dashboard/completion_steer.py", "_consumed"),
    ("dashboard/chat_turn/steer_queue.py", "_drop_stale_resource_wakes"),
    ("dashboard/chat_turn/steer_queue.py", "_drop_stale_health_notices"),
    # A finished sub-agent's queued announcement, taken by the running turn as a steer.
    ("dashboard/completion_steer.py", "_consumed"),
    # Takes back only the system notice it queued itself just before.
    ("dashboard/crash_wake.py", "wake_for_notices"),
    # Takes back only the MCP grant notices it queued itself (an automation notice).
    ("dashboard/handlers/work_grant_mcp.py", "_take_back"),
    ("dashboard/messaging_api/run_control.py", "_settle_collected_on_slot"),
    ("dashboard/webhook_queue.py", "_drop"),
    ("slack/gateway_runtime/subagent_wiring.py", "_health_notify"),
}
#: Removes only entries whose row is already in the transcript, which settles the card.
ROW_ON_DISK = {("dashboard/handlers/members_thread_turns.py", "_drop_queue_entries")}
#: The slot's own delegate to the queue repository.
DELEGATE = {("dashboard/state_parts/slot_turns.py", "queue_remove_by_id")}
#: Bulk drops outside ``queue_remove_by_id``: a hard stop and a rewind.
BULK_REOPENS = {
    ("dashboard/chat_api/turn_stop.py", "stop_slot_turn"),
    ("dashboard/chat_rewind.py", "_commit_live_state"),
    ("dashboard/remote_ended.py", "_drop_queued"),
}


def _calls() -> dict[tuple[str, str], str]:
    """(module, enclosing function) -> that function's source, per removal call."""
    found: dict[tuple[str, str], str] = {}
    for path in sorted(PACKAGE.rglob("*.py")):
        text = path.read_text(encoding="utf-8")
        if "queue_remove_by_id(" not in text:
            continue
        rel = path.relative_to(PACKAGE).as_posix()

        def walk(node: ast.AST, fn: ast.AST | None) -> None:
            for child in ast.iter_child_nodes(node):
                owner = child if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)) else fn
                if (
                    isinstance(child, ast.Call)
                    and isinstance(child.func, ast.Attribute)
                    and child.func.attr == "queue_remove_by_id"
                    and isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef))
                ):
                    found[(rel, fn.name)] = ast.get_source_segment(text, fn) or ""
                walk(child, owner)

        walk(ast.parse(text), None)
    return found


def _function_source(rel: str, name: str) -> str:
    text = (PACKAGE / rel).read_text(encoding="utf-8")
    for node in ast.walk(ast.parse(text)):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name:
            return ast.get_source_segment(text, node) or ""
    return ""


def test_every_queue_removal_is_sorted():
    calls = _calls()
    placed = REOPENS | NEVER_AN_ANSWER | ROW_ON_DISK | DELEGATE
    assert set(calls) == placed, (
        "a queue removal was added or moved: place it here, and if it can drop a "
        f"decision card's answer unread, call reopen_discarded: {set(calls) ^ placed}"
    )


def test_every_unread_drop_opens_the_answers_card_again():
    calls = _calls()
    missing = [site for site in REOPENS if "reopen_discarded" not in calls[site]]
    missing += [s for s in BULK_REOPENS if "reopen_discarded" not in _function_source(*s)]
    assert missing == []


def test_the_drains_containment_sweep_opens_a_dropped_answers_card_again(monkeypatch):
    from kiro_crew.dashboard import decision_cards_busy
    from kiro_crew.dashboard import session_control as sc
    from kiro_crew.dashboard.chat_turn import steer_queue
    from kiro_crew.dashboard.chat_utils_injected_rows import DECISION_CARD_ID_META_KEY

    answer = {"id": "q1", "content": "[Decision card: Which page?] Go with B"}
    answer["meta"] = {DECISION_CARD_ID_META_KEY: "c" * 32}
    other = {"id": "q2", "content": "hello", "meta": {}}
    slot = MagicMock()
    slot.key = "member-ada"
    slot._queue = [answer, other]
    slot.messages = []
    slot.queue_remove_by_id = lambda qid: slot._queue.remove(
        next(q for q in slot._queue if q["id"] == qid)
    )
    monkeypatch.setattr(sc, "containment_snapshot", lambda *a, **k: {})
    monkeypatch.setattr(
        sc, "newly_held_constraints", lambda now, meta, **k: ["workspace"] if meta else []
    )
    monkeypatch.setattr(sc, "describe_containment_change", lambda *a, **k: "the workspace changed")
    monkeypatch.setattr(sc, "send_origin_slot", lambda meta: "")
    monkeypatch.setattr(sc, "channel_recipient_of", lambda meta: None)
    monkeypatch.setattr(sc, "notify_send_origin_discarded", lambda *a, **k: None, raising=False)
    reopened: list[list] = []
    monkeypatch.setattr(
        decision_cards_busy, "reopen_discarded", lambda st, metas: reopened.append(list(metas))
    )

    steer_queue._drop_stale_admissions(MagicMock(), slot)

    assert [q["id"] for q in slot._queue] == ["q2"]
    assert [[m.get(DECISION_CARD_ID_META_KEY) for m in metas] for metas in reopened] == [["c" * 32]]
