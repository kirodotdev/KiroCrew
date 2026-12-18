"""A resumed claude chat keeps its session when Claude Code refuses settings over stdin.

claude-agent-acp starts Claude Code for ``session/load`` through the same
``createSession`` as ``session/new`` (``dist/v1/acp-agent.js``), with the same
``cliDelivery`` options, so a launcher that adds its own ``--settings`` refuses the
load as it refuses a new session, and that refusal is raised from the load itself
rather than replaced by a ``session/new``. These drive the real ``_initialize_session``
through a fake adapter that refuses any start whose envelope does not name the flag
(``argv``): stdin, or left to the adapter past the budget, the way such a launcher does.
"""

from __future__ import annotations

from unittest.mock import AsyncMock

import pytest

from kiro_crew import model_registry as mr
from kiro_crew.acp import client_claude_mode_seams, client_claude_session
from kiro_crew.acp.client import AcpClient, AcpError
from kiro_crew.acp.types import (
    ACP_BACKEND_CLAUDE,
    METHOD_INITIALIZE,
    METHOD_SESSION_LOAD,
    METHOD_SESSION_NEW,
)

#: claude-agent-acp 0.114.0's answer behind a launcher that adds ``--settings``.
_REFUSAL = "Internal error: Error: --initialize-fields=settings cannot be used with --settings."
#: claude-agent-acp 0.115.0 over a Claude Code older than 2.1.328, the CLI's own text kept.
_OLD_CLI = (
    "Internal error: The Claude Code that CLAUDE_CODE_EXECUTABLE names is too old. "
    "error: unknown option '--initialize-fields=settings'"
)


@pytest.fixture(autouse=True)
def _isolate_advertised_cache(_floor_monkeypatch):
    _floor_monkeypatch.setattr(mr, "_ADVERTISED_MODELS", {})


class _LauncherAdapter:
    """claude-agent-acp 0.115.0 over a ``claude`` that adds its own ``--settings``."""

    def __init__(self, refusal: str = _REFUSAL) -> None:
        self.sent: list[tuple[str, dict]] = []
        self.refusal = refusal

    async def send_request(self, method: str, params: dict) -> int:
        self.sent.append((method, params))
        return len(self.sent)

    async def wait_for_response(self, req_id, timeout=None, *, method="", expected_mcp=None):
        sent_method, params = self.sent[req_id - 1]
        if sent_method == METHOD_INITIALIZE:
            return {
                "protocolVersion": 1,
                "agentCapabilities": {"loadSession": True},
                "agentInfo": {"name": "claude-agent-acp", "version": "0.115.0"},
            }
        if sent_method in (METHOD_SESSION_NEW, METHOD_SESSION_LOAD):
            options = params["_meta"]["claudeCode"]["options"]
            if options.get("settingsDelivery") != "argv":
                raise AcpError(self.refusal, code=-32603)
            resp: dict = {"modes": {"currentModeId": "default", "availableModes": []}}
            if sent_method == METHOD_SESSION_NEW:
                resp["sessionId"] = "sess-new"
            return resp
        return {}

    def starts(self) -> list[tuple[str, str | None]]:
        """Each load or new and the delivery its envelope named."""
        return [
            (m, p["_meta"]["claudeCode"]["options"].get("settingsDelivery"))
            for m, p in self.sent
            if m in (METHOD_SESSION_NEW, METHOD_SESSION_LOAD)
        ]


def _client(tmp_path, adapter: _LauncherAdapter, **attrs) -> AcpClient:
    client = AcpClient(work_dir=tmp_path, acp_backend=ACP_BACKEND_CLAUDE)
    client._claude_adapter_disk_version = "0.115.0"
    client._session_mcp_cache = []
    client._send_request = adapter.send_request  # type: ignore[method-assign]
    _answer_with(client, adapter.wait_for_response)
    client._drain_notifications = AsyncMock()  # type: ignore[method-assign]
    for name, value in attrs.items():
        setattr(client, name, value)
    return client


def _answer_with(client: AcpClient, wait) -> None:
    """Answer *client*'s requests with the fake *wait*, through the Claude client's own
    load-refusal seam (``client_claude_mode_seams._classify_load_refusal``)."""

    def answer(req_id, timeout=None, *, method="", expected_mcp=None):
        reply = wait(req_id, timeout, method=method, expected_mcp=expected_mcp)
        return client_claude_mode_seams._classify_load_refusal(client, reply, method)

    client._wait_for_response = answer  # type: ignore[method-assign]


def test_the_claude_client_answers_through_the_load_refusal_seam(tmp_path):
    client = AcpClient(work_dir=tmp_path, acp_backend=ACP_BACKEND_CLAUDE)
    assert type(client)._wait_for_response is client_claude_mode_seams._wait_for_response


@pytest.mark.asyncio
async def test_a_refused_resume_loads_the_same_session_on_the_next_attempt(tmp_path):
    adapter = _LauncherAdapter()
    client = _client(tmp_path, adapter, _resume_session_id="sess-old")

    with pytest.raises(AcpError, match="initialize-fields"):
        await client._initialize_session()
    # The load was refused over stdin and raised as it is, with no session/new after it.
    assert adapter.starts() == [(METHOD_SESSION_LOAD, "initialize")]
    assert client._resume_session_id == "sess-old"
    assert client._claude_settings_in_flag is True

    # The start's second attempt, as ``client_start.ensure_ready`` makes it.
    await client._initialize_session()
    assert adapter.starts()[1:] == [(METHOD_SESSION_LOAD, "argv")]
    assert client._resumed is True
    assert client._session_id == "sess-old"


@pytest.mark.asyncio
async def test_a_resume_only_launcher_still_loads_the_same_session(tmp_path):
    """A launcher that adds ``--settings`` to ``--resume`` starts only accepts a fresh
    ``session/new``, so a refused load that fell back to one would start a new session."""
    adapter = _LauncherAdapter()
    real_wait = adapter.wait_for_response

    async def resume_only(req_id, timeout=None, *, method="", expected_mcp=None):
        if adapter.sent[req_id - 1][0] == METHOD_SESSION_NEW:
            return {"sessionId": "sess-new", "modes": {"currentModeId": "default"}}
        return await real_wait(req_id, timeout)

    client = _client(tmp_path, adapter, _resume_session_id="sess-old")
    _answer_with(client, resume_only)

    with pytest.raises(AcpError, match="initialize-fields"):
        await client._initialize_session()
    assert adapter.starts() == [(METHOD_SESSION_LOAD, "initialize")]
    assert client._resume_session_id == "sess-old"

    await client._initialize_session()
    assert adapter.starts()[1:] == [(METHOD_SESSION_LOAD, "argv")]
    assert (client._resumed, client._session_id) == (True, "sess-old")


@pytest.mark.asyncio
async def test_another_failed_load_still_falls_back_to_a_new_session(tmp_path):
    adapter = _LauncherAdapter()
    real_wait = adapter.wait_for_response

    async def load_fails(req_id, timeout=None, *, method="", expected_mcp=None):
        if adapter.sent[req_id - 1][0] == METHOD_SESSION_LOAD:
            raise AcpError("Session not found", code=-32603)
        return await real_wait(req_id, timeout)

    client = _client(
        tmp_path, adapter, _resume_session_id="sess-old", _claude_settings_in_flag=True
    )
    _answer_with(client, load_fails)

    await client._initialize_session()
    assert adapter.starts() == [(METHOD_SESSION_LOAD, "argv"), (METHOD_SESSION_NEW, "argv")]
    assert (client._resumed, client._session_id) == (False, "sess-new")


@pytest.mark.asyncio
@pytest.mark.parametrize("refusal", [_REFUSAL, _OLD_CLI], ids=["launcher", "old-cli"])
async def test_a_refused_flag_start_keeps_the_resume_for_the_project_rules_retry(
    tmp_path, monkeypatch, refusal
):
    """The flag start's settings are past the argv budget, so the adapter sends them
    over stdin and Claude Code refuses that too, behind a launcher or as an older
    release: the resume is put back for ``ensure_ready``'s project-rules retry, which
    then loads the chat's session."""
    monkeypatch.setattr(client_claude_session, "_CLAUDE_CREDENTIAL_ASK_ARGV_BUDGET", 16)
    adapter = _LauncherAdapter(refusal)
    client = _client(
        tmp_path,
        adapter,
        _resume_session_id="sess-old",
        _claude_rules_past_budget=True,
        _claude_settings_in_flag=True,
    )

    with pytest.raises(AcpError, match="initialize-fields") as refused:
        await client._initialize_session()
    # Named the flag, but past the budget the adapter's own stdin delivery stood.
    assert adapter.starts() == [(METHOD_SESSION_LOAD, None)]
    assert client._resume_session_id == "sess-old"

    assert client_claude_mode_seams._start_again_with_project_rules_loaded(client, refused.value)
    # The declined exclusion's settings fit the command line.
    monkeypatch.setattr(client_claude_session, "_CLAUDE_CREDENTIAL_ASK_ARGV_BUDGET", 96_000)
    await client._initialize_session()
    assert adapter.starts()[1:] == [(METHOD_SESSION_LOAD, "argv")]
    assert client._session_id == "sess-old"


@pytest.mark.asyncio
async def test_a_fork_request_is_kept_for_the_next_attempt(tmp_path):
    adapter = _LauncherAdapter()
    client = _client(tmp_path, adapter, _fork_request=("sess-src", "msg-1"))
    client._can_load_session = False

    with pytest.raises(AcpError):
        await client._initialize_session()
    assert client._fork_request == ("sess-src", "msg-1")


@pytest.mark.asyncio
async def test_another_failure_keeps_the_resume_consumed(tmp_path):
    adapter = _LauncherAdapter()
    client = _client(tmp_path, adapter, _resume_session_id="sess-old")

    async def broken(req_id, timeout=None, *, method="", expected_mcp=None):
        if adapter.sent[req_id - 1][0] == METHOD_INITIALIZE:
            return await adapter.wait_for_response(req_id, timeout)
        raise AcpError("the cli did not start", code=-32603)

    _answer_with(client, broken)
    with pytest.raises(AcpError, match="the cli did not start"):
        await client._initialize_session()
    assert client._resume_session_id is None
    assert client._claude_settings_in_flag is False
