"""File-change snapshots for OpenCode's ``apply_patch`` tool, whose arguments are ``{patchText}``.

OpenCode offers ``apply_patch`` in place of ``write`` and ``edit`` to GPT models, and
MiMo Code ships the same tool with the same envelope under ``patch_text``
(``acp/harness_tool_names.HARNESS_PARAM_ALIASES``). The call's ``rawInput`` is an
object holding the ``*** Begin Patch`` envelope, which Crew's edit gates and the
Git tab already read (``platform.tool_paths.edit_target_strings``, security.md
"OpenCode's apply_patch carries its targets inside rawInput.patchText"). Copilot
sends the same envelope as a bare string, and its files get a card; these frames
must give one too, with each file's before read from disk before the write.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from file_change_snapshots_helpers import short_tmp_dir_fixture  # noqa: F401
from file_change_snapshots_helpers import _LANDS, _persisted_meta, _snapshot_turn
from turn_harness import Do

from kiro_crew.acp._dispatch_parts.session_update_parser import parse_session_update
from kiro_crew.acp.types import AcpEvent


def _patch(updated: Path, added: Path, deleted: Path) -> str:
    return (
        "*** Begin Patch\n"
        f"*** Update File: {updated}\n"
        "@@\n"
        " one\n"
        "-two\n"
        "+TWO\n"
        f"*** Add File: {added}\n"
        "+fresh\n"
        f"*** Delete File: {deleted}\n"
        "*** End Patch"
    )


def _frames(key: str, patch: str) -> list[dict[str, Any]]:
    """OpenCode's frame order for a tool call (``opencode/write-edit-live.jsonl``)."""
    return [
        {
            "sessionUpdate": "tool_call",
            "toolCallId": "call_1_0",
            "title": "apply_patch",
            "kind": "edit",
            "status": "pending",
            "locations": [],
            "rawInput": {},
        },
        {
            "sessionUpdate": "tool_call_update",
            "toolCallId": "call_1_0",
            "status": "in_progress",
            "kind": "edit",
            "title": "apply_patch",
            "locations": [],
            "rawInput": {key: patch},
        },
    ]


def _completed() -> dict[str, Any]:
    return {
        "sessionUpdate": "tool_call_update",
        "toolCallId": "call_1_0",
        "status": "completed",
        "title": "apply_patch",
        "content": [{"type": "content", "content": {"type": "text", "text": "Success."}}],
        "rawOutput": {"output": "Success."},
    }


def _events(frames: list[dict[str, Any]]) -> list[AcpEvent]:
    events: list[AcpEvent] = []
    for frame in frames:
        parsed = parse_session_update(frame)
        assert parsed, frame
        events.extend(parsed)
    return events


@pytest.mark.asyncio
@pytest.mark.parametrize("key", ["patchText", "patch_text"], ids=["opencode", "mimocode"])
async def test_an_apply_patch_turn_attaches_each_file_it_changed(short_tmp_dir: Path, key: str):
    updated = short_tmp_dir / "a.txt"
    added = short_tmp_dir / "b.txt"
    deleted = short_tmp_dir / "c.txt"
    updated.write_text("one\ntwo\n")
    deleted.write_text("gone\n")

    def _apply(_ctx: Any) -> None:
        # What the tool does once it is approved, after the frames above.
        updated.write_text("one\nTWO\n")
        added.write_text("fresh\n")
        deleted.unlink()

    record = await _snapshot_turn(
        *_events(_frames(key, _patch(updated, added, deleted))),
        Do(_apply),
        *_events([_completed()]),
        *_LANDS,
    )
    changes = _persisted_meta(record, "done").get("file_changes")
    assert changes, "the apply_patch turn's reply carries no file-change card"
    by_path = {Path(c["path"]): c for c in changes}
    assert set(by_path) == {updated, added, deleted}
    assert (by_path[updated]["before"], by_path[updated]["after"]) == ("one\ntwo\n", "one\nTWO\n")
    assert (by_path[added]["before"], by_path[added]["after"]) == ("", "fresh\n")
    assert (by_path[deleted]["before"], by_path[deleted]["after"]) == ("gone\n", "")
    assert not any(c.get("truncated") or c.get("content_omitted") for c in changes)


@pytest.mark.asyncio
async def test_a_patch_object_with_another_key_is_not_read(short_tmp_dir: Path):
    # Only the envelope alone is the tool's shape; an MCP-like tool that also
    # takes a patch string among other arguments is not snapshotted.
    f = short_tmp_dir / "a.txt"
    f.write_text("one\ntwo\n")
    frames = _frames("patchText", _patch(f, short_tmp_dir / "b.txt", short_tmp_dir / "c.txt"))
    frames[1]["rawInput"]["mode"] = "dry-run"
    record = await _snapshot_turn(*_events(frames), *_events([_completed()]), *_LANDS)
    assert not _persisted_meta(record, "done").get("file_changes")
