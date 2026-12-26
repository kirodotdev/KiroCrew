"""``parse_cls_meta`` runs ``json.loads`` only on a ``cls`` that can be a JSON object.

Every row a turn broadcasts (``chat_message_note``) and every row a history
render prepares (``_prepare_messages``) passes its ``cls`` through
``parse_cls_meta``. Most rows carry a CSS class string ("msg msg-u",
"msg msg-tool"), for which a ``json.loads`` can only fail.
"""

from __future__ import annotations

import json
import sys

import pytest

from kiro_crew.dashboard.chat_utils_display import _prepare_messages
from kiro_crew.dashboard.state_parts.transcript_rows import chat_message_note, parse_cls_meta
from kiro_crew.security import redact_credentials
from kiro_crew.testing.synthetic_credentials import github_classic

_PERMISSION = json.dumps({"request_id": "req-1", "tool_input": "ls", "resolved": False})


def _rows(turns: int) -> list[dict]:
    rows = []
    for i in range(turns):
        rows.append({"role": "user", "content": f"question {i}", "ts": "1", "cls": "msg msg-u"})
        rows.append(
            {"role": "tool", "content": f"Tool: read_{i}", "ts": "1", "cls": "msg msg-tool"}
        )
        rows.append({"role": "assistant", "content": f"answer {i}", "ts": "1", "cls": "msg msg-a"})
    rows.append({"role": "permission", "content": "Allow ls?", "ts": "1", "cls": _PERMISSION})
    return rows


def _cls_parses(monkeypatch) -> list[str]:
    """Record each ``cls`` that ``parse_cls_meta`` hands to ``json.loads``."""
    parsed: list[str] = []
    real_loads = json.loads

    def _loads(text, *args, **kwargs):
        if sys._getframe(1).f_code.co_name == "parse_cls_meta":
            parsed.append(text)
        return real_loads(text, *args, **kwargs)

    monkeypatch.setattr(json, "loads", _loads)
    return parsed


@pytest.mark.parametrize("turns", [10, 130])
def test_history_render_parses_only_object_cls_values(monkeypatch, turns):
    rows = _rows(turns)
    parsed = _cls_parses(monkeypatch)

    prepared = _prepare_messages(rows, False, live_child="")

    assert parsed == [_PERMISSION], (
        f"one history render of {len(rows)} rows ran json.loads on {len(parsed)} cls values; "
        "only the permission row's cls is a JSON object"
    )
    permission = [m for m in prepared if m["role"] == "permission"]
    assert permission and permission[0]["meta"]["approval_id"] == "req-1"


@pytest.mark.parametrize("turns", [10, 130])
def test_broadcast_notes_parse_only_object_cls_values(monkeypatch, turns):
    rows = _rows(turns)
    parsed = _cls_parses(monkeypatch)

    notes = [chat_message_note("chat-1", row) for row in rows]

    assert parsed == [_PERMISSION], (
        f"broadcasting {len(rows)} rows ran json.loads on {len(parsed)} cls values; "
        "only the permission row's cls is a JSON object"
    )
    assert notes[-1]["meta"]["approval_id"] == "req-1"
    assert all(note["cls"] == row["cls"] for note, row in zip(notes, rows))
    assert all("meta" not in note for note in notes[:-1])


@pytest.mark.parametrize(
    "cls_val, expected",
    [
        ("", None),
        ("msg msg-a", None),
        ("[1, 2]", None),
        ("null", None),
        ('"text"', None),
        ("42", None),
        ("{not json", None),
        (' \n\t{"request_id": "r-1", "state": "x"}', {"approval_id": "r-1", "state": "x"}),
    ],
)
def test_meta_is_unchanged_for_every_cls_shape(cls_val, expected):
    assert parse_cls_meta(cls_val) == expected


def test_whitespace_led_object_still_redacts_tool_input():
    secret = github_classic()
    tool_input = f"curl -H 'Authorization: Bearer {secret}'"

    meta = parse_cls_meta("  " + json.dumps({"tool_input": tool_input}))

    assert meta is not None
    assert secret not in meta["tool_input"]
    assert meta["tool_input"] == redact_credentials(tool_input)[0]
