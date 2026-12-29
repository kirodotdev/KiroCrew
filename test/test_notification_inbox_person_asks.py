"""A conductor's and a Bot's recorded questions in ``GET /api/notifications/inbox``.

``work_ask_record`` stores the question on the asker's work ledger. Pinned here: which
stored questions reach the slot row, which of them the inbox lists (the table the
dashboard's ``standingAsks`` reads too), what the item carries, and that each kind of
chat (an ordinary session, a conductor, a Bot) gives the inbox its waits.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from kiro_crew.crew_log import bus
from kiro_crew.dashboard import crew_work
from kiro_crew.dashboard.handlers import notification_inbox
from kiro_crew.dashboard.state_parts import slots_frame

CASES = json.loads(
    (Path(__file__).parent / "fixtures" / "inbox_person_ask_cases.json").read_text("utf-8")
)["cases"]
ASK_AT = "2026-11-01T05:59:00+00:00"
ASK = {
    "what": "Ship on Monday or Friday?",
    "why": "The date is a promise.",
    "options": [
        {"label": "Monday", "outcome": "Before the holiday."},
        {"label": "Friday", "outcome": ""},
    ],
    "pick": "Monday",
    "pick_why": "Tests are green.",
    "written_at": ASK_AT,
}


@pytest.fixture(autouse=True)
def _clean():
    bus.reset_for_tests()
    crew_work.forget_for_tests()
    yield
    crew_work.forget_for_tests()
    bus.reset_for_tests()


def _item(item_id: str, **over):
    return {
        "item_id": item_id,
        "title": f"Work {item_id}",
        "state": "open",
        "worker_session_key": "dashboard:chat-w",
        "status": "question",
        "reason": "needs_human",
        "last_report_at": "2026-11-01T05:55:00+00:00",
        "created_at": "2026-11-01T05:00:00+00:00",
        "decided_at": None,
        "ask": ASK,
        **over,
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("case", CASES, ids=lambda case: case["name"])
async def test_which_questions_wait(case, monkeypatch):
    """The whole list, so the notes a listed question stands for are folded into it."""
    from kiro_crew.dashboard import inbox_settle, slot_list_pass
    from kiro_crew.dashboard.handlers import ask_question, messaging, source_providers

    async def _rows(_state):
        return case["rows"]

    async def _settled(_state):
        return None

    monkeypatch.setattr(slot_list_pass, "shared_slot_list", _rows)
    monkeypatch.setattr(inbox_settle, "settle_ended_waits", _settled)
    monkeypatch.setattr(source_providers, "is_owner_dashboard_request", lambda _r: True)
    monkeypatch.setattr(messaging, "_withheld_from", lambda _r: None)
    monkeypatch.setattr(ask_question, "pending_question_cards", lambda _s: [])
    gone = case.get("dismissed", [])
    state = SimpleNamespace(
        _pending_approvals={},
        _notification_log=case.get("notes", []),
        inbox_dismissed=SimpleNamespace(ids=lambda: gone),
    )
    _, items, _ = await notification_inbox._listed(state, None)  # type: ignore[arg-type]
    assert [item["id"] for item in items if item["id"] not in gone] == case["expect"]
    # A full record forgets only ended waits, so each id a dismissal named here still counts.
    assert set(gone) <= await notification_inbox.live_wait_ids(state, None)  # type: ignore[arg-type]


def test_only_a_standing_question_is_the_persons_and_the_longest_wait_is_first():
    later = {**ASK, "written_at": "2026-11-01T06:30:00+00:00"}
    asks = crew_work.person_asks_of(
        [
            _item("later", ask=later),
            _item("no-question", ask=None),
            _item("reported-again", last_report_at="2026-11-01T07:00:00+00:00"),
            _item("first"),
            _item("remote", worker_instance_id="i-1", ask=later),
        ]
    )
    assert [ask["item_id"] for ask in asks] == ["first", "later", "remote"]
    assert asks[0] == {
        "item_id": "first",
        "worker": "chat-w",
        "title": "Work first",
        "what": ASK["what"],
        "why": ASK["why"],
        "options": ASK["options"],
        "pick": "Monday",
        "pick_why": "Tests are green.",
        "written_at": ASK_AT,
    }
    assert asks[2]["worker"] == ""


def test_every_question_is_kept_and_the_order_is_by_instant():
    """No cut here: only a reader knows which workers run. Two stamps may differ in offset."""
    before = {**ASK, "written_at": "2026-11-01T01:50:00-07:00"}
    after = {**ASK, "written_at": "2026-11-01T01:10:00-08:00"}
    items = [_item("after", ask=after), _item("before", ask=before)]
    items += [_item(f"n{n}", ask={**ASK, "written_at": "2026-11-02T00:00:00Z"}) for n in range(9)]
    for item in items:
        item["last_report_at"] = "2026-11-01T05:00:00+00:00"
    asks = crew_work.person_asks_of(items)
    assert [ask["item_id"] for ask in asks[:2]] == ["before", "after"] and len(asks) == 11


def test_a_secret_in_a_question_is_redacted_and_an_unredacted_one_never_leaves(monkeypatch):
    secret = "sk-ant-api03-" + "abcdefghijklmnopqrstuvwxyz0123456789"
    (ask,) = crew_work.person_asks_of([_item("a", ask={**ASK, "what": f"Use token={secret} ?"})])
    assert secret not in ask["what"]

    def _broken(_value):
        raise RuntimeError("no redactor")

    monkeypatch.setattr("kiro_crew.dashboard.handlers.work_ledger_board._redact_deep", _broken)
    assert crew_work.person_asks_of([_item("a")]) == []


def test_the_item_carries_the_question_its_reason_and_the_recommendation():
    (ask,) = crew_work.person_asks_of([_item("it_1")])
    (item,) = notification_inbox._slot_items([{"key": "c", "person_asks": [ask]}], set())
    assert item["kind"] == "question" and item["slot"] == item["open"] == "c"
    assert item["title"] == ASK["what"] and item["brief"] == {"why_you": ASK["why"]}
    assert item["payload"]["questions"] == [
        {
            "question": ASK["what"],
            "options": [
                {"label": "Monday", "consequence": "Before the holiday."},
                {"label": "Friday"},
            ],
            "recommended": "Monday",
            "recommended_reason": "Tests are green.",
        }
    ]
    assert item["payload"]["work_item"] == {"item_id": "it_1", "title": "Work it_1"}
    # A chat message answers it, so no one-tap call is advertised.
    assert item["answer"] is None


def _frame(monkeypatch, rows):
    from kiro_crew.crew_log import slot_prime

    monkeypatch.setattr(slot_prime, "schedule", lambda *_a, **_k: True)
    monkeypatch.setattr(
        "kiro_crew.dashboard.chat_utils.effective_session_key",
        lambda slot: f"dashboard:{slot.key}",
    )
    state = SimpleNamespace(_slots={row["key"]: SimpleNamespace(key=row["key"]) for row in rows})
    slots_frame._attach_crew_work(state, rows)  # type: ignore[arg-type]
    return rows


def test_a_conductors_and_a_bots_rows_carry_their_questions(monkeypatch):
    for key in ("chat-root", "chat-bot", "chat-plain"):
        crew_work.remember(key, {"items": [_item("a")]})
    root, bot, plain = _frame(
        monkeypatch,
        [
            {"key": "chat-root", "crew_mode_root": True},
            {"key": "chat-bot", "mode": "member"},
            {"key": "chat-plain"},
        ],
    )
    assert root["person_asks"][0]["item_id"] == "a" and root["crew_work"]["person"] == 1
    # A Bot's thread is no conductor card, so it takes the questions and not the summary.
    assert bot["person_asks"][0]["item_id"] == "a" and "crew_work" not in bot
    assert "person_asks" not in plain


def test_an_answered_question_leaves_the_row(monkeypatch):
    rows = [{"key": "chat-bot", "mode": "member"}]
    crew_work.remember("chat-bot", {"items": [_item("a")]}, revision=1)
    assert _frame(monkeypatch, rows)[0]["person_asks"]
    crew_work.remember("chat-bot", {"items": [_item("a", ask=None)]}, revision=2)
    assert "person_asks" not in _frame(monkeypatch, [{"key": "chat-bot", "mode": "member"}])[0]
    # The push says "none" out loud: a patch that left the field out would keep the old one.
    assert crew_work.asks_for("chat-bot") == []


def test_every_open_board_is_followed_however_many_bots_are_open(monkeypatch):
    """A board left out would hide its question from the bell, before and after a restart."""
    rows = [{"key": f"bot-{n}", "mode": "member"} for n in range(100)]
    rows.append({"key": "chat-root", "crew_mode_root": True})
    _frame(monkeypatch, rows)
    assert set(crew_work._followed) == {row["key"] for row in rows}
    assert "chat-root" not in crew_work._asks_only
    crew_work.remember("bot-99", {"items": [_item("last")]})
    assert _frame(monkeypatch, rows)[99]["person_asks"][0]["item_id"] == "last"
    crew_work.retain(())
    assert not crew_work._followed and not crew_work._asks_only and not crew_work._slot_of_board


def test_an_apps_rows_never_carry_a_question(monkeypatch):
    """No app may read a work ledger, so the row it is shown has none of its words."""
    from kiro_crew.dashboard import ws_event_scope

    monkeypatch.setattr(ws_event_scope, "_slot_visible", lambda *_a: True)
    row = {"key": "c", "title": "Release", "person_asks": crew_work.person_asks_of([_item("a")])}
    state = SimpleNamespace(_slots={"c": object()})
    (shown,) = ws_event_scope.filter_slots_for_app([row], "an-app", frozenset(), state)  # type: ignore[arg-type]
    assert shown["title"] == "Release" and "person_asks" not in shown and row["person_asks"]


@pytest.mark.parametrize(
    "kind",
    [{}, {"crew_mode_root": True}, {"mode": "member"}],
    ids=["session", "conductor", "bot"],
)
def test_each_kind_of_chat_gives_the_inbox_its_waits(kind):
    approval = {"request_id": "r1", "request_mid": "m1", "origin": "native", "tool": "shell"}
    rows = [
        {"key": "a", **kind, "pending_approval": True, "pending_approval_info": approval},
        {"key": "o", **kind, "has_options": True, "options": ["Yes", "No"], "options_ts": "1"},
        {"key": "n", **kind, "needs_input": True},
        # At work, finished, or idle with nothing asked: not the person's.
        {"key": "busy", **kind, "running": True},
        {"key": "done", **kind, "last_message": "All tests pass."},
    ]
    ids = [item["id"] for item in notification_inbox._slot_items(rows, set())]
    assert [i.split(":")[0] + ":" + i.split(":")[1].split("@")[0] for i in ids] == [
        "native:a",
        "options:o",
        "chat:n",
    ]
