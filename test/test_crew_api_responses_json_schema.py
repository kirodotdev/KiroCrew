"""``text.format: json_schema`` on ``POST /v1/responses``: the answer as data.

The route runs over the stand-in turn of ``test_crew_api_responses.py``. The stand-in
hands its result to the gateway as the ``submit_result`` tool would: through
``crew_api_structured_output.submit`` on the turn's own session.
"""

from __future__ import annotations

import asyncio
import itertools
import json
import re
import threading
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from test_crew_api_response_stream import _ask_stream, _deltas, _types
from test_crew_api_responses import _hermetic_home  # noqa: F401 -- autouse fixture
from test_crew_api_responses import (
    ASK,
    _ask,
    _contract_error,
    _no_slot_left,
    _Turn,
    _valid,
)
from test_crew_api_responses import client as _responses_client

from kiro_crew.dashboard import crew_api_response_answer as answers
from kiro_crew.dashboard import crew_api_responses as responses
from kiro_crew.dashboard import crew_api_structured_output as structured
from kiro_crew.dashboard import turn_credit_cap
from kiro_crew.dashboard.crew_api_response_records import STORE_KEY
from kiro_crew.dashboard.handlers import crew_api_turn_result
from kiro_crew.dashboard.state import is_stop_event_row, parse_cls_meta
from kiro_crew.dashboard.turn_dispatch import TurnTimeoutError
from kiro_crew.mcp_shared_listing import within_policy
from kiro_crew.mcp_shared_policy import ToolPolicy, parse_result_tool
from kiro_crew.mcp_tools import build_tool_list, build_tool_names
from kiro_crew.mcp_tools.catalog.result import RESULT_TOOL
from kiro_crew.prompt_segments import SOURCE_INJECTED, segments_of
from kiro_crew.testing.synthetic_credentials import github_classic
from kiro_crew.testing.wait import await_until
from kiro_crew.validation import _MCP_ARGS_MAX_STRING
from kiro_crew.validation_parts import json_schema_args
from kiro_crew.validation_parts.json_schema_args import _PATTERN_MAX_LEN, _PATTERN_VALUE_MAX_LEN

client = _responses_client  # the route fixture of the POST /v1/responses tests

#: The tool error a string gets when the regex engine says it does not match.
NO_MATCH = "does not match pattern"


@pytest.fixture
def _real_pattern_child() -> None:
    """Opt a test out of ``_in_process_pattern_search``: it runs the real bounded child."""


@pytest.fixture(autouse=True)
def _in_process_pattern_search(request, _floor_monkeypatch) -> None:
    """Answer each schema pattern check with ``re.search`` in process, under the same
    caps as the bounded child, so a slow interpreter start cannot turn a check into
    the fail-closed ``None``. The real child runs in one test only."""
    if "_real_pattern_child" in request.fixturenames:
        return

    def search(pattern: str, value: str, *, max_value_len: int = _PATTERN_VALUE_MAX_LEN, **_: Any):
        if len(pattern) > _PATTERN_MAX_LEN or len(value) > max_value_len:
            return None
        try:
            return re.search(pattern, value) is not None
        except re.error:
            return None

    _floor_monkeypatch.setattr(json_schema_args, "_bounded_pattern_search", search)


SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "verdict": {"type": "string", "enum": ["approve", "reject"]},
        "reasons": {"type": "array", "items": {"type": "string"}, "maxItems": 5},
        "score": {"type": "integer", "minimum": 0, "maximum": 10},
    },
    "required": ["verdict", "reasons"],
    "additionalProperties": False,
}
FORMAT = {"type": "json_schema", "name": "review_verdict", "schema": SCHEMA, "strict": True}
ASKED = {**ASK, "text": {"format": FORMAT}}
GOOD = {"verdict": "approve", "reasons": ["tests cover it"], "score": 8}


class _ResultTurn(_Turn):
    """A stand-in turn that hands each of *results* in turn to the gateway, one per
    turn the route starts; ``None`` hands nothing, a list hands each one."""

    def __init__(self, results: list[Any]) -> None:
        super().__init__([("chunk", "Here is my review.", None)])
        self.results = list(results)
        self.answers: list[str | None] = []

    async def __call__(self, state: Any, slot: Any, message: str, **kwargs: Any) -> None:
        given = self.results.pop(0) if self.results else None
        for result in given if isinstance(given, list) else [given]:
            if result is not None:
                turn = structured.turn_of(slot)
                assert turn is not None
                self.answers.append(structured.submit(turn, result))
        await super().__call__(state, slot, message, **kwargs)


def _turn(client, monkeypatch, results: list[Any]) -> _ResultTurn:
    turn = _ResultTurn(results)
    monkeypatch.setattr(responses, "_run_chat", turn)
    client.turn = turn
    return turn


def _text(body: dict[str, Any]) -> str:
    (item,) = body["output"]
    (part,) = item["content"]
    return str(part["text"])


# ── the format a request sends ──────────────────────────────────────────────


def test_a_json_schema_format_is_parsed_and_kept_on_the_request() -> None:
    parsed = responses.parse_request({**ASKED, "text": {"format": {**FORMAT, "description": "d"}}})
    assert parsed.output_format == structured.ResultFormat("review_verdict", SCHEMA, SCHEMA, "d")
    assert parsed.ignored == []
    assert responses.parse_request(ASK).output_format is None


@pytest.mark.parametrize(
    "change",
    [
        {"name": None},
        {"name": ""},
        {"name": "has space"},
        {"name": "n" * 65},
        {"schema": None},
        {"schema": {}},
        {"schema": {"type": "array", "items": {"type": "string"}}},
        {"schema": {"type": "object", "properties": {"a": {"oneOf": [{"type": "string"}]}}}},
        {"schema": {"type": "object", "properties": {"a": {"$ref": "#/$defs/x"}}}},
        {"schema": {"type": "object", "properties": {"a": {"type": 7}}}},
        {"schema": {"type": "object", "properties": {"a": "string"}}},
        {"schema": {"type": "object", "properties": {"a": {"type": "string", "pattern": "("}}}},
        {
            "schema": {
                "type": "object",
                "properties": {"a": {"type": "string", "pattern": "a" * 513}},
            }
        },
        {"description": 3},
        {"strict": "yes"},
        {"unknown": 1},
    ],
)
def test_a_format_the_gateway_cannot_run_is_a_400(change) -> None:
    with pytest.raises(responses.Refusal) as caught:
        responses.parse_request({**ASK, "text": {"format": {**FORMAT, **change}}})
    assert (caught.value.status, caught.value.code) == (400, "invalid_request")


def _nested(levels: int) -> dict[str, Any]:
    schema: dict[str, Any] = {"type": "string"}
    for _ in range(levels - 1):
        schema = {"type": "object", "properties": {"x": schema}}
    return schema


def test_the_schema_nests_at_most_five_levels_and_names_at_most_100_properties() -> None:
    def parse(schema: dict[str, Any]) -> None:
        responses.parse_request({**ASK, "text": {"format": {**FORMAT, "schema": schema}}})

    parse(_nested(5))
    with pytest.raises(responses.Refusal):
        parse(_nested(6))
    many = {f"p{n}": {"type": "string"} for n in range(100)}
    parse({"type": "object", "properties": many})
    with pytest.raises(responses.Refusal):
        parse({"type": "object", "properties": {**many, "one_more": {"type": "string"}}})


def test_the_request_contract_accepts_the_format() -> None:
    _valid("CreateResponseRequest", ASKED)


# ── the session's tool ──────────────────────────────────────────────────────


def test_no_session_lists_the_result_tool_unless_its_policy_gives_it() -> None:
    assert RESULT_TOOL in build_tool_names()
    assert RESULT_TOOL not in [tool["name"] for tool in build_tool_list()]
    plain = ToolPolicy(frozenset(), "")
    assert within_policy("kirocrew-core", [{"name": "wait"}], plain) == [{"name": "wait"}]


def test_a_result_turns_session_lists_the_tool_with_the_requests_schema() -> None:
    slot = type("Slot", (), {})()
    result_format = structured.parse_format(FORMAT)
    structured.attach(slot, result_format)
    answer = structured.with_result_tool(None, slot)
    assert answer is not None
    policy = ToolPolicy(
        frozenset({"wait"}),
        "",
        included={"kirocrew-core": frozenset({"wait"})},
        result_tool=parse_result_tool(answer["result_tool"]),
    )
    # The agent's own policy narrows the server to nothing; the turn's tool stays.
    (tool,) = within_policy("kirocrew-core", [{"name": "wait"}], policy)
    assert tool["name"] == RESULT_TOOL
    assert tool["inputSchema"] == SCHEMA
    assert "review_verdict" in tool["description"]
    assert within_policy("kirocrew-cron", [{"name": "cron_add"}], policy) == [{"name": "cron_add"}]
    assert structured.with_result_tool({"exclude": ["x"]}, slot)["exclude"] == ["x"]
    assert structured.with_result_tool({"exclude": ["x"]}, object()) == {"exclude": ["x"]}


@pytest.mark.parametrize(
    "entry", [RESULT_TOOL, f"@kirocrew-core/{RESULT_TOOL}", "@kirocrew-core/*"]
)
def test_an_explicit_exclude_withholds_the_result_tool_from_the_list(entry: str) -> None:
    slot = type("Slot", (), {})()
    structured.attach(slot, structured.parse_format(FORMAT))
    answer = structured.with_result_tool(None, slot)
    assert answer is not None
    policy = ToolPolicy(
        frozenset({entry}), "", result_tool=parse_result_tool(answer["result_tool"])
    )
    listed = within_policy("kirocrew-core", [{"name": "wait"}], policy)
    assert RESULT_TOOL not in [tool["name"] for tool in listed]


@pytest.mark.parametrize(
    "raw",
    [None, "tool", {"name": "other", "description": "", "inputSchema": {}}, {"name": RESULT_TOOL}],
)
def test_a_result_tool_of_another_shape_lists_nothing(raw) -> None:
    assert parse_result_tool(raw) is None


def test_arguments_are_checked_against_the_schema() -> None:
    turn = structured.ResultTurn(structured.parse_format(FORMAT))
    assert structured.submit(turn, {"verdict": "maybe", "reasons": []}) is not None
    assert structured.submit(turn, {"verdict": "approve"}) == "arguments.reasons: required"
    assert structured.submit(turn, {**GOOD, "extra": 1}) is not None
    assert turn.result is None
    assert structured.submit(turn, {**GOOD, "score": 8.0}) is None
    # The result is the value the agent sent: 8.0 passes as an integer and stays 8.0.
    assert turn.result == GOOD and isinstance(turn.result["score"], float)


# ── the route that keeps a result ───────────────────────────────────────────


class _Slots:
    def __init__(self, slots: dict[str, Any]) -> None:
        self._slots = slots

    def get_slot(self, key: str) -> Any:
        return self._slots.get(key)


@web.middleware
async def _internal(request: web.Request, handler: Any) -> web.StreamResponse:
    """Stands in for token auth: the internal secret matched unless the test says not."""
    request["internal_auth"] = not request.headers.get("X-Test-No-Secret")
    return await handler(request)


@pytest.mark.asyncio
async def test_the_route_keeps_a_result_only_for_the_callers_own_turn(monkeypatch) -> None:
    def _attested(_request: Any, key: str) -> bool:
        return key != "dashboard:other"

    monkeypatch.setattr(crew_api_turn_result, "session_key_is_attested", _attested)
    slot = type("Slot", (), {})()
    turn = structured.attach(slot, structured.parse_format(FORMAT))
    app = web.Application(middlewares=[_internal])
    app["state"] = _Slots({"resp-1": slot, "plain": type("Slot", (), {})()})
    app.router.add_post("/api/crew-api/turn-result", crew_api_turn_result.api_crew_api_turn_result)
    async with TestClient(TestServer(app)) as http:

        async def call(key: str, body: Any, **headers: str) -> tuple[int, dict[str, Any]]:
            answer = await http.post(
                "/api/crew-api/turn-result", json=body, headers={"X-Session-Key": key, **headers}
            )
            return answer.status, await answer.json()

        no_secret = {"X-Test-No-Secret": "1"}
        assert (await call("dashboard:resp-1", {"arguments": GOOD}, **no_secret))[0] == 403
        assert (await call("dashboard:other", {"arguments": GOOD}))[0] == 403
        assert (await call("dashboard:plain", {"arguments": GOOD}))[0] == 404
        assert (await call("subagent:x", {"arguments": GOOD}))[0] == 404
        assert (await call("dashboard:resp-1", {"arguments": "x"}))[0] == 400
        status, wrong = await call("dashboard:resp-1", {"arguments": {"verdict": "approve"}})
        assert (status, wrong["error"]) == (422, "arguments.reasons: required")
        assert turn.result is None
        assert await call("dashboard:resp-1", {"arguments": GOOD}) == (200, {"ok": True})
        assert turn.result == GOOD


@pytest.mark.asyncio
async def test_the_route_checks_a_result_on_its_own_pool(monkeypatch) -> None:
    # A ``pattern`` check runs child processes for seconds; on the default executor a
    # few app turns would hold every worker the rest of the gateway shares.
    monkeypatch.setattr(crew_api_turn_result, "session_key_is_attested", lambda *_a: True)
    threads: list[str] = []
    real_submit = structured.submit

    def _submit(turn: Any, arguments: dict[str, Any], **given: Any) -> str | None:
        threads.append(threading.current_thread().name)
        return real_submit(turn, arguments, **given)

    monkeypatch.setattr(structured, "submit", _submit)
    slot = type("Slot", (), {})()
    structured.attach(slot, structured.parse_format(FORMAT))
    app = web.Application(middlewares=[_internal])
    app["state"] = _Slots({"resp-1": slot})
    app.router.add_post("/api/crew-api/turn-result", crew_api_turn_result.api_crew_api_turn_result)
    async with TestClient(TestServer(app)) as http:
        answer = await http.post(
            "/api/crew-api/turn-result",
            json={"arguments": GOOD},
            headers={"X-Session-Key": "dashboard:resp-1"},
        )
        assert answer.status == 200
    assert len(threads) == 1 and threads[0].startswith("mc-result"), threads


def _result_app(monkeypatch, format_: dict[str, Any]) -> tuple[web.Application, Any]:
    """The route alone, serving one session that wants *format_*, and its result turn."""
    monkeypatch.setattr(crew_api_turn_result, "session_key_is_attested", lambda *_a: True)
    slot = type("Slot", (), {})()
    turn = structured.attach(slot, structured.parse_format(format_))
    app = web.Application(middlewares=[_internal])
    app["state"] = _Slots({"resp-1": slot})
    app.router.add_post("/r", crew_api_turn_result.api_crew_api_turn_result)
    return app, turn


@pytest.mark.asyncio
@pytest.mark.parametrize("older_is", ["good", "refused", "out of time"])
async def test_an_older_call_that_ends_later_never_replaces_a_newer_result(
    monkeypatch, older_is
) -> None:
    app, turn = _result_app(monkeypatch, FORMAT)
    clock = [1000.0]
    monkeypatch.setattr(structured, "_now", lambda: clock[0])
    real = structured.validate_mcp_tool_arguments
    loop, checking, release = asyncio.get_running_loop(), asyncio.Event(), threading.Event()

    def held(arguments: Any, schema: Any, **given: Any) -> None:
        if arguments["reasons"] == ["old"]:
            loop.call_soon_threadsafe(checking.set)
            assert release.wait(timeout=30)
        real(arguments, schema, **given)

    monkeypatch.setattr(structured, "validate_mcp_tool_arguments", held)
    async with TestClient(TestServer(app)) as http:

        async def call(reason: str, **more: Any) -> tuple[int, dict[str, Any]]:
            answer = await http.post(
                "/r",
                json={"arguments": {**GOOD, "reasons": [reason], **more}},
                headers={"X-Session-Key": "dashboard:resp-1"},
            )
            return answer.status, await answer.json()

        older = asyncio.create_task(call("old", score=99 if older_is == "refused" else 8))
        try:
            await await_until(checking, what="the older call's check")
            assert await call("new") == (200, {"ok": True})
            clock[0] += structured.CHECK_SECS if older_is == "out of time" else 0
        finally:
            release.set()
        status, said = await await_until(older, what="the older call")
    assert (status, said) == (200, {"ok": True, "superseded": True})
    assert turn.result == {**GOOD, "reasons": ["new"]}


@pytest.mark.asyncio
async def test_a_call_no_worker_took_in_time_is_answered_and_never_checked(monkeypatch) -> None:
    app, turn = _result_app(monkeypatch, FORMAT)
    release = threading.Event()
    checked: list[Any] = []
    # The call arrives at the first reading; at every later one its time is up.
    readings = itertools.chain([1000.0], itertools.repeat(1000.0 + structured.CHECK_SECS))
    monkeypatch.setattr(structured, "_now", lambda: next(readings))
    monkeypatch.setattr(structured, "submit", lambda *_a, **_k: checked.append(_a))
    pool = crew_api_turn_result.result_check_executor()
    held = [pool.submit(release.wait, 30) for _ in range(pool._max_workers)]
    try:
        async with TestClient(TestServer(app)) as http:
            answer = await http.post(
                "/r", json={"arguments": GOOD}, headers={"X-Session-Key": "dashboard:resp-1"}
            )
            said = await answer.json()
    finally:
        release.set()
    assert all(worker.result(timeout=30) for worker in held)
    assert (answer.status, said["code"]) == (422, "invalid_result")
    assert "not checked within" in said["error"]
    assert pool.submit(lambda: True).result(timeout=30)  # the pool went on past it
    assert checked == []
    assert turn.result is None


def test_a_result_that_redaction_changes_takes_one_check_per_string(monkeypatch) -> None:
    monkeypatch.setattr(structured, "MAX_PATTERN_CHECKS", 3)
    searched: list[str] = []

    def search(_pattern: str, value: str, **_given: Any) -> bool:
        searched.append(value)
        return True

    monkeypatch.setattr(json_schema_args, "_bounded_pattern_search", search)
    schema = {
        "type": "object",
        "properties": {**_PATTERNED["properties"], "note": {"type": "string"}},
    }
    turn = structured.ResultTurn(structured.parse_format({**FORMAT, "schema": schema}))
    given = {"ids": ["a1", "a2", "a3"], "note": f"token {github_classic()}"}
    assert structured.submit(turn, given) is None
    assert turn.result is not None and turn.result != given
    assert searched == ["a1", "a2", "a3"]


def _noted(note: dict[str, Any], **more: Any) -> structured.ResultTurn:
    """A turn whose result has patterned ``ids``, a ``note`` of schema *note*, and *more*."""
    properties = {**_PATTERNED["properties"], **more, "note": {"type": "string", **note}}
    schema = {"type": "object", "properties": properties}
    return structured.ResultTurn(structured.parse_format({**FORMAT, "schema": schema}))


def _counted_searches(monkeypatch) -> list[str]:
    """The strings the pattern checks match from here on, in order."""
    real = json_schema_args._bounded_pattern_search
    searched: list[str] = []

    def search(pattern: str, value: str, **given: Any) -> bool | None:
        searched.append(value)
        return real(pattern, value, **given)

    monkeypatch.setattr(json_schema_args, "_bounded_pattern_search", search)
    return searched


def test_a_length_error_that_masking_would_hide_is_answered_and_the_kept_result_stays() -> None:
    token = github_classic()
    limit = len(token) - 1
    assert len(structured._redact(token)) <= limit  # the marker alone would fit
    turn = _noted({"maxLength": limit})
    first = {"ids": ["a1"], "note": "fine"}
    assert structured.submit(turn, first, call=1) is None
    refused = structured.submit(turn, {"ids": ["a1"], "note": token}, call=2)
    assert refused == f"arguments.note: exceeds maxLength {limit}"
    assert turn.result == first


def test_a_field_error_beside_a_masked_note_is_answered_without_a_word_on_masking(
    monkeypatch,
) -> None:
    searched = _counted_searches(monkeypatch)
    turn = _noted({}, score={"type": "integer", "maximum": 10})
    ids = [f"a{n}" for n in range(structured.MAX_PATTERN_CHECKS // 2 + 1)]
    given = {"ids": ids, "score": 11, "note": f"token {github_classic()}"}
    refused = str(structured.submit(turn, given))
    assert refused.startswith("arguments.score: ") and "mask" not in refused
    assert searched == ids
    assert turn.result is None


def test_a_masked_note_leaves_the_whole_pattern_limit_to_the_other_strings(monkeypatch) -> None:
    searched = _counted_searches(monkeypatch)
    turn = _noted({})
    ids = [f"a{n}" for n in range(structured.MAX_PATTERN_CHECKS)]
    assert structured.submit(turn, {"ids": ids, "note": f"token {github_classic()}"}) is None
    assert turn.result is not None and turn.result["ids"] == ids
    assert searched == ids


def test_what_was_sent_past_the_pattern_limit_gets_the_limits_own_message(monkeypatch) -> None:
    monkeypatch.setattr(structured, "MAX_PATTERN_CHECKS", 3)
    turn = _noted({})
    given = {"ids": ["a1", "a2", "a3", "a4"], "note": f"token {github_classic()}"}
    refused = str(structured.submit(turn, given))
    assert "at most 3 pattern checks" in refused and "masks" not in refused
    assert turn.result is None


@pytest.mark.parametrize(("limit", "said"), [(4, "at most 4 pattern checks"), (5, None)])
def test_the_two_checks_of_a_masked_result_share_one_limit(monkeypatch, limit, said) -> None:
    monkeypatch.setattr(structured, "MAX_PATTERN_CHECKS", limit)
    searched = _counted_searches(monkeypatch)
    turn = _noted({"pattern": "^token"})
    note = f"token {github_classic()}"
    answer = structured.submit(turn, {"ids": ["a1", "a2", "a3"], "note": note})
    # The note is matched as it was sent and as it is masked, each id once.
    sent = ["a1", "a2", "a3", note]
    if said is None:
        assert answer is None and turn.result is not None
        assert searched == [*sent, turn.result["note"]] and turn.result["note"] != note
    else:
        assert said in str(answer) and "masks" not in str(answer)
        assert searched == sent and turn.result is None


@pytest.mark.parametrize("in_time", [1, 0])
def test_the_two_checks_of_a_masked_result_share_one_deadline(monkeypatch, in_time) -> None:
    # The clock reads the number of searches: the deadline comes after *in_time* of them.
    searched = _counted_searches(monkeypatch)
    monkeypatch.setattr(structured, "_now", lambda: float(len(searched)))
    turn = _noted({"pattern": "^token"})
    given = {"note": f"token {github_classic()}"}
    refused = str(structured.submit(turn, given, deadline=in_time))
    assert structured._OUT_OF_TIME in refused and "masks" not in refused
    assert len(searched) == in_time
    assert turn.result is None


def test_a_mismatch_that_only_masking_makes_is_blamed_on_masking() -> None:
    token = github_classic()
    turn = _noted({"pattern": f"{token[-6:]}$"})
    refused = str(structured.submit(turn, {"ids": ["a1"], "note": token}))
    assert f"no longer matches the schema (arguments.note: {NO_MATCH}" in refused
    assert "Leave that text out" in refused and token not in refused
    assert turn.result is None


def test_a_property_name_is_blamed_on_masking_only_when_what_was_sent_matches() -> None:
    token = github_classic()
    turn = _noted({"maxLength": 5})
    assert "property name" in str(structured.submit(turn, {token: "x", "note": "fine"}))
    refused = structured.submit(turn, {token: "x", "note": "too long"})
    assert refused == "arguments.note: exceeds maxLength 5"
    assert turn.result is None


def test_an_older_call_is_kept_when_the_later_one_was_refused() -> None:
    turn = structured.ResultTurn(structured.parse_format(FORMAT))
    assert structured.submit(turn, {"verdict": "approve"}, call=2) is not None
    assert structured.submit(turn, GOOD, call=1) is None
    assert turn.result == GOOD


@pytest.mark.asyncio
async def test_a_check_that_runs_out_of_time_keeps_nothing_and_says_so(monkeypatch) -> None:
    app, turn = _result_app(monkeypatch, {**FORMAT, "schema": _PATTERNED})
    clock = [1000.0]
    searched: list[str] = []

    def slow(_pattern: str, value: str, **_given: Any) -> bool:
        searched.append(value)
        clock[0] += 1.5
        return True

    monkeypatch.setattr(structured, "_now", lambda: clock[0])
    monkeypatch.setattr(json_schema_args, "_bounded_pattern_search", slow)
    async with TestClient(TestServer(app)) as http:
        answer = await http.post(
            "/r",
            json={"arguments": {"ids": [f"a{n}" for n in range(200)]}},
            headers={"X-Session-Key": "dashboard:resp-1"},
        )
        status, said = answer.status, await answer.json()
    assert (status, said["code"]) == (422, "invalid_result")
    assert "20 seconds" in said["error"] and "not kept" in said["error"]
    assert turn.result is None
    # Checks at 0, 1.5 ... 19.5 s: the one that starts last ends 21 s after the call came.
    assert len(searched) == 14


def test_the_check_ends_before_the_tool_stops_waiting_for_its_answer() -> None:
    from kiro_crew.mcp_tools.result import WAIT_SECS

    # One pattern more can start just before the limit.
    assert structured.CHECK_SECS + 2 * json_schema_args._PATTERN_TIMEOUT_SECS < WAIT_SECS


@pytest.mark.asyncio
async def test_the_route_holds_an_escaped_result_to_its_utf8_size(monkeypatch) -> None:
    # The tool posts ``json.dumps`` with ``ensure_ascii``: each CJK character arrives as
    # six bytes, so a result under the UTF-8 limit can be a body far over it.
    monkeypatch.setattr(crew_api_turn_result, "session_key_is_attested", lambda *_a: True)
    slot = type("Slot", (), {})()
    turn = structured.attach(slot, structured.parse_format(FORMAT))
    app = web.Application(middlewares=[_internal])
    app["state"] = _Slots({"resp-1": slot})
    app.router.add_post("/api/crew-api/turn-result", crew_api_turn_result.api_crew_api_turn_result)
    async with TestClient(TestServer(app)) as http:

        async def call(reason: str) -> tuple[int, dict[str, Any]]:
            body = json.dumps({"arguments": {**GOOD, "reasons": [reason]}})
            answer = await http.post(
                "/api/crew-api/turn-result",
                data=body,
                headers={"X-Session-Key": "dashboard:resp-1", "Content-Type": "application/json"},
            )
            return answer.status, await answer.json()

        fits = "中" * 300_000  # 900,000 UTF-8 bytes; 1,800,000 bytes escaped
        assert await call(fits) == (200, {"ok": True})
        assert turn.result is not None and turn.result["reasons"] == [fits]
        status, wrong = await call("中" * 360_000)  # 1,080,000 UTF-8 bytes
        assert status == 422
        assert "exceeds" in wrong["error"]


# ── the answer ──────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_the_result_is_the_answer_as_json_and_the_prompt_asks_for_it(
    client, monkeypatch
) -> None:
    turn = _turn(client, monkeypatch, [GOOD])
    response, body = await _ask(client, ASKED)
    assert response.status == 200, body
    _valid("Response", body)
    assert body["status"] == "completed"
    assert json.loads(_text(body)) == GOOD
    (entered,) = turn.entered
    assert segments_of(entered["message"])[-1] == (
        SOURCE_INJECTED,
        "\n\n" + structured.instruction(structured.parse_format(FORMAT)),
    )
    record = client.app[STORE_KEY].load(body["id"])
    assert record is not None and record["response"] == body
    _no_slot_left(client)


@pytest.mark.asyncio
async def test_a_wrong_result_then_a_right_one_in_the_same_turn_is_the_answer(
    client, monkeypatch
) -> None:
    turn = _turn(client, monkeypatch, [[{"verdict": "approve"}, GOOD]])
    response, body = await _ask(client, ASKED)
    assert response.status == 200, body
    assert turn.answers == ["arguments.reasons: required", None]
    assert json.loads(_text(body)) == GOOD
    assert len(turn.entered) == 1


@pytest.mark.asyncio
async def test_a_turn_without_a_result_is_asked_once_more(client, monkeypatch) -> None:
    turn = _turn(client, monkeypatch, [None, GOOD])
    response, body = await _ask(client, ASKED)
    assert response.status == 200, body
    assert body["status"] == "completed"
    assert json.loads(_text(body)) == GOOD
    first, nudge = turn.entered
    assert nudge["slot"] is first["slot"]
    assert segments_of(nudge["message"]) == ((SOURCE_INJECTED, structured.NUDGE),)
    assert nudge["kwargs"] == {
        "_directive_user_origin": True,
        "_directive_owner_origin": True,
        "_message_is_typed": False,
        "_commands_off": False,
        "_expansions_off": False,
        "_capped_request": True,
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("own", [True, False], ids=["request", "queued_message"])
@pytest.mark.parametrize("cap", [None, 5.0], ids=["no_cap", "capped"])
async def test_only_the_requests_engine_cancel_continuation_spends_its_json_retry(
    client, monkeypatch, own, cap
) -> None:
    turn = _turn(client, monkeypatch, [None, GOOD])
    run = turn.__call__

    async def continued(state: Any, slot: Any, message: str, **kwargs: Any) -> None:
        if not turn.entered:
            slot._max_credits = cap
            running = SimpleNamespace(slot=slot, turn_exit=SimpleNamespace(capped_from=None))
            turn_credit_cap.started(running, own, ())
            slot._queue.append({"id": "continued"})
            turn_credit_cap.mark_cancel_continuation(running, "continued")
            slot._queue.pop()
            slot._max_credits = slot._request_error = None
            structured.turn_of(slot).writer_is_request = True
        await run(state, slot, message, **kwargs)

    monkeypatch.setattr(responses, "_run_chat", continued)
    _response, body = await _ask(client, ASKED)
    if own:
        assert body["incomplete_details"] == {"reason": "output_schema_mismatch"}
        assert len(turn.entered) == 1
    else:
        assert json.loads(_text(body)) == GOOD
        assert len(turn.entered) == 2


@pytest.mark.asyncio
async def test_a_turn_with_still_no_result_is_incomplete(client, monkeypatch) -> None:
    turn = _turn(client, monkeypatch, [None, None])
    response, body = await _ask(client, ASKED)
    assert response.status == 200, body
    _valid("Response", body)
    assert body["status"] == "incomplete"
    assert body["incomplete_details"] == {"reason": "output_schema_mismatch"}
    assert body["output"] == []
    assert len(turn.entered) == 2


@pytest.mark.asyncio
async def test_a_turn_that_did_not_complete_keeps_its_status_and_no_text(
    client, monkeypatch
) -> None:
    turn = _turn(client, monkeypatch, [GOOD])
    turn.stop_reason = "cancelled"
    response, body = await _ask(client, ASKED)
    assert response.status == 200, body
    assert body["status"] == "cancelled"
    assert body["output"] == []
    assert len(turn.entered) == 1


@pytest.mark.asyncio
async def test_a_credential_in_the_result_is_masked_and_the_text_stays_json(
    client, monkeypatch
) -> None:
    secret = github_classic(seed=31)
    _turn(client, monkeypatch, [{"verdict": "reject", "reasons": [f"token {secret} leaked"]}])
    response, body = await _ask(client, ASKED)
    assert response.status == 200, body
    text = _text(body)
    assert secret not in text
    assert json.loads(text)["verdict"] == "reject"


@pytest.mark.asyncio
async def test_a_stream_sends_the_result_alone_once_the_turn_ends(client, monkeypatch) -> None:
    _turn(client, monkeypatch, [GOOD])
    response, events = await _ask_stream(client, {**ASKED, "stream": True})
    assert response.status == 200
    for event in events:
        _valid("ResponseStreamEvent", event)
    assert _types(events) == [
        "response.created",
        "response.in_progress",
        "response.output_item.added",
        "response.content_part.added",
        "response.output_text.delta",
        "response.output_text.done",
        "response.content_part.done",
        "response.output_item.done",
        "response.completed",
    ]
    assert json.loads(_deltas(events)) == GOOD
    final = events[-1]["response"]
    assert json.loads(_text(final)) == GOOD
    assert "Here is my review." not in json.dumps(events)


@pytest.mark.asyncio
async def test_a_stream_with_no_result_ends_incomplete_with_no_text(client, monkeypatch) -> None:
    _turn(client, monkeypatch, [None, None])
    response, events = await _ask_stream(client, {**ASKED, "stream": True})
    assert response.status == 200
    assert _types(events) == ["response.created", "response.in_progress", "response.incomplete"]
    assert events[-1]["response"]["incomplete_details"] == {"reason": "output_schema_mismatch"}


@pytest.mark.asyncio
async def test_a_bad_schema_is_a_400_and_runs_nothing(client, monkeypatch) -> None:
    turn = _turn(client, monkeypatch, [GOOD])
    bad = {**ASK, "text": {"format": {**FORMAT, "schema": {"type": "object", "anyOf": []}}}}
    response, body = await _ask(client, bad)
    _contract_error(response, body, 400, "invalid_request")
    assert turn.entered == []


# ── fixes from review ───────────────────────────────────────────────────────


def test_a_pattern_the_regex_engine_cannot_hold_is_a_400() -> None:
    schema = {
        "type": "object",
        "properties": {"a": {"type": "string", "pattern": "a{99999999999}"}},
    }
    with pytest.raises(responses.Refusal) as caught:
        responses.parse_request({**ASK, "text": {"format": {**FORMAT, "schema": schema}}})
    assert (caught.value.status, caught.value.code) == (400, "invalid_request")


@pytest.mark.parametrize("pattern", ["(?u)foo", "(?L)foo", "(?iu)foo", "(?i)(?u)x"])
def test_a_pattern_whose_flags_clash_with_the_ascii_flag_is_a_400(pattern: str) -> None:
    # `re.compile` raises ValueError, not re.error, for a UNICODE flag beside the
    # ASCII flag the rewrite adds.
    schema = {"type": "object", "properties": {"a": {"type": "string", "pattern": pattern}}}
    with pytest.raises(responses.Refusal) as caught:
        responses.parse_request({**ASK, "text": {"format": {**FORMAT, "schema": schema}}})
    assert (caught.value.status, caught.value.code) == (400, "invalid_request")


def test_result_patterns_use_ascii_classes_but_the_tool_keeps_the_original() -> None:
    slot = type("Slot", (), {})()
    pattern = r"^\d+$"
    schema = {
        "type": "object",
        "properties": {
            "rows": {
                "type": "array",
                "items": {
                    "type": "object",
                    "additionalProperties": {"type": "string", "pattern": pattern},
                },
            },
        },
    }
    turn = structured.attach(slot, structured.parse_format({**FORMAT, "schema": schema}))
    policy = structured.with_result_tool(None, slot)
    assert policy is not None
    desc = policy["result_tool"]["inputSchema"]
    assert desc["properties"]["rows"]["items"]["additionalProperties"]["pattern"] == pattern
    assert NO_MATCH in str(structured.submit(turn, {"rows": [{"id": "\u0661"}]}))
    assert turn.result is None
    good = {"rows": [{"id": "7"}]}
    assert structured.submit(turn, good) is None
    assert turn.result == good


def test_a_result_past_the_store_limit_is_a_tool_error(monkeypatch) -> None:
    schema = {"type": "object", "properties": {"x": {"type": "string"}}}
    turn = structured.ResultTurn(structured.parse_format({**FORMAT, "schema": schema}))
    monkeypatch.setattr(structured, "MAX_REPLY_BYTES", 11)
    assert "11 UTF-8 bytes" in str(structured.submit(turn, {"x": "éa"}))
    assert turn.result is None
    assert structured.submit(turn, {"x": "é"}) is None
    assert turn.result == {"x": "é"}


def test_a_format_past_its_size_limit_is_a_400() -> None:
    big = {**FORMAT, "description": "d" * structured.MAX_FORMAT_BYTES}
    with pytest.raises(responses.Refusal) as caught:
        responses.parse_request({**ASK, "text": {"format": big}})
    assert (caught.value.status, caught.value.code) == (400, "invalid_request")


def test_nested_const_enum_and_unique_items_compare_as_json() -> None:
    schema = {
        "type": "object",
        "properties": {
            "c": {"const": {"on": True}},
            "e": {"enum": [[1, {"k": False}]]},
            "u": {"type": "array", "uniqueItems": True},
        },
    }
    turn = structured.ResultTurn(structured.parse_format({**FORMAT, "schema": schema}))
    assert structured.submit(turn, {"c": {"on": 1}}) is not None
    assert structured.submit(turn, {"e": [1, {"k": 0}]}) is not None
    assert structured.submit(turn, {"u": [1, 1.0]}) is not None
    assert (
        structured.submit(turn, {"c": {"on": True}, "e": [1.0, {"k": False}], "u": [1, True]})
        is None
    )


def test_a_result_redaction_would_break_is_a_tool_error() -> None:
    secret = github_classic(seed=37)
    open_schema = {"type": "object", "additionalProperties": {"type": "string"}}
    turn = structured.ResultTurn(structured.parse_format({**FORMAT, "schema": open_schema}))
    assert "property name" in str(structured.submit(turn, {secret: "x"}))
    exact = {
        "type": "object",
        "properties": {"t": {"type": "string", "minLength": len(secret), "maxLength": len(secret)}},
    }
    turn = structured.ResultTurn(structured.parse_format({**FORMAT, "schema": exact}))
    assert "no longer matches" in str(structured.submit(turn, {"t": secret}))
    assert turn.result is None


def _placed(where: str, node: dict[str, Any]) -> tuple[dict[str, Any], Any]:
    """A root schema with *node* at *where*, and a value whose object there is
    ``{"a": "x", "b": 1}``: ``b`` is a property *node* does not list."""
    extra = {"a": "x", "b": 1}
    if where == "root":
        return node, extra
    if where == "nested":
        return {"type": "object", "properties": {"n": node}}, {"n": extra}
    if where == "items":
        return {
            "type": "object",
            "properties": {"rows": {"type": "array", "items": node}},
        }, {"rows": [extra]}
    return {"type": "object", "additionalProperties": node}, {"k": extra}


_WHERE = ["root", "nested", "items", "additionalProperties"]


def test_an_object_that_lists_no_properties_accepts_any() -> None:
    turn = structured.ResultTurn(structured.parse_format({**FORMAT, "schema": {"type": "object"}}))
    assert structured.submit(turn, {"anything": 1}) is None


@pytest.mark.parametrize("where", _WHERE)
def test_an_object_that_lists_properties_accepts_an_unlisted_one(where: str) -> None:
    schema, value = _placed(where, {"type": "object", "properties": {"a": {"type": "string"}}})
    result_format = structured.parse_format({**FORMAT, "schema": schema})
    turn = structured.ResultTurn(result_format)
    assert structured.submit(turn, value) is None
    assert turn.result == value
    # The tool the agent sees lists the app's own schema, which reads as open.
    assert result_format.schema == schema


@pytest.mark.parametrize("where", _WHERE)
def test_additional_properties_false_refuses_an_unlisted_property(where: str) -> None:
    closed = {"type": "object", "properties": {"a": {"type": "string"}}}
    schema, value = _placed(where, {**closed, "additionalProperties": False})
    turn = structured.ResultTurn(structured.parse_format({**FORMAT, "schema": schema}))
    assert "unknown field" in str(structured.submit(turn, value))
    assert turn.result is None


def test_an_additional_properties_subschema_judges_an_unlisted_property() -> None:
    schema = {
        "type": "object",
        "properties": {"a": {"type": "string"}},
        "additionalProperties": {"type": "string"},
    }
    turn = structured.ResultTurn(structured.parse_format({**FORMAT, "schema": schema}))
    assert structured.submit(turn, {"a": "x", "b": 1}) is not None
    assert structured.submit(turn, {"a": "x", "b": "y"}) is None


def _result_policy(**fields: Any) -> ToolPolicy:
    slot = type("Slot", (), {})()
    structured.attach(slot, structured.parse_format(FORMAT))
    answer = structured.with_result_tool(None, slot)
    assert answer is not None
    return ToolPolicy(
        fields.pop("excluded", frozenset()),
        "",
        result_tool=parse_result_tool(answer["result_tool"]),
        **fields,
    )


def test_a_policy_that_narrows_core_still_lets_its_result_tool_be_called() -> None:
    narrowed = _result_policy(included={"kirocrew-core": frozenset({"wait"})})
    assert narrowed.gives_result_tool("kirocrew-core", RESULT_TOOL)
    assert not narrowed.gives_result_tool("kirocrew-core", "learn_add")
    assert not narrowed.gives_result_tool("kirocrew-cron", RESULT_TOOL)
    listed = within_policy("kirocrew-core", [{"name": "wait"}, {"name": "learn_add"}], narrowed)
    assert [t["name"] for t in listed] == ["wait", RESULT_TOOL]
    assert not ToolPolicy(frozenset(), "").gives_result_tool("kirocrew-core", RESULT_TOOL)


def test_a_spec_that_withholds_core_whole_withholds_the_result_tool_too() -> None:
    # ``managedToolPolicy.excludeServers: ["kirocrew-core"]`` answers an EMPTY include.
    withheld = _result_policy(included={"kirocrew-core": frozenset()})
    assert not withheld.gives_result_tool("kirocrew-core", RESULT_TOOL)
    assert within_policy("kirocrew-core", [{"name": "wait"}], withheld) == []


def test_an_explicit_exclude_refuses_the_result_tool_call() -> None:
    excluded = _result_policy(excluded=frozenset({RESULT_TOOL}))
    assert not excluded.gives_result_tool("kirocrew-core", RESULT_TOOL)


# ── the result call needs no owner ──────────────────────────────────────────


class _Client:
    def __init__(self, answer: bool = True) -> None:
        self.approved: list[str] = []
        self.answer = answer

    async def approve_tool(self, request_id: str, **_waivers: Any) -> bool:
        self.approved.append(request_id)
        return self.answer


def _call(tool: str = RESULT_TOOL, server: str = "kirocrew-core", **change: Any) -> Any:
    fields = {
        "mcp_identity_trusted": True,
        "tool_name": tool,
        "mcp_server_name": server,
        "request_id": "req-1",
        "tool_kind": "other",
        "child_low_fidelity": False,
        "child_calls_marked": True,
        **change,
    }
    return type("Event", (), fields)()


def _approval_turn(*, result: bool = True, answer: bool = True) -> Any:
    slot = type("Slot", (), {"agent": "mate"})()
    if result:
        structured.attach(slot, structured.parse_format(FORMAT))
    fields = {
        "slot": slot,
        "state": None,
        "session_key": "dashboard:resp-1",
        "_gate_failed_closed": True,
    }
    return type("Turn", (), fields)(), (_Client(answer))


@pytest.fixture
def _nobody_must_ask(monkeypatch):
    from kiro_crew import person_ask
    from kiro_crew.dashboard import chat_runner

    async def _no_person(*_args: Any, **_kwargs: Any) -> str:
        return ""

    monkeypatch.setattr(person_ask, "needs_person", _no_person)
    monkeypatch.setattr(chat_runner, "_operator_confirms_call", lambda *_args: False)
    monkeypatch.setattr(
        "kiro_crew.sel.sel", lambda: type("A", (), {"log_tool_invocation": lambda *a, **k: None})()
    )


@pytest.mark.asyncio
async def test_the_turns_own_result_call_is_approved_with_nobody_asked(_nobody_must_ask) -> None:
    turn, client = _approval_turn()
    turn.client = client
    assert await structured.approve_result_call(turn, _call(), False, {}) == "approved"
    assert client.approved == ["req-1"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("result", "event", "person_needed"),
    [
        (False, _call(), False),
        (True, _call(tool="wait"), False),
        (True, _call(server="kirocrew-cron"), False),
        (True, _call(mcp_identity_trusted=False), False),
        (True, _call(child_low_fidelity=True), False),
        (True, _call(sub_session_id="child-1"), False),
        (True, _call(native_child_call=True), False),
        (True, _call(child_calls_marked=False), False),
        (True, _call(), True),
    ],
)
async def test_every_other_call_is_left_to_the_owner(
    _nobody_must_ask, result, event, person_needed
) -> None:
    turn, client = _approval_turn(result=result)
    turn.client = client
    assert await structured.approve_result_call(turn, event, person_needed, {}) == ""
    assert client.approved == []


@pytest.mark.asyncio
async def test_an_operator_confirm_pattern_still_asks(_nobody_must_ask, monkeypatch) -> None:
    from kiro_crew.dashboard import chat_runner

    monkeypatch.setattr(chat_runner, "_operator_confirms_call", lambda *_args: True)
    turn, client = _approval_turn()
    turn.client = client
    assert await structured.approve_result_call(turn, _call(), False, {}) == ""


@pytest.mark.asyncio
async def test_a_kas_plan_approval_is_left_to_the_owner(monkeypatch) -> None:
    """A Kiro Agent workflow plan approval is one only a person may approve
    (``person_ask.PLAN_TERM``): the result call's exemption does not answer it."""
    from kiro_crew.dashboard import chat_runner

    monkeypatch.setattr(chat_runner, "_operator_confirms_call", lambda *_args: False)
    turn, client = _approval_turn()
    turn.client = client
    plan = _call(harness_tool_id="update_workflow")
    assert await structured.approve_result_call(turn, plan, False, {}) == ""
    assert client.approved == []


@pytest.mark.asyncio
async def test_a_refused_approval_is_answered_refused(_nobody_must_ask) -> None:
    turn, client = _approval_turn(answer=False)
    turn.client = client
    assert await structured.approve_result_call(turn, _call(), False, {}) == "refused"


def test_an_unknown_type_name_and_a_deep_annotation_are_a_400() -> None:
    deep: Any = "leaf"
    for _ in range(40):
        deep = [deep]
    for schema in (
        {"type": "object", "properties": {"a": {"type": "str"}}},
        {"type": "object", "properties": {"a": {"type": "string", "examples": deep}}},
    ):
        with pytest.raises(responses.Refusal) as caught:
            responses.parse_request({**ASK, "text": {"format": {**FORMAT, "schema": schema}}})
        assert (caught.value.status, caught.value.code) == (400, "invalid_request")


def _refusal(schema: dict[str, Any]) -> responses.Refusal:
    with pytest.raises(responses.Refusal) as caught:
        responses.parse_request({**ASK, "text": {"format": {**FORMAT, "schema": schema}}})
    assert (caught.value.status, caught.value.code) == (400, "invalid_request")
    return caught.value


@pytest.mark.parametrize(
    ("keyword", "kind"),
    [
        ("minLength", "string"),
        ("maxLength", "string"),
        ("minItems", "array"),
        ("maxItems", "array"),
    ],
)
def test_a_negative_length_or_item_limit_is_a_400_and_zero_is_not(keyword, kind) -> None:
    def schema(sub: dict[str, Any]) -> dict[str, Any]:
        return {"type": "object", "properties": {"a": sub}}

    responses.parse_request(
        {**ASK, "text": {"format": {**FORMAT, "schema": schema({"type": kind, keyword: 0})}}}
    )
    refused = _refusal(schema({"type": kind, keyword: -1}))
    assert refused.message.startswith("text.format.schema.properties.a: ")
    assert keyword in refused.message
    nested = {"type": "object", "properties": {"b": {"type": kind, keyword: -1}}}
    assert _refusal(schema(nested)).message.startswith(
        "text.format.schema.properties.a.properties.b: "
    )
    in_items = {"type": "array", "items": {"type": kind, keyword: -1}}
    assert _refusal(schema(in_items)).message.startswith("text.format.schema.properties.a.items: ")


def test_an_empty_type_list_is_a_400_and_a_named_type_is_not() -> None:
    for declared in (["string"], "string"):
        schema = {"type": "object", "properties": {"a": {"type": declared}}}
        responses.parse_request({**ASK, "text": {"format": {**FORMAT, "schema": schema}}})
    refused = _refusal({"type": "object", "properties": {"a": {"type": []}}})
    assert refused.message.startswith("text.format.schema.properties.a: ")
    assert "type" in refused.message


def test_a_number_json_cannot_write_is_a_tool_error() -> None:
    schema = {"type": "object", "properties": {"x": {"type": "number"}}}
    turn = structured.ResultTurn(structured.parse_format({**FORMAT, "schema": schema}))
    assert "too large" in str(structured.submit(turn, {"x": float("inf")}))
    assert turn.result is None


def test_a_result_the_whole_text_redaction_would_change_is_a_tool_error(monkeypatch) -> None:
    schema = {"type": "object", "properties": {"x": {"type": "string"}}}
    turn = structured.ResultTurn(structured.parse_format({**FORMAT, "schema": schema}))
    # A redactor that sees a credential only beside its field name.
    monkeypatch.setattr(structured, "_redact", lambda text: text.replace('"x": "v"', '"x": "***"'))
    assert "read back" in str(structured.submit(turn, {"x": "v"}))
    assert turn.result is None
    assert structured.submit(turn, {"x": "w"}) is None


def test_a_schema_number_json_cannot_write_is_a_400() -> None:
    schema = {"type": "object", "properties": {"x": {"type": "number", "maximum": float("inf")}}}
    with pytest.raises(responses.Refusal) as caught:
        responses.parse_request({**ASK, "text": {"format": {**FORMAT, "schema": schema}}})
    assert (caught.value.status, caught.value.code) == (400, "invalid_request")


def test_a_result_deeper_than_the_bound_under_a_true_subschema_is_a_tool_error() -> None:
    deep: Any = 1
    for _ in range(40):
        deep = [deep]
    schema = {"type": "object", "properties": {"x": True}}
    turn = structured.ResultTurn(structured.parse_format({**FORMAT, "schema": schema}))
    assert "deeper" in str(structured.submit(turn, {"x": deep}))


@pytest.mark.asyncio
async def test_an_incomplete_turn_is_kept_and_its_conversation_goes_on(client, monkeypatch) -> None:
    _turn(client, monkeypatch, [None, None, GOOD])
    response, body = await _ask(client, ASKED)
    assert body["incomplete_details"] == {"reason": "output_schema_mismatch"}
    read = await client.get(f"/v1/responses/{body['id']}", headers={"X-Test-User": "U_OWNER"})
    assert read.status == 200
    assert (await read.json())["incomplete_details"] == {"reason": "output_schema_mismatch"}
    response, after = await _ask(client, {**ASKED, "previous_response_id": body["id"]})
    assert response.status == 200, after
    assert after["status"] == "completed"
    assert after["conversation"] == body["conversation"]


@pytest.mark.asyncio
async def test_a_result_turns_gate_fails_closed_and_an_open_one_approves_nothing(
    _nobody_must_ask,
) -> None:
    from kiro_crew.dashboard.crew_api_unattended import gate_fails_closed

    turn, client = _approval_turn()
    turn.client = client
    turn._gate_failed_closed = False
    assert await structured.approve_result_call(turn, _call(), False, {}) == ""
    assert await gate_fails_closed(turn) is True
    assert turn._gate_failed_closed is True
    assert await structured.approve_result_call(turn, _call(), False, {}) == "approved"


@pytest.mark.asyncio
async def test_an_approval_that_cannot_be_recorded_asks_the_owner(
    _nobody_must_ask, monkeypatch
) -> None:
    def _broken(*_args: Any, **_kwargs: Any) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(
        "kiro_crew.sel.sel", lambda: type("A", (), {"log_tool_invocation": _broken})()
    )
    turn, client = _approval_turn()
    turn.client = client
    assert await structured.approve_result_call(turn, _call(), False, {}) == ""
    assert client.approved == []


def test_a_finished_request_forgets_its_result_turn() -> None:
    slot = type("Slot", (), {})()
    structured.attach(slot, structured.parse_format(FORMAT))
    structured.detach(slot)
    assert structured.turn_of(slot) is None
    assert structured.with_result_tool(None, slot) is None


@pytest.mark.asyncio
async def test_a_stop_during_the_audit_write_leaves_a_declined_row(
    _nobody_must_ask, monkeypatch
) -> None:
    import asyncio
    import threading

    loop = asyncio.get_running_loop()
    writing = asyncio.Event()
    written = asyncio.Event()
    release = threading.Event()
    rows: list[str] = []

    def _log(*_args: Any, outcome: str, **_kwargs: Any) -> None:
        if outcome == "auto_approved":
            loop.call_soon_threadsafe(writing.set)
            assert release.wait(timeout=5)
        rows.append(outcome)
        if outcome == "auto_approved":
            loop.call_soon_threadsafe(written.set)

    monkeypatch.setattr("kiro_crew.sel.sel", lambda: type("A", (), {"log_tool_invocation": _log})())
    turn, client = _approval_turn()
    turn.client = client
    task = asyncio.create_task(structured.approve_result_call(turn, _call(), False, {}))
    try:
        await await_until(writing, what="the audit write")
    finally:
        task.cancel()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await await_until(task, what="the cancelled approval")
    await await_until(written, what="the declined row")
    assert rows == ["auto_approved", "auto_approve_declined"]
    assert client.approved == []


@pytest.mark.asyncio
async def test_a_stop_between_the_row_and_the_answer_leaves_a_declined_row(monkeypatch) -> None:
    import asyncio

    from kiro_crew import person_ask
    from kiro_crew.dashboard import chat_runner

    async def _no_person(*_args: Any, **_kwargs: Any) -> str:
        return ""

    rows: list[str] = []
    monkeypatch.setattr(person_ask, "needs_person", _no_person)
    monkeypatch.setattr(chat_runner, "_operator_confirms_call", lambda *_args: False)
    monkeypatch.setattr(
        "kiro_crew.sel.sel",
        lambda: type("A", (), {"log_tool_invocation": lambda *a, **k: rows.append(k["outcome"])})(),
    )

    class _Stopped:
        async def approve_tool(self, *_args: Any, **_kwargs: Any) -> bool:
            raise asyncio.CancelledError

    turn, _client = _approval_turn()
    turn.client = _Stopped()
    with pytest.raises(asyncio.CancelledError):
        await structured.approve_result_call(turn, _call(), False, {})
    assert rows == ["auto_approved", "auto_approve_declined"]


@pytest.mark.asyncio
async def test_a_stop_asked_after_the_first_attempt_starts_no_second(client, monkeypatch) -> None:
    from kiro_crew.dashboard.crew_api_response_records import STOP_ASKED

    turn = _turn(client, monkeypatch, [None, GOOD])
    first = turn.__call__

    async def _stop_asked(state: Any, slot: Any, message: str, **kwargs: Any) -> None:
        for entry in client.app[STORE_KEY].live.values():
            entry[STOP_ASKED] = True
        await first(state, slot, message, **kwargs)

    monkeypatch.setattr(responses, "_run_chat", _stop_asked)
    response, body = await _ask(client, ASKED)
    assert response.status == 200, body
    assert body["status"] == "cancelled"
    assert body["output"] == []
    assert len(turn.entered) == 1


def test_a_lone_surrogate_in_a_result_is_a_tool_error() -> None:
    schema = {"type": "object", "properties": {"x": {"type": "string"}}}
    turn = structured.ResultTurn(structured.parse_format({**FORMAT, "schema": schema}))
    assert "surrogate" in str(structured.submit(turn, {"x": "a\ud800b"}))
    assert turn.result is None


def test_a_pattern_is_checked_on_a_string_of_any_length_a_result_may_hold() -> None:
    schema = {
        "type": "object",
        "properties": {"r": {"type": "string", "pattern": "^#[a-z]+$", "minLength": 4097}},
    }
    parsed = responses.parse_request({**ASK, "text": {"format": {**FORMAT, "schema": schema}}})
    assert parsed.output_format is not None
    turn = structured.ResultTurn(parsed.output_format)
    schema["properties"]["r"]["minLength"] = _MCP_ARGS_MAX_STRING + 1
    with pytest.raises(responses.Refusal) as caught:  # no result can be that long
        responses.parse_request({**ASK, "text": {"format": {**FORMAT, "schema": schema}}})
    assert (caught.value.status, caught.value.code) == (400, "invalid_request")
    long = "#" + "a" * 100_000
    assert NO_MATCH in str(structured.submit(turn, {"r": long + "!"}))
    assert structured.submit(turn, {"r": long}) is None
    assert turn.result == {"r": long}


@pytest.mark.parametrize(
    ("pattern", "checked"),
    [
        ("^approved$", "^approved\\Z"),
        ("a\\$b", "a\\$b"),
        ("[$]$", "[$]\\Z"),
        ("[\\]$]x$", "[\\]$]x\\Z"),
        ("[^\\]$]$", "[^\\]$]\\Z"),
        ("[\\^]$", "[\\^]\\Z"),
        ("[\\]]$", "[\\]]\\Z"),
        ("[^\\]]$", "[^\\]]\\Z"),
        ("[^a][\\^]$", "[^a][\\^]\\Z"),
        ("(a|b$)", "(a|b\\Z)"),
        ("a.b", "a[^\n\r\u2028\u2029]b"),
        ("a\\.b[.]", "a\\.b[.]"),
        ("[^\\].].$", "[^\\].][^\n\r\u2028\u2029]\\Z"),
    ],
)
def test_an_end_anchor_and_a_dot_are_rewritten_and_literals_are_not(pattern, checked) -> None:
    assert structured._as_ecmascript(pattern) == checked


@pytest.mark.parametrize("terminator", ["\n", "\r", "\u2028", "\u2029"])
def test_a_dot_does_not_match_a_line_terminator(terminator: str) -> None:
    schema = {
        "type": "object",
        "properties": {"v": {"type": "string", "pattern": "^a.b$"}},
        "required": ["v"],
    }
    turn = structured.ResultTurn(structured.parse_format({**FORMAT, "schema": schema}))
    assert NO_MATCH in str(structured.submit(turn, {"v": f"a{terminator}b"}))
    assert turn.result is None
    assert structured.submit(turn, {"v": "a\tb"}) is None


def test_a_final_newline_does_not_meet_an_end_anchor() -> None:
    schema = {
        "type": "object",
        "properties": {"v": {"type": "string", "pattern": "^approved$"}},
        "required": ["v"],
    }
    result_format = structured.parse_format({**FORMAT, "schema": schema})
    turn = structured.ResultTurn(result_format)
    assert NO_MATCH in str(structured.submit(turn, {"v": "approved\n"}))
    assert structured.submit(turn, {"v": "approved"}) is None
    tool = structured.descriptor(result_format.name, result_format.schema)
    assert tool["inputSchema"]["properties"]["v"]["pattern"] == "^approved$"


_WS = "\t-\r \u00a0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000\ufeff"


@pytest.mark.parametrize(
    ("pattern", "checked"),
    [
        ("a\\sb", f"a[{_WS}]b"),
        ("a\\Sb", f"a[^{_WS}]b"),
        ("[\\s]", f"[{_WS}]"),
        ("[^\\s]", f"[^{_WS}]"),
        ("[x\\s]", f"[x{_WS}]"),
        ("\\\\s", "\\\\s"),
        ("\\\\S", "\\\\S"),
        ("[\\\\s]", "[\\\\s]"),
    ],
)
def test_a_whitespace_class_is_rewritten_to_the_ecmascript_set(pattern, checked) -> None:
    assert structured._as_ecmascript(pattern) == checked


def _string_pattern_turn(pattern: str) -> structured.ResultTurn:
    schema = {
        "type": "object",
        "properties": {"v": {"type": "string", "pattern": pattern}},
        "required": ["v"],
    }
    return structured.ResultTurn(structured.parse_format({**FORMAT, "schema": schema}))


@pytest.mark.parametrize("space", ["\u00a0", "\u3000", "\ufeff", "\u2028"])
def test_a_non_space_class_refuses_ecmascript_whitespace(space: str) -> None:
    assert NO_MATCH in str(structured.submit(_string_pattern_turn("^\\S+$"), {"v": f"a{space}b"}))
    assert NO_MATCH in str(
        structured.submit(_string_pattern_turn("^[^\\s]+$"), {"v": f"a{space}b"})
    )
    assert structured.submit(_string_pattern_turn("^\\S+$"), {"v": "ab"}) is None


@pytest.mark.parametrize("space", ["\u00a0", "\ufeff", "\u1680", "\u2005", "\u205f", "\t"])
def test_a_space_class_matches_ecmascript_whitespace(space: str) -> None:
    assert structured.submit(_string_pattern_turn("^\\s$"), {"v": space}) is None
    assert structured.submit(_string_pattern_turn("^[\\s]$"), {"v": space}) is None


@pytest.mark.parametrize("not_space", ["\u0085", "\u200b", "x"])
def test_a_space_class_does_not_match_what_ecmascript_calls_no_space(not_space: str) -> None:
    assert NO_MATCH in str(structured.submit(_string_pattern_turn("^\\s$"), {"v": not_space}))


@pytest.mark.parametrize(
    ("pattern", "accepted", "refused"),
    [
        ("^[\\s-－]+$", " -－", "！"),
        ("^[\\s-_]+$", " -_", "a"),
        ("^[!-\\s]+$", "!- ", "a"),
        ("^[\\x00-\\s]+$", "\t- ", "\x01"),
        ("^[\\s-a-z]+$", "-z a", "b"),
        ("^[\\s-ab-z]+$", "c", "A"),
        ("^[a-\\s-z]+$", "a-z ", "b"),
        ("^[\\s-a-c-e]+$", "d", "b"),
        ("^[a-\\s-c-e]+$", "d", "b"),
        ("^[a-b--\\s]+$", "-\t", ","),
        ("^[\\s--e]+$", "-e ", "a"),
    ],
)
def test_a_hyphen_beside_a_space_class_in_a_class_is_a_literal(pattern, accepted, refused) -> None:
    assert structured.submit(_string_pattern_turn(pattern), {"v": accepted}) is None
    assert NO_MATCH in str(structured.submit(_string_pattern_turn(pattern), {"v": refused}))


@pytest.mark.parametrize("pattern", ["[\\S]", "^[a\\S]+$", "[^\\S]"])
def test_a_non_space_class_inside_a_character_class_is_refused(pattern: str) -> None:
    schema = {"type": "object", "properties": {"v": {"type": "string", "pattern": pattern}}}
    with pytest.raises(structured.FormatRefused) as caught:
        structured.parse_format({**FORMAT, "schema": schema})
    assert "\\S inside a character class" in str(caught.value)
    with pytest.raises(responses.Refusal) as refused:
        responses.parse_request({**ASK, "text": {"format": {**FORMAT, "schema": schema}}})
    assert (refused.value.status, refused.value.code) == (400, "invalid_request")


@pytest.mark.parametrize("pattern", ["^[^][A-Z]$", "^[][A-Z]$", "[]", "[^]", "a[]b"])
def test_an_empty_or_any_character_class_is_refused(pattern: str) -> None:
    schema = {"type": "object", "properties": {"v": {"type": "string", "pattern": pattern}}}
    with pytest.raises(structured.FormatRefused) as caught:
        structured.parse_format({**FORMAT, "schema": schema})
    assert "pattern has [] or [^], which is not supported" in str(caught.value)
    with pytest.raises(responses.Refusal) as refused:
        responses.parse_request({**ASK, "text": {"format": {**FORMAT, "schema": schema}}})
    assert (refused.value.status, refused.value.code) == (400, "invalid_request")


@pytest.mark.parametrize("pattern", ["^[\\]]$", "^[a\\]]$"])
def test_an_escaped_close_bracket_first_in_a_class_is_a_literal(pattern: str) -> None:
    turn = _string_pattern_turn(pattern)
    assert structured.submit(turn, {"v": "]"}) is None
    assert NO_MATCH in str(structured.submit(_string_pattern_turn(pattern), {"v": "x"}))


@pytest.mark.parametrize(
    ("pattern", "construct"),
    [
        ("^A{,3}$", "a { that does not start a quantifier"),
        ("a{", "a { that does not start a quantifier"),
        ("a{x}", "a { that does not start a quantifier"),
        ("a*+", "*+, a quantifier after a quantifier"),
        ("a{2}+", "{2}+, a quantifier after a quantifier"),
        ("a+??", "+??, a quantifier after a quantifier"),
        ("^*", "* with nothing to repeat"),
        ("(?=a)*", "* with nothing to repeat"),
        ("(?i)a", "the group (?i"),
        ("(?P<n>a)", "the group (?P"),
        ("(?<1>a)", "the group (?<"),
        ("\\Aa", "the escape \\A"),
        ("a\\Z", "the escape \\Z"),
        ("\\p{L}", "the escape \\p"),
        ("\\cA", "the escape \\c"),
        ("[\\B]", "the escape \\B"),
        ("(a)\\1", "the back-reference or octal escape \\1"),
        ("\\01", "the back-reference or octal escape \\0"),
        ("(?<n>a)\\k<n>", "the escape \\k"),
        ("\\x4", "a \\x without 2 hex digits"),
        ("\\u{41}", "a \\u without 4 hex digits"),
        ("\\ud83d", "a \\u escape of a UTF-16 surrogate"),
        ("^\U0001f600$", "a character outside the Basic Multilingual Plane"),
        ("a)", "a ) that closes no group"),
        ("(a", "a ( that is not closed"),
        ("[a", "a [ that is not closed"),
        ("a\\", "pattern ends in a lone \\"),
    ],
)
def test_a_pattern_outside_the_supported_subset_is_refused(pattern: str, construct: str) -> None:
    schema = {"type": "object", "properties": {"v": {"type": "string", "pattern": pattern}}}
    with pytest.raises(structured.FormatRefused) as caught:
        structured.parse_format({**FORMAT, "schema": schema})
    assert construct in str(caught.value)
    assert str(caught.value).endswith(", which is not supported")
    with pytest.raises(responses.Refusal) as refused:
        responses.parse_request({**ASK, "text": {"format": {**FORMAT, "schema": schema}}})
    assert (refused.value.status, refused.value.code) == (400, "invalid_request")


@pytest.mark.parametrize(
    ("pattern", "accepted", "refused"),
    [
        # Each row as Node 22 reads `new RegExp(pattern).test(value)`.
        ("^[A-Z]{2,3}$", ["AB", "ABC"], ["A", "ABCD", "ab"]),
        ("^\\d{4}-\\d{2}-\\d{2}$", ["2026-12-19"], ["2026-1-19", "２０２６-12-19"]),
        ("^(?:a|b)+?$", ["a", "abba"], ["", "abc"]),
        ("^(?<y>\\d+)$", ["2026"], ["", "y"]),
        ("^\\x41\\u0042$", ["AB"], ["x41u0042"]),
        ("^[\\x41-\\x43]+$", ["ABC"], ["D", "x"]),
        ("^\\(\\)\\{\\}$", ["(){}"], ["()"]),
        ("^[\\[\\]]+$", ["[]]["], ["a"]),
        ("^[[]+$", ["[["], ["]"]),
        ("^a{2}?b{1,}c{0,1}$", ["aab", "aabbc"], ["ab", "aabcc"]),
        ("^a]}$", ["a]}"], ["a"]),
        ("^[\\d-z]+$", ["1-z"], ["m"]),
        ("^[a\\w-]+$", ["a_-9"], ["!"]),
        ("^[!--]+$", ["!,-"], ["."]),
        ("^[a&&b]+$", ["a&b"], ["c"]),
        ("^\\B$", [""], ["a"]),
        ("^a\\Bb$", ["ab"], ["a b"]),
        ("(?<=a)b(?!c)", ["ab", "abd"], ["b", "abc"]),
        ("^\\0$", ["\x00"], ["0"]),
    ],
)
def test_a_pattern_in_the_supported_subset_matches_as_ecmascript(
    pattern, accepted, refused
) -> None:
    for value in accepted:
        assert structured.submit(_string_pattern_turn(pattern), {"v": value}) is None, value
    for value in refused:
        assert NO_MATCH in str(
            structured.submit(_string_pattern_turn(pattern), {"v": value})
        ), value


def test_the_real_bounded_child_matches_refuses_and_fails_closed(_real_pattern_child) -> None:
    turn = _string_pattern_turn("^a\\d$")
    assert NO_MATCH in str(structured.submit(turn, {"v": "ab"}))
    assert structured.submit(turn, {"v": "a1"}) is None
    assert json_schema_args._bounded_pattern_search("(", "a") is None


@pytest.mark.parametrize(
    ("pattern", "checked"),
    [
        ("^(?<y>a)$", "^(?P<y>a)\\Z"),
        ("[\\d-z]", "[\\d\\-z]"),
        ("[!--]", "[!-\\-]"),
        ("[-a]", "[\\-a]"),
        ("[[&&||~~]", "[\\[\\&\\&\\|\\|\\~\\~]"),
        ("a\\Bb", "a(?!\\b)b"),
        ("\\x41\\u0042[\\x41-\\u0043]", "\\x41\\u0042[\\x41-\\u0043]"),
    ],
)
def test_a_supported_pattern_is_rewritten_for_python(pattern: str, checked: str) -> None:
    assert structured._as_ecmascript(pattern) == checked


def test_the_pattern_cap_counts_each_whitespace_class_rewritten() -> None:
    def parse(pattern: str) -> None:
        schema = {"type": "object", "properties": {"v": {"type": "string", "pattern": pattern}}}
        responses.parse_request({**ASK, "text": {"format": {**FORMAT, "schema": schema}}})

    parse("a" * 491 + "\\s")
    with pytest.raises(responses.Refusal):
        parse("a" * 492 + "\\s")
    parse("a" * 490 + "\\S")
    with pytest.raises(responses.Refusal) as caught:
        parse("a" * 491 + "\\S")
    assert "each \\s as 17, each \\S as 18" in str(caught.value)


def test_the_pattern_cap_counts_each_end_anchor_as_two_and_each_dot_as_seven() -> None:
    def parse(pattern: str) -> None:
        schema = {"type": "object", "properties": {"v": {"type": "string", "pattern": pattern}}}
        responses.parse_request({**ASK, "text": {"format": {**FORMAT, "schema": schema}}})

    parse("a" * 506 + "$")
    with pytest.raises(responses.Refusal):
        parse("a" * 507 + "$")
    parse("a" * 501 + ".")
    with pytest.raises(responses.Refusal) as caught:
        parse("a" * 502 + ".")
    assert "each . as 7" in str(caught.value)


_PATTERNED = {
    "type": "object",
    "properties": {"ids": {"type": "array", "items": {"type": "string", "pattern": "^a"}}},
}


def test_only_different_strings_a_pattern_checks_count_toward_the_limit(monkeypatch) -> None:
    monkeypatch.setattr(structured, "MAX_PATTERN_CHECKS", 3)
    schema = {
        "type": "object",
        "properties": {
            **_PATTERNED["properties"],
            "words": {"type": "array", "items": {"type": "string"}},
        },
    }
    turn = structured.ResultTurn(structured.parse_format({**FORMAT, "schema": schema}))
    refused = structured.submit(turn, {"ids": ["a1", "a2", "a3", "a4"]})
    assert "at most 3 pattern checks" in str(refused)
    assert turn.result is None
    given = {"ids": ["a1", "a2", "a3", "a1"], "words": ["w1", "w2", "w3", "w4", "w5"]}
    assert structured.submit(turn, given) is None
    assert turn.result == given


def test_a_result_with_200_different_patterned_strings_is_taken_and_201_are_not() -> None:
    turn = structured.ResultTurn(structured.parse_format({**FORMAT, "schema": _PATTERNED}))
    ids = [f"a{n}" for n in range(201)]
    assert "at most 200 pattern checks" in str(structured.submit(turn, {"ids": ids}))
    assert structured.submit(turn, {"ids": ids[:200]}) is None


def test_a_result_without_a_pattern_has_no_string_limit() -> None:
    schema = {
        "type": "object",
        "properties": {"ids": {"type": "array", "items": {"type": "string"}}},
    }
    result_format = structured.parse_format({**FORMAT, "schema": schema})
    turn = structured.ResultTurn(result_format)
    assert structured.submit(turn, {"ids": [f"a{n}" for n in range(1000)]}) is None


def test_what_was_sent_is_checked_and_then_the_masked_result_when_it_differs(monkeypatch) -> None:
    real = structured.validate_mcp_tool_arguments
    calls: list[Any] = []

    def counted(arguments: Any, schema: Any, **given: Any) -> None:
        calls.append(arguments)
        real(arguments, schema, **given)

    monkeypatch.setattr(structured, "validate_mcp_tool_arguments", counted)
    schema = {"type": "object", "properties": {"t": {"type": "string"}}}
    turn = structured.ResultTurn(structured.parse_format({**FORMAT, "schema": schema}))
    plain = {"t": "plain"}
    assert structured.submit(turn, plain) is None
    assert calls == [plain] and turn.result == plain
    calls.clear()
    given = {"t": f"token {github_classic(seed=41)}"}
    assert structured.submit(turn, given) is None
    assert turn.result is not None and turn.result != given
    assert calls == [given, turn.result]


@pytest.mark.parametrize("extra", [{}, {"const": 1e23}])
def test_an_integral_float_for_an_integer_is_kept_as_the_agent_sent_it(extra) -> None:
    schema = {"type": "object", "properties": {"n": {"type": "integer", **extra}}}
    turn = structured.ResultTurn(structured.parse_format({**FORMAT, "schema": schema}))
    sent = {"n": 1e23}
    assert structured.submit(turn, sent) is None
    assert sent == {"n": 1e23} and isinstance(sent["n"], float)
    assert turn.result is not None
    # int(1e23) compares equal to 1e23, so the type is what shows the change.
    answer = json.loads(structured.output_text(turn.result))["n"]
    assert isinstance(answer, float) and answer == 1e23
    if not extra:
        assert structured.submit(turn, {"n": 3}) is None
        assert structured.output_text(turn.result) == '{"n": 3}'


@pytest.mark.asyncio
async def test_every_turn_of_a_grant_is_marked_stopping_before_any_stop_is_awaited(
    monkeypatch,
) -> None:
    import asyncio
    from unittest.mock import Mock

    from kiro_crew.dashboard import crew_api_response_cancel as cancel
    from kiro_crew.dashboard.crew_api_response_records import STOP_ASKED

    entries: list[dict[str, Any]] = []
    for _ in range(2):
        done = asyncio.get_running_loop().create_future()
        done.set_result(None)
        entries.append({"slot": Mock(key="k"), "stream": None, "ended": done})
    seen: list[list[bool]] = []

    async def _stop(*_args: Any, **_kwargs: Any) -> None:
        seen.append([bool(entry.get(STOP_ASKED)) for entry in entries])

    monkeypatch.setattr(cancel, "belongs_to", lambda _entry, _grant: True)
    monkeypatch.setattr(cancel, "stop_turn_refusing_its_approvals", _stop)
    stopped = await cancel._stop_turns_of_grant(None, Mock(live={}), "g", entries=entries)
    assert stopped == 2
    assert seen == [[True, True], [True, True]]


def _deep_boolean(keyword: str, levels: int) -> dict[str, Any]:
    """An object schema whose *levels*-th level is ``true`` under *keyword*."""
    leaf: dict[str, Any] | bool = True
    if keyword == "items":
        node: dict[str, Any] = {"type": "array", "items": leaf}
    elif keyword == "additionalProperties":
        node = {"type": "object", "additionalProperties": leaf}
    else:
        node = {"type": "object", "properties": {"x": leaf}}
    for _ in range(levels - 2):
        node = {"type": "object", "properties": {"x": node}}
    return node


@pytest.mark.parametrize("keyword", ["items", "additionalProperties", "properties"])
def test_a_boolean_subschema_past_five_levels_is_a_400(keyword: str) -> None:
    def parse(schema: dict[str, Any]) -> None:
        responses.parse_request({**ASK, "text": {"format": {**FORMAT, "schema": schema}}})

    parse(_deep_boolean(keyword, 5))
    with pytest.raises(responses.Refusal) as caught:
        parse(_deep_boolean(keyword, 6))
    assert (caught.value.status, caught.value.code) == (400, "invalid_request")


# ── a Stop around the end of the first attempt ──────────────────────────────


@pytest.mark.asyncio
async def test_a_stop_between_the_two_attempts_is_taken_and_starts_no_second(
    client, monkeypatch
) -> None:
    from kiro_crew.dashboard.chat_handlers import stop_slot_turn

    turn = _turn(client, monkeypatch, [None, GOOD])
    turn.stop_reason = "end_turn"
    real = answers._settled
    said: list[dict[str, Any]] = []

    async def settled(task: Any) -> Any:
        ended = await real(task)
        if not said:
            slot = turn.entered[0]["slot"]
            assert not slot.running
            said.append(await stop_slot_turn(client.state, slot))
            again = await stop_slot_turn(client.state, slot)
            assert again["info"] == "not running"
            # A call whose check outlived its lost connection.
            assert "stopped" in str(structured.submit(structured.turn_of(slot), GOOD, call=1))
        return ended

    monkeypatch.setattr(answers, "_settled", settled)
    _response, body = await _ask(client, ASKED)
    assert said == [{"ok": True}]
    assert (body["status"], body["output"]) == ("cancelled", [])
    assert len(turn.entered) == 1
    (card,) = [row for row in turn.entered[0]["slot"].messages if is_stop_event_row(row)]
    assert parse_cls_meta(card["cls"])["state"] == "stopped"


@pytest.mark.asyncio
async def test_a_stop_taken_before_a_time_limit_was_read_is_still_the_answer(
    client, monkeypatch
) -> None:
    from kiro_crew.dashboard.chat_handlers import stop_slot_turn

    turn = _turn(client, monkeypatch, [None, GOOD])
    turn.raises = TurnTimeoutError(1)
    real = answers._settled

    async def settled(task: Any) -> Any:
        ended = await real(task)
        assert await stop_slot_turn(client.state, turn.entered[0]["slot"]) == {"ok": True}
        return ended

    monkeypatch.setattr(answers, "_settled", settled)
    _response, body = await _ask(client, ASKED)
    assert (body["status"], body["incomplete_details"]) == ("cancelled", None)
    assert len(turn.entered) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("ending", "source", "info", "status"),
    [
        ("itself", "dashboard", None, "cancelled"),
        # The /v1 cancel and a revoke mark the request itself; their stop is no press.
        ("itself", "crew_api", "not running", "completed"),
        ("stopped", "dashboard", "not running", "cancelled"),
        ("time limit", "dashboard", "not running", "incomplete"),
        ("error", "dashboard", "not running", "failed"),
        ("credits", "dashboard", "not running", "incomplete"),
    ],
)
async def test_a_stop_while_an_ended_attempts_answer_is_built(
    client, monkeypatch, ending, source, info, status
) -> None:
    from kiro_crew.dashboard.chat_api import turn_stop

    turn = _turn(client, monkeypatch, [None, GOOD])
    turn.stop_reason = "end_turn"
    if ending == "time limit":
        turn.raises = TurnTimeoutError(1)
    elif ending == "error":
        turn.rows = [("error", "it broke", None)]
    said: list[dict[str, Any]] = []

    async def run(state: Any, slot: Any, message: str, **kwargs: Any) -> None:
        if ending == "stopped":
            turn_stop._open_stop_event_card(slot, "stopping")
            turn_stop._resolve_stop_event(slot, "soft")
        slot._credit_stopped = ending == "credits"
        await turn(state, slot, message, **kwargs)

    def pending(_feed: Any) -> set[Any]:
        if said:
            return set()

        async def press() -> None:
            slot = turn.entered[0]["slot"]
            said.append(await turn_stop.stop_slot_turn(client.state, slot, source=source))

        return {asyncio.ensure_future(press())}

    monkeypatch.setattr(responses, "_run_chat", run)
    monkeypatch.setattr(answers.Feed, "pending", pending)
    _response, body = await _ask(client, ASKED)
    assert [answer.get("info") for answer in said] == [info]
    assert body["status"] == status
    assert len(turn.entered) == (2 if status == "completed" else 1)
    cards = [row for row in turn.entered[0]["slot"].messages if is_stop_event_row(row)]
    assert len(cards) == (1 if status == "cancelled" else 0)


@pytest.mark.asyncio
@pytest.mark.parametrize("results", [[GOOD], [None, None]])
async def test_a_stop_with_no_attempt_left_still_says_not_running(
    client, monkeypatch, results
) -> None:
    from kiro_crew.dashboard.chat_handlers import stop_slot_turn

    turn = _turn(client, monkeypatch, results)
    turn.stop_reason = "end_turn"
    real = answers._settled
    said: list[dict[str, Any]] = []

    async def settled(task: Any) -> Any:
        ended = await real(task)
        if len(turn.entered) == len(results):
            said.append(await stop_slot_turn(client.state, turn.entered[-1]["slot"]))
        return ended

    monkeypatch.setattr(answers, "_settled", settled)
    _response, body = await _ask(client, ASKED)
    assert [answer["info"] for answer in said] == ["not running"]
    assert body["status"] == ("completed" if results == [GOOD] else "incomplete")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("outcome", "status", "attempts"), [("acked", "cancelled", 1), ("compacting", "completed", 2)]
)
async def test_a_stop_during_a_first_attempt_that_ends_by_itself(
    client, monkeypatch, outcome, status, attempts
) -> None:
    from kiro_crew.dashboard.chat_handlers import stop_slot_turn

    turn = _turn(client, monkeypatch, [None, GOOD])
    turn.stop_reason = "end_turn"
    client.state.sessions.stop_turn = AsyncMock(return_value=outcome)

    async def run(state: Any, slot: Any, message: str, **kwargs: Any) -> None:
        if not turn.entered:
            slot.task = asyncio.current_task()
            assert (await stop_slot_turn(state, slot))["ok"] is True
        await turn(state, slot, message, **kwargs)

    monkeypatch.setattr(responses, "_run_chat", run)
    _response, body = await _ask(client, ASKED)
    assert (body["status"], len(turn.entered)) == (status, attempts)
    assert (body["output"] == []) is (status == "cancelled")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("stop", "status", "attempts"),
    [("", "completed", 2), ("settled", "cancelled", 1), ("pending", "cancelled", 1)],
)
async def test_run_now_during_the_first_attempt_is_no_stop_of_the_request(
    client, monkeypatch, stop, status, attempts
) -> None:
    from kiro_crew.dashboard.chat_api import turn_stop

    turn = _turn(client, monkeypatch, [None, GOOD])
    turn.stop_reason = "end_turn"

    async def run(state: Any, slot: Any, message: str, **kwargs: Any) -> None:
        if not turn.entered:
            card = turn_stop._open_stop_event_card(slot, "interrupting")
            if stop:  # a Stop pressed while Run now was still ending the turn
                slot._stop_escalated_card_id = card
            if stop != "pending":  # the kill settles the card only once it is done
                turn_stop._resolve_stop_event(slot, "hard" if stop else "soft")
        await turn(state, slot, message, **kwargs)

    monkeypatch.setattr(responses, "_run_chat", run)
    _response, body = await _ask(client, ASKED)
    assert (body["status"], len(turn.entered)) == (status, attempts)
