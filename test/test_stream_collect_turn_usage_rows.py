"""Turns with no usage writer of their own write one usage row for what they were billed.

``stream_and_collect`` returns only text, so a turn's credits reach the Spend tab
and the Usage page only when its caller writes the row. An app's agent turn and
its one-shot call, the lessons draft, the judge's call on a session of its own (and
the memory provider bench's, which reuses it), a sub-agent report injected into its
parent's session, a workflow authoring turn and a task run's lesson extraction each
write ONE row, keyed by the session the turn ran on, with the credits the turn was
billed. A turn the backend billed and then failed writes its row too, marked
undelivered, and the failure propagates unchanged. An app's agent turn or a sub-agent
report whose caller gets no reply text writes its row marked undelivered as well: a
refusal the caller is handed is reply text, a quoted directive marker is not. A turn
returns without waiting on its row's file append, so the append never costs a turn its
budget.

Each stream here bills the turn the way ``stream_and_collect``'s ``finally`` does:
it publishes the turn's total on the provider for the caller's read.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
import test_app_agent_turn_sdk as app_turns
from test_app_agent_turn_sdk import (  # noqa: F401 -- fixtures register by import
    _every_agent_is_the_apps_own,
    _every_key_is_a_new_conversation,
    _host_default,
    admitted,
)
from test_gateway_runtime_charge import done, kept  # noqa: F401 -- fixtures
from test_gateway_subagent_wiring import _Done, make_info
from test_workflows_service import GOOD_SCRIPT, FakeSessions

import kiro_crew.taskrunner as taskrunner_mod
import kiro_crew.workflows.service as svc_mod
from kiro_crew import llm_helpers, session_directive
from kiro_crew.acp.types import (
    EVENT_TEXT_CHUNK,
    EVENT_TOOL_CALL,
    EVENT_TOOL_RESULT,
    AcpEvent,
    TurnUsage,
)
from kiro_crew.dashboard import request_priority
from kiro_crew.dashboard.handlers import member_export, memory_provider_bench
from kiro_crew.dashboard.handlers import usage as usage_mod
from kiro_crew.decisions import impl_llm
from kiro_crew.llm_helpers_parts.turn_usage import _TURN_BILLED_ATTR, _billing_stats
from kiro_crew.session import BACKGROUND_KEY
from kiro_crew.slack import gateway as gw_mod
from kiro_crew.taskrunner_parts import run_reporting
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS
from kiro_crew.workflows.service import WorkflowService

#: Names a hang only; every awaited turn here finishes on its own signal.
_BOUND = 30.0


class _Failure(Exception):
    """The turn's own failure, told apart from any other by identity."""


@pytest.fixture
def rows(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """Every usage row handed to the token-record writer; nothing is written."""
    out: list[dict[str, Any]] = []

    async def _record(slot_key: str, _model: str, usage: Any, *_a: Any, **kw: Any) -> None:
        out.append(
            {
                "slot": slot_key,
                "credits": usage.credits,
                "surface": kw["surface"],
                "trigger": kw["trigger"],
                "app": kw.get("app", ""),
                "delivered": kw.get("delivered"),
            }
        )

    monkeypatch.setattr(usage_mod, "persist_token_record_async", _record)
    return out


def _bill(provider: Any, credits: float) -> None:
    """What ``stream_and_collect`` leaves on *provider* for the turn it ran."""
    setattr(provider, _TURN_BILLED_ATTR, (_billing_stats(provider), TurnUsage(credits=credits)))


def _billing_stream(reply: Any, credits: float, *, then_raise: BaseException | None = None):
    async def _stream(provider: Any, _message: Any, **_kwargs: Any) -> Any:
        _bill(provider, credits)
        if then_raise is not None:
            raise then_raise
        return reply

    return _stream


@pytest.mark.parametrize(
    ("call", "key", "surface", "delivered"),
    [
        ("run", f"{app_turns.APP}-u-1", "app", True),
        ("run_oneshot", f"{app_turns.APP}-sum-", "bg:app_oneshot", None),
    ],
)
@pytest.mark.usefixtures("admitted")
def test_an_apps_agent_turn_writes_one_row(monkeypatch, rows, call, key, surface, delivered):
    monkeypatch.setattr(llm_helpers, "stream_and_collect", _billing_stream("reply", 3.5))
    sdk = app_turns._sdk(app_turns._Manager())
    if call == "run":
        turn = sdk.run(key, "read the config", agent="a1")
    else:
        turn = sdk.run_oneshot("summarize", label="sum")

    assert asyncio.run(asyncio.wait_for(turn, _BOUND)) == "reply"

    assert len(rows) == 1, rows
    assert rows[0]["slot"].startswith(key)
    assert rows[0] | {"slot": ""} == {
        "slot": "",
        "credits": 3.5,
        "surface": surface,
        "trigger": "app",
        "app": app_turns.APP,
        "delivered": delivered,
    }


@pytest.mark.usefixtures("admitted")
def test_an_apps_agent_turn_billed_then_failed_writes_its_row_undelivered(monkeypatch, rows):
    failure = _Failure("the context overflowed before any reply")
    monkeypatch.setattr(
        llm_helpers, "stream_and_collect", _billing_stream("", 3.5, then_raise=failure)
    )
    key = f"{app_turns.APP}-u-1"
    turn = app_turns._sdk(app_turns._Manager()).run(key, "read the config", agent="a1")

    with pytest.raises(_Failure) as raised:
        asyncio.run(asyncio.wait_for(turn, _BOUND))

    # The app gets a clean copy (``app_redaction.masks_errors``), of the same type and words.
    assert str(raised.value) == str(failure)
    # The Usage page counts an undelivered row as the prompt alone, never a reply.
    assert rows == [
        {
            "slot": key,
            "credits": 3.5,
            "surface": "app",
            "trigger": "app",
            "app": app_turns.APP,
            "delivered": False,
        }
    ]


@pytest.mark.usefixtures("admitted")
def test_an_apps_agent_turn_billed_with_no_reply_text_writes_its_row_undelivered(monkeypatch, rows):
    monkeypatch.setattr(llm_helpers, "stream_and_collect", _billing_stream("", 3.5))
    key = f"{app_turns.APP}-u-1"
    turn = app_turns._sdk(app_turns._Manager()).run(key, "read the config", agent="a1")

    assert asyncio.run(asyncio.wait_for(turn, _BOUND)) == ""

    # A quiet end returns normally, yet the app got no reply: the prompt alone.
    assert rows == [
        {
            "slot": key,
            "credits": 3.5,
            "surface": "app",
            "trigger": "app",
            "app": app_turns.APP,
            "delivered": False,
        }
    ]


@pytest.mark.usefixtures("admitted")
def test_an_apps_budgeted_turn_returns_its_reply_while_its_row_append_is_pending(monkeypatch):
    handed: list[tuple[str, float]] = []

    async def _append(slot_key: str, _model: str, usage: Any, *_a: Any, **_kw: Any) -> None:
        handed.append((slot_key, usage.credits))
        # Never set: the append is still pending when the turn returns.
        await asyncio.Event().wait()

    monkeypatch.setattr(usage_mod, "persist_token_record_async", _append)
    monkeypatch.setattr(llm_helpers, "stream_and_collect", _billing_stream("reply", 3.5))
    key = f"{app_turns.APP}-u-1"
    turn = app_turns._sdk(app_turns._Manager()).run(
        key, "read the config", agent="a1", timeout_secs=FALLBACK_TIMEOUT_SECS
    )

    # The turn's budget bounds its reply, never its row's append.
    assert asyncio.run(turn) == "reply"
    assert handed == [(key, 3.5)]


@pytest.mark.asyncio
async def test_the_lessons_draft_writes_one_row(monkeypatch, rows):
    sessions = MagicMock()
    sessions.get_or_create = AsyncMock(return_value=(SimpleNamespace(), True, False))
    sessions.destroy = AsyncMock()
    request = MagicMock()
    request.app = {"state": MagicMock(sessions=sessions)}
    monkeypatch.setattr(llm_helpers, "stream_and_collect", _billing_stream("draft", 1.5))
    monkeypatch.setattr(request_priority, "owner_start_priority", lambda _r: None)

    assert await member_export._draft_turn(request, "prompt") == "draft"

    (key,) = [call.args[0] for call in sessions.get_or_create.await_args_list]
    assert rows == [
        {
            "slot": key,
            "credits": 1.5,
            "surface": "bg:lessons_draft",
            "trigger": "system",
            "app": "",
            "delivered": None,
        }
    ]


@pytest.mark.asyncio
async def test_a_judge_call_billed_then_failed_writes_one_row_and_raises(monkeypatch, rows):
    sessions = MagicMock()
    sessions.get_or_create = AsyncMock(return_value=(SimpleNamespace(), True, False))
    sessions.destroy = AsyncMock()
    failure = _Failure("the backend failed after billing")
    monkeypatch.setattr(
        llm_helpers, "stream_and_collect", _billing_stream("", 0.75, then_raise=failure)
    )

    with pytest.raises(_Failure) as raised:
        await impl_llm._call_on_own_session(sessions, "prompt", "")

    assert raised.value is failure
    (key,) = [call.args[0] for call in sessions.get_or_create.await_args_list]
    # Billed under the judge's feature, as its shared-runtime call is.
    assert rows == [
        {
            "slot": key,
            "credits": 0.75,
            "surface": "bg:wake_judge",
            "trigger": "system",
            "app": "",
            "delivered": False,
        }
    ]
    sessions.destroy.assert_awaited_once_with(key)


@pytest.mark.asyncio
async def test_a_memory_bench_call_writes_one_row_of_its_own(monkeypatch, rows):
    sessions = MagicMock()
    sessions.get_or_create = AsyncMock(return_value=(SimpleNamespace(), True, False))
    sessions.destroy = AsyncMock()
    monkeypatch.setattr(llm_helpers, "stream_and_collect", _billing_stream("answer", 0.25))
    request = SimpleNamespace(app={"state": SimpleNamespace(sessions=sessions)})

    assert await memory_provider_bench._llm(request, "")("prompt") == "answer"

    (key,) = [call.args[0] for call in sessions.get_or_create.await_args_list]
    assert rows == [
        {
            "slot": key,
            "credits": 0.25,
            "surface": "bg:memory_bench",
            "trigger": "system",
            "app": "",
            "delivered": None,
        }
    ]


@pytest.mark.asyncio
async def test_a_sub_agent_report_injected_into_its_parent_writes_one_row(
    monkeypatch, rows, kept: _Done  # noqa: F811 -- the imported fixture
):
    async def _landing(provider: Any, message: Any, **kwargs: Any) -> str:
        reply = await _billing_stream("parent reply", 2.0)(provider, message)
        kwargs["on_complete"](SimpleNamespace(stop_reason="end_turn"))
        return reply

    events: list[tuple[str, str, Any]] = []
    monkeypatch.setattr(gw_mod, "stream_and_collect", _landing)
    monkeypatch.setattr(
        gw_mod,
        "record_interaction_event",
        lambda _client, key, surface, usage=None: events.append((key, surface, usage)),
    )
    info = make_info(parent="cron:j1")

    await kept.done(info)

    assert info._report_delivered is True
    # The landed turn's interaction event carries the total the row's read consumed.
    assert [(key, surface, getattr(usage, "credits", None)) for key, surface, usage in events] == [
        ("cron:j1", "subagent_report", 2.0)
    ]
    assert rows == [
        {
            "slot": "cron:j1",
            "credits": 2.0,
            "surface": "subagent_report",
            "trigger": "subagent",
            "app": "",
            "delivered": True,
        }
    ]


#: A directive tool's marker line alone, as a reply that quotes the tool's result
#: carries it: ``strip_quoted_markers`` drops the whole line.
_MARKER_LINE = session_directive.encode(
    "autonudge_stop", {"reason": "done"}, "Stop REQUESTED."
).split("\n")[-1]
_REFUSED = "Error: set_project only works from a user-facing session"


def _protocol_only_stream(*, refused: bool):
    """A billed turn whose own reply is protocol only, each event handed to ``on_event``.

    *refused*: it calls ``set_project``, a directive only a person's turn may issue,
    and ends with no text; otherwise its whole reply is a quoted marker line.
    """

    async def _stream(provider: Any, _message: Any, *, on_event: Any, **_kw: Any) -> str:
        _bill(provider, 2.0)
        if not refused:
            await on_event(AcpEvent(kind=EVENT_TEXT_CHUNK, text=_MARKER_LINE))
            return _MARKER_LINE
        await on_event(
            AcpEvent(
                kind=EVENT_TOOL_CALL,
                tool_call_id="tc-1",
                tool_name="set_project",
                mcp_server_name=session_directive.CORE_MCP_SERVER,
            )
        )
        await on_event(AcpEvent(kind=EVENT_TOOL_RESULT, tool_call_id="tc-1", tool_final=True))
        return ""

    return _stream


@pytest.mark.parametrize("refused", [True, False], ids=["refusal-only", "marker-only"])
@pytest.mark.parametrize("site", ["app_turn", "subagent_report"])
@pytest.mark.usefixtures("admitted")
@pytest.mark.asyncio
async def test_a_rows_delivered_is_whether_its_caller_got_reply_text(
    monkeypatch, rows, kept: _Done, site, refused  # noqa: F811 -- the imported fixture
):
    monkeypatch.setattr("kiro_crew.sel.sel", lambda: MagicMock())
    stream = _protocol_only_stream(refused=refused)
    if site == "app_turn":
        monkeypatch.setattr(llm_helpers, "stream_and_collect", stream)
        key, surface, trigger, app = f"{app_turns.APP}-u-1", "app", "app", app_turns.APP
        turn = app_turns._sdk(app_turns._Manager()).run(key, "a line", agent="a1")
        got = await asyncio.wait_for(turn, _BOUND)
    else:
        monkeypatch.setattr(gw_mod, "stream_and_collect", stream)
        key, surface, trigger, app = "cron:j1", "subagent_report", "subagent", ""
        await kept.done(make_info(parent=key))
        # The cron route delivers the report turn's text only when there is some.
        handed = kept.orch._deliver_cron_response.await_args
        got = handed.args[1] if handed is not None else ""

    if refused:
        assert got.startswith(_REFUSED), got
    else:
        assert got == ""
    assert rows == [
        {
            "slot": key,
            "credits": 2.0,
            "surface": surface,
            "trigger": trigger,
            "app": app,
            "delivered": refused,
        }
    ]


@pytest.mark.asyncio
async def test_a_workflow_authoring_turn_writes_one_row(monkeypatch, rows):
    # service.py binds stream_and_collect at module top.
    monkeypatch.setattr(svc_mod, "stream_and_collect", _billing_stream(GOOD_SCRIPT, 1.25))
    sessions = FakeSessions([GOOD_SCRIPT])

    out = await WorkflowService(sessions=sessions).author("x")

    assert out["ok"] is True
    (key,) = [key for key, _kw in sessions.acquired]
    assert rows == [
        {
            "slot": key,
            "credits": 1.25,
            "surface": "workflow",
            "trigger": "workflow",
            "app": "",
            "delivered": True,
        }
    ]


@pytest.mark.parametrize(
    ("runtime_key", "slot"),
    [("taskrunner:r1:runtime", "taskrunner:r1:runtime:lesson"), ("", BACKGROUND_KEY)],
)
@pytest.mark.asyncio
async def test_a_task_runs_lesson_extraction_writes_one_row(monkeypatch, rows, runtime_key, slot):
    # Through the taskrunner facade, which reaches every owner that binds the name.
    monkeypatch.setattr(
        taskrunner_mod, "stream_and_collect_json", _billing_stream({"rule": "R"}, 0.5)
    )
    sessions = MagicMock()
    sessions.open_task_session = AsyncMock(return_value=(SimpleNamespace(), True, False))
    sessions.get_or_create = AsyncMock(return_value=(SimpleNamespace(), True, False))
    sessions.reset = AsyncMock()
    sessions.recycle_background = AsyncMock()
    runner = SimpleNamespace(_ctx=None, _sessions=sessions)
    monkeypatch.setattr("kiro_crew.context.inherit_session_memory", AsyncMock())

    out = await run_reporting._call_llm_for_lesson(runner, "p", runtime_key=runtime_key, agent="a1")

    assert out == {"rule": "R"}
    assert rows == [
        {
            "slot": slot,
            "credits": 0.5,
            "surface": "bg:task_lesson",
            "trigger": "workflow",
            "app": "",
            "delivered": None,
        }
    ]
