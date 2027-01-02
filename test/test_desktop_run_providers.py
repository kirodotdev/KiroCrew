"""A fast desktop run over each kind of decision model the setting offers, through one path.

The gate, the consent, the loop and the dispatcher are real. The models are stand-ins: the
hosted one replaces the shipped client, the others are entries an edition registers. Nothing
tells them apart by a name.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable

import pytest
from computer_use_api_helpers import home_fixture  # noqa: F401 -- requested by name
from desktop_fast_run_fakes import Judge
from test_computer_use_desktop_fast_run import (  # noqa: F401 -- fixtures, requested by name
    DESK,
    IN_CALC,
    NOTE,
    _run,
    held,
    mac,
)

from kiro_crew import decision_models
from kiro_crew.computer_use.desktop_agent import decide, loop
from kiro_crew.config.sections import DECISION_PROVIDER_ENDPOINT_DEFAULT as HOSTED
from kiro_crew.config.sections import DecisionProviderConfig, DecisionsConfig
from kiro_crew.decision_thresholds import REALTIME_LATENCY_MS
from kiro_crew.decisions import consent, gate, impl_systemone
from kiro_crew.decisions import log as log_mod
from kiro_crew.decisions.impl_systemone import ProviderHttpError, ProviderKeyMissingError
from kiro_crew.platform.interfaces import DecisionModelEntry, DecisionModelOffer, DecisionRefused

POINT = "computer.task"
#: Which kind of request holds a question, by its first one.
KIND = {"short": "fit", "exact": "text", "op": "step", "hard_to_undo": "risk", "result": "result"}


class Model:
    """Answers sensibly, or fails as a test says."""

    def __init__(self, fails: "BaseException | None" = None) -> None:
        self.judge, self.fails, self.asks = Judge(), fails, 0

    async def ask(self, state: Any, questions: Any, **_: Any) -> Any:
        self.asks += 1
        if self.fails is not None:
            raise self.fails
        said = json.loads(state) if isinstance(state, str) else state
        return {q.id: self.judge._one(KIND[questions[0].id], q, said) for q in questions}


@pytest.fixture
def use(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> "Callable[..., None]":
    path = tmp_path / "decisions_consent.json"
    monkeypatch.setattr("kiro_crew.config.loader.decisions_consent_path", lambda: path)
    monkeypatch.setattr(log_mod, "log_dir", lambda: tmp_path / "decisions")

    async def offered() -> DecisionModelOffer:
        return DecisionModelOffer("offered")

    def select(kind: str, model: Model, latency_ms: "int | None" = 250) -> None:
        endpoint = HOSTED
        if kind == "hosted":
            monkeypatch.setattr(impl_systemone, "SystemOneProvider", lambda *_a, **_k: model)
        else:
            entry = DecisionModelEntry(
                id=kind,
                label="A model",
                description="d",
                consent_text="c",
                policy_endpoint=f"https://{kind}.example/v1",
                model="m-1",
                provider=lambda _config, _model: model,
                check=offered,
                latency_ms=latency_ms,
            )
            monkeypatch.setattr(decision_models, "get", lambda i: entry if i == kind else None)
            endpoint = decision_models.endpoint_for(kind)
        shipped = DecisionProviderConfig(endpoint=endpoint, model="m-1")
        cfg = SimpleNamespace(decisions=DecisionsConfig(bucket=100, provider=shipped))
        monkeypatch.setattr(gate, "_snapshot", lambda: cfg)
        consent.save_enabled(True, endpoint=endpoint, desktop_app_text=True)

    return select


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["hosted", "acme", "registered-later"])
@pytest.mark.parametrize("request_text", [IN_CALC, NOTE])
async def test_a_fast_run_is_the_same_with_every_model(
    use, mac, held, kind: str, request_text: str  # noqa: F811
) -> None:
    use(kind, Model())
    assert decide.qualifies(gate.capabilities())
    assert (await _run(request_text)).kind == loop.DONE
    assert (mac.body, mac.typed_keys) in (("hello world", ""), (None, "12+30="))


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["hosted", "acme"])
@pytest.mark.parametrize(
    "exc",
    [
        ProviderHttpError(401),
        ProviderHttpError(402),
        ProviderKeyMissingError("no"),
        DecisionRefused("signed-out"),
        asyncio.TimeoutError(),
    ],
    ids=lambda exc: type(exc).__name__,
)
async def test_a_model_that_cannot_answer_leaves_the_request_to_the_agent(
    use, mac, held, kind: str, exc: Exception  # noqa: F811
) -> None:
    model = Model(exc)
    use(kind, model)
    outcome = await _run(IN_CALC)
    assert (outcome.kind, outcome.done, model.asks) == (loop.UNFIT, (), 1)
    assert mac.acts() == []


def test_a_model_that_declares_no_speed_is_not_asked(use) -> None:
    use("acme", Model(), latency_ms=None)
    assert not decide.qualifies(gate.capabilities())


@pytest.mark.parametrize(
    ("said", "next_p"),
    [
        ({"a": 0.55, "b": 0.05}, 0.4),
        ({"a": 0.55, "b": 0.3, "c": 0.15}, 0.3),
        ({"a": 0.55}, 0.45),
        ({"a": 0.9, "b": 0.08, "c": 0.01}, 0.08),
    ],
)
def test_options_an_answer_leaves_out_count_as_the_next_one(
    said: "dict[str, float]", next_p: float
) -> None:
    from kiro_crew.decisions.types import Choice

    question = Choice("which", "?", options=["a", "b", "c"])
    raw = {"type": "choice", "choice": "a", "probabilities": said}
    [answer] = impl_systemone._from_wire({"answers": {"which": raw}}, [question]).values()
    assert answer.next_p == pytest.approx(next_p)


@pytest.mark.parametrize(
    ("caps", "ok"),
    [
        (None, False),
        (SimpleNamespace(), False),
        (SimpleNamespace(latency_ms=True), False),
        (SimpleNamespace(latency_ms=250.0), False),
        (SimpleNamespace(latency_ms="250"), False),
        (SimpleNamespace(latency_ms=REALTIME_LATENCY_MS + 1), False),
        (SimpleNamespace(latency_ms=REALTIME_LATENCY_MS), True),
        (SimpleNamespace(latency_ms=40), True),
    ],
)
def test_only_a_declared_realtime_provider_qualifies(caps: Any, ok: bool) -> None:
    assert decide.qualifies(caps) is ok


@pytest.mark.parametrize(
    ("latency_ms", "status"),
    [(REALTIME_LATENCY_MS, "active"), (REALTIME_LATENCY_MS + 1, "too_slow"), (None, "too_slow")],
)
def test_the_row_names_a_model_too_slow_for_a_run(
    monkeypatch: pytest.MonkeyPatch, latency_ms: "int | None", status: str
) -> None:
    """The card's row reads the point's own speed rule, and no other row does."""
    from kiro_crew.dashboard.handlers import decisions as handler

    monkeypatch.setattr(handler, "_sampling_admits_anybody", lambda *_a: True)
    monkeypatch.setattr(gate, "capabilities", lambda *_a: SimpleNamespace(latency_ms=latency_ms))
    monkeypatch.setattr(gate, "last_failure", lambda *_a: "")
    state = {
        "enabled": True,
        "endpoint": HOSTED,
        "desktop_app_text": True,
        "desktop_app_text_endpoint": HOSTED,
    }
    rows = {row["id"]: row["status"] for row in handler._points(state, permits=True, answers=True)}
    assert rows[decide.POINT] == status
    assert "too_slow" not in {v for k, v in rows.items() if k != decide.POINT}
