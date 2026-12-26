"""A native sub-agent's card text is redacted as one stream, whatever the chunking.

Each site that carries a native child's text onto its card (kiro-cli's child on the
per-chat client and on the shared runtime's handle, a KAS subtask, a child routed to
the handle under its own session id) feeds that child's own ``StreamRedactor``: a
credential cut across two chunks must reach the card hidden, as whole-text
redaction hides it, and the text the redactor holds back must reach the card before
the frame that closes it.
"""

from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

import kiro_crew.dashboard.chat_runner as chat_runner
from kiro_crew import redaction_seams
from kiro_crew.acp.client import AcpClient
from kiro_crew.acp.session_handle import AcpSessionHandle
from kiro_crew.acp.types import (
    EVENT_COMPLETE,
    EVENT_SUBAGENT_ACTIVITY,
    EVENT_SUBAGENT_LIST,
    METHOD_KIRO_SESSION_UPDATE,
    METHOD_SESSION_UPDATE,
    METHOD_SUBAGENT_LIST_UPDATE,
    AcpEvent,
    JsonRpcMessage,
)
from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS
from kiro_crew.dashboard.chat_turn import native_cards
from kiro_crew.security import redact
from kiro_crew.testing.synthetic_credentials import ALNUM, synth
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

CHILD = "child-20817"
PARENT = "parent-sid"
_WINDOW = 12
_HEX = "0123456789abcdef"


def _presigned_link() -> tuple[str, list[str]]:
    token = synth(600, ALNUM, 7)
    signature = synth(64, _HEX, 8)
    query = (
        "X-Amz-Algorithm=AWS4-HMAC-SHA256&X-Amz-Date=20261201T000000Z&X-Amz-Expires=3600"
        f"&X-Amz-Security-Token={token}&X-Amz-SignedHeaders=host&X-Amz-Signature={signature}"
    )
    return f"https://my-bucket.s3.us-east-1.amazonaws.com/report.csv?{query}", [token, signature]


LINK, VALUES = _presigned_link()
TEXT = f"Here is your link:\n\n{LINK}\n\nIt expires in one hour.\n"
#: Ends on the open link, so the redactor still holds a run when the card closes.
TRAILING = f"Here is your link: {LINK}"
_TOKEN_AT = TEXT.index("X-Amz-Security-Token=") + len("X-Amz-Security-Token=")
CUTS = sorted(
    {_TOKEN_AT + 1, _TOKEN_AT + 300, TEXT.index("&X-Amz-Signature"), *range(5, len(TEXT), 97)}
)


def _shows_value(text: str) -> bool:
    return any(v[i : i + _WINDOW] in text for v in VALUES for i in range(len(v) - _WINDOW + 1))


def _chunk(text: str, meta: dict | None = None) -> dict:
    update: dict = {
        "sessionUpdate": "agent_message_chunk",
        "content": {"type": "text", "text": text},
    }
    if meta:
        update["_meta"] = meta
    return update


def _child_texts(events: list[AcpEvent]) -> list[str]:
    return [
        e.text
        for e in events
        if e.kind == EVENT_SUBAGENT_ACTIVITY and e.sub_session_id == CHILD and e.text
    ]


def _text_before_close(events: list[AcpEvent], closes) -> str:
    """The child's card text sent before the first event *closes* accepts."""
    out = []
    for event in events:
        if closes(event):
            return "".join(out)
        out.extend(_child_texts([event]))
    raise AssertionError("no closing event")


def _closing_roster(event: AcpEvent) -> bool:
    return event.kind == EVENT_SUBAGENT_LIST and any(
        isinstance(r, dict)
        and isinstance(r.get("status"), dict)
        and r["status"].get("type") == "completed"
        for r in event.subagents or []
    )


def _roster(status: object) -> list[object]:
    return [{"sessionId": CHILD, "sessionName": "helper", "initialQuery": "t", "status": status}]


# ── the per-chat client (kiro-cli) ──


def _client(frames: list[tuple[str, JsonRpcMessage]]) -> AcpClient:
    client = AcpClient()
    client._session_id = PARENT
    client.ensure_ready = AsyncMock()  # type: ignore[method-assign]
    client._send_request = AsyncMock(return_value=5)  # type: ignore[method-assign]
    client._read_new_tool_results_sync = lambda: []  # type: ignore[method-assign]

    async def _loop(req_id, timeout):
        for frame in frames:
            yield frame

    client._prompt_loop = _loop  # type: ignore[assignment]
    return client


def _client_text(text: str) -> tuple[str, JsonRpcMessage]:
    return (
        "subagent_activity",
        JsonRpcMessage(params={"sessionId": CHILD, "update": _chunk(text)}),
    )


def _client_roster(status: object) -> tuple[str, JsonRpcMessage]:
    return ("subagent_list", JsonRpcMessage(params={"subagents": _roster(status)}))


_END_TURN = ("complete", JsonRpcMessage(id=5, result={"stopReason": "end_turn"}))


async def _drain(agen) -> list[AcpEvent]:
    return [event async for event in agen]


# ── the shared runtime's handle ──


def _handle(backend: str = "") -> tuple[AcpSessionHandle, asyncio.Queue]:
    queue: asyncio.Queue = asyncio.Queue()
    runtime = MagicMock()
    runtime.pid = None
    runtime.is_alive = MagicMock(return_value=True)
    runtime.send_notification = AsyncMock()
    runtime.send_request = AsyncMock(return_value=1)
    runtime.send_response = AsyncMock()
    runtime.acp_backend = backend
    runtime._last_activity = time.monotonic()
    handle = AcpSessionHandle(PARENT, queue, runtime)
    handle._turn_done.clear()
    return handle, queue


async def _handle_events(handle, queue, msgs: list[JsonRpcMessage]) -> list[AcpEvent]:
    for msg in msgs:
        queue.put_nowait(msg)
    queue.put_nowait(JsonRpcMessage(id=1, result={"stopReason": "end_turn"}))
    return await _drain(handle._dispatch_events(1, FALLBACK_TIMEOUT_SECS))


def _kiro_ext_text(text: str) -> JsonRpcMessage:
    return JsonRpcMessage(
        method=METHOD_KIRO_SESSION_UPDATE, params={"sessionId": CHILD, "update": _chunk(text)}
    )


def _handle_roster(status: object) -> JsonRpcMessage:
    return JsonRpcMessage(method=METHOD_SUBAGENT_LIST_UPDATE, params={"subagents": _roster(status)})


def _kas_lifecycle(status: str, kind: str = "tool_call_update") -> JsonRpcMessage:
    update = {
        "sessionUpdate": kind,
        "toolCallId": "tc-dispatch",
        "title": "Sub-agent: helper",
        "status": status,
        "_meta": {"kiro": {"kind": "agent-subtask", "agentSubtaskId": CHILD}},
    }
    return JsonRpcMessage(
        method=METHOD_SESSION_UPDATE, params={"sessionId": PARENT, "update": update}
    )


def _kas_text(text: str) -> JsonRpcMessage:
    update = _chunk(text, {"kiro": {"agentSubtaskId": CHILD}})
    return JsonRpcMessage(
        method=METHOD_SESSION_UPDATE, params={"sessionId": PARENT, "update": update}
    )


def _plain_text(text: str) -> JsonRpcMessage:
    return JsonRpcMessage(
        method=METHOD_SESSION_UPDATE, params={"sessionId": CHILD, "update": _chunk(text)}
    )


async def _site_texts(site: str, chunks: list[str]) -> list[str]:
    """What *site* hands the dashboard turn for one child streaming *chunks*, turn end included."""
    if site == "kiro_client":
        client = _client([*map(_client_text, chunks), _END_TURN])
        return _child_texts(
            await _drain(client._dispatch_events(req_id=5, timeout=FALLBACK_TIMEOUT_SECS))
        )
    if site == "kiro_handle_extension":
        handle, queue = _handle()
        return _child_texts(await _handle_events(handle, queue, [*map(_kiro_ext_text, chunks)]))
    if site == "kas_subtask":
        handle, queue = _handle(ACP_BACKEND_KAS)
        msgs = [_kas_lifecycle("in_progress", "tool_call"), *map(_kas_text, chunks)]
        return _child_texts(await _handle_events(handle, queue, msgs))
    handle, queue = _handle()
    return _child_texts(await _handle_events(handle, queue, [*map(_plain_text, chunks)]))


async def _card(texts: list[str]) -> tuple[list[str], str]:
    """The live card frames and the card's done result for *texts* fed to the card sink."""
    frames: list = []
    turn = SimpleNamespace(
        state=SimpleNamespace(broadcast_ws=lambda kind, payload: frames.append((kind, payload))),
        slot=SimpleNamespace(key="slot-20817"),
        _native_tracker={CHILD: {"agent": "helper", "task": "t", "done": False}},
        _native_tc_card={},
        _native_child_tc=set(),
        _native_card_output={},
        _native_card_output_len={},
        _turn_native_activity=False,
    )
    for text in texts:
        await chat_runner._on_subagent_activity(
            turn, AcpEvent(kind=EVENT_SUBAGENT_ACTIVITY, sub_session_id=CHILD, text=text)
        )
    live = [payload.get("text", "") for kind, payload in frames if kind == "subagent_chunk"]
    return live, native_cards._native_card_feed(turn._native_card_output, f"native:{CHILD}")


SITES = ["kiro_client", "kiro_handle_extension", "kas_subtask", "routed_child"]


@pytest.mark.asyncio
@pytest.mark.parametrize("site", SITES)
async def test_a_link_cut_across_chunks_reaches_the_card_as_whole_redaction_shows_it(site):
    assert not redaction_seams.published_off()
    whole = redact(TEXT)
    assert not _shows_value(whole)
    for cut in CUTS:
        texts = await _site_texts(site, [TEXT[:cut], TEXT[cut:]])
        live, done = await _card(texts)
        assert "".join(texts) == whole, cut
        assert not _shows_value("".join(live)), cut
        assert done == whole, cut


def _client_prompt_turn(frames):
    client = _client(frames)
    return client, client._dispatch_prompt_events(5, FALLBACK_TIMEOUT_SECS)


def _client_command_turn(frames):
    client = _client(frames)
    return client, client.stream_command("/compact")


async def _flush_case(case: str) -> tuple[list[AcpEvent], object, object]:
    """(events, the predicate of the event that closes the card, the object to check after)."""
    cut = TRAILING.index("X-Amz-Security-Token=") + 40
    head, tail = TRAILING[:cut], TRAILING[cut:]
    if case in ("client_roster", "client_prompt_end_turn", "client_command_end_turn"):
        frames = [_client_text(head), _client_roster({"type": "running"}), _client_text(tail)]
        if case == "client_roster":
            frames += [_client_roster({"type": "completed"}), _END_TURN]
            client = _client(frames)
            events = await _drain(client._dispatch_events(req_id=5, timeout=FALLBACK_TIMEOUT_SECS))
            return events, _closing_roster, client
        start = _client_prompt_turn if case == "client_prompt_end_turn" else _client_command_turn
        client, agen = start([*frames, _END_TURN])
        events = await _drain(agen)
        return events, lambda e: e.kind == EVENT_COMPLETE, client
    if case == "handle_roster":
        handle, queue = _handle()
        msgs = [
            _kiro_ext_text(head),
            _handle_roster({"type": "running"}),
            _kiro_ext_text(tail),
            _handle_roster({"type": "completed"}),
        ]
        return await _handle_events(handle, queue, msgs), _closing_roster, handle
    handle, queue = _handle(ACP_BACKEND_KAS)
    msgs = [
        _kas_lifecycle("in_progress", "tool_call"),
        _kas_text(head),
        _kas_lifecycle("in_progress"),
        _kas_text(tail),
        _kas_lifecycle("completed"),
    ]
    return await _handle_events(handle, queue, msgs), _closing_roster, handle


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "case",
    [
        "client_roster",
        "client_prompt_end_turn",
        "client_command_end_turn",
        "handle_roster",
        "kas_settle",
    ],
)
async def test_a_running_frame_holds_and_a_closing_frame_puts_the_held_run_on_the_card(case):
    events, closes, owner = await _flush_case(case)
    before = _text_before_close(events, closes)
    # The running frame between the halves flushed nothing, so the cut was read
    # whole, and the run the redactor held reached the card before it closed.
    assert before == redact(TRAILING)
    assert not _shows_value(before)
    if case.startswith("client"):
        # A kiro-cli child's redactor goes with its card: nothing left for the next turn.
        assert CHILD not in owner._native_child_redactors


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["completed", None, ["completed"]])
@pytest.mark.parametrize("owner", ["client", "handle"])
async def test_a_roster_row_of_any_shape_never_raises(owner, status):
    rows: list[object] = [
        {"sessionId": CHILD} if status is None else {"sessionId": CHILD, "status": status}
    ]
    rows += ["not a row", {"status": {"type": "completed"}}, {"sessionId": 7, "status": {}}]
    if owner == "client":
        client = _client(
            [
                _client_text(TEXT[:200]),
                ("subagent_list", JsonRpcMessage(params={"subagents": rows})),
                _END_TURN,
            ]
        )
        events = await _drain(client._dispatch_prompt_events(5, FALLBACK_TIMEOUT_SECS))
    else:
        handle, queue = _handle()
        msg = JsonRpcMessage(method=METHOD_SUBAGENT_LIST_UPDATE, params={"subagents": rows})
        events = await _handle_events(handle, queue, [_kiro_ext_text(TEXT[:200]), msg])
        # The handle's turn funnel flushes at the terminal (``session_handle_turn``).
        events += handle.flush_native_child_text(keep_working_claude=True)
    assert [e.subagents for e in events if e.kind == EVENT_SUBAGENT_LIST] == [rows]
    assert "".join(_child_texts(events)) == redact(TEXT[:200])
