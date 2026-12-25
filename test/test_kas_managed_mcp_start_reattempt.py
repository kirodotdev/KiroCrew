"""A managed MCP server that ran out of time starting is re-attempted once, in band.

On a small or busy KAS host a restart cold-starts every session's private backends
at once, so ``kirocrew-core`` or ``kirocrew-cron`` can miss a start deadline: the
gateway's first-``initialize`` deadline, or KAS's own connect timeout. Either one
ends in a ``failed`` status entry, and a failed entry ends the session start. These
tests pin the one re-attempt the readiness barrier makes for such a failure through
``_kiro/mcp/resetServer``: which failures qualify, that a status frame sent before
the host processed the reset cannot end the retry, and that a second real failure,
a non-timeout failure or a refused re-attempt fails the start with the same error
as a start with no re-attempt.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from session_handle_helpers import bare_session_handle

from kiro_crew.acp.mcp_session_report import McpSessionReport
from kiro_crew.acp.session_handle import AcpSessionHandle
from kiro_crew.acp.session_handle_runtime_contract import AcpRequestTimeout, AcpRuntimeError
from kiro_crew.acp.types import METHOD_KAS_MCP_STATUS, METHOD_KAS_TOOLS_CHANGED, JsonRpcMessage
from kiro_crew.mcp_gateway import backend_handshake, http_rule

# The classifier is imported per call, so a tree without it fails each test that asks
# it something rather than stopping the whole run at collection.


def is_start_timeout_failure(error_message: object) -> bool:
    from kiro_crew.acp import mcp_reattempt

    return mcp_reattempt.is_start_timeout_failure(error_message)


_SID = "sess-start-reattempt"
_CLIENT = {"kiro": {"resource": {"source": {"origin": "client"}}}}
_GATEWAY_DEADLINE = "backend init failed: initialize did not complete within 30s"
_KAS_CONNECT_TIMEOUT = "MCP error -32001: connection timed out after 60000ms"


def _status(*servers: dict) -> JsonRpcMessage:
    return JsonRpcMessage(
        method=METHOD_KAS_MCP_STATUS, params={"sessionId": _SID, "servers": list(servers)}
    )


def _entry(name: str, status: str, error: str | None = None, **extra: object) -> dict:
    entry: dict = {"name": name, "status": status, "_meta": _CLIENT, **extra}
    if status == "connected":
        entry["tools"] = [{"name": "ping", "description": "probe", "disabled": False}]
    if error is not None:
        entry["errorMessage"] = error
    return entry


class _Recorder:
    """``begin_mcp_reattempt`` stand-in: records each call, answers *accept*."""

    def __init__(self, accept: bool = True) -> None:
        self.accept = accept
        self.calls: list[tuple[str, str]] = []

    def __call__(self, session_id: str, server_name: str) -> bool:
        self.calls.append((session_id, server_name))
        return self.accept


def _handle(
    *frames: JsonRpcMessage, recorder: _Recorder | None = None, reattempts: bool = True
) -> AcpSessionHandle:
    handle = bare_session_handle(runtime=None)
    handle._session_id = _SID
    handle._mcp_report = McpSessionReport()
    handle._mcp_report.begin_session([])
    handle._queue = asyncio.Queue()
    for frame in frames:
        handle._queue.put_nowait(frame)
    handle._apply_init_notification = lambda *_a, **_k: None  # type: ignore[method-assign]
    if recorder is not None:
        handle._runtime = SimpleNamespace(
            reattempts_mcp_servers=reattempts, begin_mcp_reattempt=recorder
        )
    return handle


# ── which failures qualify ────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "message",
    [
        _GATEWAY_DEADLINE,
        _KAS_CONNECT_TIMEOUT,
        "Connection Timed Out",
        "request timed out while connecting",
    ],
)
def test_a_start_deadline_failure_qualifies(message):
    assert is_start_timeout_failure(message) is True


@pytest.mark.parametrize(
    "message",
    [
        None,
        "",
        42,
        "spawn kirocrew ENOENT",
        "MCP error -32000: Connection closed",
        "invalid timeout value in config",
        "outtimed",
        "No AWS credentials available",
    ],
)
def test_any_other_failure_does_not_qualify(message):
    assert is_start_timeout_failure(message) is False


@pytest.mark.asyncio
async def test_the_gateway_deadline_reason_qualifies_as_the_stub_reports_it():
    # Drive the gateway's own deadline so the predicate is pinned to the reason it
    # really builds, not a copy of it.
    reasons: list[str] = []

    async def _fail_init(reason: str, **_kw: object) -> None:
        reasons.append(reason)

    async def _shutdown() -> None:
        return None

    # A live process: the deadline takes the timed-out branch, not the died-in-handshake one.
    backend = SimpleNamespace(
        _init_state="in_flight",
        _dead_reason=None,
        _gateway_ending=False,
        process=SimpleNamespace(returncode=None),
        _fail_init=_fail_init,
        shutdown=_shutdown,
    )
    await backend_handshake._init_deadline(backend, 0)

    assert len(reasons) == 1
    assert reasons[0].startswith(backend_handshake.INITIALIZE_DEADLINE_REASON)
    assert is_start_timeout_failure(f"backend init failed: {reasons[0]}") is True


# ── the barrier ───────────────────────────────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [_GATEWAY_DEADLINE, _KAS_CONNECT_TIMEOUT])
async def test_a_timed_out_managed_server_is_reattempted_once_and_the_start_succeeds(error):
    recorder = _Recorder()
    handle = _handle(
        _status(_entry("kirocrew-core", "failed", error), _entry("kirocrew-cron", "connected")),
        _status(_entry("kirocrew-core", "connecting"), _entry("kirocrew-cron", "connected")),
        _status(_entry("kirocrew-core", "connected"), _entry("kirocrew-cron", "connected")),
        recorder=recorder,
    )

    await handle.wait_mcp_ready(("kirocrew-core", "kirocrew-cron"), 5.0)

    assert recorder.calls == [(_SID, "kirocrew-core")]


@pytest.mark.asyncio
async def test_each_server_timed_out_in_one_snapshot_gets_its_own_reattempt():
    recorder = _Recorder()
    handle = _handle(
        _status(
            _entry("kirocrew-core", "failed", _GATEWAY_DEADLINE),
            _entry("kirocrew-cron", "failed", _KAS_CONNECT_TIMEOUT),
        ),
        _status(_entry("kirocrew-core", "connecting"), _entry("kirocrew-cron", "connecting")),
        _status(_entry("kirocrew-core", "connected"), _entry("kirocrew-cron", "connected")),
        recorder=recorder,
    )

    await handle.wait_mcp_ready(("kirocrew-core", "kirocrew-cron"), 5.0)

    assert recorder.calls == [(_SID, "kirocrew-core"), (_SID, "kirocrew-cron")]


@pytest.mark.asyncio
async def test_a_second_failure_after_the_reattempt_fails_the_start():
    recorder = _Recorder()
    handle = _handle(
        _status(_entry("kirocrew-core", "failed", _GATEWAY_DEADLINE)),
        _status(_entry("kirocrew-core", "connecting")),
        _status(_entry("kirocrew-core", "failed", _GATEWAY_DEADLINE)),
        recorder=recorder,
    )

    with pytest.raises(AcpRuntimeError, match="KAS managed MCP initialization failed"):
        await handle.wait_mcp_ready(("kirocrew-core",), 5.0)

    assert recorder.calls == [(_SID, "kirocrew-core")]


@pytest.mark.asyncio
async def test_a_failed_frame_sent_before_the_reset_does_not_end_the_reattempt():
    recorder = _Recorder()
    builtin_tags = JsonRpcMessage(
        method=METHOD_KAS_TOOLS_CHANGED,
        params={"sessionId": _SID, "tags": [{"source": "builtin", "tag": "read"}]},
    )
    handle = _handle(
        _status(_entry("kirocrew-core", "failed", _GATEWAY_DEADLINE)),
        # The host sent these before it processed the reset: still the old failure.
        _status(_entry("kirocrew-core", "failed", _GATEWAY_DEADLINE)),
        builtin_tags,
        _status(_entry("kirocrew-core", "failed", _GATEWAY_DEADLINE)),
        _status(_entry("kirocrew-core", "connecting")),
        _status(_entry("kirocrew-core", "connected")),
        recorder=recorder,
    )

    await handle.wait_mcp_ready(("kirocrew-core",), 5.0)

    assert recorder.calls == [(_SID, "kirocrew-core")]


@pytest.mark.asyncio
async def test_a_snapshot_that_omits_the_server_does_not_count_as_the_reset_acted_on():
    recorder = _Recorder()
    handle = _handle(
        _status(_entry("kirocrew-core", "failed", _GATEWAY_DEADLINE)),
        # Says nothing about the re-attempted server, so the next failed entry
        # can still be the one from before the reset.
        _status(_entry("kirocrew-cron", "connected")),
        _status(_entry("kirocrew-core", "failed", _GATEWAY_DEADLINE)),
        _status(_entry("kirocrew-core", "connecting")),
        _status(_entry("kirocrew-core", "connected")),
        recorder=recorder,
    )

    await handle.wait_mcp_ready(("kirocrew-core",), 5.0)

    assert recorder.calls == [(_SID, "kirocrew-core")]


@pytest.mark.asyncio
async def test_a_reattempt_the_host_never_acts_on_times_out_naming_it():
    recorder = _Recorder()
    handle = _handle(
        _status(_entry("kirocrew-core", "failed", _GATEWAY_DEADLINE)),
        _status(_entry("kirocrew-core", "failed", _GATEWAY_DEADLINE)),
        recorder=recorder,
    )

    with pytest.raises(AcpRequestTimeout, match="kirocrew-core: re-attempting"):
        await handle.wait_mcp_ready(("kirocrew-core",), 0.2)

    assert recorder.calls == [(_SID, "kirocrew-core")]


@pytest.mark.asyncio
async def test_a_reattempted_server_a_snapshot_leaves_out_still_reads_as_reattempting():
    recorder = _Recorder()
    handle = _handle(
        _status(_entry("kirocrew-core", "failed", _GATEWAY_DEADLINE)),
        # Lists another server only: nothing here says the host acted on the reset.
        _status(_entry("kirocrew-cron", "connected")),
        recorder=recorder,
    )

    with pytest.raises(AcpRequestTimeout, match="kirocrew-core: re-attempting"):
        await handle.wait_mcp_ready(("kirocrew-core",), 0.2)

    assert recorder.calls == [(_SID, "kirocrew-core")]


@pytest.mark.asyncio
async def test_a_failure_that_is_not_a_timeout_is_not_reattempted():
    recorder = _Recorder()
    handle = _handle(
        _status(_entry("kirocrew-core", "failed", "spawn kirocrew ENOENT")),
        _status(_entry("kirocrew-core", "connected")),
        recorder=recorder,
    )

    with pytest.raises(AcpRuntimeError, match="ENOENT"):
        await handle.wait_mcp_ready(("kirocrew-core",), 5.0)

    assert recorder.calls == []


@pytest.mark.asyncio
async def test_a_failed_authorization_is_not_reattempted_here():
    recorder = _Recorder()
    handle = _handle(
        _status(_entry("kirocrew-core", "failed", _KAS_CONNECT_TIMEOUT, failedAuthorization=True)),
        _status(_entry("kirocrew-core", "connected")),
        recorder=recorder,
    )

    with pytest.raises(AcpRuntimeError, match="authorization failed"):
        await handle.wait_mcp_ready(("kirocrew-core",), 5.0)

    assert recorder.calls == []


@pytest.mark.asyncio
async def test_a_host_without_the_reset_request_fails_the_start_as_before():
    recorder = _Recorder()
    handle = _handle(
        _status(_entry("kirocrew-core", "failed", _GATEWAY_DEADLINE)),
        _status(_entry("kirocrew-core", "connected")),
        recorder=recorder,
        reattempts=False,
    )

    with pytest.raises(AcpRuntimeError, match="did not complete within 30s"):
        await handle.wait_mcp_ready(("kirocrew-core",), 5.0)

    assert recorder.calls == []


@pytest.mark.asyncio
async def test_a_refused_reattempt_fails_the_start_as_before():
    recorder = _Recorder(accept=False)
    handle = _handle(
        _status(_entry("kirocrew-core", "failed", _GATEWAY_DEADLINE)),
        _status(_entry("kirocrew-core", "connected")),
        recorder=recorder,
    )

    with pytest.raises(AcpRuntimeError, match="KAS managed MCP initialization failed"):
        await handle.wait_mcp_ready(("kirocrew-core",), 5.0)

    assert recorder.calls == [(_SID, "kirocrew-core")]


@pytest.mark.asyncio
async def test_a_handle_with_no_runtime_fails_the_start_as_before():
    handle = _handle(
        _status(_entry("kirocrew-core", "failed", _GATEWAY_DEADLINE)),
        _status(_entry("kirocrew-core", "connected")),
    )

    with pytest.raises(AcpRuntimeError, match="KAS managed MCP initialization failed"):
        await handle.wait_mcp_ready(("kirocrew-core",), 5.0)


# ── a connection the stopping gatewayd closed (Crew's loopback HTTP front) ────
#
# A stopping gatewayd closes its keep-alive connections, and a POST the engine
# writes onto one fails with Node's ``fetch failed``. A server this session was
# granted on the front then gets the same one re-attempt as a timed-out start.

_FETCH_FAILED = "fetch failed"
_TOKEN = "stub-token-front"


@pytest.fixture
def granted(monkeypatch, runtime_fabric_on):
    """Grant *servers* on the front to the session holding ``_TOKEN``."""
    from kiro_crew.mcp_gateway import http_session

    def _grant(*servers: str) -> None:
        frame = {"servers": {name: ["stub"] for name in servers}}
        record = http_session._Granted("/tmp/gw.sock", frame, 4242, 7)
        monkeypatch.setitem(http_session._GRANTED, _TOKEN, record)

    return _grant


def _front_handle(*frames: JsonRpcMessage, recorder: _Recorder) -> AcpSessionHandle:
    handle = _handle(*frames, recorder=recorder)
    handle.stub_session_token = _TOKEN
    return handle


def is_front_connection_failure(error: object, token: str, server: str) -> bool:
    from kiro_crew.acp import mcp_reattempt

    return mcp_reattempt.is_front_connection_failure(error, token, server)


def is_passing_shortage(error: object, server: str) -> bool:
    from kiro_crew.acp import mcp_reattempt

    return mcp_reattempt.is_passing_shortage(error, _TOKEN, server)


@pytest.mark.parametrize("error", ["Error POSTing to endpoint: ", "Error POSTing to endpoint:"])
def test_the_fronts_empty_refusal_is_a_shortage_only_on_a_front_server(granted, error):
    granted("kirocrew-cron")
    assert is_passing_shortage(error, "kirocrew-cron") is True
    assert is_passing_shortage(error, "github") is False
    refused = error + '{"error": "unavailable"}'  # a server's own answer says why
    assert is_passing_shortage(refused, "kirocrew-cron") is False


@pytest.mark.parametrize(
    "error",
    [
        "MCP gateway at capacity for rf-echo uid=1: pool full (64 backends in use)",
        "spawn /opt/crew/.venv/bin/python EAGAIN",
        "spawn npx EMFILE",
        f"the MCP server 'rf-echo' is not started: {http_rule._REFUSALS[http_rule.PENDING]}",
    ],
)
def test_a_start_that_met_a_passing_shortage_qualifies_on_any_path(granted, error, monkeypatch):
    from kiro_crew.acp import mcp_reattempt

    granted()  # nothing on the front: the server runs as a stub or on its own
    assert is_passing_shortage(error, "github") is True
    monkeypatch.setattr(mcp_reattempt, "runtime_fabric_on", lambda: False)
    assert is_passing_shortage(error, "github") is False


@pytest.mark.parametrize(
    "error",
    [
        "MCP gateway at capacity for rf-echo uid=1: circuit breaker OPEN for server 'rf-echo'",
        "backend gone: exit rc=1",
        "backend gone: stdout EOF",
        "the MCP server 'rf-flood' did not start: backend gone: exit rc=1",
        "the MCP server is not accepting requests",
        "Connection closed",
    ],
)
def test_an_ended_start_is_a_shortage_only_for_a_server_that_connected_lately(
    granted, error, monkeypatch
):
    """A server not signed in or not installed ends the same way on every try."""
    from kiro_crew.acp import mcp_reattempt, mcp_start_history_fabric

    now = [1000.0]
    clock = SimpleNamespace(monotonic=lambda: now[0])
    monkeypatch.setattr(mcp_start_history_fabric, "time", clock)
    granted()
    assert is_passing_shortage(error, "github") is False
    assert is_passing_shortage(error, "kirocrew-core") is True, "Crew's own needs no sign-in"

    chat, other = _handle(), _handle()
    mcp_reattempt.note_start_status(chat, "github", "connected")
    assert is_passing_shortage(error, "github") is True
    now[0] += mcp_start_history_fabric.RECENT_SECS
    # A chat it is still up in repeats that in every frame; it is not a new connect.
    mcp_reattempt.note_start_status(chat, "github", "connected")
    assert is_passing_shortage(error, "github") is False, "its sign-in expired"
    mcp_reattempt.note_start_status(other, "github", "connected")
    assert is_passing_shortage(error, "github") is True, "it starts again"


@pytest.mark.parametrize(
    "error", ["spawn nosuchserver ENOENT", "Error: bad flag", "the server said Connection closed"]
)
def test_a_fault_of_the_server_itself_is_left_alone(granted, error):
    granted()
    assert is_passing_shortage(error, "github") is False


def test_fetch_failed_on_a_front_server_qualifies(granted):
    granted("kirocrew-cron")
    assert is_front_connection_failure(_FETCH_FAILED, _TOKEN, "kirocrew-cron") is True


@pytest.mark.parametrize(
    ("error", "token", "server"),
    [
        # Not the connection text, or only part of a longer message.
        ("terminated", _TOKEN, "kirocrew-cron"),
        ("socket hang up", _TOKEN, "kirocrew-cron"),
        ("read ECONNRESET", _TOKEN, "kirocrew-cron"),
        ("fetch failed: spawn ENOENT", _TOKEN, "kirocrew-cron"),
        (None, _TOKEN, "kirocrew-cron"),
        # The right text on a server this session was not granted on the front.
        (_FETCH_FAILED, _TOKEN, "kirocrew-core"),
        (_FETCH_FAILED, "", "kirocrew-cron"),
        (_FETCH_FAILED, "another-session", "kirocrew-cron"),
    ],
)
def test_anything_else_is_not_a_front_connection_failure(granted, error, token, server):
    granted("kirocrew-cron")
    assert is_front_connection_failure(error, token, server) is False


@pytest.mark.asyncio
async def test_a_front_server_whose_connection_closed_is_reattempted_once_and_starts(granted):
    granted("kirocrew-cron", "kirocrew-core")
    recorder = _Recorder()
    handle = _front_handle(
        _status(
            _entry("kirocrew-core", "connected"), _entry("kirocrew-cron", "failed", _FETCH_FAILED)
        ),
        _status(_entry("kirocrew-core", "connected"), _entry("kirocrew-cron", "connecting")),
        _status(_entry("kirocrew-core", "connected"), _entry("kirocrew-cron", "connected")),
        recorder=recorder,
    )

    await handle.wait_mcp_ready(("kirocrew-core", "kirocrew-cron"), 5.0)

    assert recorder.calls == [(_SID, "kirocrew-cron")]


@pytest.mark.asyncio
async def test_a_second_closed_connection_after_the_reattempt_fails_the_start(granted):
    granted("kirocrew-cron")
    recorder = _Recorder()
    handle = _front_handle(
        _status(_entry("kirocrew-cron", "failed", _FETCH_FAILED)),
        _status(_entry("kirocrew-cron", "connecting")),
        _status(_entry("kirocrew-cron", "failed", _FETCH_FAILED)),
        recorder=recorder,
    )

    with pytest.raises(AcpRuntimeError, match=r"kirocrew-cron: failed \(fetch failed\)"):
        await handle.wait_mcp_ready(("kirocrew-cron",), 5.0)

    assert recorder.calls == [(_SID, "kirocrew-cron")]


@pytest.mark.asyncio
async def test_a_server_reattempted_after_a_timeout_is_not_tried_again_on_a_closed_connection(
    granted,
):
    granted("kirocrew-cron")
    recorder = _Recorder()
    handle = _front_handle(
        _status(_entry("kirocrew-cron", "failed", _GATEWAY_DEADLINE)),
        _status(_entry("kirocrew-cron", "connecting")),
        _status(_entry("kirocrew-cron", "failed", _FETCH_FAILED)),
        recorder=recorder,
    )

    with pytest.raises(AcpRuntimeError, match="fetch failed"):
        await handle.wait_mcp_ready(("kirocrew-cron",), 5.0)

    assert recorder.calls == [(_SID, "kirocrew-cron")]


@pytest.mark.asyncio
async def test_a_timeout_on_a_front_server_is_still_reattempted_once(granted):
    granted("kirocrew-cron")
    recorder = _Recorder()
    handle = _front_handle(
        _status(_entry("kirocrew-cron", "failed", _KAS_CONNECT_TIMEOUT)),
        _status(_entry("kirocrew-cron", "connecting")),
        _status(_entry("kirocrew-cron", "connected")),
        recorder=recorder,
    )

    await handle.wait_mcp_ready(("kirocrew-cron",), 5.0)

    assert recorder.calls == [(_SID, "kirocrew-cron")]


@pytest.mark.asyncio
@pytest.mark.parametrize("error", ["terminated", "socket hang up", "spawn kirocrew ENOENT"])
async def test_another_failure_of_a_front_server_is_not_reattempted(granted, error):
    granted("kirocrew-cron")
    recorder = _Recorder()
    handle = _front_handle(
        _status(_entry("kirocrew-cron", "failed", error)),
        _status(_entry("kirocrew-cron", "connected")),
        recorder=recorder,
    )

    with pytest.raises(AcpRuntimeError, match="KAS managed MCP initialization failed"):
        await handle.wait_mcp_ready(("kirocrew-cron",), 5.0)

    assert recorder.calls == []


@pytest.mark.asyncio
async def test_fetch_failed_on_a_server_not_served_on_the_front_fails_the_start(granted):
    # Granted on the front, but not this server: it is a stub or the engine's own.
    granted("kirocrew-core")
    recorder = _Recorder()
    handle = _front_handle(
        _status(_entry("kirocrew-cron", "failed", _FETCH_FAILED)),
        _status(_entry("kirocrew-cron", "connected")),
        recorder=recorder,
    )

    with pytest.raises(AcpRuntimeError, match="fetch failed"):
        await handle.wait_mcp_ready(("kirocrew-cron",), 5.0)

    assert recorder.calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("error", "why"),
    [
        (_GATEWAY_DEADLINE, "timed out starting"),
        (_FETCH_FAILED, "lost its front connection starting"),
    ],
)
async def test_the_reattempt_log_line_names_the_rule_that_fired(granted, caplog, error, why):
    granted("kirocrew-cron")
    recorder = _Recorder()
    handle = _front_handle(
        _status(_entry("kirocrew-cron", "failed", error)),
        _status(_entry("kirocrew-cron", "connecting")),
        _status(_entry("kirocrew-cron", "connected")),
        recorder=recorder,
    )

    with caplog.at_level("INFO", logger="kiro_crew.acp.session_handle"):
        await handle.wait_mcp_ready(("kirocrew-cron",), 5.0)

    lines = [r.getMessage() for r in caplog.records if "re-attempting it once" in r.getMessage()]
    assert lines == [f"KAS managed MCP server kirocrew-cron on {_SID} {why}; re-attempting it once"]
