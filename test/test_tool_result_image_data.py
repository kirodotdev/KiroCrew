"""A tool result carrying an image puts no base64 into the Output tab or the transcript row.

Contract: the dashboard's tool row reads ``AcpEvent.tool_output``, which either
tool-result parser builds from a ``tool_call_update`` -- the dispatch parser
(``acp._dispatch_parts.tool_result_events._build_tool_result_event``, reached through
``parse_session_update``) and the streaming one (``AcpClient._extract_tool_call_update``).
For every frame below, both parsers' ``tool_output`` holds the result's text and none
of the image's base64; where a parser serialises a result object it does not otherwise
read, each image value is ``[image data omitted]``. Parsing never changes the frame.

The KAS frames start from a recorded completion of an MCP tool call
(``test/fixtures/acp_frames/kas/client-meta-settings-live.jsonl``: ``content`` holds a
text block, ``rawOutput`` is the flat ``{response, imageBase64Urls, message}``). No
recorded KAS frame carries an image, so the image is added where the code reads one:
an ACP image block in ``content`` (wrapped, or bare) and a data URL in
``rawOutput.imageBase64Urls``. The kiro-cli frame is ``rawOutput.items[].Json`` holding
an MCP result, and the codex frame is ``rawOutput.result`` holding one; both are built
from the shapes the parsers read. The kiro-cli session JSONL line is the ``ToolResults``
record ``AcpClient._jsonl_tool_results`` reads back.
"""

from __future__ import annotations

import base64
import copy
import json
from pathlib import Path
from typing import Any

import pytest

from kiro_crew.acp._dispatch import parse_session_update
from kiro_crew.acp.client import AcpClient
from kiro_crew.acp.types import EVENT_TOOL_RESULT, JsonRpcMessage
from kiro_crew.testing.fake_computer_use import FAKE_JPEG_BYTES

#: What an image's base64 reads as in a serialised result (docs/architecture/mcp.md).
IMAGE_DATA_OMITTED = "[image data omitted]"
_B64 = base64.b64encode(FAKE_JPEG_BYTES).decode("ascii")
_DATA_URL = f"data:image/jpeg;base64,{_B64}"
_TEXT = "Saved a screenshot of the page to /spool/shot.jpeg."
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
    frame["title"] = "@kirocrew-core/browser"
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


#: What any other binary value reads as in a serialised result.
BINARY_DATA_OMITTED = "[binary data omitted]"
_AUDIO = {"type": "audio", "data": _B64, "mimeType": "audio/wav"}
_OMITTED_AUDIO = {**_AUDIO, "data": BINARY_DATA_OMITTED}


@pytest.mark.parametrize(
    "raw_output",
    [
        {"response": "ok", "message": "ok", "data": "QUJD"},
        {"result": {"data": "QUJD", "blob": "QUJD"}, "error": None},
        {"response": "ok", "imageBase64Urls": [], "content": "not-a-list"},
        {"response": "data: 42", "url": "data:text/plain,hello", "type": "text", "data": "x"},
        {"response": 'data: {"thumbnail":"data:image/png;base64,QUJD","status":"failed"}'},
        {"response": 'data:application/json;{"thumb":"x;base64,QUJD","status":"failed"}'},
    ],
    ids=[
        "kas-flat-no-image",
        "codex-untyped-data",
        "empty-image-list",
        "non-base64-data-text",
        "text-record-that-starts-with-data",
        "json-record-after-a-media-type",
    ],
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


def test_a_large_image_leaves_no_base64_in_the_spec_hooks_longer_copy():
    """``hook_tool_output``, the uncut copy a spec's PostToolUse hook reads, is scrubbed too.

    A result whose dump passes the 8,000-character display cut gets that longer copy,
    so before the scrub a large image's base64 reached it whole.
    """
    big = base64.b64encode(FAKE_JPEG_BYTES * 400).decode("ascii")
    assert len(big) > 8000
    frame = {
        "sessionUpdate": "tool_call_update",
        "toolCallId": "tc-large-image",
        "status": "completed",
        "rawOutput": {"items": [{"Json": {"content": [_MCP_TEXT, {**_MCP_IMAGE, "data": big}]}}]},
    }
    results = [e for e in parse_session_update(frame) if e.kind == EVENT_TOOL_RESULT]
    streamed = AcpClient()._extract_tool_call_update(JsonRpcMessage(params={"update": frame}))
    assert streamed is not None and len(results) == 1
    for event in (results[0], streamed):
        assert big[:48] not in event.tool_output
        assert big[:48] not in event.hook_tool_output


def test_a_kiro_cli_session_jsonl_result_carrying_an_image_shows_no_base64():
    """The kiro-cli session JSONL read back for tool results dumps a ``json`` item too."""
    line = json.dumps(
        {
            "kind": "ToolResults",
            "data": {
                "content": [
                    {
                        "kind": "toolResult",
                        "data": {
                            "toolUseId": "tc-jsonl",
                            "content": [
                                {"kind": "json", "data": {"content": [_MCP_TEXT, _MCP_IMAGE]}}
                            ],
                        },
                    }
                ]
            },
        }
    ).encode("utf-8")
    results = AcpClient._jsonl_tool_results(line)
    assert len(results) == 1
    _assert_no_base64(results[0].tool_output)
    assert json.loads(results[0].tool_output) == {"content": [_MCP_TEXT, _OMITTED_MCP_IMAGE]}


def test_a_kiro_cli_json_item_with_an_image_and_no_text_block_dumps_without_the_image():
    """No text block and not images alone: both parsers dump the item, without the base64."""
    frame = {
        "sessionUpdate": "tool_call_update",
        "toolCallId": "tc-image-audio",
        "status": "completed",
        "rawOutput": {"items": [{"Json": {"content": [_MCP_IMAGE, _AUDIO]}}]},
    }
    for parser, output in _outputs(frame).items():
        _assert_no_base64(output)
        assert json.loads(output) == {"content": [_OMITTED_MCP_IMAGE, _OMITTED_AUDIO]}, parser


_PDF_SOURCE = {"type": "base64", "media_type": "application/pdf", "data": _B64}
_ANTHROPIC_IMAGE = {
    "type": "image",
    "source": {"type": "base64", "media_type": "image/jpeg", "data": _B64},
}
_RESOURCE_BLOB = {
    "type": "resource",
    "resource": {"uri": "file:///spool/a.pdf", "mimeType": "application/pdf", "blob": _B64},
}


def _json_item(content: Any) -> dict[str, Any]:
    return {"items": [{"Json": {"content": content}}]}


#: Every blob shape the scrub covers, each as the ``rawOutput`` that carries it.
_BLOB_SHAPES = {
    "audio-beside-text": _json_item([_MCP_TEXT, _AUDIO]),
    "resource-blob-beside-text": _json_item([_MCP_TEXT, _RESOURCE_BLOB]),
    "flat-resource-blob": _json_item([_MCP_TEXT, {"type": "resource", "blob": _B64}]),
    "pdf-document-source": _json_item([_MCP_TEXT, {"type": "document", "source": _PDF_SOURCE}]),
    "image-url-data-url": _json_item(
        [_MCP_TEXT, {"type": "image_url", "image_url": {"url": _DATA_URL}}]
    ),
    "capitalised-image-type": _json_item([_MCP_TEXT, {**_MCP_IMAGE, "type": "Image"}]),
    "content-is-a-dict": {"items": [{"Json": {"content": _MCP_IMAGE}}]},
    "image-and-audio-no-text": _json_item([_MCP_IMAGE, _AUDIO]),
    "anthropic-image-source-and-audio": _json_item([_ANTHROPIC_IMAGE, _AUDIO]),
    "image-url-key-and-audio": _json_item([{"type": "image", "url": _DATA_URL}, _AUDIO]),
    "structured-content-image-and-audio": {
        "items": [
            {"Json": {"content": [_MCP_TEXT, _AUDIO], "structuredContent": {"image": _MCP_IMAGE}}}
        ]
    },
    "image-at-depth-3": {"result": {"result": {"content": [_MCP_TEXT, _MCP_IMAGE]}}},
    "json-item-under-result-items": {"result": {"items": [{"Json": _json_item([_MCP_IMAGE])}]}},
    "image-base64-urls-string": {"response": _TEXT, "imageBase64Urls": _DATA_URL},
    "flat-anthropic-image": {"content": [_ANTHROPIC_IMAGE]},
    "flat-structured-content-image": {"structuredContent": {"content": [_MCP_IMAGE]}},
    "flat-audio": {"content": [_AUDIO]},
    "image-base64-urls-object-entry": {"response": _TEXT, "imageBase64Urls": [{"url": _DATA_URL}]},
    "data-url-with-spaces-around-the-flag": {"response": f"data:image/png; base64 ,{_B64}"},
    "data-url-with-an-apostrophe-in-a-parameter": {
        "attachment": f"data:application/pdf;name=O'Brien.pdf;base64,{_B64}"
    },
    "data-url-with-an-extended-parameter-name": {
        "attachment": f"data:application/pdf;name*=utf-8''r%C3%A9sum%C3%A9.pdf;base64,{_B64}"
    },
    "data-url-with-a-long-header": {
        "attachment": f"data:application/pdf;name={'a%20' * 100}.pdf;base64,{_B64}"
    },
    "data-url-string-value": {
        "response": _TEXT,
        "screenshot": _DATA_URL.upper()[:5] + _DATA_URL[5:],
    },
}


@pytest.mark.parametrize("raw_output", list(_BLOB_SHAPES.values()), ids=list(_BLOB_SHAPES))
def test_a_result_carrying_any_blob_shape_shows_no_base64(raw_output):
    frame = {
        "sessionUpdate": "tool_call_update",
        "toolCallId": "tc-blob",
        "status": "completed",
        "rawOutput": raw_output,
    }
    for parser, output in _outputs(frame).items():
        _assert_no_base64(output)
        if output:
            assert IMAGE_DATA_OMITTED in output or BINARY_DATA_OMITTED in output, parser


def test_the_scrub_names_an_image_as_an_image_and_anything_else_as_binary():
    from kiro_crew.acp._dispatch import _without_image_data

    scrubbed = _without_image_data(
        {
            "content": [
                _ANTHROPIC_IMAGE,
                _AUDIO,
                _RESOURCE_BLOB,
                {"type": "image_url", "image_url": {"url": _DATA_URL}},
                {"type": "file", "url": "data:application/pdf;base64,QUJD"},
            ]
        }
    )
    assert scrubbed["content"] == [
        {**_ANTHROPIC_IMAGE, "source": {**_ANTHROPIC_IMAGE["source"], "data": IMAGE_DATA_OMITTED}},
        _OMITTED_AUDIO,
        {**_RESOURCE_BLOB, "resource": {**_RESOURCE_BLOB["resource"], "blob": BINARY_DATA_OMITTED}},
        {"type": "image_url", "image_url": {"url": IMAGE_DATA_OMITTED}},
        {"type": "file", "url": BINARY_DATA_OMITTED},
    ]


def test_the_scrub_walks_a_deeply_nested_result_without_recursing():
    from kiro_crew.acp._dispatch import _without_image_data

    deep: Any = {"content": [_MCP_IMAGE]}
    for _ in range(5000):
        deep = {"result": deep}
    node = _without_image_data(deep)
    for _ in range(5000):
        node = node["result"]
    assert node == {"content": [_OMITTED_MCP_IMAGE]}
