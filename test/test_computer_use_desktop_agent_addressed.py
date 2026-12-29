"""``voice.addressed``: the desktop agent's addressee check and its route.

The hands-free session hears what is said near the Mac, so nothing but a sure answer
is an ``act`` or a ``reply``. An answer under its bar is ``none``. No consent, a provider
too slow for the realtime wait, no answer and a failure are ``unjudged``: no decision
model said anything about the utterance. The utterance itself is never logged, and the
route audits only its refusals.
"""

from __future__ import annotations

import asyncio
import json
import logging
from types import SimpleNamespace
from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from kiro_crew.computer_use.desktop_agent import addressed
from kiro_crew.computer_use.desktop_agent.addressed import (
    ADDRESSED_ACT_P_MIN,
    ADDRESSED_REPLY_P_MIN,
    REALTIME_LATENCY_MS,
)
from kiro_crew.dashboard.handlers import computer_use_desktop_agent as mod
from kiro_crew.decisions import gate
from kiro_crew.decisions.provider import Capabilities
from kiro_crew.decisions.types import Answer, Choice

OWNER = "owner-subject"
PATH = f"{mod.PATH}/addressed"
SPOKEN = "could you two please keep it down a little"


def _caps(latency_ms: Any) -> Capabilities:
    return Capabilities(max_in_flight=1, latency_ms=latency_ms)


def _answers(value: object, p: object) -> dict[str, Answer]:
    return {addressed.QUESTION_ID: Answer(addressed.QUESTION_ID, value, p)}  # type: ignore[arg-type]


# ── the question and what it is asked about ────────────────────────────────────


def test_one_choice_over_the_three_answers() -> None:
    (question,) = addressed.questions()
    assert isinstance(question, Choice)
    assert question.id == addressed.QUESTION_ID
    assert list(question.options) == ["act", "reply", "none"]


def test_an_ask_about_kiro_crew_sessions_is_routed_to_the_assistant() -> None:
    # The decision model's half of the routing rule: a report on the person's sessions
    # is answered (reply) and a request to be taken to one is acted on (act), so both
    # reach the desktop agent, whose session tools answer them.
    (question,) = addressed.questions()
    assert "Kiro Crew sessions" in question.prompt
    assert "a question about them is reply" in question.prompt
    assert "a request to be taken to one is act" in question.prompt


def test_the_point_is_a_shipped_point_on_its_own_strict_scope() -> None:
    assert addressed.POINT in gate.DECISION_POINT_NAMES
    assert gate.POINT_SCOPE_KEYS[addressed.POINT] == "desktop_text"


def test_every_text_is_clipped_to_the_limit() -> None:
    state = addressed.request_state(
        "a" * 50, last_line="b" * 50, spoke_recently=True, front_app="c" * 50, text_limit=7
    )
    assert state == {
        "utterance": "a" * 7,
        "assistant_last_line": "b" * 7,
        "assistant_spoke_in_last_8_seconds": True,
        "front_app": "c" * 7,
    }


@pytest.mark.parametrize("value", [1, "yes", None, 0])
def test_only_a_literal_true_says_the_agent_spoke(value: Any) -> None:
    state = addressed.request_state(
        "hi", last_line="", spoke_recently=value, front_app="", text_limit=10
    )
    assert state["assistant_spoke_in_last_8_seconds"] is False


# ── the provider must declare realtime speed ───────────────────────────────────


@pytest.mark.parametrize(
    ("caps", "ok"),
    [
        (None, False),
        (SimpleNamespace(), False),
        (_caps(True), False),
        (_caps(250.0), False),
        (_caps("250"), False),
        (_caps(REALTIME_LATENCY_MS + 1), False),
        (_caps(REALTIME_LATENCY_MS), True),
        (_caps(40), True),
    ],
)
def test_only_a_declared_realtime_provider_qualifies(caps: Any, ok: bool) -> None:
    assert addressed.qualifies(caps) is ok


# ── the thresholds ─────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("answers", "expected"),
    [
        (None, "none"),
        ({}, "none"),
        ("act", "none"),
        (_answers("act", ADDRESSED_ACT_P_MIN), "act"),
        (_answers("act", ADDRESSED_ACT_P_MIN - 0.01), "none"),
        (_answers("reply", ADDRESSED_REPLY_P_MIN), "reply"),
        (_answers("reply", ADDRESSED_REPLY_P_MIN - 0.01), "none"),
        (_answers("none", 0.99), "none"),
        (_answers("open the door", 0.99), "none"),
        (_answers("act", True), "none"),
        (_answers("act", "0.99"), "none"),
        (_answers("act", None), "none"),
    ],
)
def test_an_answer_is_taken_only_above_its_bar(answers: Any, expected: str) -> None:
    assert addressed.answer_from(answers) == expected


def test_acting_needs_more_certainty_than_replying() -> None:
    """A wrong act moves the person's desktop; a wrong reply only speaks."""
    assert ADDRESSED_ACT_P_MIN > ADDRESSED_REPLY_P_MIN
    p = (ADDRESSED_ACT_P_MIN + ADDRESSED_REPLY_P_MIN) / 2
    assert addressed.answer_from(_answers("reply", p)) == "reply"
    assert addressed.answer_from(_answers("act", p)) == "none"


# ── judge fails closed ─────────────────────────────────────────────────────────


class _Gate:
    """``gate.capabilities`` and ``gate.decide`` as the judge reaches them."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, *, caps: Any = None) -> None:
        self.caps = caps if caps is not None else _caps(REALTIME_LATENCY_MS)
        self.calls: list[tuple[tuple[Any, ...], dict[str, Any]]] = []
        self.result: Any = _answers("act", 0.99)
        self.raises: BaseException | None = None
        monkeypatch.setattr(gate, "capabilities", lambda *_a, **_k: self.caps)
        monkeypatch.setattr(gate, "decide", self._decide)

    async def _decide(self, *args: Any, **kwargs: Any) -> Any:
        self.calls.append((args, kwargs))
        if self.raises is not None:
            raise self.raises
        return self.result


async def _judge(text: str = SPOKEN, **kwargs: Any) -> str:
    kwargs.setdefault("text_limit", 4000)
    return await addressed.judge(text, **kwargs)


@pytest.mark.asyncio
async def test_a_confident_act_is_acted_on(monkeypatch) -> None:
    _Gate(monkeypatch)
    assert await _judge() == "act"


@pytest.mark.asyncio
async def test_the_decide_call_carries_the_point_the_wait_and_the_clipped_state(
    monkeypatch,
) -> None:
    fake = _Gate(monkeypatch)
    await _judge(
        "x" * 30,
        last_line="y" * 30,
        spoke_recently=True,
        front_app="Notes",
        session_key="",
        text_limit=5,
    )
    ((args, kwargs),) = fake.calls
    point, state, questions = args
    assert point == addressed.POINT
    assert state["utterance"] == "xxxxx"
    assert state["assistant_last_line"] == "yyyyy"
    assert state["front_app"] == "Notes"
    assert [q.id for q in questions] == [addressed.QUESTION_ID]
    assert kwargs["max_wait_s"] == REALTIME_LATENCY_MS / 1000
    # No chat yet: no session key rather than an empty one, which would hash.
    assert kwargs["session_key"] is None


@pytest.mark.asyncio
async def test_the_session_key_is_passed_when_there_is_a_chat(monkeypatch) -> None:
    fake = _Gate(monkeypatch)
    await _judge(session_key="dashboard:chat-1")
    assert fake.calls[0][1]["session_key"] == "dashboard:chat-1"


@pytest.mark.asyncio
@pytest.mark.parametrize("text", ["", "   ", "\n\t"])
async def test_a_blank_utterance_is_none_and_asks_nothing(monkeypatch, text: str) -> None:
    fake = _Gate(monkeypatch)
    assert await _judge(text) == "none"
    assert fake.calls == []


@pytest.mark.asyncio
async def test_a_slow_provider_is_unjudged_and_is_never_asked(monkeypatch) -> None:
    fake = _Gate(monkeypatch, caps=_caps(REALTIME_LATENCY_MS * 4))
    assert await _judge() == "unjudged"
    assert await _judge(_straddling()) == "none", "a credential waits for a press"
    assert fake.calls == []


@pytest.mark.asyncio
async def test_no_answer_is_unjudged(monkeypatch) -> None:
    """``decide`` answers ``None`` for no consent, a missed wait and every refusal."""
    fake = _Gate(monkeypatch)
    fake.result = None
    assert await _judge() == "unjudged"


@pytest.mark.asyncio
async def test_a_failure_is_unjudged_and_logs_no_word_of_the_utterance(monkeypatch, caplog) -> None:
    fake = _Gate(monkeypatch)
    fake.raises = RuntimeError(f"provider echoed: {SPOKEN}")
    with caplog.at_level(logging.DEBUG, logger=addressed.__name__):
        assert await _judge() == "unjudged"
    logged = "\n".join(r.getMessage() for r in caplog.records)
    assert "RuntimeError" in logged
    assert "keep it down" not in logged
    assert all(r.exc_info is None for r in caplog.records)


@pytest.mark.asyncio
async def test_cancellation_is_not_swallowed(monkeypatch) -> None:
    fake = _Gate(monkeypatch)
    fake.raises = asyncio.CancelledError()
    with pytest.raises(asyncio.CancelledError):
        await _judge()


def _real_gate(monkeypatch: pytest.MonkeyPatch, tmp_path: Any, *, granted: bool) -> list[Any]:
    """The real gate over a stand-in provider: the states it was sent."""
    import json

    keystone = tmp_path / "decisions_consent.json"
    endpoint = "https://api.typesafe.ai/v1/systemone"
    record: dict[str, Any] = {"enabled": True, "endpoint": endpoint}
    if granted:
        record["desktop_text"] = True
    keystone.write_text(json.dumps(record), encoding="utf-8")
    monkeypatch.setattr("kiro_crew.config.loader.decisions_consent_path", lambda: keystone)
    monkeypatch.setattr(gate, "capabilities", lambda *_a, **_k: _caps(REALTIME_LATENCY_MS))
    provider = SimpleNamespace(
        endpoint=endpoint,
        model="",
        timeout_ms=1000,  # flake-ok: the stand-in provider answers at once
        api_key="",
    )
    cfg = SimpleNamespace(
        decisions=SimpleNamespace(bucket=100, provider=provider, history_budget_chars=0)
    )
    monkeypatch.setattr(gate, "_snapshot", lambda: cfg)
    sent: list[Any] = []

    class _Oracle:
        def __init__(self, _provider: Any) -> None:
            pass

        async def ask(self, state: Any, questions: Any) -> Any:
            sent.append(state)
            raise RuntimeError("no answer from this stand-in")

    monkeypatch.setattr("kiro_crew.decisions.impl_systemone.SystemOneProvider", _Oracle)
    monkeypatch.setattr(gate, "_capability_denied", lambda *_a, **_k: False)
    return sent


@pytest.mark.asyncio
@pytest.mark.parametrize("granted", [False, True])
async def test_the_real_gate_sends_only_with_desktop_text_consent(
    monkeypatch, tmp_path, granted: bool
) -> None:
    """End to end through the real gate: consent on, the strict scope absent or given.

    The granted case is the control: the same request reaches the provider, so the
    empty send in the other case is the scope's refusal and not a broken fixture.
    """
    sent = _real_gate(monkeypatch, tmp_path, granted=granted)
    assert await _judge() == "unjudged"
    assert len(sent) == (1 if granted else 0)


#: Where the clip falls in the credential tests below.
_CLIP = 40


def _straddling() -> str:
    """Text whose credential the clip at :data:`_CLIP` cuts in half."""
    from kiro_crew.testing.synthetic_credentials import github_classic

    return "a" * (_CLIP - 12) + " " + github_classic() + " and more"


@pytest.mark.asyncio
@pytest.mark.parametrize("field", ["utterance", "last_line", None])
async def test_a_credential_the_clip_halved_is_never_sent(
    monkeypatch, tmp_path, field: "str | None"
) -> None:
    """``None`` is the control: the same long texts with no credential are sent."""
    sent = _real_gate(monkeypatch, tmp_path, granted=True)
    text = _straddling() if field is not None else "a" * (_CLIP * 2)
    kwargs: dict[str, Any] = {"text_limit": _CLIP, "last_line": "b" * (_CLIP * 2)}
    utterance = SPOKEN
    if field == "utterance" or field is None:
        utterance = text
    else:
        kwargs["last_line"] = text
    assert await addressed.judge(utterance, **kwargs) == (
        "none" if field == "utterance" else "unjudged"
    )
    assert len(sent) == (1 if field is None else 0)


@pytest.mark.asyncio
async def test_the_halved_credential_is_what_the_unclipped_scan_refuses(monkeypatch) -> None:
    """The clipped state alone passes the scrub; the texts passed unclipped do not."""
    fake = _Gate(monkeypatch)
    text = _straddling()
    await addressed.judge(SPOKEN, last_line=text, front_app="Notes", text_limit=_CLIP)
    ((args, kwargs),) = fake.calls
    _point, state, questions = args
    assert gate.scrub_reason(state, questions) is None
    assert kwargs["unclipped"] == "\n".join((SPOKEN, text, "Notes"))
    assert gate.scrub_reason(state, questions, unclipped=kwargs["unclipped"]) == (
        gate.ERROR_SCRUBBED_CREDENTIAL
    )


def test_the_panels_clipped_texts_fit_the_unclipped_scan_whole() -> None:
    # Both texts at the panel's clip, the separators, and a long app name.
    assert 2 * mod.ADDRESSED_TEXT_MAX_CHARS + 2 + 256 <= gate.MAX_UNCLIPPED_SCAN_CHARS


# ── the route ──────────────────────────────────────────────────────────────────


class _Agent:
    """The panel's agent as the route reads it: the facts, the chat, the front app."""

    def __init__(self, *, on: bool = True) -> None:
        self.on = on
        self.front: Any = mod.FrontApp(name="Notes", bundle_id="com.apple.Notes", pid=42)

    def read_facts(self) -> mod.Facts:
        return mod.Facts(computer_use_on=self.on)

    def current_slot(self) -> Any:
        return None


class _Route:
    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.agent = _Agent()
        self.judged: list[tuple[str, dict[str, Any]]] = []
        self.answer = "reply"
        self.audits: list[dict[str, Any]] = []

        async def _gate(_request: Any, _op: str) -> tuple[Any, Any]:
            return self.agent, None

        async def _judge(text: str, **kwargs: Any) -> str:
            self.judged.append((text, kwargs))
            return self.answer

        monkeypatch.setattr(mod, "_gate", _gate)
        monkeypatch.setattr(addressed, "judge", _judge)
        monkeypatch.setattr(mod, "_text_limit", lambda: 12)
        monkeypatch.setattr(
            "kiro_crew.sel.sel",
            lambda: SimpleNamespace(log_api_access=lambda **kw: self.audits.append(kw)),
        )


@pytest.fixture
def route(monkeypatch: pytest.MonkeyPatch) -> _Route:
    monkeypatch.setattr(mod, "_allowed_now", lambda _front: True)
    return _Route(monkeypatch)


async def _post(body: Any = None, *, raw: "bytes | None" = None) -> tuple[int, Any]:
    app = web.Application()
    app.router.add_post(PATH, mod.api_desktop_agent_addressed)
    async with TestClient(TestServer(app)) as client:
        if raw is not None:
            resp = await client.post(PATH, data=raw, headers={"Content-Type": "application/json"})
        elif body is None:
            resp = await client.post(PATH)
        else:
            resp = await client.post(PATH, json=body)
        return resp.status, await resp.json()


@pytest.mark.asyncio
async def test_the_route_answers_the_judges_word(route: _Route) -> None:
    status, body = await _post(
        {"text": "what time is it", "last_line": "", "spoke_recently": False}
    )
    assert (status, body) == (200, {"answer": "reply"})
    ((text, kwargs),) = route.judged
    assert text == "what time is it"
    assert kwargs["front_app"] == "Notes"
    assert kwargs["session_key"] == ""
    assert kwargs["text_limit"] == 12


@pytest.mark.asyncio
async def test_the_route_passes_the_last_line_and_the_spoken_flag(route: _Route) -> None:
    await _post({"text": "yes please", "last_line": "Shall I send it?", "spoke_recently": True})
    ((_text, kwargs),) = route.judged
    assert kwargs["last_line"] == "Shall I send it?"
    assert kwargs["spoke_recently"] is True


@pytest.mark.asyncio
async def test_an_app_the_settings_refuse_is_an_empty_name(route: _Route, monkeypatch) -> None:
    monkeypatch.setattr(mod, "_allowed_now", lambda _front: False)
    await _post({"text": "what time is it"})
    assert route.judged[0][1]["front_app"] == ""


@pytest.mark.asyncio
async def test_no_front_app_is_an_empty_name(route: _Route) -> None:
    route.agent.front = None
    await _post({"text": "hello"})
    assert route.judged[0][1]["front_app"] == ""


@pytest.mark.asyncio
async def test_an_absent_body_asks_about_nothing(route: _Route) -> None:
    status, _body = await _post()
    assert status == 200
    assert route.judged[0][0] == ""


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("body", "code"),
    [
        ({"text": 7}, "invalid_text"),
        ({"text": None}, "invalid_text"),
        ({"text": "hi", "last_line": ["x"]}, "invalid_last_line"),
        ({"text": "hi", "spoke_recently": "true"}, "invalid_spoke_recently"),
        ({"text": "hi", "spoke_recently": 1}, "invalid_spoke_recently"),
    ],
)
async def test_a_malformed_field_is_a_400(route: _Route, body: Any, code: str) -> None:
    status, answer = await _post(body)
    assert status == 400
    assert answer["code"] == code
    assert route.judged == []


@pytest.mark.asyncio
async def test_an_oversized_body_is_refused(route: _Route) -> None:
    status, _answer = await _post({"text": "x" * (mod.ADDRESSED_MAX_BODY_BYTES + 1)})
    assert status == 413
    assert route.judged == []


@pytest.mark.asyncio
async def test_the_panels_longest_body_reaches_the_judge(route: _Route) -> None:
    # The panel's two clipped texts at JSON's widest spelling of a character:
    # a control character is six bytes on the wire.
    wide = "\x01" * mod.ADDRESSED_TEXT_MAX_CHARS
    raw = json.dumps({"text": wide, "last_line": wide, "spoke_recently": True}).encode()
    assert len(raw) > 4 * 1024
    assert len(raw) <= mod.ADDRESSED_MAX_BODY_BYTES
    status, body = await _post(raw=raw)
    assert (status, body) == (200, {"answer": "reply"})
    ((text, kwargs),) = route.judged
    assert text == wide
    assert kwargs["last_line"] == wide


@pytest.mark.asyncio
async def test_computer_use_off_is_a_409_and_judges_nothing(route: _Route) -> None:
    route.agent.on = False
    status, answer = await _post({"text": "open my mail"})
    assert status == 409
    assert answer["code"] == mod.ERR_COMPUTER_USE_OFF
    assert route.judged == []


@pytest.mark.asyncio
@pytest.mark.parametrize("answer", ["act", "reply", "none", "unjudged"])
async def test_a_judged_utterance_leaves_no_audit_row(route: _Route, answer: str) -> None:
    route.answer = answer
    status, _body = await _post({"text": SPOKEN})
    assert status == 200
    assert route.audits == []


def test_the_text_limit_is_clamped_as_every_render_clamps_it(monkeypatch) -> None:
    from kiro_crew.computer_use.types_tools import DEFAULT_TEXT_LIMIT, MAX_TEXT_LIMIT

    for raw, want in [
        (None, DEFAULT_TEXT_LIMIT),
        (True, DEFAULT_TEXT_LIMIT),
        ("80", DEFAULT_TEXT_LIMIT),
        (0, 1),
        (MAX_TEXT_LIMIT * 10, MAX_TEXT_LIMIT),
        (300, min(300, MAX_TEXT_LIMIT)),
    ]:
        cfg = SimpleNamespace(computer_use=SimpleNamespace(text_limit=raw))
        monkeypatch.setattr(mod, "_live_config", lambda cfg=cfg: cfg)
        assert mod._text_limit() == want, raw
