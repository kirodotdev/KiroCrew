"""A tool result carrying an image puts no base64 into the Output tab or the transcript row.

Contract: the dashboard's tool row reads ``AcpEvent.tool_output``, which either
tool-result parser builds from a ``tool_call_update`` -- the dispatch parser
(``acp._dispatch_parts.tool_result_events._build_tool_result_event``, reached through
``parse_session_update``) and the streaming one (``AcpClient._extract_tool_call_update``).
For every frame below, both parsers' ``tool_output`` holds the result's text and none
of the image's base64; where a parser serialises a result object it does not otherwise
read, each image value is ``IMAGE_DATA_OMITTED``. Parsing never changes the frame.

The KAS frames start from a recorded completion of an MCP tool call
(``test/fixtures/acp_frames/kas/client-meta-settings-live.jsonl``: ``content`` holds a
text block, ``rawOutput`` is the flat ``{response, imageBase64Urls, message}``). No
recorded KAS frame carries an image, so the image is added where the code reads one:
an ACP image block in ``content`` (wrapped, or bare) and a data URL in
``rawOutput.imageBase64Urls``. The kiro-cli frame is ``rawOutput.items[].Json`` holding
an MCP result, and the codex frame is ``rawOutput.result`` holding one; both are built
from the shapes the parsers read.
"""

from __future__ import annotations

import base64
import copy
import json
from pathlib import Path
from typing import Any

import pytest

from kiro_crew.acp._dispatch import parse_session_update
from kiro_crew.acp._dispatch_parts.tool_result_events import IMAGE_DATA_OMITTED
from kiro_crew.acp.client import AcpClient
from kiro_crew.acp.types import EVENT_TOOL_RESULT, JsonRpcMessage
from kiro_crew.testing.fake_computer_use import FAKE_JPEG_BYTES

_B64 = base64.b64encode(FAKE_JPEG_BYTES).decode("ascii")
_DATA_URL = f"data:image/jpeg;base64,{_B64}"
_TEXT = "App=Finder\nScreenshot: /spool/shot.jpeg\nThe screenshot is attached as an image."
_KAS_RECORDING = (
    Path(__file__).parent / "fixtures" / "acp_frames" / "kas" / "client-meta-settings-live.jsonl"
)

_TEXT_ENTRY = {"type": "content", "content": {"type": "text", "text": _TEXT}}
_WRAPPED_IMAGE = {
    "type": "content",
    "content": {"type": "image", "data": _B64, "mimeType": "image/jpeg"},
}
_BARE_IMAGE = {"type": "image", "data": _B64, "mimeType": "image/jpeg"}
_MCP_IMAGE = {"type": "image", "data": _B64, "mimeType": "image/jpeg"}


def _recorded_kas_completion() -> dict[str, Any]:
    """The one completed ``tool_call_update`` in the KAS recording."""
    found = []
    for line in _KAS_RECORDING.read_text(encoding="utf-8").splitlines():
        update = json.loads(line).get("params", {}).get("update", {})
        if (
            update.get("sessionUpdate") == "tool_call_update"
            and update.get("status") == "completed"
        ):
            found.append(update)
    assert len(found) == 1
    recorded = found[0]
    assert set(recorded["rawOutput"]) == {"response", "imageBase64Urls", "message"}
    return recorded


def _kas_frame(content: list[dict[str, Any]] | None) -> dict[str, Any]:
    frame = copy.deepcopy(_recorded_kas_completion())
    frame["title"] = "@kirocrew-computer/computer_get_state"
    frame["rawOutput"] = {"response": _TEXT, "imageBase64Urls": [_DATA_URL], "message": _TEXT}
    if content is None:
        del frame["content"]
    else:
        frame["content"] = content
    return frame


def _outputs(frame: dict[str, Any]) -> dict[str, str]:
    """Both parsers' ``tool_output`` for one frame, checking neither changes it."""
    before = copy.deepcopy(frame)
    results = [e for e in parse_session_update(frame) if e.kind == EVENT_TOOL_RESULT]
    assert len(results) == 1
    streamed = AcpClient()._extract_tool_call_update(JsonRpcMessage(params={"update": frame}))
    assert streamed is not None
    assert frame == before
    return {"dispatch": results[0].tool_output, "client": streamed.tool_output}


def _assert_no_base64(output: str) -> None:
    assert _B64[:48] not in output
    assert _B64[-48:] not in output
    assert "base64," not in output


@pytest.mark.parametrize(
    "content",
    [[_TEXT_ENTRY, _WRAPPED_IMAGE], [_BARE_IMAGE, _TEXT_ENTRY], [_TEXT_ENTRY]],
    ids=["text-then-image-block", "bare-image-block-first", "text-block-only"],
)
def test_a_kas_completion_with_a_text_block_shows_the_text_alone(content):
    for parser, output in _outputs(_kas_frame(content)).items():
        assert output == _TEXT, parser


@pytest.mark.parametrize(
    "content", [[_WRAPPED_IMAGE], None], ids=["image-block-only", "no-content"]
)
def test_a_kas_completion_without_a_text_block_serialises_its_output_without_the_image(content):
    for parser, output in _outputs(_kas_frame(content)).items():
        _assert_no_base64(output)
        assert json.loads(output) == {
            "response": _TEXT,
            "imageBase64Urls": [IMAGE_DATA_OMITTED],
            "message": _TEXT,
        }, parser


_OMITTED_MCP_IMAGE = {"type": "image", "data": IMAGE_DATA_OMITTED, "mimeType": "image/jpeg"}
_MCP_TEXT = {"type": "text", "text": _TEXT}


@pytest.mark.parametrize(
    ("blocks", "expected"),
    [
        # The dispatch parser reads an MCP result's text and shows nothing for an
        # envelope of images alone (``_image_only_envelope``); the streaming one
        # serialises it.
        ([_MCP_TEXT, _MCP_IMAGE], {"dispatch": _TEXT, "client": [_MCP_TEXT, _OMITTED_MCP_IMAGE]}),
        ([_MCP_IMAGE], {"dispatch": "", "client": [_OMITTED_MCP_IMAGE]}),
    ],
    ids=["text-and-image", "image-only"],
)
def test_a_kiro_cli_json_item_carrying_an_image_shows_no_base64(blocks, expected):
    frame = {
        "sessionUpdate": "tool_call_update",
        "toolCallId": "tc-kiro-cli",
        "status": "completed",
        "rawOutput": {"items": [{"Json": {"content": blocks}}]},
    }
    for parser, output in _outputs(frame).items():
        _assert_no_base64(output)
        want = expected[parser]
        if isinstance(want, str):
            assert output == want, parser
        else:
            assert json.loads(output) == {"content": want}, parser


#: A block that carries ``data`` but is not an image: the scrub must leave it alone.
_AUDIO = {"type": "audio", "data": "UklGRgAAAABXQVZF", "mimeType": "audio/wav"}


@pytest.mark.parametrize(
    "raw_output",
    [
        {"items": [{"Json": {"content": [_AUDIO]}}]},
        {"response": "ok", "message": "ok", "data": "QUJD"},
        {"result": {"content": [_AUDIO], "data": "QUJD"}, "error": None},
        {"response": "ok", "imageBase64Urls": [], "content": "not-a-list"},
    ],
    ids=["kiro-cli-json-audio", "kas-flat-no-image", "codex-audio", "empty-image-list"],
)
def test_a_result_without_an_image_field_is_serialised_as_before(raw_output):
    """Byte for byte the dump an unscrubbed object gives, on both parsers."""
    frame = {
        "sessionUpdate": "tool_call_update",
        "toolCallId": "tc-no-image",
        "status": "completed",
        "rawOutput": raw_output,
    }
    dumped = raw_output["items"][0]["Json"] if "items" in raw_output else raw_output
    want = json.dumps(dumped, default=str)
    for parser, output in _outputs(frame).items():
        assert output == want, parser


def test_a_codex_result_carrying_only_an_image_shows_no_base64():
    frame = {
        "sessionUpdate": "tool_call_update",
        "toolCallId": "tc-codex",
        "status": "completed",
        "rawOutput": {"result": {"content": [_MCP_IMAGE]}, "error": None},
    }
    outputs = _outputs(frame)
    # The dispatch parser shows nothing for an envelope of images alone.
    assert outputs["dispatch"] == ""
    _assert_no_base64(outputs["client"])
    assert json.loads(outputs["client"])["result"]["content"] == [
        {"type": "image", "data": IMAGE_DATA_OMITTED, "mimeType": "image/jpeg"}
    ]
