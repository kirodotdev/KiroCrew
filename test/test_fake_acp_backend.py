"""Unit tests for the packaged fake ACP backend.

These run in the standard pytest suite (NOT gated behind ``KIROCREW_E2E``), so
they give coverage on ``kiro_crew.testing.fake_acp_backend`` without spawning a
gateway. ``test_e2e_smoke.py`` exercises the fake end-to-end through a real
gateway subprocess; this file locks the JSON-RPC frame shapes fast, in-process.
"""

from __future__ import annotations

import io
import json
import os
import queue
import time
from typing import Any

import pytest

from kiro_crew.testing import fake_acp_backend as fake


def _capture(monkeypatch) -> io.StringIO:
    """Redirect the fake's stdout to a buffer for the duration of the test."""
    buf = io.StringIO()
    monkeypatch.setattr(fake.sys, "stdout", buf)
    monkeypatch.setattr(fake, "_SESSIONS", {"s1": ([], "")})
    return buf


def _messages(buf: io.StringIO) -> list[dict[str, Any]]:
    return [json.loads(line) for line in buf.getvalue().splitlines() if line.strip()]


def test_initialize_advertises_no_load_session(monkeypatch):
    buf = _capture(monkeypatch)
    fake._handle({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
    (msg,) = _messages(buf)
    assert msg["id"] == 1
    assert msg["result"]["protocolVersion"] == fake.PROTOCOL_VERSION
    assert msg["result"]["agentCapabilities"]["loadSession"] is False


def test_session_new_returns_session_id(monkeypatch):
    buf = _capture(monkeypatch)
    fake._handle({"jsonrpc": "2.0", "id": 2, "method": "session/new", "params": {}})
    (msg,) = _messages(buf)
    assert msg["result"]["sessionId"] == fake._SESSION_ID


def test_unknown_request_gets_empty_result(monkeypatch):
    buf = _capture(monkeypatch)
    fake._handle(
        {"jsonrpc": "2.0", "id": 3, "method": "session/set_mode", "params": {}}
    )
    (msg,) = _messages(buf)
    assert msg == {"jsonrpc": "2.0", "id": 3, "result": {}}


def test_response_and_notification_are_ignored(monkeypatch):
    buf = _capture(monkeypatch)
    # A response to one of our requests (has id, no method) -> ignored.
    fake._handle(
        {"jsonrpc": "2.0", "id": fake._PERMISSION_REQ_ID, "result": {"outcome": {}}}
    )
    # A notification (has method, no id) -> nothing to answer.
    fake._handle({"jsonrpc": "2.0", "method": "session/cancel", "params": {}})
    assert _messages(buf) == []


def test_plain_prompt_streams_reply_then_end_turn(monkeypatch):
    buf = _capture(monkeypatch)
    fake._handle(
        {
            "jsonrpc": "2.0",
            "id": 4,
            "method": "session/prompt",
            "params": {
                "sessionId": "s1",
                "prompt": [{"type": "text", "text": "hello"}],
            },
        }
    )
    msgs = _messages(buf)
    assert [m.get("method", "result") for m in msgs] == ["session/update", "result"]
    chunk = msgs[0]["params"]["update"]
    assert msgs[0]["params"]["sessionId"] == "s1"
    assert chunk["sessionUpdate"] == "agent_message_chunk"
    assert chunk["content"]["text"] == fake.REPLY_TEXT
    assert msgs[-1]["result"]["stopReason"] == "end_turn"


def _naming_prompts() -> dict[str, str]:
    """Every session-naming prompt the host really sends, built by its own code."""
    from kiro_crew.dashboard import chat_title
    from kiro_crew.messaging import auto_title

    convo = [
        {"role": "user", "content": "hello from the gui test"},
        {"role": "assistant", "content": fake.REPLY_TEXT},
    ]
    dashboard = chat_title._build_title_prompt(convo)
    refresh = chat_title._build_refresh_prompt(convo, "hello from the gui test")
    assert dashboard is not None and refresh is not None
    return {
        "dashboard": dashboard,
        "dashboard-refresh": refresh,
        "channel": auto_title.build_title_prompt("hello from the gui test", fake.REPLY_TEXT),
    }


@pytest.mark.parametrize("kind", ["dashboard", "dashboard-refresh", "channel"])
def test_naming_prompt_gets_the_skip_verdict_not_the_chat_reply(monkeypatch, kind):
    buf = _capture(monkeypatch)
    fake._handle(
        {
            "jsonrpc": "2.0",
            "id": 40,
            "method": "session/prompt",
            "params": {
                "sessionId": "s1",
                "prompt": [{"type": "text", "text": _naming_prompts()[kind]}],
            },
        }
    )
    msgs = _messages(buf)
    assert [m.get("method", "result") for m in msgs] == ["session/update", "result"]
    assert msgs[0]["params"]["update"]["content"]["text"] == fake.NAMING_REPLY_TEXT
    assert msgs[-1]["result"]["stopReason"] == "end_turn"


def test_naming_opening_matches_the_one_the_prompts_are_built_from():
    from kiro_crew.label_guard import NAMING_PROMPT_OPENING

    assert fake.NAMING_PROMPT_OPENING == NAMING_PROMPT_OPENING


def test_naming_reply_leaves_the_first_message_as_the_session_title():
    """The fake's naming reply yields no model title, so the first message names it."""
    from kiro_crew.dashboard import chat_title
    from kiro_crew.messaging import auto_title

    assert chat_title._validate_title_reply(fake.NAMING_REPLY_TEXT) == ""
    assert auto_title.clean_title(fake.NAMING_REPLY_TEXT) == ""
    # The chat reply, by contrast, passes as a title: what the fake must not send.
    assert chat_title._validate_title_reply(fake.REPLY_TEXT) == fake.REPLY_TEXT
    convo = [
        {"role": "user", "content": "hello from the gui test"},
        {"role": "assistant", "content": fake.REPLY_TEXT},
    ]
    assert chat_title._fallback_title_from_messages(convo) == "hello from the gui test"


def test_a_chat_message_quoting_the_naming_opening_mid_text_gets_the_chat_reply(monkeypatch):
    buf = _capture(monkeypatch)
    text = f"please explain: {fake.NAMING_PROMPT_OPENING}"
    fake._handle(
        {
            "jsonrpc": "2.0",
            "id": 41,
            "method": "session/prompt",
            "params": {"sessionId": "s1", "prompt": [{"type": "text", "text": text}]},
        }
    )
    assert _messages(buf)[0]["params"]["update"]["content"]["text"] == fake.REPLY_TEXT


def test_tool_prompt_emits_tool_call_without_permission(monkeypatch):
    buf = _capture(monkeypatch)
    fake._handle(
        {
            "jsonrpc": "2.0",
            "id": 5,
            "method": "session/prompt",
            "params": {
                "sessionId": "s1",
                "prompt": [{"type": "text", "text": f"go {fake.TOOL_TRIGGER} now"}]
            },
        }
    )
    msgs = _messages(buf)
    updates = [
        m["params"]["update"]["sessionUpdate"]
        for m in msgs
        if m.get("method") == "session/update"
    ]
    assert updates == ["tool_call", "tool_call_update", "agent_message_chunk"]
    assert not any(m.get("method") == "session/request_permission" for m in msgs)


def test_tool_call_carries_the_purpose_arg_the_host_reads(monkeypatch):
    """The fake's ``rawInput`` must carry the reserved purpose argument, and the
    host's extractor must find it — that pair is what the dashboard's concise
    tool pill renders instead of the literal command line. The camelCase
    spelling is deliberate: kiro-cli emits it that way on a large share of calls,
    and reading only the snake_case key silently dropped the label."""
    from kiro_crew.acp._dispatch import extract_tool_purpose

    buf = _capture(monkeypatch)
    fake._handle(_prompt(fake.TOOL_TRIGGER))
    msgs = _messages(buf)
    call = next(
        m["params"]["update"]
        for m in msgs
        if m.get("method") == "session/update"
        and m["params"]["update"]["sessionUpdate"] == "tool_call"
    )
    assert call["rawInput"]["__toolUsePurpose"] == fake._TOOL_PURPOSE
    assert extract_tool_purpose(call["rawInput"]) == fake._TOOL_PURPOSE


def test_permission_prompt_raises_request_permission(monkeypatch):
    buf = _capture(monkeypatch)
    fake._handle(
        {
            "jsonrpc": "2.0",
            "id": 6,
            "method": "session/prompt",
            "params": {
                "sessionId": "s1",
                "prompt": [{"type": "text", "text": fake.PERMISSION_TRIGGER}],
            },
        }
    )
    msgs = _messages(buf)
    perms = [m for m in msgs if m.get("method") == "session/request_permission"]
    assert len(perms) == 1
    assert perms[0]["id"] == fake._PERMISSION_REQ_ID
    assert perms[0]["params"]["toolCall"]["toolCallId"] == fake._TOOL_CALL_ID
    assert {o["optionId"] for o in perms[0]["params"]["options"]} == {
        "allow_once",
        "reject_once",
    }


def test_prompt_text_handles_missing_and_nontext_blocks():
    assert fake._prompt_text({}) == ""
    assert fake._prompt_text({"prompt": "not-a-list"}) == ""
    assert (
        fake._prompt_text(
            {
                "prompt": [
                    {"type": "image"},
                    {"type": "text", "text": "a"},
                    {"type": "text", "text": "b"},
                ]
            }
        )
        == "ab"
    )


def test_read_message_skips_blank_and_invalid_json(monkeypatch):
    monkeypatch.setattr(
        fake.sys, "stdin", io.StringIO('\n  \nnot json\n{"id": 1, "method": "x"}\n')
    )
    assert fake._read_message() == {"id": 1, "method": "x"}
    assert fake._read_message() is None  # EOF


def test_main_answers_readiness_probes(monkeypatch):
    buf = _capture(monkeypatch)
    monkeypatch.setattr(fake.sys, "argv", ["fake_acp_backend", "--version"])
    fake.main()
    assert buf.getvalue().strip() == fake.FAKE_VERSION

    buf.seek(0)
    buf.truncate()
    monkeypatch.setattr(fake.sys, "argv", ["fake_acp_backend", "whoami"])
    fake.main()
    assert buf.getvalue().strip() == fake.FAKE_IDENTITY


def test_main_answers_list_models_with_a_catalog(monkeypatch):
    """``chat --list-models`` prints the fixed catalog in the shape ``api_models``
    accepts: a dict whose ``models`` is a list of rows carrying ``model_name``.
    A silent child here is a 503 behind the dashboard's model picker."""
    buf = _capture(monkeypatch)
    monkeypatch.setattr(
        fake.sys,
        "argv",
        ["fake_acp_backend", "chat", "--list-models", "--format", "json", "--no-interactive"],
    )
    fake.main()
    data = json.loads(buf.getvalue())
    assert isinstance(data["models"], list) and data["models"]
    assert all(row["model_name"] and row["model_id"] for row in data["models"])
    assert data == fake.FAKE_MODEL_CATALOG


def test_main_processes_messages_until_eof(monkeypatch):
    buf = _capture(monkeypatch)
    monkeypatch.setattr(fake.sys, "argv", ["fake_acp_backend", "acp"])
    monkeypatch.setattr(
        fake.sys,
        "stdin",
        io.StringIO(
            '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{}}\n'
            '{"jsonrpc":"2.0","id":2,"method":"session/new","params":{}}\n'
        ),
    )
    fake.main()
    assert [m["id"] for m in _messages(buf)] == [1, 2]


# Negative paths: cancel, errors, alternate stop reasons, gated permission.


@pytest.fixture(autouse=True)
def _drain_inbox():
    """The inbox is module state; keep it from leaking between tests."""
    while True:
        try:
            fake._INBOX.get_nowait()
        except queue.Empty:
            break
    yield
    while True:
        try:
            fake._INBOX.get_nowait()
        except queue.Empty:
            break


@pytest.fixture
def fast_slow_stream(monkeypatch):
    """Shrink the slow stream so the timing-based paths run instantly."""
    monkeypatch.setattr(fake, "SLOW_CHUNKS", 3)
    monkeypatch.setattr(fake, "SLOW_CHUNK_DELAY_SECS", 0)


def _prompt(text: str, req_id: int = 100, session_id: str = "s1") -> dict[str, Any]:
    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "method": "session/prompt",
        "params": {"sessionId": session_id, "prompt": [{"type": "text", "text": text}]},
    }


def test_error_trigger_replies_with_jsonrpc_error(monkeypatch):
    buf = _capture(monkeypatch)
    fake._handle(_prompt(fake.ERROR_TRIGGER))
    (msg,) = _messages(buf)
    assert msg["id"] == 100
    assert "result" not in msg
    assert msg["error"]["code"] == fake.ERROR_CODE
    assert msg["error"]["message"] == fake.ERROR_MESSAGE


@pytest.mark.parametrize(
    ("trigger", "expected"),
    [("MAX_TOKENS_TRIGGER", "max_tokens"), ("REFUSAL_TRIGGER", "refusal")],
)
def test_alternate_stop_reasons(monkeypatch, trigger, expected):
    buf = _capture(monkeypatch)
    fake._handle(_prompt(getattr(fake, trigger)))
    msgs = _messages(buf)
    # The canned reply still streams; only the terminal stopReason differs.
    assert msgs[0]["params"]["update"]["content"]["text"] == fake.REPLY_TEXT
    assert msgs[-1]["result"]["stopReason"] == expected


def test_slow_prompt_streams_many_chunks_then_end_turn(monkeypatch, fast_slow_stream):
    buf = _capture(monkeypatch)
    fake._handle(_prompt(fake.SLOW_TRIGGER))
    msgs = _messages(buf)
    chunks = [m for m in msgs if m.get("method") == "session/update"]
    assert len(chunks) == 3
    assert chunks[0]["params"]["update"]["content"]["text"].startswith(
        fake.SLOW_CHUNK_TEXT
    )
    assert msgs[-1]["result"]["stopReason"] == "end_turn"


def test_slow_prompt_honours_cancel_with_cancelled_stop_reason(
    monkeypatch, fast_slow_stream
):
    buf = _capture(monkeypatch)
    fake._INBOX.put(
        {"jsonrpc": "2.0", "method": "session/cancel", "params": {"sessionId": "s1"}}
    )
    fake._handle(_prompt(fake.SLOW_TRIGGER))
    msgs = _messages(buf)
    assert msgs[-1]["result"]["stopReason"] == "cancelled"


def test_cancel_for_a_different_session_is_not_honoured(monkeypatch, fast_slow_stream):
    buf = _capture(monkeypatch)
    fake._INBOX.put(
        {"jsonrpc": "2.0", "method": "session/cancel", "params": {"sessionId": "other"}}
    )
    fake._handle(_prompt(fake.SLOW_TRIGGER))
    assert _messages(buf)[-1]["result"]["stopReason"] == "end_turn"


def test_slow_noack_ignores_cancel(monkeypatch, fast_slow_stream):
    """The soft-stop-budget-expiry path: a queued cancel must NOT be acked."""
    buf = _capture(monkeypatch)
    fake._INBOX.put(
        {"jsonrpc": "2.0", "method": "session/cancel", "params": {"sessionId": "s1"}}
    )
    fake._handle(_prompt(fake.SLOW_NOACK_TRIGGER))
    assert _messages(buf)[-1]["result"]["stopReason"] == "end_turn"


def test_slow_lateack_winds_down_then_acks(monkeypatch):
    """LATEACK keeps streaming for SLOW_LATEACK_CHUNKS, then acks.

    Asserted in CHUNKS, not seconds: the point of the wind-down is that the
    host's `soft_pending` state lasts long enough to be observed, and chunk
    count is the deterministic proxy for that duration. Contrast the SLOW case
    below, which emits nothing before acking.
    """
    monkeypatch.setattr(fake, "SLOW_CHUNKS", 10)
    monkeypatch.setattr(fake, "SLOW_CHUNK_DELAY_SECS", 0)
    monkeypatch.setattr(fake, "SLOW_LATEACK_CHUNKS", 4)
    buf = _capture(monkeypatch)
    fake._INBOX.put(
        {"jsonrpc": "2.0", "method": "session/cancel", "params": {"sessionId": "s1"}}
    )
    fake._handle(_prompt(fake.SLOW_LATEACK_TRIGGER))
    msgs = _messages(buf)
    chunks = [m for m in msgs if m.get("method") == "session/update"]
    # Four wind-down chunks, then the cooperative ack -- NOT the full 10.
    assert len(chunks) == 4
    assert msgs[-1]["result"]["stopReason"] == "cancelled"


def test_slow_acks_immediately_unlike_lateack(monkeypatch):
    """Pins the contrast: plain SLOW emits zero chunks before acking.

    This is the ~250ms window that made chat.spec.ts's pulsing assertion flaky
    on a loaded runner. If this ever starts emitting chunks, SLOW has acquired
    a wind-down of its own and LATEACK is redundant.
    """
    monkeypatch.setattr(fake, "SLOW_CHUNKS", 10)
    monkeypatch.setattr(fake, "SLOW_CHUNK_DELAY_SECS", 0)
    buf = _capture(monkeypatch)
    fake._INBOX.put(
        {"jsonrpc": "2.0", "method": "session/cancel", "params": {"sessionId": "s1"}}
    )
    fake._handle(_prompt(fake.SLOW_TRIGGER))
    msgs = _messages(buf)
    assert [m for m in msgs if m.get("method") == "session/update"] == []
    assert msgs[-1]["result"]["stopReason"] == "cancelled"


def test_slow_lateack_without_a_cancel_ends_the_turn_normally(
    monkeypatch, fast_slow_stream
):
    """No cancel means no wind-down: the stream runs to completion."""
    buf = _capture(monkeypatch)
    fake._handle(_prompt(fake.SLOW_LATEACK_TRIGGER))
    msgs = _messages(buf)
    assert len([m for m in msgs if m.get("method") == "session/update"]) == 3
    assert msgs[-1]["result"]["stopReason"] == "end_turn"


def test_slow_lateack_acks_even_if_the_stream_ends_first(monkeypatch):
    """The ack must survive the wind-down outliving the stream.

    `_cancel_requested` CONSUMES the message from `_INBOX`, so the observation
    has to be latched. If the wind-down runs past the last chunk and the final
    return re-polls instead of reading the latch, the poll comes back False and
    the turn reports `end_turn` -- the host then waits out the whole soft-stop
    budget and hard-kills a session the agent actually cancelled.
    """
    monkeypatch.setattr(fake, "SLOW_CHUNKS", 3)
    monkeypatch.setattr(fake, "SLOW_CHUNK_DELAY_SECS", 0)
    monkeypatch.setattr(fake, "SLOW_LATEACK_CHUNKS", 5)
    buf = _capture(monkeypatch)
    fake._INBOX.put(
        {"jsonrpc": "2.0", "method": "session/cancel", "params": {"sessionId": "s1"}}
    )
    fake._handle(_prompt(fake.SLOW_LATEACK_TRIGGER))
    # Inbox drained by the single consuming poll, yet the ack still lands.
    assert fake._INBOX.empty()
    assert _messages(buf)[-1]["result"]["stopReason"] == "cancelled"


# [[SLOW_HOLD:<token>]]: a slow stream held after one chunk until released.


@pytest.fixture
def hold_dir(tmp_path, monkeypatch, fast_slow_stream):
    """A release directory the fake reads, and a hold that polls without waiting.

    The wait ceiling is cut to 5 s so a hold the code under test never releases
    fails the turn by name instead of running out the 60 s production bound.
    """
    monkeypatch.setenv(fake.SLOW_HOLD_DIR_ENV, str(tmp_path))
    monkeypatch.setattr(fake, "SLOW_HOLD_CHUNK_DELAY_SECS", 0)
    monkeypatch.setattr(fake, "SLOW_HOLD_WAIT_SECS", 5.0)
    monkeypatch.setattr(fake, "_POLL_INTERVAL_SECS", 0.001)
    return tmp_path


def _chunk_count(buf: io.StringIO) -> int:
    return sum(1 for m in _messages(buf) if m.get("method") == "session/update")


def test_slow_hold_waits_after_one_chunk_until_released(monkeypatch, fast_slow_stream):
    """The hold is asked only once ``SLOW_HOLD_AFTER_CHUNKS`` chunks are out,
    nothing streams while it answers False, and the stream resumes on True."""
    monkeypatch.setattr(fake, "_POLL_INTERVAL_SECS", 0)
    buf = _capture(monkeypatch)
    seen: list[int] = []

    def hold() -> bool:
        seen.append(_chunk_count(buf))
        return len(seen) == 3  # released on the third poll

    assert fake._stream_slowly("s1", cancel_aware=True, hold=hold, delay=0) is False
    assert seen == [fake.SLOW_HOLD_AFTER_CHUNKS] * 3
    assert _chunk_count(buf) == fake.SLOW_CHUNKS


def test_a_cancel_during_the_hold_ends_the_stream_as_cancelled(monkeypatch, fast_slow_stream):
    monkeypatch.setattr(fake, "_POLL_INTERVAL_SECS", 0)
    buf = _capture(monkeypatch)

    def hold() -> bool:
        # The cancel arrives while the stream is held; the hold never releases.
        fake._INBOX.put(
            {"jsonrpc": "2.0", "method": "session/cancel", "params": {"sessionId": "s1"}}
        )
        return False

    assert fake._stream_slowly("s1", cancel_aware=True, hold=hold, delay=0) is True
    assert _chunk_count(buf) == fake.SLOW_HOLD_AFTER_CHUNKS


def test_slow_hold_marker_waits_on_the_last_tokens_release_file(monkeypatch, hold_dir):
    """Each marker line names a token; the last one holds, on the file of that
    name in the hold directory. Released in advance, the turn streams it all."""
    (hold_dir / "second").touch()
    buf = _capture(monkeypatch)
    text = f"{fake.slow_hold_trigger('first')}\n{fake.slow_hold_trigger('second')}"
    fake._handle(_prompt(text))
    assert _chunk_count(buf) == fake.SLOW_CHUNKS
    assert _messages(buf)[-1]["result"]["stopReason"] == "end_turn"


def test_a_hold_nobody_releases_fails_the_turn_by_name(monkeypatch, hold_dir):
    monkeypatch.setattr(fake, "SLOW_HOLD_WAIT_SECS", 0)
    buf = _capture(monkeypatch)
    fake._handle(_prompt(fake.slow_hold_trigger("never")))
    msgs = _messages(buf)
    assert _chunk_count(buf) == fake.SLOW_HOLD_AFTER_CHUNKS
    assert msgs[-1]["id"] == 100
    assert "result" not in msgs[-1]
    assert msgs[-1]["error"]["message"] == (
        "fake ACP backend: slow hold 'never' was not released within 0s"
    )


def test_a_hold_without_its_directory_is_refused(monkeypatch, fast_slow_stream):
    monkeypatch.delenv(fake.SLOW_HOLD_DIR_ENV, raising=False)
    buf = _capture(monkeypatch)
    fake._handle(_prompt(fake.slow_hold_trigger("tok")))
    (msg,) = _messages(buf)
    assert msg["error"]["message"] == (
        f"fake ACP backend: a slow hold needs {fake.SLOW_HOLD_DIR_ENV}"
    )


def test_a_quoted_hold_marker_holds_nothing(monkeypatch):
    """Line-anchored: a transcript quoting the prompt is not a hold."""
    monkeypatch.delenv(fake.SLOW_HOLD_DIR_ENV, raising=False)
    buf = _capture(monkeypatch)
    fake._handle(_prompt(f"User: {fake.slow_hold_trigger('tok')}"))
    msgs = _messages(buf)
    assert "error" not in msgs[-1]
    assert msgs[-1]["result"]["stopReason"] == "end_turn"


def test_slow_hold_trigger_and_path_spell_the_marker_and_release_file():
    assert fake.slow_hold_trigger("A-z_09") == "[[SLOW_HOLD:A-z_09]]"
    assert fake.slow_hold_path("holds", "tok") == os.path.join("holds", "tok")


@pytest.mark.parametrize("token", ["", "has space", "x" * 65, "a]]b", "../up"])
def test_slow_hold_trigger_refuses_a_token_the_marker_cannot_carry(token):
    with pytest.raises(ValueError, match="slow-hold token"):
        fake.slow_hold_trigger(token)


def _permission_answer(option_id: str) -> dict[str, Any]:
    return {
        "jsonrpc": "2.0",
        "id": fake._PERMISSION_REQ_ID,
        "result": {"outcome": {"outcome": "selected", "optionId": option_id}},
    }


@pytest.mark.parametrize(
    ("option_id", "expected_status"),
    [("allow_once", "completed"), ("reject_once", "failed")],
)
def test_gated_permission_reflects_the_hosts_answer(
    monkeypatch, option_id, expected_status
):
    buf = _capture(monkeypatch)
    fake._INBOX.put(_permission_answer(option_id))
    fake._handle(_prompt(fake.GATED_PERMISSION_TRIGGER))
    msgs = _messages(buf)
    assert any(m.get("method") == "session/request_permission" for m in msgs)
    updates = [m for m in msgs if m.get("method") == "session/update"]
    tool_update = next(
        u
        for u in updates
        if u["params"]["update"]["sessionUpdate"] == "tool_call_update"
    )
    assert tool_update["params"]["update"]["status"] == expected_status


def test_gated_permission_cancelled_outcome_fails_the_tool_call(monkeypatch):
    buf = _capture(monkeypatch)
    fake._INBOX.put(
        {
            "jsonrpc": "2.0",
            "id": fake._PERMISSION_REQ_ID,
            "result": {"outcome": {"outcome": "cancelled"}},
        }
    )
    fake._handle(_prompt(fake.GATED_PERMISSION_TRIGGER))
    tool_update = next(
        m
        for m in _messages(buf)
        if m.get("method") == "session/update"
        and m["params"]["update"]["sessionUpdate"] == "tool_call_update"
    )
    assert tool_update["params"]["update"]["status"] == "failed"


def test_gated_permission_times_out_without_blocking(monkeypatch):
    """No answer must never hang the turn -- it completes instead."""
    monkeypatch.setattr(fake, "PERMISSION_WAIT_SECS", 0.05)
    buf = _capture(monkeypatch)
    fake._handle(_prompt(fake.GATED_PERMISSION_TRIGGER))
    msgs = _messages(buf)
    tool_update = next(
        m
        for m in msgs
        if m.get("method") == "session/update"
        and m["params"]["update"]["sessionUpdate"] == "tool_call_update"
    )
    assert tool_update["params"]["update"]["status"] == "completed"
    assert msgs[-1]["result"]["stopReason"] == "end_turn"


def test_ungated_permission_does_not_wait(monkeypatch):
    """The pre-existing fire-and-forget path must stay non-blocking."""
    monkeypatch.setattr(fake, "PERMISSION_WAIT_SECS", 30.0)
    buf = _capture(monkeypatch)

    # Refuse every way the fake can wait for an answer: the bounded inbox poll
    # and the sleep it polls with (a namespace proxy, so no other thread loses
    # ``time.sleep``). Reaching either is the regression, named.
    def _no_wait(*_args: Any, **_kwargs: Any) -> None:
        raise AssertionError("the ungated permission path waited for an answer")

    monkeypatch.setattr(fake, "_await_inbox", _no_wait)
    monkeypatch.setattr(
        fake,
        "time",
        type("_NoSleepTime", (), {"monotonic": staticmethod(time.monotonic), "sleep": _no_wait}),
    )
    fake._handle(_prompt(fake.PERMISSION_TRIGGER))
    msgs = _messages(buf)
    assert any(m.get("method") == "session/request_permission" for m in msgs)
    tool_update = next(
        m
        for m in msgs
        if m.get("method") == "session/update"
        and m["params"]["update"]["sessionUpdate"] == "tool_call_update"
    )
    assert tool_update["params"]["update"]["status"] == "completed"
    assert msgs[-1]["result"]["stopReason"] == "end_turn"


def test_poll_inbox_puts_back_non_matching_messages():
    keep = {"jsonrpc": "2.0", "method": "session/other", "params": {}}
    fake._INBOX.put(keep)
    assert fake._poll_inbox(lambda m: m.get("method") == "session/cancel") is None
    assert fake._INBOX.get_nowait() == keep


def test_pump_stdin_forwards_messages_then_the_eof_sentinel(monkeypatch):
    monkeypatch.setattr(
        fake.sys,
        "stdin",
        io.StringIO('{"jsonrpc":"2.0","id":1,"method":"initialize"}\n'),
    )
    fake._pump_stdin()
    assert fake._INBOX.get_nowait()["id"] == 1
    assert fake._INBOX.get_nowait() is None


# KAS relay spawn: managed MCP readiness on the wire.

_KAS_NEW_PARAMS = {
    "cwd": "/w",
    "mcpServers": [{"name": "kirocrew-dashboard", "command": "x", "args": []}],
    "_meta": {
        "kiro": {
            "customAgents": [
                {
                    "id": "kirocrew",
                    "mcpServers": {"kirocrew-core": {}, "kirocrew-cron": {}},
                    "tools": ["@kirocrew-core", "@kirocrew-cron", "@kirocrew-dashboard"],
                },
                {"id": "other", "mcpServers": {"kirocrew-computer": {}}},
            ]
        }
    },
}


def _kas_session(monkeypatch, buf: io.StringIO) -> str:
    monkeypatch.setattr(fake, "_KAS_RELAY", True)
    monkeypatch.setattr(fake, "_SESSION_AGENTS", {})
    fake._handle({"jsonrpc": "2.0", "id": 2, "method": "session/new", "params": _KAS_NEW_PARAMS})
    return fake._SESSION_ID


def test_relay_flag_is_the_one_build_kas_argv_renders():
    from kiro_crew.acp.kas_transport import KAS_RELAY_ENGINE_FLAG, build_kas_argv

    assert fake.KAS_RELAY_FLAG == KAS_RELAY_ENGINE_FLAG
    assert fake.KAS_RELAY_FLAG in build_kas_argv("/bin/kiro-cli")


def test_kas_relay_reports_every_declared_server_connected_on_session_new(monkeypatch):
    buf = _capture(monkeypatch)
    sid = _kas_session(monkeypatch, buf)
    msgs = _messages(buf)
    assert msgs[0]["result"] == {"sessionId": sid}
    status, tags = msgs[1], msgs[2]
    assert status["method"] == "_kiro/mcp/status"
    assert status["params"]["sessionId"] == sid
    # Session-level array first, then each declared agent's block, deduplicated.
    assert [s["name"] for s in status["params"]["servers"]] == [
        "kirocrew-dashboard",
        "kirocrew-core",
        "kirocrew-cron",
        "kirocrew-computer",
    ]
    for server in status["params"]["servers"]:
        assert server["status"] == "connected"
        assert server["_meta"]["kiro"]["resource"]["source"]["origin"] == "client"
        assert server["tools"][0]["name"] == fake.MCP_CATALOG_TOOL
    assert tags["method"] == "_kiro/tools/didChange"
    assert {t["tag"] for t in tags["params"]["tags"]} >= {
        "@kirocrew-core/ping",
        "@kirocrew-dashboard/ping",
    }


def test_kas_relay_set_mode_answers_then_reports_the_active_agent_roster(monkeypatch):
    buf = _capture(monkeypatch)
    sid = _kas_session(monkeypatch, buf)
    buf.seek(0)
    buf.truncate()
    fake._handle(
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "session/set_mode",
            "params": {"sessionId": sid, "modeId": "kirocrew"},
        }
    )
    msgs = _messages(buf)
    assert msgs[0] == {"jsonrpc": "2.0", "id": 3, "result": {}}
    assert msgs[1]["method"] == "_kiro/mcp/status"
    # The switched-to agent's servers, not the other declared agent's.
    assert [s["name"] for s in msgs[1]["params"]["servers"]] == [
        "kirocrew-dashboard",
        "kirocrew-core",
        "kirocrew-cron",
    ]


def test_kas_relay_set_mode_sends_an_auto_select_that_judges_no_pin(monkeypatch):
    """The host holds a new KAS session's first prompt until its ``model`` select
    lands. The relay sends one with ``auto`` alone: the host takes it as the
    session's served list, which ends that wait, and judges no pin against it."""
    from types import SimpleNamespace

    from kiro_crew.acp.session_handle_model_selection import (
        kas_model_select_known,
        model_select_envelope,
        select_lists_only_its_current_model,
    )

    buf = _capture(monkeypatch)
    sid = _kas_session(monkeypatch, buf)
    buf.seek(0)
    buf.truncate()
    fake._handle(
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "session/set_mode",
            "params": {"sessionId": sid, "modeId": "kirocrew"},
        }
    )
    updates = [m for m in _messages(buf) if m.get("method") == "session/update"]
    assert len(updates) == 1, _messages(buf)
    update = updates[0]
    assert update["params"]["sessionId"] == sid
    assert update["params"]["update"]["sessionUpdate"] == "config_option_update"
    select = model_select_envelope(update["params"]["update"])
    assert select is not None
    assert select["currentModelId"] == "auto"
    served = [m["modelId"] for m in select["availableModels"]]
    assert served == ["auto"]
    assert not select_lists_only_its_current_model(select)
    assert not kas_model_select_known(SimpleNamespace(_kas_served_ids=served))


def test_kas_relay_report_satisfies_the_host_readiness_barrier(monkeypatch):
    """The frames the fake emits are the ones KasMcpReadiness stops waiting on."""
    from kiro_crew.acp.mcp_session_report import KasMcpReadiness, required_managed_servers
    from kiro_crew.acp.types import JsonRpcMessage

    buf = _capture(monkeypatch)
    sid = _kas_session(monkeypatch, buf)
    buf.seek(0)
    buf.truncate()
    fake._handle(
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "session/set_mode",
            "params": {"sessionId": sid, "modeId": "kirocrew"},
        }
    )
    required = required_managed_servers(_KAS_NEW_PARAMS, "kirocrew")
    assert set(required) == {"kirocrew-core", "kirocrew-cron", "kirocrew-dashboard"}
    ready = KasMcpReadiness(
        sid,
        required,
        tool_policy=_KAS_NEW_PARAMS["_meta"]["kiro"]["customAgents"][0],
        injected=frozenset({"kirocrew-dashboard"}),
    )
    assert ready.pending
    for m in _messages(buf):
        if "method" in m:
            ready.record(JsonRpcMessage(method=m["method"], params=m["params"]))
    assert ready.pending == ""
    assert ready.failure == ""


def test_kiro_spawn_reports_no_mcp_readiness(monkeypatch):
    """Without the relay flag the wire is kiro-cli v2's: set_mode answers {} and nothing else."""
    buf = _capture(monkeypatch)
    monkeypatch.setattr(fake, "_KAS_RELAY", False)
    monkeypatch.setattr(fake, "_SESSION_AGENTS", {})
    fake._handle({"jsonrpc": "2.0", "id": 2, "method": "session/new", "params": _KAS_NEW_PARAMS})
    fake._handle(
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "session/set_mode",
            "params": {"sessionId": fake._SESSION_ID, "modeId": "kirocrew"},
        }
    )
    assert [m.get("method") for m in _messages(buf)] == [None, None]


def test_main_arms_the_relay_from_argv(monkeypatch):
    buf = _capture(monkeypatch)
    monkeypatch.setattr(fake, "_SESSION_AGENTS", {})
    monkeypatch.setattr(fake, "_KAS_RELAY", False)
    monkeypatch.setattr(
        fake.sys,
        "argv",
        ["fake_acp_backend", "acp", fake.KAS_RELAY_FLAG, "v3", "--auth-method", "cli"],
    )
    monkeypatch.setattr(
        fake.sys,
        "stdin",
        io.StringIO(
            '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{}}\n'
            '{"jsonrpc":"2.0","id":2,"method":"session/new",'
            '"params":{"mcpServers":[{"name":"kirocrew-core"}]}}\n'
        ),
    )
    fake.main()
    assert [m.get("method") for m in _messages(buf)] == [
        None,
        None,
        "_kiro/mcp/status",
        "_kiro/tools/didChange",
    ]
    assert fake._KAS_RELAY is True


def test_opt_in_host_token_check_gates_a_relay_prompt_on_the_hosts_answer(monkeypatch):
    """With the variable set the relay asks for the host's credential before a
    prompt and serves it only on the expected token; unset, nothing is asked."""
    buf = _capture(monkeypatch)
    monkeypatch.setattr(fake, "_KAS_RELAY", True)

    def _answer(result: Any) -> None:
        fake._INBOX.put({"jsonrpc": "2.0", "id": fake._HOST_TOKEN_REQ_ID, "result": result})

    def _turn(req_id: int) -> list[dict[str, Any]]:
        buf.seek(0)
        buf.truncate()
        fake._handle(_prompt("hello", req_id=req_id))
        return _messages(buf)

    monkeypatch.delenv(fake.HOST_TOKEN_ENV, raising=False)
    assert [m.get("method") for m in _turn(1)] == ["session/update", None]

    monkeypatch.setenv(fake.HOST_TOKEN_ENV, "seeded-token")
    _answer({"accessToken": "another-token"})
    ask, refused = _turn(2)
    assert ask == {
        "jsonrpc": "2.0",
        "id": fake._HOST_TOKEN_REQ_ID,
        "method": fake.HOST_TOKEN_METHOD,
        "params": {},
    }
    assert refused["id"] == 2
    assert "another token" in refused["error"]["message"]
    assert "another-token" not in refused["error"]["message"]

    fake._INBOX.put({"jsonrpc": "2.0", "id": fake._HOST_TOKEN_REQ_ID, "error": {"code": -1}})
    assert "refused" in _turn(3)[-1]["error"]["message"]

    _answer({"accessToken": "seeded-token", "expiresAt": "2099-01-01T00:00:00+00:00"})
    ask, chunk, done = _turn(4)
    assert ask["method"] == fake.HOST_TOKEN_METHOD
    assert chunk["params"]["update"]["content"]["text"] == fake.REPLY_TEXT
    assert done == {"jsonrpc": "2.0", "id": 4, "result": {"stopReason": "end_turn"}}

    # A plain kiro-cli spawn never asks, whatever the variable says.
    monkeypatch.setattr(fake, "_KAS_RELAY", False)
    assert [m.get("method") for m in _turn(5)] == ["session/update", None]
    assert fake._INBOX.empty()
