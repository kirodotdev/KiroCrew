"""A long ``get_chat_session(crew=...)`` read fits the tool-reply cut, as the local read does.

The tool layer keeps the first ``MAX_RESPONSE_LEN`` characters of a sanitized reply. The
local read keeps the oldest whole messages and names the ``max_messages`` that reads the
rest; the crew read renders the same rows, so a long one must do the same, and a
reply that fits, or holds one message, must not change.
"""

from __future__ import annotations

import re
from typing import Any

import pytest

from kiro_crew import mcp_core
from kiro_crew.mcp_tools import sessions as s
from kiro_crew.validation import MAX_RESPONSE_LEN, build_tool_response, sanitize_string

#: The already-verified caller key the crew helpers require (see test_crew_scoped_session_reads).
KEY = "dashboard:ui"
_ROW = re.compile(r"\*\*(?:User|Assistant):\*\* \[m(\d+)\] ")
_READ_REST = re.compile(
    r"Call get_chat_session again with the same arguments and max_messages=(\d+) to read "
    r"the last \1;"
)
_HEADER = "\U0001f4dc Conversation `dashboard:1` on crew 'chick':"


def _messages(sizes: list[int]) -> tuple[list[dict[str, str]], list[str]]:
    """The crew route's messages, user and assistant in turn, and each one's reply line."""
    messages, rows = [], []
    for n, size in enumerate(sizes):
        role = "user" if n % 2 == 0 else "assistant"
        text = f"[m{n}] " + "x" * size
        messages.append({"role": role, "content": text})
        rows.append(f"**{role.title()}:** {text}")
    return messages, rows


def _read(monkeypatch: pytest.MonkeyPatch, messages: list[dict[str, str]], max_messages: int):
    """The helper's reply, and the text a caller receives after the cut."""

    def _get(path: str, *_a: Any, **_kw: Any) -> dict[str, Any]:
        assert path.startswith("/api/crew-sessions/read?")
        return {"messages": messages}

    monkeypatch.setattr(mcp_core, "_get", _get)
    out = s._crew_get_session("chick", "dashboard:1", max_messages, KEY)
    return out, build_tool_response(out)["content"][0]["text"]


def _as_rendered_today(rows: list[str]) -> str:
    """The crew read's plain rendering, written out here on purpose as the oracle a
    reply that is not fitted must match byte for byte."""
    lines = [_HEADER, ""]
    for row in rows:
        lines += [row, ""]
    return mcp_core._redact_history_output("\n".join(lines))


@pytest.mark.parametrize(
    "sizes,max_messages",
    [
        ([1500, 3500] * 25, 50),
        ([2000] * 50, 50),
        ([1000] * 200, 200),
    ],
    ids=["worker-chat-50x2500", "50x2000", "200x1000"],
)
def test_a_long_crew_read_arrives_whole_and_names_the_rest(
    monkeypatch: pytest.MonkeyPatch, sizes: list[int], max_messages: int
) -> None:
    messages, rows = _messages(sizes)
    out, sent = _read(monkeypatch, messages, max_messages)

    shown = []
    for line in sent.splitlines():
        if match := _ROW.match(line):
            shown.append(int(match.group(1)))
            # The dots stand for the reply text around the row, so sanitizing does not
            # trim the row's own edges as it would a string on its own.
            whole = sanitize_string(f".{rows[shown[-1]]}.")[1:-1]
            assert line == whole, f"message {shown[-1]} arrived cut"
    assert len(out) <= MAX_RESPONSE_LEN, f"the reply is {len(out)} characters, past the cut"
    assert shown == list(range(len(shown))), "the reply keeps the oldest messages in order"
    rest = _READ_REST.search(sent)
    assert rest is not None, f"{len(rows) - len(shown)} newer messages left out with no note"
    assert int(rest.group(1)) == len(rows) - len(shown)


@pytest.mark.parametrize(
    "sizes", [[500] * 10, [9000] * 10], ids=["10x500", "10x9000-just-under-the-cut"]
)
def test_a_crew_read_that_fits_is_unchanged(
    monkeypatch: pytest.MonkeyPatch, sizes: list[int]
) -> None:
    messages, rows = _messages(sizes)
    out, sent = _read(monkeypatch, messages, 50)

    assert out == _as_rendered_today(rows)
    assert [int(m.group(1)) for m in _ROW.finditer(sent)] == list(range(len(rows)))
    assert _READ_REST.search(sent) is None


def test_a_one_message_crew_read_goes_out_as_today(monkeypatch: pytest.MonkeyPatch) -> None:
    messages, rows = _messages([150_000])
    out, _sent = _read(monkeypatch, messages, 50)

    assert out == _as_rendered_today(rows)
