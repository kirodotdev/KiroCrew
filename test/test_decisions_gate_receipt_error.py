import asyncio
from types import SimpleNamespace

import pytest
from test_decisions_gate import consent  # noqa: F401 - fixture
from test_decisions_gate import install_impl  # noqa: F401 - fixture
from test_decisions_gate import log_home  # noqa: F401 - fixture
from test_decisions_gate import (
    _AWS_KEY_SAMPLES,
    POINT,
    QUESTIONS,
    _config,
    _ExplodingOracle,
    _RaisingOracle,
    _RecordingOracle,
    _SlowOracle,
)

from kiro_crew.decisions import gate as gate_mod
from kiro_crew.decisions.gate import decide


def _receipt(oracle, install_impl, state="hi", timeout_ms=1000):  # noqa: F811
    install_impl(oracle)
    receipt: dict = {}
    asyncio.run(
        decide(POINT, state, QUESTIONS, config=_config(timeout_ms=timeout_ms), receipt=receipt)
    )
    return receipt


def test_a_timeout_is_on_the_receipt(install_impl, log_home):  # noqa: F811
    receipt = _receipt(_SlowOracle(5.0), install_impl, timeout_ms=0)
    assert receipt["error"] == gate_mod.ERROR_TIMEOUT == log_home()[0]["error"]
    assert receipt["sent"] is True


def test_an_invalid_result_is_on_the_receipt(install_impl, log_home):  # noqa: F811
    class _Empty:
        async def ask(self, state, questions):
            return {}

    receipt = _receipt(_Empty(), install_impl)
    assert receipt["error"] == gate_mod.ERROR_INVALID_RESULT
    assert receipt["sent"] is True


def test_a_provider_that_fails_to_build_was_never_sent(monkeypatch, log_home):  # noqa: F811
    import kiro_crew.decisions.impl_systemone as impl_mod

    def _unbuildable(*args, **kwargs):
        raise RuntimeError("constructor")

    monkeypatch.setattr(impl_mod, "SystemOneProvider", _unbuildable)
    receipt: dict = {}
    asyncio.run(decide(POINT, "hi", QUESTIONS, config=_config(), receipt=receipt))
    assert receipt["error"] == gate_mod.ERROR_PROVIDER
    assert receipt["sent"] is False


def test_a_provider_failure_is_on_the_receipt(install_impl, log_home):  # noqa: F811
    receipt = _receipt(_RaisingOracle(RuntimeError("boom")), install_impl)
    assert receipt["error"] == gate_mod.ERROR_PROVIDER
    assert receipt["sent"] is True


def test_a_scrubbed_request_is_on_the_receipt(install_impl, log_home):  # noqa: F811
    receipt = _receipt(_RecordingOracle(), install_impl, state=f"k {_AWS_KEY_SAMPLES[0]}")
    assert receipt["error"] in gate_mod.SCRUB_ERRORS
    assert receipt["sent"] is False


def test_an_answer_leaves_no_error(install_impl, log_home):  # noqa: F811
    receipt = _receipt(_RecordingOracle(), install_impl)
    assert receipt["error"] is None
    assert receipt["sent"] is True


def test_a_call_that_writes_no_row_leaves_no_error(install_impl, consent, log_home):  # noqa: F811
    consent(None)
    install_impl(_ExplodingOracle())
    receipt: dict = {"error": gate_mod.ERROR_TIMEOUT, "sent": True}
    asyncio.run(decide(POINT, "hi", QUESTIONS, config=_config(), receipt=receipt))
    assert receipt["error"] is None and receipt["sent"] is False
    assert log_home() == []


def test_a_timed_out_steer_decision_queues_through_the_real_gate(
    install_impl, log_home, monkeypatch  # noqa: F811
):
    from kiro_crew.decisions.points import message_steer as ms

    monkeypatch.setattr("kiro_crew.decisions.history_budget_chars", lambda: 0)
    install_impl(_SlowOracle(5.0))
    decided = asyncio.run(
        ms.steer_or_queue("and afterwards, also do X", config=_config(timeout_ms=0))
    )
    assert decided == {"choice": ms.CHOICE_QUEUE, "error": gate_mod.ERROR_TIMEOUT}
    assert log_home()[0]["point"] == ms.POINT and log_home()[0]["error"] == gate_mod.ERROR_TIMEOUT


def test_a_failed_steer_decision_queues_through_the_real_gate(
    install_impl, log_home, monkeypatch  # noqa: F811
):
    from kiro_crew.decisions.points import message_steer as ms

    monkeypatch.setattr("kiro_crew.decisions.history_budget_chars", lambda: 0)
    install_impl(_RaisingOracle(RuntimeError("boom")))
    decided = asyncio.run(ms.steer_or_queue("and afterwards, also do X", config=_config()))
    assert decided == {"choice": ms.CHOICE_QUEUE, "error": gate_mod.ERROR_PROVIDER}


def test_a_named_provider_failure_queues_through_the_real_gate(
    install_impl, log_home, monkeypatch  # noqa: F811
):
    from kiro_crew.decisions import impl_systemone
    from kiro_crew.decisions.points import message_steer as ms

    monkeypatch.setattr("kiro_crew.decisions.history_budget_chars", lambda: 0)
    install_impl(_RaisingOracle(impl_systemone.ProviderHttpError(503)))
    decided = asyncio.run(ms.steer_or_queue("and afterwards, also do X", config=_config()))
    busy = f"{gate_mod.ERROR_PROVIDER_PREFIX}busy"
    assert decided == {"choice": ms.CHOICE_QUEUE, "error": busy}
    assert log_home()[0]["error"] == busy


@pytest.mark.parametrize("api_key", ["", "a-literal-key"], ids=["missing", "unsupported"])
def test_a_key_failure_before_sending_steers(api_key, log_home, monkeypatch):  # noqa: F811
    from kiro_crew.config.sections import DecisionProviderConfig, DecisionsConfig
    from kiro_crew.decisions import impl_systemone, pause
    from kiro_crew.decisions.points import message_steer as ms

    monkeypatch.setattr("kiro_crew.decisions.history_budget_chars", lambda: 0)
    monkeypatch.setattr(impl_systemone, "resolve_api_key", lambda raw: "")
    config = SimpleNamespace(
        decisions=DecisionsConfig(bucket=100, provider=DecisionProviderConfig(api_key=api_key))
    )
    pause.clear()
    try:
        receipt: dict = {}
        asyncio.run(decide(POINT, "hi", QUESTIONS, config=config, receipt=receipt))
        assert receipt["error"] == f"{gate_mod.ERROR_PROVIDER_PREFIX}protocol"
        assert receipt["sent"] is False
        pause.clear()
        assert asyncio.run(ms.steer_or_queue("and afterwards, also do X", config=config)) is None
        rows = log_home()
        assert [r["point"] for r in rows] == [POINT, ms.POINT]
        assert rows[-1]["error"] == f"{gate_mod.ERROR_PROVIDER_PREFIX}protocol"
    finally:
        pause.clear()


class _Sequence:
    def __init__(self, *excs):
        self.excs = list(excs)

    async def ask(self, state, questions):
        raise self.excs.pop(0)


@pytest.mark.parametrize(
    "first, second, sent",
    [
        ("sent", "unsent", True),
        ("unsent", "sent", True),
        ("unsent", "unsent", False),
    ],
)
def test_a_retried_call_is_sent_exactly_when_an_attempt_was_sent(
    first, second, sent, install_impl, log_home, monkeypatch  # noqa: F811
):
    from kiro_crew.decisions import impl_systemone

    excs = {"sent": RuntimeError("boom"), "unsent": impl_systemone.ProviderNotSentError("no")}
    monkeypatch.setattr(gate_mod, "LANE_LLM", gate_mod.LANE_ENDPOINT)
    sequence = _Sequence(excs[first], excs[second])
    receipt = _receipt(sequence, install_impl)
    assert receipt["sent"] is sent
    assert sequence.excs == []


def test_a_request_that_cannot_be_built_raises_not_sent():
    from kiro_crew.decisions import impl_systemone
    from kiro_crew.decisions.types import ImageAsset, Score

    not_sent = impl_systemone.ProviderNotSentError
    with pytest.raises(not_sent, match="model id"):
        impl_systemone._to_wire("hi", "not a model id!", QUESTIONS)
    with pytest.raises(not_sent, match="number of levels"):
        impl_systemone._to_wire("hi", "m", [Score(id="s", prompt="p", levels=["one"])])
    with pytest.raises(not_sent, match="unsupported question type"):
        impl_systemone._to_wire("hi", "m", [SimpleNamespace(id="q")])
    with pytest.raises(not_sent, match="unsupported image asset"):
        impl_systemone._to_wire("hi", "m", QUESTIONS, {"a": object()})
    with pytest.raises(not_sent, match="empty or too large"):
        impl_systemone._to_wire("hi", "m", QUESTIONS, {"a": ImageAsset(format="png", data=b"")})


def test_a_url_scheme_httpx_refuses_is_not_sent(monkeypatch):
    from kiro_crew.config.sections import DecisionProviderConfig
    from kiro_crew.decisions import impl_systemone

    monkeypatch.setattr(impl_systemone, "resolve_api_key", lambda raw: "k")

    async def _no_proxy(endpoint):
        return None

    monkeypatch.setattr(impl_systemone, "_proxy_for", _no_proxy)
    oracle = impl_systemone.SystemOneProvider(
        DecisionProviderConfig(endpoint="ftp://decisions.example.invalid/v1")
    )

    async def _run():
        try:
            await oracle.ask("hi", QUESTIONS)
        finally:
            await impl_systemone.close_sessions()

    with pytest.raises(impl_systemone.ProviderNotSentError, match="transport refused"):
        asyncio.run(_run())


@pytest.mark.parametrize(
    "key",
    ["k\u00e9y", "key\n", " key", "key ", "key\r", "k\x00y", "k\ty"],
    ids=[
        "non-ascii",
        "trailing-newline",
        "leading-space",
        "trailing-space",
        "trailing-return",
        "nul",
        "tab",
    ],
)
def test_a_saved_key_that_cannot_go_in_a_header_steers(
    consent, log_home, monkeypatch, key  # noqa: F811
):
    from kiro_crew.config.sections import DecisionProviderConfig, DecisionsConfig
    from kiro_crew.decisions import impl_systemone
    from kiro_crew.decisions.points import message_steer as ms

    monkeypatch.setattr("kiro_crew.decisions.history_budget_chars", lambda: 0)
    monkeypatch.setattr(impl_systemone, "resolve_api_key", lambda raw: key)
    consent(True, endpoint="https://decisions.example.invalid/v1")
    config = SimpleNamespace(
        decisions=DecisionsConfig(
            bucket=100,
            provider=DecisionProviderConfig(
                endpoint="https://decisions.example.invalid/v1", api_key="secret://TYPESAFE_API_KEY"
            ),
        )
    )
    assert asyncio.run(ms.steer_or_queue("and afterwards, also do X", config=config)) is None
    assert log_home()[-1]["error"] == f"{gate_mod.ERROR_PROVIDER_PREFIX}protocol"
