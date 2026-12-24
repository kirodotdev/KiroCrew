"""Re-attempt of an MCP server that failed to start for want of a credential or of time.

A stdio MCP server whose signer resolves credentials lazily fails its first
``initialize`` when the session starts before a credential exists, and the engine
never initializes it again. On KAS, Crew asks the engine to connect it again with
``_kiro/mcp/resetServer`` and ``startOAuth`` false, at a turn start, at most
``MAX_ATTEMPTS`` times per server per session. These tests pin which failures
qualify, the budget and its bound on names, and that a re-attempt never shares
the consent-URL slot with an OAuth sign-in. A server whose start ran out of time,
and one whose process exited, which KAS still lists connected while its calls fail
"Not connected", share the budget.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from named_cases_helpers import named_cases
from session_handle_helpers import bare_session_handle

from kiro_crew.acp import mcp_reattempt, mcp_start_history_fabric
from kiro_crew.acp.mcp_reattempt import MAX_ATTEMPTS, is_recoverable_auth_failure
from kiro_crew.acp.mcp_session_report import BUCKET_CAP, NAME_CAP
from kiro_crew.acp.runtime import AcpRuntime
from kiro_crew.acp.session_handle import AcpSessionHandle
from kiro_crew.acp.types import ACP_BACKEND_KAS, METHOD_KAS_MCP_STATUS, JsonRpcMessage
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

_NO_CREDS = "JSON-RPC error: -32603 No AWS credentials available"
#: KAS's own error for a server that did not answer ``initialize`` within its ``timeout``.
_START_TIMED_OUT = "MCP server 'aws' connection timed out after 20000ms"


# ── which failures qualify ────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "message",
    [
        _NO_CREDS,
        "UnauthorizedException: Unauthorized",
        "HTTP 401",
        "HTTP 403 Forbidden",
        "The security token included in the request is expired",
        "ExpiredToken: token has expired",
        "AccessDenied: access denied",
        "authentication required",
        "Unable to locate credentials",
        "NoCredentialsError: Unable to locate credentials",
        "botocore: the credentials have expired",
        "AWS credentials not found",
        "invalid credentials",
        "AccessDeniedException: Invalid token",
        "status code 403",
        "HTTP 403: Forbidden",
        "credentials.json not found",
        "credentials are missing",
        "error: credentials: not found",
        "credentials not found in native keychain",
    ],
)
def test_a_credential_failure_is_recoverable(message):
    assert is_recoverable_auth_failure(message) is True


@pytest.mark.parametrize(
    "message",
    [
        *named_cases(
            "test_any_other_failure_is_left_alone",
            "message",
            [
                None,
                "",
                "spawn uvx ENOENT",
                "Connection closed",
                "server exited with code 1",
                "listening on port 4013",
                "unknown author field",
                42,
            ],
        ),
        # A credential or auth word alone is not a credential failure: re-attempting
        # these spends the budget on a server a later credential cannot fix.
        *named_cases(
            "test_a_failure_that_only_mentions_a_credential_is_left_alone",
            "message",
            [
                "loaded credentials from profile default; server exited with code 1",
                "ModuleNotFoundError: No module named 'credentials_helper'",
                # A hyphen right after the word makes it part of a program name: a
                # missing credential helper is a start failure, not a missing credential.
                "sh: 1: vault-credentials-helper: not found",
                "spawn vault-credentials-helper: command not found",
                "/bin/sh: git-credential-manager: command not found",
                'error getting credentials - err: exec: "docker-credential-desktop": '
                "executable file not found in $PATH",
                "using credential_process from config, then spawn uvx ENOENT",
                "credentials ok; Connection closed",
                "ModuleNotFoundError: authentication module not found",
                "upstream answered with a forbidden content type",
                "parsed 403 rows, then exited with code 1",
                "listening on port 401",
            ],
        ),
    ],
)
def test_a_non_auth_failure_is_left_alone(message):
    assert is_recoverable_auth_failure(message) is False


# ── session handle: tracking and the budget ───────────────────────────────────


def _handle(begun: list, accept: bool = True) -> AcpSessionHandle:
    def begin(session_id, name):
        begun.append((session_id, name))
        return accept

    handle = bare_session_handle()
    handle._session_id = "s1"
    handle._runtime = SimpleNamespace(
        begin_mcp_reattempt=begin,
        begin_mcp_sign_in=lambda *_: False,
        reattempts_mcp_servers=True,
    )
    handle._mcp_sign_in_needed = set()
    handle._mcp_sign_in_completed = set()
    handle._mcp_sign_in_wanted = set()
    handle._mcp_sign_in_offered = set()
    handle._mcp_sign_in_dropped = 0
    handle._mcp_reattempt_waiting = set()
    handle._mcp_reattempt_counts = {}
    handle._mcp_reattempt_dropped = set()
    handle._mcp_reattempt_phase = {}
    handle._mcp_sign_in_kept_apart = set()
    handle._mcp_pre_registered = frozenset()
    handle._mcp_seen_starting = set()
    handle._mcp_sign_in_probes = {}
    handle._mcp_sign_in_probed = set()
    handle._mcp_sign_in_spent = set()
    handle._mcp_launches = {}
    handle._mcp_network_urls = {}
    handle._session_key = ""
    handle._oauth_emitted_servers = set()
    return handle


def _status(*servers, session_id="s1") -> JsonRpcMessage:
    return JsonRpcMessage(
        method=METHOD_KAS_MCP_STATUS,
        params={"sessionId": session_id, "servers": list(servers)},
    )


def _failed(name="aws", error=_NO_CREDS, **extra) -> dict:
    return {"name": name, "status": "failed", "errorMessage": error, **extra}


def test_a_credential_failure_is_re_attempted_at_most_the_budget():
    begun: list = []
    handle = _handle(begun)
    handle._note_mcp_sign_in_status(_status(_failed()), offer=False)
    assert handle._mcp_reattempt_waiting == {"aws"}
    for _ in range(MAX_ATTEMPTS + 2):
        handle._reattempt_failed_mcp_servers()
        handle._note_mcp_sign_in_status(_status(_failed()), offer=False)
    assert begun == [("s1", "aws")] * MAX_ATTEMPTS
    assert handle._mcp_reattempt_counts == {"aws": MAX_ATTEMPTS}


def test_a_start_that_ran_out_of_time_is_re_attempted_until_it_connects():
    begun: list = []
    handle = _handle(begun)
    handle._note_mcp_sign_in_status(_status(_failed(error=_START_TIMED_OUT)), offer=False)
    assert handle._mcp_reattempt_waiting == {"aws"}
    handle._reattempt_failed_mcp_servers()
    handle._note_mcp_sign_in_status(_status(_failed(error=_START_TIMED_OUT)), offer=False)
    handle._reattempt_failed_mcp_servers()
    assert begun == [("s1", "aws")] * 2
    handle._note_mcp_sign_in_status(_status({"name": "aws", "status": "connecting"}), offer=False)
    handle._note_mcp_sign_in_status(_status({"name": "aws", "status": "connected"}), offer=False)
    assert handle._mcp_reattempt_waiting == set()
    assert handle._mcp_sign_in_completed == {"aws"}
    handle._reattempt_failed_mcp_servers()
    assert begun == [("s1", "aws")] * 2


_FRONT_503 = "Error POSTing to endpoint: "


def _served_on_front(monkeypatch, *names: str) -> None:
    from kiro_crew.mcp_gateway import http_session

    monkeypatch.setattr(
        http_session, "served_on_front", lambda token, name: token == "tok" and name in names
    )


def test_a_server_the_front_could_not_open_is_connected_again_at_a_turn_start(
    monkeypatch, runtime_fabric_on
):
    """No descriptors left in gatewayd, or a daemon restarting: the engine keeps such a
    server ``failed`` for the session, so its chat had no tools of it long after."""
    _served_on_front(monkeypatch, "aws")
    begun: list = []
    handle = _handle(begun)
    handle.stub_session_token = "tok"
    handle._note_mcp_sign_in_status(_status({"name": "aws", "status": "connecting"}), offer=False)
    handle._note_mcp_sign_in_status(_status(_failed(error=_FRONT_503)), offer=False)
    assert handle._mcp_reattempt_waiting == {"aws"}
    handle._reattempt_failed_mcp_servers()
    assert begun == [("s1", "aws")]
    handle._note_mcp_sign_in_status(_status({"name": "aws", "status": "connected"}), offer=False)
    assert handle._mcp_reattempt_waiting == set()


@pytest.mark.parametrize("fabric", [True, False])
def test_the_same_text_from_a_server_of_its_own_is_not_re_attempted(monkeypatch, fabric):
    # On, the server is not on the front; off, there is no front.
    monkeypatch.setattr(mcp_reattempt, "runtime_fabric_on", lambda: fabric)
    _served_on_front(monkeypatch, *([] if fabric else ["aws"]))
    handle = _handle([])
    handle.stub_session_token = "tok"
    handle._note_mcp_sign_in_status(_status({"name": "aws", "status": "connecting"}), offer=False)
    handle._note_mcp_sign_in_status(_status(_failed(error=_FRONT_503)), offer=False)
    assert handle._mcp_reattempt_waiting == set()


def test_a_start_that_never_finishes_in_time_spends_only_the_budget():
    begun: list = []
    handle = _handle(begun)
    for _ in range(MAX_ATTEMPTS + 2):
        handle._note_mcp_sign_in_status(_status(_failed(error=_START_TIMED_OUT)), offer=False)
        handle._reattempt_failed_mcp_servers()
    assert begun == [("s1", "aws")] * MAX_ATTEMPTS


@pytest.fixture
def front_served(monkeypatch):
    """This session was granted ``aws`` and ``kirocrew-core`` on Crew's loopback front."""
    from kiro_crew.mcp_gateway import http_session

    frame = {"servers": {"aws": ["stub"], "kirocrew-core": ["stub"]}}
    record = http_session._Granted("/tmp/gw.sock", frame, 4242, 7)
    monkeypatch.setitem(http_session._GRANTED, "front-token", record)

    def handle(begun: list, accept: bool = True) -> AcpSessionHandle:
        made = _handle(begun, accept)
        made.stub_session_token = "front-token"
        return made

    return handle


def test_a_server_that_lost_the_front_is_connected_again_at_once(runtime_fabric_on, front_served):
    """A gatewayd restart closed the connect; the next one waits for the next gatewayd."""
    from kiro_crew.acp.mcp_session_report import McpSessionReport

    begun: list = []
    handle = front_served(begun)
    handle._mcp_report = McpSessionReport()
    handle._runtime._mcp_reattempts = {("s1", "aws"), ("s2", "kirocrew-core")}
    lost = _status(_failed(error="fetch failed"))
    handle._note_mcp_sign_in_status(lost, offer=False)
    under_way = handle._mcp_report.reconnecting
    assert under_way is not None and under_way("aws") and not under_way("kirocrew-core")
    handle._note_mcp_sign_in_status(lost, offer=False)  # the snapshot before the reset acts
    assert begun == [("s1", "aws")]
    handle._note_mcp_sign_in_status(_status({"name": "aws", "status": "connected"}), offer=False)
    handle._reattempt_failed_mcp_servers()
    assert begun == [("s1", "aws")]


def test_a_server_that_keeps_losing_the_front_spends_only_the_budget(
    runtime_fabric_on, front_served
):
    begun: list = []
    handle = front_served(begun)
    for _ in range(MAX_ATTEMPTS + 2):
        handle._note_mcp_sign_in_status(_status(_failed(error="fetch failed")), offer=False)
        handle._reattempt_failed_mcp_servers()
    assert begun == [("s1", "aws")] * MAX_ATTEMPTS


def test_a_refused_reset_of_a_lost_front_server_waits_for_the_next_turn(
    runtime_fabric_on, front_served
):
    begun: list = []
    handle = front_served(begun, accept=False)
    handle._note_mcp_sign_in_status(_status(_failed(error="fetch failed")), offer=False)
    assert handle._mcp_reattempt_waiting == {"aws"} and handle._mcp_reattempt_counts == {}


def test_crews_own_server_that_lost_the_front_is_left_to_the_readiness_barrier(
    runtime_fabric_on, front_served
):
    begun: list = []
    handle = front_served(begun)
    lost = _failed("kirocrew-core", error="fetch failed")
    handle._note_mcp_sign_in_status(_status(lost), offer=False)
    assert begun == [] and handle._mcp_reattempt_waiting == {"kirocrew-core"}


def test_off_a_fetch_failure_is_left_alone_as_on_main(monkeypatch, front_served):
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    begun: list = []
    handle = front_served(begun)
    handle._note_mcp_sign_in_status(_status({"name": "aws", "status": "connecting"}), offer=False)
    handle._note_mcp_sign_in_status(_status(_failed(error="fetch failed")), offer=False)
    assert begun == [] and handle._mcp_reattempt_waiting == set()


def test_a_refused_start_spends_no_attempt():
    begun: list = []
    handle = _handle(begun, accept=False)
    handle._note_mcp_sign_in_status(_status(_failed()), offer=False)
    for _ in range(MAX_ATTEMPTS + 1):
        handle._reattempt_failed_mcp_servers()
    assert len(begun) == MAX_ATTEMPTS + 1
    assert handle._mcp_reattempt_counts == {}


def test_a_non_credential_failure_is_never_re_attempted():
    # The engine lists a server it starts for this session ``connecting`` first.
    begun: list = []
    handle = _handle(begun)
    handle._note_mcp_sign_in_status(_status({"name": "aws", "status": "connecting"}), offer=False)
    handle._note_mcp_sign_in_status(_status(_failed(error="spawn uvx ENOENT")), offer=False)
    handle._reattempt_failed_mcp_servers()
    assert begun == [] and handle._mcp_reattempt_waiting == set()


def test_a_missing_credential_helper_program_is_never_re_attempted():
    begun: list = []
    handle = _handle(begun)
    error = "sh: 1: vault-credentials-helper: not found"
    handle._note_mcp_sign_in_status(_status({"name": "aws", "status": "connecting"}), offer=False)
    handle._note_mcp_sign_in_status(_status(_failed(error=error)), offer=False)
    for _ in range(MAX_ATTEMPTS):
        handle._reattempt_failed_mcp_servers()
    assert begun == [] and handle._mcp_reattempt_waiting == set()


def test_a_failure_kept_from_another_session_is_re_attempted():
    """A server whose first entry in this session is already ``failed`` is re-attempted.

    KAS keeps one binding per identical declaration and never starts a failed one
    again, and a launcher entry is the same declaration in every chat of its agent
    (``kas_env_launch.SHARED_SESSION``). So one failed start on a shared engine
    reaches every later chat as ``failed`` before this session ever saw it
    ``connecting`` (measured on the bundled 0.66.117 engine): nothing started it
    for this session, and its launch may start now.
    """
    begun: list = []
    handle = _handle(begun)
    handle._note_mcp_sign_in_status(
        _status(_failed(error="Connection closed"), {"name": "ok", "status": "connected"}),
        offer=False,
    )
    assert handle._mcp_reattempt_waiting == {"aws"}
    handle._reattempt_failed_mcp_servers()
    assert begun == [("s1", "aws")]
    handle._note_mcp_sign_in_status(_status({"name": "aws", "status": "connecting"}), offer=False)
    handle._note_mcp_sign_in_status(_status({"name": "aws", "status": "connected"}), offer=False)
    assert handle._mcp_reattempt_waiting == set()
    assert handle._mcp_sign_in_completed == {"aws"}


def test_a_kept_failure_past_a_full_set_of_names_seen_starting_is_counted_and_logged(caplog):
    begun: list = []
    handle = _handle(begun)
    started = [{"name": f"s{i}", "status": "connected"} for i in range(BUCKET_CAP)]
    handle._note_mcp_sign_in_status(_status(*started), offer=False)
    with caplog.at_level("WARNING", logger="kiro_crew.acp.session_handle"):
        for _ in range(2):
            handle._note_mcp_sign_in_status(
                _status(*started, _failed(error="unknown option --stdoi")), offer=False
            )
    assert handle._mcp_reattempt_waiting == set()
    assert handle._mcp_sign_in_dropped == 1
    warnings = [r for r in caplog.records if "skipped 1 status entry" in r.getMessage()]
    assert len(warnings) == 1


def test_an_oauth_failure_goes_to_the_sign_in_not_the_re_attempt():
    begun: list = []
    handle = _handle(begun)
    handle._note_mcp_sign_in_status(
        _status(_failed(error="Unauthorized", failedAuthorization=True)), offer=False
    )
    handle._reattempt_failed_mcp_servers()
    assert begun == []
    assert handle._mcp_sign_in_needed == {"aws"}
    assert handle._mcp_reattempt_waiting == set()


def test_a_healthy_session_starts_nothing():
    begun: list = []
    handle = _handle(begun)
    handle._note_mcp_sign_in_status(_status({"name": "aws", "status": "connected"}), offer=False)
    handle._reattempt_failed_mcp_servers()
    assert begun == [] and handle._mcp_reattempt_waiting == set()


def test_a_re_attempted_server_that_connects_completes():
    begun: list = []
    handle = _handle(begun)
    handle._note_mcp_sign_in_status(_status(_failed()), offer=False)
    handle._reattempt_failed_mcp_servers()
    handle._note_mcp_sign_in_status(_status({"name": "aws", "status": "connected"}), offer=False)
    assert handle._mcp_reattempt_waiting == set()
    assert handle._mcp_sign_in_completed == {"aws"}


def test_a_server_never_re_attempted_completes_nothing_when_it_connects():
    handle = _handle([])
    handle._note_mcp_sign_in_status(_status(_failed()), offer=False)
    handle._note_mcp_sign_in_status(_status({"name": "aws", "status": "connected"}), offer=False)
    assert handle._mcp_sign_in_completed == set()


def test_a_server_that_leaves_the_snapshot_stops_waiting():
    begun: list = []
    handle = _handle(begun)
    handle._note_mcp_sign_in_status(_status(_failed()), offer=False)
    handle._note_mcp_sign_in_status(_status(), offer=False)
    handle._reattempt_failed_mcp_servers()
    assert begun == [] and handle._mcp_reattempt_waiting == set()


def test_another_sessions_failure_is_ignored():
    begun: list = []
    handle = _handle(begun)
    handle._note_mcp_sign_in_status(_status(_failed(), session_id="s2"), offer=False)
    handle._reattempt_failed_mcp_servers()
    assert begun == []


# ── session handle: the bound on names ────────────────────────────────────────


def test_no_more_than_the_cap_of_servers_is_ever_counted():
    begun: list = []
    handle = _handle(begun)
    handle._mcp_reattempt_counts = {f"done{i}": MAX_ATTEMPTS for i in range(BUCKET_CAP)}
    handle._mcp_reattempt_waiting = {"aws", "done0"}
    handle._reattempt_failed_mcp_servers()
    assert begun == []
    assert len(handle._mcp_reattempt_counts) == BUCKET_CAP


def test_a_server_already_counted_keeps_its_budget_at_the_cap():
    begun: list = []
    handle = _handle(begun)
    handle._mcp_reattempt_counts = {f"done{i}": MAX_ATTEMPTS for i in range(BUCKET_CAP - 1)}
    handle._mcp_reattempt_counts["aws"] = 1
    handle._mcp_reattempt_waiting = {"aws"}
    handle._reattempt_failed_mcp_servers()
    assert begun == [("s1", "aws")]
    assert handle._mcp_reattempt_counts["aws"] == 2


# ── runtime: the reset and the consent-URL slot ───────────────────────────────


def _runtime() -> AcpRuntime:
    runtime = AcpRuntime(acp_backend=ACP_BACKEND_KAS)
    runtime._session_queues["s1"] = asyncio.Queue()
    return runtime


@pytest.mark.asyncio
async def test_the_re_attempt_sends_a_reset_without_oauth(monkeypatch):
    runtime = _runtime()
    sent: list = []

    async def send_and_await(method, params, timeout=0):
        sent.append((method, params))
        return {}

    monkeypatch.setattr(runtime, "_send_and_await", send_and_await)
    assert runtime.begin_mcp_reattempt("s1", "aws") is True
    await asyncio.gather(*runtime._answer_tasks)
    assert sent == [
        (
            "_kiro/mcp/resetServer",
            {"sessionId": "s1", "serverName": "aws", "startOAuth": False},
        )
    ]
    assert runtime._mcp_reattempts == set()


@pytest.mark.asyncio
async def test_the_re_attempt_holds_the_slot_for_a_short_bound(monkeypatch):
    runtime = _runtime()
    timeouts: list = []

    async def send_and_await(method, params, timeout=0):
        timeouts.append(timeout)
        return {}

    monkeypatch.setattr(runtime, "_send_and_await", send_and_await)
    assert runtime.begin_mcp_reattempt("s1", "aws") is True
    await asyncio.gather(*runtime._answer_tasks)
    assert timeouts and timeouts[0] <= 90.0


@pytest.mark.asyncio
async def test_a_re_attempt_and_a_sign_in_never_overlap(monkeypatch):
    runtime = _runtime()
    gate = asyncio.Event()

    async def send_and_await(method, params, timeout=0):
        await gate.wait()
        return {}

    monkeypatch.setattr(runtime, "_send_and_await", send_and_await)
    assert runtime.begin_mcp_reattempt("s1", "aws") is True
    assert runtime.begin_mcp_reattempt("s1", "aws") is False  # same server, unanswered
    assert runtime.begin_mcp_sign_in("s1", "remote") is False  # its URL would be misread
    gate.set()
    await asyncio.gather(*runtime._answer_tasks)
    gate.clear()
    assert runtime.begin_mcp_sign_in("s1", "remote") is True
    assert runtime.begin_mcp_reattempt("s1", "aws") is False  # the slot is held
    gate.set()
    await asyncio.gather(*runtime._answer_tasks)


@pytest.mark.asyncio
async def test_a_failed_reset_frees_the_server_for_a_later_turn(monkeypatch):
    runtime = _runtime()
    monkeypatch.setattr(runtime, "_send_and_await", AsyncMock(side_effect=TimeoutError()))
    assert runtime.begin_mcp_reattempt("s1", "aws") is True
    await asyncio.gather(*runtime._answer_tasks)
    assert runtime._mcp_reattempts == set()


def test_a_host_without_the_reset_starts_nothing():
    runtime = AcpRuntime()
    runtime._session_queues["s1"] = asyncio.Queue()
    assert runtime.begin_mcp_reattempt("s1", "aws") is False


def test_an_unregistered_session_starts_nothing():
    runtime = _runtime()
    assert runtime.begin_mcp_reattempt("gone", "aws") is False


# ── session handle: the turn start ────────────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [_NO_CREDS, _START_TIMED_OUT], ids=["credential", "timed_out"])
async def test_the_turn_start_re_attempts_a_waiting_server(error):
    runtime = AcpRuntime(acp_backend=ACP_BACKEND_KAS)
    runtime._initialized = True
    queue: asyncio.Queue = asyncio.Queue()
    runtime._session_queues["s1"] = queue
    begun: list = []

    class _Written(Exception):
        """Raised by the prompt write: the turn start has run by then."""

    runtime.send_request = AsyncMock(side_effect=_Written())
    runtime.begin_mcp_sign_in = lambda *_: False
    runtime.begin_mcp_reattempt = lambda sid, name: begun.append((sid, name)) or True
    handle = AcpSessionHandle("s1", queue, runtime)
    queue.put_nowait(_status(_failed(error=error)))  # read by the pre-turn drain
    with pytest.raises(_Written):
        async for _event in handle.prompt("hi", timeout=5):
            pass
    assert begun == [("s1", "aws")]
    assert handle._mcp_reattempt_counts == {"aws": 1}


def _kas_call_failed(message: str) -> JsonRpcMessage:
    """A KAS MCP call's failed result, shaped as the engine's tool runner writes it."""
    return JsonRpcMessage(
        method="session/update",
        params={
            "sessionId": "s1",
            "update": {
                "sessionUpdate": "tool_call_update",
                "toolCallId": "call-1",
                "status": "failed",
                "title": "@other/list_windows",
                "rawOutput": {"response": "Not connected", "message": message},
                "content": [{"type": "content", "content": {"type": "text", "text": message}}],
                "_meta": {"kiro": {"serverName": "xcode", "toolOrigin": "default"}},
            },
        },
    )


@pytest.mark.asyncio
async def test_a_server_whose_process_exited_is_reset_at_the_next_turn_within_the_budget():
    runtime = AcpRuntime(acp_backend=ACP_BACKEND_KAS)
    runtime._initialized = True
    queue: asyncio.Queue = asyncio.Queue()
    runtime._session_queues["s1"] = queue
    begun: list = []

    class _Written(Exception):
        """Raised by the prompt write: the turn start has run by then."""

    runtime.send_request = AsyncMock(side_effect=_Written())
    runtime.begin_mcp_sign_in = lambda *_: False
    runtime.begin_mcp_reattempt = lambda sid, name: begun.append((sid, name)) or True
    handle = AcpSessionHandle("s1", queue, runtime)
    connected = _status({"name": "xcode", "status": "connected"})
    handle._note_mcp_sign_in_status(connected, offer=False)
    # A healthy server's own error result with the same text leaves no mark.
    handle._handle_update(_kas_call_failed("MCP tool error: Not connected"))
    assert handle._mcp_reattempt_waiting == set()
    # The process exited: the engine sends no status frame, and still lists it connected.
    handle._handle_update(_kas_call_failed("MCP tool call failed: Not connected"))
    queue.put_nowait(connected)  # read by the pre-turn drain
    with pytest.raises(_Written):
        async for _event in handle.prompt("hi", timeout=FALLBACK_TIMEOUT_SECS):
            pass
    assert begun == [("s1", "xcode")]
    handle._note_mcp_sign_in_status(_status({"name": "xcode", "status": "connecting"}), offer=False)
    handle._note_mcp_sign_in_status(connected, offer=False)
    assert handle._mcp_sign_in_completed == {"xcode"}
    handle._reattempt_failed_mcp_servers()
    assert begun == [("s1", "xcode")]
    for _ in range(MAX_ATTEMPTS + 1):
        handle._handle_update(_kas_call_failed("MCP tool call failed: Not connected"))
        handle._reattempt_failed_mcp_servers()
    assert begun == [("s1", "xcode")] * MAX_ATTEMPTS


# ── session handle: the restart hint waits for the budget ─────────────────────


def test_the_report_names_the_server_for_a_new_session_only_once_the_budget_is_spent():
    from kiro_crew.acp.mcp_session_report import McpSessionReport

    handle = _handle([])
    handle._mcp_report = McpSessionReport()
    frame = _status(_failed())
    handle._note_mcp_sign_in_status(frame, offer=False)
    handle._mcp_report.record_frame(frame, owned=True)
    assert handle._mcp_report.restart_to_load() == []
    for _ in range(MAX_ATTEMPTS):
        handle._reattempt_failed_mcp_servers()
    assert handle._mcp_report.restart_to_load() == ["aws"]


def test_a_host_without_the_reset_names_the_server_at_once():
    from kiro_crew.acp.mcp_session_report import McpSessionReport

    handle = _handle([])
    handle._runtime = SimpleNamespace(begin_mcp_sign_in=lambda *_: False)
    handle._mcp_report = McpSessionReport()
    frame = _status(_failed())
    handle._note_mcp_sign_in_status(frame, offer=False)
    handle._mcp_report.record_frame(frame, owned=True)
    assert handle._mcp_report.restart_to_load() == ["aws"]


def test_a_kiro_cli_session_names_a_credential_failure_for_a_new_session():
    from kiro_crew.acp.mcp_session_report import McpSessionReport

    runtime = AcpRuntime()  # kiro-cli: no per-server reset
    runtime._session_queues["s1"] = asyncio.Queue()
    assert runtime.reattempts_mcp_servers is False
    handle = _handle([])
    handle._runtime = runtime
    handle._mcp_report = McpSessionReport()
    frame = _status(_failed())
    handle._note_mcp_sign_in_status(frame, offer=False)
    handle._mcp_report.record_frame(frame, owned=True)
    handle._reattempt_failed_mcp_servers()
    assert handle._mcp_reattempt_counts == {}
    assert handle._mcp_report.restart_to_load() == ["aws"]


def test_a_kas_runtime_reattempts():
    assert _runtime().reattempts_mcp_servers is True


@pytest.mark.parametrize(
    ("entry", "kept"),
    [
        pytest.param({"clientId": "c1"}, True, id="top-level"),
        pytest.param({"oauth": {"clientId": "c1"}}, True, id="oauth-block"),
        pytest.param({"clientId": "", "oauth": {"clientId": "c1"}}, True, id="empty-beside-block"),
        pytest.param({"clientId": "  ", "oauth": {}}, False, id="blank"),
        pytest.param({"url": "https://notes.example.edu/mcp"}, False, id="none"),
    ],
)
def test_a_server_whose_entry_names_a_client_id_is_pre_registered(entry, kept):
    from kiro_crew.acp.mcp_reattempt import mcp_pre_registered

    wire = [{"name": "notes", "type": "http", **entry}]
    expected = frozenset({"notes"}) if kept else frozenset()
    assert mcp_pre_registered({"mcpServers": {"notes": entry}}, [], {"notes"}) == expected
    assert mcp_pre_registered(None, wire, {"notes"}) == expected


def test_the_pre_registered_names_keep_the_roster_bounds():
    """Only a name ``mcp_network_urls`` admitted is kept: no other can be probed or taken."""
    entry = {"type": "http", "oauth": {"clientId": "c1"}}
    long_name = "n" * (NAME_CAP + 1)
    names = [*(f"notes-{index}" for index in range(BUCKET_CAP + 1)), long_name]
    wire = [
        {"name": name, "url": f"https://{index}.example.edu/mcp", **entry}
        for index, name in enumerate(names)
    ]
    handle = bare_session_handle()
    handle.record_mcp_launches(None, wire)

    assert handle._mcp_pre_registered <= handle._mcp_network_servers
    assert len(handle._mcp_pre_registered) <= BUCKET_CAP
    assert long_name not in handle._mcp_pre_registered
    # Every admitted one names a client id, so every one is still kept.
    assert handle._mcp_pre_registered == handle._mcp_network_servers


def _fail_again(handle: AcpSessionHandle, error: str) -> None:
    """The engine acts on the re-attempt, and its connect fails with *error*."""
    handle._note_mcp_sign_in_status(_status({"name": "aws", "status": "connecting"}), offer=False)
    handle._note_mcp_sign_in_status(_status(_failed(error=error)), offer=False)


@pytest.fixture
def shortage_clock(monkeypatch):
    now = [1000.0]
    clock = SimpleNamespace(monotonic=lambda: now[0])
    monkeypatch.setattr(mcp_reattempt, "time", clock)
    monkeypatch.setattr(mcp_start_history_fabric, "time", clock)
    return now


def _connected_before(server: str) -> None:
    """*server* came up in another chat of this gateway, so its failure may pass."""
    mcp_reattempt.note_start_status(_handle([]), server, "connected")


def test_a_shortage_longer_than_the_budget_does_not_lose_the_server(
    runtime_fabric_on, shortage_clock
):
    """13 of 64 chats spent all three tries inside one process shortage."""
    _connected_before("aws")
    begun: list = []
    handle = _handle(begun)
    _fail_again(handle, "backend gone: exit rc=1")
    for _ in range(MAX_ATTEMPTS + 2):
        handle._reattempt_failed_mcp_servers()
        _fail_again(handle, "backend gone: exit rc=1")
        sent = len(begun)
        handle._reattempt_failed_mcp_servers()  # the next message, inside the wait
        assert len(begun) == sent
        shortage_clock[0] += 120.0
    assert len(begun) == MAX_ATTEMPTS + 2
    handle._reattempt_failed_mcp_servers()
    handle._note_mcp_sign_in_status(_status({"name": "aws", "status": "connected"}), offer=False)
    assert handle._mcp_reattempt_waiting == set()


def test_a_server_that_never_recovers_from_its_shortage_stops_being_tried(
    runtime_fabric_on, shortage_clock
):
    full = "MCP gateway at capacity for aws: pool full"
    begun: list = []
    handle = _handle(begun)
    _fail_again(handle, full)
    for _ in range(40):
        handle._reattempt_failed_mcp_servers()
        _fail_again(handle, full)
        shortage_clock[0] += 120.0
    assert len(begun) == mcp_reattempt.SHORTAGE_TRIES + MAX_ATTEMPTS


def test_a_server_that_never_connected_is_not_tried_again(runtime_fabric_on, shortage_clock):
    """Seven servers not signed in made each chat's second message 5 s slower."""
    begun: list = []
    handle = _handle(begun)
    _fail_again(handle, "backend gone: exit rc=1")
    for _ in range(3):
        handle._reattempt_failed_mcp_servers()
        shortage_clock[0] += 120.0
    assert begun == []


def test_off_nothing_is_given_back(monkeypatch, shortage_clock):
    monkeypatch.setattr(mcp_reattempt, "runtime_fabric_on", lambda: False)
    begun: list = []
    handle = _handle(begun)
    timed_out = "connection timed out after 60000ms"
    _fail_again(handle, timed_out)
    for _ in range(MAX_ATTEMPTS + 2):
        handle._reattempt_failed_mcp_servers()
        _fail_again(handle, "backend gone: exit rc=1")
        shortage_clock[0] += 120.0
    assert len(begun) == MAX_ATTEMPTS


def test_a_first_try_given_back_frees_its_place_in_a_full_table(runtime_fabric_on, shortage_clock):
    """A zero kept in the table of 64 names was refused the place it held, on every turn."""
    handle = _handle([])
    _connected_before("cal")
    handle._mcp_reattempt_counts["cal"] = 1
    mcp_reattempt.note_shortage(handle, "cal", "Connection closed")
    assert mcp_reattempt.shortage_holds(handle, "cal")
    assert handle._mcp_reattempt_counts == {}
