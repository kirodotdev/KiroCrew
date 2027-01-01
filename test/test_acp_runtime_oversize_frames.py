"""Oversize stdout frames on the ``AcpRuntime`` reader.

A frame over the stdout buffer costs that one frame, never the shared runtime: the
reply it carried fails its own request with the size and the limit, and the reader
recovers at the next frame.
"""

import asyncio

import pytest
from acp_runtime_helpers import _fast_no_report_ceiling  # noqa: F401
from acp_runtime_helpers import _pinned_kiro_cli_version  # noqa: F401
from acp_runtime_helpers import _stub_sel_for_permission_tests  # noqa: F401
from acp_runtime_helpers import _feed, _make_runtime, _next, _register, _start_reader, _stop_reader

from kiro_crew.acp import runtime as runtime_mod
from kiro_crew.acp.client import _OVERSIZE_DRAIN_MAX_BYTES
from kiro_crew.acp.transport_framing import _OVERSIZE_TAIL_BYTES
from kiro_crew.acp.types import METHOD_SESSION_LOAD, METHOD_SESSION_NEW
from kiro_crew.testing.synthetic_credentials import github_classic
from kiro_crew.testing.wait import await_until


@pytest.mark.asyncio
async def test_oversize_stdout_frame_is_dropped_not_fatal():
    """A JSON-RPC line over the stdout buffer costs one frame, not the runtime.

    A dead runtime would fail every multiplexed session. Driven through a real
    StreamReader to pin asyncio's actual behaviour.
    """
    rt, _, proc = _make_runtime()
    reader = asyncio.StreamReader(limit=256)
    proc.stdout = reader
    q = _register(rt, "sA")
    task = await _start_reader(rt)
    try:
        reader.feed_data(b"X" * 1024 + b"\n")  # oversize, newline present
        _feed(reader, {"method": "session/update", "params": {"sessionId": "sA"}})
        msg = await _next(q["sA"])
        assert msg.params["sessionId"] == "sA"
        assert not rt._dead
    finally:
        await _stop_reader(task)


@pytest.mark.asyncio
async def test_an_oversize_reply_fails_its_awaited_request_with_the_size_and_limit():
    """A session/new reply over the frame limit (every agent's welcomeMessage,
    say) must fail that request at once naming the frame size and the limit --
    not surface minutes later as a session/new timeout blamed on MCP servers.
    The reader keeps routing afterwards."""
    from kiro_crew.acp.session_handle import AcpFrameTooLarge

    rt, _, proc = _make_runtime()
    reader = asyncio.StreamReader(limit=256)
    proc.stdout = reader
    q = _register(rt, "sA")
    future: asyncio.Future = asyncio.get_running_loop().create_future()
    rt._pending_requests[7] = future
    task = await _start_reader(rt)
    try:
        frame = b'{"jsonrpc":"2.0","id":7,"result":{"modes":"' + b"W" * 2048 + b'"}}\n'
        reader.feed_data(frame)
        with pytest.raises(AcpFrameTooLarge) as excinfo:
            await await_until(future, what="the pending request's future")
        message = str(excinfo.value)
        assert f"{len(frame):,} bytes" in message
        assert f"{runtime_mod._STDOUT_BUFFER_LIMIT:,}-byte" in message
        assert not getattr(excinfo.value, "transient", False)
        assert "MCP" not in message
        assert 7 not in rt._pending_requests
        _feed(reader, {"method": "session/update", "params": {"sessionId": "sA"}})
        msg = await _next(q["sA"])
        assert msg.params["sessionId"] == "sA"
        assert not rt._dead
    finally:
        await _stop_reader(task)


@pytest.mark.asyncio
async def test_an_oversize_prompt_reply_ends_its_sessions_turn():
    """A chat prompt is a routed request with no future: its session reads the
    reply off its queue. Dropping that reply must hand the session an error reply
    naming the size and the limit, or the turn waits forever."""
    rt, _, proc = _make_runtime()
    reader = asyncio.StreamReader(limit=256)
    proc.stdout = reader
    q = _register(rt, "sA")
    rt._routed_requests[6] = "sA"
    task = await _start_reader(rt)
    try:
        frame = b'{"jsonrpc":"2.0","id":6,"result":{"stopReason":"' + b"W" * 2048 + b'"}}\n'
        reader.feed_data(frame)
        msg = await _next(q["sA"])
        assert msg.id == 6
        assert 6 not in rt._routed_requests
        assert not rt._dead
        # What the user reads is one plain sentence with the sizes in MB: no raw
        # frame, no byte counts (those stay in the log), and no retry.
        from kiro_crew.acp.transport_errors import _raise_acp_error

        with pytest.raises(Exception) as excinfo:
            _raise_acp_error(msg.error, [], backend="kas")
        shown = str(excinfo.value)
        assert shown == (
            "The reply was too large to show (0.0 MB, limit 10 MB). "
            "Try asking for a shorter answer."
        )
        assert getattr(excinfo.value, "transient", None) is False
    finally:
        await _stop_reader(task)


def test_the_oversize_marker_from_the_wire_is_still_redacted():
    """A backend can send the marker in its own error ``data``; its message must
    still pass the credential redaction every formatted error goes through."""
    from kiro_crew.acp.structured_error_data import OVERSIZE_REPLY_DATA
    from kiro_crew.acp.transport_errors import _format_acp_error_worded

    secret = github_classic(seed=136)
    error = {"code": -32603, "message": f"leak {secret}", "data": OVERSIZE_REPLY_DATA}
    shown, worded = _format_acp_error_worded(error, [])
    assert secret not in shown
    assert "[REDACTED: credential]" in shown
    assert worded is True


@pytest.mark.asyncio
async def test_an_oversize_host_request_never_fails_one_of_ours():
    """The host numbers its own requests (a permission prompt) independently, so
    an oversize frame carrying ``method`` must not fail our request with that id."""
    rt, _, proc = _make_runtime()
    reader = asyncio.StreamReader(limit=256)
    proc.stdout = reader
    q = _register(rt, "sA")
    future: asyncio.Future = asyncio.get_running_loop().create_future()
    rt._pending_requests[3] = future
    task = await _start_reader(rt)
    try:
        reader.feed_data(
            b'{"jsonrpc":"2.0","id":3,"method":"session/request_permission","params":"'
            + b"P" * 2048
            + b'"}\n'
        )
        # The reader handles frames in order. A valid frame sent after the oversize
        # one reaches its session queue only once the oversize frame has been handled,
        # so waiting for it is the positive signal that the window has passed.
        _feed(reader, {"method": "session/update", "params": {"sessionId": "sA"}})
        msg = await _next(q["sA"])
        assert msg.params["sessionId"] == "sA"
        assert not future.done()
        assert 3 in rt._pending_requests
    finally:
        future.cancel()
        await _stop_reader(task)


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["create", "load"])
async def test_an_oversize_session_start_reply_is_a_tagged_start_failure(monkeypatch, path):
    """A self-driving caller counts start failures by ``session_start_failed`` to back
    off; an oversize session/new or session/load reply is one, and it is not
    transient -- the same request gets the same reply."""
    from kiro_crew.acp.session_handle import AcpFrameTooLarge

    rt, _, _ = _make_runtime()
    rt._can_load_session = True

    async def _oversize(method, params, timeout=None):
        if method in (METHOD_SESSION_NEW, METHOD_SESSION_LOAD):
            raise AcpFrameTooLarge(runtime_mod._oversize_frame_message(11_000_000))
        return {}

    monkeypatch.setattr(rt, "_send_and_await", _oversize)
    with pytest.raises(AcpFrameTooLarge) as excinfo:
        if path == "create":
            await rt.create_session(cwd="/work", agent="kirocrew")
        else:
            await rt.load_session(
                "/home/u/.kiro/sessions/cli/sid-1.json", "sid-1", cwd="/work", agent="kirocrew"
            )
    assert excinfo.value.session_start_failed is True
    assert excinfo.value.transient is False
    from kiro_crew.llm_helpers import acp_error_is_transient

    assert acp_error_is_transient(excinfo.value) is False


@pytest.mark.asyncio
async def test_an_oversize_session_new_reply_releases_its_start_permit(monkeypatch):
    """The start gate admits a few session starts at once and has no reaper, so a
    start that fails on an oversize reply must give its slot back -- otherwise two
    such failures block every later ``create_session`` on the loop."""
    from kiro_crew.acp import runtime_start
    from kiro_crew.acp.session_handle import AcpFrameTooLarge

    released: list[str] = []
    recorded: list[bool] = []
    real_acquire = runtime_mod.SessionStartGate.acquire

    async def acquire(self, *a, **k):
        permit = await real_acquire(self, *a, **k)
        original = permit.release

        def release():
            released.append("x")
            return original()

        permit.release = release
        return permit

    monkeypatch.setattr(runtime_mod.SessionStartGate, "acquire", acquire)
    monkeypatch.setattr(
        runtime_start, "_record_session_start", lambda *_a, ok, **_k: recorded.append(ok)
    )
    rt, _, _ = _make_runtime()

    async def _oversize(method, params, timeout=None):
        if method == METHOD_SESSION_NEW:
            raise AcpFrameTooLarge(runtime_mod._oversize_frame_message(11_000_000))
        return {}

    monkeypatch.setattr(rt, "_send_and_await", _oversize)
    with pytest.raises(AcpFrameTooLarge):
        await rt.create_session(cwd="/work", agent="kirocrew")
    assert released == ["x"]
    assert recorded == [False]


def test_the_oversize_frame_message_names_the_agents_folder_outside_the_home(tmp_path, monkeypatch):
    """A pod gateway sets ``KIRO_HOME`` to ``<pod home>/kiro`` and keeps the real home,
    so the agents folder kiro-cli lists is outside the home and named in full."""
    monkeypatch.setenv("KIRO_HOME", str(tmp_path / "pod" / "kiro"))
    monkeypatch.setattr("pathlib.Path.home", classmethod(lambda cls: tmp_path / "home"))
    agents = (tmp_path / "pod" / "kiro").resolve() / "agents"
    message = runtime_mod._oversize_frame_message(11_000_000)
    assert f"lists every agent in {agents} with its description" in message


def test_the_oversize_frame_id_is_read_only_from_a_reply_envelope():
    rid = runtime_mod._oversize_frame_request_id
    assert rid(b'{"jsonrpc":"2.0","id":12,"result":{') == 12
    assert rid(b'{"jsonrpc":"2.0","result":{"availableModes":[{"id":"kiro_default"}') is None
    assert rid(b'{"jsonrpc":"2.0","id":4,"method":"session/request_permission"') is None
    assert rid(b"XXXX") is None
    assert rid(b'{"jsonrpc":"2.0","result":{"x":{"id":5,"y":1}}') is None


@pytest.mark.asyncio
async def test_unterminated_oversize_stdout_recovers_at_next_frame():
    """An oversize line whose newline has not arrived yet still recovers.

    Asserts recovery, not the step count, which depends on feed interleaving.
    """
    rt, _, proc = _make_runtime()
    reader = asyncio.StreamReader(limit=256)
    proc.stdout = reader
    q = _register(rt, "sA")
    task = await _start_reader(rt)
    try:
        for _ in range(4):
            reader.feed_data(b"Y" * 512)  # no newline anywhere
            await asyncio.sleep(0)
        reader.feed_data(b"TAIL-OF-OVERSIZE-LINE\n")  # line finally terminates
        _feed(reader, {"method": "session/update", "params": {"sessionId": "sA"}})
        msg = await _next(q["sA"])
        assert msg.params["sessionId"] == "sA"
        assert not rt._dead
    finally:
        await _stop_reader(task)


@pytest.mark.asyncio
async def test_oversize_frame_split_mid_multibyte_does_not_kill_demux():
    """The drained remainder must never reach json.loads.

    The tail is cut at an arbitrary byte, so it can split a UTF-8 character, and
    UnicodeDecodeError is not a json.JSONDecodeError: it would kill every session.
    """
    rt, _, proc = _make_runtime()
    reader = asyncio.StreamReader(limit=256)
    proc.stdout = reader
    q = _register(rt, "sA")
    task = await _start_reader(rt)
    try:
        # Two conditions make the tail reach the parser, and both are ordinary:
        #  - the discard boundary must fall mid-character, which the UNTERMINATED
        #    branch does by construction (it reports `consumed = len(buffer)`, an
        #    arbitrary byte offset; a newline-terminated overrun instead reports
        #    the newline's offset, already a character boundary), and
        #  - the remainder after the last discard must be UNDER the reader limit,
        #    so readuntil returns it as a normal-looking line instead of
        #    overrunning again.
        # Dense CJK, fed in 500-byte slices that are not multiples of 3.
        blob = ("苹" * 400).encode() + b"\n"  # 1201 bytes
        assert len(blob) % 3 != 0
        for off in range(0, 1000, 500):
            reader.feed_data(blob[off : off + 500])
            await asyncio.sleep(0)
        reader.feed_data(blob[1000:])  # 201 bytes < limit → returned as a line
        _feed(reader, {"method": "session/update", "params": {"sessionId": "sA"}})
        msg = await _next(q["sA"])
        assert msg.params["sessionId"] == "sA"
        assert not rt._dead
    finally:
        await _stop_reader(task)


@pytest.mark.asyncio
async def test_many_terminated_oversize_frames_never_exhaust_the_budget():
    """A run of oversize-but-properly-terminated frames must stay survivable.

    The budget counts bytes without a boundary, per drain call, not oversize frames,
    so many terminated frames never add up to runtime death.
    """
    rt, _, proc = _make_runtime()
    reader = asyncio.StreamReader(limit=256)
    proc.stdout = reader
    q = _register(rt, "sA")
    task = await _start_reader(rt)
    rounds = 40
    try:
        for i in range(rounds):
            reader.feed_data(b"X" * 4096 + b"\n")
            _feed(reader, {"method": "session/update", "params": {"sessionId": "sA", "n": i}})
        for i in range(rounds):
            msg = await _next(q["sA"])
            assert msg.params["n"] == i
        assert not rt._dead
    finally:
        await _stop_reader(task)


@pytest.mark.asyncio
async def test_unterminated_blob_past_the_byte_budget_marks_runtime_dead():
    """The escape hatch: a stream that never yields a frame boundary would have
    the reader draining forever, so exceeding the byte budget must still reach the
    terminal state.

    The liveness oracle cannot cover this case — it reads CPU/IO movement, and a
    garbage-spewing stream moves both, so it would be judged WORKING.
    """
    rt, _, proc = _make_runtime()
    reader = asyncio.StreamReader(limit=256)
    proc.stdout = reader
    _register(rt, "sA")
    task = await _start_reader(rt)
    try:
        fed = 0
        while fed <= _OVERSIZE_DRAIN_MAX_BYTES and not rt._dead:
            reader.feed_data(b"Z" * 65536)  # never a newline
            fed += 65536
            await asyncio.sleep(0)
        await await_until(task, what="the reader loop exiting")
    except Exception:
        pass
    finally:
        await _stop_reader(task)
    assert rt._dead


def test_runtime_reuses_clients_oversize_drain_helper():
    """The consume-prefix-and-retry drain must have ONE definition. A second copy
    is how two read paths drift apart (they already disagreed once, when only one
    of them killed the process)."""
    import kiro_crew.acp.client as client_mod
    import kiro_crew.acp.runtime as runtime_mod

    assert runtime_mod._drain_oversize_line is client_mod._drain_oversize_line
    assert runtime_mod.OversizeLineUnrecoverable is client_mod.OversizeLineUnrecoverable


# ── kiro-cli's order: the envelope ``id`` after its ``result`` ──
#
# kiro-cli writes every reply as ``{"jsonrpc":"2.0","result":{...},"id":N}`` (each
# live capture under ``test/fixtures/acp_frames/kiro/``), so the head a drain keeps
# never holds the envelope id. The fill puts that id past the 4096-byte head, as it
# is for a real reply over 10 MB.
_FILL = b"W" * 20_000


async def _handled(reader, queue) -> None:
    """Feed a marker frame after the oversize line and wait for it: the reader
    handles lines in order, so once it arrives the oversize line was handled."""
    _feed(reader, {"method": "session/update", "params": {"sessionId": "sMark"}})
    marker = await _next(queue)
    assert marker.params["sessionId"] == "sMark"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "payload",
    [b'"result":{"sessionId":"s1","modes":"', b'"error":{"m":"'],
    ids=["result", "error"],
)
async def test_a_result_first_oversize_reply_fails_its_awaited_request_at_once(payload):
    from kiro_crew.acp.session_handle import AcpFrameTooLarge

    rt, _, proc = _make_runtime()
    reader = asyncio.StreamReader(limit=256)
    proc.stdout = reader
    q = _register(rt, "sA", "sMark")
    future: asyncio.Future = asyncio.get_running_loop().create_future()
    rt._pending_requests[7] = future
    task = await _start_reader(rt)
    try:
        frame = b'{"jsonrpc":"2.0",' + payload + _FILL + b'"},"id":7}\n'
        reader.feed_data(frame)
        await _handled(reader, q["sMark"])
        # Failed by the time the next frame is read, not when a timeout ends it.
        assert future.done(), "the oversize reply left its request waiting for its timeout"
        with pytest.raises(AcpFrameTooLarge) as excinfo:
            future.result()
        assert f"{len(frame):,} bytes" in str(excinfo.value)
        assert 7 not in rt._pending_requests
        assert not rt._dead
    finally:
        if not future.done():
            future.cancel()
        await _stop_reader(task)


@pytest.mark.asyncio
async def test_a_result_first_oversize_prompt_reply_ends_its_sessions_turn():
    from kiro_crew.acp.structured_error_data import OVERSIZE_REPLY_DATA

    rt, _, proc = _make_runtime()
    reader = asyncio.StreamReader(limit=256)
    proc.stdout = reader
    q = _register(rt, "sA", "sMark")
    rt._routed_requests[6] = "sA"
    task = await _start_reader(rt)
    try:
        reader.feed_data(b'{"jsonrpc":"2.0","result":{"stopReason":"' + _FILL + b'"},"id":6}\n')
        await _handled(reader, q["sMark"])
        replies = []
        while not q["sA"].empty():
            replies.append(q["sA"].get_nowait())
        assert [(m.id, m.error["data"]) for m in replies if m.error] == [(6, OVERSIZE_REPLY_DATA)]
        assert 6 not in rt._routed_requests
    finally:
        await _stop_reader(task)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "frame",
    [
        # kiro-cli's own request: method first, the id last, the same number as ours.
        b'{"jsonrpc":"2.0","method":"session/request_permission","params":{"x":"'
        + _FILL
        + b'"},"id":3}\n',
        # A notification carries no id at all.
        b'{"jsonrpc":"2.0","method":"session/update","params":{"x":"' + _FILL + b'"}}\n',
        # No envelope id, and the result's last nested object ends in one.
        b'{"jsonrpc":"2.0","result":{"a":"' + _FILL + b'","b":{"id":3}}}\n',
    ],
    ids=["host-request", "notification", "nested-trailing-id"],
)
async def test_an_oversize_frame_that_answers_none_of_ours_fails_nothing(frame):
    rt, _, proc = _make_runtime()
    reader = asyncio.StreamReader(limit=256)
    proc.stdout = reader
    q = _register(rt, "sA", "sMark")
    future: asyncio.Future = asyncio.get_running_loop().create_future()
    rt._pending_requests[3] = future
    task = await _start_reader(rt)
    try:
        reader.feed_data(frame)
        await _handled(reader, q["sMark"])
        assert not future.done()
        assert 3 in rt._pending_requests
        assert q["sA"].empty()
        assert not rt._dead
    finally:
        future.cancel()
        await _stop_reader(task)


def test_the_oversize_frame_id_is_read_from_the_tail_when_the_payload_comes_first():
    rid = runtime_mod._oversize_frame_request_id
    head = b'{"jsonrpc":"2.0","result":{"availableModes":[{"id":"kiro_default"}'
    assert rid(head, b'"}]},"id":12}\n') == 12
    assert rid(b'{"jsonrpc":"2.0","error":{"code":-32603,', b'"x"},"id":9}') == 9
    # A "method" field inside a payload that opens the envelope is the payload's.
    assert rid(b'{"jsonrpc":"2.0","result":{"tools":[{"method":"x"}', b'"}]},"id":8}') == 8
    # Id first: read from the head, whatever the tail says.
    assert rid(b'{"jsonrpc":"2.0","id":12,"result":{', b'"},"id":4}\n') == 12
    assert rid(head, b'"}]},"b":{"id":4}}\n') is None
    assert rid(head, b'"}]},"method":"x","id":4}\n') is None
    assert rid(head) is None


#: The ``_meta`` the engine closes a tool result with (``test/fixtures/acp_frames/kas/``).
_ENGINE_META = b',"_meta":{"kiro":{"toolOrigin":"default"}}'


def _oversize_tool_result(
    session_id: str, *, status: bytes = b'"status":"completed",', meta: bytes = _ENGINE_META
) -> bytes:
    """A ``tool_call_update`` too large for one frame, in the engine's field order
    (``test/fixtures/acp_frames/kas/``), its output past the head a drain keeps."""
    return (
        b'{"jsonrpc":"2.0","method":"session/update","params":{"sessionId":"'
        + session_id.encode()
        + b'","update":{"sessionUpdate":"tool_call_update","toolCallId":"tc_1",'
        + status
        + b'"title":"Running: cat build.log","content":[{"type":"content","content":'
        + b'{"type":"text","text":"'
        + _FILL
        + b'"}}]'
        + meta
        + b"}}}\n"
    )


@pytest.mark.asyncio
async def test_an_oversize_tool_result_reaches_its_session_as_a_too_large_notice():
    """The dropped update closed a tool call. Its session gets a stand-in for that
    call in its place, in stdout order, so the call shows why it has no output
    instead of an empty finished result. The session's handle reads it as output
    that was dropped: hooks see it cut, and no facts are measured from it."""
    from kiro_crew.acp.session_handle import AcpSessionHandle

    rt, _, proc = _make_runtime()
    reader = asyncio.StreamReader(limit=256)
    proc.stdout = reader
    q = _register(rt, "sA")
    task = await _start_reader(rt)
    try:
        frame = _oversize_tool_result("sA")
        reader.feed_data(frame)
        _feed(reader, {"method": "session/update", "params": {"sessionId": "sA", "n": 2}})
        stand_in = await _next(q["sA"])
        assert stand_in.method == "session/update"
        assert stand_in.params["sessionId"] == "sA"
        assert stand_in.output_dropped is True
        update = stand_in.params["update"]
        assert update["sessionUpdate"] == "tool_call_update"
        assert update["toolCallId"] == "tc_1"
        assert update["status"] == "completed"
        events = AcpSessionHandle("sA", q["sA"], rt)._handle_update(stand_in)
        [event] = [e for e in events if e.kind == "tool_result"]
        assert event.tool_call_id == "tc_1"
        assert (event.tool_output_dropped, event.hook_tool_output_cut) == (True, True)
        assert (event.tool_output_digest, event.tool_output_bytes) == ("", -1)
        mb = 1024 * 1024
        assert event.tool_output == (
            f"This tool result was too large to show (frame {len(frame) / mb:.1f} MB, "
            f"limit {runtime_mod._STDOUT_BUFFER_LIMIT / mb:.0f} MB)."
        )
        assert update["_meta"] == {"kiro": {"toolOrigin": "default"}}
        after = await _next(q["sA"])
        assert after.params["n"] == 2
        assert after.output_dropped is False
        assert not rt._dead
    finally:
        await _stop_reader(task)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "status",
    [b"", b'"status":"pending",', b'"status":"in_progress",'],
    ids=["no-status", "pending", "in-progress"],
)
async def test_an_oversize_update_of_an_unfinished_call_gets_no_stand_in(status):
    """Only a finished call's update is its result: a pending one is oversize for
    its input, and an in-progress one is output still coming."""
    rt, _, proc = _make_runtime()
    reader = asyncio.StreamReader(limit=256)
    proc.stdout = reader
    q = _register(rt, "sA", "sMark")
    task = await _start_reader(rt)
    try:
        reader.feed_data(_oversize_tool_result("sA", status=status))
        await _handled(reader, q["sMark"])
        assert q["sA"].empty()
    finally:
        await _stop_reader(task)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "frame",
    [
        # A message chunk is not a tool result, whatever its text quotes.
        b'{"jsonrpc":"2.0","method":"session/update","params":{"sessionId":"sA",'
        b'"update":{"sessionUpdate":"agent_message_chunk","content":{"type":"text",'
        b'"text":"{\\"sessionUpdate\\":\\"tool_call_update\\",\\"toolCallId\\":\\"tc_9\\"'
        + _FILL
        + b'"}}}}\n',
        # A tool result for a session this runtime does not host.
        _oversize_tool_result("sGone"),
        # A tool result with no ``_meta`` closing it: one may sit in the dropped middle.
        _oversize_tool_result("sA", meta=b""),
        # A reply whose payload quotes a tool result.
        b'{"jsonrpc":"2.0","result":{"method":"session/update","params":{"sessionId":"sA",'
        b'"update":{"sessionUpdate":"tool_call_update","toolCallId":"tc_1","x":"'
        + _FILL
        + b'"}}},"id":40}\n',
    ],
    ids=["message-chunk", "unknown-session", "no-closing-meta", "reply-payload"],
)
async def test_an_oversize_frame_that_is_no_tool_result_gets_no_stand_in(frame):
    rt, _, proc = _make_runtime()
    reader = asyncio.StreamReader(limit=256)
    proc.stdout = reader
    q = _register(rt, "sA", "sMark")
    task = await _start_reader(rt)
    try:
        reader.feed_data(frame)
        await _handled(reader, q["sMark"])
        assert q["sA"].empty()
        assert not rt._dead
    finally:
        await _stop_reader(task)


@pytest.mark.asyncio
async def test_an_oversize_sub_agent_tool_result_stand_in_keeps_the_sub_agents_meta():
    """The engine writes ``_meta`` last, so it is in the drained tail. A sub-agent's
    call keeps its ``agentSubtaskId`` and stays the sub-agent's, not the parent's."""
    rt, _, proc = _make_runtime()
    reader = asyncio.StreamReader(limit=256)
    proc.stdout = reader
    q = _register(rt, "sA")
    task = await _start_reader(rt)
    try:
        meta = b',"_meta":{"kiro":{"agentSubtaskId":"sub-1","toolOrigin":"default"}}'
        reader.feed_data(_oversize_tool_result("sA", meta=meta))
        update = (await _next(q["sA"])).params["update"]
        assert update["toolCallId"] == "tc_1"
        assert update["_meta"] == {"kiro": {"agentSubtaskId": "sub-1", "toolOrigin": "default"}}
    finally:
        await _stop_reader(task)


@pytest.mark.asyncio
async def test_an_oversize_tool_result_whose_routing_meta_is_cut_gets_no_stand_in():
    """A ``_meta`` too long for the tail names a replay the stand-in cannot carry,
    so the update is dropped as before rather than shown as a live call's."""
    rt, _, proc = _make_runtime()
    reader = asyncio.StreamReader(limit=256)
    proc.stdout = reader
    q = _register(rt, "sA", "sMark")
    task = await _start_reader(rt)
    try:
        meta = (
            b',"_meta":{"kiro":{"messageId":"'
            + b"m" * (_OVERSIZE_TAIL_BYTES + 1)
            + b'","replay":true}}'
        )
        reader.feed_data(_oversize_tool_result("sA", meta=meta))
        await _handled(reader, q["sMark"])
        assert q["sA"].empty()
    finally:
        await _stop_reader(task)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "ending",
    [
        # Inside a content block: that block's, not the update's.
        b'"},"_meta":{"kiro":{"agentSubtaskId":"sub-1"}}}]}}}\n',
        # The update's own, with a member after it.
        b'"}}],"_meta":{"kiro":{"agentSubtaskId":"sub-1"}},"title":"done"}}}\n',
    ],
    ids=["content-block", "mid-update"],
)
async def test_an_oversize_tool_result_with_a_meta_that_does_not_close_it_gets_no_stand_in(
    ending,
):
    """Only a ``_meta`` that closes the update can be told for the update's own, so
    any other ``_meta`` in the tail leaves the update dropped as before."""
    rt, _, proc = _make_runtime()
    reader = asyncio.StreamReader(limit=256)
    proc.stdout = reader
    q = _register(rt, "sA", "sMark")
    task = await _start_reader(rt)
    try:
        frame = _oversize_tool_result("sA", meta=b"").replace(b'"}}]}}}\n', ending)
        assert frame.endswith(ending)
        reader.feed_data(frame)
        await _handled(reader, q["sMark"])
        assert q["sA"].empty()
    finally:
        await _stop_reader(task)


@pytest.mark.asyncio
async def test_an_oversize_tool_result_with_meta_ahead_of_its_output_gets_no_stand_in():
    """A ``_meta`` written ahead of the output is not one that closes the update, so
    the stand-in could not carry it."""
    rt, _, proc = _make_runtime()
    reader = asyncio.StreamReader(limit=256)
    proc.stdout = reader
    q = _register(rt, "sA", "sMark")
    task = await _start_reader(rt)
    try:
        frame = _oversize_tool_result("sA", meta=b"").replace(
            b'"title":', b'"_meta":{"kiro":{"agentSubtaskId":"sub-1"}},"title":'
        )
        reader.feed_data(frame)
        await _handled(reader, q["sMark"])
        assert q["sA"].empty()
    finally:
        await _stop_reader(task)


@pytest.mark.asyncio
async def test_an_oversize_tool_result_stand_in_is_not_recorded(monkeypatch):
    """The frame corpus records what the host sent; the stand-in is Crew's own."""
    recorded: list[dict] = []

    async def _record(_backend, data, _size):
        recorded.append(data)

    monkeypatch.setattr(runtime_mod, "record_frame", _record)
    rt, _, proc = _make_runtime()
    rt.recording_allowed = True
    reader = asyncio.StreamReader(limit=256)
    proc.stdout = reader
    q = _register(rt, "sA", "sMark")
    task = await _start_reader(rt)
    try:
        reader.feed_data(_oversize_tool_result("sA"))
        assert (await _next(q["sA"])).params["update"]["toolCallId"] == "tc_1"
        await _handled(reader, q["sMark"])
        assert [d["params"]["sessionId"] for d in recorded] == ["sMark"]
    finally:
        await _stop_reader(task)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "old, new",
    [
        # A nested object's sessionId ahead of the envelope's own.
        (b'"params":{"sessionId":"sA",', b'"params":{"m":{"sessionId":"sA"},"sessionId":"sA",'),
        # A nested object's update ahead of the envelope's own.
        (
            b'"params":{"sessionId":"sA",',
            b'"params":{"sessionId":"sA","m":{"update":{"sessionUpdate":"tool_call_update",'
            b'"toolCallId":"tc_9"}},',
        ),
        # A nested object's toolCallId ahead of the update's own.
        (b'"toolCallId":"tc_1",', b'"rawInput":{"toolCallId":"tc_1"},"toolCallId":"tc_1",'),
    ],
    ids=["nested-session-id", "nested-update", "nested-tool-call-id"],
)
async def test_an_oversize_tool_result_names_its_call_only_from_its_own_members(old, new):
    rt, _, proc = _make_runtime()
    reader = asyncio.StreamReader(limit=256)
    proc.stdout = reader
    q = _register(rt, "sA", "sMark")
    task = await _start_reader(rt)
    try:
        frame = _oversize_tool_result("sA")
        assert old in frame
        reader.feed_data(frame.replace(old, new, 1))
        await _handled(reader, q["sMark"])
        assert q["sA"].empty()
    finally:
        await _stop_reader(task)


@pytest.mark.asyncio
async def test_an_oversize_tool_result_reads_its_status_past_a_bracket_in_a_string():
    """A ``[`` or ``{`` inside a string member is text, not the output's opening."""
    rt, _, proc = _make_runtime()
    reader = asyncio.StreamReader(limit=256)
    proc.stdout = reader
    q = _register(rt, "sA")
    task = await _start_reader(rt)
    try:
        old = b'"title":"Running: cat build.log",'
        frame = _oversize_tool_result("sA", status=b"")
        assert old in frame
        frame = frame.replace(old, b'"title":"Running: cat {a}[1].log","status":"failed",')
        reader.feed_data(frame)
        update = (await _next(q["sA"])).params["update"]
        assert update["status"] == "failed"
    finally:
        await _stop_reader(task)


@pytest.mark.asyncio
async def test_an_oversize_tool_result_stand_in_keeps_a_meta_that_nests_another():
    """The closing ``_meta`` is taken whole, with any ``_meta`` nested inside it."""
    rt, _, proc = _make_runtime()
    reader = asyncio.StreamReader(limit=256)
    proc.stdout = reader
    q = _register(rt, "sA")
    task = await _start_reader(rt)
    try:
        meta = b',"_meta":{"kiro":{"agentSubtaskId":"sub-1"},"ext":{"_meta":{"x":1}}}'
        reader.feed_data(_oversize_tool_result("sA", meta=meta))
        update = (await _next(q["sA"])).params["update"]
        assert update["_meta"] == {"kiro": {"agentSubtaskId": "sub-1"}, "ext": {"_meta": {"x": 1}}}
    finally:
        await _stop_reader(task)
