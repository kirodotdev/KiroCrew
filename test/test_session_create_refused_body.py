"""A create whose body never parses is refused as main refuses it, switch on or off."""

from __future__ import annotations

import asyncio
import json

import pytest
from chat_test_helpers import _make_state
from member_memory_helpers import make_request

from kiro_crew.dashboard import create_rate_limit
from kiro_crew.dashboard.chat_utils import slot_history_key
from kiro_crew.dashboard.handlers.session_control import api_session_control_create


@pytest.fixture(autouse=True)
def _fresh_create_budget():
    create_rate_limit.reset_for_tests()
    yield
    create_rate_limit.reset_for_tests()


def _refusal(tmp_path, body, *, bad_json: bool) -> tuple[int, str]:
    state = _make_state(tmp_path)
    caller = state.get_or_create_slot("chat-1")

    async def go():
        request = make_request(
            state,
            "/api/session-control/create",
            body=body,
            internal=True,
            session=slot_history_key(caller),
        )
        if bad_json:

            async def _broken():
                raise ValueError("not json")

            request.json = _broken  # type: ignore[method-assign]
        return await api_session_control_create(request)

    response = asyncio.run(go())
    return response.status, json.loads(response.text)["code"]


@pytest.mark.parametrize(
    ("body", "bad_json", "code"),
    [([], False, "invalid_body"), ({}, True, "invalid_json")],
    ids=["array", "invalid-json"],
)
@pytest.mark.parametrize("fabric", [False, True], ids=["off", "on"])
def test_an_unparsed_body_is_refused_with_main_code(
    tmp_path, request, fabric, body, bad_json, code
) -> None:
    if fabric:
        request.getfixturevalue("runtime_fabric_on")
    assert _refusal(tmp_path, body, bad_json=bad_json) == (400, code)
