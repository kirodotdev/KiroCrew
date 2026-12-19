"""A spill file the disk cuts short is never offered to the agent as the whole result."""

from __future__ import annotations

import json
import sys

import pytest
import short_write_fakes

from kiro_crew.mcp_gateway import spill


@pytest.mark.parametrize("kind", short_write_fakes.KINDS)
def test_a_spill_the_disk_cuts_short_is_whole_or_the_result_is_forwarded(
    tmp_path, monkeypatch, kind
):
    """``write(2)`` may store part of the file and report the count with no error."""
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    text = "".join(f"line {i:06d} {'x' * 50}\n" for i in range(20_000))
    msg = {"jsonrpc": "2.0", "id": 3, "result": {"content": [{"type": "text", "text": text}]}}
    line = json.dumps(msg, separators=(",", ":")).encode("utf-8") + b"\n"
    threshold = 256 * 1024
    assert len(line) > threshold, "premise: the result is over the spill threshold"
    spill_dir = tmp_path / spill._SPILL_DIR_NAME

    with monkeypatch.context() as patched:
        short_write_fakes.install(patched, spill_dir, kind)
        result = spill.maybe_spill_response(line, "big", threshold)

    if kind == "partial":
        (spilled,) = spill_dir.iterdir()
        assert spilled.read_bytes() == text.encode("utf-8")
        marker_text = json.loads(result)["result"]["content"][0]["text"]
        assert f"full {spilled.stat().st_size} bytes" in marker_text
    else:
        assert result == line
        assert list(spill_dir.iterdir()) == []


@pytest.mark.skipif(sys.platform == "win32", reason="Windows renames no file open for writing")
def test_a_spill_cut_short_keeps_the_file_that_took_its_name(tmp_path, monkeypatch):
    """A file that takes the spill file's name before the write fails is left in place."""
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    text = "".join(f"line {i:06d} {'x' * 50}\n" for i in range(20_000))
    msg = {"jsonrpc": "2.0", "id": 4, "result": {"content": [{"type": "text", "text": text}]}}
    line = json.dumps(msg, separators=(",", ":")).encode("utf-8") + b"\n"
    spill_dir = tmp_path / spill._SPILL_DIR_NAME

    with monkeypatch.context() as patched:
        taken = short_write_fakes.install_swap(patched, spill_dir, b"another writer's file")
        result = spill.maybe_spill_response(line, "big", 256 * 1024)

    assert result == line
    (name,) = taken
    assert name.read_bytes() == b"another writer's file"
