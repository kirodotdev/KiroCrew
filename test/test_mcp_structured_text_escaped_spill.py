"""A structuredContent-only result is not spilled for the ASCII escapes the added text puts on it.

``add_text_to_line`` adds the payload as a text block and writes the line again, in UTF-8,
so a CJK line well under the 256 KiB spill threshold stays under it. Counted in bytes and
sidecar files.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

from kiro_crew.mcp_gateway import backend as backend_facade
from kiro_crew.mcp_gateway import backend_routing
from kiro_crew.mcp_gateway.pool import _DEFAULT_SPILL_THRESHOLD
from kiro_crew.mcp_structured_text import add_text_to_line

THRESHOLD = _DEFAULT_SPILL_THRESHOLD


def _records_page(note: str) -> dict:
    """One page of 100 records, as a hosted server's structured content."""
    rows = [{"id": f"rec{i:014d}", "fields": {"Name": f"C{i}", "Notes": note}} for i in range(100)]
    return {"records": rows}


#: 296 characters of Japanese meeting notes per record.
JA_NOTE = "顧客との打ち合わせ内容を記録しました。次回は来週の火曜日に予定しています。" * 8


def _server_line(structured: dict) -> bytes:
    """The line a Node server (``JSON.stringify``: UTF-8, no escapes) writes."""
    msg = {"jsonrpc": "2.0", "id": 7, "result": {"content": [], "structuredContent": structured}}
    return json.dumps(msg, ensure_ascii=False, separators=(",", ":")).encode("utf-8") + b"\n"


def _pump(line: bytes, monkeypatch, tmp_path) -> tuple[bytes, list]:
    monkeypatch.setattr(backend_facade, "RESPONSE_SPILL_THRESHOLD_BYTES", THRESHOLD)
    monkeypatch.setattr("kiro_crew.mcp_gateway.spill.config_dir", lambda: tmp_path)
    routed: list[bytes] = []

    async def _route(routed_line: bytes) -> None:
        routed.append(routed_line)

    backend = SimpleNamespace(pool_key=SimpleNamespace(server_name="records"))
    backend._route_backend_line = _route
    asyncio.run(asyncio.wait_for(backend_routing._handle_stdout_line(backend, line), 30))
    (out,) = routed
    return out, sorted(tmp_path.rglob("*.txt"))


def test_a_japanese_page_under_the_threshold_reaches_the_agent_whole(monkeypatch, tmp_path):
    structured = _records_page(JA_NOTE)
    line = _server_line(structured)
    assert 90_000 < len(line) < THRESHOLD // 2, len(line)  # well under the threshold

    out, sidecars = _pump(line, monkeypatch, tmp_path)

    result = json.loads(out)["result"]
    (block,) = result["content"]
    assert sidecars == [], f"spilled: the line grew from {len(line)} to past {THRESHOLD} bytes"
    assert json.loads(block["text"]) == structured, "the agent gets the whole page"
    assert result["structuredContent"] == structured
    # The page and its one copy, each in UTF-8: about twice the server's line.
    assert len(out) < THRESHOLD, len(out)


@pytest.mark.parametrize(
    "structured",
    [
        _records_page("Met the customer; next call is Tuesday. " * 8),
        {"rows": ["ok", "lone \ud83d surrogate"]},
    ],
    ids=["ascii", "lone-surrogate"],
)
def test_other_payloads_get_the_same_text_as_before(structured):
    # ASCII text is the same bytes either way; a lone surrogate (which UTF-8 cannot
    # carry) still gets its text block, written with escapes as on the pin.
    msg = {"jsonrpc": "2.0", "id": 7, "result": {"content": [], "structuredContent": structured}}
    line = json.dumps(msg, separators=(",", ":")).encode("utf-8") + b"\n"
    out = add_text_to_line(line)
    assert out is not line
    decoded = json.loads(out)
    assert decoded["result"]["structuredContent"] == structured
    assert json.loads(decoded["result"]["content"][0]["text"]) == structured
    if structured.get("records"):
        escaped = json.dumps(
            {**msg, "result": {**msg["result"], "content": decoded["result"]["content"]}},
            separators=(",", ":"),
        )
        assert out == escaped.encode("utf-8") + b"\n", "ASCII lines are byte-identical"
