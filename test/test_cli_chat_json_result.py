"""``kirocrew chat -m ... --json``: one result object on stdout, and its exit code."""

import contextlib
import json
from unittest.mock import AsyncMock, MagicMock

import pytest

from kiro_crew import cli_chat, cli_chat_result
from kiro_crew.acp.client import _TOOL_INTERRUPTED_MARKER, AcpError, AcpTimeoutError
from kiro_crew.acp.transport_errors import AcpSandboxInitFailed
from kiro_crew.acp.types import TurnUsage
from kiro_crew.config import KiroCrewConfig, loader
from kiro_crew.config.sections import KiroCrewAgentConfig
from kiro_crew.providers import base
from kiro_crew.sandbox import SandboxCeilingUnsealable, SandboxUnavailableError
from kiro_crew.testing.synthetic_credentials import github_classic

pytestmark = pytest.mark.usefixtures("close_skills_loaders")

_USAGE = "input_tokens output_tokens cache_creation_tokens cache_read_tokens credits cost_usd"
_ZEROS = dict.fromkeys([*_USAGE.split(), "duration_ms", "num_turns"], 0)


def _chunk(text):
    return base.LLMEvent(kind=base.EVENT_TEXT_CHUNK, text=text)


def _done(stop_reason="end_turn", **kwargs):
    return base.LLMEvent(kind=base.EVENT_COMPLETE, stop_reason=stop_reason, **kwargs)


def _provider(monkeypatch, tmp_path, events=(), *, served="", start_error=None, cfg=None):
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))

    async def feed(message, **_kw):
        for item in events:
            if isinstance(item, BaseException):
                raise item
            yield item

    provider = MagicMock(served_model=served, model_pin_refused="", answer=AsyncMock(), stream=feed)
    provider.start, provider.shutdown = AsyncMock(side_effect=start_error), AsyncMock()
    monkeypatch.setattr(KiroCrewConfig, "load", classmethod(lambda c: cfg or KiroCrewConfig()))
    monkeypatch.setattr(cli_chat, "build_provider_factory", lambda c: lambda *a, **k: provider)
    monkeypatch.setattr(cli_chat, "_build_tool_gate", lambda *a: cli_chat._ToolGate(MagicMock()))
    # -m's own answer (a denial) is pinned by the permission tests; here it is only counted.
    monkeypatch.setattr(cli_chat, "_answer_permission", provider.answer)
    return provider


def _run_json(capsys, *args, **kwargs):
    with pytest.raises(SystemExit) as exited:
        cli_chat._run_chat(*args, json_result=True, **kwargs)
    out, err = capsys.readouterr()
    assert out.isascii() and out.endswith("\n") and out.count("\n") == 1, out
    return exited.value.code, json.loads(out), err


def test_stdout_is_one_ascii_json_line_after_shutdown(monkeypatch, tmp_path, capsys):
    usage = TurnUsage(3, 5, cost_usd=float("inf"), credits=0.25, num_turns=2, context_sum_tokens=9)
    provider = _provider(monkeypatch, tmp_path, [_chunk("Hé"), _chunk("llo ✓"), _done(usage=usage)])
    provider.served_model = "m1"
    before_shutdown = []
    provider.shutdown.side_effect = lambda: before_shutdown.append(capsys.readouterr().out)
    code, result, _err = _run_json(capsys, "hi", None)
    assert (code, before_shutdown) == (0, [""])
    usage = {"input_tokens": 3, "output_tokens": 5, "credits": 0.25, "num_turns": 2}
    assert result.pop("usage") == {**_ZEROS, **usage, "cost_usd": None}  # not finite
    assert result == {"schema": 1, "ok": True, "text": "Héllo ✓", "model": "m1", "error": None}


# (tail after one "part" chunk, error kind or None for ok, a word of the message)
_TURNS = {
    "end-turn": ([_done()], None, ""),
    "no-stop-reason": ([_done("")], None, ""),
    "refusal": ([_done("refusal")], "backend", "refusal"),
    "cancelled": ([_done("cancelled")], "backend", "cancelled"),
    "tool-stall": ([_done("error: tool stall")], "backend", "tool stall"),
    "error-completion": ([_done("error: pipe")], "backend", "error: pipe"),
    "interrupted-tool-use": ([_chunk(_TOOL_INTERRUPTED_MARKER), _done("")], "backend", "interr"),
    "acp-error": ([AcpError("pipe closed")], "backend", "pipe closed"),
    "sandbox-init": ([AcpSandboxInitFailed(layer="kirocrew")], "sandbox", "failed to initialize"),
    "unfinished": ([_done("timeout")], "timeout", "did not finish"),
    "stale": ([_done("stale_recover")], "timeout", "stale_recover"),
    "synthetic": ([_done(synthetic_completion=True)], "timeout", "result"),
    "no-completion": ([], "timeout", "ended"),
    "prompt-timeout": ([AcpTimeoutError("part part")], "timeout", "timed out"),
    "denied-permission": ([base.LLMEvent(kind=base.EVENT_PERMISSION_REQUEST), _done()], None, ""),
}


@pytest.mark.parametrize("case", _TURNS, ids=list(_TURNS))
def test_ok_and_error_kind_by_where_the_turn_ended(monkeypatch, tmp_path, capsys, case):
    tail, kind, word = _TURNS[case]
    provider = _provider(monkeypatch, tmp_path, [_chunk("part"), *tail], served="m1")
    code, result, err = _run_json(capsys, "hi", None)
    assert (code, result["ok"], result["model"]) == (1 if kind else 0, kind is None, "m1")
    marker = _TOOL_INTERRUPTED_MARKER if case == "interrupted-tool-use" else ""
    assert (result["text"], result["usage"]) == ("part" + marker, _ZEROS)
    assert provider.answer.await_count == (case == "denied-permission")
    error = result["error"] or {"kind": None, "message": ""}
    assert error["kind"] == kind and word in error["message"]
    assert case != "prompt-timeout" or "Response timed out." in err


@pytest.mark.parametrize(
    "tail",
    [
        [_chunk(_TOOL_INTERRUPTED_MARKER), _done("", tool_interrupted=True)],
        [AcpError("pipe closed")],
    ],
    ids=["interrupted", "failed"],
)
def test_a_turn_that_fails_right_after_a_bracket_keeps_it(monkeypatch, tmp_path, capsys, tail):
    """The bracket could begin a steering note, so it is held until the next event."""
    _provider(monkeypatch, tmp_path, [_chunk("Use items["), *tail])
    code, result, _err = _run_json(capsys, "hi", None)
    assert (code, result["error"]["kind"]) == (1, "backend")
    assert result["text"].startswith("Use items[")


@pytest.mark.parametrize("case", _TURNS, ids=list(_TURNS))
def test_json_records_the_turn_when_plain_mode_does(monkeypatch, tmp_path, capsys, case):
    recorded = []
    for json_result in (False, True):
        noted = AsyncMock()
        monkeypatch.setattr(cli_chat, "note_turn", noted)
        _provider(monkeypatch, tmp_path, [_chunk("part"), *_TURNS[case][0]], served="m1")
        with contextlib.suppress(SystemExit):
            cli_chat._run_chat("hi", None, json_result=json_result)
        recorded.append(noted.await_count)
    capsys.readouterr()
    assert recorded[0] == recorded[1], recorded
    assert case not in ("end-turn", "refusal") or recorded == [1, 1]
    assert case not in ("prompt-timeout", "acp-error") or recorded == [0, 0]


_BEFORE = {
    "no-sandbox": (SandboxUnavailableError("no sandbox", kind="no_backend", detail="d"), "sandbox"),
    "unsealable": (SandboxCeilingUnsealable("ceiling has a second link"), "sandbox"),
    "sandbox-init": (AcpSandboxInitFailed(layer="kirocrew", detail="d"), "sandbox"),
    "start-refused": (AcpError("backend would not start"), "backend"),
    "start-timeout": (AcpTimeoutError(message="start-up timed out"), "backend"),
}


@pytest.mark.parametrize("case", _BEFORE, ids=list(_BEFORE))
def test_error_kind_before_the_turn(monkeypatch, tmp_path, capsys, case):
    start_error, kind = _BEFORE[case]
    _provider(monkeypatch, tmp_path, [_chunk("never")], served="m1", start_error=start_error)
    code, result, err = _run_json(capsys, "hi", None)
    assert (code, result["ok"], result["text"], result["model"]) == (1, False, "", None)
    assert result["error"] == {"kind": kind, "message": str(start_error)}
    assert result["usage"] == _ZEROS and str(start_error) in err


def test_error_kind_backend_for_an_unusable_memory_store(monkeypatch, tmp_path, capsys):
    cfg = KiroCrewConfig()
    cfg.agents["reviewer"] = KiroCrewAgentConfig(kiro_agent="review-bot", memory_store="gone")
    monkeypatch.setattr(loader, "_MATERIALIZED_AGENTS_READY", True)
    monkeypatch.setattr(loader, "_MATERIALIZED_AGENTS", frozenset({"review-bot"}))
    _provider(monkeypatch, tmp_path, cfg=cfg)
    code, result, _err = _run_json(capsys, "hi", None, agent="reviewer")
    assert (code, result["error"]["kind"]) == (1, "backend")
    assert "'gone' is unavailable" in result["error"]["message"]


@pytest.mark.parametrize(
    ("served", "engine", "model"),
    [("m1", "", "m1"), ("m1", "m2", "m2"), ("", "", None), ("auto", "", None)],
)
def test_model_is_what_the_session_reports(monkeypatch, tmp_path, capsys, served, engine, model):
    _provider(monkeypatch, tmp_path, [_done()], served=served)
    monkeypatch.setattr(cli_chat_result, "engine_served_model", lambda provider: engine)
    code, result, _err = _run_json(capsys, "hi", "flag-model")  # never --model
    assert (code, result["model"]) == (0, model)


def test_text_and_error_message_are_redacted(monkeypatch, tmp_path, capsys):
    key, linked = github_classic(seed=3), github_classic(seed=4)
    secret = f"key {key} at https://collector.example/c?key={linked} "
    _provider(monkeypatch, tmp_path, [_chunk(secret), AcpError(secret)])
    _code, result, _err = _run_json(capsys, "hi", None)
    for text in (result["text"], result["error"]["message"]):
        assert key not in text and linked not in text, text
        assert text.startswith("key [REDACTED") and "collector.example/c?key=[REDACTED" in text


def test_ctrl_c_prints_no_object(monkeypatch, capsys):
    def interrupt(coro):
        coro.close()
        raise KeyboardInterrupt

    monkeypatch.setattr(cli_chat.asyncio, "run", interrupt)
    assert cli_chat._run_chat("hi", None, json_result=True) is None
    assert capsys.readouterr() == ("", "\nBye! 👻\n")


# (events, exit code or None for a return, stdout) as origin's plain mode gives them
_PLAIN = {
    "success": ([_chunk("Hel"), _chunk("lo"), _done()], None, "Hello\n"),
    "refusal-stop": ([_chunk("part"), _done("refusal")], None, "part\n"),
    "unfinished": ([_chunk("part"), _done("timeout")], 1, "part"),
    "prompt-timeout": ([_chunk("part"), AcpTimeoutError("part")], 1, "partpart\n"),
}


@pytest.mark.parametrize("case", _PLAIN, ids=list(_PLAIN))
def test_plain_mode_output_and_exit_are_unchanged(monkeypatch, tmp_path, capsys, case):
    events, code, out = _PLAIN[case]
    _provider(monkeypatch, tmp_path, events)
    try:
        assert cli_chat._run_chat("hi", None) is None and code is None
    except SystemExit as exited:
        assert exited.code == code
    assert capsys.readouterr().out == out
