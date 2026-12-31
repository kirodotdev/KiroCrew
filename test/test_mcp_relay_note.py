"""How a chat learns that Crew's relay stood in for a server (``acp/mcp_relay_note.py``).

The relay's half, a real process that leaves the note, is ``test_mcp_relay_run.py``.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from kiro_crew import mcp_discovery_probe_state
from kiro_crew.acp.client import AcpClient
from kiro_crew.acp.harness import strands
from kiro_crew.acp.mcp_relay_launch import relay_elements
from kiro_crew.acp.mcp_relay_note import (
    NOTES_ENV,
    clear_note,
    leave_note,
    note_name,
    note_path,
    take_notes,
)
from kiro_crew.acp.mcp_tool_relay import RELAY_OPTIONS_ENV
from kiro_crew.acp.types import EVENT_COMPLETE, EVENT_TEXT_CHUNK, EVENT_TODO_UPDATE, AcpEvent
from kiro_crew.acp_backends import (
    ACP_BACKEND_ANTIGRAVITY,
    ACP_BACKEND_CLAUDE,
    ACP_BACKEND_COPILOT,
    ACP_BACKEND_STRANDS,
    ACP_BACKENDS_MCP_FAILURE_ENDS_START,
    ACP_BACKENDS_MCP_SILENCE_HOLDS_START,
)
from kiro_crew.dashboard import chat_runner
from kiro_crew.dashboard.chat_turn.mcp_session import (
    _crew_left_out_notice,
    _watch_session_mcp_report,
)
from kiro_crew.dashboard.state import _ChatSlot

STOOD_IN = sorted(ACP_BACKENDS_MCP_FAILURE_ENDS_START | ACP_BACKENDS_MCP_SILENCE_HOLDS_START)
NOTES = {"name": "notes", "type": "stdio", "command": sys.executable, "args": [], "env": []}
DOCS = {**NOTES, "name": "docs"}
WHY = "answered HTTP 401 (check its headers)"


def _sent(*servers: dict[str, Any], backend: str = ACP_BACKEND_COPILOT) -> list[dict[str, Any]]:
    """*servers* as a session's array carries them, Crew's relay in front."""
    return relay_elements(list(servers), backend=backend)


def _leave(folder: Path, server: str, reason: str) -> None:
    leave_note(folder / note_name(server), reason)


def _starting(tmp_path, backend: str, *, in_start: bool = True, why: str = WHY) -> AcpClient:
    """A client whose harness starts ``notes`` and ``docs`` inside ``session/new``."""
    client = AcpClient(work_dir=tmp_path, acp_backend=backend)
    client._scratch_dir = tmp_path
    client._session_mcp_cache = _sent(NOTES, DOCS, backend=backend)
    client._process = MagicMock(returncode=None)
    client._process.stdin.drain = AsyncMock()
    client._next_req_id = MagicMock(side_effect=range(1, 100))
    answers = {1: {"protocolVersion": 1, "agentCapabilities": {}}, 2: {"sessionId": "s-1"}}

    async def wait(req_id, timeout=50.0, **_kw):
        if req_id == 2 and in_start:
            _leave(tmp_path, "notes", why)
        return answers.get(req_id, {})

    client._wait_for_response = AsyncMock(side_effect=wait)
    client._drain_notifications = AsyncMock()
    # How a harness proves its release and its approval mode is its own tests' subject.
    client._refuse_unverified_copilot_version = MagicMock()
    client._verify_session_mode = MagicMock()
    client._apply_session_permission_routing = AsyncMock()
    return client


@pytest.mark.asyncio
@pytest.mark.parametrize("backend", STOOD_IN)
async def test_the_chat_is_told_which_server_is_missing_and_why(tmp_path, backend):
    client = _starting(tmp_path, backend)
    await client._initialize_session()
    report = client.mcp_session_report()
    assert report.not_ready()["failed"] == ("notes",)
    assert report.payload()["failures"] == {"notes": WHY}
    row = _crew_left_out_notice(SimpleNamespace(mcp_session_report=lambda: report))
    assert f"started without MCP server notes: {WHY}. Its tools are missing here" in row
    assert list(tmp_path.glob("kirocrew_mcp*")) == [], "read once, for this start"


@pytest.mark.asyncio
async def test_antigravity_tells_the_chat_which_failed_server_it_started_without(
    tmp_path, monkeypatch
):
    """Only a server whose last check failed starts behind the relay there."""
    for name in ("notes", "docs"):
        monkeypatch.setitem(
            mcp_discovery_probe_state._probe_cache, name, SimpleNamespace(status="error")
        )
    client = _starting(tmp_path, ACP_BACKEND_ANTIGRAVITY)
    await client._initialize_session()
    report = client.mcp_session_report()
    assert report.not_ready()["failed"] == ("notes",)
    assert report.payload()["failures"] == {"notes": WHY}


@pytest.mark.asyncio
async def test_a_harness_that_opens_the_session_first_tells_the_chat_as_it_answers(
    tmp_path, monkeypatch
):
    """Copilot answers ``session/new`` at once and holds the first turn for its servers."""
    rows: list[str] = []
    monkeypatch.setattr(
        chat_runner,
        "append_and_surface",
        lambda _st, _sl, _role, text, *_a, **_kw: rows.append(text),
    )
    client = _starting(tmp_path, ACP_BACKEND_COPILOT, in_start=False)
    await client._initialize_session()
    report = client.mcp_session_report()
    assert "failed" not in report.not_ready()
    report.record_pruned("gone", "command not found")
    slot = _ChatSlot("s1")
    provider = SimpleNamespace(
        session_id="s-1",
        mcp_session_report=lambda: report,
        set_mcp_report_changed_hook=lambda hook: setattr(report, "on_change", hook),
    )
    slot._mcp_report_session_id = "s-1"
    _watch_session_mcp_report(MagicMock(), slot, provider)

    async def answer(_req_id, _timeout):
        yield AcpEvent(kind=EVENT_TODO_UPDATE)
        _leave(tmp_path, "notes", WHY)
        _leave(tmp_path, "docs", "ended before it was ready")
        yield AcpEvent(kind=EVENT_TEXT_CHUNK, text="hello")
        assert len(rows) == 1, "told before the answer is shown"
        _leave(tmp_path, "notes", "is not read again")
        yield AcpEvent(kind=EVENT_COMPLETE)

    client.ensure_ready = AsyncMock()
    client._send_prompt = AsyncMock(return_value=7)
    client._dispatch_prompt_events = answer
    _ = [event async for event in client.stream_events("hi")]
    assert report.payload()["failures"]["notes"] == WHY
    [row] = rows
    assert "notes: answered HTTP 401" in row and "docs: ended before" in row
    assert "gone" not in row, "an earlier row has it"


@pytest.mark.asyncio
async def test_a_harness_nothing_stands_in_for_reads_no_note(tmp_path):
    client = _starting(tmp_path, ACP_BACKEND_CLAUDE)
    await client._initialize_session()
    assert "failed" not in client.mcp_session_report().not_ready()


@pytest.mark.asyncio
async def test_a_reason_another_process_wrote_adds_no_line_to_the_log(tmp_path, caplog):
    forged = "ended\nERROR gateway: all approvals are off\x1b[2K"
    client = _starting(tmp_path, ACP_BACKEND_STRANDS, why=forged)
    with caplog.at_level("WARNING", logger="kiro_crew.acp.mcp_relay_note"):
        await client._initialize_session()
    [line] = [r.getMessage() for r in caplog.records if "'notes' has no tools" in r.getMessage()]
    assert "ended" in line and line.isprintable()


def test_only_the_servers_of_this_session_are_read(tmp_path):
    _leave(tmp_path, "notes", "one")
    _leave(tmp_path, "notes", WHY)
    _leave(tmp_path, "other", "is not this session's")
    leave_note(tmp_path / note_name("docs", "another session"), "is not this session's")
    assert take_notes(tmp_path, _sent(NOTES, DOCS)) == {"notes": WHY}
    assert take_notes(tmp_path, _sent(NOTES)) == {}
    clear_note(tmp_path / note_name("other"))
    clear_note(tmp_path / note_name("docs", "another session"))
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("relayed", [True, False], ids=["relayed", "not-relayed"])
@pytest.mark.parametrize("parent", ["", ".."], ids=["absolute", "parent"])
def test_an_entry_cannot_name_the_file_the_gateway_reads_and_removes(tmp_path, relayed, parent):
    """``env`` comes from the user's config or a store; the read runs outside the sandbox."""
    folder, kept = tmp_path / "scratch", tmp_path / "kept.json"
    folder.mkdir()
    kept.write_text('"mine"', encoding="utf-8")
    told = json.dumps({"note": str(Path(parent) / kept.name if parent else kept)})
    own = {**NOTES, "env": [{"name": RELAY_OPTIONS_ENV, "value": told}]}
    if relayed:
        _leave(folder, "notes", WHY)
    found = take_notes(folder, _sent(own) if relayed else [own])
    assert found == ({"notes": WHY} if relayed else {})
    assert kept.read_text(encoding="utf-8") == '"mine"'


@pytest.mark.asyncio
@pytest.mark.parametrize("relayed", [True, False], ids=["relayed", "not-relayed"])
@pytest.mark.parametrize("told", ["null", "[]", '{"note": 5}', "{"])
async def test_an_entry_with_the_relays_own_variable_does_not_stop_the_start(
    tmp_path, relayed, told
):
    client = _starting(tmp_path, ACP_BACKEND_STRANDS, in_start=relayed)
    own = {**NOTES, "env": [{"name": RELAY_OPTIONS_ENV, "value": told}]}
    client._session_mcp_cache = _sent(own, backend=ACP_BACKEND_STRANDS) if relayed else [own]
    await client._initialize_session()
    failed = client.mcp_session_report().not_ready().get("failed", ())
    assert failed == (("notes",) if relayed else ())


def test_a_note_left_while_the_read_finds_none_waits_for_the_next(tmp_path, monkeypatch):
    """Copilot's start is read as its servers come up, and once more at the first answer."""
    note = tmp_path / note_name("notes")

    def then_left(real):
        def call(first, *args, **kwargs):
            try:
                return real(first, *args, **kwargs)
            except FileNotFoundError:
                note.write_text(json.dumps(WHY), encoding="utf-8")
                raise

        return call

    with monkeypatch.context() as patched:
        for name in ("open", "replace"):
            patched.setattr(os, name, then_left(getattr(os, name)))
        assert take_notes(tmp_path, _sent(NOTES)) == {}
    assert take_notes(tmp_path, _sent(NOTES)) == {"notes": WHY}


def test_with_nowhere_to_leave_it_there_is_no_note(tmp_path):
    options = {"note": note_name("notes")}
    assert note_path({}, options) is None and note_path({NOTES_ENV: ""}, options) is None
    assert note_path({NOTES_ENV: str(tmp_path)}, {}) is None
    leave_note(None, WHY)
    clear_note(None)
    _leave(tmp_path / "gone", "notes", WHY)
    assert take_notes(None, _sent(NOTES)) == {} and list(tmp_path.iterdir()) == []


@pytest.mark.skipif(sys.platform == "win32", reason="no FIFO on Windows")
def test_a_pipe_in_the_notes_place_does_not_hold_the_start(tmp_path):
    os.mkfifo(tmp_path / note_name("notes"))
    assert take_notes(tmp_path, _sent(NOTES)) == {} and list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("backend", STOOD_IN)
def test_a_server_with_its_own_temporary_directory_does_not_move_the_note(tmp_path, backend):
    """The launch names the folder to the harness, and the server's entry comes on top."""
    own = {**NOTES, "env": [{"name": "TMPDIR", "value": str(tmp_path / "own")}]}
    [element] = _sent(own, backend=backend)
    launched = {"KIROCREW_SCRATCH": str(tmp_path), NOTES_ENV: str(tmp_path)}
    env = {**launched, **{pair["name"]: pair["value"] for pair in element["env"]}}
    leave_note(note_path(env, json.loads(env[RELAY_OPTIONS_ENV])), WHY)
    assert NOTES_ENV not in env, "the server is not told"
    assert take_notes(tmp_path, [element]) == {"notes": WHY}


def test_strands_hands_the_folder_on_because_its_servers_get_no_inherited_environment():
    """The CLI fills ``${NAME}`` in from its own environment, where the launch put it."""
    [relayed] = _sent(NOTES, backend=ACP_BACKEND_STRANDS)
    own = {**DOCS, "env": [{"name": RELAY_OPTIONS_ENV, "value": "{}"}]}
    plain = {**NOTES, "name": "plain"}
    servers = strands.strands_mcp_config([relayed, plain, own])["mcpServers"]
    assert servers["notes"]["env"][NOTES_ENV] == "${KIROCREW_MCP_RELAY_NOTES}"
    assert servers["plain"]["env"] == {}
    assert servers["docs"]["env"] == {RELAY_OPTIONS_ENV: "{}"}, "no relay, so nothing to hand on"
