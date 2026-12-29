"""A kiro-cli write whose ``path`` argument is relative to the session's folder.

kiro-cli resolves it against the folder the session runs in; its v3 engine names that
file in the diff block as an absolute ``file://`` URI. The snapshot must read that file,
as ``_anchored`` does for other harnesses, never a same-named file under the gateway's
working directory. Each test counts the snapshots one call's frames record for each.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from file_change_snapshots_helpers import short_tmp_dir_fixture  # noqa: F401

from kiro_crew.acp._dispatch_parts.session_update_parser import parse_session_update
from kiro_crew.acp.types import EVENT_TOOL_CALL, EVENT_TOOL_CALL_UPDATE
from kiro_crew.dashboard.chat_runner import _snapshot_tool_writes

BEFORE = "one\ntwo\nthree\n"


def _frames(call_id: str, args: dict[str, Any], block_path: str) -> list[dict[str, Any]]:
    call = {"toolCallId": call_id, "rawInput": args}
    pending = {"title": "Write File", "kind": "edit", "status": "pending"}
    diff = {"type": "diff", "path": block_path, "oldText": BEFORE, "newText": "x"}
    return [
        {**call, **pending, "sessionUpdate": "tool_call"},
        {**call, "sessionUpdate": "tool_call_update", "status": "completed", "content": [diff]},
    ]


def _snapshots(frames: list[dict[str, Any]], cwd: str) -> list[dict]:
    out: list[dict] = []
    for frame in frames:
        for event in parse_session_update(frame):
            if event.kind in (EVENT_TOOL_CALL, EVENT_TOOL_CALL_UPDATE):
                out.extend(_snapshot_tool_writes(event, cwd))
    return out


@pytest.fixture
def layout(short_tmp_dir: Path, monkeypatch):
    """A session folder holding ``src/a.txt`` and a gateway folder with a decoy of that name."""
    session = short_tmp_dir / "session"
    target = session / "src" / "a.txt"
    target.parent.mkdir(parents=True)
    target.write_text(BEFORE, encoding="utf-8")
    gateway = short_tmp_dir / "gateway"
    decoy = gateway / "src" / "a.txt"
    decoy.parent.mkdir(parents=True)
    decoy.write_text("one\nTWO\nother\n", encoding="utf-8")
    monkeypatch.chdir(gateway)
    return session, target, decoy


@pytest.mark.parametrize(
    ("args", "block"),
    [
        pytest.param({"path": "src/a.txt", "text": "x"}, "uri", id="v3-fs_write"),
        pytest.param({"path": "./src/a.txt", "text": "x"}, "uri", id="v3-fs_write-dot"),
        pytest.param(
            {"path": "src/a.txt", "oldStr": "two", "newStr": "TWO", "replace_all": False},
            "uri",
            id="v3-str_replace",
        ),
        pytest.param({"path": "src/a.txt", "text": "x"}, "src/a.txt", id="v3-relative-block"),
        pytest.param(
            {"command": "create", "path": "src/a.txt", "file_text": "x"}, "src/a.txt", id="create"
        ),
        pytest.param(
            {"command": "strReplace", "path": "src/a.txt", "oldStr": "two", "newStr": "TWO"},
            "uri",
            id="strReplace",
        ),
    ],
)
def test_a_relative_kiro_path_records_the_session_file(layout, args, block):
    session, target, decoy = layout
    block_path = target.as_uri() if block == "uri" else block
    snaps = _snapshots(_frames("call-1", args, block_path), str(session))
    written = [s for s in snaps if Path(s["canonical_path"]) == target.resolve()]
    wrong = [s for s in snaps if Path(s["canonical_path"]) == decoy.resolve()]
    assert len(wrong) == 0, "a snapshot read the gateway folder's file of that name"
    assert len(written) >= 1, "the call names the session's file; it must be recorded"
    assert written[-1]["content"] == BEFORE
    assert Path(written[-1]["path"]) == target


def test_an_absolute_kiro_path_is_unchanged(layout):
    session, target, _ = layout
    snaps = _snapshots(
        _frames("call-2", {"path": str(target), "text": "x"}, target.as_uri()), str(session)
    )
    assert len(snaps) == 1 and snaps[0]["content"] == BEFORE
    assert snaps[0]["path"] == str(target)
