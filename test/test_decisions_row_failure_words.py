"""A decision row names how a System One call failed, keeps truncation stats and every answer.

The System One client runs for real against a loopback server, so each error word
is the one a real 503, 422 or dropped connection produces. A refused connection is
raised at the client's transport, since whether a loopback port refuses is up to the host.
"""

from __future__ import annotations

import asyncio

import httpx
import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer
from test_decisions_gate import consent  # noqa: F401 - fixture
from test_decisions_gate import install_impl  # noqa: F401 - fixture
from test_decisions_gate import log_home  # noqa: F401 - fixture
from test_decisions_gate import POINT, QUESTIONS, _config, _RaisingOracle, _RecordingOracle

from kiro_crew.decisions import gate as gate_mod
from kiro_crew.decisions import impl_systemone
from kiro_crew.decisions.gate import decide
from kiro_crew.decisions.points import compaction_keep, memory_recall
from kiro_crew.decisions.types import Choice
from kiro_crew.platform.interfaces import DecisionRefused

_TIMEOUT_MS = 10_000

_ANSWER = {"verdict": {"type": "choice", "choice": "DUP", "probabilities": {"DUP": 0.9}}}


def _endpoint(port: int) -> str:
    return f"http://127.0.0.1:{port}/v1/systemone"


async def _decide_at(endpoint: str, *, timeout_ms: int = _TIMEOUT_MS):
    try:
        return await decide(
            POINT, "hi", QUESTIONS, config=_config(endpoint=endpoint, timeout_ms=timeout_ms)
        )
    finally:
        await impl_systemone.close_sessions()


def _refuse_connections(monkeypatch) -> str:
    def _refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("Connection refused", request=request)

    monkeypatch.setattr(
        impl_systemone,
        "_session_for_running_loop",
        lambda proxy=None: httpx.AsyncClient(transport=httpx.MockTransport(_refuse)),
    )
    return _endpoint(9)


async def _decide_against(handler, grant, *, timeout_ms: int = _TIMEOUT_MS, before_close=None):
    app = web.Application()
    app.router.add_post("/v1/systemone", handler)
    server = TestServer(app, host="127.0.0.1")
    await server.start_server()
    try:
        grant(True, _endpoint(server.port))
        return await _decide_at(_endpoint(server.port), timeout_ms=timeout_ms)
    finally:
        if before_close is not None:
            before_close()
        await server.close()


def _status(status: int):
    async def _handler(request: web.Request) -> web.Response:
        await request.read()
        return web.json_response({"detail": "echoed request text"}, status=status)

    return _handler


def _body(body: dict):
    async def _handler(request: web.Request) -> web.Response:
        await request.read()
        return web.json_response(body)

    return _handler


class TestErrorWords:
    @pytest.mark.parametrize(
        ("status", "word"),
        [
            (503, "busy"),
            (429, "busy"),
            (422, "http-4xx"),
            (401, "http-4xx"),
            (404, "http-4xx"),
            (500, "http-5xx"),
            (502, "http-5xx"),
            (302, "protocol"),
        ],
    )
    def test_a_non_2xx_names_its_class(self, consent, log_home, status, word):  # noqa: F811
        assert asyncio.run(_decide_against(_status(status), consent)) is None
        assert [row["error"] for row in log_home()] == [f"provider:{word}"]
        assert "echoed" not in str(log_home())

    def test_a_refused_connection_is_unreachable(
        self, consent, log_home, monkeypatch  # noqa: F811
    ):
        endpoint = _refuse_connections(monkeypatch)
        consent(True, endpoint)
        assert asyncio.run(_decide_at(endpoint)) is None
        assert [row["error"] for row in log_home()] == ["provider:unreachable"]

    def test_a_connection_closed_before_a_response_is_unreachable(
        self, consent, log_home  # noqa: F811
    ):
        async def _run():
            async def _drop(reader, writer):
                await reader.read(1)
                writer.close()

            server = await asyncio.start_server(_drop, "127.0.0.1", 0)
            try:
                endpoint = _endpoint(server.sockets[0].getsockname()[1])
                consent(True, endpoint)
                return await _decide_at(endpoint)
            finally:
                server.close()
                await server.wait_closed()

        assert asyncio.run(_run()) is None
        assert [row["error"] for row in log_home()] == ["provider:unreachable"]

    @pytest.mark.parametrize(
        ("exc", "error"),
        [
            (httpx.ConnectError("x"), "provider:unreachable"),
            (httpx.ReadError("x"), "provider:unreachable"),
            (httpx.RemoteProtocolError("x"), "provider:unreachable"),
            (httpx.UnsupportedProtocol("x"), "provider:protocol"),
            (httpx.LocalProtocolError("x"), "provider:protocol"),
            (httpx.ProxyError("x"), "provider:protocol"),
            (httpx.ReadTimeout("x"), gate_mod.ERROR_TIMEOUT),
        ],
        ids=lambda v: type(v).__name__ if isinstance(v, Exception) else v,
    )
    def test_a_transport_failure_names_its_class(
        self, consent, log_home, monkeypatch, exc, error  # noqa: F811
    ):
        class _RaisingSession:
            def stream(self, *args, **kwargs):
                raise exc

        monkeypatch.setattr(
            impl_systemone, "_session_for_running_loop", lambda proxy=None: _RaisingSession()
        )
        endpoint = _endpoint(9)
        consent(True, endpoint)
        assert asyncio.run(_decide_at(endpoint)) is None
        assert [row["error"] for row in log_home()] == [error]

    def test_an_answer_outside_the_wire_format_is_protocol(self, consent, log_home):  # noqa: F811
        assert asyncio.run(_decide_against(_body({"model": "m"}), consent)) is None
        assert [row["error"] for row in log_home()] == ["provider:protocol"]

    def test_a_server_slower_than_the_budget_is_still_timeout(
        self, consent, log_home  # noqa: F811
    ):
        release = asyncio.Event()

        async def _hang(request: web.Request) -> web.Response:
            await release.wait()
            return web.json_response({})

        hung = _decide_against(
            _hang,
            consent,
            timeout_ms=200,  # flake-ok: the handler never answers until released, so the budget always expires first
            before_close=release.set,
        )
        assert asyncio.run(hung) is None
        assert [row["error"] for row in log_home()] == [gate_mod.ERROR_TIMEOUT]

    def test_busy_rejected_dead_and_refused_are_four_words(
        self, consent, install_impl, log_home, monkeypatch  # noqa: F811
    ):
        asyncio.run(_decide_against(_status(503), consent))
        asyncio.run(_decide_against(_status(422), consent))
        with monkeypatch.context() as patch:
            endpoint = _refuse_connections(patch)
            consent(True, endpoint)
            asyncio.run(_decide_at(endpoint))
        consent(True)
        install_impl(_RaisingOracle(DecisionRefused("cooldown")))
        asyncio.run(decide(POINT, "hi", QUESTIONS, config=_config()))
        words = [row["error"] for row in log_home()]
        assert words == [
            "provider:busy",
            "provider:http-4xx",
            "provider:unreachable",
            "refused:cooldown",
        ]

    def test_any_other_failure_stays_provider(self, install_impl, log_home):  # noqa: F811
        install_impl(_RaisingOracle(ValueError("response is not JSON")))
        asyncio.run(decide(POINT, "hi", QUESTIONS, config=_config()))
        assert [row["error"] for row in log_home()] == [gate_mod.ERROR_PROVIDER]

    @pytest.mark.parametrize("status", [99, 600, True, "503", None])
    def test_a_status_that_is_no_error_status_is_protocol(self, status):
        exc = impl_systemone.ProviderHttpError(503)
        exc.status = status
        assert impl_systemone.error_word(exc) == "protocol"

    def test_an_unnamed_exception_has_no_word(self):
        assert impl_systemone.error_word(RuntimeError("x")) is None


class TestTruncationFields:
    def test_a_truncated_answer_carries_both_fields(self, consent, log_home):  # noqa: F811
        body = {
            "model": "laya-rl-agent",
            "answers": _ANSWER,
            "usage": {
                "input_tokens": 512,
                "output_tokens": 0,
                "state_tokens": 512,
                "state_tokens_dropped": 79,
                "truncated": True,
                "truncated_questions": ["verdict"],
            },
        }

        assert asyncio.run(_decide_against(_body(body), consent)) is not None
        (row,) = log_home()
        assert row["provider_truncated"] is True
        assert row["provider_state_tokens_dropped"] == 79
        assert "truncated_questions" not in row

    def test_a_false_flag_and_zero_dropped_are_kept(self, consent, log_home):  # noqa: F811
        body = {"answers": _ANSWER, "usage": {"truncated": False, "state_tokens_dropped": 0}}

        assert asyncio.run(_decide_against(_body(body), consent)) is not None
        (row,) = log_home()
        assert row["provider_truncated"] is False
        assert row["provider_state_tokens_dropped"] == 0

    def test_each_field_is_read_on_its_own(self, consent, log_home):  # noqa: F811
        body = {"answers": _ANSWER, "usage": {"truncated": True, "state_tokens_dropped": -1}}

        assert asyncio.run(_decide_against(_body(body), consent)) is not None
        (row,) = log_home()
        assert row["provider_truncated"] is True
        assert "provider_state_tokens_dropped" not in row

    @pytest.mark.parametrize(
        "usage",
        [
            None,
            {"input_tokens": 40, "output_tokens": 3},
            {"truncated": "yes", "state_tokens_dropped": -1},
            {"truncated": 1, "state_tokens_dropped": 2.5},
        ],
        ids=["no-usage", "hosted-usage", "string-and-negative", "int-and-float"],
    )
    def test_fields_are_absent_unless_well_typed(self, consent, log_home, usage):  # noqa: F811
        body: dict = {"answers": _ANSWER}
        if usage is not None:
            body["usage"] = usage

        assert asyncio.run(_decide_against(_body(body), consent)) is not None
        (row,) = log_home()
        assert "provider_truncated" not in row
        assert "provider_state_tokens_dropped" not in row


class TestEveryAnswerIsKept:
    @pytest.mark.parametrize(
        # The last is the most that one request takes. A quick task asks about a whole window.
        "count",
        [memory_recall.MAX_CANDIDATES, compaction_keep.QUESTIONS_PER_REQUEST, 127],
    )
    def test_a_full_request_keeps_every_answer(self, install_impl, log_home, count):  # noqa: F811
        questions = [
            Choice(id=f"m{i}", prompt=f"Memory {i}", options=["NONE", "DUP"])
            for i in range(1, count + 1)
        ]
        install_impl(_RecordingOracle())
        assert asyncio.run(decide(POINT, "hi", questions, config=_config())) is not None
        (row,) = log_home()
        assert set(row["answers"]) == {q.id for q in questions}
