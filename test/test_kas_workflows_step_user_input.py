"""Step questions over Kiro Agent's ``_kiro/userInput`` reach the person."""

from __future__ import annotations

import pytest
from kas_workflow_helpers import ChatProvider, driven, make_router, parallel_state
from test_refusal_gates_flagged_url import FLAGGED_URL

from kiro_crew.acp import elicitation as el
from kiro_crew.kas_workflows.router import KasWorkflowError
from kiro_crew.testing.synthetic_credentials import github_classic

UI = "_kiro/userInput"
#: KAS reads any reply but ``answered`` with text as "move on", which is yes.
_DECLINED = {"action": "answered", "answer": el.USER_INPUT_DECLINED_ANSWER}
_NO_PERSON = {"action": "answered", "answer": el.USER_INPUT_NO_PERSON_ANSWER}

_RICH = {
    "sessionId": "sa",
    "toolCallId": "tc-9",
    "question": "Which database?",
    "options": [
        {"title": "Postgres", "recommended": True, "subOptions": [{"title": "PostGIS"}]},
        {"title": "MySQL", "description": "the old one"},
    ],
}


async def _held(router, params=_RICH):
    from kiro_crew.testing.wait import async_wait_until

    rt = driven(router, parallel_state())
    router.note_chat_session(
        "chat-1",
        ChatProvider(rt),
        mode=lambda _: ("trust", "trust"),
        identity=lambda: ("", "", "dashboard:chat-1"),
    )
    router._step_runtime["sa"] = router._run_runtime["w1"]
    sink = router.sink_for(rt)
    assert sink.claims_step_request("sa", UI)
    sink.on_step_request(11, "sa", UI, params)
    await async_wait_until(lambda: router.questions())
    return rt


@pytest.mark.asyncio
async def test_a_user_input_step_question_is_held_with_its_rich_options():
    router = make_router(audit=lambda **_k: None)
    rt = await _held(router)
    await router.recheck_pending({"chat-1"})
    assert rt.responses == [], "no mode answers a question"
    (held,) = router.questions()
    (item,) = held["questions"]
    assert item["options"][0] == {
        "label": "Postgres",
        "recommended": True,
        "subOptions": [{"label": "PostGIS"}],
    }
    assert item["options"][1] == {"label": "MySQL", "description": "the old one"}


@pytest.mark.asyncio
async def test_a_held_question_makes_its_run_need_the_persons_answer_until_answered():
    # Given: a running run whose step's question the router holds for a person,
    # with no attention entry from Kiro Agent for it
    router = make_router(audit=lambda **_k: None)
    rt = await _held(router)

    # When: the run's row is read
    row = router.run_row("w1")

    # Then: it needs the person's answer until the question is answered
    assert row is not None and row["attention"] == []
    assert (row["controls"]["needsAttention"], row["controls"]["attentionKind"]) == (
        True,
        "input",
    )
    await router.answer_question(router.questions()[0]["key"], {"tc-9": ["MySQL"]})
    assert rt.responses, "the answer went back on the question's request"
    after = router.run_row("w1")
    assert after is not None and after["controls"]["needsAttention"] is False


#: The ``session_info_update`` Kiro Agent sends step session ``sa`` when its turn stops.
_TURN_END = {
    "sessionId": "sa",
    "update": {
        "sessionUpdate": "session_info_update",
        "_meta": {"kiro": {"kind": "turn_end", "stopReason": "cancelled"}},
    },
}


@pytest.mark.asyncio
async def test_a_held_question_ends_with_its_steps_turn():
    from kiro_crew.testing.wait import async_wait_until

    # Given: a step's question the router holds for a person
    router = make_router(audit=lambda **_k: None)
    rt = await _held(router)
    key = router.questions()[0]["key"]

    # When: a pause or a Stop cuts the step's turn and Kiro Agent reports it over
    router.sink_for(rt).on_watched_notification("session/update", _TURN_END)

    # Then: the question goes at once and is answered as no person could answer, once
    assert router.questions() == []
    with pytest.raises(KasWorkflowError, match="no longer waiting"):
        await router.answer_question(key, {"tc-9": ["MySQL"]})
    await async_wait_until(lambda: rt.responses)
    assert rt.responses == [(11, _NO_PERSON)]


@pytest.mark.asyncio
async def test_a_question_read_as_its_steps_turn_ends_is_answered_once_and_never_held():
    from kiro_crew.testing.wait import async_wait_until

    # Given: a running run whose step may ask the person a question
    audited: list[dict] = []
    router = make_router(audit=lambda **fields: audited.append(fields))
    rt = driven(router, parallel_state())
    router.note_chat_session(
        "chat-1",
        ChatProvider(rt),
        mode=lambda _: ("trust", "trust"),
        identity=lambda: ("", "", "dashboard:chat-1"),
    )
    router._step_runtime["sa"] = router._run_runtime["w1"]
    sink = router.sink_for(rt)

    # When: the step's question is read and Kiro Agent ends the step's turn before it is admitted
    sink.on_step_request(12, "sa", UI, _RICH)
    sink.on_watched_notification("session/update", _TURN_END)
    await async_wait_until(lambda: not router._tasks and rt.responses)

    # Then: it is answered once as no person could answer, with one log row, and never held
    assert router.questions() == []
    assert rt.responses == [(12, _NO_PERSON)]
    assert [(e["outcome"], e["metadata"]["reason"]) for e in audited] == [
        ("rejected_on_cancel", "turn_ended")
    ]


@pytest.mark.asyncio
async def test_answering_it_sends_kas_answer_text():
    router = make_router(audit=lambda **_k: None)
    rt = await _held(router)
    key = router.questions()[0]["key"]
    with pytest.raises(KasWorkflowError, match="not offered"):
        await router.answer_question(key, {"tc-9": ["Postgres", "Nope"]})
    await router.answer_question(key, {"tc-9": ["Postgres", "PostGIS"]})
    assert rt.responses == [(11, {"action": "answered", "answer": "Postgres [PostGIS]"})]


@pytest.mark.asyncio
async def test_dismissing_it_tells_kas_the_person_declined():
    router = make_router(audit=lambda **_k: None)
    rt = await _held(router)
    await router.answer_question(router.questions()[0]["key"], None, dismiss=True)
    assert rt.responses == [(11, _DECLINED)]


@pytest.mark.asyncio
async def test_a_free_form_step_question_reaches_the_person():
    router = make_router(audit=lambda **_k: None)
    rt = await _held(router, {**_RICH, "options": []})
    (held,) = router.questions()
    assert held["questions"][0]["freeText"] is True
    await router.answer_question(held["key"], {"tc-9": "SQLite, please"})
    assert rt.responses == [(11, {"action": "answered", "answer": "SQLite, please"})]


@pytest.mark.asyncio
async def test_a_stopped_step_withdraws_it_in_its_own_shape():
    router = make_router(audit=lambda **_k: None)
    rt = await _held(router)
    router._mark_stopped("sa")
    await router._withdraw_session_asks("sa")
    assert rt.responses == [(11, _NO_PERSON)]


@pytest.mark.asyncio
async def test_a_question_for_no_known_step_says_no_person_saw_it():
    from kiro_crew.testing.wait import async_wait_until

    router = make_router(audit=lambda **_k: None)
    rt = driven(router, parallel_state())
    from kiro_crew.kas_workflows import router_answers

    claim = router_answers._register(router, router._run_runtime["w1"], 12, "nobody", UI)
    await router._admit(claim, _RICH)
    await async_wait_until(lambda: rt.responses)
    assert rt.responses == [(12, _NO_PERSON)]


def _ready(router):
    """A driven run whose chat reads step questions (``_held`` without the ask)."""
    rt = driven(router, parallel_state())
    router.note_chat_session(
        "chat-1",
        ChatProvider(rt),
        mode=lambda _: ("trust", "trust"),
        identity=lambda: ("", "", "dashboard:chat-1"),
    )
    router._step_runtime["sa"] = router._run_runtime["w1"]
    return rt, router.sink_for(rt)


async def _ask_too_long(router, _mp):
    rt, sink = _ready(router)
    sink.on_step_request("x" * 300, "sa", UI, _RICH)
    return rt


async def _ask_unowned(router, _mp):
    from kiro_crew.kas_workflows import router_answers

    rt, _sink = _ready(router)
    claim = router_answers._register(router, router._run_runtime["w1"], 12, "nobody", UI)
    await router._admit(claim, _RICH)
    return rt


async def _ask_queue_full(router, _mp):
    rt, sink = _ready(router)
    router._max_pending = 0
    sink.on_step_request(13, "sa", UI, _RICH)
    return rt


async def _ask_unbuildable(router, monkeypatch):
    # A legacy-bridge question its builder cannot turn into a card (forced here:
    # admission already drops the options it would refuse).
    from kas_workflow_helpers import question_request

    from kiro_crew.kas_workflows import asks

    rt, sink = _ready(router)
    monkeypatch.setattr(asks, "question_from_request", lambda *_a, **_k: None)
    sink.on_step_request(14, "sa", "session/request_permission", question_request())
    return rt


async def _person_dismisses(router, _mp):
    rt = await _held(router)
    await router.answer_question(router.questions()[0]["key"], None, dismiss=True)
    return rt


async def _person_answers(router, _mp):
    rt = await _held(router)
    await router.answer_question(router.questions()[0]["key"], {"tc-9": ["MySQL"]})
    return rt


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "decide, outcome, reason",
    [
        (_ask_too_long, "decline", "request id too long"),
        (_ask_unowned, "decline", "no run owns this step"),
        (_ask_queue_full, "decline", "too many asks waiting"),
        (_ask_unbuildable, "decline", "no usable question"),
        (_person_dismisses, "decline", "person"),
        (_person_answers, "accept", "person"),
    ],
    ids=["too-long-id", "no-owner", "queue-full", "unbuildable", "dismissed", "answered"],
)
async def test_every_step_question_decision_writes_one_security_log_row(
    decide, outcome, reason, monkeypatch
):
    from kiro_crew.testing.wait import async_wait_until

    audits: list[dict] = []
    router = make_router(audit=lambda **kw: audits.append(kw))
    rt = await decide(router, monkeypatch)
    await async_wait_until(lambda: rt.responses and not router._tasks)
    assert len(rt.responses) == 1, "one answer"
    [row] = audits
    assert (row["tool_name"], row["outcome"], row["metadata"]["reason"]) == (
        "mcp_elicitation",
        outcome,
        reason,
    )
    assert len(row["request_id"]) <= 71, "the id is logged in its safe shape"


# ── A question offering an answer the display redaction would change ──
#
# What the person would pick is then not what goes back to Kiro Agent as their
# answer. The chat's own question path never puts such a question to a person
# (``dashboard/chat_turn/elicitation_prompt.py``), and a step's question is refused
# the same way: the step's model reads main's no-person sentence, one ``tainted_value``
# row is written, and nothing is held or announced. A credential in the question's
# text or an option's description is still shown redacted, as the chat shows it.

_SECRET = github_classic(seed=114)
_BRIDGE = "session/request_permission"


def _bell(router) -> list[str]:
    """The titles of the bell notes the router writes from now on."""
    from kiro_crew.kas_workflows.router_base import DashboardHooks

    notes: list[str] = []
    router.set_dashboard_hooks(
        DashboardHooks(notify=lambda _key, _slot, title, _body, _meta: notes.append(title))
    )
    return notes


async def _asked(router, method: str, params: dict):
    """The step asks *params* over *method*; returns once it is answered or held."""
    from kiro_crew.testing.wait import async_wait_until

    rt, sink = _ready(router)
    sink.on_step_request(21, "sa", method, params)
    await async_wait_until(lambda: (rt.responses or router.questions()) and not router._tasks)
    return rt


def _with_option(**option) -> dict:
    return {**_RICH, "options": [*_RICH["options"], option]}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "params",
    [
        _with_option(title=f"Push with the token {_SECRET}"),
        _with_option(title="Push", subOptions=[{"title": f"with {_SECRET}"}]),
        _with_option(title=f"Send it to {FLAGGED_URL}"),
    ],
    ids=["option-title", "sub-option-title", "flagged-url"],
)
async def test_a_user_input_question_with_an_answer_redaction_changes_is_refused_unasked(params):
    # Given: a step whose question offers an answer the display redaction would change
    audits: list[dict] = []
    router = make_router(audit=lambda **kw: audits.append(kw))
    notes = _bell(router)

    # When: the step asks it
    rt = await _asked(router, UI, params)

    # Then: nobody is asked, the model reads that no person could answer, and one
    # tainted_value row is written
    assert router.questions() == [] and notes == []
    assert rt.responses == [(21, _NO_PERSON)]
    assert [(a["tool_name"], a["outcome"], a["metadata"]["reason"]) for a in audits] == [
        ("mcp_elicitation", "decline", "tainted_value")
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "option",
    [{"name": f"MySQL with {_SECRET}"}, {"name": "", "optionId": _SECRET}],
    ids=["name", "id-shown-for-no-name"],
)
async def test_a_bridge_question_with_an_option_label_redaction_changes_is_refused_unasked(option):
    from kas_workflow_helpers import question_request

    # Given: a step's question on the permission bridge, one option shown as a credential
    audits: list[dict] = []
    router = make_router(audit=lambda **kw: audits.append(kw))
    notes = _bell(router)
    params = question_request()
    params["options"][1].update(option)

    # When: the step asks it
    rt = await _asked(router, _BRIDGE, params)

    # Then: nobody is asked, Kiro Agent gets the bridge's no-answer reply, and one row
    assert router.questions() == [] and notes == []
    assert rt.responses == [(21, {"outcome": {"outcome": "cancelled"}})]
    assert [(a["outcome"], a["metadata"]["reason"]) for a in audits] == [
        ("decline", "tainted_value")
    ]


@pytest.mark.asyncio
async def test_a_question_whose_text_or_description_holds_a_credential_is_held_redacted():
    # Given: a step's question whose text and one option's description hold a credential
    router = make_router(audit=lambda **_k: None)
    notes = _bell(router)
    params = {
        **_RICH,
        "question": f"Which database for {_SECRET}?",
        "options": [{"title": "Postgres", "description": f"uses {_SECRET}"}, {"title": "MySQL"}],
    }

    # When: the step asks it
    rt = await _asked(router, UI, params)

    # Then: it is held and announced, with the credential shown redacted
    (held,) = router.questions()
    assert rt.responses == [] and len(notes) == 1
    assert _SECRET not in str(held)
    assert [o["label"] for o in held["questions"][0]["options"]] == ["Postgres", "MySQL"]


@pytest.mark.asyncio
async def test_a_bridge_question_shows_a_repeated_answer_once_and_sends_the_first():
    from kas_workflow_helpers import question_request

    # Given: a step's bridge question whose two options carry the same name
    router = make_router(audit=lambda **_k: None)
    params = question_request()
    params["options"][1]["name"] = "Postgres"
    rt = await _asked(router, _BRIDGE, params)

    # When: the person picks that answer
    (held,) = router.questions()
    await router.answer_question(held["key"], {"tc-9": ["Postgres"]})

    # Then: the answer was shown once, and the option it names went back
    assert [o["label"] for o in held["questions"][0]["options"]] == ["Postgres"]
    assert rt.responses == [(21, {"outcome": {"outcome": "selected", "optionId": "pg"}})]


@pytest.mark.asyncio
async def test_a_request_replayed_while_still_open_is_decided_once():
    from kiro_crew.testing.wait import async_wait_until

    audits: list[dict] = []
    router = make_router(audit=lambda **kw: audits.append(kw))
    rt, sink = _ready(router)
    sink.on_step_request("x" * 300, "sa", UI, _RICH)
    assert sink.on_step_request("x" * 300, "sa", UI, _RICH) is None, "a replay, not a new ask"
    await async_wait_until(lambda: rt.responses and not router._tasks)
    assert len(rt.responses) == 1 and len(audits) == 1, "one decision, one row, one answer"
