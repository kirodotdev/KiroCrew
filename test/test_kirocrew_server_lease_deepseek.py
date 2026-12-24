"""A DeepSeek chat on a runner runs with Kiro Crew's gate in it, or does not start.

Spec: ``docs/system-specs/modules/kirocrew-server.md``, "Asks with the computer off".
The session host around it: ``test_kirocrew_server_attached_runtime.py``.
"""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path
from typing import Any

import pytest

from kiro_crew.acp.harness import deepseek
from kiro_crew.acp.runner_gate import GateLedger, held_there, say_held
from kiro_crew.acp.transport_errors import AcpError
from kiro_crew.kirocrew_server.sandboxes import lease_deepseek
from kiro_crew.kirocrew_server.sandboxes.base import SandboxError
from kiro_crew.kirocrew_server.sandboxes.session_host import gated, harness_argv
from kiro_crew.kirocrew_server.sandboxes.session_open_state import restoring_method


class _Started(BaseException):
    """What ``os.execve`` or the Windows child was given, in place of running it."""

    def __init__(self, argv: list[str], env: dict[str, str]) -> None:
        self.argv, self.env = argv, env


@pytest.fixture
def lease(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """A lease with a ``dsh``, whose gate loads unless ``issue`` says otherwise."""
    seen: dict[str, Any] = {"issue": ""}

    def verify(session: Any, _backend: str, argv: list[str], ext: str, marker: str, nonce: str, **kw):  # type: ignore[no-untyped-def]
        assert os.path.isdir(os.path.dirname(marker))
        seen.update(argv=argv, extension=ext, marker=marker, nonce=nonce, **kw)
        return seen["issue"], "remedy"

    def execve(_path: str, argv: list[str], env: dict[str, str]) -> None:
        raise _Started(argv, env)

    monkeypatch.setattr(shutil, "which", lambda name, path=None: f"/bin/{name}")
    monkeypatch.setattr(deepseek, "_seal_deepseek_gate_extension", lambda: "/own/gate.mjs")
    monkeypatch.setattr(deepseek, "_write_deepseek_gate_patch", lambda _e, _v="": "/own/p.yml")
    monkeypatch.setattr(deepseek, "_verify_deepseek_gate", verify)
    monkeypatch.setattr(lease_deepseek.os, "execve", execve)
    monkeypatch.setattr(
        lease_deepseek.subprocess, "call", lambda argv, env: execve(argv[0], argv, env)
    )
    monkeypatch.setenv("DEEPSEEK_API_KEY", "k")
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    return seen


def test_the_harness_runs_the_composition_that_was_checked(lease: dict[str, Any]) -> None:
    with pytest.raises(_Started) as started:
        lease_deepseek.main(["--extension", "/given/gate.mjs", "--patch", "/given/p.yml"])
    argv, env = started.value.argv, started.value.env
    assert argv == lease["argv"] and argv[-2:] == ["--patch", "/given/p.yml"]
    assert "--profile" in argv and lease["extension"] == "/given/gate.mjs"
    assert lease["child_scrub_names"] == ("DEEPSEEK_API_KEY",)
    assert env["KIROCREW_DSH_GATE_SESSION"] == lease["nonce"]
    assert env["DSH_PERMISSION_MODE"] == deepseek.DEEPSEEK_PERMISSION_MODE
    # The check leaves nothing behind, in the folder or in the harness's environment.
    assert not os.path.exists(os.path.dirname(lease["marker"]))
    assert env["KIROCREW_HOME"].endswith("home") and "KIROCREW_DSH_GATE_MARKER" not in env


def test_a_container_writes_the_gate_itself(
    lease: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("DEEPSEEK_API_KEY")
    monkeypatch.delenv("KIROCREW_HOME")
    with pytest.raises(_Started) as started:
        lease_deepseek.main([])
    assert lease["extension"] == "/own/gate.mjs" and started.value.argv[-1] == "/own/p.yml"
    assert lease["child_scrub_names"] == () and "KIROCREW_HOME" not in started.value.env


def test_a_gate_that_did_not_load_starts_nothing(lease: dict[str, Any]) -> None:
    lease["issue"] = "the marker was not written"
    with pytest.raises(SystemExit) as ended:
        lease_deepseek.main([])
    assert "the marker was not written" in str(ended.value.code)


def test_a_missing_harness_is_said_as_a_shell_says_it(
    lease: dict[str, Any], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(shutil, "which", lambda name, path=None: None)
    with pytest.raises(SystemExit) as ended:
        lease_deepseek.main([])
    assert ended.value.code == 127 and "dsh was not found" in capsys.readouterr().err


def test_where_the_gate_is_written_depends_on_the_lease(
    lease: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    program = ["-I", "-m", lease_deepseek.PROGRAM]
    assert harness_argv("deepseek", in_container=True) == ["python3", *program]
    given = ["--extension", "/own/gate.mjs", "--patch", "/own/p.yml"]
    assert harness_argv("deepseek") == [sys.executable, *program, *given]

    def refuse() -> str:
        raise AcpError("the plugin was changed")

    monkeypatch.setattr(deepseek, "_seal_deepseek_gate_extension", refuse)
    with pytest.raises(SandboxError, match="the plugin was changed"):
        harness_argv("deepseek")


def test_only_deepseek_is_gated_and_each_harness_restores_its_own_way() -> None:
    assert gated("deepseek") and not gated("kas") and not gated("claude")
    assert restoring_method("deepseek") == restoring_method("codex") == "session/resume"
    assert restoring_method("kas") == restoring_method("claude") == "session/load"


# -- the record of what was asked and allowed ------------------------------------------------
def _ask(call: str, conversation: str = "c-1") -> dict[str, Any]:
    options = [{"optionId": "y", "kind": "allow_once"}, {"optionId": "n", "kind": "reject_once"}]
    params = {"sessionId": conversation, "toolCall": {"toolCallId": call}, "options": options}
    return {"id": 1, "method": "session/request_permission", "params": params}


def _done(call: str, conversation: str = "c-1", status: str = "completed") -> dict[str, Any]:
    update = {"sessionUpdate": "tool_call_update", "toolCallId": call, "status": status}
    return {"method": "session/update", "params": {"sessionId": conversation, "update": update}}


def _chose(option: str, outcome: str = "selected") -> dict[str, Any]:
    return {"id": 1, "result": {"outcome": {"outcome": outcome, "optionId": option}}}


def test_an_allowed_call_may_complete_once() -> None:
    ledger = GateLedger()
    ledger.asked(_ask("a"))
    ledger.answered(_ask("a"), _chose("y"))
    assert ledger.issue(_done("a", "c-2"))  # another conversation's ask is no word for it
    assert ledger.issue(_done("a")) == ""
    assert "without asking" in ledger.issue(_done("a"))


@pytest.mark.parametrize(
    "answer", [_chose("n"), _chose("y", "cancelled"), _chose("unknown"), {"id": 1, "error": {}}]
)
def test_a_call_nobody_allowed_may_only_fail(answer: dict[str, Any]) -> None:
    ledger = GateLedger()
    for status in ("failed", "completed"):
        ledger.asked(_ask("a"))
        ledger.answered(_ask("a"), answer)
        said = ledger.issue(_done("a", status=status))
        assert bool(said) is (status == "completed")


def test_the_host_says_that_it_keeps_the_record() -> None:
    said = say_held({"protocolVersion": 1, "agentCapabilities": {"_meta": {"x": 1}}})
    assert said["protocolVersion"] == 1 and said["agentCapabilities"]["_meta"]["x"] == 1
    assert held_there(said["agentCapabilities"]) and not held_there({})
    assert held_there(say_held({})["agentCapabilities"]) and say_held(None) is None
