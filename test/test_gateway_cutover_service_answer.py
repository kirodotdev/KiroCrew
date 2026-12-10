"""The ``service`` object ``GET /api/gateway/live-target`` answers (``plan.service_answer``).

Each field on each manager branch: a systemd user unit, a launchd agent, a gateway no
manager owns that the foreground restart drives, a Windows host (where nothing here
drives a gateway that a scheduled task starts), and a host with no manager at all.
Every branch runs the real backends over a recorded ``run_tool``. The answer carries
facts only: a start identity that is not a plain number is dropped, so a token a probe
printed never reaches it, no path is in it, and the restart command is the generic one.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, Callable

import pytest

from kiro_crew.gateway_cutover import host_tools, plan, service
from kiro_crew.service import gateway_backends as backends
from kiro_crew.testing.synthetic_credentials import github_classic

UNIT = "kirocrew.service"
LABEL = "dev.kirocrew.gateway"
STAMP = "123456789"
PID = 4242
MANUAL = "kirocrew restart"

IS_ACTIVE = ("systemctl", "--user", "is-active")
SHOW = ("systemctl", "--user", "show")
CAT = ("systemctl", "--user", "cat")
PRINT = ("launchctl", "print")

_POSIX_ONLY = pytest.mark.skipif(
    sys.platform == "win32", reason="the foreground restart is POSIX-only"
)


class _Tools:
    """A ``host_tools.run_tool`` double: each argv prefix has its answer, and every call is kept."""

    def __init__(self, answers: dict[tuple[str, ...], tuple[int, str, str]] | None = None) -> None:
        self.answers = answers or {}
        self.calls: list[list[str]] = []

    async def __call__(
        self, cmd: list[str], *, timeout: float = 30, env: Any = None
    ) -> tuple[int, str, str]:
        self.calls.append(list(cmd))
        for prefix, answer in self.answers.items():
            if tuple(cmd[: len(prefix)]) == prefix:
                return answer
        return 1, "", ""


@pytest.fixture(autouse=True)
def _hermetic_host(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """No unit file under the user unit directory, a throwaway data home, no service launch."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    monkeypatch.delenv("KIROCREW_SERVICE_MANAGED", raising=False)
    return home


def _host(
    monkeypatch: pytest.MonkeyPatch,
    platform: str,
    tools: _Tools,
    *,
    tools_present: tuple[str, ...] = ("systemctl", "launchctl"),
    foreground: backends.ForegroundBackend | None = None,
) -> None:
    """Drive the real backend for *platform* over *tools*, with *foreground* as the last resort."""

    def which(name: str) -> str | None:
        return f"/usr/bin/{name}" if name in tools_present else None

    def gateway_backend() -> backends.GatewayServiceBackend | None:
        return backends.backend(
            tools,
            unit=lambda: UNIT,
            label=lambda: LABEL,
            platform=platform,
            which=which,
            dropin_path=service._dropin_path,
            dropin_content=service._dropin_content,
        )

    monkeypatch.setattr(service, "_gateway_backend", gateway_backend)
    monkeypatch.setattr(service, "_foreground_backend", lambda: foreground)


def _foreground(tmp_path: Path, *, confined: str | None = None) -> backends.ForegroundBackend:
    """A real foreground backend over one live run-marker whose launcher is ``kirocrew``."""
    launcher = tmp_path / "bin" / "kirocrew"
    launcher.parent.mkdir()
    launcher.write_text("#!/bin/sh\n", encoding="utf-8")
    launcher.chmod(0o755)

    def spawn(argv: list[str]) -> None:
        raise AssertionError("a read restarts nothing")

    return backends.ForegroundBackend(
        marker_ports=lambda: [8123],
        read_pid=lambda port: PID,
        read_launcher=lambda port: str(launcher),
        pid_exists=lambda pid: pid == PID,
        spawn=spawn,
        confinement=lambda: confined,
        desktop_supervised=lambda port: False,
    )


def _no_secret(answer: dict[str, object], *forbidden: str) -> None:
    text = json.dumps(answer)
    for value in forbidden:
        assert value not in text, value
    assert "secret" not in text.lower()
    assert answer["manual_restart_command"] == MANUAL
    assert "/" not in MANUAL and "\\" not in MANUAL


# ── systemd user unit ─────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_a_running_user_unit_answers_systemd_with_its_start_stamp(
    monkeypatch, _hermetic_host
) -> None:
    tools = _Tools({IS_ACTIVE: (0, "active\n", ""), SHOW: (0, f"{STAMP}\n", "")})
    _host(monkeypatch, "linux", tools)
    answer = await plan.service_answer()
    assert answer == {
        "manager": "systemd",
        "active": True,
        "start_id": STAMP,
        "reason": None,
        "manual_restart_command": MANUAL,
    }
    # The cached probes only: one is-active and one start-stamp read, and no reason probe.
    assert [call[:3] for call in tools.calls] == [list(IS_ACTIVE), list(SHOW)]
    _no_secret(answer, str(_hermetic_host))


@pytest.mark.asyncio
async def test_a_stopped_user_unit_answers_manual_and_says_why(monkeypatch) -> None:
    tools = _Tools(
        {IS_ACTIVE: (3, "inactive\n", ""), CAT: (0, "[Service]\n", ""), SHOW: (0, "0\n", "")}
    )
    _host(monkeypatch, "linux", tools)
    answer = await plan.service_answer()
    assert (answer["manager"], answer["active"], answer["start_id"]) == (None, False, None)
    assert isinstance(answer["reason"], str)
    assert UNIT in answer["reason"] and "exists but is not running" in answer["reason"]
    assert answer["manual_restart_command"] == MANUAL


@pytest.mark.asyncio
async def test_a_gateway_outside_the_user_unit_names_the_unit_it_looked_for(monkeypatch) -> None:
    tools = _Tools({IS_ACTIVE: (3, "inactive\n", ""), CAT: (1, "", "No files found\n")})
    _host(monkeypatch, "linux", tools)
    answer = await plan.service_answer()
    assert (answer["manager"], answer["active"], answer["start_id"]) == (None, False, None)
    assert answer["reason"] == plan._make_live_status_error("no_user_unit")
    assert UNIT in answer["reason"] and "kirocrew service install" in answer["reason"]


# ── launchd agent ─────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_a_running_launchd_agent_answers_launchd_with_its_pid(monkeypatch) -> None:
    tools = _Tools({PRINT: (0, f"{LABEL} = {{\n\tstate = running\n\tpid = {PID}\n}}\n", "")})
    _host(monkeypatch, "darwin", tools)
    answer = await plan.service_answer()
    assert answer == {
        "manager": "launchd",
        "active": True,
        "start_id": str(PID),
        "reason": None,
        "manual_restart_command": MANUAL,
    }
    assert all(call[:2] == list(PRINT) and call[2].endswith(f"/{LABEL}") for call in tools.calls)


@pytest.mark.asyncio
async def test_a_gateway_outside_the_launchd_agent_names_the_agent(monkeypatch) -> None:
    tools = _Tools({PRINT: (113, "", "Could not find service\n")})
    _host(monkeypatch, "darwin", tools)
    answer = await plan.service_answer()
    assert (answer["manager"], answer["active"], answer["start_id"]) == (None, False, None)
    assert answer["reason"] == plan._make_live_status_error("no_agent")
    assert LABEL in answer["reason"]


# ── a gateway no manager owns: the foreground restart ─────────────────────────


@_POSIX_ONLY
@pytest.mark.asyncio
async def test_an_unmanaged_gateway_answers_foreground_with_its_pid(
    monkeypatch, tmp_path, _hermetic_host
) -> None:
    tools = _Tools()
    _host(monkeypatch, "linux", tools, tools_present=(), foreground=_foreground(tmp_path))
    answer = await plan.service_answer()
    assert answer == {
        "manager": "foreground",
        "active": True,
        "start_id": str(PID),
        "reason": None,
        "manual_restart_command": MANUAL,
    }
    assert tools.calls == []
    # The run-marker's launcher is what a restart would run; the answer never names it.
    _no_secret(answer, str(tmp_path), str(_hermetic_host))


@_POSIX_ONLY
@pytest.mark.asyncio
async def test_a_confined_foreground_restart_is_manual_and_keeps_the_pid(
    monkeypatch, tmp_path
) -> None:
    """The start identity is reported either way: a page watching a manual restart reads it."""
    foreground = _foreground(tmp_path, confined="this process is confined: a test scope")
    _host(monkeypatch, "linux", _Tools(), tools_present=(), foreground=foreground)
    answer = await plan.service_answer()
    assert (answer["manager"], answer["active"], answer["start_id"]) == (None, False, str(PID))
    assert answer["reason"] == plan._make_live_status_error("no_systemd")
    assert "confined" not in answer["reason"]


@_POSIX_ONLY
@pytest.mark.asyncio
async def test_a_service_launched_gateway_never_answers_foreground(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("KIROCREW_SERVICE_MANAGED", "1")
    _host(monkeypatch, "linux", _Tools(), tools_present=(), foreground=_foreground(tmp_path))
    answer = await plan.service_answer()
    assert (answer["manager"], answer["active"], answer["start_id"]) == (None, False, None)


# ── Windows: a scheduled task is no manager a restart from here drives ────────


@pytest.mark.asyncio
async def test_a_windows_gateway_answers_manual_without_asking_any_manager(
    monkeypatch, tmp_path
) -> None:
    """A gateway a scheduled task starts, here a pod's: no backend applies, nothing spawns."""
    pod = tmp_path / ".kirocrew-pods" / "f2-task"
    pod.mkdir(parents=True)
    monkeypatch.setenv("KIROCREW_HOME", str(pod))
    tools = _Tools()
    _host(monkeypatch, "win32", tools)
    answer = await plan.service_answer()
    assert answer == {
        "manager": None,
        "active": False,
        "start_id": None,
        "reason": plan._make_live_status_error("no_systemd"),
        "manual_restart_command": MANUAL,
    }
    assert tools.calls == []
    _no_secret(answer, str(pod))


@pytest.mark.skipif(sys.platform != "win32", reason="the real Windows wiring")
@pytest.mark.asyncio
async def test_on_windows_the_real_wiring_asks_no_manager(monkeypatch) -> None:
    tools = _Tools()
    monkeypatch.setattr(host_tools, "run_tool", tools)
    answer = await plan.service_answer()
    assert (answer["manager"], answer["active"], answer["start_id"]) == (None, False, None)
    assert answer["reason"] == plan._make_live_status_error("no_systemd")
    assert tools.calls == []


# ── no manager at all ─────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_a_host_with_no_manager_answers_manual(monkeypatch) -> None:
    tools = _Tools()
    _host(monkeypatch, "linux", tools, tools_present=())
    answer = await plan.service_answer()
    assert answer == {
        "manager": None,
        "active": False,
        "start_id": None,
        "reason": plan._make_live_status_error("no_systemd"),
        "manual_restart_command": MANUAL,
    }
    assert tools.calls == []


@pytest.mark.asyncio
async def test_a_probe_that_raises_answers_manual_with_no_detail(monkeypatch) -> None:
    def broken() -> None:
        raise RuntimeError("/home/someone/.kiro/crew/run/gateway-8123.secret")

    monkeypatch.setattr(service, "_gateway_backend", broken)
    answer = await plan.service_answer()
    assert (answer["manager"], answer["active"], answer["start_id"]) == (None, False, None)
    assert isinstance(answer["reason"], str) and "could not be asked" in answer["reason"]
    _no_secret(answer, "/home/someone", "gateway-8123")


# ── the start identity is a number or nothing ─────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "printed",
    [
        pytest.param(github_classic, id="token"),
        pytest.param(lambda: "１２３", id="non-ascii-digits"),
        pytest.param(lambda: "²", id="superscript"),
        pytest.param(lambda: "1" * (plan._START_ID_MAX_DIGITS + 1), id="too-long"),
        pytest.param(lambda: "12 34", id="two-fields"),
    ],
)
async def test_a_start_identity_that_is_no_number_is_dropped(
    printed: Callable[[], str], monkeypatch
) -> None:
    value = printed()
    tools = _Tools({IS_ACTIVE: (0, "active\n", ""), SHOW: (0, f"{value}\n", "")})
    _host(monkeypatch, "linux", tools)
    answer = await plan.service_answer()
    assert (answer["manager"], answer["active"], answer["start_id"]) == ("systemd", True, None)
    assert value not in json.dumps(answer, ensure_ascii=False)


@pytest.mark.asyncio
async def test_the_longest_start_identity_is_kept(monkeypatch) -> None:
    longest = "9" * plan._START_ID_MAX_DIGITS
    tools = _Tools({IS_ACTIVE: (0, "active\n", ""), SHOW: (0, f"{longest}\n", "")})
    _host(monkeypatch, "linux", tools)
    assert (await plan.service_answer())["start_id"] == longest
