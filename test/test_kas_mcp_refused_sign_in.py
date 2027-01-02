"""A saved MCP sign-in the OAuth server stopped honouring, on the KAS backend.

KAS drops a remote MCP server's saved tokens, and reports ``failedAuthorization``,
only when the token endpoint refuses a refresh with ``invalid_grant``,
``invalid_client`` or ``unauthorized_client``. Any other refusal keeps the tokens
and reports the server ``failed`` without ``failedAuthorization``, so nothing
tracked it for a sign-in and a chat message naming it started none.

The error texts below use the shapes a KAS 3.2.1 engine reported against a local
OAuth server, with transient HTTP statuses added to exercise their classification.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from session_handle_helpers import bare_session_handle

from kiro_crew.acp.mcp_reattempt import MCP_NOT_CONNECTED, is_refused_sign_in
from kiro_crew.acp.mcp_session_report import McpSessionReport
from kiro_crew.acp.session_handle import BUCKET_CAP, AcpSessionHandle
from kiro_crew.acp.types import METHOD_KAS_MCP_STATUS, JsonRpcMessage
from kiro_crew.testing.wait import finished

_KEPT = " The sign-in is kept; retry the server when the token endpoint answers again."
_REFUSED_400 = "Sign-in for notes could not be refreshed (token endpoint answered 400)." + _KEPT
_REFUSED_401 = "Sign-in for notes could not be refreshed (token endpoint answered 401)." + _KEPT
_REFUSED_403 = "Sign-in for notes could not be refreshed (token endpoint answered 403)." + _KEPT
_TIMEOUT_408 = "Sign-in for notes could not be refreshed (token endpoint answered 408)." + _KEPT
_TOO_EARLY_425 = "Sign-in for notes could not be refreshed (token endpoint answered 425)." + _KEPT
_THROTTLED_429 = "Sign-in for notes could not be refreshed (token endpoint answered 429)." + _KEPT
_SERVER_ERROR = (
    "Sign-in for notes could not be refreshed (token endpoint answered 500 server_error)." + _KEPT
)
_UNREACHABLE = (
    "Sign-in for notes could not be refreshed (token endpoint could not be reached)." + _KEPT
)


@pytest.mark.parametrize(
    "message",
    [
        _REFUSED_400,
        _REFUSED_401,
        _REFUSED_403,
        "invalid_token",
        "unknown_error",
        "access_denied",
    ],
)
def test_a_refusal_from_the_token_endpoint_reads_as_a_refused_sign_in(message):
    assert is_refused_sign_in(message) is True


@pytest.mark.parametrize(
    "message",
    [
        # A later attempt can succeed with the same tokens, and a sign-in reset
        # would throw them away.
        _TIMEOUT_408,
        _TOO_EARLY_425,
        _THROTTLED_429,
        _SERVER_ERROR,
        _UNREACHABLE,
        "Sign-in for notes could not be refreshed (token endpoint answered 503).",
        # The engine names an error code here only for one it reads as passing.
        "Sign-in for notes could not be refreshed (token endpoint answered 400 server_error).",
        "server_error",
        "temporarily_unavailable",
        # Not an OAuth answer at all.
        "MCP server 'notes' connection timed out after 60000ms",
        "SSE error: Non-200 status code (405)",
        "spawn ENOENT",
        "fetch failed",
        "Unauthorized",
        "",
        None,
        401,
    ],
)
def test_any_other_failure_does_not(message):
    assert is_refused_sign_in(message) is False


class _Runtime(SimpleNamespace):
    """A stand-in runtime that, as the real one, can key a weak table."""

    __hash__ = object.__hash__  # type: ignore[assignment]


def _handle(begun: list) -> AcpSessionHandle:
    def begin(session_id, name):
        begun.append((session_id, name))
        return True

    handle = bare_session_handle()
    handle._session_id = "s1"
    handle._runtime = _Runtime(begin_mcp_sign_in=begin)
    handle._mcp_sign_in_needed = set()
    handle._mcp_sign_in_wanted = set()
    handle._mcp_sign_in_ask = ""
    handle._mcp_sign_in_asked = set()
    handle._mcp_sign_in_completed = set()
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


def _status(error: str, status: str = "failed") -> JsonRpcMessage:
    server = {"name": "notes", "status": status, "failedAuthorization": False}
    if error:
        server["errorMessage"] = error
    return JsonRpcMessage(
        method=METHOD_KAS_MCP_STATUS, params={"sessionId": "s1", "servers": [server]}
    )


@pytest.mark.parametrize(
    "error", [_REFUSED_400, _REFUSED_401, _REFUSED_403, "invalid_token", "unknown_error"]
)
def test_a_refused_saved_sign_in_is_tracked_and_naming_the_server_starts_one(error):
    begun: list = []
    handle = _handle(begun)
    handle._note_mcp_sign_in_status(_status(error), offer=True)
    assert handle._mcp_sign_in_needed == {"notes"}
    # Being tracked starts nothing: the user asks by naming the server.
    assert begun == []
    assert handle._mcp_reattempt_waiting == set()
    handle.want_mcp_sign_in_named("please sign in to notes")
    handle._offer_mcp_sign_in()
    assert begun == [("s1", "notes")]


@pytest.mark.parametrize(
    "error",
    [_TIMEOUT_408, _TOO_EARLY_425, _THROTTLED_429, _SERVER_ERROR, _UNREACHABLE, "spawn ENOENT"],
)
def test_a_failure_a_retry_can_cure_is_not_offered_a_sign_in(error):
    begun: list = []
    handle = _handle(begun)
    handle._note_mcp_sign_in_status(_status(error), offer=True)
    handle.want_mcp_sign_in_named("please sign in to notes")
    handle._offer_mcp_sign_in()
    assert handle._mcp_sign_in_needed == set()
    assert begun == []


def test_a_refused_server_that_connects_again_is_no_longer_tracked():
    handle = _handle([])
    handle._note_mcp_sign_in_status(_status(_REFUSED_401), offer=False)
    handle._note_mcp_sign_in_status(_status("", status="connected"), offer=False)
    assert handle._mcp_sign_in_needed == set()


@pytest.mark.parametrize("error", [_REFUSED_400, _REFUSED_401, _REFUSED_403])
def test_the_session_report_lists_a_refused_sign_in_as_waiting_for_sign_in(error):
    report = McpSessionReport()
    assert report.record_frame(_status(error), owned=True)
    payload = report.payload()
    assert payload["awaiting_auth"] == ["notes"]
    assert payload["failed"] == []
    assert payload["restart_to_load"] == []


@pytest.mark.parametrize("error", [_TIMEOUT_408, _TOO_EARLY_425, _THROTTLED_429, _SERVER_ERROR])
def test_the_session_report_keeps_a_curable_failure_as_failed(error):
    report = McpSessionReport()
    assert report.record_frame(_status(error), owned=True)
    payload = report.payload()
    assert payload["awaiting_auth"] == []
    assert payload["failed"] == ["notes"]


_NOTES_URL = "https://notes.example.edu/mcp"
#: How KAS reports a server whose saved sign-in's refresh never answered.
_HUNG_REFRESH = "MCP server 'notes' connection timed out after 300000ms"


def _hung_refresh_handle(monkeypatch, answer: str, begun: list, reattempted: list, gate=None):
    """A KAS handle mid-turn whose ``notes`` failed on a hung refresh; its probe answers *answer*.

    *gate* is ``(entered, release)``: the probe sets ``entered``, then waits for ``release``.
    """
    from kiro_crew import mcp_discovery, mcp_grant_kas
    from kiro_crew.connections import crew_oauth_proxy

    async def probe_server(server):
        if gate is not None:
            gate[0].set()
            await gate[1].wait()
        server.status = answer
        return server

    async def kas_grant_observed(url):
        # The saved sign-in that stopped working is still in the vault.
        return True

    rows = [mcp_discovery.McpServerInfo(name="notes", url=_NOTES_URL)]
    monkeypatch.setattr(mcp_discovery, "list_servers", lambda: rows)
    monkeypatch.setattr(mcp_discovery, "probe_server", probe_server)
    monkeypatch.setattr(mcp_grant_kas, "kas_grant_observed", kas_grant_observed)
    monkeypatch.setattr(crew_oauth_proxy, "is_connection_server", lambda *_: False)
    handle = _handle(begun)
    handle._mcp_network_urls = {"notes": _NOTES_URL}
    handle._runtime.begin_mcp_reattempt = lambda _sid, name: reattempted.append(name) or True
    handle._runtime.reattempts_mcp_servers = True
    handle._runtime.is_alive = lambda: True
    handle._turn_done = asyncio.Event()
    handle._cancelled = False
    handle._mcp_report = McpSessionReport()
    handle._mcp_report.begin_session([])
    handle._mcp_report.record_frame(_status(_HUNG_REFRESH), owned=True)
    handle._note_mcp_sign_in_status(_status(_HUNG_REFRESH), offer=False)
    return handle


def _a_turn_start(handle, ask: str = "") -> None:
    """What ``_run_turn`` does at a turn start: match the ask, offer, then re-attempt."""
    if ask:
        handle.want_mcp_sign_in_named(ask)
    handle._match_mcp_sign_in_ask()
    handle._offer_mcp_sign_in()
    handle._reattempt_failed_mcp_servers()


@pytest.mark.parametrize(
    ("ask", "answer", "signs_in"),
    [
        pytest.param("Sign in to notes", "needs_auth", True, id="named-oauth"),
        pytest.param("what is on my list?", "needs_auth", False, id="not-named"),
        pytest.param("Sign in to notes", "ok", False, id="named-no-oauth"),
    ],
)
@pytest.mark.asyncio
async def test_naming_a_server_whose_saved_sign_in_hangs_starts_a_fresh_one(
    monkeypatch, ask, answer, signs_in
):
    begun: list = []
    reattempted: list = []
    handle = _hung_refresh_handle(monkeypatch, answer, begun, reattempted)
    await finished(asyncio.gather(*handle._mcp_sign_in_probes.values()), "the sign-in probe")
    # The probe's answer alone starts nothing and keeps the re-attempts.
    assert begun == []
    assert handle._mcp_reattempt_waiting == {"notes"}
    # A turn whose message does not name it re-attempts it with the saved
    # tokens, and the refresh hangs again.
    _a_turn_start(handle)
    handle._note_mcp_sign_in_status(_status("", status="connecting"), offer=False)
    handle._note_mcp_sign_in_status(_status(_HUNG_REFRESH), offer=False)
    assert (begun, reattempted) == ([], ["notes"])
    # The next turn start: the ask is matched and offered before the re-attempts run.
    _a_turn_start(handle, ask)

    assert begun == ([("s1", "notes")] if signs_in else [])
    assert reattempted == (["notes"] if signs_in else ["notes", "notes"])
    assert handle._mcp_report.payload()["awaiting_auth"] == (["notes"] if signs_in else [])


_PRE_REGISTERED = {"url": _NOTES_URL, "oauth": {"clientId": "crew-notes"}}


@pytest.mark.parametrize(
    ("spec", "wire"),
    [
        pytest.param({"mcpServers": {"notes": _PRE_REGISTERED}}, [], id="spec"),
        pytest.param(None, [{"name": "notes", "type": "http", **_PRE_REGISTERED}], id="wire"),
    ],
)
@pytest.mark.asyncio
async def test_naming_a_pre_registered_server_whose_sign_in_hangs_keeps_its_re_attempts(
    monkeypatch, spec, wire
):
    """The engine may key such a client's tokens by its client secret too.

    A sign-in's hold names only the url's entries, so its reset would delete the
    secret-keyed ones from the vault every chat reads: the server keeps its
    ``startOAuth: false`` re-attempts instead.
    """
    begun: list = []
    reattempted: list = []
    kept_apart: list = []
    handle = _hung_refresh_handle(monkeypatch, "needs_auth", begun, reattempted)
    handle.record_mcp_launches(spec, wire)
    handle._runtime._mcp_secret_server = SimpleNamespace(keep_apart=kept_apart.append)
    await finished(asyncio.gather(*handle._mcp_sign_in_probes.values()), "the sign-in probe")
    _a_turn_start(handle)
    handle._note_mcp_sign_in_status(_status("", status="connecting"), offer=False)
    handle._note_mcp_sign_in_status(_status(_HUNG_REFRESH), offer=False)
    _a_turn_start(handle, "Sign in to notes")

    assert handle._mcp_pre_registered == {"notes"}
    assert (begun, kept_apart) == ([], [])
    assert reattempted == ["notes", "notes"]
    assert handle._mcp_reattempt_waiting == {"notes"}
    assert handle._mcp_report.payload()["awaiting_auth"] == []


@pytest.mark.asyncio
async def test_a_taken_servers_sign_in_leaves_the_saved_sign_in_in_the_vault(monkeypatch, tmp_path):
    """The message may only mention the server: its reset must not drop what every chat reads."""
    from kiro_crew import mcp_grant_kas
    from kiro_crew.acp import kas_secret_storage as kss

    names = mcp_grant_kas.kas_saved_sign_in_names(_NOTES_URL)
    vault = kss.McpGrantStore(tmp_path)
    for name in names:
        await vault.store(name, "{}")
    saved = {name: vault.get(name) for name in names}
    begun: list = []
    handle = _hung_refresh_handle(monkeypatch, "needs_auth", begun, [])
    secrets = kss.SecretStorageServer(vault)
    handle._runtime._mcp_secret_server = secrets
    await finished(asyncio.gather(*handle._mcp_sign_in_probes.values()), "the sign-in probe")
    _a_turn_start(handle)
    handle._note_mcp_sign_in_status(_status("", status="connecting"), offer=False)
    handle._note_mcp_sign_in_status(_status(_HUNG_REFRESH), offer=False)
    _a_turn_start(handle, "Don't sign in to notes")
    assert begun == [("s1", "notes")]

    # The engine's startOAuth reset deletes every credential first.
    for name in names:
        await secrets.answer(kss.METHOD_SECRET_DELETE, {"key": name})
    assert {name: vault.get(name) for name in names} == saved


@pytest.mark.asyncio
async def test_naming_a_server_after_its_first_start_timeout_re_attempts_it(monkeypatch):
    """A first start timeout may be a vendor that hung once: its saved sign-in may work again.

    A fresh sign-in would drop it for every KAS chat, so the first message naming
    the server gets the ``startOAuth: false`` re-attempt, never the sign-in.
    """
    begun: list = []
    reattempted: list = []
    handle = _hung_refresh_handle(monkeypatch, "needs_auth", begun, reattempted)
    await finished(asyncio.gather(*handle._mcp_sign_in_probes.values()), "the sign-in probe")
    _a_turn_start(handle, "check my notes")

    assert begun == []
    assert reattempted == ["notes"]
    assert handle._mcp_reattempt_waiting == {"notes"}
    assert handle._mcp_report.payload()["awaiting_auth"] == []


@pytest.mark.asyncio
async def test_a_first_failure_named_while_its_probe_runs_is_re_attempted(monkeypatch):
    """Its probe answers after its re-attempt was sent: the answer waits for that one's failure."""
    begun: list = []
    reattempted: list = []
    entered, release = asyncio.Event(), asyncio.Event()
    handle = _hung_refresh_handle(
        monkeypatch, "needs_auth", begun, reattempted, gate=(entered, release)
    )
    assert list(handle._mcp_sign_in_probes) == ["notes"]
    first = list(handle._mcp_sign_in_probes.values())
    await finished(entered.wait(), "the sign-in probe to start")
    _a_turn_start(handle, "Sign in to notes")
    assert reattempted == ["notes"]
    release.set()
    await finished(asyncio.gather(*first, return_exceptions=True), "the sign-in probe")

    assert begun == []
    assert handle._mcp_reattempt_waiting == {"notes"}
    assert handle._mcp_report.payload()["awaiting_auth"] == []


@pytest.mark.asyncio
async def test_a_re_attempt_still_connecting_is_not_taken_for_a_sign_in(monkeypatch):
    """A snapshot mid-turn shows the turn's own re-attempt connecting while the ask names it.

    A sign-in started then would drop tokens the connect may still prove good, or
    join a connect that hangs and open no link. Once that connect times out too,
    the held ask takes it.
    """
    begun: list = []
    reattempted: list = []
    handle = _hung_refresh_handle(monkeypatch, "needs_auth", begun, reattempted)
    await finished(asyncio.gather(*handle._mcp_sign_in_probes.values()), "the sign-in probe")
    _a_turn_start(handle, "Sign in to notes")
    assert reattempted == ["notes"]
    handle._note_mcp_sign_in_status(_status("", status="connecting"), offer=True)

    assert begun == []
    assert handle._mcp_reattempt_waiting == {"notes"}
    handle._note_mcp_sign_in_status(_status(_HUNG_REFRESH), offer=True)

    assert begun == [("s1", "notes")]
    assert reattempted == ["notes"]
    assert handle._mcp_report.payload()["awaiting_auth"] == ["notes"]


def _dropped_call(name: str) -> dict:
    """A KAS MCP call to *name* that found its connection gone, as the engine reports it."""
    return {
        "sessionUpdate": "tool_call_update",
        "toolCallId": "call-1",
        "status": "failed",
        "title": f"@{name}/list",
        "rawOutput": {"response": "Not connected", "message": MCP_NOT_CONNECTED},
        "_meta": {"kiro": {"serverName": name, "toolOrigin": "default"}},
    }


@pytest.mark.asyncio
async def test_naming_a_server_that_connected_since_its_probe_re_attempts_it(monkeypatch):
    """A connect clears where its re-attempts stood: its later drop is reconnected first.

    Its re-attempt had timed out with a ``needs_auth`` answer, yet once it connects
    on the saved tokens a message naming it after a drop gets a re-attempt.
    """
    begun: list = []
    reattempted: list = []
    handle = _hung_refresh_handle(monkeypatch, "needs_auth", begun, reattempted)
    await finished(asyncio.gather(*handle._mcp_sign_in_probes.values()), "the sign-in probe")
    # Its re-attempt hangs too.
    _a_turn_start(handle)
    handle._note_mcp_sign_in_status(_status("", status="connecting"), offer=False)
    handle._note_mcp_sign_in_status(_status(_HUNG_REFRESH), offer=False)
    # The engine connects it with the saved tokens, and a later call finds it dropped.
    handle._note_mcp_sign_in_status(_status("", status="connected"), offer=False)
    handle._note_mcp_call_disconnected(_dropped_call("notes"))
    assert handle._mcp_reattempt_waiting == {"notes"}
    assert handle._mcp_sign_in_probes["notes"].result() is True
    # A turn start whose ask names it.
    _a_turn_start(handle, "Sign in to notes")

    # The tokens it connected with are kept: a re-attempt, never a fresh sign-in.
    assert begun == []
    assert reattempted == ["notes", "notes"]
    assert handle._mcp_report.payload()["awaiting_auth"] == []


@pytest.mark.asyncio
async def test_a_server_that_connected_is_taken_only_after_a_later_re_attempt_fails(monkeypatch):
    """After a connect, only the failure of a re-attempt sent since lets a message take it."""
    begun: list = []
    reattempted: list = []
    handle = _hung_refresh_handle(monkeypatch, "needs_auth", begun, reattempted)
    await finished(asyncio.gather(*handle._mcp_sign_in_probes.values()), "the sign-in probe")
    # One re-attempt connects on the saved tokens.
    _a_turn_start(handle)
    handle._note_mcp_sign_in_status(_status("", status="connecting"), offer=False)
    handle._note_mcp_sign_in_status(_status("", status="connected"), offer=False)
    # The engine's own reconnect hangs on the refresh.
    handle._note_mcp_sign_in_status(_status("", status="connecting"), offer=False)
    handle._note_mcp_sign_in_status(_status(_HUNG_REFRESH), offer=False)
    _a_turn_start(handle, "Sign in to notes")

    # No re-attempt was sent since the connect: one goes first, on the saved tokens.
    assert begun == []
    assert reattempted == ["notes", "notes"]
    # That turn ends, as ``_run_turn`` ends it; the re-attempt hangs too.
    handle._mcp_sign_in_ask = ""
    handle._note_mcp_sign_in_status(_status("", status="connecting"), offer=False)
    handle._note_mcp_sign_in_status(_status(_HUNG_REFRESH), offer=False)
    _a_turn_start(handle, "Sign in to notes")

    assert begun == [("s1", "notes")]
    assert reattempted == ["notes", "notes"]
    assert handle._mcp_report.payload()["awaiting_auth"] == ["notes"]


@pytest.mark.asyncio
async def test_a_spent_servers_failure_listed_before_its_re_attempt_is_not_taken(monkeypatch):
    """After a connect, a ``failed`` entry the host lists before acting on a re-attempt is old."""
    begun: list = []
    reattempted: list = []
    handle = _hung_refresh_handle(monkeypatch, "needs_auth", begun, reattempted)
    await finished(asyncio.gather(*handle._mcp_sign_in_probes.values()), "the sign-in probe")
    _a_turn_start(handle)
    handle._note_mcp_sign_in_status(_status("", status="connecting"), offer=False)
    handle._note_mcp_sign_in_status(_status("", status="connected"), offer=False)
    # Its reconnect hangs, and the next turn re-attempts it on the saved tokens.
    handle._note_mcp_sign_in_status(_status("", status="connecting"), offer=False)
    handle._note_mcp_sign_in_status(_status(_HUNG_REFRESH), offer=False)
    _a_turn_start(handle)
    assert reattempted == ["notes", "notes"]
    # A snapshot the host sent before it processed that reset.
    handle._note_mcp_sign_in_status(_status(_HUNG_REFRESH), offer=False)
    _a_turn_start(handle, "Sign in to notes")

    assert begun == []
    assert reattempted == ["notes", "notes", "notes"]
    assert handle._mcp_report.payload()["awaiting_auth"] == []


@pytest.mark.asyncio
async def test_a_failure_listed_before_the_re_attempt_was_acted_on_is_not_taken(monkeypatch):
    """The reset goes out in the background: a ``failed`` entry can still be the old one.

    Taking that failure's answer would sign the server in while its re-attempt
    connects. Only a failure listed after an entry shows the host acting on the
    reset lets the held ask take it.
    """
    begun: list = []
    reattempted: list = []
    handle = _hung_refresh_handle(monkeypatch, "needs_auth", begun, reattempted)
    await finished(asyncio.gather(*handle._mcp_sign_in_probes.values()), "the sign-in probe")
    _a_turn_start(handle, "Sign in to notes")
    assert reattempted == ["notes"]
    # A snapshot the host sent before it processed the reset.
    handle._note_mcp_sign_in_status(_status(_HUNG_REFRESH), offer=True)
    assert begun == []
    assert handle._mcp_reattempt_waiting == {"notes"}
    assert handle._mcp_report.payload()["awaiting_auth"] == []
    # The host starts the reset, and that connect fails too.
    handle._note_mcp_sign_in_status(_status("", status="connecting"), offer=True)
    handle._note_mcp_sign_in_status(_status(_HUNG_REFRESH), offer=True)

    assert begun == [("s1", "notes")]
    assert reattempted == ["notes"]
    assert handle._mcp_report.payload()["awaiting_auth"] == ["notes"]


@pytest.mark.asyncio
async def test_a_failure_after_a_re_attempt_joined_a_running_connect_is_taken(monkeypatch):
    """A re-attempt sent while the server reads ``connecting`` has no older failure to replace.

    The engine can join the connect already running and list no entry for the
    reset, so the ``failed`` entry that follows is that connect's own result.
    """
    begun: list = []
    reattempted: list = []
    handle = _hung_refresh_handle(monkeypatch, "needs_auth", begun, reattempted)
    await finished(asyncio.gather(*handle._mcp_sign_in_probes.values()), "the sign-in probe")
    # The engine connects it again on its own, and the turn starts while it reads so.
    handle._note_mcp_sign_in_status(_status("", status="connecting"), offer=False)
    _a_turn_start(handle)
    assert reattempted == ["notes"]
    # That connect ends in a start timeout, with no entry between.
    handle._note_mcp_sign_in_status(_status(_HUNG_REFRESH), offer=False)
    _a_turn_start(handle, "Sign in to notes")

    assert begun == [("s1", "notes")]
    assert reattempted == ["notes"]
    assert handle._mcp_report.payload()["awaiting_auth"] == ["notes"]


@pytest.mark.asyncio
async def test_a_full_spent_set_does_not_let_a_failure_from_before_a_connect_be_taken(
    monkeypatch,
):
    """A server that connected since its re-attempt timed out waits for one sent after.

    With every spent slot held by other servers its connect is not recorded as
    spent; what clears its record is the connect itself.
    """
    begun: list = []
    reattempted: list = []
    handle = _hung_refresh_handle(monkeypatch, "needs_auth", begun, reattempted)
    handle._mcp_sign_in_spent = {f"other-{n}" for n in range(BUCKET_CAP)}
    await finished(asyncio.gather(*handle._mcp_sign_in_probes.values()), "the sign-in probe")
    # Its re-attempt times out, then the engine connects it on the saved tokens.
    _a_turn_start(handle)
    handle._note_mcp_sign_in_status(_status("", status="connecting"), offer=False)
    handle._note_mcp_sign_in_status(_status(_HUNG_REFRESH), offer=False)
    handle._note_mcp_sign_in_status(_status("", status="connected"), offer=False)
    assert "notes" not in handle._mcp_sign_in_spent
    # Its next connect times out, and a message names it.
    handle._note_mcp_sign_in_status(_status("", status="connecting"), offer=False)
    handle._note_mcp_sign_in_status(_status(_HUNG_REFRESH), offer=False)
    _a_turn_start(handle, "Sign in to notes")

    assert begun == []
    assert "notes" not in handle._mcp_sign_in_needed
    assert reattempted == ["notes", "notes"]
    # The re-attempt sent since that connect times out too, while the message holds.
    handle._note_mcp_sign_in_status(_status("", status="connecting"), offer=True)
    handle._note_mcp_sign_in_status(_status(_HUNG_REFRESH), offer=True)

    assert "notes" in handle._mcp_sign_in_needed
    assert begun == [("s1", "notes")]
    assert reattempted == ["notes", "notes"]
