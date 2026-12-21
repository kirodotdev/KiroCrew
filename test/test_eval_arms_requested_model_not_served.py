"""A Claude Code run's init frame names the model it asked for, not one it served.

A pinned run whose only turn was Claude Code's own ``<synthetic>`` error notice
served no model, so ``kirocrew eval run`` scores it VOID, not FAILED.
"""

from __future__ import annotations

import json
from pathlib import Path

from kiro_crew.eval import arms, tasks
from kiro_crew.eval.arms import ARMS, Caps

PIN = arms.CLAUDE_MODEL
CAPS = Caps(timeout_s=1200, credits=30, usd=3)  # flake-ok: a cap read by score(), never waited on


def _stream(*objs) -> str:
    return "\n".join(json.dumps(o) for o in objs) + "\n"


def _init(model: str = PIN) -> dict:
    return {"type": "system", "subtype": "init", "session_id": "s-1", "model": model}


def _assistant(model: str, text: str = "ok") -> dict:
    return {
        "type": "assistant",
        "message": {"model": model, "content": [{"type": "text", "text": text}]},
    }


def _result(**over) -> dict:
    out = {
        "type": "result",
        "subtype": "success",
        "is_error": False,
        "total_cost_usd": 0.0,
        "session_id": "s-1",
        "permission_denials": [],
    }
    out.update(over)
    return out


def _verdict(
    stdout: str, tmp_path: Path, pin: str = PIN, *, timed_out: bool = False
) -> tuple[str, str]:
    outcome = ARMS["claude-code"].parse(-9 if timed_out else 1, stdout)
    if timed_out:
        # The runner's own mark for a run it killed at the wall cap.
        outcome.status = "timeout"
    dirs = tasks.RunDirs(tmp_path / "run")
    audit = tasks._harness_fault(dirs, ARMS["claude-code"], pin, outcome)
    return tasks.score(outcome, {"pass": False}, 5.0, CAPS, audit)


def test_a_run_whose_only_turn_is_an_error_notice_served_no_model(tmp_path):
    # The pin is not open to this account: Claude Code's init frame names the pin it
    # asked for, then its own error notice (model "<synthetic>") and an error result.
    stdout = _stream(
        _init(),
        _assistant("<synthetic>", f"API Error: 404 model: {PIN}"),
        _result(is_error=True, num_turns=1),
    )
    outcome = ARMS["claude-code"].parse(1, stdout)
    assert outcome.models == []  # pin: ["claude-opus-5-5"], the model asked for
    assert arms.model_fault(PIN, outcome.models) != ""
    verdict, reason = _verdict(stdout, tmp_path=tmp_path)
    assert verdict == "VOID", (verdict, reason)  # pin: ("FAILED", "error")
    assert "no turn named the model" in reason


def test_a_run_with_no_result_and_no_turn_served_no_model():
    # Killed or crashed after the init frame, before any turn answered.
    stdout = _stream(_init())
    assert ARMS["claude-code"].parse(-9, stdout).models == []  # pin: ["claude-opus-5-5"]


def test_a_pinned_run_killed_before_any_model_reply_is_void(tmp_path):
    # Killed at the wall cap after the init frame, before any model answered.
    verdict, reason = _verdict(_stream(_init()), tmp_path=tmp_path, timed_out=True)
    assert verdict == "VOID", (verdict, reason)  # pin: ("FAILED", "timeout")
    assert "no turn named the model" in reason


# ---------- kinds the fix leaves alone ----------
def test_a_run_that_answered_then_hit_its_time_cap_still_times_out(tmp_path):
    stdout = _stream(_init(), _assistant(PIN))
    assert _verdict(stdout, tmp_path=tmp_path, timed_out=True) == ("FAILED", "timeout")


def test_a_turn_that_served_the_pin_is_still_counted(tmp_path):
    stdout = _stream(_init(), _assistant(PIN), _result(total_cost_usd=0.4))
    outcome = ARMS["claude-code"].parse(0, stdout)
    assert outcome.models == [PIN]
    assert arms.model_fault(PIN, outcome.models) == ""
    assert _verdict(stdout, tmp_path=tmp_path) == ("FAILED", "hidden_check")


def test_a_bedrock_turn_is_still_the_pin():
    stdout = _stream(_init(), _assistant(f"global.anthropic.{PIN}"), _result())
    assert arms.model_fault(PIN, ARMS["claude-code"].parse(0, stdout).models) == ""


def test_a_fallback_turn_still_voids_the_run(tmp_path):
    stdout = _stream(_init(), _assistant(PIN), _assistant("other-served-model"), _result())
    outcome = ARMS["claude-code"].parse(0, stdout)
    assert outcome.models == [PIN, "other-served-model"]
    assert _verdict(stdout, tmp_path=tmp_path)[0] == "VOID"


def test_an_error_after_real_turns_is_still_scored(tmp_path):
    # The agent ran on the pin, then the run ended in an error: the agent's FAILED run.
    stdout = _stream(_init(), _assistant(PIN), _result(is_error=True, subtype="error_max_turns"))
    assert _verdict(stdout, tmp_path=tmp_path) == ("FAILED", "error")


def test_without_a_pin_an_error_run_is_scored_as_before(tmp_path):
    stdout = _stream(_init(), _assistant("<synthetic>", "API Error"), _result(is_error=True))
    assert _verdict(stdout, tmp_path, pin="") == ("FAILED", "error")
