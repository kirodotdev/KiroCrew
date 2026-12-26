"""Every reader that redacts an MCP event row finds a credential an escape hides.

The row is one line whose data is JSON (``channel_host.deliver.mcp_event_text``), where a
line break is written as an escape. Each reader below is the function that a surface
serves the row through.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

import pytest

from kiro_crew.channel_host.deliver import mcp_event_text
from kiro_crew.history import ConversationLog
from kiro_crew.testing.synthetic_credentials import ALNUM, synth

_TOKEN = "hf_" + synth(34, ALNUM)
_ROW = mcp_event_text(
    "gh", {"eventId": "e1", "name": "push", "data": {"note": f"needle\n{_TOKEN}", "path": "a[0]"}}
)
_KEY = "dashboard:chat-1"


def _socket(row: str) -> str:
    from kiro_crew.dashboard.redaction_audience import for_socket

    frame = {"type": "chat_message", "data": {"slot": "chat-1", "role": "user", "content": row}}
    return for_socket({}, json.dumps(frame), owner=False) or ""


def _stream(row: str) -> str:
    from kiro_crew.dashboard.chat_utils import _build_stream_chunk

    return _build_stream_chunk({"role": "user", "content": row})


def _thread_parent(row: str) -> str:
    from kiro_crew.dashboard.chat_threads import _parent_payload

    return str(_parent_payload({"role": "user", "content": row})["content"])


def _side(row: str) -> str:
    from kiro_crew.dashboard.handlers.side import _wire_side_row

    return str(_wire_side_row({"role": "user", "content": row})["content"])


def _mirror(row: str) -> str:
    from kiro_crew.dashboard.chat_turn.recipient import _prepare_mirror_msg

    return _prepare_mirror_msg(row)


def _sidebar(row: str) -> str:
    from kiro_crew.dashboard.chat_utils_display import _redacted_preview

    return _redacted_preview(row, 2000)


def _chat_items(row: str) -> str:
    from kiro_crew.dashboard.crew_api_chat_items import _redacted

    return _redacted(row, field="user")


def _archive(row: str) -> str:
    from kiro_crew.security import redact

    # The archive route redacts the file's text: the row is JSON inside JSON there.
    line = json.dumps({"role": "user", "content": row, "ts": "t"}) + "\n"
    shown = redact(line * 2)
    return "".join(json.loads(part)["content"] for part in shown.splitlines())


def _status_read(row: str) -> str:
    from kiro_crew.security import redact_and_truncate

    return redact_and_truncate(row, 4000)


def _search(row: str) -> str:
    from kiro_crew.search_shown_text import installed_text, shown_text

    return shown_text(row) + installed_text(row)


def _snippet(row: str) -> str:
    from kiro_crew.mcp_core_parts.history import _extract_history_snippet

    return _extract_history_snippet([{"role": "user", "content": row}], "needle")


def _history_tool(row: str) -> str:
    from kiro_crew.mcp_core_parts.history import _redact_history_output

    return _redact_history_output(f"user: {row}\n")


def _compaction(row: str) -> str:
    from kiro_crew.context import background_compaction_text

    return background_compaction_text([{"role": "user", "content": row}])


def _app(row: str) -> str:
    from kiro_crew.apps.app_redaction import redacted_for_app

    return redacted_for_app(row)


def _memory(row: str) -> str:
    from kiro_crew.dashboard.handlers._shared import _redact_memory_field

    return str(_redact_memory_field(row))


_READERS: dict[str, Callable[[str], str]] = {
    "non-owner socket": _socket,
    "chat stream": _stream,
    "thread parent": _thread_parent,
    "side row": _side,
    "channel mirror": _mirror,
    "chat list preview": _sidebar,
    "chat items": _chat_items,
    "archive": _archive,
    "session read": _status_read,
    "search": _search,
    "search snippet": _snippet,
    "history tool": _history_tool,
    "compaction": _compaction,
    "app": _app,
    "external memory": _memory,
}


@pytest.mark.parametrize("reader", _READERS.values(), ids=_READERS)
def test_a_reader_hides_a_credential_after_an_escape(reader: Callable[[str], str]) -> None:
    shown = reader(_ROW)
    assert _TOKEN not in shown
    assert "REDACTED" in shown


def test_a_row_saved_as_sent_is_hidden_by_what_reads_the_transcript(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.context import build_session_replay
    from kiro_crew.security import redact

    # A chat's save keeps a prompt row as it came (``slot_persistence.message_entries``).
    monkeypatch.setattr("kiro_crew.history._redact_at_write_boundary", lambda _r, c: c)
    log = ConversationLog(base_dir=tmp_path)
    log.append(_KEY, "user", _ROW)
    log.append(_KEY, "assistant", "ok")
    assert log.read_messages(_KEY)[0]["content"] == _ROW
    shown = [
        build_session_replay(log, _KEY) or "",
        build_session_replay(log, _KEY, clip_newest=True) or "",
        log.last_message_preview(_KEY, sanitize=redact),
        json.dumps(log.search_sessions("needle")),
    ]
    assert all(_TOKEN not in text for text in shown)
    assert all("REDACTED" in text for text in shown[:2])
