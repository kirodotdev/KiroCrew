"""A ``config_option_update`` for another session leaves this session's options alone.

claude-agent-acp sends each replayed subagent's configuration under the CHILD's
sessionId, as a model-only list (``subagent-replay.js`` ``sendModel`` and
``currentStates``). The options below are the ones the recorded session/new advertises
(``test/fixtures/acp_frames/claude/effort-clear-live.jsonl``), trimmed.
"""

from __future__ import annotations

import logging
from unittest.mock import AsyncMock, MagicMock, call, patch

import pytest

import kiro_crew.acp.client as acp_client
from kiro_crew.acp import client as client_facade
from kiro_crew.acp.client import AcpClient
from kiro_crew.acp.transport_errors import AcpError
from kiro_crew.acp.types import JsonRpcMessage
from kiro_crew.acp_backends import (
    ACP_BACKEND_CLAUDE,
    ACP_BACKEND_CODEX,
    ACP_BACKEND_COPILOT,
    ACP_BACKEND_KIRO,
    ACP_BACKEND_OPENCODE,
)
from kiro_crew.providers.acp import AcpProvider
from kiro_crew.testing.clock import ManualClock

PARENT = "parent-sid"
CHILD = "child-sid"
MODEL = "claude-opus-4.7"


def _model_option() -> dict:
    return {
        "id": "model",
        "name": "Model",
        "category": "model",
        "type": "select",
        "currentValue": MODEL,
        "options": [{"value": MODEL, "name": "Opus"}],
    }


def _parent_options() -> list[dict]:
    return [
        {
            "id": "mode",
            "name": "Mode",
            "category": "mode",
            "type": "select",
            "currentValue": "default",
            "options": [{"value": "default", "name": "Manual"}],
        },
        _model_option(),
        {
            "id": "effort",
            "name": "Effort",
            "category": "thought_level",
            "type": "select",
            "currentValue": "default",
            "options": [
                {"value": v, "name": v.title()}
                for v in ("default", "low", "medium", "high", "xhigh", "max")
            ],
        },
    ]


def _config_update(session_id: str | None) -> JsonRpcMessage:
    params: dict = {
        "update": {"sessionUpdate": "config_option_update", "configOptions": [_model_option()]}
    }
    if session_id is not None:
        params["sessionId"] = session_id
    return JsonRpcMessage(method="session/update", params=params)


def _loaded_parent(backend: str = ACP_BACKEND_CLAUDE) -> AcpClient:
    client = AcpClient(acp_backend=backend)
    client._session_id = PARENT
    client._model = MODEL
    client._store_session_config({"sessionId": PARENT, "configOptions": _parent_options()})
    assert client.supports_config_option("effort")
    return client


def _ids(client: AcpClient) -> list[str]:
    return [o.get("id") for o in client._acp_config_options]


@pytest.mark.parametrize(
    "backend", [ACP_BACKEND_CLAUDE, ACP_BACKEND_OPENCODE, ACP_BACKEND_CODEX, ACP_BACKEND_KIRO]
)
def test_handler_keeps_parent_options_after_a_child_update(backend: str) -> None:
    client = _loaded_parent(backend)
    assert client._handle_config_option_update(_config_update(CHILD)) is False
    assert _ids(client) == ["mode", "model", "effort"]


@pytest.mark.parametrize("session_id", [PARENT, None])
def test_handler_still_replaces_options_for_its_own_or_an_unnamed_session(
    session_id: str | None,
) -> None:
    client = _loaded_parent()
    assert client._handle_config_option_update(_config_update(session_id)) is True
    assert _ids(client) == ["model"]
    assert not client.supports_config_option("effort")


@pytest.mark.asyncio
async def test_a_harness_outside_the_drift_check_keeps_no_ignored_report() -> None:
    client = _loaded_parent(ACP_BACKEND_KIRO)
    client._mcp_notifications = [_config_update(CHILD)]
    client._read_message = AsyncMock(return_value=None)
    await client._drain_notifications(duration=0)
    assert client._drain_mode_reports == []


def test_the_turn_path_keeps_no_ignored_report_for_the_drift_check() -> None:
    """In a turn the reader's own tripwire reads each frame; a kept report would
    outlive a stopped harness and stop the respawned session too."""
    client = _loaded_parent(ACP_BACKEND_COPILOT)
    client._track_usage_update(_config_update(CHILD))
    assert client._drain_mode_reports == []
    assert _ids(client) == ["mode", "model", "effort"]


def test_handler_replaces_options_for_a_named_frame_before_the_client_has_a_session_id() -> None:
    client = _loaded_parent()
    client._session_id = None
    client._handle_config_option_update(_config_update(CHILD))
    assert _ids(client) == ["model"]


@pytest.mark.asyncio
async def test_start_drain_keeps_parent_options_after_a_buffered_child_update() -> None:
    client = _loaded_parent()
    client._mcp_notifications = [_config_update(CHILD)]
    client._read_message = AsyncMock(return_value=None)
    await client._drain_notifications(duration=0)
    assert _ids(client) == ["mode", "model", "effort"]


@pytest.mark.asyncio
async def test_start_drain_keeps_parent_options_after_a_live_child_update(monkeypatch) -> None:
    clock = ManualClock(monotonic_start=0.0)
    clock.install(monkeypatch, acp_client)
    client = _loaded_parent()
    client._mcp_notifications = []
    frames = [_config_update(CHILD)]

    async def fake_read(timeout: float = 2.0) -> JsonRpcMessage | None:
        if frames:
            return frames.pop(0)
        clock.sleep(timeout)
        return None

    client._read_message = fake_read
    await client._drain_notifications(duration=0.2)
    assert frames == []
    assert _ids(client) == ["mode", "model", "effort"]


@pytest.mark.asyncio
async def test_new_conversation_drain_reads_only_the_new_session(monkeypatch) -> None:
    """A fresh conversation's drain: the replaced session's frame is not this one's."""
    clock = ManualClock(monotonic_start=0.0)
    clock.install(monkeypatch, acp_client)
    client = _loaded_parent()
    client._session_id = "fresh-sid"
    client._mcp_notifications = []
    frames = [_config_update(PARENT), _config_update("fresh-sid")]

    async def fake_read(timeout: float = 2.0) -> JsonRpcMessage | None:
        if frames:
            return frames.pop(0)
        clock.sleep(timeout)
        return None

    client._read_message = fake_read
    await client._drain_notifications(duration=0.2)
    assert frames == []
    assert _ids(client) == ["model"]


@pytest.mark.asyncio
async def test_failed_load_frames_do_not_overwrite_the_fallback_session() -> None:
    """Frames buffered by a ``session/load`` that failed name the session that did not
    load; the ``session/new`` that replaced it already stored its own options."""
    client = _loaded_parent()
    client._session_id = "fallback-sid"
    client._mcp_notifications = [_config_update("failed-load-sid")]
    client._read_message = AsyncMock(return_value=None)
    await client._drain_notifications(duration=0)
    assert _ids(client) == ["mode", "model", "effort"]


def _process() -> MagicMock:
    proc = MagicMock()
    proc.returncode = None
    proc.stdin = MagicMock()
    proc.stdin.write = MagicMock()
    proc.stdin.drain = AsyncMock()
    return proc


async def _no_more_frames(timeout: float = 2.0, **_kwargs: object) -> JsonRpcMessage | None:
    raise AcpError("no more frames in this test")


@pytest.fixture
def _home(tmp_path, _floor_monkeypatch):
    _floor_monkeypatch.setattr("pathlib.Path.home", lambda: tmp_path)


@pytest.mark.asyncio
@pytest.mark.usefixtures("_home")
async def test_a_claude_cold_start_keeps_its_effort_option_past_a_child_update(tmp_path) -> None:
    """The real start: the session id is set before the drain reads the child's frame."""
    client = AcpClient(work_dir=tmp_path, acp_backend=ACP_BACKEND_CLAUDE)
    client._process = _process()
    client._next_req_id = MagicMock(side_effect=range(1, 100))  # type: ignore[method-assign]

    async def answer(req_id, timeout=50.0, *, method="", expected_mcp=None):
        if req_id == 1:
            return {"protocolVersion": 1, "agentCapabilities": {}}
        client._mcp_notifications.append(_config_update(CHILD))
        return {"sessionId": PARENT, "configOptions": _parent_options()}

    client._wait_for_response = AsyncMock(side_effect=answer)  # type: ignore[method-assign]
    client._read_message = _no_more_frames  # type: ignore[method-assign]
    await client._initialize_session()
    assert client._session_id == PARENT
    assert client._mcp_notifications == []
    assert client.supports_config_option("effort"), _ids(client)


@pytest.mark.asyncio
async def test_a_claude_fresh_conversation_keeps_its_effort_option_past_a_child_update(
    tmp_path, monkeypatch
) -> None:
    client = AcpClient(acp_backend=ACP_BACKEND_CLAUDE, work_dir=tmp_path)
    client._session_id = "old-sid"
    client._is_process_alive = lambda: True  # type: ignore[method-assign]

    async def new_session() -> dict:
        client._mcp_notifications.append(_config_update(CHILD))
        return {"sessionId": PARENT, "configOptions": _parent_options()}

    monkeypatch.setattr(client_facade, "require_unchanged_derived_spec", lambda snapshot: None)
    for name in (
        "_seed_session_settings",
        "_prepare_claude_side_read_denies",
        "_prepare_session_mcp",
        "_persist_advertised_models_if_changed",
        "_reseed_after_capture",
        "_pin_claude_starting_mode",
        "confirm_member_projection",
        "_apply_startup_model",
    ):
        setattr(client, name, AsyncMock())
    client._send_request = AsyncMock(return_value=4)  # type: ignore[method-assign]
    client._wait_for_response = AsyncMock(return_value={})  # type: ignore[method-assign]
    client._new_session_following_substitution = new_session  # type: ignore[method-assign]
    client._start_mount_check = MagicMock()  # type: ignore[method-assign]
    client._read_message = _no_more_frames  # type: ignore[method-assign]
    await client.new_conversation()
    assert client._session_id == PARENT
    assert client._mcp_notifications == []
    assert client.supports_config_option("effort"), _ids(client)


def test_turn_path_already_drops_the_child_frame() -> None:
    """Control: inside a turn the child's frame is consumed before the config handler."""
    client = _loaded_parent()
    events, consumed = client._native_child_events(_config_update(CHILD))
    assert consumed is True and events == []
    assert client.supports_config_option("effort")


def _provider_on(client: AcpClient) -> AcpProvider:
    with patch("kiro_crew.providers.acp.AcpClient"):
        provider = AcpProvider(acp_backend=ACP_BACKEND_CLAUDE)
    provider._client = client
    provider._effort_per_model = {MODEL: "xhigh"}
    client.set_config_option = AsyncMock()  # type: ignore[method-assign]
    return provider


def _effort_lines(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [f"{r.levelname} {r.getMessage()}" for r in caplog.records if "effort" in r.getMessage()]


@pytest.mark.asyncio
async def test_saved_effort_is_pushed_after_a_child_update_in_the_start_drain(
    caplog: pytest.LogCaptureFixture,
) -> None:
    client = _loaded_parent()
    provider = _provider_on(client)
    assert provider._resolve_effort() == "xhigh"
    client._mcp_notifications = [_config_update(CHILD)]
    client._read_message = AsyncMock(return_value=None)
    await client._drain_notifications(duration=0)
    with caplog.at_level(logging.DEBUG):
        await provider._apply_initial_effort()
    lines = _effort_lines(caplog)
    assert client.set_config_option.await_args_list == [call("effort", "xhigh")], lines
    assert any(line.startswith("INFO ACP initial effort applied") for line in lines), lines


@pytest.mark.asyncio
async def test_change_effort_after_a_child_update_is_still_supported() -> None:
    client = _loaded_parent()
    provider = _provider_on(client)
    client._handle_config_option_update(_config_update(CHILD))
    assert await provider.change_effort("high") is True
    assert client.set_config_option.await_args_list == [call("effort", "high")]


@pytest.mark.asyncio
async def test_a_skipped_initial_effort_push_warns_instead_of_reporting_applied(
    caplog: pytest.LogCaptureFixture,
) -> None:
    client = _loaded_parent()
    provider = _provider_on(client)
    client._acp_config_options = [_model_option()]
    with caplog.at_level(logging.DEBUG):
        await provider._apply_initial_effort()
    assert client.set_config_option.await_count == 0
    lines = _effort_lines(caplog)
    assert not any("initial effort applied" in line for line in lines), lines
    assert any(
        line.startswith("WARNING ACP initial effort not applied") and "xhigh" in line
        for line in lines
    ), lines
