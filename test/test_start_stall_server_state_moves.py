"""A session-start stall names each MCP server by the LAST state it reported.

``failure`` then ``initialized`` is the normal shape of a server that needed
authorization (``acp/mcp_session_report.py``, "A server's state moves"): the
session's own MCP report keeps one bucket per name, last frame winning. The
start-stall text built from the same frames must agree with it, or a timed-out
start tells the person to fix or authorize a server that is up, and withholds
the "not in those servers" verdict because of it.
"""

import pytest
from test_session_start_timeout_diagnostics import _roster, _runtime, _timeout

from kiro_crew.acp.mcp_session_report import McpSessionReport
from kiro_crew.acp.runtime import AcpRequestTimeout
from kiro_crew.acp.types import (
    MCP_ROSTER_COMPLETE_NOTE,
    METHOD_MCP_OAUTH_REQUEST,
    METHOD_MCP_SERVER_INIT_FAILURE,
    METHOD_MCP_SERVER_INITIALIZED,
    JsonRpcMessage,
)

_OK = (METHOD_MCP_SERVER_INITIALIZED, "")
_AUTH = (METHOD_MCP_OAUTH_REQUEST, "")


def _fail(error: str = "") -> tuple[str, str]:
    return (METHOD_MCP_SERVER_INIT_FAILURE, error)


def _frames(name: str, steps, session_id: str = "sess-1") -> list[JsonRpcMessage]:
    out = []
    for method, error in steps:
        params = {"sessionId": session_id, "serverName": name}
        if method == METHOD_MCP_OAUTH_REQUEST:
            params["oauthUrl"] = "https://example.com/auth"
        if error:
            params["error"] = error
        out.append(JsonRpcMessage(method=method, params=params))
    return out


def _report_bucket(name: str, frames) -> tuple[str, str]:
    """The bucket and failure text the session's own report gives ``name``."""
    report = McpSessionReport(folded_on_arrival=True)
    report.begin_session(_roster(name))
    for msg in frames:
        report.fold_frame(msg)
    payload = report.payload()
    assert payload is not None
    buckets = [b for b in ("ready", "failed", "awaiting_auth") if name in payload[b]]
    assert len(buckets) == 1, payload
    return buckets[0], payload["failures"].get(name, "")


# Every frame sequence one roster server can send, with the bucket it ends in.
_SEQUENCES = {
    "initialized": ([_OK], "ready", ""),
    "failure": ([_fail("boom")], "failed", "boom"),
    "oauth_only": ([_AUTH], "awaiting_auth", ""),
    "oauth_failure_initialized": ([_AUTH, _fail("authorization required"), _OK], "ready", ""),
    "failure_initialized": ([_fail("boom"), _OK], "ready", ""),
    "initialized_failure": ([_OK, _fail("boom")], "failed", "boom"),
    "failure_oauth": ([_fail("boom"), _AUTH], "awaiting_auth", ""),
    "failure_with_error_then_without": ([_fail("boom"), _fail()], "failed", ""),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("label", sorted(_SEQUENCES))
async def test_the_stall_text_names_a_server_by_the_bucket_the_session_report_gives_it(label):
    steps, bucket, error = _SEQUENCES[label]
    frames = _frames("drive", steps)
    assert _report_bucket("drive", frames) == (bucket, error)

    rt = _runtime()
    rt._pending_init_notifications.extend(frames)
    text = rt._mcp_init_progress(_roster("drive"))

    reported = bucket in ("ready", "failed")
    assert f"{int(reported)}/1 session-injected MCP server(s) reported" in text, text
    assert ("no report from drive" in text) is not reported, text
    expected_failed = "failed: drive" + (f" ({error})" if error else "")
    if bucket == "failed":
        assert expected_failed in text, text
        if not error:
            # A later failure that gave no reason clears the earlier one.
            assert "(boom)" not in text, text
    else:
        assert "failed: drive" not in text, text
    assert ("awaiting authorization: drive" in text) is (bucket == "awaiting_auth"), text
    assert (MCP_ROSTER_COMPLETE_NOTE in text) is (bucket == "ready"), text


@pytest.mark.asyncio
async def test_a_server_that_came_up_after_sign_in_is_not_named_failed_or_awaiting():
    rt = _runtime()
    rt._pending_init_notifications.extend(_frames("alpha", [_OK]))
    rt._pending_init_notifications.extend(
        _frames("drive", [_AUTH, _fail("authorization required"), _OK])
    )
    _timeout(rt)
    with pytest.raises(AcpRequestTimeout) as caught:
        await rt.create_session(mcp_servers=_roster("alpha", "drive"))
    text = str(caught.value)

    assert "2/2 session-injected MCP server(s) reported" in text, text
    assert "failed: drive" not in text, text
    assert "awaiting authorization: drive" not in text, text
    # Every roster member is up, so the text may clear them.
    assert MCP_ROSTER_COMPLETE_NOTE in text, text


@pytest.mark.asyncio
@pytest.mark.parametrize("failing_first", [True, False])
async def test_another_sessions_ready_frame_does_not_hide_a_failure(failing_first):
    # Two starts share the staging deque: one session's drive failed, another's
    # came up. Last-frame-wins applies within a session only, so the failure is
    # still named whichever frame arrived last.
    failing = _frames("drive", [_fail("boom")], session_id="sess-a")
    up = _frames("drive", [_OK], session_id="sess-b")
    rt = _runtime()
    rt._pending_init_notifications.extend(failing + up if failing_first else up + failing)
    text = rt._mcp_init_progress(_roster("drive"))

    assert "failed: drive (boom)" in text, text
    assert MCP_ROSTER_COMPLETE_NOTE not in text, text


@pytest.mark.asyncio
async def test_a_failure_shows_only_the_error_of_a_session_that_is_still_failing():
    # Session a failed with "errA" and then came up; session b failed with no
    # reason. The failure is named, without the error of the session that
    # recovered.
    rt = _runtime()
    rt._pending_init_notifications.extend(
        _frames("drive", [_fail("errA"), _OK], session_id="sess-a")
        + _frames("drive", [_fail()], session_id="sess-b")
    )
    text = rt._mcp_init_progress(_roster("drive"))

    assert "failed: drive" in text, text
    assert "errA" not in text, text


@pytest.mark.asyncio
async def test_two_failing_sessions_show_the_error_one_of_them_gave():
    rt = _runtime()
    rt._pending_init_notifications.extend(
        _frames("drive", [_fail()], session_id="sess-a")
        + _frames("drive", [_fail("errB")], session_id="sess-b")
    )
    text = rt._mcp_init_progress(_roster("drive"))

    assert "failed: drive (errB)" in text, text
