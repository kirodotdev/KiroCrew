"""``GET /v1/crew/chats/{chat_id}/stream`` for a cron-born tab: the scheduler's run.

The scheduler runs the job on the tab's ``cron:<id>`` session, outside the slot, so
no turn opens in the slot: the run opens the tab's record itself and feeds it the
text it delivers, redacted as the wire is, through the real cron callback and the
real stream loop. The record, its events and the route are the ones
``test_crew_api_chat_stream`` covers, whose helpers these tests share.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import pytest
from aiohttp.test_utils import TestClient, TestServer
from test_crew_api_chat_stream import (
    _ANSWER,
    _REFUSED,
    CHAT,
    OWNER,
    _app,
    _deltas,
    _events,
    _first,
    _open,
    _read,
    _refusal_hop,
    _State,
    _tool,
)

from kiro_crew.acp.types import STOP_REASON_END_TURN
from kiro_crew.dashboard import crew_api_chat_stream as stream
from kiro_crew.dashboard import crew_api_chat_stream_route as route


@pytest.fixture(autouse=True)
def _history_key(_floor_monkeypatch) -> None:
    # The stream tests' own key, so a record and the listed row name the same history.
    _floor_monkeypatch.setattr(
        "kiro_crew.dashboard.chat_utils_slots.slot_history_key",
        lambda slot: f"dashboard:{slot.key}",
    )


@pytest.mark.asyncio
async def test_a_cron_born_tabs_scheduled_run_streams_the_text_it_delivers(monkeypatch) -> None:
    # The scheduler runs the job on the tab's ``cron:<id>`` session, outside the slot,
    # through the real cron callback: no turn opens in the slot, so the run opens the
    # tab's record itself. A refused segment is withdrawn as the delivered text is.
    from cron_gateway_integration_helpers import _make_llm_job
    from test_gateway_cron_turn import _Fire

    from kiro_crew.slack import gateway as gw_mod

    fire = _Fire(monkeypatch)
    state = fire.gw.dashboard_state
    state.owner_id = OWNER
    tab = SimpleNamespace(
        key="cron-lj1",
        agent="kirocrew",
        linked_session_key="cron:lj1",
        running=False,
        messages=[{"role": "user"}, {"role": "assistant"}],
        workspace="",
    )
    state.get_slot = lambda name: tab if name == tab.key else None
    row = {"key": tab.key, "history_key": f"dashboard:{tab.key}"}
    ctx = SimpleNamespace(is_owner=lambda: (lambda _p: True), shared=False)

    async def _find(_state: Any, chat: str):
        return (dict(row), tab, ctx) if chat == CHAT else None

    monkeypatch.setattr(route, "_find", _find)
    monkeypatch.setattr(route, "_still_listed", lambda *_a: True)
    seen: dict[str, Any] = {}
    async with TestClient(TestServer(_app(state))) as client:
        idle = await client.get(f"/v1/crew/chats/{CHAT}/stream")
        assert (idle.status, (await idle.json())["error"]["code"]) == (404, "turn_not_running")

        async def _stream(_client: Any, _msg: str, *, on_chunk, on_event, on_complete, **_kw):
            on_chunk("Checking the ")
            on_chunk("logs.")
            await on_event(_tool(1))
            on_chunk(_REFUSED)
            await on_event(_refusal_hop())
            seen["resp"] = await client.get(f"/v1/crew/chats/{CHAT}/stream")
            if seen["resp"].status == 200:
                seen["head"] = await _first(seen["resp"], 2)
            on_chunk(_ANSWER)
            on_complete(SimpleNamespace(stop_reason=STOP_REASON_END_TURN))
            return "Checking the logs." + _ANSWER

        monkeypatch.setattr(gw_mod, "stream_and_collect", _stream)
        assert await fire.fire(_make_llm_job()) == "Checking the logs." + _ANSWER
        assert seen["resp"].status == 200
        events = seen["head"] + await _read(seen["resp"])
    assert [e["sequence_number"] for e in events] == list(range(len(events)))
    assert events[0]["response"]["metadata"] == {"chat": CHAT, "turn": "3"}
    done = [e["item"] for e in events if e["type"] == "response.output_item.done"]
    assert [(i["status"], i["content"][0]["text"]) for i in done] == [
        ("completed", "Checking the logs."),
        ("incomplete", _REFUSED),
        ("completed", _ANSWER),
    ]
    assert events[-1]["type"] == "response.completed"
    output = events[-1]["response"]["output"]
    assert [i["content"][0]["text"] for i in output] == ["Checking the logs.", _ANSWER]
    assert stream.running(state, tab.key) is None


@pytest.mark.asyncio
async def test_a_cron_run_retried_after_its_process_died_ends_the_dead_attempts_record(
    monkeypatch,
) -> None:
    # The process dies after dispatch while the owner's turn waits on the job's
    # session, so the retry opens no record and delivers. The dead attempt's record
    # ends before the retry, incomplete, and nothing closes it "failed" after.
    from cron_gateway_integration_helpers import _make_llm_job
    from test_gateway_cron_turn import _Fire

    from kiro_crew.acp.client import AcpError
    from kiro_crew.slack import gateway as gw_mod

    fire = _Fire(monkeypatch)
    state = fire.gw.dashboard_state
    tab = SimpleNamespace(
        key="cron-lj1",
        agent="kirocrew",
        linked_session_key="cron:lj1",
        running=False,
        messages=[{"role": "user"}, {"role": "assistant"}],
        workspace="",
    )
    state.get_slot = lambda name: tab if name == tab.key else None
    closes: list[tuple[str, int, str | None]] = []
    close_turn = stream.close_turn

    def _close(state_: Any, key: str, turn: int, result: str | None) -> None:
        closes.append((key, turn, result))
        close_turn(state_, key, turn, result)

    monkeypatch.setattr(stream, "close_turn", _close)
    records: list[stream._Turn | None] = []

    async def _stream(_client: Any, _msg: str, *, on_chunk, on_complete, **_kw):
        records.append(stream.running(state, tab.key))
        if len(records) == 1:
            on_chunk("Checking the logs.")
            tab.running = True  # the owner's turn starts and waits on the job's session
            raise AcpError("ACP process exited (code=1)")
        on_complete(SimpleNamespace(stop_reason=STOP_REASON_END_TURN))
        return _ANSWER

    monkeypatch.setattr(gw_mod, "stream_and_collect", _stream)
    assert await fire.fire(_make_llm_job()) == _ANSWER
    dead, during_retry = records
    assert dead is not None and dead.result == "incomplete"
    assert during_retry is None
    assert closes == [(tab.key, 3, "incomplete")]


async def _cron_run(monkeypatch, fake: Any) -> tuple[str, list[dict[str, Any]]]:
    """Run *fake* as the stream of a cron run that feeds a tab's record; return the
    run's text and every event of the record, ended ``completed``."""
    from kiro_crew.slack import gateway as gw_mod
    from kiro_crew.slack.gateway import _cron_stream_with_posttoken_resume

    state = _State("cron-lj1")
    record = _open(state, 3)
    monkeypatch.setattr(gw_mod, "stream_and_collect", fake)
    monkeypatch.setattr(gw_mod, "transient_retry_delay", lambda _n: 0.0)
    text, _ = await _cron_stream_with_posttoken_resume(
        SimpleNamespace(),
        "sweep the logs",
        job_name="lj1",
        directive_refusals=[],
        live_tab=(state, state.slot.key),
    )
    stream.close_turn(state, state.slot.key, 3, "completed")
    return text, _events(record)


def _transient() -> Exception:
    from kiro_crew.acp.client import AcpError

    error = AcpError("backend 500 upstream error")
    error.transient = True
    return error


def _continuous(*chunks: str) -> str:
    """What one StreamRedactor fed *chunks* in order emits, released as the run does."""
    from kiro_crew.security import StreamRedactor

    wsred = StreamRedactor()
    return "".join(wsred.feed(c) + wsred.release_sentence_end() for c in chunks) + wsred.flush()


def _split_key() -> tuple[str, tuple[str, str]]:
    """A credential, and two chunks of text that split it."""
    from kiro_crew.security import redact
    from kiro_crew.testing.synthetic_credentials import github_classic

    key = github_classic(seed=41)
    assert redact(key) != key
    return key, ("The key is " + key[:6], key[6:] + " done.")


@pytest.mark.asyncio
async def test_a_refusal_hop_after_a_cron_runs_continue_keeps_the_text_before_it(
    monkeypatch,
) -> None:
    # A transient error after text: the run's one continue starts a fold of its own,
    # and the record starts a segment with it, so a refusal hop in the continue
    # withdraws only the continue's own text, as the delivered text does.
    calls: list[str] = []

    async def _stream(_client: Any, msg: str, *, on_chunk, on_event, **_kw):
        calls.append(msg)
        if len(calls) == 1:
            on_chunk("Read the logs. ")
            raise _transient()
        on_chunk(_REFUSED)
        await on_event(_refusal_hop())
        on_chunk(_ANSWER)
        return _ANSWER

    text, events = await _cron_run(monkeypatch, _stream)
    assert len(calls) == 2 and text == "Read the logs. " + _ANSWER
    done = [e["item"] for e in events if e["type"] == "response.output_item.done"]
    assert [(i["status"], i["content"][0]["text"]) for i in done] == [
        ("completed", "Read the logs. "),
        ("incomplete", _REFUSED),
        ("completed", _ANSWER),
    ]
    output = events[-1]["response"]["output"]
    assert "".join(i["content"][0]["text"] for i in output) == text


@pytest.mark.asyncio
@pytest.mark.parametrize("refused", ["", "Sorry"], ids=["tool-call", "withdrawn-after-it"])
async def test_a_credential_a_cron_runs_tool_call_splits_is_redacted_whole(
    monkeypatch, refused
) -> None:
    # The text goes on after the tool call, so the run the redactor withholds there
    # waits for it. A refusal hop withdraws only the text after the call: "Sorry",
    # which the redactor held with that run, goes and the run stays.
    key, chunks = _split_key()

    async def _stream(_client: Any, _msg: str, *, on_chunk, on_event, **_kw):
        on_chunk(chunks[0])
        await on_event(_tool(1))
        if refused:
            on_chunk(refused)
            await on_event(_refusal_hop())
        on_chunk(chunks[1])
        return "".join(chunks)

    text, events = await _cron_run(monkeypatch, _stream)
    assert text == "".join(chunks)
    assert key[6:] not in json.dumps(events)
    assert _deltas(events) == _continuous(*chunks)


@pytest.mark.asyncio
async def test_a_refusal_hop_after_a_cron_runs_tool_call_keeps_the_label_before_it(
    monkeypatch,
) -> None:
    # The redactor withholds a credential label at the tool call. A refusal hop
    # withdraws the value after it, and the fallback's value is redacted with that
    # label before it, as the delivered text is.
    from kiro_crew.security import redact
    from kiro_crew.testing.synthetic_credentials import synth

    pre = "Send it with Authorization: Bearer "
    refused, answer = synth(40, seed=7) + "\n", synth(40, seed=8) + "\n"
    assert redact(answer) == answer and redact(pre + answer) != pre + answer

    async def _stream(_client: Any, _msg: str, *, on_chunk, on_event, **_kw):
        on_chunk(pre)
        await on_event(_tool(1))
        on_chunk(refused)
        await on_event(_refusal_hop())
        on_chunk(answer)
        return pre + answer

    text, events = await _cron_run(monkeypatch, _stream)
    assert text == pre + answer
    assert refused.strip() not in json.dumps(events) and answer.strip() not in json.dumps(events)
    output = "".join(i["content"][0]["text"] for i in events[-1]["response"]["output"])
    assert output == _continuous(pre, answer) == redact(text)


@pytest.mark.asyncio
async def test_a_credential_a_cron_runs_continue_splits_is_redacted_whole(monkeypatch) -> None:
    # The continue after a transient error goes on with the same text, so the run the
    # redactor withholds at the error waits for the continue's text.
    key, chunks = _split_key()
    calls: list[str] = []

    async def _stream(_client: Any, msg: str, *, on_chunk, **_kw):
        calls.append(msg)
        if len(calls) == 1:
            on_chunk(chunks[0])
            raise _transient()
        on_chunk(chunks[1])
        return chunks[1]

    text, events = await _cron_run(monkeypatch, _stream)
    assert len(calls) == 2 and text == "".join(chunks)
    assert key[6:] not in json.dumps(events)
    assert _deltas(events) == _continuous(*chunks)


@pytest.mark.asyncio
async def test_a_word_a_cron_runs_tool_call_holds_opens_the_item_after_it(monkeypatch) -> None:
    # The redactor withholds the unfinished last word at the tool call. The tab keeps
    # one result row, so the word opens the item after the call, with the text there.
    async def _stream(_client: Any, _msg: str, *, on_chunk, on_event, **_kw):
        on_chunk("Let me check the config")
        await on_event(_tool(1))
        on_chunk(" file now.")
        return "Let me check the config file now."

    text, events = await _cron_run(monkeypatch, _stream)
    output = [i["content"][0]["text"] for i in events[-1]["response"]["output"]]
    assert output == ["Let me check the ", "config file now."]
    assert "".join(output) == text == "Let me check the config file now."


@pytest.mark.asyncio
async def test_a_word_a_cron_runs_tool_call_holds_shows_once_after_a_refusal_hop_and_a_second_call(
    monkeypatch,
) -> None:
    # The hop withdraws the text after the first call and puts the redactor back as
    # that call left it, so the word it still holds there shows once, with the
    # fallback's text after the second call.
    async def _stream(_client: Any, _msg: str, *, on_chunk, on_event, **_kw):
        on_chunk("Let me check the config")
        await on_event(_tool(1))
        on_chunk(" file now.")
        await on_event(_refusal_hop())
        await on_event(_tool(2))
        on_chunk(" file again.")
        return "Let me check the config file again."

    text, events = await _cron_run(monkeypatch, _stream)
    assert text == "Let me check the config file again."
    output = "".join(i["content"][0]["text"] for i in events[-1]["response"]["output"])
    assert output == text == _continuous("Let me check the config", " file again.")
