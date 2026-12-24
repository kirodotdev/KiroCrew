import asyncio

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
    receipt = _receipt(_SlowOracle(5.0), install_impl, timeout_ms=200)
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
        ms.steer_or_queue("and afterwards, also do X", config=_config(timeout_ms=200))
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
