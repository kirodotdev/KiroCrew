"""A Bot's ``"multiSelect": "false"`` opens a pick-one card, not a pick-several one.

Some runtimes send a boolean tool argument as its text. ``bool("false")`` is
``True``, so read with ``bool(...)`` alone the text ``"false"`` would turn a
single-choice question into a multi-select card: the person could tick several
options and the Bot, which asked for one, would get ``"A, B"`` back. The text
``"false"`` is the one value whose reading differs from ``bool(...)``; every other
flag value, and which payloads the validator accepts or refuses, stays as
``bool(...)`` reads it.
"""

from __future__ import annotations

import copy
import time

import pytest

import kiro_crew.mcp_core as mcp_core
from kiro_crew.mcp_core import _call_tool_inner
from kiro_crew.mcp_shared import DeferredTool, drive_deferred
from kiro_crew.mcp_tools import control
from kiro_crew.validation import ValidationError, format_ask_answers, validate_ask_user_question

SK = "dashboard:chat-1"
OPTS = [{"label": "Postgres"}, {"label": "SQLite"}, {"label": "MySQL"}]
_ABSENT = object()


def _payload(*flags):
    questions = []
    for i, flag in enumerate(flags):
        q = {"question": f"Question {i}?", "options": OPTS}
        if flag is not _ABSENT:
            q["multiSelect"] = flag
        questions.append(q)
    return {"questions": questions}


def _multi_count(card: list[dict]) -> int:
    return sum(1 for q in card if q["multiSelect"] is True)


def test_text_false_opens_single_choice_card():
    card = validate_ask_user_question(_payload("false", "false", False))
    assert _multi_count(card) == 0
    assert all(q["multiSelect"] is False for q in card)


@pytest.mark.parametrize(
    ("flag", "multi"),
    [
        (True, True),
        (False, False),
        (_ABSENT, False),
        (None, False),
        ("true", True),
        ("yes", True),
        ("False", True),
        ("", False),
        (1, True),
        (0, False),
    ],
)
def test_other_flag_kinds_read_as_bool_reads_them(flag, multi):
    card = validate_ask_user_question(_payload(flag))
    assert card[0]["multiSelect"] is multi
    if flag is not _ABSENT:
        assert multi is bool(flag)


def _person_answers(card: list[dict]) -> dict[str, str]:
    """The answers the card sends when the person picks all it allows of the first two options."""
    answers = {}
    for q in card:
        labels = [o["label"] for o in q["options"]]
        answers[q["question"]] = ", ".join(labels[:2]) if q["multiSelect"] else labels[0]
    return answers


def test_tool_result_for_text_false_is_one_pick():
    payload = {
        "questions": [{"question": "Which database?", "options": OPTS, "multiSelect": "false"}]
    }
    card = validate_ask_user_question(payload)
    result = format_ask_answers(_person_answers(card).items())
    assert result.splitlines()[1:] == ['"Which database?" -> "Postgres"']


def _with_bool_flags(payload: object) -> object:
    """*payload* with every question's flag replaced by ``bool(flag)``.

    A flag that is already a real boolean reads the same under ``bool(...)`` and under
    the validator, so validating this copy gives what a ``bool(...)`` reading of the
    original gives, refusals and their text included.
    """
    out = copy.deepcopy(payload)
    questions = out.get("questions") if isinstance(out, dict) else None
    if isinstance(questions, list):
        for q in questions:
            if isinstance(q, dict) and "multiSelect" in q:
                q["multiSelect"] = bool(q["multiSelect"])
    return out


def _outcome(payload: object):
    try:
        return ("accepted", validate_ask_user_question(payload))
    except ValidationError as exc:
        return ("refused", str(exc))


_FLAGS = ["false", "true", False, True, None, "", "yes", 0, 1]
_PAYLOADS = [pytest.param(_payload(flag), id=f"one-{flag!r}") for flag in _FLAGS] + [
    pytest.param(_payload("false", True, _ABSENT, "false"), id="four-mixed"),
    pytest.param(_payload("false", "true", "false", "true", "false"), id="five-cut-to-four"),
    pytest.param("not an object", id="not-object"),
    pytest.param({"questions": []}, id="empty-list"),
    pytest.param({"questions": "x", "multiSelect": "false"}, id="questions-not-list"),
    pytest.param(
        {
            "questions": [
                {
                    "question": "Q?",
                    "options": [{"label": "A"}, {"label": " a "}],
                    "multiSelect": "false",
                }
            ]
        },
        id="duplicate-labels",
    ),
    pytest.param(
        {
            "questions": [
                {"question": "Q?", "options": OPTS, "multiSelect": "false"},
                {"question": " q? ", "options": OPTS, "multiSelect": "true"},
            ]
        },
        id="duplicate-questions",
    ),
    pytest.param(
        {"questions": [{"question": "Q?", "options": ["A", "B"], "multiSelect": "false"}]},
        id="bare-string-options",
    ),
    pytest.param(
        {
            "questions": [
                {"question": "", "options": OPTS, "multiSelect": "false"},
                {"question": "Kept?", "options": OPTS, "multiSelect": "false"},
                {"question": "No options?", "multiSelect": "false"},
            ]
        },
        id="skipped-questions",
    ),
]


@pytest.mark.parametrize("payload", _PAYLOADS)
def test_only_the_text_false_flag_reads_differently_from_bool(payload):
    kind, got = _outcome(payload)
    base_kind, base = _outcome(_with_bool_flags(payload))
    assert kind == base_kind
    if kind == "refused":
        assert got == base
        return
    assert len(got) == len(base)
    raw = {
        q["question"]: q.get("multiSelect")
        for q in payload["questions"]
        if isinstance(q, dict) and isinstance(q.get("question"), str)
    }
    for card_q, base_q in zip(got, base):
        assert {k: v for k, v in card_q.items() if k != "multiSelect"} == {
            k: v for k, v in base_q.items() if k != "multiSelect"
        }
        if raw.get(card_q["question"]) == "false":
            assert (base_q["multiSelect"], card_q["multiSelect"]) == (True, False)
        else:
            assert card_q["multiSelect"] is base_q["multiSelect"]


class _Gateway:
    """Records the open POST and answers it as a card nobody could see."""

    def __init__(self):
        self.opened: list[dict] = []

    def __call__(self, path, body=None, *, timeout=30, session_key=None):
        if path == "/api/agent-ask/open":
            self.opened.append(body or {})
            return {"clients": 0}
        return {}


class _Time:
    def __getattr__(self, name):
        if name == "sleep":
            return lambda _s: None
        return getattr(time, name)


def test_tool_sends_single_choice_card_for_text_false(monkeypatch):
    gw = _Gateway()
    monkeypatch.setattr(mcp_core, "_resolve_session_key_strict", lambda: SK)
    monkeypatch.setattr(control, "has_dashboard_surface", lambda sk: True)
    monkeypatch.setattr(mcp_core, "time", _Time())
    monkeypatch.setattr(mcp_core, "_post", gw)
    result = _call_tool_inner("ask_question", _payload("false", True))
    if isinstance(result, DeferredTool):
        result = drive_deferred(result, clock=mcp_core.time)
    assert len(gw.opened) == 1
    sent = gw.opened[0]["questions"]
    assert [q["multiSelect"] for q in sent] == [False, True]
