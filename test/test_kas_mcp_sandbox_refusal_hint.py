"""A session start the host's sandbox refusal ended says what the refusal means.

Under an organization's sandbox rule the host refuses every MCP server it would
start itself, and each comes back ``failed`` with one fixed ``errorMessage``. The
start error names only the first required server, so it reads as that server's
own fault. These tests pin the hint added for exactly that state and text, and
that every other start failure reads as it does without the hint.
"""

from __future__ import annotations

import asyncio

import pytest
from session_handle_helpers import bare_session_handle

from kiro_crew.acp.mcp_session_report import McpSessionReport
from kiro_crew.acp.session_handle import AcpSessionHandle
from kiro_crew.acp.session_handle_runtime_contract import AcpRuntimeError
from kiro_crew.acp.types import METHOD_KAS_MCP_STATUS, JsonRpcMessage

_SID = "sess-sandbox-refusal"
_CLIENT = {"kiro": {"resource": {"source": {"origin": "client"}}}}
_REFUSAL = "Your organization requires the sandbox for MCP servers, and it is not running."
_PREFIX = "KAS managed MCP initialization failed: "


def _entry(name: str, status: str, error: str | None = None) -> dict:
    entry: dict = {"name": name, "status": status, "_meta": _CLIENT}
    if status == "connected":
        entry["tools"] = [{"name": "ping", "description": "probe", "disabled": False}]
    if error is not None:
        entry["errorMessage"] = error
    return entry


def _handle(*servers: dict, params: dict | None = None) -> AcpSessionHandle:
    handle = bare_session_handle(runtime=None)
    handle._session_id = _SID
    handle._mcp_report = McpSessionReport()
    handle._mcp_report.begin_session([])
    handle._queue = asyncio.Queue()
    handle._apply_init_notification = lambda *_a, **_k: None  # type: ignore[method-assign]
    handle._queue.put_nowait(
        JsonRpcMessage(
            method=METHOD_KAS_MCP_STATUS,
            params={"sessionId": _SID, "servers": list(servers), **(params or {})},
        )
    )
    return handle


async def _start_error(handle: AcpSessionHandle, *required: str) -> str:
    with pytest.raises(AcpRuntimeError) as err:
        await handle.wait_mcp_ready(required, 5.0)
    return str(err.value)


def _assert_explains(message: str, named: str) -> None:
    assert message.startswith(f"{_PREFIX}{named}: failed ({_REFUSAL}) This is not a fault")
    assert "starts no Kiro Crew tool server" in message
    assert "turning it off will not help" in message
    # A wrong key leaves the engine without the account's rules, and it then gives
    # this same refusal, so the key comes before the organization.
    assert message.index("API key") < message.index("organization's admin")
    assert "organization's admin" in message


@pytest.mark.asyncio
async def test_a_refused_required_server_explains_the_sandbox_rule() -> None:
    message = await _start_error(
        _handle(_entry("kirocrew-core", "failed", _REFUSAL)), "kirocrew-core"
    )

    _assert_explains(message, "kirocrew-core")


@pytest.mark.asyncio
async def test_several_refused_servers_explain_once_naming_the_first_required() -> None:
    handle = _handle(
        _entry("kirocrew-mate", "failed", _REFUSAL),
        _entry("kirocrew-cron", "failed", _REFUSAL),
        _entry("kirocrew-core", "failed", _REFUSAL),
    )

    message = await _start_error(handle, "kirocrew-core", "kirocrew-cron", "kirocrew-mate")

    _assert_explains(message, "kirocrew-core")
    assert message.count("This is not a fault") == 1


@pytest.mark.asyncio
async def test_the_hint_advises_nothing_that_drops_the_organization_rule() -> None:
    message = await _start_error(
        _handle(_entry("kirocrew-core", "failed", _REFUSAL)), "kirocrew-core"
    )

    hint = message.split(f"({_REFUSAL})", 1)[1].lower()
    for word in ("bundle", "3.6", "older", "downgrade", "pin", "feature", "env"):
        assert word not in hint


@pytest.mark.asyncio
async def test_a_refused_server_that_is_not_required_does_not_stop_the_start() -> None:
    handle = _handle(
        _entry("someone-elses", "failed", _REFUSAL), _entry("kirocrew-core", "connected")
    )

    await handle.wait_mcp_ready(("kirocrew-core",), 5.0)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "error",
    [
        f"Failed to connect: {_REFUSAL}",
        f"{_REFUSAL} Install bubblewrap.",
        _REFUSAL.rstrip("."),
        "Your organization requires the sandbox for MCP servers.",
        "spawn /opt/bin/python3.12 ENOENT",
        "MCP error -32000: Connection closed",
        "",
        None,
    ],
)
async def test_any_other_failure_text_reads_as_before(error: str | None) -> None:
    message = await _start_error(_handle(_entry("kirocrew-core", "failed", error)), "kirocrew-core")

    assert message == f"{_PREFIX}kirocrew-core: failed" + (f" ({error})" if error else "")


@pytest.mark.asyncio
async def test_the_refusal_text_on_a_disabled_server_reads_as_before() -> None:
    message = await _start_error(
        _handle(_entry("kirocrew-core", "disabled", _REFUSAL)), "kirocrew-core"
    )

    assert message == f"{_PREFIX}kirocrew-core: disabled ({_REFUSAL})"


@pytest.mark.asyncio
async def test_a_registry_filtered_start_reads_as_before() -> None:
    handle = _handle(params={"accessModeFilteredServers": ["kirocrew-core"]})

    message = await _start_error(handle, "kirocrew-core")

    assert "filtered by this account's MCP registry" in message
    assert "sandbox" not in message


@pytest.mark.parametrize(
    ("state", "error"),
    [
        ("authorization failed", _REFUSAL),
        ("connected", _REFUSAL),
        ("failed", None),
        ("failed", 42),
        ("failed", _REFUSAL.lower()),
        (None, _REFUSAL),
    ],
)
def test_the_hint_is_empty_for_any_other_state_or_text(state: object, error: object) -> None:
    # Imported per call, so a tree without the hint fails the tests that ask
    # for it rather than stopping the whole file at collection.
    from kiro_crew.acp.mcp_reattempt import sandbox_refusal_hint

    assert sandbox_refusal_hint(state, error) == ""
