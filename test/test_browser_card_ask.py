"""The in-band card ``js``, ``cdp`` and ``http_get`` wait on (``browser_card_ask``).

The default agent spec grants the whole ``@kirocrew-core`` server, so the host
raises no permission request for a ``browser`` call. Pinned here: on that spec the
op route itself puts the card up and runs the step only on an Allow for that very
call, one answer per call, and refuses where nobody can answer.
"""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest
from browser_upload_helpers import sent
from test_browser_ops_route import _install, _no_stream, _Supervisor

from kiro_crew.browser_harness import live_hub as hub_mod
from kiro_crew.browser_harness.upload_copy import COPY_ARG
from kiro_crew.dashboard import interaction_coordinator as coordinator
from kiro_crew.dashboard.handlers import browser_card_ask as card
from kiro_crew.dashboard.handlers import browser_ops as mod

_DEFAULTS = Path(__file__).resolve().parents[1] / "src/kiro_crew/config/defaults.json"
_SESSION = "dashboard:chat-1"
_CDP = {"method": "Storage.getCookies"}


@pytest.fixture(autouse=True)
def _quiet(_floor_monkeypatch: pytest.MonkeyPatch) -> Any:
    _floor_monkeypatch.setattr(mod, "_sel", lambda: MagicMock())
    hub_mod.reset_live_hub()
    yield
    hub_mod.reset_live_hub()


class _State:
    """The dashboard state's agent-ask half: one slot, asks kept as the coordinator keeps them."""

    def __init__(self, *, clients: int = 1, gateway_yolo: bool = False) -> None:
        self._slots: dict[str, object] = {"chat-1": object()}
        self.gateway_yolo = gateway_yolo
        self._agent_asks: dict[str, dict[str, Any]] = {}
        self.clients = clients
        self.opened: list[list[dict[str, Any]]] = []
        #: Runs while a card is being put up, before it exists.
        self.while_opening: Any = None
        #: Runs with a card's id once it exists, before its opening returns.
        self.after_opening: Any = None

    async def open_agent_ask(
        self, ask_id: str, slot_key: str, session_key: str, questions: list[dict]
    ) -> int:
        self.opened.append(questions)
        if self.while_opening is not None:
            self.while_opening()
        if not self.clients:
            return 0
        future: asyncio.Future = asyncio.get_running_loop().create_future()
        self._agent_asks[ask_id] = {
            "session_key": session_key,
            "slot": slot_key,
            "questions": questions,
            "future": future,
            "reason": None,
            "deadline": time.monotonic() + 30 * 60,
        }
        if self.after_opening is not None:
            self.after_opening(ask_id)
        return self.clients

    def resolve_question(self, ask_id: str, answers: Any, *, reason: str) -> bool:
        ask = self._agent_asks[ask_id]
        if ask["future"].done():
            return False
        ask["reason"] = reason
        ask["future"].set_result(answers)
        return True

    def answer(self, ask_id: str, label: str | None) -> None:
        ask = self._agent_asks[ask_id]
        ask["reason"] = "answered" if label else "dismissed"
        question = ask["questions"][0]["question"]
        ask["future"].set_result({question: label} if label else None)

    def withdraw_agent_ask(self, ask_id: str, session_key: str) -> bool:
        return coordinator.QuestionCoordinator.withdraw_agent_ask(self, ask_id, session_key)

    def get_slot(self, name: str) -> None:
        """No open tab runs as an agent here, so no agent's own profile is asked."""
        return None

    def is_yolo_active(self) -> bool:
        return self.gateway_yolo

    def yolo_reaches(self, slot: Any) -> bool:
        return self.gateway_yolo


def _raw(sup: _Supervisor) -> list[str]:
    return [h for h, _kw in sup.calls if h == "cdp"]


async def _run(state: Any, args: dict[str, Any], approval: str = "") -> dict[str, Any]:
    answer, _status = await mod.run_browser_op(
        _SESSION, "cdp", args, state=state, approval=approval
    )
    return answer


def test_the_default_agent_spec_raises_no_host_card_for_the_browser_tool() -> None:
    # Why the card cannot come from the host's permission request on this spec.
    allowed = json.loads(_DEFAULTS.read_text(encoding="utf-8"))["allowedTools"]
    assert "@kirocrew-core" in allowed


@pytest.mark.asyncio
async def test_on_the_default_spec_cdp_waits_on_a_card_and_runs_only_on_allow(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sup = _Supervisor()
    _install(monkeypatch, sup)
    _no_stream(monkeypatch)
    state = _State()
    first = await _run(state, _CDP)
    assert first["code"] == "needs_approval" and _raw(sup) == []
    question = state.opened[0][0]
    assert question["question"] == "cdp Storage.getCookies {}"
    assert [o["label"] for o in question["options"]] == [card.ALLOW, card.DENY]
    assert "every site's cookies" in question["options"][0]["description"]
    state.answer(first["ask_id"], card.ALLOW)
    ran = await _run(state, _CDP, approval=first["ask_id"])
    assert ran["ok"] is True and _raw(sup) == ["cdp"]
    # One answer runs one call.
    again = await _run(state, _CDP, approval=first["ask_id"])
    assert again["code"] == "approval_mismatch" and _raw(sup) == ["cdp"]


@pytest.mark.asyncio
async def test_a_deny_or_a_dismiss_runs_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    sup = _Supervisor()
    _install(monkeypatch, sup)
    _no_stream(monkeypatch)
    state = _State()
    for label in (card.DENY, None):
        opened = await _run(state, _CDP)
        state.answer(opened["ask_id"], label)
        assert (await _run(state, _CDP, approval=opened["ask_id"]))["code"] == "not_allowed"
    assert _raw(sup) == []


@pytest.mark.asyncio
async def test_an_allow_runs_only_the_call_it_was_opened_for(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sup = _Supervisor()
    _install(monkeypatch, sup)
    _no_stream(monkeypatch)
    state = _State()
    opened = await _run(state, {"method": "Runtime.evaluate"})
    state.answer(opened["ask_id"], card.ALLOW)
    swapped = await _run(state, _CDP, approval=opened["ask_id"])
    assert swapped["code"] == "approval_mismatch" and _raw(sup) == []
    other = await mod.run_browser_op(
        "dashboard:chat-2",
        "cdp",
        {"method": "Runtime.evaluate"},
        state=state,
        approval=opened["ask_id"],
    )
    assert other[0]["code"] == "approval_mismatch" and _raw(sup) == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("session", "clients"), [("dashboard:chat-1", 0), ("slack:123", 1), ("dashboard:gone", 1)]
)
async def test_where_nobody_can_answer_it_is_refused(
    monkeypatch: pytest.MonkeyPatch, session: str, clients: int
) -> None:
    sup = _Supervisor()
    _install(monkeypatch, sup)
    _no_stream(monkeypatch)
    answer, _ = await mod.run_browser_op(session, "cdp", _CDP, state=_State(clients=clients))
    assert answer["code"] == "needs_person" and _raw(sup) == []


@pytest.mark.asyncio
async def test_a_spawned_run_no_mode_answers_for_is_told_where_to_report(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # No card can show for a run, so with neither Trust nor YOLO on its step is refused.
    sup = _Supervisor()
    _install(monkeypatch, sup)
    _no_stream(monkeypatch)
    answer, _ = await mod.run_browser_op("subagent:run-1", "cdp", _CDP, state=_State())
    other, _ = await mod.run_browser_op("slack:123", "cdp", _CDP, state=_State())
    assert answer["error"] != card.NOBODY_TEXT
    assert answer == {"ok": False, "code": "needs_person", "error": card.RUN_TEXT}
    assert other["error"] == card.NOBODY_TEXT and _raw(sup) == []


@pytest.mark.asyncio
async def test_a_spawned_run_no_mode_answers_for_is_told_to_report_not_to_shorten(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sup = _Supervisor()
    _install(monkeypatch, sup)
    _no_stream(monkeypatch)
    args = {"method": "Runtime.evaluate", "params": {"expression": "x" * card.SHOWN_MAX}}
    answer, _ = await mod.run_browser_op("subagent:run-1", "cdp", args, state=_State())
    assert answer["code"] == "needs_person"
    assert answer == {"ok": False, "code": "needs_person", "error": card.RUN_TEXT}
    assert _raw(sup) == []


@pytest.mark.asyncio
async def test_a_spawned_run_a_live_yolo_reaches_runs_the_step_with_no_card(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sup = _Supervisor()
    _install(monkeypatch, sup)
    _no_stream(monkeypatch)
    state = _State(gateway_yolo=True)
    answer, _ = await mod.run_browser_op("subagent:run-1", "cdp", _CDP, state=state)
    assert answer["ok"] is True and _raw(sup) == ["cdp"]
    assert state.opened == []


def test_a_spawned_runs_refusal_does_not_say_every_mode_refuses_it() -> None:
    # Trust or YOLO on the chat that started the run lifts the card for it too, so
    # the refusal names them, as the other sessions' refusal does.
    assert "whatever mode" not in card.RUN_TEXT
    assert "YOLO" in card.RUN_TEXT and "YOLO" in card.NOBODY_TEXT


def test_the_tool_description_and_the_skill_name_no_approval_mode() -> None:
    # The gateway decides whether a step runs; the model is told only what to do on a refusal.
    from kiro_crew.mcp_tools.catalog.browser import schemas

    tool = schemas()[0]["description"]
    path = _DEFAULTS.parents[1] / "builtin_skills/web-browse/SKILL.md"
    skill = " ".join(path.read_text(encoding="utf-8").split())
    for text in (tool, skill):
        assert "YOLO" not in text and "Trust" not in text
    assert "If js, cdp, http_get or upload is refused, report the step" in tool
    assert "or `upload` is refused, do not retry it, report the step" in skill


def test_the_card_shows_the_whole_call() -> None:
    cdp = card.card_questions(
        "cdp", {"method": "Runtime.evaluate", "params": {"expression": "1+1"}}
    )
    assert cdp[0]["question"] == 'cdp Runtime.evaluate {"expression": "1+1"}'
    fetch = card.card_questions(
        "http_get", {"url": "https://h.example/p?d=1", "headers": {"Accept": "text/html"}}
    )
    assert fetch[0]["question"] == "http_get https://h.example/p?d=1\nAccept: text/html"
    assert card.card_questions("js", {"expression": "document.title"})[0]["question"] == (
        "js document.title"
    )
    framed = card.card_questions("js", {"expression": "1", "target_id": "F-pay"})
    assert framed[0]["question"] == "js (in tab or frame F-pay) 1"
    files = card.card_questions("upload", {"ref": "e4", "path": ["/home/u/a.pdf", "/home/u/b.png"]})
    assert files[0]["question"] == "upload into e4:\n/home/u/a.pdf\n/home/u/b.png"


@pytest.mark.asyncio
async def test_a_call_too_long_to_show_whole_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    sup = _Supervisor()
    _install(monkeypatch, sup)
    _no_stream(monkeypatch)
    state = _State()
    args = {"method": "Runtime.evaluate", "params": {"expression": "x" * card.SHOWN_MAX}}
    assert (await _run(state, args))["code"] == "too_long_for_card"
    # Short enough to show, and too large for the browser: refused before anybody is asked.
    wide = {"expression": "'" + "\u4e2d" * 12_000 + "'"}
    answer, _ = await mod.run_browser_op(_SESSION, "js", wide, state=state)
    assert answer["code"] == "too_long_for_card"
    typed = {"method": "Input.insertText", "params": {"text": "\u4e2d" * 12_000}}
    assert (await _run(state, typed))["code"] == "too_long_for_card"
    answer, _ = await mod.run_browser_op(_SESSION, "js", {"expression": "x" * 20_001}, state=state)
    assert answer["code"] == "too_long_for_card"
    assert state.opened == [] and _raw(sup) == []


@pytest.mark.asyncio
async def test_a_long_script_is_shown_whole_and_its_card_can_be_answered(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The whole script is on the card, and the answer, which names it, is taken."""
    from kiro_crew.dashboard.handlers import ask_question, notification_inbox

    _install(monkeypatch, _Supervisor())
    _no_stream(monkeypatch)
    state = _State()
    script = "\n".join(f"line{i}()" for i in range(2400))[:20_000]
    answer, _ = await mod.run_browser_op(_SESSION, "js", {"expression": script}, state=state)
    assert answer["code"] == "needs_approval"
    [question] = state.opened[0]
    assert question["question"].endswith(script)
    body = {"answers": {question["question"]: card.ALLOW}}
    pending = {"slot": "chat-1", "ask_id": answer["ask_id"], "questions": [question]}
    assert ask_question._parse_answer_body(body, pending) == (body["answers"], None)
    # An agent's own question keeps its bound, and so do words for another card.
    own = {"questions": [{**question, card.CHOICES_ONLY: False}]}
    for other in (own, None, {"questions": [{**question, "question": "other"}]}):
        assert ask_question._parse_answer_body(body, other).status == 400
    # A phone is offered no Allow beside a title that shows the first words alone.
    monkeypatch.setattr(ask_question, "pending_question_cards", lambda _state: [pending])
    [item] = notification_inbox._question_items(state)
    assert [a.get("label") for a in item["answer"] if a.get("label")] == []


@pytest.mark.parametrize(
    ("asked", "offered"),
    [
        ("The agent wants to run js: one()", True),
        ("js: " + "a" * 276, True),
        ("js: " + "a" * 277, False),
        ("js: " + "a" * 396, False),
        ("js: one()\ntwo()", False),
        ("js: one()  two()", False),
        ("js: one()\u202etwo()", False),
        ("js: one()\u200btwo()", False),
    ],
)
def test_the_inbox_offers_a_steps_choices_only_beside_the_whole_call(
    monkeypatch: pytest.MonkeyPatch, asked: str, offered: bool
) -> None:
    """The title is one line of 280 characters: an Allow beside it is for what it shows."""
    from kiro_crew.dashboard.handlers import ask_question, notification_inbox

    question = {
        "question": asked,
        "header": "Browser js",
        "options": [{"label": card.ALLOW}, {"label": card.DENY}],
        "multiSelect": False,
        card.CHOICES_ONLY: True,
    }
    pending = {"slot": "chat-1", "ask_id": "a1", "questions": [question]}
    monkeypatch.setattr(ask_question, "pending_question_cards", lambda _state: [pending])
    [item] = notification_inbox._question_items(_State())
    labels = [a["label"] for a in item["answer"] if a.get("label")]
    assert labels == ([card.ALLOW, card.DENY] if offered else [])
    assert offered == (item["title"] == asked and asked.isprintable())
    # An agent's own question is no step: its choices are offered as before.
    question.pop(card.CHOICES_ONLY)
    [item] = notification_inbox._question_items(_State())
    assert [a["label"] for a in item["answer"] if a.get("label")] == [card.ALLOW, card.DENY]


@pytest.mark.asyncio
async def test_a_card_that_ran_out_is_offered_again_and_one_a_fresh_card_replaced_is_not(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install(monkeypatch, _Supervisor())
    _no_stream(monkeypatch)
    state = _State()
    hub = hub_mod.get_live_hub()
    hub.turn_started("chat-1", "t1")
    sess = hub.get("chat-1")
    assert sess is not None
    sess.goes_on = lambda: True
    first = (await _run(state, _CDP))["ask_id"]
    state._agent_asks[first]["deadline"] = time.monotonic() + 1  # too little left to join
    hub.ask_ran_out("chat-1", "older", "otp")
    second = (await _run(state, _CDP))["ask_id"]
    await asyncio.sleep(0)
    assert second != first and sess.ask_lapsed is None
    state.resolve_question(second, None, reason="expired")
    await asyncio.sleep(0)
    assert sess.ask_lapsed == {"id": second, "kind": "cdp"}


@pytest.mark.asyncio
async def test_on_the_default_spec_an_upload_waits_on_its_card(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    sup = _Supervisor()
    _install(monkeypatch, sup)
    _no_stream(monkeypatch)
    state = _State()
    (tmp_path / "a.pdf").write_bytes(b"pdf")
    args = {"ref": "e4", "path": str(tmp_path / "a.pdf")}
    answer, _ = await mod.run_browser_op(_SESSION, "upload", sent(args), state=state)
    assert answer["code"] == "needs_approval"
    assert str(tmp_path / "a.pdf") in state.opened[0][0]["question"]
    assert not [h for h, _kw in sup.calls if h == "set_files"]


@pytest.mark.asyncio
async def test_a_repeated_upload_shares_a_card_only_while_each_size_is_the_same(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    sup = _Supervisor()
    _install(monkeypatch, sup)
    _no_stream(monkeypatch)
    state = _State()
    one, two = tmp_path / "one.txt", tmp_path / "two.txt"
    args = {"ref": "e4", "path": [str(one), str(two)], "via": "drop"}
    cards = []
    # The names and the total never change. Each call brings a copy of its own.
    for first, second in ((b"a", b"bb"), (b"aa", b"b"), (b"a", b"bb")):
        one.write_bytes(first)
        two.write_bytes(second)
        answer, _ = await mod.run_browser_op(_SESSION, "upload", sent(args), state=state)
        cards.append(answer["ask_id"])
    assert cards[0] == cards[2] != cards[1] and len(state.opened) == 2


@pytest.mark.asyncio
async def test_any_other_op_runs_with_no_card(monkeypatch: pytest.MonkeyPatch) -> None:
    sup = _Supervisor()
    _install(monkeypatch, sup)
    _no_stream(monkeypatch)
    state = _State()
    answer, _ = await mod.run_browser_op(_SESSION, "snapshot", {}, state=state)
    assert answer["ok"] is True and state.opened == []


# --- a call posted again while its card is open (a retry after a lost reply) ---------


class _SlowSendState(_State):
    """Registers the ask at once, as the coordinator does, then awaits its sockets."""

    async def open_agent_ask(
        self, ask_id: str, slot_key: str, session_key: str, questions: list[dict]
    ) -> int:
        clients = await super().open_agent_ask(ask_id, slot_key, session_key, questions)
        await asyncio.sleep(0)
        return clients


@pytest.mark.asyncio
async def test_a_retried_call_gets_its_open_card_back_and_one_allow_runs_it_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sup = _Supervisor()
    _install(monkeypatch, sup)
    _no_stream(monkeypatch)
    state = _State()
    first = await _run(state, _CDP)
    retry = await _run(state, _CDP)
    assert retry == first and len(state.opened) == 1
    state.answer(first["ask_id"], card.ALLOW)
    assert (await _run(state, _CDP, approval=first["ask_id"]))["ok"] is True
    again = await _run(state, _CDP, approval=retry["ask_id"])
    assert again["code"] == "approval_mismatch" and _raw(sup) == ["cdp"]


@pytest.mark.asyncio
async def test_a_retry_near_the_cards_deadline_gets_a_fresh_card_not_the_expiring_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sup = _Supervisor()
    _install(monkeypatch, sup)
    _no_stream(monkeypatch)
    state = _State()
    first = await _run(state, _CDP)
    expiring = state._agent_asks[first["ask_id"]]
    expiring["deadline"] = time.monotonic() + 10
    retried_at = time.monotonic()
    retry = await _run(state, _CDP)
    assert retry["code"] == "needs_approval" and retry["ask_id"] != first["ask_id"]
    assert expiring["future"].done() and expiring["reason"] == "expired"
    fresh = state._agent_asks[retry["ask_id"]]
    assert fresh["deadline"] >= retried_at + 30 * 60
    state.answer(retry["ask_id"], card.ALLOW)
    assert (await _run(state, _CDP, approval=retry["ask_id"]))["ok"] is True
    assert _raw(sup) == ["cdp"]


@pytest.mark.asyncio
async def test_a_retry_near_the_deadline_keeps_the_old_card_when_no_fresh_one_can_open(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sup = _Supervisor()
    _install(monkeypatch, sup)
    _no_stream(monkeypatch)
    state = _State()
    first = await _run(state, _CDP)
    expiring = state._agent_asks[first["ask_id"]]
    expiring["deadline"] = time.monotonic() + 10
    state.clients = 0
    retry = await _run(state, _CDP)
    assert retry == first and not expiring["future"].done()
    assert len(state._agent_asks) == 1


@pytest.mark.asyncio
async def test_an_allow_on_the_old_card_while_the_fresh_one_opens_runs_the_retry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sup = _Supervisor()
    _install(monkeypatch, sup)
    _no_stream(monkeypatch)
    state = _State()
    first = await _run(state, _CDP)
    expiring = state._agent_asks[first["ask_id"]]
    expiring["deadline"] = time.monotonic() + 10
    state.while_opening = lambda: state.answer(first["ask_id"], card.ALLOW)
    retry = await _run(state, _CDP)
    assert retry == first
    [fresh] = [a for i, a in state._agent_asks.items() if i != first["ask_id"]]
    assert fresh["future"].done() and fresh["reason"] == "withdrawn"
    assert (await _run(state, _CDP, approval=first["ask_id"]))["ok"] is True
    assert _raw(sup) == ["cdp"]


def _withdrawing_state(monkeypatch: pytest.MonkeyPatch) -> _State:
    """A state whose withdraw is the coordinator's own, settling asks as the fake does."""

    def _resolve(st: _State, ask_id: str, answers: Any, *, reason: str | None = None) -> bool:
        return st.resolve_question(ask_id, answers, reason=reason or "")

    monkeypatch.setattr(coordinator, "card_ended", lambda *_a: None)
    monkeypatch.setattr(coordinator.QuestionCoordinator, "resolve", staticmethod(_resolve))
    return _State()


@pytest.mark.asyncio
async def test_an_answer_on_the_fresh_card_wins_over_one_on_the_old_card(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sup = _Supervisor()
    _install(monkeypatch, sup)
    _no_stream(monkeypatch)
    state = _State()
    first = await _run(state, _CDP)
    expiring = state._agent_asks[first["ask_id"]]
    expiring["deadline"] = time.monotonic() + 10
    state.while_opening = lambda: state.answer(first["ask_id"], card.DENY)
    state.after_opening = lambda ask_id: state.answer(ask_id, card.ALLOW)
    retry = await _run(state, _CDP)
    assert retry["code"] == "needs_approval" and retry["ask_id"] != first["ask_id"]
    assert (await _run(state, _CDP, approval=retry["ask_id"]))["ok"] is True
    assert _raw(sup) == ["cdp"]


@pytest.mark.asyncio
async def test_a_card_two_waiting_calls_share_stays_up_when_one_is_cancelled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sup = _Supervisor()
    _install(monkeypatch, sup)
    _no_stream(monkeypatch)
    state = _withdrawing_state(monkeypatch)
    first = await _run(state, _CDP)
    second = await _run(state, _CDP)
    assert second == first
    shared = state._agent_asks[first["ask_id"]]
    assert state.withdraw_agent_ask(first["ask_id"], _SESSION) is True
    assert not shared["future"].done() and first["ask_id"] in state._agent_asks
    state.answer(first["ask_id"], card.ALLOW)
    assert (await _run(state, _CDP, approval=first["ask_id"]))["ok"] is True
    assert _raw(sup) == ["cdp"]


@pytest.mark.asyncio
async def test_an_answer_two_waiting_calls_share_outlives_one_of_them_being_cancelled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sup = _Supervisor()
    _install(monkeypatch, sup)
    _no_stream(monkeypatch)
    state = _withdrawing_state(monkeypatch)
    first = await _run(state, _CDP)
    assert await _run(state, _CDP) == first
    state.answer(first["ask_id"], card.ALLOW)
    assert state.withdraw_agent_ask(first["ask_id"], _SESSION) is True
    assert (await _run(state, _CDP, approval=first["ask_id"]))["ok"] is True
    assert _raw(sup) == ["cdp"]


@pytest.mark.asyncio
async def test_a_retry_whose_old_card_is_withdrawn_while_no_fresh_one_opens_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sup = _Supervisor()
    _install(monkeypatch, sup)
    _no_stream(monkeypatch)
    state = _withdrawing_state(monkeypatch)
    first = await _run(state, _CDP)
    state._agent_asks[first["ask_id"]]["deadline"] = time.monotonic() + 10
    state.clients = 0
    state.while_opening = lambda: state.withdraw_agent_ask(first["ask_id"], _SESSION)
    retry = await _run(state, _CDP)
    assert retry["code"] == "needs_person" and not state._agent_asks
    assert _raw(sup) == []


@pytest.mark.asyncio
async def test_a_card_whose_only_waiting_call_is_cancelled_is_withdrawn(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sup = _Supervisor()
    _install(monkeypatch, sup)
    _no_stream(monkeypatch)
    state = _withdrawing_state(monkeypatch)
    first = await _run(state, _CDP)
    shared = state._agent_asks[first["ask_id"]]
    assert state.withdraw_agent_ask(first["ask_id"], _SESSION) is True
    assert shared["future"].done() and shared["reason"] == "withdrawn"
    assert first["ask_id"] not in state._agent_asks


@pytest.mark.asyncio
async def test_two_posts_of_one_call_at_once_open_one_card(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sup = _Supervisor()
    _install(monkeypatch, sup)
    _no_stream(monkeypatch)

    async def _inline(func: Any, /, *args: Any, **kwargs: Any) -> Any:
        return func(*args, **kwargs)

    # No thread hop before the card opens, so the second post reaches the card while
    # the first one's send is still awaiting its sockets, every run.
    monkeypatch.setattr(card.asyncio, "to_thread", _inline)
    state = _SlowSendState()
    first, second = await asyncio.gather(_run(state, _CDP), _run(state, _CDP))
    assert first["code"] == "needs_approval" and second == first
    assert len(state.opened) == 1 and len(state._agent_asks) == 1


@pytest.mark.asyncio
async def test_another_call_gets_its_own_card_while_the_first_is_open(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sup = _Supervisor()
    _install(monkeypatch, sup)
    _no_stream(monkeypatch)
    state = _State()
    first = await _run(state, _CDP)
    other = await _run(state, {"method": "Runtime.evaluate"})
    assert other["ask_id"] != first["ask_id"] and len(state.opened) == 2
    state.answer(other["ask_id"], card.ALLOW)
    swapped = await _run(state, _CDP, approval=other["ask_id"])
    assert swapped["code"] == "approval_mismatch" and _raw(sup) == []


@pytest.mark.asyncio
async def test_an_answered_card_is_not_handed_to_the_next_post(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sup = _Supervisor()
    _install(monkeypatch, sup)
    _no_stream(monkeypatch)
    state = _State()
    first = await _run(state, _CDP)
    state.answer(first["ask_id"], card.ALLOW)
    second = await _run(state, _CDP)
    assert second["ask_id"] != first["ask_id"] and len(state.opened) == 2


# --- the browser tool's half: park on the card, post again on an answer ---------


def _shim(monkeypatch: pytest.MonkeyPatch, wait_replies: list[dict[str, Any]]) -> list[Any]:
    from kiro_crew import mcp_core
    from kiro_crew.mcp_tools import browser as tool

    posts: list[Any] = []

    def _command(key: str, op: str, args: dict, header: str, timeout: float, approval: str = ""):
        # An upload's post also names the files' copy; its own tests read that.
        posts.append((op, {k: v for k, v in args.items() if k != COPY_ARG}, approval))
        if not approval:
            return 200, {"ok": False, "code": "needs_approval", "ask_id": "a" * 32}
        return 200, {"ok": True, "result": {"ok": True, "result": "[]"}}

    def _post(path: str, body: dict, **_kw: Any) -> Any:
        if path.endswith("/wait"):
            return wait_replies.pop(0)
        return {}

    monkeypatch.setattr(tool, "_post_command", _command)
    monkeypatch.setattr(mcp_core, "_post", _post)
    monkeypatch.setattr(mcp_core, "_resolve_session_key", lambda: _SESSION)
    monkeypatch.setattr(mcp_core, "_vet_browse_governance", lambda _k: "")
    monkeypatch.setattr(mcp_core, "_session_key_header_error", lambda _k: "")
    return posts


def _drive(parked: Any) -> str:
    for _ in range(10):
        text = parked.step()
        if text is not None:
            return text
    raise AssertionError("the parked call never ended")


def test_the_tool_parks_on_the_card_and_posts_again_with_its_answer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew.mcp_tools import browser as tool

    posts = _shim(monkeypatch, [{"status": "pending"}, {"status": "answered"}])
    parked = tool.browser("browser", {"op": "cdp", "args": _CDP})
    assert isinstance(parked, tool._CardWait)
    assert "Error" not in _drive(parked)
    assert posts == [("cdp", _CDP, ""), ("cdp", _CDP, "a" * 32)]


def test_a_card_that_ends_unanswered_posts_nothing_more(monkeypatch: pytest.MonkeyPatch) -> None:
    from kiro_crew.mcp_tools import browser as tool

    posts = _shim(monkeypatch, [{"status": "dismissed"}])
    parked = tool.browser("browser", {"op": "cdp", "args": _CDP})
    assert "not_allowed" in _drive(parked)
    assert posts == [("cdp", _CDP, "")]


@pytest.mark.parametrize(
    ("ending", "where"),
    [("composer", "follows as the next user message"), ("queued", "once this turn ends")],
)
def test_a_reply_in_chat_runs_nothing_and_points_the_agent_at_the_message(
    monkeypatch: pytest.MonkeyPatch, ending: str, where: str
) -> None:
    from kiro_crew.mcp_tools import browser as tool

    posts = _shim(monkeypatch, [{"status": ending}])
    parked = tool.browser("browser", {"op": "upload", "args": {"path": "/x/a.png"}})
    text = _drive(parked)
    assert posts == [("upload", {"path": "/x/a.png"}, "")]
    assert "replied in chat" in text and where in text and "not_allowed" not in text


_WORDS = "yes, and don't ask me again for this site"


@pytest.mark.asyncio
async def test_words_typed_on_the_card_run_nothing_and_come_back_as_words(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sup = _Supervisor()
    _install(monkeypatch, sup)
    _no_stream(monkeypatch)
    state = _State()
    opened = await _run(state, _CDP)
    state.answer(opened["ask_id"], _WORDS)
    typed = await _run(state, _CDP, approval=opened["ask_id"])
    assert typed["code"] == "typed_answer" and typed["answer"] == _WORDS and _raw(sup) == []
    # The answer is spent like any other: a second post runs nothing either.
    again = await _run(state, _CDP, approval=opened["ask_id"])
    assert again["code"] == "approval_mismatch" and _raw(sup) == []


def test_the_tool_hands_the_agent_the_typed_words_not_a_deny(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew.mcp_tools import browser as tool

    posts = _shim(monkeypatch, [{"status": "answered"}])
    refusal = {"ok": False, "code": "typed_answer", "error": "typed, not run", "answer": _WORDS}

    def _command(key: str, op: str, args: dict, header: str, timeout: float, approval: str = ""):
        # An upload's post also names the files' copy; its own tests read that.
        posts.append((op, {k: v for k, v in args.items() if k != COPY_ARG}, approval))
        if not approval:
            return 200, {"ok": False, "code": "needs_approval", "ask_id": "a" * 32}
        return 200, refusal

    monkeypatch.setattr(tool, "_post_command", _command)
    text = _drive(tool.browser("browser", {"op": "upload", "args": {"path": "/x/a.png"}}))
    assert posts == [
        ("upload", {"path": "/x/a.png"}, ""),
        ("upload", {"path": "/x/a.png"}, "a" * 32),
    ]
    assert "was not run" in text and json.dumps(_WORDS) in text and "Error" not in text
