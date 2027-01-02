"""A ``json_schema`` turn that ran out of time after it handed a result in
(``crew_api_response_answer``). The turn is the stand-in of ``test_crew_api_responses.py``.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from test_crew_api_response_stream import _ask_stream, _deltas, _types
from test_crew_api_responses import _hermetic_home  # noqa: F401 -- autouse fixture
from test_crew_api_responses import _ask, _no_slot_left, _valid
from test_crew_api_responses import client as _responses_client
from test_crew_api_responses_json_schema import ASKED, GOOD, _text, _turn

from kiro_crew.dashboard import crew_api_responses as responses
from kiro_crew.dashboard.crew_api_response_records import STORE_KEY
from kiro_crew.dashboard.turn_dispatch import TurnTimeoutError

client = _responses_client  # the route fixture of the POST /v1/responses tests


def _out_of_time(client, monkeypatch, results: list[Any]) -> Any:
    """A turn that hands *results* in, one entry an attempt, the last one cut at its limit."""
    turn = _turn(client, monkeypatch, results)

    async def cut(*args: Any, **kwargs: Any) -> None:
        await turn(*args, **kwargs)
        if not turn.results:
            raise TurnTimeoutError(300)

    monkeypatch.setattr(responses, "_run_chat", cut)
    return turn


LAST = {**GOOD, "score": 3}


@pytest.mark.asyncio
@pytest.mark.parametrize("results", [[[GOOD, LAST, {"verdict": "approve"}]], [None, [GOOD, LAST]]])
async def test_a_turn_out_of_time_gives_the_last_matching_result(
    client, monkeypatch, results
) -> None:
    _out_of_time(client, monkeypatch, results)
    response, body = await _ask(client, ASKED)
    assert response.status == 200, body
    _valid("Response", body)
    assert body["status"] == "incomplete"
    assert body["incomplete_details"] == {"reason": "turn_time_limit"}
    assert json.loads(_text(body)) == LAST
    assert body["output"][0]["status"] == "incomplete"
    record = client.app[STORE_KEY].load(body["id"])
    assert record is not None and record["response"] == body
    _no_slot_left(client)


@pytest.mark.asyncio
async def test_a_turn_out_of_time_with_no_result_gives_none(client, monkeypatch) -> None:
    _out_of_time(client, monkeypatch, [{"verdict": "approve"}])
    _response, body = await _ask(client, ASKED)
    assert body["incomplete_details"] == {"reason": "turn_time_limit"}
    assert body["output"] == []


@pytest.mark.asyncio
async def test_a_stream_out_of_time_sends_the_result_and_ends_incomplete(
    client, monkeypatch
) -> None:
    _out_of_time(client, monkeypatch, [GOOD])
    _response, events = await _ask_stream(client, {**ASKED, "stream": True})
    assert json.loads(_deltas(events)) == GOOD
    assert _types(events)[-1] == "response.incomplete"
    assert json.loads(_text(events[-1]["response"])) == GOOD
