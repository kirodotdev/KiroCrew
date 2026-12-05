"""narrate.py speaks a line in its own Polly voice when the line names one.

A line's ``voice`` replaces ``--polly-voice`` for that line only. Every line
voice is checked against the resolved provider before the first speech call,
because each polly line is a billed request.
"""

from __future__ import annotations

import copy
import json
import os
import pathlib
import subprocess
import sys

import pytest
from skill_script_helpers import load_skill_script

_REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
_REFS = (
    _REPO_ROOT / "src/kiro_crew/apps/builtins/dev_fleet/skills/feature-demo-recording/references"
)

_SCRIPT = {
    "lines": [
        {"role": "intro", "say": "Hello.", "cap": "Hello", "title": "Demo", "dur": 1.0},
        {"role": "footage", "say": "Open the bar.", "cap": "Open", "dur": 1.5},
        {"role": "outro", "say": "Bye.", "cap": "Bye", "title": "End", "dur": 1.0},
    ]
}

_FULL_RUN = pytest.mark.skipif(
    not hasattr(os, "O_DIRECTORY"),
    reason="the full run writes through dir_fd, which only POSIX hosts have",
)


@pytest.fixture
def narrate_mod(monkeypatch):
    """Load narrate.py without leaking its ``sys.path`` insert or its helpers."""
    monkeypatch.setattr(sys, "path", list(sys.path))
    for helper in ("_pathcheck", "_toolpath"):
        monkeypatch.setitem(sys.modules, helper, sys.modules.get(helper))
        monkeypatch.delitem(sys.modules, helper)
    return load_skill_script("kc_video_narrate_voice", _REFS / "narrate.py")


def _script(footage_voice=None, **top):
    script = copy.deepcopy(_SCRIPT)
    if footage_voice is not None:
        script["lines"][1]["voice"] = footage_voice
    script.update(top)
    return script


def _run(narrate_mod, monkeypatch, tmp_path, script, *, provider="polly", extra=()):
    """Run narrate.main in tmp_path with speech and media tools faked."""
    monkeypatch.chdir(tmp_path)
    (tmp_path / "script.json").write_text(json.dumps(script), encoding="utf-8")
    monkeypatch.setattr(sys.modules["_pathcheck"], "_HAVE_DIRFD", True)
    voices: list[str] = []

    def fake_synthesize(_provider, _text, base, *, voice, **_kw):
        voices.append(voice)
        raw = pathlib.Path(f"{base}.mp3")
        raw.write_bytes(b"raw")
        return raw

    def fake_ffmpeg(_ff, argv, **_kw):
        pathlib.Path(argv[-1]).write_bytes(b"mp3")

    monkeypatch.setattr(narrate_mod, "resolve_provider", lambda *_a: provider)
    monkeypatch.setattr(narrate_mod, "synthesize", fake_synthesize)
    monkeypatch.setattr(narrate_mod, "_ffmpeg", fake_ffmpeg)
    monkeypatch.setattr(narrate_mod, "open_media_input", lambda p: (p, lambda: None))
    monkeypatch.setattr(narrate_mod, "measure", lambda _p: 1.0)
    monkeypatch.setattr(narrate_mod, "tool", lambda name: name)
    argv = ["narrate.py", "script.json", "--out-dir", "assets/audio", "--provider", provider]
    monkeypatch.setattr(sys, "argv", [*argv, *extra])
    return voices


def _narr(tmp_path):
    return json.loads((tmp_path / "assets/audio/narr.json").read_text(encoding="utf-8"))


@_FULL_RUN
def test_line_voice_speaks_only_that_line(narrate_mod, monkeypatch, tmp_path):
    voices = _run(narrate_mod, monkeypatch, tmp_path, _script("Ruth"))
    assert narrate_mod.main() == 0
    assert voices == ["Matthew", "Ruth", "Matthew"]
    narr = _narr(tmp_path)
    assert narr["voice"] == "Matthew"
    assert [line.get("voice") for line in narr["lines"]] == [None, "Ruth", None]


@_FULL_RUN
def test_line_voice_overrides_an_explicit_polly_voice(narrate_mod, monkeypatch, tmp_path):
    extra = ("--polly-voice", "Joanna")
    voices = _run(narrate_mod, monkeypatch, tmp_path, _script("Ruth"), extra=extra)
    assert narrate_mod.main() == 0
    assert voices == ["Joanna", "Ruth", "Joanna"]


@_FULL_RUN
@pytest.mark.parametrize("top", [{}, {"voice": "Joanna"}])
def test_without_line_voices_every_line_uses_polly_voice(narrate_mod, monkeypatch, tmp_path, top):
    voices = _run(narrate_mod, monkeypatch, tmp_path, _script(**top))
    assert narrate_mod.main() == 0
    assert voices == ["Matthew", "Matthew", "Matthew"]


@pytest.mark.parametrize("bad", ["", "   ", 3, None])
@pytest.mark.parametrize("extra", [(), ("--silent",)])
def test_a_non_string_or_blank_voice_is_refused(narrate_mod, monkeypatch, tmp_path, bad, extra):
    script = _script()
    script["lines"][1]["voice"] = bad
    voices = _run(narrate_mod, monkeypatch, tmp_path, script, extra=extra)
    with pytest.raises(SystemExit) as exc:
        narrate_mod.main()
    assert str(exc.value) == "line 1 (footage): voice must be a non-empty string"
    assert voices == []


@pytest.mark.parametrize(
    "bad", ["file:///etc/passwd", "--profile", "/home/u/amy.onnx", "Ruth Joanna", "Q"]
)
def test_a_voice_that_is_not_a_polly_id_is_refused_before_any_speech(
    narrate_mod, monkeypatch, tmp_path, bad
):
    voices = _run(narrate_mod, monkeypatch, tmp_path, _script(bad))
    with pytest.raises(SystemExit) as exc:
        narrate_mod.main()
    assert "line(s) [1]: voice must be a Polly voice id" in str(exc.value)
    assert bad not in str(exc.value)
    assert voices == []


def test_every_bad_line_is_named_in_one_refusal(narrate_mod, monkeypatch, tmp_path):
    script = _script("--x")
    script["lines"][2]["voice"] = "file://k"
    voices = _run(narrate_mod, monkeypatch, tmp_path, script)
    with pytest.raises(SystemExit) as exc:
        narrate_mod.main()
    assert "line(s) [1, 2]:" in str(exc.value)
    assert voices == []


def test_piper_refuses_a_line_voice_before_any_speech(narrate_mod, monkeypatch, tmp_path):
    voices = _run(
        narrate_mod,
        monkeypatch,
        tmp_path,
        _script("Ruth"),
        provider="piper",
        extra=("--piper-model", "m.onnx"),
    )
    with pytest.raises(SystemExit) as exc:
        narrate_mod.main()
    assert "only --provider polly supports" in str(exc.value)
    assert "line(s) [1]" in str(exc.value)
    assert voices == []


@_FULL_RUN
def test_silent_mode_ignores_a_valid_line_voice(narrate_mod, monkeypatch, tmp_path):
    voices = _run(narrate_mod, monkeypatch, tmp_path, _script("Ruth"), extra=("--silent",))
    assert narrate_mod.main() == 0
    assert voices == []
    assert [line["start"] for line in _narr(tmp_path)["lines"]] == [0.0, 1.4, 3.3]


@_FULL_RUN
def test_the_line_voice_reaches_the_polly_argv(narrate_mod, monkeypatch, tmp_path):
    real_synthesize = narrate_mod.synthesize
    _run(narrate_mod, monkeypatch, tmp_path, _script("Ruth"))
    monkeypatch.setattr(narrate_mod, "synthesize", real_synthesize)
    monkeypatch.setattr(narrate_mod, "resolve_aws_bin", lambda: "aws")
    voice_ids: list[str] = []

    def fake_run(argv, **_kw):
        voice_ids.append(argv[argv.index("--voice-id") + 1])
        pathlib.Path(argv[-1]).write_bytes(b"mp3")
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(narrate_mod.subprocess, "run", fake_run)
    assert narrate_mod.main() == 0
    assert voice_ids == ["Matthew", "Ruth", "Matthew"]
