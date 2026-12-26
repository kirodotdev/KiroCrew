"""The storage inventory's image count includes the images a tool returned.

kiro-cli stores a tool's image (a screenshot, a rendered page) one level deeper
than a prompt's: ``.data.content[i].data.content[j]``, inside an outer block of
kind ``toolResult`` (the shape ``session_image_repair`` documents from a survey
of real transcripts). A ``Compaction`` snapshot repeats earlier images and is
not counted again.
"""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

import pytest

from kiro_crew.session_digest import SessionDigest, digest


def _image() -> dict:
    return {"kind": "image", "data": {"format": "png", "source": {"kind": "bytes", "data": [137]}}}


def _tool_result(blocks: list, data: object = None) -> dict:
    inner = {"toolUseId": "toolu_1", "content": blocks, "status": "success"}
    return {"kind": "toolResult", "data": inner if data is None else data}


def _record(kind: str, content: list) -> dict:
    return {"version": "1", "kind": kind, "data": {"message_id": "m", "content": content}}


def _digest_of(tmp_path: Path, lines: list[str]) -> SessionDigest:
    cli = tmp_path / "cli"
    cli.mkdir()
    (cli / "sid-shots.jsonl").write_text("".join(f"{line}\n" for line in lines), encoding="utf-8")
    with (
        patch("kiro_crew.session_digest.data_home", return_value=tmp_path),
        patch("kiro_crew.session_digest.kiro_sessions_dir", return_value=cli),
    ):
        return digest("sid-shots", (), "sid-shots")


def test_images_returned_by_tools_are_counted(tmp_path: Path) -> None:
    prompt = _record("Prompt", [{"kind": "text", "data": "Screenshot the page"}, _image()])
    # Twenty screenshot tool calls, one image each.
    shots = [
        _record("ToolResults", [_tool_result([{"kind": "text", "data": "taken"}, _image()])])
        for _ in range(20)
    ]
    # A compaction snapshot that repeats the prompt's image: already counted.
    compaction = {
        "version": "1",
        "kind": "Compaction",
        "data": {"messages_snapshot": [{"role": "user", "content": [_image()]}]},
    }

    result = _digest_of(tmp_path, [json.dumps(r) for r in [prompt, *shots, compaction]])

    # 1 attached by the person + 20 returned by the screenshot tool.
    assert result.images == 21
    assert result.turns == 1


@pytest.mark.parametrize(
    ("record", "images"),
    [
        pytest.param(
            _record("ToolResults", [_tool_result([_image(), _image(), _image()])]),
            3,
            id="three-images-in-one-tool-result",
        ),
        pytest.param(
            _record("ToolResults", [_tool_result([{"kind": "text", "data": _image()}])]),
            0,
            id="image-shaped-text-payload",
        ),
        pytest.param(
            _record("ToolResults", [_tool_result([], data=[_image()])]),
            0,
            id="tool-result-data-not-an-object",
        ),
        pytest.param(
            {
                "version": "1",
                "kind": "Compaction",
                "data": {
                    "messages_snapshot": [{"role": "user", "content": [_tool_result([_image()])]}]
                },
            },
            0,
            id="compaction-repeating-a-tool-image",
        ),
    ],
)
def test_tool_result_shapes(tmp_path: Path, record: dict, images: int) -> None:
    assert _digest_of(tmp_path, [json.dumps(record)]).images == images


def test_a_line_nested_past_the_recursion_limit_reads_without_raising(tmp_path: Path) -> None:
    # Real logs nest one level. The log is agent-writable, and a walk that
    # recursed per container would raise on this line wherever json parses it.
    block = json.dumps(_image())
    for _ in range(1000):
        block = '{"kind": "toolResult", "data": {"content": [' + block + "]}}"
    line = '{"version": "1", "kind": "ToolResults", "data": {"content": [' + block + "]}}"

    assert _digest_of(tmp_path, [line]).images == 0
