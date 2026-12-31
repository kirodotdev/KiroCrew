"""The ``service`` object ``GET /api/gateway/live-target`` answers (``gateway_service_facts``).

Each field on each manager branch: a systemd user unit, a launchd agent, a gateway no
manager owns that the foreground restart drives, a Windows host (where nothing here
drives a gateway that a scheduled task starts), and a host with no manager at all.
Every branch runs the real backends over a recorded ``run_tool``. The verdict is
``gateway_backends.restart_check``, the check the cutover acts on, so a running agent
whose definition the cutover refuses answers manual, and a gateway the desktop app runs
says to quit it. The answer carries facts only: a start identity that is not a plain
number is dropped, so a token a probe printed never reaches it, no path is in it, and
the restart command is the generic one. One read is reused, and shared while in flight.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path
from typing import Any, Callable
from unittest.mock import AsyncMock

import pytest

from kiro_crew import gateway_service_facts as facts_mod
from kiro_crew.gateway_cutover import host_tools, plan, service
from kiro_crew.service import gateway_backends as backends
from kiro_crew.testing.synthetic_credentials import github_classic

UNIT = "kirocrew.service"
LABEL = "dev.kirocrew.gateway"
STAMP = "123456789"
#: This gateway's own pid: what a manager that runs it reports.
PID = os.getpid()
MANUAL = "kirocrew restart"

IS_ACTIVE = ("systemctl", "--user", "is-active")
SHOW = ("systemctl", "--user", "show")
CAT = ("systemctl", "--user", "cat")
PRINT = ("launchctl", "print")
MAIN_PID = (*SHOW, UNIT, "--property=MainPID")
#: A loaded user unit that is running this gateway.
RUNNING = {
    CAT: (0, "[Service]\n", ""),
    IS_ACTIVE: (0, "active\n", ""),
    MAIN_PID: (0, f"MainPID={PID}\n", ""),
}
#: ``launchctl print`` of a loaded agent that is running.
AGENT = {PRINT: (0, f"{LABEL} = {{\n\tstate = running\n\tpid = {PID}\n}}\n", "")}

_POSIX_ONLY = pytest.mark.skipif(
    sys.platform == "win32", reason="the foreground restart is POSIX-only"
)


class _Tools:
    """A ``host_tools.run_tool`` double: each argv prefix has its answer, and every call is kept."""

    def __init__(self, answers: dict[tuple[str, ...], tuple[int, str, str]] | None = None) -> None:
        self.answers = answers or {}
        self.calls: list[list[str]] = []

    async def __call__(
        self,
        cmd: list[str],
        *,
        timeout: float = 30,
        env: Any = None,
        keep_session_services: bool = False,
    ) -> tuple[int, str, str]:
        self.calls.append(list(cmd))
        for prefix, answer in self.answers.items():
            if tuple(cmd[: len(prefix)]) == prefix:
                return answer
        return 1, "", ""


@pytest.fixture(autouse=True)
def _hermetic_host(tmp_path: Path, _floor_monkeypatch: pytest.MonkeyPatch) -> Path:
    """No unit file under the user unit directory, a throwaway data home, no service launch."""
    home = tmp_path / "home"
    home.mkdir()
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(home))
    _floor_monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    _floor_monkeypatch.delenv("KIROCREW_SERVICE_MANAGED", raising=False)
    # It asks the host's own service manager.
    identity = service.gateway_identity
    _floor_monkeypatch.setattr(identity, "restart_hits_another_gateway", lambda: False)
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


def _launchd_agent(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, *, contract_current: bool = True
) -> None:
    """An installed agent that runs through the live-gateway launcher.

    *contract_current* is whether its definition carries the bounded graceful restart
    contract a restart from here needs; the loaded job's copy always does.
    """
    launcher = tmp_path / "live-gateway"
    launcher.write_text("#!/bin/sh\n", encoding="utf-8")
    plist = tmp_path / f"{LABEL}.plist"
    plist.write_text(f"<string>{launcher}</string>\n", encoding="utf-8")
    monkeypatch.setattr(backends, "launchd_live_program", lambda: launcher)
    monkeypatch.setattr(backends, "PLIST_PATH", plist)
    monkeypatch.setattr(backends, "restart_contract_current", lambda _path: contract_current)
    monkeypatch.setattr(backends, "loaded_restart_contract_current", lambda _out: True)


def _foreground(
    tmp_path: Path, *, confined: str | None = None, desktop_app: bool = False
) -> backends.ForegroundBackend:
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
        desktop_supervised=lambda port: desktop_app,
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
    tools = _Tools({**RUNNING, SHOW: (0, f"{STAMP}\n", "")})
    _host(monkeypatch, "linux", tools)
    answer = await facts_mod.facts()
    assert answer == {
        "manager": "systemd",
        "active": True,
        "start_id": STAMP,
        "reason": None,
        "manual_restart_command": MANUAL,
    }
    # The cutover's check (loaded, running, running this process), then the start
    # stamp and whose it is.
    assert [call[2] for call in tools.calls] == ["cat", "is-active", "show", "show", "show"]
    _no_secret(answer, str(_hermetic_host))


@pytest.mark.asyncio
@pytest.mark.parametrize("platform", ["linux", "darwin"])
async def test_a_service_that_runs_another_gateway_is_manual_with_no_start_identity(
    monkeypatch, tmp_path, platform
) -> None:
    """A second gateway (Dev Mode) neither offers the live service's restart nor
    hands out its start identity, which would not change when this one restarts."""
    _launchd_agent(monkeypatch, tmp_path)
    other = 2**22 + 1  # above Linux's largest pid, so never this process
    tools = _Tools(
        {
            **RUNNING,
            MAIN_PID: (0, f"MainPID={other}\n", ""),
            SHOW: (0, f"{STAMP}\n", ""),
            PRINT: (0, f"\tpid = {other}\n", ""),
        }
    )
    _host(monkeypatch, platform, tools)
    answer = await facts_mod.facts()
    assert (answer["manager"], answer["active"], answer["start_id"]) == (None, False, None)
    assert answer["reason"] == plan._make_live_status_error("not_live_gateway")
    assert "second gateway" in answer["reason"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status", "hits_other", "command"),
    [
        ("not_live_gateway", False, None),
        ("no_user_unit", True, None),  # the live gateway is a system-wide service
        ("no_user_unit", False, MANUAL),
        ("user_unit_inactive", False, MANUAL),
    ],
)
async def test_no_command_is_given_that_would_restart_another_gateway(
    monkeypatch, status, hits_other, command
) -> None:
    """``kirocrew restart`` restarts the live service, whichever gateway shows it."""
    _host(monkeypatch, "linux", _Tools())
    monkeypatch.setattr(service, "_live_user_unit_status", AsyncMock(return_value=status))
    identity = service.gateway_identity
    monkeypatch.setattr(identity, "restart_hits_another_gateway", lambda: hits_other)
    answer = await facts_mod.facts()
    assert (answer["active"], answer["manual_restart_command"]) == (False, command)
    assert ("live gateway's dashboard" in answer["reason"]) is (status == "not_live_gateway")


@pytest.mark.asyncio
async def test_a_stopped_user_unit_answers_manual_and_says_why(monkeypatch) -> None:
    tools = _Tools(
        {CAT: (0, "[Service]\n", ""), IS_ACTIVE: (3, "inactive\n", ""), SHOW: (0, "0\n", "")}
    )
    _host(monkeypatch, "linux", tools)
    answer = await facts_mod.facts()
    assert (answer["manager"], answer["active"], answer["start_id"]) == (None, False, None)
    assert answer["reason"] == plan._make_live_status_error("user_unit_inactive")
    assert UNIT in answer["reason"] and "exists but is not running" in answer["reason"]
    assert answer["manual_restart_command"] == MANUAL


@pytest.mark.asyncio
async def test_a_gateway_outside_the_user_unit_names_the_unit_it_looked_for(monkeypatch) -> None:
    tools = _Tools({IS_ACTIVE: (3, "inactive\n", ""), CAT: (1, "", "No files found\n")})
    _host(monkeypatch, "linux", tools)
    answer = await facts_mod.facts()
    assert (answer["manager"], answer["active"], answer["start_id"]) == (None, False, None)
    assert answer["reason"] == plan._make_live_status_error("no_user_unit")
    assert UNIT in answer["reason"] and "kirocrew service install" in answer["reason"]


# ── launchd agent ─────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_a_running_launchd_agent_answers_launchd_with_its_pid(monkeypatch, tmp_path) -> None:
    _launchd_agent(monkeypatch, tmp_path)
    tools = _Tools(AGENT)
    _host(monkeypatch, "darwin", tools)
    answer = await facts_mod.facts()
    assert answer == {
        "manager": "launchd",
        "active": True,
        "start_id": str(PID),
        "reason": None,
        "manual_restart_command": MANUAL,
    }
    assert tools.calls and all(
        call[:2] == list(PRINT) and call[2].endswith(f"/{LABEL}") for call in tools.calls
    )
    _no_secret(answer, str(tmp_path))


@pytest.mark.asyncio
async def test_a_running_agent_the_cutover_would_not_bounce_answers_manual(
    monkeypatch, tmp_path
) -> None:
    """Running is not restartable: an agent without the restart contract keeps its remedy."""
    _launchd_agent(monkeypatch, tmp_path, contract_current=False)
    _host(monkeypatch, "darwin", _Tools(AGENT))
    assert await service._gateway_service_active() is True, "the agent runs"
    answer = await facts_mod.facts()
    assert (answer["manager"], answer["active"]) == (None, False)
    assert answer["reason"] == plan._make_live_status_error("agent_restart_contract_outdated")
    assert "kirocrew service install" in answer["reason"]
    # The start identity is reported either way: a page watching a manual restart reads it.
    assert answer["start_id"] == str(PID)
    _no_secret(answer, str(tmp_path))


@pytest.mark.asyncio
async def test_a_pods_agent_is_not_told_to_repair_the_live_agent(monkeypatch, tmp_path) -> None:
    """No live agent is installed: its missing plist says nothing about the pod."""
    monkeypatch.setenv("KIROCREW_POD", "1")
    monkeypatch.setattr(backends, "PLIST_PATH", tmp_path / "absent.plist")
    _host(monkeypatch, "darwin", _Tools(AGENT))
    answer = await facts_mod.facts()
    assert answer == {
        "manager": None,
        "active": False,
        "start_id": str(PID),
        "reason": plan._make_live_status_error("pod"),
        "manual_restart_command": None,
    }
    assert "is a pod" in answer["reason"] and "service install" not in answer["reason"]
    # The pod CLI looks the name up in the plane its own shell's settings name, and writes
    # that shell's data home into the pod's agent.
    assert "same KIROCREW_POD_* settings, and the same KIROCREW_HOME" in answer["reason"]
    assert "not this pod's" in answer["reason"]


@pytest.mark.asyncio
@pytest.mark.parametrize(("in_pod", "by"), [(True, "systemd"), (True, None), (None, "systemd")])
async def test_a_pod_never_offers_the_hosts_restart(monkeypatch, in_pod, by) -> None:
    """Not while its own unit is fine, nor when the check fails (*by* is ``None``)."""
    _host(monkeypatch, "linux", _Tools(RUNNING))
    monkeypatch.setattr(service, "_in_pod", lambda: in_pod)
    if by is None:
        monkeypatch.setattr(service, "_live_user_unit_status", AsyncMock(side_effect=OSError))
    answer = await facts_mod.facts()
    assert (answer["manager"], answer["manual_restart_command"]) == (by, None)


@pytest.mark.asyncio
async def test_a_gateway_outside_the_launchd_agent_names_the_agent(monkeypatch) -> None:
    tools = _Tools({PRINT: (113, "", "Could not find service\n")})
    _host(monkeypatch, "darwin", tools)
    answer = await facts_mod.facts()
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
    answer = await facts_mod.facts()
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
    foreground = _foreground(tmp_path, confined="this process is confined: a test scope")
    _host(monkeypatch, "linux", _Tools(), tools_present=(), foreground=foreground)
    answer = await facts_mod.facts()
    assert (answer["manager"], answer["active"], answer["start_id"]) == (None, False, str(PID))
    assert answer["reason"] == plan._make_live_status_error("no_systemd")
    assert "confined" not in answer["reason"]


@_POSIX_ONLY
@pytest.mark.asyncio
async def test_a_gateway_the_desktop_app_runs_says_to_quit_the_app(monkeypatch, tmp_path) -> None:
    """The CLI's restart refuses that gateway while the app runs, so the remedy is the app."""
    foreground = _foreground(tmp_path, desktop_app=True)
    _host(monkeypatch, "linux", _Tools(), tools_present=(), foreground=foreground)
    answer = await facts_mod.facts()
    assert (answer["manager"], answer["active"], answer["start_id"]) == (None, False, str(PID))
    assert answer["reason"] == facts_mod._DESKTOP_APP_REASON
    assert "quit the app" in answer["reason"]


@_POSIX_ONLY
@pytest.mark.asyncio
async def test_a_service_launched_gateway_never_answers_foreground(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("KIROCREW_SERVICE_MANAGED", "1")
    _host(monkeypatch, "linux", _Tools(), tools_present=(), foreground=_foreground(tmp_path))
    answer = await facts_mod.facts()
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
    answer = await facts_mod.facts()
    assert answer == {
        "manager": None,
        "active": False,
        "start_id": None,
        "reason": plan._make_live_status_error("no_systemd"),
        "manual_restart_command": None,
    }
    assert tools.calls == []
    assert str(pod) not in str(answer["reason"])


@pytest.mark.skipif(sys.platform != "win32", reason="the real Windows wiring")
@pytest.mark.asyncio
async def test_on_windows_the_real_wiring_asks_no_manager(monkeypatch) -> None:
    tools = _Tools()
    monkeypatch.setattr(host_tools, "run_tool", tools)
    answer = await facts_mod.facts()
    assert (answer["manager"], answer["active"], answer["start_id"]) == (None, False, None)
    assert answer["reason"] == plan._make_live_status_error("no_systemd")
    assert tools.calls == []


# ── no manager at all ─────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_a_host_with_no_manager_answers_manual(monkeypatch) -> None:
    tools = _Tools()
    _host(monkeypatch, "linux", tools, tools_present=())
    answer = await facts_mod.facts()
    assert answer == {
        "manager": None,
        "active": False,
        "start_id": None,
        "reason": plan._make_live_status_error("no_systemd"),
        "manual_restart_command": MANUAL,
    }
    assert tools.calls == []


@pytest.mark.asyncio
async def test_a_failed_read_answers_manual_with_no_detail_and_is_not_kept(monkeypatch) -> None:
    def broken() -> None:
        raise RuntimeError("/home/someone/.kiro/crew/run/gateway-8123.secret")

    monkeypatch.setattr(service, "_gateway_backend", broken)
    answer = await facts_mod.facts()
    assert (answer["manager"], answer["active"], answer["start_id"]) == (None, False, None)
    assert answer["reason"] == facts_mod._UNKNOWN_REASON
    _no_secret(answer, "/home/someone", "gateway-8123")
    # The next read asks again instead of serving the failure.
    _host(monkeypatch, "linux", _Tools(RUNNING))
    assert (await facts_mod.facts())["manager"] == "systemd"


# ── one read, reused and shared ───────────────────────────────────────────────


@pytest.mark.asyncio
async def test_a_second_read_inside_the_reuse_window_asks_the_manager_nothing_new(
    monkeypatch,
) -> None:
    tools = _Tools({**RUNNING, SHOW: (0, f"{STAMP}\n", "")})
    _host(monkeypatch, "linux", tools)
    first = await facts_mod.facts()
    assert await facts_mod.facts() == first
    # The verdict's own probes ran once; the start stamp has the health route's reuse.
    verbs = [call[2] for call in tools.calls]
    assert (verbs.count("cat"), verbs.count("is-active")) == (1, 1)


@pytest.mark.asyncio
async def test_concurrent_reads_share_one_probe(monkeypatch) -> None:
    tools = _Tools({**RUNNING, SHOW: (0, f"{STAMP}\n", "")})
    _host(monkeypatch, "linux", tools)
    answers = await asyncio.gather(*(facts_mod.facts() for _ in range(3)))
    assert all(answer["manager"] == "systemd" for answer in answers)
    # One verdict (loaded, running, whose) and one start identity (stamp, whose).
    verbs = sorted(call[2] for call in tools.calls)
    assert verbs == ["cat", "is-active", "show", "show", "show"]


# ── the start identity is a number or nothing ─────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "printed",
    [
        pytest.param(github_classic, id="token"),
        pytest.param(lambda: "１２３", id="non-ascii-digits"),
        pytest.param(lambda: "²", id="superscript"),
        pytest.param(lambda: "1" * (facts_mod._START_ID_MAX_DIGITS + 1), id="too-long"),
        pytest.param(lambda: "12 34", id="two-fields"),
    ],
)
async def test_a_start_identity_that_is_no_number_is_dropped(
    printed: Callable[[], str], monkeypatch
) -> None:
    value = printed()
    tools = _Tools({**RUNNING, SHOW: (0, f"{value}\n", "")})
    _host(monkeypatch, "linux", tools)
    answer = await facts_mod.facts()
    assert (answer["manager"], answer["active"], answer["start_id"]) == ("systemd", True, None)
    assert value not in json.dumps(answer, ensure_ascii=False)


@pytest.mark.asyncio
async def test_the_longest_start_identity_is_kept(monkeypatch) -> None:
    longest = "9" * facts_mod._START_ID_MAX_DIGITS
    tools = _Tools({**RUNNING, SHOW: (0, f"{longest}\n", "")})
    _host(monkeypatch, "linux", tools)
    assert (await facts_mod.facts())["start_id"] == longest
