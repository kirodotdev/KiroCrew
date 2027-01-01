"""The common pause after a decision model failed: what starts it, what ends it, what is shown.

Every decision goes through the real ``gate.decide`` with a real consent record. The providers
are stand-ins: the hosted one replaces the shipped client, the other is an entry an edition
registers. Nothing here tells them apart by a name.
"""

from __future__ import annotations

import asyncio
from email.message import Message
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable
from urllib.error import HTTPError

import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request

from kiro_crew import decision_models
from kiro_crew.config.sections import DECISION_PROVIDER_ENDPOINT_DEFAULT as HOSTED
from kiro_crew.config.sections import DecisionProviderConfig, DecisionsConfig
from kiro_crew.decisions import consent, gate, impl_sagemaker, impl_systemone
from kiro_crew.decisions import log as log_mod
from kiro_crew.decisions import pause
from kiro_crew.decisions.impl_sagemaker import SageMakerModelError
from kiro_crew.decisions.impl_systemone import ProviderHttpError, ProviderKeyMissingError
from kiro_crew.decisions.types import Answer, Noul
from kiro_crew.platform.interfaces import DecisionModelEntry, DecisionModelOffer, DecisionRefused
from kiro_crew.testing.wait import async_wait_until

POINT, OTHER = "message.steer", "skills.select"


class Model:
    """A provider that says yes, or fails as a test says."""

    def __init__(self) -> None:
        self.fails: "BaseException | None" = None
        self.asks = 0
        self.value: Any = 0.9
        self.gate: "asyncio.Event | None" = None

    async def ask(self, _state: Any, questions: Any, **_: Any) -> Any:
        self.asks += 1
        fails, waits = self.fails, self.gate
        if waits is not None:
            await waits.wait()
        if fails is not None:
            raise fails
        return {q.id: Answer(q.id, self.value, 0.9) for q in questions}


class Warms(Model):
    warmed = 0

    async def warm(self) -> None:
        self.warmed += 1


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> "list[float]":
    now = [1000.0]
    monkeypatch.setattr(pause, "_clock", lambda: now[0])
    return now


Use = Callable[..., "list[Any]"]


@pytest.fixture
def use(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, clock: "list[float]") -> Use:
    """Selects *model* as the hosted one, or as an edition's entry of that id. Answers the
    decision rows written from then on."""
    path = tmp_path / "decisions_consent.json"
    monkeypatch.setattr("kiro_crew.config.loader.decisions_consent_path", lambda: path)
    monkeypatch.setattr(log_mod, "log_dir", lambda: tmp_path / "decisions")
    rows: "list[Any]" = []
    build = log_mod.build_row

    def kept(**fields: Any) -> Any:
        rows.append(build(**fields))
        return rows[-1]

    monkeypatch.setattr(log_mod, "build_row", kept)

    async def offered() -> DecisionModelOffer:
        return DecisionModelOffer("offered")

    def select(kind: str, model: Model) -> "list[Any]":
        endpoint = HOSTED
        if kind == "sagemaker":
            endpoint = "sagemaker://jev?region=us-west-2"
            monkeypatch.setattr(impl_sagemaker, "SageMakerOracle", lambda *_a, **_k: model)
        elif kind == "hosted":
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
            )
            monkeypatch.setattr(decision_models, "get", lambda i: entry if i == kind else None)
            endpoint = decision_models.endpoint_for(kind)
        shipped = DecisionProviderConfig(endpoint=endpoint, model="m-1")
        cfg = SimpleNamespace(decisions=DecisionsConfig(bucket=100, provider=shipped))
        monkeypatch.setattr(gate, "_snapshot", lambda: cfg)
        consent.save_enabled(True, endpoint=endpoint)
        return rows

    return select


async def _ask(point: str = POINT) -> Any:
    return await gate.decide(point, {"request": "x"}, [Noul("yes", "?")], session_key="s")


def _attempt(model: str) -> pause.Attempt:
    return pause.Attempt(model, pause.generation())


async def _asked(model: Model, task: "asyncio.Task[Any]") -> None:
    """Until *task* is inside *model*. A task that ended before that fails the test."""
    await async_wait_until(lambda: model.asks or task.done(), describe=lambda: task)
    assert model.asks and not task.done(), task


def _named(value: Any) -> str:
    if isinstance(value, str):
        return value
    return f"{type(value).__name__}{getattr(value, 'status', '')}"


# ── a key or a quota ──


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["hosted", "acme"])
@pytest.mark.parametrize(
    ("exc", "why"),
    [
        (ProviderHttpError(401), pause.KEY_REFUSED),
        (ProviderHttpError(403), pause.KEY_REFUSED),
        # A standard client's error, whose ``reason`` is the phrase of the status line.
        (HTTPError("https://m.example", 401, "Unauthorized", Message(), None), pause.KEY_REFUSED),
        (ProviderHttpError(402), pause.QUOTA_USED),
        (ProviderKeyMissingError("no"), pause.NO_KEY),
    ],
    ids=_named,
)
async def test_a_refused_key_or_a_used_up_quota_stops_every_decision(
    use: Use, clock: "list[float]", kind: str, exc: Exception, why: str
) -> None:
    model = Model()
    rows = use(kind, model)
    model.fails = exc
    assert await _ask() is None
    assert gate.last_failure() == why
    model.fails = None
    assert await _ask() is None and await _ask(OTHER) is None
    assert model.asks == 1
    assert rows[-1]["error"] == "refused:paused"
    assert rows[-1]["model"] and rows[-1]["model"] == rows[0]["model"]
    clock[0] += pause.HOLD_SECS + 1
    # The reason stays on the card until an answer comes.
    assert gate.last_failure() == why
    assert await _ask() is not None
    assert gate.last_failure() == ""


@pytest.mark.asyncio
async def test_a_signed_out_provider_says_so_and_is_asked_again(use: Use) -> None:
    """It sends nothing itself, and nobody tells core of a sign-in."""
    model = Model()
    rows = use("acme", model)
    model.fails = DecisionRefused("signed-out")
    await _ask()
    assert (gate.last_failure(), rows[-1]["error"]) == (pause.NO_KEY, "refused:signed-out")
    model.fails = None
    assert await _ask() is not None
    assert gate.last_failure() == ""


@pytest.mark.asyncio
async def test_another_model_is_not_held_for_what_this_one_failed_with(use: Use) -> None:
    refused = Model()
    use("hosted", refused)
    refused.fails = ProviderHttpError(402)
    await _ask()
    use("acme", Model())
    assert gate.last_failure() == ""
    assert await _ask() is not None


@pytest.mark.asyncio
@pytest.mark.parametrize("ends", ["refused", "answered"])
async def test_what_the_old_key_ends_with_changes_nothing(use: Use, ends: str) -> None:
    """The owner saves a new key while a request with the old one is out."""
    model = Model()
    use("hosted", model)
    model.gate = asyncio.Event()
    model.fails = ProviderHttpError(401) if ends == "refused" else None
    old = asyncio.create_task(_ask())
    await _asked(model, old)
    pause.clear()
    new = _attempt(gate._model_key(gate._snapshot()))
    if ends == "answered":
        new.failed(ProviderHttpError(402))
    model.gate.set()
    await old
    assert gate.last_failure() == ("" if ends == "refused" else pause.QUOTA_USED)
    if ends == "refused":
        model.fails = None
        assert await _ask() is not None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "exc",
    [
        asyncio.TimeoutError(),
        ProviderHttpError(500),
        ProviderHttpError(429),
        DecisionRefused("busy"),
        RuntimeError("x"),
    ],
    ids=_named,
)
async def test_any_other_failure_holds_and_says_nothing(use: Use, exc: Exception) -> None:
    model = Model()
    use("hosted", model)
    model.fails = exc
    for _ in range(3):
        await _ask()
    assert (model.asks, gate.last_failure()) == (3, "")


@pytest.mark.asyncio
async def test_sagemaker_is_left_out(use: Use) -> None:
    """Its credentials are AWS's own, and nothing here can see that they changed."""
    model = Model()
    use("sagemaker", model)
    model.fails = SageMakerModelError("the container refused it", status=401)
    for _ in range(2):
        await _ask()
    assert (model.asks, gate.last_failure()) == (2, "")


# ── what an attempt may take away ──


@pytest.mark.asyncio
async def test_a_decision_that_read_the_old_config_holds_nothing(
    use: Use, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The key reference is put right while the decision is still being checked."""
    model = Model()
    use("hosted", model)
    model.fails = ProviderKeyMissingError("no")
    checks = gate._targets_denied

    def corrected_meanwhile(*args: Any) -> bool:
        pause.clear()
        return checks(*args)

    monkeypatch.setattr(gate, "_targets_denied", corrected_meanwhile)
    await _ask()
    assert (model.asks, gate.last_failure()) == (1, "")


@pytest.mark.asyncio
@pytest.mark.parametrize("before", [None, ProviderHttpError(401)], ids=_named)
async def test_an_answer_takes_away_no_failure_that_came_while_it_was_out(
    use: Use, clock: "list[float]", before: "Exception | None"
) -> None:
    """The last of the quota answers one request, and another one is refused meanwhile."""
    model = Model()
    use("hosted", model)
    if before is not None:
        model.fails = before
        await _ask()
        clock[0] += pause.HOLD_SECS + 1
    model.fails, model.asks = None, 0
    model.gate = asyncio.Event()
    first = asyncio.create_task(_ask())
    await _asked(model, first)
    model.gate, let_go = None, model.gate
    model.fails = ProviderHttpError(402)
    await _ask()
    let_go.set()
    assert await first is not None
    assert gate.last_failure() == pause.QUOTA_USED
    assert await _ask() is None and model.asks == 2


@pytest.mark.asyncio
async def test_an_answer_that_is_not_one_of_the_choices_is_no_recovery(
    use: Use, clock: "list[float]", monkeypatch: pytest.MonkeyPatch
) -> None:
    model = Model()
    rows = use("hosted", model)
    model.fails = ProviderHttpError(401)
    await _ask()
    clock[0] += pause.HOLD_SECS + 1
    model.fails, model.value = None, 7.0
    assert await _ask() is None
    assert (rows[-1]["error"], gate.last_failure()) == ("invalid-result", pause.KEY_REFUSED)
    model.value = 0.9
    assert await _ask() is not None
    assert gate.last_failure() == ""


@pytest.mark.asyncio
async def test_a_refusal_that_holds_nothing_leaves_a_hold_in_place(use: Use) -> None:
    use("acme", Model())
    key = gate._model_key(gate._snapshot())
    early = _attempt(key)
    _attempt(key).failed(ProviderHttpError(402))
    early.failed(DecisionRefused("signed-out"))
    assert (pause.held(key), pause.reason(key)) == (True, pause.QUOTA_USED)


def test_an_answer_with_the_old_config_is_no_recovery_of_the_new_one() -> None:
    old = pause.generation()
    pause.clear()
    _attempt("m").failed(ProviderHttpError(402))
    pause.Attempt("m", old).answered()
    assert pause.reason("m") == pause.QUOTA_USED


@pytest.mark.asyncio
async def test_a_warm_up_sends_nothing_to_a_held_model(use: Use, clock: "list[float]") -> None:
    model = Warms()
    use("hosted", model)
    assert await gate.warm(POINT, session_key="s")
    model.fails = ProviderHttpError(402)
    await _ask()
    assert not await gate.warm(OTHER, session_key="s")
    assert model.warmed == 1
    clock[0] += pause.HOLD_SECS + 1
    assert await gate.warm(POINT, session_key="s")


# ── the card ──


@pytest.mark.asyncio
async def test_an_open_card_reads_again_once_for_each_change_of_the_reason(
    use: Use, clock: "list[float]"
) -> None:
    from kiro_crew.dashboard.handlers import decisions as handlers

    model = Model()
    use("hosted", model)
    frames: "list[str]" = []
    request = make_mocked_request("GET", "/api/decisions/consent", app=web.Application())
    request.app["state"] = SimpleNamespace(push_refresh=frames.append)
    handlers._follow_failures(request)
    await _ask()
    assert frames == []
    model.fails = ProviderHttpError(401)
    await _ask()
    clock[0] += pause.HOLD_SECS + 1
    await _ask()
    assert (model.asks, frames) == (3, ["decisions_failure"])
    pause.clear()
    pause.clear()
    assert frames == ["decisions_failure"] * 2
    await _ask()
    clock[0] += pause.HOLD_SECS + 1
    model.fails = None
    await _ask()
    await _ask()
    assert len(frames) == 4


@pytest.mark.parametrize("why", [pause.KEY_REFUSED, pause.QUOTA_USED, pause.NO_KEY])
def test_the_card_says_why_on_the_points_own_row(use: Use, why: str) -> None:
    from kiro_crew.dashboard.handlers import decisions as handlers

    use("acme", Model())
    cfg = gate._snapshot()

    def status() -> str:
        rows = handlers._points(consent.load_state(), permits=True, answers=True, config=cfg)
        return next(str(row["status"]) for row in rows if row["id"] == POINT)

    assert status() == "active"
    code = {pause.KEY_REFUSED: 401, pause.QUOTA_USED: 402}.get(why)
    exc = ProviderHttpError(code) if code else ProviderKeyMissingError("no")
    _attempt(gate._model_key(cfg)).failed(exc)
    assert status() == why
