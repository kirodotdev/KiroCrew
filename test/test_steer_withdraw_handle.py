"""KAS's ``_session/steer/withdraw`` on the shared runtime (``ACP_BACKENDS_STEER_WITHDRAW``).

A user's steer on a KAS process that advertises ``steerWithdraw`` is sent under an
id of Crew's own, and ``AcpSessionHandle.withdraw_steer`` names that id to take the
one steer back. The answer is the evidence: ``{withdrawn: true}`` means the steer
left the queue unread. Frames are shaped like ``kas/steer-withdraw-live.jsonl``.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from unittest.mock import patch

import pytest
from acp_runtime_helpers import (
    _bounded,
    _feed,
    _make_runtime,
    _register,
    _start_reader,
    _stop_reader,
)

from kiro_crew.acp.session_handle import AcpSessionHandle
from kiro_crew.acp.steering_wire import steer_withdraw_advertised, steer_withdrawn
from kiro_crew.acp.types import (
    EVENT_STEER_CLEARED,
    EVENT_STEER_WITHDRAWN,
    MAX_WITHDRAWABLE_STEERS,
    METHOD_SESSION_STEER_WITHDRAW,
)
from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS, ACP_BACKEND_KIRO
from kiro_crew.agent_sdk.steer_origin import STEER_ORIGIN_AUTOMATION
from kiro_crew.testing.wait import async_wait_until

SID = "kas-steer-withdraw-session-1"
_ADVERTISED = {"agentCapabilities": {"_meta": {"kiro": {"steerWithdraw": True}}}}
_FIXTURE = Path(__file__).parent / "fixtures" / "acp_frames" / "kas" / "steer-withdraw-live.jsonl"


def _written(proc) -> list[dict]:
    return [json.loads(c.args[0].decode()) for c in proc.stdin.write.call_args_list]


def _handle(backend: str = ACP_BACKEND_KAS, init: dict | None = None):
    rt, reader, proc = _make_runtime()
    rt._acp_backend = backend
    rt._initialize_result = _ADVERTISED if init is None else init
    queues = _register(rt, SID)
    return AcpSessionHandle(SID, queues[SID], rt), rt, reader, proc


async def _withdraw(handle, rt, reader, proc, text: str, answer: dict | None):
    """Run ``withdraw_steer(text)`` against a reader that feeds *answer* to its request."""
    task = await _start_reader(rt)
    try:
        proc.stdin.write.reset_mock()
        call = asyncio.ensure_future(handle.withdraw_steer(text))
        if answer is not None:
            await async_wait_until(lambda: proc.stdin.write.called or call.done())
            if proc.stdin.write.called:
                (sent,) = _written(proc)
                _feed(reader, {"id": sent["id"], **answer})
        return await _bounded(call, what="the withdraw's answer")
    finally:
        await _stop_reader(task)


async def _steered(handle, proc, text: str, **kwargs) -> dict:
    """Send *text* as a steer and return the params it was written with."""
    proc.stdin.write.reset_mock()
    assert await handle.steer(text, **kwargs) is True
    (sent,) = _written(proc)
    return sent["params"]


class TestTheCapability:
    def test_an_advertising_kas_process_offers_it(self):
        handle, *_ = _handle()

        assert handle.supports_steer_withdraw is True
        assert handle.supports_steer_retract is True

    def test_a_kas_process_that_does_not_advertise_it_is_not_offered_it(self):
        handle, *_ = _handle(init={"agentCapabilities": {"_meta": {"kiro": {}}}})

        assert handle.supports_steer_withdraw is False
        assert handle.supports_steer_retract is False

    def test_kiro_cli_is_not_offered_it_even_if_it_advertised_it(self):
        handle, *_ = _handle(backend=ACP_BACKEND_KIRO)

        assert handle.supports_steer_withdraw is False

    @pytest.mark.parametrize(
        "init",
        [
            {},
            {"agentCapabilities": None},
            {"agentCapabilities": {"_meta": {"kiro": {"steerWithdraw": "true"}}}},
            {"agentCapabilities": {"_meta": {"kiro": {"steerWithdraw": 1}}}},
        ],
    )
    def test_only_a_literal_true_advertises_it(self, init):
        assert steer_withdraw_advertised(init) is False

    @pytest.mark.parametrize(
        "result,expected",
        [
            ({"withdrawn": True, "messageId": "steer-a"}, True),
            ({"withdrawn": False, "messageId": "steer-a"}, False),
            ({"withdrawn": "true"}, False),
            (None, False),
            (["withdrawn"], False),
        ],
    )
    def test_only_a_literal_true_answer_is_a_withdraw(self, result, expected):
        assert steer_withdrawn(result) is expected


class TestTheSteerId:
    @pytest.mark.asyncio
    async def test_a_users_steer_is_sent_under_an_id_of_its_own(self):
        handle, _, _, proc = _handle()

        first = await _steered(handle, proc, "use the blue fleet")
        second = await _steered(handle, proc, "and log it")

        assert first["messageId"].startswith("steer-")
        assert second["messageId"].startswith("steer-")
        assert first["messageId"] != second["messageId"]

    @pytest.mark.asyncio
    async def test_an_automation_steer_gets_no_id(self):
        handle, _, _, proc = _handle()

        params = await _steered(handle, proc, "a scheduled note", origin=STEER_ORIGIN_AUTOMATION)

        assert "messageId" not in params

    @pytest.mark.asyncio
    async def test_a_host_without_the_request_sends_the_steer_as_before(self):
        handle, _, _, proc = _handle(init={})

        params = await _steered(handle, proc, "use the blue fleet")

        assert "messageId" not in params

    @pytest.mark.asyncio
    async def test_the_ids_kept_are_bounded(self):
        handle, _, _, proc = _handle()

        for i in range(MAX_WITHDRAWABLE_STEERS + 5):
            await _steered(handle, proc, f"steer {i}")

        assert (
            sum(len(ids) for ids in handle._steer_withdraw_ids.values()) == MAX_WITHDRAWABLE_STEERS
        )
        assert "steer 0" not in handle._steer_withdraw_ids

    @pytest.mark.asyncio
    async def test_steers_with_the_same_text_keep_an_id_each_and_the_oldest_is_named(self):
        handle, rt, reader, proc = _handle()
        first = await _steered(handle, proc, "ok")
        second = await _steered(handle, proc, "ok")

        result = await _withdraw(
            handle,
            rt,
            reader,
            proc,
            "ok",
            {"result": {"withdrawn": True, "messageId": first["messageId"]}},
        )

        assert result is True
        (sent,) = _written(proc)
        assert sent["params"]["messageId"] == first["messageId"]
        assert handle._steer_withdraw_ids == {"ok": [second["messageId"]]}


class TestTheRequest:
    @pytest.mark.asyncio
    async def test_it_names_the_steers_own_id_and_reads_a_withdraw(self):
        handle, rt, reader, proc = _handle()
        params = await _steered(handle, proc, "use the blue fleet")

        result = await _withdraw(
            handle,
            rt,
            reader,
            proc,
            "use the blue fleet",
            {"result": {"withdrawn": True, "messageId": params["messageId"]}},
        )

        assert result is True
        (sent,) = _written(proc)
        assert sent["method"] == METHOD_SESSION_STEER_WITHDRAW
        assert sent["params"] == {"sessionId": SID, "messageId": params["messageId"]}
        assert "use the blue fleet" not in handle._steer_withdraw_ids

    @pytest.mark.asyncio
    async def test_a_steer_the_turn_read_first_is_not_withdrawn(self):
        handle, rt, reader, proc = _handle()
        params = await _steered(handle, proc, "use the blue fleet")

        result = await _withdraw(
            handle,
            rt,
            reader,
            proc,
            "use the blue fleet",
            {"result": {"withdrawn": False, "messageId": params["messageId"]}},
        )

        assert result is False
        assert handle.supports_steer_withdraw is True

    @pytest.mark.asyncio
    async def test_a_steer_sent_under_no_id_sends_nothing(self):
        handle, rt, reader, proc = _handle()

        result = await _withdraw(handle, rt, reader, proc, "never sent", None)

        assert result is False
        proc.stdin.write.assert_not_called()

    @pytest.mark.asyncio
    async def test_a_refused_request_stops_the_offer_and_sends_nothing_again(self):
        handle, rt, reader, proc = _handle()
        await _steered(handle, proc, "use the blue fleet")

        result = await _withdraw(
            handle,
            rt,
            reader,
            proc,
            "use the blue fleet",
            {"error": {"code": -32601, "message": "Method not found"}},
        )

        assert result is False
        assert handle.supports_steer_withdraw is False
        assert handle.supports_steer_retract is False
        proc.stdin.write.reset_mock()
        assert await handle.withdraw_steer("use the blue fleet") is False
        proc.stdin.write.assert_not_called()

    @pytest.mark.asyncio
    async def test_no_answer_in_time_is_unknown_and_forgotten(self):
        handle, rt, reader, proc = _handle()
        await _steered(handle, proc, "use the blue fleet")

        with patch("kiro_crew.acp.session_handle_steering.STEER_WITHDRAW_ANSWER_WAIT_SECS", 0.0):
            result = await _withdraw(handle, rt, reader, proc, "use the blue fleet", None)

        assert result is None
        assert proc.stdin.write.called
        assert rt._pending_requests == {}


class TestTheEngineReports:
    """A steer the engine reports read or cleared cannot be taken back, so its id is dropped."""

    @staticmethod
    def _report(kind: str, **fields) -> dict:
        return {"sessionUpdate": "session_info_update", "_meta": {"kiro": {"kind": kind, **fields}}}

    @pytest.mark.asyncio
    async def test_an_injected_steer_is_forgotten(self):
        handle, _, _, proc = _handle()
        params = await _steered(handle, proc, "use the blue fleet")

        handle._handle_kas_session_info(
            self._report("steering_injected", messageId=params["messageId"], content="x")
        )

        assert "use the blue fleet" not in handle._steer_withdraw_ids

    @pytest.mark.asyncio
    async def test_a_cleared_steer_is_forgotten_and_the_rest_kept(self):
        handle, _, _, proc = _handle()
        gone = await _steered(handle, proc, "use the blue fleet")
        await _steered(handle, proc, "and log it")

        handle._handle_kas_session_info(
            self._report("steering_cleared", messageIds=[gone["messageId"]])
        )

        assert list(handle._steer_withdraw_ids) == ["and log it"]

    @pytest.mark.asyncio
    async def test_a_cleared_steer_is_reported_withdrawn_with_its_text(self):
        handle, _, _, proc = _handle()
        gone = await _steered(handle, proc, "use the blue fleet")

        events = handle._handle_kas_session_info(
            self._report("steering_cleared", messageIds=[gone["messageId"], "steer-not-ours"])
        )

        assert [(e.kind, e.text) for e in events] == [
            (EVENT_STEER_CLEARED, ""),
            (EVENT_STEER_WITHDRAWN, "use the blue fleet"),
        ]

    @pytest.mark.asyncio
    async def test_a_malformed_report_forgets_nothing(self):
        handle, _, _, proc = _handle()
        await _steered(handle, proc, "use the blue fleet")

        handle._handle_kas_session_info(self._report("steering_cleared", messageIds="steer-x"))

        assert list(handle._steer_withdraw_ids) == ["use the blue fleet"]


def test_the_live_capture_settles_only_the_withdrawn_steer():
    """Replay the capture's steering reports through the handle that sent its two steers."""
    frames = [json.loads(line) for line in _FIXTURE.read_text().splitlines() if line.strip()]
    answers = [
        f["result"]
        for f in frames
        if isinstance(f.get("result"), dict) and "withdrawn" in f["result"]
    ]
    handle, *_ = _handle()
    handle._steer_withdraw_ids = {
        "Reply with the word APPLE.": ["steer-capture-a"],
        "Reply with the word BANANA.": ["steer-capture-b"],
    }

    withdrawn = []
    for frame in frames:
        update = (frame.get("params") or {}).get("update") or {}
        if (
            frame.get("method") == "session/update"
            and update.get("sessionUpdate") == "session_info_update"
        ):
            withdrawn += [
                e.text
                for e in handle._handle_kas_session_info(update)
                if e.kind == EVENT_STEER_WITHDRAWN
            ]

    assert [a["withdrawn"] for a in answers] == [True, False]
    assert withdrawn == ["Reply with the word APPLE."]
    assert handle._steer_withdraw_ids == {}
