"""The self-kill floor does not read ``$KIROCREW_SCRATCH`` as the product's name.

Stopping the session's own background jobs by a path under its scratch folder is
not a kill of the gateway, while every spelling that does name the product, or that
can rebind the variable to it, stays refused.
"""

from __future__ import annotations

import json
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from denied_builtins_on import keystone_with_builtins_on

import kiro_crew.sel as sel_mod
from kiro_crew import agent_scratch
from kiro_crew.acp.client import AcpClient
from kiro_crew.acp.types import JsonRpcMessage
from kiro_crew.hook_runtime.tool_identity import ToolCall
from kiro_crew.llm_helpers import ToolApprovalPolicy, _resolve_permission
from kiro_crew.platform.guest_paths import GuestPathParams, runs_in_session_shell
from kiro_crew.providers.base import EVENT_PERMISSION_REQUEST, LLMEvent
from kiro_crew.security import is_denied
from kiro_crew.security.self_kill_scratch_var import bound_scratch, substitute_scratch_reads

# A Windows scratch path (drive letter, backslashes) is never substituted, so the
# exemption, and the tests that it allows a kill, are POSIX-only.
POSIX_ONLY = pytest.mark.skipif(sys.platform == "win32", reason="the exemption is POSIX-only")

ALLOWED = [
    'kill $(pgrep -f "$KIROCREW_SCRATCH/picks33/kit/cut.sh")',
    'kill $(pgrep -f "${KIROCREW_SCRATCH}/picks33/kit/cut.sh")',
    "kill $(pgrep -f $KIROCREW_SCRATCH/picks33/kit/cut.sh)",
    'pkill -f "$KIROCREW_SCRATCH/picks33/kit/cut.sh"',
    "pkill -f ${KIROCREW_SCRATCH}/x",
    'killall -r "$KIROCREW_SCRATCH/x"',
    'P=$(pgrep -f "$KIROCREW_SCRATCH/x"); kill $P',
    'pgrep -f "$KIROCREW_SCRATCH/x" | xargs kill',
    'for p in $(pgrep -f "$KIROCREW_SCRATCH/x"); do kill $p; done',
    # kiro-cli's display title for the same commands.
    'Running: pkill -f "$KIROCREW_SCRATCH/run.sh"',
    'Running: kill $(pgrep -f "$KIROCREW_SCRATCH/x")',
]

DENIED = [
    # The product named literally, in every form the floor already refused.
    "kill $(pgrep -f kirocrew)",
    'kill $(pgrep -f "kirocrew")',
    "kill `pgrep -f kirocrew`",
    "pkill kirocrew",
    "pkill -f kirocrew",
    "pkill -f /usr/local/bin/kirocrew",
    "pkill -f 'x|kirocrew'",
    "killall kirocrew",
    "killall kiro-crew",
    "pgrep -f kirocrew | xargs kill",
    "P=$(pgrep -f kirocrew); kill $P",
    # The scratch variable beside a real target.
    'pkill -f "$KIROCREW_SCRATCH" ; pkill kirocrew',
    'pkill -f "$KIROCREW_SCRATCH/x" && pkill -f kirocrew',
    'pkill -f "$KIROCREW_SCRATCH|kirocrew"',
    'pkill -f "$KIROCREW_SCRATCH/kirocrew"',
    'kill $(pgrep -f "$KIROCREW_SCRATCH/x" ; pgrep -f kirocrew)',
    # Text glued to the read, inside or after the quotes, can widen the pattern.
    "pkill -f \"$KIROCREW_SCRATCH/x\"'|.*'",
    'pkill -f "$KIROCREW_SCRATCH/x"$Y',
    'pkill -f "a|$KIROCREW_SCRATCH/x"',
    "pkill -f x$KIROCREW_SCRATCH/x",
    'pkill -f "$KIROCREW_SCRATCH/x |.*"',
    'pkill -f "$KIROCREW_SCRATCH/x|.*"',
    # A nested payload is read as before: the floor judges it whole.
    "bash -c 'pkill -f \"$KIROCREW_SCRATCH/x\"'",
    # A frame that may not keep the variable: unset, ``/kiro`` alone names the gateway.
    "env -i bash -c 'pkill -f \"$KIROCREW_SCRATCH/kiro\"'",
    'env -i pkill -f "$KIROCREW_SCRATCH/kiro"',
    'sudo pkill -f "$KIROCREW_SCRATCH/kiro"',
    'E=env; $E -i pkill -f "$KIROCREW_SCRATCH/kiro"',
    'C="env -i"; $C pkill -f "$KIROCREW_SCRATCH/kiro"',
    'exec -c pkill -f "$KIROCREW_SCRATCH/kiro"',
    # Shell state changed before the kill: the variable may differ from the launch value.
    'kill -0 0\nunset K{IRO,NOT}CREW_SCRATCH\npkill -f "$KIROCREW_SCRATCH/kiro"',
    'kill -0 0\nunset K{IRO,NOT}CREW_SCRATCH\nkill $(pgrep -f "$KIROCREW_SCRATCH/kiro")',
    'kill -0 0\nunset K{IRO,NOT}CREW_SCRATCH\npgrep -f "$KIROCREW_SCRATCH/kiro" | xargs kill',
    'kill -0 0\r\nunset x; pkill -f "$KIROCREW_SCRATCH/kiro"',
    'kill -0 K{IRO,NOT}CREW_SCRATCH; pkill -f "$KIROCREW_SCRATCH/kiro"',
    'pkill -f "$KIROCREW_SCRATCH/kiro" *',
    # An option that selects more than the pattern names (inverted, counted, a pid file).
    'pgrep -v -f "$KIROCREW_SCRATCH/run.sh" | xargs kill',
    'kill $(pgrep -v -f "$KIROCREW_SCRATCH/run.sh")',
    'P=$(pgrep --inverse -f "$KIROCREW_SCRATCH/run.sh"); kill $P',
    'pgrep -vf "$KIROCREW_SCRATCH/run.sh" | xargs kill',
    'pkill -fv "$KIROCREW_SCRATCH/run.sh"',
    'kill $(pgrep -c -f "$KIROCREW_SCRATCH/run.sh")',
    'pkill -F "$KIROCREW_SCRATCH/pid"',
    'kill $(cat "$KIROCREW_SCRATCH/pid")',
    'pgrep -f "$KIROCREW_SCRATCH/x" | xargs -I{} kill {}',
    # An option that prints the process's arguments next to its pid: the words reach kill.
    'kill $(pgrep -af "$KIROCREW_SCRATCH/worker.py")',
    'kill $(pgrep -fa "$KIROCREW_SCRATCH/worker.py")',
    'kill $(pgrep -a -f "$KIROCREW_SCRATCH/worker.py")',
    'kill $(pgrep -lf "$KIROCREW_SCRATCH/worker.py")',
    'kill $(pgrep -fl "$KIROCREW_SCRATCH/worker.py")',
    'kill $(pgrep -l -f "$KIROCREW_SCRATCH/worker.py")',
    'pgrep -a -f "$KIROCREW_SCRATCH/worker.py" | xargs kill',
    'pgrep -af "$KIROCREW_SCRATCH/worker.py" | xargs kill',
    'pgrep --list-full -f "$KIROCREW_SCRATCH/worker.py" | xargs kill',
    'P=$(pgrep --list-name -f "$KIROCREW_SCRATCH/worker.py"); kill $P',
    # A binding of a variable the shell itself reads changes how the kill runs.
    "for IFS in /; do killall -r $KIROCREW_SCRATCH/x; done",
    "for IFS in /; do killall --regexp $KIROCREW_SCRATCH/x; done",
    "for PATH in /tmp; do pkill -f $KIROCREW_SCRATCH/x; done",
    'IFS=$(pgrep -f "$KIROCREW_SCRATCH/x"); killall -r $KIROCREW_SCRATCH/x',
    'Pid=$(pgrep -f "$KIROCREW_SCRATCH/x"); kill $Pid',
    # A command after a closing ``)`` is a command too.
    'V=$(cat /tmp/n); unset $V; pkill -f "$KIROCREW_SCRATCH/kiro"',
    'kill $(pgrep -f "$KIROCREW_SCRATCH/x") ; unset $P; pkill -f "$KIROCREW_SCRATCH/kiro"',
    'P=$(pgrep -f "$KIROCREW_SCRATCH/x")| unset $P; pkill -f "$KIROCREW_SCRATCH/kiro"',
    'P=$(pgrep -f "$KIROCREW_SCRATCH/x")&& export P; pkill -f "$KIROCREW_SCRATCH/kiro"',
    'unset ${!K*}; pkill -f "$KIROCREW_SCRATCH/kiro"',
    'unset ${!K*}; kill $(pgrep -f "$KIROCREW_SCRATCH/kiro")',
    'unset ${!K*}; pgrep -f "$KIROCREW_SCRATCH/kiro" | xargs kill',
    'unset -v "${!K@}"; pkill -f "$KIROCREW_SCRATCH/kiro"',
    'f() { unset ${!K*}; }; f; pkill -f "$KIROCREW_SCRATCH/kiro"',
    'set -a; pkill -f "$KIROCREW_SCRATCH/kiro"',
    'nohup pkill -f "$KIROCREW_SCRATCH/kiro"',
    'IFS=$(echo /); pkill -f "$KIROCREW_SCRATCH/kiro"',
    'pkill -f "$KIROCREW_SCRATCH/kiro" $Z',
    # A redirect glued to an operator hides the program after it (``cat``, ``unset``, ``tee``).
    'V=$(pgrep zz;</tmp/n cat); pgrep zz;</dev/null unset $V; pkill -f "$KIROCREW_SCRATCH/kiro"',
    'V=$(pgrep zz|</tmp/n cat); pgrep zz|</dev/null unset $V; pkill -f "$KIROCREW_SCRATCH/kiro"',
    'pkill -f "$KIROCREW_SCRATCH/kiro" > >(tee x)',
    # A bare read, or one with a regex operator, is an empty or open pattern when unset.
    "env -i bash -c 'pkill -f \"$KIROCREW_SCRATCH\"'",
    'pkill -f "$KIROCREW_SCRATCH"',
    'pkill -f "${KIROCREW_SCRATCH}"',
    'pkill -f "$KIROCREW_SCRATCH/"',
    'pkill -f "$KIROCREW_SCRATCH/x|"',
    'pkill -f "$KIROCREW_SCRATCH/.*"',
    'pkill -f "$KIROCREW_SCRATCH/x" "$KIROCREW_SCRATCH"',
    # Other KIROCREW_* variables can name the product.
    'pkill -f "$KIROCREW_HOME"',
    'kill $(pgrep -f "$KIROCREW_HOME")',
    'pkill -f "$KIROCREW_BIN"',
    # Different variable, different case, or a computed name.
    'pkill -f "$KIROCREW_SCRATCH_X"',
    'pkill -f "$KIROCREW_SCRATCHkirocrew"',
    'pkill -f "$kirocrew_scratch/x"',
    'pkill -f "KIROCREW_SCRATCH"',
    # The command rebinds the variable, so its value is not the scratch folder.
    'KIROCREW_SCRATCH=kirocrew pkill -f "$KIROCREW_SCRATCH"',
    'export KIROCREW_SCRATCH=kirocrew; pkill -f "$KIROCREW_SCRATCH"',
    'KIROCREW_SCRATCH=kiro; pkill -f "${KIROCREW_SCRATCH}crew"',
    'pkill -f "${KIROCREW_SCRATCH:=kirocrew}"',
    'read KIROCREW_SCRATCH <<< kirocrew; pkill -f "$KIROCREW_SCRATCH"',
    'declare "KIROCREW_SCRATCH"=kirocrew; pkill -f "$KIROCREW_SCRATCH"',
    "bash -c 'KIROCREW_SCRATCH=kirocrew; pkill -f $KIROCREW_SCRATCH'",
]


@pytest.fixture(autouse=True)
def neutral_scratch_root(_floor_monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """A root whose path does not name the product (the test home's does).

    ``_floor_monkeypatch`` (D11), so a test's ``monkeypatch.undo()`` cannot lift it.
    """
    root = tmp_path / "data" / "scratch"
    _floor_monkeypatch.setattr(agent_scratch, "scratch_root", lambda: root)


@pytest.fixture
def session_scratch() -> Iterator[str]:
    """A session's real scratch folder, bound as the host binds it for one judgement."""
    path = str(agent_scratch.scratch_root() / "a1b2c3d4")
    with bound_scratch(path):
        yield path


@POSIX_ONLY
@pytest.mark.parametrize("command", ALLOWED)
def test_scratch_path_kill_is_allowed_with_the_sessions_real_scratch(
    command: str, session_scratch: str
) -> None:
    assert is_denied(command) is None


@pytest.mark.parametrize("command", DENIED)
def test_real_self_kill_stays_refused(command: str, session_scratch: str) -> None:
    assert is_denied(command) is not None


@pytest.mark.parametrize("command", [c for c in ALLOWED if not c.startswith("for ")])
def test_a_caller_with_no_scratch_context_is_judged_as_on_main(command: str) -> None:
    # (main already allows the ``for`` loop form; it is not a kill target the floor reads.)
    assert is_denied(command) is not None


@pytest.mark.parametrize(
    "binding",
    [
        "",  # scratch allocation failed: the variable is unset in the process
        None,
        "/usr/local/bin",  # outside the managed scratch root
        "relative/a1b2",
        "SCRATCH/../../bin",  # escapes the root once normalised
        "SCRATCH/a b",  # not a plain path
        "SCRATCH",  # the root itself, not a session's folder
    ],
)
def test_an_unset_or_untrusted_scratch_value_gives_no_exemption(binding: "str | None") -> None:
    if binding is not None:
        binding = binding.replace("SCRATCH", str(agent_scratch.scratch_root()))
    with bound_scratch(binding):
        assert is_denied('pkill -f "$KIROCREW_SCRATCH/kiro"') is not None
        assert is_denied('kill $(pgrep -f "$KIROCREW_SCRATCH/x")') is not None


@POSIX_ONLY
def test_the_real_path_is_what_the_floor_judges(session_scratch: str) -> None:
    raw = 'pkill -f "${KIROCREW_SCRATCH}/x" "$KIROCREW_SCRATCH/y"'
    assert substitute_scratch_reads(raw.lower(), raw) == (
        f'pkill -f "{session_scratch}/x" "{session_scratch}/y"'
    )
    # Without the submitted text the case is unknown, so nothing is substituted.
    assert substitute_scratch_reads(raw.lower(), None) is None


async def _unattended_verdict(command: str, scratch_binding: str) -> bool:
    """Whether the unattended permission path approves a shell call stamped *scratch_binding*."""
    approved: list[str] = []

    class _Provider:
        async def approve_tool(self, request_id: str) -> None:
            approved.append(request_id)

        async def reject_tool(self, request_id: str) -> None:
            pass

    event = LLMEvent(
        kind=EVENT_PERMISSION_REQUEST,
        title=f"Running: {command}",
        request_id="r1",
        tool_kind="execute",
        tool_input=json.dumps({"command": command}),
        raw_tool_params={"command": command},
        shell_classified=True,
        is_shell=True,
        scratch_binding=scratch_binding,
    )
    with patch.object(sel_mod, "sel", lambda: MagicMock()):
        ok = await _resolve_permission(
            _Provider(), event, ToolApprovalPolicy.AUTO_APPROVE, None  # type: ignore[arg-type]
        )
    return bool(ok) and approved == ["r1"]


@POSIX_ONLY
@pytest.mark.asyncio
async def test_the_unattended_permission_scan_reads_the_events_binding(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Every built-in row ships off, so this owner has turned the self-kill row on.
    keystone_with_builtins_on(monkeypatch, enabled_ids=["self-protection-kill"])
    command = 'pkill -f "$KIROCREW_SCRATCH/run.sh"'
    real = str(agent_scratch.scratch_root() / "a1b2c3d4")
    assert await _unattended_verdict(command, real) is True
    assert await _unattended_verdict(command, "") is False


def test_the_binding_rides_the_permission_event_into_the_gate() -> None:
    class _Event:
        scratch_binding = "/data/scratch/a1b2"

    call = ToolCall.from_event(_Event())
    assert call.scratch_binding == "/data/scratch/a1b2"
    assert call.kwargs()["scratch_binding"] == "/data/scratch/a1b2"
    assert ToolCall.from_event(object()).scratch_binding == ""


def test_only_a_shell_call_the_session_runs_is_stamped() -> None:
    assert runs_in_session_shell(True, "", {"command": "pkill -f x"}) is True
    assert runs_in_session_shell(True, "", None) is True
    # An MCP server, or a remote workspace's guest shell, runs it in another environment.
    assert runs_in_session_shell(True, "workspace", {"command": "pkill -f x"}) is False
    assert runs_in_session_shell(True, "", GuestPathParams({"command": "x"}, root="/w")) is False
    placed_or_not = GuestPathParams({"command": "x"}, root="/w", also_local=True)
    assert runs_in_session_shell(True, "", placed_or_not) is False
    assert runs_in_session_shell(False, "", {"path": "x"}) is False


@pytest.mark.parametrize("server", ["", "probe:probe-mcp"], ids=["own-shell", "mcp-server"])
def test_the_client_stamps_only_its_own_shell_call_with_its_scratch(
    server: str, tmp_path: Path
) -> None:
    command = 'pkill -f "$KIROCREW_SCRATCH/run.sh"'
    client = AcpClient(work_dir=tmp_path)
    client._scratch_dir = tmp_path / "scratch" / "a1b2"
    update: dict[str, Any] = {
        "sessionUpdate": "tool_call",
        "toolCallId": "c1",
        "kind": "execute",
        "title": command,
        "status": "in_progress",
        "rawInput": {"command": command},
    }
    if server:  # an MCP server's tool: the server runs it in its own environment
        update["_meta"] = {"kiro": {"toolName": "run", "mcpServerName": server}}
    client._extract_tool_event(JsonRpcMessage(method="session/update", params={"update": update}))
    tool_call = {"title": "Run command", "toolCallId": "c1", "rawInput": {"command": command}}
    options = [{"id": "allow_once", "label": "Allow"}]
    event = client._build_permission_event(
        JsonRpcMessage(
            id=900,
            method="session/requestPermission",
            params={"toolCall": tool_call, "options": options},
        )
    )
    assert event is not None and event.mcp_server_name == server
    assert event.scratch_binding == ("" if server else str(client._scratch_dir))
