"""Images leave an oversized claude transcript; everything else stays, in place."""

from __future__ import annotations

import json

import pytest

from kiro_crew import claude_image_strip as strip

_SID = "0f8fad5b-d9cb-469f-a165-70867728950e"
_BLOCK = {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "aGk="}}


def _write(tmp_path, *rows):
    path = tmp_path / "projects" / "p" / f"{_SID}.jsonl"
    path.parent.mkdir(parents=True)
    path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    return path


def test_every_image_shape_is_replaced_and_text_is_kept(tmp_path):
    keep = {"type": "assistant", "message": {"content": [{"type": "text", "text": "seen"}]}}
    path = _write(
        tmp_path,
        keep,
        {"message": {"content": [{"type": "tool_result", "content": [_BLOCK]}]}},
        {"toolUseResult": {"type": "image", "file": {"base64": "aGk="}}},
    )

    assert strip.has_images(path)
    assert strip.strip_images(path) == 2
    text = path.read_text(encoding="utf-8")
    assert "aGk=" not in text
    assert json.loads(text.splitlines()[0]) == keep
    assert [p.name for p in path.parent.iterdir()] == [path.name]


def test_a_transcript_without_images_is_not_rewritten(tmp_path):
    path = _write(tmp_path, {"message": {"content": 'the word "image"'}})
    before = path.stat().st_mtime_ns

    assert not strip.has_images(path)
    assert strip.strip_images(path) == 0
    assert path.stat().st_mtime_ns == before


@pytest.mark.parametrize("sid", ["", "../x", "*", "not-a-uuid"])
def test_only_a_session_id_names_a_transcript(tmp_path, monkeypatch, sid):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path))
    _write(tmp_path, {})

    assert strip.transcript_path(sid) is None
    assert strip.transcript_path(_SID) is not None
