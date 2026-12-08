"""A question card whose text redaction lengthened can still be answered.

``validate_ask_user_question`` cuts a question at ``_ASK_MAX_QUESTION_LEN``
characters, and the redaction pass that runs after it can make the text longer
(``token=abc`` becomes ``token=[REDACTED: credential]``). The dashboard keys
its answer by the card's own question text, so the answer route must accept
that key: refusing it leaves a card that no Submit can ever answer.
"""

from __future__ import annotations

import asyncio
import json
from unittest.mock import MagicMock

import pytest

from kiro_crew.dashboard.state import DashboardState
from kiro_crew.validation import _ASK_MAX_QUESTION_LEN, validate_ask_user_question

SK = "dashboard:chat-1"


class _Slot:
    def __init__(self) -> None:
        self._question_pending: dict = {}


def _state() -> DashboardState:
    st = DashboardState.__new__(DashboardState)
    st._pending_questions = {}
    st._question_futures = {}
    st._agent_asks = {}
    st._slots = {"chat-1": _Slot()}
    st.push_slots_update = MagicMock()  # type: ignore[method-assign]
    st.notify_dashboard_card = MagicMock()  # type: ignore[method-assign]
    st.broadcast_ws_owners = lambda kind, payload: None  # type: ignore[assignment]
    st.broadcast_ws = lambda kind, payload: None  # type: ignore[assignment]

    async def _deliver(kind, payload):  # one dashboard window is open
        return 1

    st.deliver_ws_owners = _deliver  # type: ignore[assignment]
    st._log = MagicMock()
    return st


def _owner_request(st: DashboardState, ask_id: str, body: dict) -> MagicMock:
    request = MagicMock()
    request.app = {"state": st}
    claims = {"app": "", "user": "local-app"}
    request.__contains__.side_effect = lambda k: k in claims
    request.__getitem__.side_effect = lambda k: claims[k]
    request.get = lambda k, d="": claims.get(k, d)
    request.match_info = {"ask_id": ask_id}

    async def _json() -> dict:
        return body

    request.json = _json
    return request


# A Bot's long question (cut to the 500-character limit) that quotes a config
# line with a short credential in it.
_LONG_QUESTION = (
    "The staging deploy reads its settings from https://config.example.com/app?token=abc "
    "and fails on start. " + "Context: " + "the service logs a timeout talking to the cache. " * 12
)


@pytest.mark.asyncio
async def test_a_card_whose_question_redaction_lengthened_can_be_answered() -> None:
    from kiro_crew.dashboard.handlers.ask_question import api_ask_question_answer
    from kiro_crew.dashboard.interaction_coordinator import QuestionCoordinator
    from kiro_crew.mcp_tools.control import _format_ask_outcome

    st = _state()
    questions = validate_ask_user_question(
        {
            "questions": [
                {
                    "question": _LONG_QUESTION,
                    "header": "DEPLOY",
                    "options": [{"label": "Retry"}, {"label": "Roll back"}],
                }
            ]
        }
    )
    assert len(questions[0]["question"]) == _ASK_MAX_QUESTION_LEN
    ask_id = "a" * 32
    clients = await QuestionCoordinator.open_agent_ask(st, ask_id, "chat-1", SK, questions)
    assert clients == 1
    try:
        # What the dashboard renders, and so the key its Submit sends.
        card_question = st._pending_questions[ask_id]["questions"][0]["question"]
        assert len(card_question) > _ASK_MAX_QUESTION_LEN

        resp = await api_ask_question_answer(
            _owner_request(st, ask_id, {"answers": {card_question: "Roll back"}})
        )
        body = json.loads(resp.body)
        assert resp.status == 200, f"the card's own question was refused as an answer key: {body}"

        outcome = await QuestionCoordinator.wait_agent_ask(st, ask_id, SK, 30)
        assert outcome is not None and outcome["status"] == "answered"
        assert '"Roll back"' in _format_ask_outcome(outcome)
        assert ask_id not in st._slots["chat-1"]._question_pending
    finally:
        watcher = (st._agent_asks.get(ask_id) or {}).get("watcher")
        if watcher is not None:
            watcher.cancel()
            await asyncio.gather(watcher, return_exceptions=True)


@pytest.mark.asyncio
async def test_a_key_that_is_not_one_of_the_cards_questions_is_still_bounded() -> None:
    from kiro_crew.dashboard.handlers.ask_question import api_ask_question_answer
    from kiro_crew.dashboard.interaction_coordinator import QuestionCoordinator

    st = _state()
    questions = validate_ask_user_question(
        {"questions": [{"question": "Which one?", "options": [{"label": "A"}, {"label": "B"}]}]}
    )
    ask_id = "b" * 32
    await QuestionCoordinator.open_agent_ask(st, ask_id, "chat-1", SK, questions)
    try:
        resp = await api_ask_question_answer(
            _owner_request(st, ask_id, {"answers": {"q" * (_ASK_MAX_QUESTION_LEN + 1): "A"}})
        )
        assert resp.status == 400
        assert json.loads(resp.body)["code"] == "question_key_too_long"
        assert ask_id in st._pending_questions
    finally:
        watcher = st._agent_asks[ask_id]["watcher"]
        QuestionCoordinator.withdraw_agent_ask(st, ask_id, SK)
        watcher.cancel()
        await asyncio.gather(watcher, return_exceptions=True)
