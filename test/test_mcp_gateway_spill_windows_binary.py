"""A spilled MCP response lands on disk byte for byte on Windows."""

from __future__ import annotations

import json

import pytest
from windows_sim import windows_text_mode_write

from kiro_crew.mcp_gateway import spill

_ROWS = 20_000


def _tool_result_line(text: str) -> bytes:
    msg = {"jsonrpc": "2.0", "id": 3, "result": {"content": [{"type": "text", "text": text}]}}
    return json.dumps(msg, separators=(",", ":")).encode("utf-8") + b"\n"


@pytest.mark.parametrize(
    "text",
    [
        pytest.param("".join(f"row {i}\n" for i in range(_ROWS)), id="lf"),
        pytest.param(
            "".join(f"row {i}\r\n" if i % 2 else f"row {i}\n" for i in range(_ROWS)),
            id="mixed-crlf",
        ),
        pytest.param(
            "".join(f"Zeile {i} \u00fc\u00df \u65e5\u672c\n" for i in range(_ROWS)), id="non-ascii"
        ),
    ],
)
@pytest.mark.parametrize("just_over_threshold", [False, True], ids=["well-over", "just-over"])
def test_spilled_text_keeps_its_line_endings_on_windows(
    tmp_path, monkeypatch, text, just_over_threshold
):
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    line = _tool_result_line(text)
    threshold = len(line) - 1 if just_over_threshold else 100_000

    with windows_text_mode_write(match=spill._SPILL_DIR_NAME) as state:
        result = spill.maybe_spill_response(line, "big", threshold)

    assert result != line
    (spilled,) = (tmp_path / spill._SPILL_DIR_NAME).iterdir()
    expected = text.encode("utf-8")
    assert spilled.read_bytes() == expected
    assert state["translated"] == 0
    marker_text = json.loads(result)["result"]["content"][0]["text"]
    assert f"full {len(expected)} bytes" in marker_text
